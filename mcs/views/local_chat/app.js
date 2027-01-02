"use strict";
// App shell: page frame, patient list and selection, the timeline and the post detail.
// Core state, sectionReads, API wrappers and snapshot probe live in app_runtime.js.
const shell = {
  // Move the same patient list and its controls between the directory and the sidebar.
  placePatients(host = null) {
    if (!host && !document.body.dataset.directory) return;
    dismissDirectoryReturn();
    if (host) document.body.dataset.directory = "true";
    else delete document.body.dataset.directory;
    (host || $("sidebar")).append($("patient-browser"));
    shell.placeBoardControls?.();
  },
  setMode(mode, view = "") {
    clearPageError();
    shell.placePatients();
    if (mode !== document.body.dataset.mode) shell.setReading?.(false);
    if (mode !== "chats") document.body.classList.remove("chat-reading");
    document.body.dataset.mode = mode; document.body.dataset.view = view;
    snapshotNote();
    shell.placeBoardControls?.();
    $("view-bar").hidden = true;
    $("view-content").removeAttribute("role");
    $("view-content").removeAttribute("aria-label");
  },
  heading(title, meta = "", chips = [], actions = [], identity = "") {
    $("patient-name").textContent = title; $("patient-meta").textContent = meta;
    $("patient-id").textContent = identity;
    $("patient-edit").hidden = true;
    $("patient-edit").onclick = null;
    $("patient-chips").replaceChildren(...chips);
    // Replacing a still-active tab strip with itself drops keyboard focus.
    const bar = $("heading-actions");
    if (actions.length !== 1 || bar.children.length !== 1 || bar.firstElementChild !== actions[0]) bar.replaceChildren(...actions);
    $("page-head").scrollTop = 0; $("page-sub").scrollTop = 0;
  },
  main(...nodes) {
    shell.placePatients();
    clearTimeline();
    $("panel-view").hidden = false; $("panel-view").replaceChildren(...nodes);
  },
  openList(open = true, opener = document.activeElement) {
    // The patient drawer is modal: the page behind is inert, focus moves into the drawer and back to the opener.
    const wasOpen = document.body.classList.contains("list-open");
    if (open === wasOpen) return;
    if (open) state.listOpener = opener;
    document.body.classList.toggle("list-open", open);
    $("patients-toggle").setAttribute("aria-expanded", String(open));
    setModal($("sidebar"), open);
    const inList = $("sidebar").contains(document.activeElement);
    fitPatientViewport(open);
    if (open) {
      shell.loadDirectory?.();
      // Opening the drawer is navigation. Only an explicit edit should call up a keyboard.
      if (!inList) (revealSidebarPatient() || $("close-list")).focus({preventScroll: true});
    } else {
      if (inList || !document.activeElement || document.activeElement === document.body) {
        restoreFocus(state.listOpener, $("patients-toggle"));
      }
      state.listOpener = null;
      // The list's own status (which chat column it showed) goes with the list.
      const status = $("chat-list-status");
      if (status) status.textContent = "";
      $("patient-moved").hidden = true;
    }
  },
};
function directoryKeyboardOpen() {
  const view = globalThis.visualViewport;
  return document.body.dataset.directory && view?.scale === 1 && view.height > 0 && innerHeight - view.height > 1;
}
// A short list needs room to move above a software keyboard. Keep the field pinned while
// previewing matches, but don't move a reader who is already inspecting a row.
function revealDirectorySearch(listChanged = false) {
  if (!document.body.dataset.directory) return;
  const input = $("patient-search");
  const typing = document.activeElement === input && directoryKeyboardOpen() && !$("patient-filters").open;
  if (document.body.classList.contains("pin-directory") &&
      (listChanged && scroller().scrollTop > 2 || typing && input.value.trim())) {
    $("patients").scrollIntoView({block: "start", inline: "nearest"});
  } else if (typing) {
    const view = globalThis.visualViewport;
    if (input.getBoundingClientRect().bottom > view.height + view.offsetTop - 5)
      input.scrollIntoView({block: "start", inline: "nearest"});
  }
}
// On a row taller than the reading area, centering or aligning its bottom can hide the patient's name.
function patientRowBlock(row, fallback = "nearest") {
  if (!row.matches(".patient") || !row.offsetHeight) return fallback;
  const area = document.body.dataset.directory ? scroller() : $("patients");
  const style = getComputedStyle(area);
  const room = area.clientHeight - (parseFloat(style.scrollPaddingTop) || 0) -
    (parseFloat(style.scrollPaddingBottom) || 0) - (parseFloat(getComputedStyle(row).scrollMarginTop) || 0);
  return row.offsetHeight > room ? "start" : fallback;
}
// The directory scrolls with the page. Its sidebar has its own scroll position,
// so moving the list there must not move the patient information behind it.
function revealSidebarPatient() {
  if (document.body.dataset.directory) return null;
  const sidebar = $("sidebar"), filters = $("patient-filters");
  // A short drawer may inherit expanded filters from the full directory.
  // Keep their values, but leave room for the results and the close control.
  if (filters.open && sidebar.scrollHeight > sidebar.clientHeight && !filters.contains(document.activeElement)) {
    filters.open = false;
  }
  const list = $("patients"), row = list.querySelector(".selected");
  if (!row?.matches(".patient")) {
    sidebar.scrollTop = 0;
    return null;
  }
  const area = list.getBoundingClientRect?.(), target = row.getBoundingClientRect?.();
  if (area?.height && sidebar.scrollHeight > sidebar.clientHeight && !filters.open) {
    // The outer list can still scroll in landscape, even with the filters closed.
    sidebar.scrollTop = Math.max(0, sidebar.scrollTop + area.bottom - sidebar.getBoundingClientRect().bottom);
  }
  if (area?.height && target?.height && (target.top < area.top || target.bottom > area.bottom)) {
    list.scrollTop += target.height > area.height ? target.top - area.top :
      (target.top + target.bottom - area.top - area.bottom) / 2;
  }
  return row;
}
function restoreFocus(...targets) {
  const target = targets.find(node => node?.isConnected && !node.disabled && !node.hidden &&
    (!node.getClientRects || node.getClientRects().length));
  target?.focus({preventScroll: true});
}
let listViewport;
function fitPatientViewport(active) {
  if (!active) {
    listViewport?.abort();
    listViewport = null;
    return;
  }
  const sidebar = $("sidebar");
  listViewport ??= watchVisibleArea(area => {
    sidebar.classList.toggle("fit-viewport", !!area);
    if (!area) {
      sidebar.style.removeProperty("--list-top");
      sidebar.style.removeProperty("--list-height");
      return;
    }
    sidebar.style.setProperty("--list-top", area.top + "px");
    sidebar.style.setProperty("--list-height", area.height + "px");
  });
}
// The drawer tracks the visible area while its controls have focus.
$("sidebar").addEventListener("focusin", () => fitPatientViewport(true));
$("sidebar").addEventListener("focusout", event => {
  if (!document.body.classList.contains("list-open") && !$("sidebar").contains(event.relatedTarget)) fitPatientViewport(false);
});
document.addEventListener("pointerdown", event => {
  if (!document.body.classList.contains("list-open")) return;
  if ($("sidebar").contains(event.target) || event.target.closest?.("#patients-toggle")) return;
  event.preventDefault?.();
  event.stopPropagation?.();
  shell.openList(false);
}, true);
// Only scroll the pane around the field. A document-wide scrollIntoView can
// otherwise move the chart behind the drawer as the keyboard changes height.
function revealPatientInput() {
  const sidebar = $("sidebar"), field = document.activeElement;
  if (!sidebar.contains(field) || !field.matches("input, select")) return;
  const tools = $("directory-tools");
  const panel = tools.clientHeight && tools.scrollHeight > tools.clientHeight ? tools : sidebar;
  const bounds = panel.getBoundingClientRect(), input = field.getBoundingClientRect();
  const top = Math.max(bounds.top, $("close-list").getBoundingClientRect().bottom) + 6;
  if (input.top < top) panel.scrollTop -= top - input.top;
  else if (input.bottom > bounds.bottom - 6) panel.scrollTop += input.bottom - bounds.bottom + 6;
}
if (globalThis.ResizeObserver) new ResizeObserver(revealPatientInput).observe($("sidebar"));
// A handover ends this reader's outstanding work, even if the original operator
// returns before a room, notification, post, or reply reaches the screen.
let postReader = null;
let pendingNotification = null;
function postReadGuard() {
  if (!postReader?.()) postReader = careScopeGuard();
  const reader = postReader;
  return () => reader === postReader && reader();
}
function patientReadGuard(project) {
  const range = postReadGuard();
  return () => state.project === project && range();
}
// A staff or assignment change also retires already rendered observations and their return points.
function checkPatientStateScope() {
  if (hc.previsitPlace?.valid && !hc.previsitPlace.valid()) hc.previsitPlace = null;
  if (postReader && !postReader()) {
    postReader = null;
    stopPostLookup();
    if (pendingNotification?.current()) {
      sectionReads.main.cancel();
      pendingNotification = null;
      patientUnavailable("通知の投稿を開けませんでした", "職員または表示範囲が変わりました。元の通知を開き直してください。");
    }
  }
  if (state.detailReader && !state.detailReader()) closeDetail();
  if (state.panel !== "states" || state.project == null || !state.observationReader || state.observationReader()) return;
  stopPatientReads();
  sectionReads.counts.cancel();
  state.project = state.lastProject = state.openPatient = state.countBox = state.countNotes = null;
  state.panelPage = 0;
  closeDetail();
  loadSideStatus();
  $("view-bar").hidden = true;
  patientRoomUnavailable();
  if (hc.mode === "patients") {
    hc.patient = hc.infoProject = hc.patientSection = null;
    markPatient(null);
    writeScreenHash();
  }
}
function checkPatientRead(project, data) {
  // An import or a new hold can change the pair even when the primary ID stays the same.
  // Mirror the server's omission: an absent key is a single room, never an invalid pair.
  const channel = {project_id: data.project_id ?? project};
  if (Object.hasOwn(data, "project_ids")) channel.project_ids = data.project_ids;
  if (project !== state.project || !sameChannel(currentChannel(), channel) || !visibleChannel(channel)) {
    throw new Error("選んだ患者の部屋と一致しません。「更新」を押し、一覧から開き直してください。");
  }
}
function signalBadge(signals) {
  // Open signals on the list row: a partial count is a lower bound and a failed one is unknown, never 0.
  if (!signals) return null;
  const {count, state: status} = signals;
  if (status === "confirmed") {
    const badge = count ? chip(`シグナル ${count}`, "warn") : null;
    if (badge) badge.title = `未解消のシグナル ${count} 件`;
    return badge;
  }
  if (status !== "partial" || count == null) {const badge = chip(`シグナル ${acquisitionLabel("fetch_failed")}`, "muted"); badge.title = "未解消のシグナルを取得できません"; return badge;}
  const unreadable = signals.reason === "unreadable";
  const badge = count ? chip(`シグナル ${count}+`, "warn") : chip(unreadable ? "シグナル 一部読み取れません" : `シグナル ${acquisitionLabel("pending")}`, "muted");
  badge.title = `${unreadable ? "一部状態不明" : "判定未完了"}。判定済み範囲で未解消のシグナル ${count} 件`;
  return badge;
}
function replyBreakdown(replies, lowerBound = false) {
  const suffix = lowerBound ? "+" : "";
  return [replies.not_found && `${followupKindLabel("unanswered")} ${replies.not_found}${suffix}`,
    replies.unknown && `確認できない ${replies.unknown}${suffix}`].filter(Boolean);
}
function replyBadge(replies) {
  // Reply checks on the list row: nothing open is no chip; partial is a lower bound.
  if (!replies) return [];
  const missing = replies.not_found || 0, unknown = replies.unknown || 0, open = missing + unknown;
  let badges;
  if (replies.state === "observed" && replies.requests != null) {
    if (!open) return [];
    badges = [];
    if (missing) badges.push(chip(`${followupKindLabel("unanswered")} ${missing}`, "warn"));
    if (unknown) badges.push(chip(`確認できない ${unknown}`, "muted"));
  } else if (replies.state === "partial" && replies.requests != null) {
    badges = replyBreakdown(replies, true).map((text, index) => chip(text, index === 0 && missing ? "warn" : "muted"));
    if (!badges.length) badges = [chip(`${followupKindLabel("request")} ${acquisitionLabel("pending")}`, "muted")];
  }
  else badges = [chip(`${followupKindLabel("request")} ${acquisitionLabel("fetch_failed")}`, "muted")];
  const title = replies.requests == null ? "依頼の返信確認を取得できません"
    : `依頼 ${replies.requests} 件のうち、返信記録なし ${replies.not_found ?? "?"} 件・確認できない ${replies.unknown ?? "?"} 件${replies.state === "partial" ? "（解析未完了の投稿あり）" : ""}`;
  for (const badge of badges) badge.title = title;
  return badges;
}
function hasIdTerm(value) {
  return /(?:^|\s)\d+(?:$|\s)/.test(value.normalize("NFKC"));
}
function partialPatientId(value) {
  return Boolean($("partial-id").checked && hasIdTerm(value));
}
function syncPatientIdOption() {
  const value = $("patient-search").value, available = hasIdTerm(value);
  $("patient-moved").hidden = true;
  $("clear-patient-search").hidden = !value;
  $("partial-id-option").hidden = !available;
  if (!available) $("partial-id").checked = false;
}
function clearPatientSearch(reload, reset = el("button", "検索を解除", "text-button", {type: "button"})) {
  reset.onclick = () => {
    const search = $("patient-search");
    search.value = ""; syncPatientIdOption(); search.focus();
    return reload();
  };
  return reset;
}
// Offer changes to the current search only. Neither action submits a name or opens a patient.
function patientNoResults(query, kind, partial) {
  const mcs = kind === "mcs", numeric = hasIdTerm(query);
  const filter = $("patient-filter"), station = $("patient-station");
  const conditions = kind === "hc" ? "" : [
    filter.value && (filter.selectedOptions?.[0]?.textContent || "患者の条件"),
    station.value.trim() && "ステーション",
  ].filter(Boolean).join("・");
  let label = mcs ? "該当する患者はいません。" : "この範囲に該当する患者はいません。";
  if (conditions || (query && !mcs)) label = "条件に合う患者が見つかりません。";
  if (conditions) label += `「${conditions}」で絞り込んでいます。`;
  else if (query) {
    const ids = mcs ? "MCS ID" : kind === "hc" ? "患者ID" : "患者ID・MCS ID";
    label += numeric ? `${ids}を確認してください。` : mcs ? "氏名やMCS IDを確認してください。"
      : `氏名・フリガナの一部か、${ids}の全桁で検索してください。`;
  }
  const parts = [el("p", label)];
  function offer(text, change) {
    const button = el("button", text, "button", {type: "button"});
    button.onclick = () => {
      const list = $("patients");
      if (!list.contains(button) || list.getAttribute("aria-busy") || livePatientSearch.composing() ||
          $("patient-search").value.trim() !== query || partialPatientId(query) !== partial) return;
      return change();
    };
    parts.push(button);
  }
  if (numeric && !partial) offer("IDの一部で探す", () => {
    const option = $("partial-id");
    option.checked = true;
    option.focus();
    return option.onchange();
  });
  if (conditions) offer("絞り込みを解除", () => {
    filter.value = station.value = "";
    $("patient-filters").firstElementChild?.focus();
    return applyPatientFilters();
  });
  return parts;
}
function markPatientRow(button, selected) {
  button.className = selected ? "patient selected" : "patient";
  button.setAttribute("aria-current", selected ? "page" : "false");
}
function selectPatientRow(button) {
  const previous = $("patients").querySelector(".selected");
  if (previous && previous !== button) {
    if (previous.dataset.pinned) previous.remove();
    else markPatientRow(previous, false);
  }
  markPatientRow(button, true);
  button.scrollIntoView({block: "nearest"});
}
function patientList(added = null, follow = false) {
  const list = $("patients");
  let first, selected;
  // A remembered patient that is not on the loaded pages still shows, first, so the selection is visible.
  const open = state.openPatient, {q, filter, station} = state.patientPage;
  const pin = open && state.project === open.project_id && !q && !filter && !station && !state.patients.some(row => row.project_id === state.project);
  // Append a page in place. Rebuilding the earlier rows loses keyboard focus
  // and returns the list to the patient currently open in the main panel.
  if (!added) list.replaceChildren();
  else if (!pin && list.firstElementChild?.dataset.pinned) list.firstElementChild.remove();
  const rows = added || (pin ? [open, ...state.patients] : state.patients);
  for (const patient of rows) {
    const button = el("button");
    button.dataset.project = String(patient.project_id);
    if (hc.mode !== "chats") markPatientRow(button, patient.project_id === state.project);
    else button.className = "patient";  // syncChatRows marks open and selected columns below
    const label = el("span", null, "patient-label"), top = el("span", null, "patient-top");
    top.append(el("span", patientTitle(patient), "patient-title"));
    if (patient.is_archived) top.append(chip("アーカイブ", "muted"));
    const badges = [signalBadge(patient.open_signals), ...replyBadge(patient.replies)].filter(Boolean);
    label.append(top, el("small", [mcsIds(patient), ...placeNames(patient), patient.latest_at != null && `最終投稿 ${shortDate(patient.latest_at)}`].filter(Boolean).join(" · ")));
    // The disease and the signal/reply badges share a line, so the name keeps the full width.
    if (patient.disease || badges.length) {const sub = el("span", null, "patient-sub"); sub.append(...badges); if (patient.disease) sub.append(el("small", patient.disease, "patient-disease")); label.append(sub);}
    const count = el("span", patient.message_count, "count"); count.title = `保存済み ${patient.message_count} 件`;
    count.setAttribute("aria-label", count.title);
    button.append(label, count);
    button.onclick = () => {
      // The chat row opens its column even while an update waits: navigating away to the
      // patient timeline is the patients-screen behaviour, not the deck's.
      // The deck moves focus to the column's heading itself.
      if (hc.mode === "chats") return toggleChatColumn(patient.project_id, {name: patientTitle(patient), button});
      if (pendingSnapshotGeneration) setScreen("patients", {view: "mcs", project: patient.project_id});
      else selectPatient(patient, {button});
      $("patient-name").focus({preventScroll: true});
    };
    if (pin && patient === open) button.dataset.pinned = "1";
    list.append(button);
    first ||= button;
    if (patient.project_id === state.project) selected = button;
  }
  if (state.patientListError) {
    const {error, retry} = state.patientListError;
    if (error?.initialSnapshotPending) list.append(el("div", null, "empty", el("p", INITIAL_SNAPSHOT_NOTE)));
    else list.append(readProblem("患者一覧を取得できませんでした。", error, retry));
  } else if (!list.children.length) {
    const empty = el("div", null, "empty", patientNoResults(q, "mcs", !!state.patientPage.partial_id));
    if (q) empty.append(clearPatientSearch(loadPatients));
    list.append(empty);
  }
  $("patient-count").textContent = state.patientListError ? "" : `${state.patients.length}${state.patientPage.cursor ? "+" : ""}`;
  $("more-patients").hidden = !state.patientPage.cursor;
  // Channel rows resolve lazily: re-key any room-keyed chat columns and refresh their marks.
  if (hc.mode === "chats" && typeof syncChatRows === "function") syncChatRows();
  if (!added) {
    if (selected) selected.scrollIntoView({block: "nearest"});
    else list.scrollTop = 0;
  } else if (follow) {
    const target = first || (state.patientPage.cursor ? $("more-patients") : list.lastElementChild);
    target?.focus({preventScroll: true});
    target?.scrollIntoView({block: "start", inline: "nearest"});
  }
}
// A direct link can point beyond a page or a filter. Only an exact match inside the
// current scope may open it. The lookup never consumes the sidebar's paging cursor.
async function rememberedPatient(id = rememberedId(), current = () => true, signal = null) {
  if (id == null || !scopeAllowsProject(id)) return null;
  const listed = state.patients.find(row => visibleChannel(row) && channelIds(row).includes(id));
  if (listed) return listed;
  let cursor = null;
  do {
    const data = await api("patients", scopeParams({q: String(id), cursor}), {signal});
    if (!current()) return null;
    const patient = data.items.find(row => visibleChannel(row) && channelIds(row).includes(id));
    if (patient) return patient;
    cursor = data.next_cursor;
  } while (cursor);
  return null;
}
// Drop both the visible posts and the action that holds the previous cursor.
function clearTimeline() {
  sectionReads.main.cancel();
  for (const id of ["timeline-tools", "timeline", "timeline-status"]) $(id).hidden = true;
  const timeline = $("timeline"), older = $("older");
  older.onclick = null;
  older.removeAttribute("aria-disabled");
  timeline.removeAttribute("aria-busy");
  timeline.classList.remove("timeline-embed");
  timeline.replaceChildren();
  $("timeline-status").classList.remove("is-loading");
  $("timeline-status").replaceChildren();
}
function patientUnavailable(title, message, project = null) {
  clearTimeline(); sectionReads.context.cancel();
  shell.heading(title, project == null ? "" : `ID ${project}`);
  $("patient-context").replaceChildren(); $("panel-view").replaceChildren();
  $("panel-view").hidden = true;
  $("timeline-status").textContent = message;
  $("timeline-status").hidden = false;
}
function patientRoomUnavailable() {
  patientUnavailable("MCSの部屋を確認できません", "患者の紐付けや閲覧範囲が変わった可能性があります。");
  const back = el("button", "患者一覧で選び直す", "text-button", {type: "button",
    onclick: () => setScreen("patients", {directory: true})});
  $("timeline-status").append(el("div", null, null, back));
}
let patientListRead = null, listedQuery = null;
function samePatientQuery(value) {
  return value === $("patient-search").value.trim() && !!state.patientPage.partial_id === partialPatientId(value);
}
function stopPatientListRead({keepQuery = false} = {}) {
  sectionReads.patient.cancel();
  patientListRead = null;
  if (!keepQuery) listedQuery = null;
}
function submitPatientSearch() {
  if (patientListRead?.live && samePatientQuery(state.patientPage.q)) {
    // Confirm this exact lookup without issuing the same GET or implicitly opening a live match.
    patientListRead.submitted = true;
    return;
  }
  return (state.onSearch || loadPatients)();
}
function patientFilters() {
  const standard = document.body.dataset.listKind === "unified" ? "name" : "activity";
  const sort = $("patient-sort").value || standard, filter = $("patient-filter").value, station = $("patient-station").value.trim();
  const count = [filter, station, sort !== standard].filter(Boolean).length;
  $("filter-state").textContent = count ? String(count) : "";
  $("reset-filters").disabled = !count;
  return {sort, filter, station};
}
async function loadPatients(more = false, {project = null, selection = "single", live = false} = {}) {
  const fromSheet = document.body.classList.contains("list-open");
  const list = $("patients"), next = $("more-patients"), notice = $("directory-count");
  if (!more) {
    livePatientSearch.cancel();
    state.patientPage = {q: $("patient-search").value.trim(), ...patientFilters(), cursor: null};
    if (partialPatientId(state.patientPage.q)) state.patientPage.partial_id = 1;
    next.hidden = true;
  } else if (!state.patientPage.cursor || next.disabled) return;
  // Existing rows still belong to the same query if loading the next page fails.
  if (!more) listedQuery = null;
  const run = sectionReads.patient.begin(() => !closingSession);
  const read = patientListRead = {signal: run.signal, live, submitted: false};
  const current = () => run.current() && !run.signal?.aborted;
  const params = {...state.patientPage};
  if (!params.filter) delete params.filter;
  if (!params.station) delete params.station;
  if (!more && project != null && !params.q && !params.filter && !params.station && scopeAllowsProject(project)) {
    params.focus = project;
  }
  list.setAttribute("aria-busy", "true");
  const previous = !more && list.querySelector(".patient");
  notice.textContent = previous ? "検索中…　前の一覧を表示しています。" : "";
  if (!more && !previous) {
    list.replaceChildren(el("p", "患者一覧を読み込んでいます。", "empty is-loading", {role: "status"}));
    $("patient-count").textContent = "";
  }
  next.textContent = more ? "読み込み中…" : "患者をさらに表示";
  next.disabled = more;
  const top = list.scrollTop;
  const follow = () => Math.abs(list.scrollTop - top) < 2 && !readerMoved(next);
  let rows, focused;
  try {
    const page = await api("patients", scopeParams(params), {signal: run.signal});
    if (!current() || (live && !samePatientQuery(params.q))) return;
    if (!Array.isArray(page?.items)) throw new Error("患者一覧の応答を読み取れませんでした。");
    rows = page.items.filter(visibleChannel);
    if (params.focus != null && Object.hasOwn(page, "focused")) {
      focused = rows.find(row => channelIds(row).includes(project)) || page.focused;
      if (focused && (!channelIds(focused).includes(project) || !visibleChannel(focused))) {
        focused = null;
      }
    }
    state.patientListError = null;
    state.patients = more ? state.patients.concat(rows) : rows;
    listedQuery = params.q;
    state.patientPage.cursor = page.next_cursor;
  } catch (error) {
    if (!current() || (live && !samePatientQuery(params.q))) return;
    if (more) {
      next.disabled = false;
      next.textContent = "取得失敗　もう一度読み込む";
      notice.textContent = error.message || "一覧の続きを取得できませんでした。";
      if (follow()) next.focus();
      return;
    }
    // Retry the original navigation. In particular, an invalid link must
    // never open an unrelated patient just because the list is available.
    state.patients = [];
    state.patientListError = {error, retry: () => {
      $("patient-search").focus();
      // Enter may have confirmed a live read before it failed. Retry that choice
      // only while the query (including partial ID mode) is unchanged.
      const retrySelection = !samePatientQuery(params.q) ? "none" : read.submitted ? "single" : selection;
      return loadPatients(false, {project, selection: retrySelection, live});
    }};
  } finally {
    if (current()) {
      patientListRead = null;
      list.removeAttribute("aria-busy");
      if (!more) notice.textContent = "";
    }
  }
  if (more) {
    next.textContent = "患者をさらに表示";
    next.disabled = false;
    return patientList(rows, follow());
  }
  if (!state.project && project != null && hc.mode !== "chats") {
    await openRoomTarget(project, {current, focused});
    if (!current() || state.project) return;
  } else if (!state.project && hc.mode !== "chats" && (selection !== "none" || read.submitted)) {
    // Only the unfiltered, standalone reader starts on the first patient.
    // A page containing one result may still have more matches.
    const filtered = params.q || params.filter || params.station;
    const single = params.q && !params.partial_id && rows?.length === 1 && !state.patientPage.cursor;
    const first = selection === "first" && !filtered && rows?.length;
    const stillSearching = samePatientQuery(params.q) &&
      (!fromSheet || document.body.classList.contains("list-open"));
    if (stillSearching && (single || first)) {
      if (fromSheet && single) shell.openList(false);
      return selectPatient(rows[0], {fresh: true});
    }
    if (!$("panel-view").querySelector(".board-panel")) {
      const issue = state.patientListError && (state.patientListError.error?.initialSnapshotPending ? INITIAL_SNAPSHOT_NOTE
        : "患者一覧を取得できませんでした。" + (state.patientListError.error.message || ""));
      const empty = filtered ? "該当する患者はいません。条件を変えて検索してください。" : "閲覧範囲に保存済みの患者がいません。";
      patientUnavailable("患者タイムライン", issue || (rows?.length ? "一覧で氏名とMCS IDを確認し、患者を選んでください。" : empty));
    }
  }
  patientList();
}
const detailSheet = globalThis.matchMedia?.("(max-width: 1199px)");
function syncDetail() {
  const detail = $("detail"), modal = detail.classList.contains("open") && Boolean(detailSheet?.matches);
  setModal(detail, modal);
  if (modal && !detail.contains(document.activeElement)) $("close-detail").focus({preventScroll: true});
}
detailSheet?.addEventListener?.("change", syncDetail);
let detailRun = null;
function resetDetail({opening = false} = {}) {
  // Whatever closes or replaces the detail drops the way back; only the reader's own closing uses it.
  state.detailReturn = null;
  $("detail").querySelector(".care-search-back")?.remove();
  state.detailProject = null;
  state.detailPatient = null;
  state.detailReader = null;
  stopPostLookup();
  if (opening) {
    detailRun = sectionReads.detail.begin();
  } else {
    sectionReads.detail.cancel();
    detailRun = null;
  }
  if (state.detailOpener?.getAttribute?.("aria-controls") === "detail") state.detailOpener.setAttribute("aria-expanded", "false");
  $("detail-replies").hidden = true;
  $("detail-replies").onclick = null;
}
function closeDetail() {
  const columnTitle = state.detailPatient?.cs?.headEls?.title;
  // Reset hides the reply jump and removes the search back button.
  const hadFocus = $("detail").contains(document.activeElement);
  resetDetail();
  $("detail").classList.remove("open");
  syncDetail();
  $("close-detail").hidden = true;
  $("detail-title").textContent = "投稿の詳細";
  $("detail-position").textContent = "";
  $("detail-content").replaceChildren();
  if (hadFocus) restoreFocus(state.detailOpener, columnTitle, $("timeline-panel"));
  state.detailOpener = null;
  syncSearchSteps();
}
// The reader closing the detail (its close button, Esc), as opposed to the program closing it (a screen
// change, a scope change): a screen that opened the detail from a place it can return to left the way
// back in state.detailReturn when it opened it, and it is taken once.
function closeDetailByReader() {
  const back = state.detailReturn, opener = state.detailOpener;
  closeDetail();
  if (opener && state.search?.list.contains(opener)) opener.scrollIntoView({block: "nearest", inline: "nearest"});
  back?.();
}
function openItemPanel(node, opener = null) {
  resetDetail({opening: true});
  const detail = $("detail");
  if (opener || !detail.contains(document.activeElement)) state.detailOpener = opener || document.activeElement;
  if (state.detailOpener?.getAttribute?.("aria-controls") === "detail") state.detailOpener.setAttribute("aria-expanded", "true");
  detail.classList.add("open"); $("close-detail").hidden = false;
  $("detail-content").replaceChildren(node);
  detail.scrollTop = 0;
  syncDetail();
  syncSearchSteps();
  $("close-detail").focus({preventScroll: true});
  return state.detailRequest;
}
// A room lookup is independent of the shared directory's filter and selection.
// A patient link must also validate both the room and the first page before showing either.
async function openRoomTarget(project, {current, focused, linked, info} = {}) {
  // A room confirmed on its information screen starts its first page while the directory
  // lookup runs again. The page is shown only after the room matches and passes the timeline check.
  const sourceCurrent = linked?.sourceProject != null ? postReadGuard() : null;
  let opening = linked && !sourceCurrent ? pendingPage(readPatientRoom(linked))
    : info && visibleChannel(info) ? pendingPage(api("timeline", {project: info.project_id, cursor: null})) : null;
  try {
    const patient = focused === undefined ? await rememberedPatient(project, current) : focused;
    if (!current()) return;
    // A task or handover pins the patient and one source, possibly the secondary room.
    // Resolve the whole channel from the directory, then verify it under that same patient.
    if (sourceCurrent) {
      if (!sourceCurrent() || project !== linked.sourceProject || !visibleChannel(patient) || !channelIds(patient).includes(project) ||
          !scopeAllowsPatient(linked.patient)) return patientRoomUnavailable();
      linked = linkedRoom(linked.patient, {...patient, link_kind: patient.project_type === "group" ? "facility_group" : "patient_room"});
      opening = pendingPage(readPatientRoom(linked));
    }
    // A patient link checks its page before anything is shown. An information room shows the
    // patient at once; its timeline waits for the early page and falls back to a regular read.
    const initial = linked && opening ? await opening : null;
    if (!current() || closingSession) return;
    if (sourceCurrent && !sourceCurrent()) return patientRoomUnavailable();
    if (initial?.error) throw initial.error;
    if (linked && (!initial?.page || !sameChannel(patient, linked) || !visibleChannel(patient) || !scopeAllowsPatient(linked.patient)) ||
        info && !sameChannel(patient, info)) return patientRoomUnavailable();
    if (!patient) return patientUnavailable("患者が見つかりません", "指定された患者は閲覧範囲に見つかりませんでした。範囲を確かめるか、一覧から患者を選んでください。", project);
    const firstPage = linked ? initial?.page
      : opening?.then(({page}) => page?.project_id === patient.project_id ? page : null);
    return selectPatient(patient, {fresh: true, firstPage, linked, info});
  } catch (error) {
    if (!current() || state.project) return;
    patientUnavailable("患者を確認できません", "指定された患者の情報を取得できませんでした。「更新」を押してください。", project);
    fail(error);
  }
}
function patientRoomReturn(linked, info) {
  const place = hc.previsitPlace, run = place?.run;
  const current = () => hc.previsitPlace === place && place.valid() && hc.patient === place.patient &&
    linked.patient === place.patient && sameChannel(linked, place.link) && linked.kind === place.link.kind &&
    scopeAllowsPatient(place.patient) && visibleChannel(linked);
  if (linked && run && current()) return run.button(place, current);
  return el("button", "患者情報へ戻る", "button", {type: "button",
    onclick: () => linked ? openPatient(linked.patient) : openRoomInfo(info)});
}
function selectPatient(patient, {fresh = false, button = null, firstPage = null, linked = null, info = null} = {}) {
  startPatientReads();
  if (button) shell.openList(false);
  $("view-bar").hidden = false;
  state.project = patient.project_id; state.lastProject = patient.project_id; state.openPatient = patient;
  const meta = [...placeNames(patient), patient.disease, `保存済み ${patient.message_count} 件`,
    patient.latest_at != null && `最終投稿 ${shortDate(patient.latest_at)}`, patient.last_complete_fetch != null && `最終取得 ${postTime(patient.last_complete_fetch)}`];
  state.countBox = el("span", null, "count-chips");
  const actions = [];
  const shared = document.body.dataset.listKind === "unified";
  if (shared) {
    hc.patient = linked?.patient ?? null;
    hc.infoProject = info?.project_id ?? null;
    markPatient(hc.patient);
    if (linked || info) actions.push(patientRoomReturn(linked, info));
    if (linked?.kind === "facility_group") actions.push(chip("施設で共有する部屋", "warn"));
  }
  if (opsAvailable()) {
    const requestsButton = el("button", "依頼一覧", "chip chip-link");
    requestsButton.type = "button";
    requestsButton.onclick = () => showView(requestsTab);
    actions.push(requestsButton);
  }
  shell.heading(patientTitle(patient), meta.filter(Boolean).join(" · "), [...(patient.is_archived ? [chip("アーカイブ", "muted")] : []), ...fetchChips(patient), state.countBox, ...mcsRoomLink(patient.mcs_url)], actions, mcsIds(patient));
  // A patient-origin shortcut must re-verify the room's link on reload, so its hash leads back
  // to the patient information that checks it. Only a directly opened room restores as a room.
  writeScreenHash(linked ? {patient: linked.patient, project: null}
    : info ? {section: "info", project: info.project_id}
    : {project: patient.project_id});
  state.panelPage = 0; closeDetail();
  if (button) selectPatientRow(button);
  else if (!shared) patientList();
  const timeline = loadMain(firstPage);
  const context = loadPatientContext(patient.project_id, {side: wideRail?.matches !== false,
    firstPosts: (!firstPage || typeof firstPage.then === "function") && patient.message_count >= 1000 ? timeline : null});
  loadSideStatus(context);
  loadCounts(fresh && patient.open_signals && patient.replies ? patient : null);
  if (!linked) state.onSelect?.(patient.project_id);
  if (linked?.target === "context") togglePatientContext();
  if (linked?.target === "states") return showView("states");
  if (linked?.target === "search") {
    setSearchOpen(true);
    $("message-search").focus();
  }
}
function fetchStateLabel(state) {
  const labels = {pending: acquisitionLabel("not_fetched"), incomplete: "一部未取得", partial: "一部取得", failed: acquisitionLabel("fetch_failed"), forbidden: "閲覧権限なし"};
  return labels[state] || "取得状況を要確認";
}
function fetchChips(patient) {
  // Only an incomplete fetch is called out; a complete fetch with the history end on record shows nothing.
  const imports = {capturing: ["初回取込中", "info"], held: ["初回取込 保留", "warn"], unknown: ["初回取込 状態不明", "warn"]};
  const chips = [];
  if (patient.fetch_state !== "complete") {
    const label = fetchStateLabel(patient.fetch_state), reason = patient.fetch_reason_label;
    chips.push(chip(reason && reason !== label ? `${label}（${reason}）` : label, "warn"));
  }
  if (patient.history_floor !== -1) chips.push(chip("履歴全体の取得は未確認", "warn"));
  for (const item of chips) item.title = fetchStateNote(patient, item.textContent);
  if (imports[patient.initial_import]) chips.push(chip(...imports[patient.initial_import]));
  return chips;
}
// The same wording on the chip's pointer hint and in the patient background, where a touch reader finds it.
function fetchStateNote(patient, label = fetchChips(patient).map(item => item.textContent).join("・")) {
  if (!label) return "";
  return `取得状態: ${label}${patient.last_complete_fetch != null ? ` · 最終取得 ${postTime(patient.last_complete_fetch)}` : " · 完了した取得の記録なし"}`;
}
// The MCS room, as a plain external link: https only, nothing from the local machine.
function externalLink(url, text, cls) {
  if (!/^https:\/\//.test(url || "")) return null;
  const link = el("a", text, cls);
  link.href = url; link.target = "_blank"; link.rel = "noreferrer noopener";
  return link;
}
const mcsRoomLink = url => {const link = externalLink(url, "MCSで開く ↗", "chip chip-link mcs-open-link"); return link ? [link] : [];};
function readingEdge(scroll) {
  if (scroll !== $("timeline-panel")) return patientHeadingHeight();
  // In the wide register the table of contents stays above the current item.
  return scroll.getBoundingClientRect().top + (parseFloat(getComputedStyle(scroll).scrollPaddingTop) || 0);
}
function postStart(panel, article) {
  if (!article?.getBoundingClientRect) return null;
  return article.getBoundingClientRect().top - readingEdge(panel);
}
function focusReadingStart(target, block = target) {
  if (!target) return;
  target.focus({preventScroll: true});
  // fitReview keeps focus below the sticky dialog header. The page behind it must stay put.
  if (target.closest?.(".review-details")) return;
  const area = scroller();
  // Include the heading above a short group if the focused row still fits above the bottom bar.
  if (target !== block && target.getBoundingClientRect && block.getBoundingClientRect) {
    const bottom = area === $("timeline-panel") ? area.getBoundingClientRect().bottom : area.clientHeight;
    const available = bottom - readingEdge(area) - (parseFloat(getComputedStyle(area).scrollPaddingBottom) || 0);
    if (target.getBoundingClientRect().bottom - block.getBoundingClientRect().top > available) block = target;
  }
  const offset = postStart(area, block);
  if (offset != null) area.scrollTop += offset;
}
// The newest post leads the timeline, so the start of the panel shows it.
function showLatestPost() {showPanelStart();}
// By the time resize fires the browser has already wrapped the text to its new
// width. Remember the visible item, not the number of pixels from the page top.
function readingAnchor() {
  const timeline = $("timeline"), panel = $("timeline-panel"), scroll = scroller();
  if (scroll.scrollTop < 1 || !document.elementFromPoint) return null;
  const content = !timeline.hidden && timeline.firstElementChild ? timeline : panel.querySelector(".hc-register");
  if (!content) return null;
  const top = readingEdge(scroll), bounds = content.getBoundingClientRect();
  const latest = content === timeline && atPanelStart();
  const itemAt = y => document.elementFromPoint(bounds.left + bounds.width / 2, y)?.closest(".post, .ledger-section");
  const item = latest ? timeline.querySelector(".post") : itemAt(top + 8) || itemAt(top + 44);
  if (!item || !content.contains(item)) return null;
  const rect = item.getBoundingClientRect(), offset = rect.top - top;
  // Preserve progress within long posts. A gap above an item stays in pixels.
  const fraction = offset < 0 && rect.height ? offset / rect.height : 0;
  return {item, request: state.mainRequest, latest, offset, fraction};
}
function restoreReadingAnchor(anchor) {
  if (document.querySelector('dialog[open], [aria-modal="true"]')) return;
  const focus = document.activeElement;
  if (focus?.matches('input, select, textarea, [contenteditable], [data-reading-row="true"]')) {
    if (!$("timeline-panel").contains(focus)) return;
    const form = focus.closest("form");
    if (typeof form?.managesReadingFocus === "function" && form.managesReadingFocus(focus)) return;
    focus.scrollIntoView({block: "nearest", inline: "nearest"});
    return;
  }
  if (!anchor || anchor.request !== state.mainRequest) return;
  const {item, latest, offset, fraction} = anchor;
  if (!item.isConnected || !item.getClientRects().length) return;
  if (latest) showLatestPost();
  else {
    const area = scroller(), next = item.getBoundingClientRect();
    area.scrollTop += next.top - readingEdge(area) - (fraction ? fraction * next.height : offset);
  }
  // If tabs no longer fit above the text, keep keyboard navigation at the
  // visible article or section instead of leaving focus offscreen.
  if (focus?.closest(".patient-tabs") && focus.getBoundingClientRect().bottom <= 0) {
    item.tabIndex = -1;
    item.focus({preventScroll: true});
  }
}
// The counts and background can arrive independently. Preserve the reader's
// position even when the page and the timeline exchange scrolling duties.
function keepReadingPosition(change) {
  if ($("patient-context").contains(document.activeElement)) return change();
  const timeline = $("timeline");
  if (timeline.hidden) return change();
  // Someone at the start of the timeline stays there when the heading above it changes, also while it is empty.
  const first = timeline.firstElementChild, latest = atPanelStart();
  if (!first?.getBoundingClientRect) {
    change();
    if (latest) showLatestPost();
    return;
  }
  const panel = scroller(), start = postStart(panel, first), reading = start < -1;
  change();
  if (latest) showLatestPost();
  else if (reading) {
    const next = scroller();
    next.scrollTop += postStart(next, first) - start;
  }
}
function replacePatientInfo(target, ...nodes) {
  keepReadingPosition(() => target.replaceChildren(...nodes));
}
async function loadCounts(initial = null) {
  // Heading counts for the open patient: open signals and reply checks, each a way into its tab.
  const project = state.project, box = state.countBox;
  const {signal, current} = sectionReads.counts.begin(() => project === state.project && box.isConnected);
  try {
    const data = initial || await patientApi("counts", {project}, signal);
    if (!current()) return;
    checkPatientRead(project, data);
    replacePatientInfo(box, ...countChips(data, project));
  } catch {
    if (current()) state.countNotes = null;
    if (current()) replacePatientInfo(box, countChip(`未解消シグナル ${acquisitionLabel("fetch_failed")}`, "muted", "signals"), countChip(`${followupKindLabel("request")} ${acquisitionLabel("fetch_failed")}`, "muted", "replies"));
  }
}
function countChip(text, tone, view) {
  const button = el("button", text, `chip chip-${tone} count-chip`);
  button.type = "button"; button.onclick = () => showView(view);
  return button;
}
// A partial count stays open: some posts are still being judged. The panel it opens says what the count covers.
const partialCountLabel = "判定途中の投稿あり";
function countChips({open_signals: signals = {}, replies = {}}, project = state.project) {
  const notes = {project};
  let signal;
  if (signals.state === "confirmed" && signals.count != null) signal = countChip(`未解消シグナル ${signals.count}`, signals.count ? "warn" : "muted", "signals");
  else if (signals.state === "partial" && signals.count != null) {
    // Partial is never 0件: either still being judged, or partly unreadable.
    const unreadable = signals.reason === "unreadable";
    signal = countChip(signals.count ? `未解消シグナル ${signals.count}以上（${unreadable ? "一部読み取れません" : partialCountLabel}）` : unreadable ? "未解消シグナル 一部読み取れません" : `未解消シグナル ${partialCountLabel}`, signals.count ? "warn" : "muted", "signals");
    notes.signals = unreadable ? `一部の投稿は状態を読み取れません。件数（${signals.count}件）は読み取れた範囲の数です。`
      : `判定途中の投稿があります。件数（${signals.count}件）は判定を終えた範囲の数です。`;
  } else signal = countChip(`未解消シグナル ${acquisitionLabel("fetch_failed")}`, "muted", "signals");
  let reply;
  const open = replyBreakdown(replies);
  if (replies.state === "observed" && replies.requests != null) reply = countChip(`${followupKindLabel("request")} ${replies.requests}${open.length ? `（${open.join("・")}）` : ""}`, open.length ? "warn" : "muted", "replies");
  else if (replies.state === "partial" && replies.requests != null) {
    const seen = replies.requests ? `${replies.requests}以上・` : "";
    reply = countChip(`${followupKindLabel("request")} ${seen}${partialCountLabel}${open.length ? `（${open.join("・")}）` : ""}`, open.length ? "warn" : "muted", "replies");
    notes.replies = `判定途中の投稿があります。件数（${replies.requests}件）は判定を終えた範囲の数です。`;
  } else reply = countChip(`${followupKindLabel("request")} ${acquisitionLabel("fetch_failed")}`, "muted", "replies");
  if (project === state.project) state.countNotes = notes;
  return [signal, reply];
}
// An incomplete sentence can conceal the negation or the person it refers to.
// Keep short entries intact. For longer ones offer the dated record with its source.
function contextPreview(group) {
  const item = group.items[0], subject = subjectLabels[item.subject] || "対象未確認";
  const content = item.text || item.evidence || "";
  const short = content && Array.from(content).length <= 24 && !content.includes("\n");
  const text = el("span", `${subject}　${short ? content : "記録を開く"}`, "context-text");
  if (!short) text.classList.add("context-full");
  const label = el("span", null, "context-label");
  label.append(el("b", group.label), el("small", item.posted_at_ts == null ? "日付未取得" : shortDate(item.posted_at_ts), "context-date"));
  const entry = el("button", null, "context-brief");
  entry.type = "button";
  entry.append(label, text);
  if (item.scope_note) entry.append(el("small", item.scope_note, "context-scope"));
  return entry;
}
function contextState(data) {
  const karte = data.karte_summary;
  const info = karte?.failed_at != null ? "最新の取得に失敗" : karteStates()[karte?.state] || "状態未確認";
  const items = [`連携サマリー　${info}`, data.as_of == null ? "反映時点不明" : `反映 ${postTime(data.as_of)}`];
  if (data.analysis_incomplete) items.push("背景情報の解析未完了");
  return items.join(" · ");
}
// Keep all evidence immediately available to a jump, the browser's Find and printing. Small blocks
// let the browser skip off-screen layout even for a long history within a single category.
function contextGroup(group) {
  const section = el("section", null, null, el("h3", group.label));
  section.tabIndex = -1;
  const size = 16;
  for (let index = 0; index < group.items.length; index += size) {
    const block = group.items.length > size ? el("div", null, "context-block") : section;
    for (const item of group.items.slice(index, index + size)) {
      const record = contextSection({patient_context: [item]});
      record.firstElementChild.textContent = [roomSource(item), fmt(item.posted_at_ts,
        {year: "numeric", month: "numeric", day: "numeric"})].filter(Boolean).join(" · ");
      block.append(record);
    }
    if (block !== section) section.append(block);
  }
  return section;
}
// The same disclosure stays operable while data is arriving. When it contains only
// acquisition details, the toolbar button takes the place of a permanent status row.
function contextDisclosure(current) {
  const jump = $("show-context"), details = el("details", null, "context-records");
  const summary = el("summary"), close = el("button", "背景を閉じる", "text-button", {type: "button"});
  const loading = el("p", "背景を読み込んでいます…", "context-empty", {role: "status"});
  details.append(summary, loading, close);
  let opener;
  function describe(label, compact, failed = false) {
    summary.replaceChildren(el("span", label, "context-more", icon("chevron")));
    if (failed) summary.prepend(el("span", "連携サマリーの取得に失敗", "context-state"));
    if (compact) {
      details.dataset.compact = "1";
      jump.setAttribute("aria-expanded", String(Boolean(details.open)));
    } else {
      delete details.dataset.compact;
      jump.removeAttribute("aria-expanded");
    }
    opener = compact ? jump : summary;
  }
  describe("背景・取得状況", true);
  details.ontoggle = () => {
    if (!current()) return;
    if (details.open) snapshotNote();
    if (details.dataset.compact) jump.setAttribute("aria-expanded", String(details.open));
  };
  function openAt(target, button) {
    details.open = true;
    opener = button;
    // Allow for a wrapped sticky summary at larger text sizes.
    details.style.setProperty("--context-summary-height", summary.offsetHeight + "px");
    target.scrollIntoView({block: "start"});
    target.focus({preventScroll: true});
  }
  function collapse() {
    details.open = false;
    opener.focus({preventScroll: true});
    opener.scrollIntoView({block: "nearest"});
  }
  summary.onclick = () => {
    if (details.dataset.compact) jump.focus({preventScroll: true});
    else opener = summary;
  };
  close.onclick = collapse;
  details.onkeydown = event => {
    if (event.key === "Escape" && !event.isComposing && details.open) {
      event.preventDefault();
      collapse();
    }
  };
  function show(data) {
    const preview = el("div", null, "context-preview"), sections = [];
    let total = 0;
    for (const group of data.sections) {
      if (!group.items.length) continue;
      total += group.items.length;
      const section = contextGroup(group);
      if (sections.length < 4) {
        const entry = contextPreview(group);
        entry.onclick = () => openAt(section, entry);
        preview.append(entry);
      }
      sections.push(section);
    }
    const karte = data.karte_summary, failed = karte?.failed_at != null || karte?.state === "failed";
    const compact = !total && !failed && !data.summary?.length && !karte?.comment && karte?.state !== "present";
    const label = total ? `背景・根拠をすべて表示 · ${total}件` : compact || failed ? "背景・取得状況" : "患者の背景を見る";
    const overview = el("section", null, "context-overview", karteCard(karte));
    overview.tabIndex = -1;
    if (data.summary?.length) overview.append(el("div", null, "context-summary", el("h3", "まとめ"),
      ...data.summary.map(item => el("p", [roomSource(item), item.text].filter(Boolean).join("　")))));
    const patient = state.openPatient?.project_id === state.project ? state.openPatient : null;
    const fetched = patient ? fetchStateNote(patient) : "";
    overview.append(el("div", null, "context-status", el("h3", "取得・解析の状況"), el("p", contextState(data)),
      ...(fetched ? [el("p", fetched, "context-fetch-state")] : []),
      ...(data.status || []).map(line => el("p", line)), el("p", null, "context-data-time")));
    keepReadingPosition(() => {
      describe(label, compact, failed);
      if (total) details.before(preview);
      loading.before(overview, ...sections);
      loading.remove();
      if (details.open) snapshotNote();
    });
  }
  return {details, show};
}
async function loadPatientContext(project, {side = false, firstPosts = null} = {}) {
  const panel = $("patient-context");
  const {signal, current} = sectionReads.context.begin(() => project === state.project && !closingSession);
  const background = contextDisclosure(current);
  replacePatientInfo(panel, el("h2", "患者の背景"), background.details);
  try {
    // A long history can occupy the server while it is still building the first posts.
    // Yield only briefly; even a stalled or failed timeline must not block the background.
    if (firstPosts) {
      await Promise.race([firstPosts.catch(() => {}), selectionPause()]);
      if (!current()) return;
    }
    const data = await patientApi("context", {project, side: side ? 1 : null}, signal);
    if (!current()) return;
    checkPatientRead(project, data);
    background.show(data);
    return data.side;
  } catch (error) {
    if (!current()) return;
    const restore = holdFocus(panel);
    $("show-context").removeAttribute("aria-expanded");
    const problem = readProblem("背景情報を取得できませんでした。", error, () => {
      if (!current()) return;
      const retry = loadPatientContext(project);
      togglePatientContext();
      return retry;
    });
    replacePatientInfo(panel, el("h2", "患者の背景"), problem);
    restore(problem.querySelector("button"));
  }
}
const karteStates = () => ({not_fetched: acquisitionLabel("not_fetched"), unknown: "未確認", failed: acquisitionLabel("fetch_failed"), empty: "空（MCS に記載がありません）", present: "あり"});
function karteCard(karte) {
  // MCS 患者連携サマリー: the whole comment when present, otherwise exactly which of 未取得 / 取得失敗 / 空 it is.
  if (!karte) return card("連携サマリー（MCS）", [el("p", "連携サマリーの状態を取得できませんでした。", "state-note")]);
  const box = card("連携サマリー（MCS）", [], {actions: [chip(karteStates()[karte.state] || "状態不明", ["present", "empty"].includes(karte.state) ? "muted" : "warn")]});
  const absent = {not_fetched: "MCS の連携サマリーはまだ取得していません。", failed: "MCS の連携サマリーを取得できませんでした。", empty: "MCS の連携サマリーは空でした。",
    unknown: "保存済みの連携サマリーを確認できないため、表示できる内容はありません。"};
  if (karte.comment) box.append(el("p", karte.comment, "karte-comment"));
  else if (!(karte.state === "failed" && karte.failed_at != null)) box.append(el("p", absent[karte.state] || "連携サマリーの状態を確認できません。", "state-note"));
  const meta = [karte.updated_at && `MCS の更新 ${karte.updated_at}`, karte.updater_profession && `更新した職種 ${karte.updater_profession}`].filter(Boolean);
  if (meta.length) box.append(el("p", meta.join(" · "), "karte-meta"));
  // 「前回取得した内容」 only when the card shows what the last fetch obtained (its comment, or that it was empty).
  const failed = karte.failed_at != null && `最新の取得に失敗しました（${postTime(karte.failed_at)}）。`;
  if (failed) box.append(el("p", failed + (karte.state === "failed" ? "一度も取得できていません。"
    : karte.comment || karte.state === "empty" ? "前回取得した内容を表示しています。" : ""), "state-note"));
  return box;
}
function postHasSummary(row) {
  return row.body_state !== "deleted" && (!row.summary_state || row.summary_state === "done") &&
    (row.summary_lines?.some(line => line.trim()) || row.summary_zones?.some(zone => zone.items?.some(item => item.text?.trim())));
}
function postAwaitingSummary(row) {
  // A full body whose summary is still being prepared: the post itself already shows,
  // marked as in preparation — distinct from a body never fetched or a failed read.
  return row.summary_state === "pending" && row.body_state === "full" &&
    Boolean(row.body_complete && row.body_text?.trim());
}
function postPreview(row) {
  // The opening lines stand in for the summary until it is ready. The closed
  // original disclosure still holds the full text; nothing here is a classification.
  const progress = chip("要約準備中", "info");
  progress.title = "要約ができるまで原文の冒頭を表示します";
  // Keep blank lines from using up the three-line preview. Only the
  // disclosure carries the complete multiline text, including its spacing.
  const lines = row.body_text.trim().split(/[\r\n]\s*/u, 4);
  const excerpt = lines.slice(0, 3).join("\n") + (lines.length > 3 ? "…" : "");
  return el("span", null, "post-preview", progress, el("span", "原文の冒頭", "sr-only"),
    el("span", excerpt, "post-preview-text"));
}
function postOriginal(row, body, summarized, expandOriginal = false) {
  // Missing and deleted bodies have no text to disclose. Keep their explanation visible.
  if (row.body_state === "deleted" || !row.body_text) return null;
  let length = 0, lines = 1;
  for (const point of row.body_text) {
    length++;
    if (point === "\n") lines++;
  }
  const label = summarized || row.summary_state_label ? "原文" : "要約なし・原文";
  const summary = el("summary", label, null, {title: `原文（${length}字）`});
  const original = el("details", null, "post-original", summary, body);
  original.open = expandOriginal;
  // Long paragraphs and short lines can both push the disclosure off a phone screen.
  if (length >= 200 || lines >= 8) {
    summary.append(el("span", `${length}字`, "post-length"));
    const fold = el("button", "原文を閉じる", "text-button post-fold", {type: "button"}, icon("chevron"));
    fold.onclick = () => {
      original.open = false;
      summary.focus({preventScroll: true});
      // Show the sender again if the collapsed post fits. A long summary
      // may still fill the screen, in which case the focused control wins.
      original.closest(".post")?.querySelector(".post-heading")?.scrollIntoView({block: "nearest", inline: "nearest"});
      original.scrollIntoView({block: "nearest", inline: "nearest"});
    };
    original.append(el("div", null, "post-end", fold));
  }
  return bindPostDisclosure(original);
}
function post(row, detailed = false, room = null, {expandOriginal = false, sheet = null, searchResult = false, inlineThread = false, chatCard = false} = {}) {
  const article = el("article", null, "post");
  const name = row.sender_name || "投稿者未取得";
  const avatar = el("span", Array.from(name)[0], "avatar");
  avatar.setAttribute("aria-hidden", "true");
  article.append(avatar);
  const content = el("div", null, "post-content"), heading = el("div", null, "post-heading");
  heading.append(el("span", row.sender_self ? `${name}（自分）` : name, "sender"));
  const role = [row.profession, row.organization].filter(Boolean).join(" · ");
  if (role) heading.append(el("span", role, "post-role"));
  heading.append(el("time", postTime(row.posted_at_ts), "timestamp"));
  const reasons = !detailed && row.urgency?.label ? el("div", null, "urgency-reasons") : null;
  if (reasons) {reasons.hidden = true; reasons.append(...urgencyDetail(row.urgency));}
  const marks = [...(roomSource(row) ? [chip(roomSource(row), row.room_kind === "patient" ? "info" : "muted")] : []),
    ...(row.sender_own_station && !row.sender_self ? [chip("自事業所", "muted")] : []), ...urgencyChips(row.urgency, reasons)];
  const affiliation = postFacilityMatch(row);
  if (affiliation) marks.push(affiliation);
  if (marks.length) {const box = el("span", null, "post-marks"); box.append(...marks); heading.append(box);}
  content.append(heading);
  if (reasons) content.append(reasons);
  const body = postBody(row);
  const summarized = postHasSummary(row);
  const original = postOriginal(row, body, summarized, expandOriginal);
  const waiting = postAwaitingSummary(row);
  if (summarized) content.append(postSummary(row, body, original, chatCard));
  else if (waiting) content.append(postPreview(row));
  // The closed original and reply actions can share a line. In a detail,
  // keep the original above the urgency reasons and status chips.
  const footer = el("div", null, "post-footer");
  if (original && !detailed) footer.append(original);
  else content.append(original || body);
  if (detailed && row.urgency) content.append(...urgencyDetail(row.urgency));
  if (!detailed) {
    const detailAction = (action, label, focusAttachments = false) => {
      action.type = "button";
      action.setAttribute("aria-label", `${label}（${name}、${postTime(row.posted_at_ts)}、投稿 ${row.message_id}）`);
      action.setAttribute("aria-controls", "detail");
      action.setAttribute("aria-expanded", "false");
      action.onclick = () => openDetail(row, {sheet, opener: action, focusAttachments});
      return action;
    };
    const showDetail = (...action) => footer.append(detailAction(...action));
    // The files themselves sit under the text; each tile opens the post's attachment list.
    const tiles = row.body_state !== "deleted" && attachmentTiles(row, (tile, label) => detailAction(tile, label, true));
    if (tiles) content.append(tiles);
    const detailLabel = `詳細・返信${row.stored_replies ? ` ${row.stored_replies}件` : ""}`;
    showDetail(el("button", inlineThread ? "詳細" : detailLabel, "reply-link"), detailLabel);
    const files = row.body_state !== "deleted" && attachmentChip(row.attachments, row.attachments_ocr, true);
    // With the tiles shown, the count is repeated only when it has something unread or unfetched to say.
    if (files && !(tiles && /\bchip-muted\b/.test(files.className))) {
      files.classList.add("post-primary");
      showDetail(files, files.textContent + "の状態を開く", true);
    }
    // A feed reply card leads with whom it answers, so only the other lists need the label.
    if (row.parent_id && !inlineThread && !("reply_card" in row && chatCard)) {
      footer.append(chip(searchResult ? "返信の検索結果" : "返信", "info"));
    }
  }
  const summary = waiting ? null : summaryStateChip(row);
  if (summary) footer.append(summary);
  footer.append(...flagChips(row.flags), ...observedChanges(row));
  for (const item of confirmationChips(row)) footer.append(item);
  const stamp = localStampControls(row, room);
  const stampNotes = postStampNotes(row, detailed, footer, stamp?.dataset.stampReadProblem);
  if (row.stamps?.self) {
    const mine = chip("自分のスタンプ ", "info");
    mine.classList.add("stamp-mine");
    mine.append(stampValue(row.stamps.self));
    footer.append(mine);
  }
  if (row.body_text && !row.body_complete && row.body_state !== "deleted") footer.append(chip("本文は一部未取得です", "warn"));
  if ((detailed || !row.last_reply) && row.reply_count > row.stored_replies) footer.append(chip("未取得の返信があります", "warn"));
  const viewed = physicianChip(row.physician_viewed, detailed);
  if (viewed) footer.append(viewed);
  if (footer.children.length) content.append(footer);
  // After the post's own text and actions, so an opened original never reads as the reply's continuation.
  const latest = !detailed && lastReplyLine(row.last_reply, row.reply_count, row.stored_replies);
  if (latest) content.append(latest);
  const request = requestCreateButton(row);
  const collab = typeof postCollabButtons === "function" ? postCollabButtons(row, room) : null;
  if (stamp || request || collab) content.append(el("div", null, "post-commands", stamp, request, collab));
  content.append(...stampNotes);
  article.append(content); return article;
}
function confirmationActor(actor) {
  if (typeof actor !== "string" || !actor) return "記録者不明";
  if (actor.startsWith("homecare:")) {
    const id = Number(actor.slice("homecare:".length));
    const staff = hc.staff?.find(row => row.staff_id === id);
    return staff?.name || `職員ID ${id}`;
  }
  const [kind, ...rest] = actor.split(":");
  const tail = rest.join(":").slice(-4);
  const service = {slack: "Slack", discord: "Discord", lineworks: "LINE WORKS"}[kind];
  return service ? `${service} …${tail}` : "外部の記録者";
}
function confirmationChips(row) {
  const latest = new Map();
  for (const record of row.confirmations || []) {
    const kind = record.source === "card_assign" || record.state === "assigned" ? "assigned"
      : record.state === "deferred_to_summary" || record.state === "deferred" ? "deferred"
      : record.source === "outside" || record.state === "external_done" ? "outside" : "confirmed";
    latest.set(kind, record);
  }
  const labels = {confirmed: "確認の記録", assigned: "担当", deferred: "まとめ", outside: "MCSの外で対応"};
  return [...latest.entries()].map(([kind, record]) => {
    return chip(`${labels[kind]}: ${confirmationActor(record.actor_ref)}（${postTime(record.at)}）`, kind === "assigned" ? "info" : "muted");
  });
}
function urgencyChips(urgency, reasons = null) {
  if (!urgency) return [];
  const chips = [];
  if (urgency.label) {
    const label = `${urgency.label}${urgency.qc_note || ""}`;
    const mark = reasons ? el("button", `${label}　根拠`, "chip chip-urgent") : chip(label, "urgent");
    if (reasons) {
      mark.type = "button";
      mark.setAttribute("aria-expanded", "false");
      mark.onclick = () => {
        reasons.hidden = !reasons.hidden;
        mark.setAttribute("aria-expanded", String(!reasons.hidden));
      };
    }
    chips.push(mark);
  }
  if (urgency.review_label) chips.push(chip(urgency.review_label, "warn"));
  return chips;
}
function urgencyDetail(urgency) {
  const lines = [];
  if (urgency.reasons?.length) lines.push(el("p", `緊急度の根拠: ${urgency.reasons.map(reason => `「${reason}」`).join(" ")}`, "post-note"));
  else if (urgency.level || urgency.label) lines.push(el("p", "緊急度の根拠の記載は記録されていません。", "post-note"));
  return lines;
}
// One line under a root post: who answered last, when, and how the answer begins.
function lastReplyLine(reply, total, stored) {
  if (!reply) return null;
  const who = [reply.sender_name ? `${reply.sender_name}${reply.self ? "（自分）" : ""}` : "投稿者未取得",
    reply.profession, reply.organization].filter(Boolean).join("・");
  // The server also marks the result incomplete when the count or a timestamp is unknown.
  const reason = reply.complete ? "" : !Number.isSafeInteger(total) || !Number.isSafeInteger(stored) ? "返信総数不明" :
    total > stored ? "未取得の返信あり" : "時刻不明の返信あり";
  const line = el("p", null, "post-latest-reply");
  line.append(icon("reply"), el("span", reply.complete ? "最新の返信" : "取得済みの返信", "post-latest-reply-label"),
    el("time", reply.posted_at_ts == null ? "時刻未取得" : postTime(reply.posted_at_ts), "timestamp"),
    el("span", who, "post-latest-reply-who"));
  const opening = (reply.snippet || "").replace(/\s+/g, " ").trim();
  if (opening) line.append(el("span", opening, "post-latest-reply-text"));
  // A reply without text is said apart from one whose text was not fetched.
  if (reply.body_state !== "full") line.append(el("span", opening ? "（本文は一部未取得）" : "本文は未取得", "state-note"));
  if (reason) line.append(el("span", `（${reason}）`, "state-note"));
  return line;
}
function flagChips(flags) {
  // Only what was observed as set is a chip; 未取得 states are listed in the detail (記録の状態).
  if (!flags) return [];
  return [["mention_self", "@自分宛て", "info"], ["pinned", "ピン留め", "muted"], ["bookmarked", "ブックマーク", "muted"]]
    .filter(([key]) => flags[key]?.value === true).map(([, text, tone]) => chip(text, tone));
}
const flagStates = () => ({not_fetched: acquisitionLabel("not_fetched"), failed: acquisitionLabel("fetch_failed"), invalid: "読み取れません", self_unknown: "自分のアカウントを特定できません"});
function flagLines(flags) {
  // 記録の状態: each of @自分宛て / ピン留め / ブックマーク, including the ones not fetched.
  return [["mention_self", "@自分宛て"], ["pinned", "ピン留め"], ["bookmarked", "ブックマーク"]].map(([key, label]) => {
    const flag = flags[key] || {};
    const known = flag.state === "observed" && typeof flag.value === "boolean";
    const text = known ? (flag.value ? "あり" : "なし") : flagStates()[flag.state] || "状態不明";
    return el("p", `${label}: ${text}`, known ? null : "state-note");
  });
}
function observedChanges(row) {
  // The collector timestamps detection. Earlier versions cannot be opened here.
  const chips = [];
  if (row.change_observed_at != null) chips.push(chip(`変更を検知（取得側の観測 ${postTime(row.change_observed_at)}）`, "info"));
  if (row.deleted_observed_at != null) chips.push(chip(`削除を観測（取得側の観測 ${postTime(row.deleted_observed_at)}）`, "muted"));
  // observed-change lets a folding view (the chat deck's compact density) keep these in sight.
  for (const item of chips) {
    item.title = "まちそいが変更・削除を検知した時刻です。投稿者が操作した時刻とは異なる場合があります。" +
      "照合前に上書きされた本文は、照合のためだけに同じ台帳に一時保管します。再表示や外部送信はしません。" +
      "照合の成功、投稿の削除、保管開始から24時間のうち、最も早い時点で台帳から消去します。バックアップの保管期間は従来どおりです。";
    item.className += " observed-change";
  }
  return chips;
}
const actorStates = () => ({stale: "古い情報", failed: acquisitionLabel("fetch_failed"), not_fetched: acquisitionLabel("not_fetched")});
function postStampNotes(row, detailed, footer, readProblemShown) {
  const stamps = row.stamps, actors = stamps?.actors;
  const mismatch = actors?.count_mismatch;
  if (stamps?.state !== "observed" || !(stamps.counts?.length || mismatch)) {
    if (readProblemShown) return [];
    if (row.stamp_line) footer.append(chip(row.stamp_line, stampIncomplete.test(row.stamp_line) ? "warn" : "muted"));
    return detailed && stamps ? stampDetail(stamps) : [];
  }
  // Counts and people are collected separately. Never imply that one observation dates both.
  const warning = actorStates()[actors?.state];
  if (warning) footer.append(chip(`押した人 ${warning}`, "warn"));
  if (stamps.refresh_failed && !readProblemShown) footer.append(chip(`スタンプ 再${acquisitionLabel("fetch_failed")}`, "warn"));
  if (mismatch) footer.append(chip("スタンプの内訳と記録が一致しません", "warn"));
  const counts = stamps.counts.map(({emoji, count}) => stampValue(emoji, count));
  const when = stamps.observed_at != null ? `${postTime(stamps.observed_at)} 時点` : "取得時刻不明";
  const list = actors && (actors.state === "complete" || actors.state === "stale" || actors.observed_at != null);
  const heading = !list ? "スタンプの取得時刻" : mismatch ? "別に取得した記録" : "押した人";
  const summary = el("summary", null, null, el("span", heading, list ? "stamp-people-label" : "sr-only"), ...counts);
  summary.title = heading;
  if (!counts.length) summary.append(el("span", "（スタンプなし）"));
  const at = el("p", `件数の取得　${when}`, "post-note");
  const notes = el("details", null, "post-note stamp-actors", summary, at);
  if (!list) {
    notes.classList.add("post-primary");
    footer.append(notes);
    return [];
  }
  // A person may press several kinds. The remaining number counts stamps, not distinct people.
  const items = (actors.items || []).filter(actor => !row.sender_self || !actor.self);
  if (actors.state === "complete" && actors.observed_at != null && !mismatch && !stamps.refresh_failed && items.length) {
    const first = items.find(actor => !actor.self && actor.name?.trim()) || items[0];
    const name = first.self ? "自分" : first.name?.trim() || "氏名不明";
    summary.append(stampPeoplePreview(name, items.length));
  }
  // Keep long lists off the unopened cards without asking readers to open a different screen.
  if (detailed || items.length <= 12) notes.append(...stampDetail(stamps, items));
  else notes.ontoggle = () => {
    if (!notes.open) return;
    notes.ontoggle = null;
    notes.append(...stampDetail(stamps, items));
  };
  return [notes];
}
function stampPeoplePreview(name, count) {
  const preview = el("span", null, "stamp-people-preview", el("span", name));
  if (count > 1) preview.append(el("span", `ほか${count - 1}件`));
  return preview;
}
function stampDetail(stamps, items = stamps.actors?.items || []) {
  if (stamps.state === "invalid") return [el("p", "スタンプの記録を読み取れませんでした。", "post-note state-note")];
  const actors = stamps.actors || {};
  if (stamps.state !== "observed" || !(stamps.counts?.length || actors.count_mismatch)) return [];
  if (actors.state !== "complete" && actors.state !== "stale" && actors.observed_at == null) {
    return [el("p", `押した人: ${actorStates()[actors.state] || "状態不明"}`, "post-note state-note")];
  }
  const warning = actorStates()[actors.state];
  const when = actors.observed_at != null ? `　${postTime(actors.observed_at)} 時点` : "";
  const head = el("p", `押した人${warning ? `（${warning}）` : ""}${when}`, "post-note");
  const names = el("div", null, "stamp-names");
  for (const actor of items) {
    const label = (actor.name || "氏名不明") + (actor.profession ? `（${actor.profession}）` : "") + (actor.self ? "（自分）" : "");
    names.append(el("span", null, "stamp-person", stampValue(actor.emoji), el("span", label)));
  }
  if (!items.length) names.append(el("span", "氏名の記録なし"));
  return [head, names];
}
// Every non-complete wording of stamp_format.thread_stamp_line / actor_line (not actor names such as 氏名不明).
const stampIncomplete = {test: line => new RegExp(`^スタンプ ${acquisitionLabel("not_fetched")}|再${acquisitionLabel("fetch_failed")}|押した人 (?:${acquisitionLabel("not_fetched")}|${acquisitionLabel("fetch_failed")}|古い情報)|取得状態不明`).test(line)};
// The summary's zones, in three tones: what to do, what changed, and what is not a confirmed statement about the patient.
const ZONE_TONE = {urgent: "urgent", headline: "head", action: "act", conditional: "act", hearsay: "aside", others: "aside", unverified: "aside"};
// The two request zones are a bare mark in the chat card's lines; the screen has room to name them.
const ZONE_NAME = {action: "依頼", conditional: "条件つき"};
// The same summary leads the room, the linked patient timeline, and the post detail.
function postSummary(row, body, original, chatCard = false) {
  const box = el("div", null, "post-summary", {role: "group", "aria-label": "要約"});
  const zones = row.summary_zones || [];
  if (!zones.some(zone => zone.items?.some(item => item.text?.trim()))) {
    for (const line of row.summary_lines) box.append(el("p", line));
    return box;
  }
  // Only a real lead sentence can stand in for supporting observations.
  // Earlier servers do not mark them: in that case the whole summary stays visible.
  const hasLead = chatCard && zones.some(zone => zone.key === "headline" && zone.is_summary && zone.items?.some(item => item.text?.trim()));
  const support = hasLead ? zones.filter(zone => zone.supporting && zone.items?.length) : [];
  const extra = support.length ? el("details", null, "summary-support",
    el("summary", "補足　" + support.map(zone => zone.label.replace(/^\S+\s+/u, "")).join("・"))) : null;
  let picked = null;
  if (original) original.ontoggle = () => {
    if (original.open || !picked) return;
    picked.setAttribute("aria-pressed", "false");
    picked = null;
    markBody(body, row.body_text, []);
  };
  for (const zone of zones) {
    // The heading already gives the urgency, the review warning and a control for the full reasons.
    if (chatCard && zone.key === "urgent" && (row.urgency?.label || row.urgency?.review_label)) continue;
    if (zone.key === "unverified" && box.children.length && !chatCard) box.append(el("hr", null, "summary-rule"));
    const tone = ZONE_TONE[zone.key] || "change", line = el("div", null, `zone zone-${tone}`), items = el("span", null, "zone-items");
    // What the reader must check in the post itself is folded: its heading and count stay in view.
    const fold = zone.key === "unverified";
    if (zone.label && !fold) {
      line.append(el("span", ZONE_NAME[zone.key] ? `${zone.label} ${ZONE_NAME[zone.key]}` : zone.label, "zone-label"));
    }
    for (const item of zone.items) {
      if (!original || !item.spans?.length) {items.append(el("span", item.text, "zone-item")); continue;}
      const button = el("button", item.text, "zone-item zone-source");
      button.type = "button";
      button.setAttribute("aria-pressed", "false");
      button.title = "原文の該当箇所を表示";
      button.setAttribute("aria-label", `${item.text}（原文の該当箇所を表示）`);
      button.onclick = () => {
        const wasOpen = original.open;
        original.open = true;
        // one item at a time; pressing the marked item again clears the marks
        if (picked) picked.setAttribute("aria-pressed", "false");
        picked = wasOpen && picked === button ? null : button;
        if (picked) picked.setAttribute("aria-pressed", "true");
        markBody(body, row.body_text, picked ? item.spans : [])?.scrollIntoView({block: "nearest"});
      };
      items.append(button);
    }
    if (zone.more) items.append(el("span", `ほか${zone.more}件`, "zone-item zone-more"));
    line.append(items);
    if (fold) {
      const count = zone.total ?? zone.items.length + (zone.more || 0);
      const label = zone.label || "原文で確かめる";
      box.append(el("details", null, `zone-fold zone-${tone}`,
        el("summary", label.includes(`${count}件`) ? label : `${label}（${count}件）`, "zone-label"), line));
    } else if (support.includes(zone)) {
      extra.append(line);
    } else box.append(line);
  }
  if (extra) {
    const check = box.querySelector(".zone-fold");
    if (check) check.before(extra);
    else box.append(extra);
  }
  return box;
}
// Redraws the post's text with the given [start, end) ranges marked; the text itself never changes.
function markBody(node, text, spans) {
  const parts = [];
  let at = 0;
  for (const [start, end] of spans) {parts.push(text.slice(at, start), el("mark", text.slice(start, end), "source-mark")); at = end;}
  node.replaceChildren(...parts, text.slice(at));
  return node.querySelector("mark");
}
// Search offsets count Unicode code points, unlike the UTF-16 offsets used by
// summary citations. Check against the displayed excerpt before pointing anywhere.
function searchMark(node, hit) {
  if (!node || !Array.isArray(hit?.source_span) || hit.source_span.length !== 2) return null;
  const [start, end] = hit.source_span;
  if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end) || start < 0 || start >= end) return null;
  const text = node.textContent, letters = Array.from(text);
  if (end > letters.length) return null;
  const quote = letters.slice(start, end).join("");
  const shown = quote.replace(/[\s\u001c-\u001f]+/gu, " ").replaceAll("<", "＜").replaceAll(">", "＞");
  if (shown !== (hit.match_text ?? hit.excerpt?.[1])) return null;
  const offset = letters.slice(0, start).join("").length;
  return markBody(node, text, [[offset, offset + quote.length]]);
}
function focusSearchTarget(target) {
  target.tabIndex = -1;
  target.focus({preventScroll: true});
  // Keep the result in the left column in view when the page itself scrolls.
  target.scrollIntoView({block: "center", inline: "nearest", container: "nearest"});
}
function postBody(row) {
  // A complete post with no text (a file-only post) has no body; only an incomplete one is 未取得.
  if (row.body_state === "deleted") return el("p", "削除された投稿", "post-body post-body-missing");
  if (row.body_text) return el("p", row.body_text, "post-body");
  return el("p", row.body_state === "full" ? "本文なし" : "本文未取得", "post-body post-body-missing");
}
// The summary's state as the server labels it (summary_state_label): a failed or undecidable summary is a
// warning, never called waiting. An older server's row without the label names none.
function summaryStateChip(row) {
  if (!row.summary_state_label) return null;
  const node = chip(row.summary_state_label, ["failed", "attention", "unknown", "completeness"].includes(row.summary_state) ? "warn" : "muted");
  if (row.summary_state === "pending") node.classList.add("post-primary");
  // unknown: the settings file exists but cannot be read, so whether the summary is due cannot be decided.
  if (row.summary_state === "unknown") node.title = "設定ファイルを読み取れないため、要約の状況を判定できません。";
  return node;
}
function attachmentChip(groups = [], ocr = [], interactive = false) {
  // File states, then OCR states that left text unread; unreadable OCR settings (null) are said in the detail only.
  const sum = (list, states) => (list || []).filter(item => states.includes(item.state)).reduce((total, item) => total + item.count, 0);
  const total = (groups || []).reduce((n, item) => n + item.count, 0);
  if (!total) return null;
  const failed = sum(groups, ["failed"]), pending = sum(groups, ["pending"]);
  const ocrFailed = sum(ocr, ["failed"]), ocrPending = sum(ocr, ["unprocessed"]);
  const ocrTables = (ocr || []).reduce((total, item) => total + (item.tables_unrecovered || 0), 0);
  const missing = [failed && `${acquisitionLabel("fetch_failed")} ${failed}`, pending && `${acquisitionLabel("not_fetched")} ${pending}`, ocrFailed && `OCR失敗 ${ocrFailed}`, ocrPending && `OCR未作成 ${ocrPending}`, ocrTables && `読み取れなかった表 ${ocrTables}`].filter(Boolean);
  const label = `添付 ${total}件${missing.length ? `（${missing.join("・")}）` : ""}`;
  const tone = missing.length ? "warn" : "muted";
  return interactive ? el("button", label, "chip chip-" + tone + " post-attachments",
    {title: "添付の状態を開く"}, icon("chevron")) : chip(label, tone);
}
const viewedReasons = {care_team_not_current: "ケアチーム情報が最新ではありません", reactors_not_current: "スタンプを押した人の情報が最新ではありません", care_team_profession_unknown: "職種の分からない担当者がいます"};
function physicianChip(viewed, detailed) {
  // 医師の「見ました」は観測できたかどうかだけを示す（未観測は未読ではない）。
  if (!viewed) return null;
  if (viewed.state === "known") return viewed.physicians ? chip(`医師 見ました未観測 ${viewed.not_observed}/${viewed.physicians}`, viewed.not_observed ? "warn" : "muted") : null;
  const reason = viewedReasons[viewed.reason];
  return chip(`医師 見ました 確認できません${detailed && reason ? `（${reason}）` : ""}`, "muted");
}
function chronological(rows) {return rows.slice().sort((a,b) => (a.posted_at_ts ?? -Infinity) - (b.posted_at_ts ?? -Infinity) || a.message_id - b.message_id);}
// Posts, replies and notes are read newest first on every screen.
function newestFirst(rows) {return chronological(rows).reverse();}
function focusPostStart(article) {
  if (!article) return;
  article.tabIndex = -1;
  article.focus({preventScroll: true});
  if (article === $("timeline").querySelector(".post")) showLatestPost();
  else article.scrollIntoView({block: "start", inline: "nearest"});
}
// Browsers may blur a disabled button, or leave the document body focused on a tap.
function readerMoved(button) {
  return (document.activeElement !== button && document.activeElement !== document.body) ||
    globalThis.getSelection?.()?.isCollapsed === false;
}
// Inserting earlier results must not move the sender post someone is reading.
// Correct only the shift left over after the browser's own scroll anchoring.
function preserveFollowing(area, following, render) {
  const top = following?.getBoundingClientRect?.().top;
  const hold = top != null && (following.contains(document.activeElement) ||
    following.contains(globalThis.getSelection?.()?.anchorNode ?? null) || top <= readingEdge(area));
  const target = render();
  if (hold) area.scrollTop += following.getBoundingClientRect().top - top;
  return target;
}
// Additional pages in the same view have independent cursors. Follow the
// newly appended rows only while the reader is still waiting at this button.
function listContinuation(page, read, append, failure) {
  const {more, feedback, valid} = page;
  const project = state.project, shown = sectionReads.main.follow(() => project === state.project);
  const current = () => more.isConnected && (valid || shown)();
  bindReadButton(more, async label => {
    feedback.replaceChildren();
    more.scrollIntoView({block: "nearest", inline: "nearest"});
    // A result above the sender list can move the scrollbar even when the
    // button hasn't moved on screen. Follow the button only while it stays put.
    // The summary list scrolls horizontally on narrow screens.
    const area = scroller(), position = () => more.getBoundingClientRect?.() ?? {top: area.scrollTop, left: 0};
    const start = position();
    const update = render => {
      if (!current()) return;
      const now = position(), shift = Math.hypot(now.top - start.top, (now.left ?? 0) - (start.left ?? 0));
      const waiting = area === scroller() && shift < 2 && !readerMoved(more);
      const reading = !waiting && document.activeElement === more;
      const target = preserveFollowing(area, waiting ? null : page.senders, () => {
        more.textContent = label;
        return render();
      });
      if (!waiting) {
        if (reading && !more.isConnected && document.activeElement === document.body) page.resumeReading?.();
        return;
      }
      // In a time-slot navigator the selected summary stays open alongside the list.
      const stay = target === more || feedback.contains(target) || more.closest("nav")?.contains(target);
      if ((target.tabIndex ?? -1) < 0) target.tabIndex = -1;
      target.focus({preventScroll: true});
      target.scrollIntoView({block: stay ? "nearest" : "start", inline: "nearest"});
    };
    try {
      const data = await read();
      update(() => append(data));
    } catch (error) {
      update(() => {
        const target = page.onError?.(error);
        if (target) return target;
        feedback.replaceChildren(readProblem(failure, error));
        return more;
      });
    }
  }, current);
}
function listEnd(feedback, message) {
  const end = el("p", message, "panel-head");
  end.setAttribute("role", "status");
  feedback.append(end);
  return end;
}
// Measure twice. Remember where the request started, then anchor the reader
// just before adding a page below or displaying an error.
// A control below the insertion point moves down with the page and cannot hold the reader.
function trackEarlierPage(panel, button, first, below = null) {
  const start = panel.scrollTop;
  return () => {
    const top = panel.scrollTop, active = document.activeElement;
    const scrolled = Math.abs(top - start) >= 2;
    if (!scrolled && !readerMoved(button)) return null;
    const anchor = !scrolled && active !== document.body && active !== button && !below?.contains(active) ? active : first;
    const before = anchor?.getBoundingClientRect?.().top;
    return () => {
      // Scrolling up goes back to the posts already read, above the insertion point.
      if (top < start - 1) panel.scrollTop = top;
      else if (before != null) panel.scrollTop += anchor.getBoundingClientRect().top - before;
    };
  };
}
function timelineMatches(channel, data) {
  const ids = channelIds(channel);
  return sameChannel(channel, data) && Array.isArray(data.items) && data.items.every(row => ids.includes(row?.project_id));
}
// Both patient views read the same page of parent posts. Keep the cursor on this
// view, never on a different patient or on a newly selected tab.
function loadTimeline({room = null, patient = null, current = () => true, readPage = null, readPost = null, firstPage = null} = {}) {
  const project = room ? room.project_id : state.project;
  if (!project) return;
  const timeline = $("timeline"), status = $("timeline-status");
  // One read for the whole view: its later pages keep the same generation and signal.
  const {signal, current: active} = sectionReads.main.begin(current);
  const sheet = room ? {room, patient, scope: hc.scope, current: active, read: readPost} : null;
  const tools = $("timeline-tools"), older = $("older");
  let cursor = null, shownDay = null;
  timeline.classList.toggle("timeline-embed", Boolean(room));
  timeline.hidden = false;
  timeline.replaceChildren();
  tools.hidden = true;
  // A native disabled button drops focus in WebKit, even when a read fails.
  older.onclick = () => {if (cursor && active() && older.getAttribute("aria-disabled") !== "true") return read();};
  return read();

  async function read() {
    const more = Boolean(cursor), recovery = connection.recovery, view = hc.view;
    clearPageError();
    older.setAttribute("aria-disabled", "true");
    timeline.setAttribute("aria-busy", "true");
    // A later page reports beside its button, below the posts already shown.
    (more ? tools : timeline).before(status);
    status.hidden = more;
    status.classList.toggle("is-loading", !more);
    status.textContent = more ? "" : "投稿を読込中…";
    // WebKit can defer scrolling a focused control until after the request starts.
    // Settle the button first so this movement isn't mistaken for the reader leaving.
    if (more && document.activeElement === older) older.scrollIntoView({block: "nearest", inline: "nearest"});
    const reader = more && trackEarlierPage(scroller(), older, timeline.lastElementChild, tools);
    try {
      // The first page may still be arriving. An unusable early page means a regular read.
      const initial = firstPage ? await firstPage : null;
      firstPage = null;
      if (!active()) return;
      const data = initial || (room ? await readPage(cursor) : await patientApi("timeline", {project, cursor}, signal));
      if (!active()) return;
      const channel = room || currentChannel();
      if (data.project_id !== project || !timelineMatches(channel, data)) {
        throw new Error("選んだ患者の投稿か確認できませんでした。");
      }
      const fragment = document.createDocumentFragment();
      // A later page continues the day the shown posts ended on, under the same heading.
      let lastDay = more ? shownDay : null, firstAdded;
      for (const row of newestFirst(data.items)) {
        const day = postDay(row.posted_at_ts);
        if (day !== lastDay) {fragment.append(el("h2", day, "date-divider")); lastDay = day;}
        const added = post(row, false, room, {sheet});
        firstAdded ||= added;
        fragment.append(added);
      }
      const restore = more && reader();
      cursor = data.next_cursor;
      shownDay = lastDay;
      if (more) timeline.append(fragment);
      else timeline.replaceChildren(fragment);
      const empty = !timeline.children.length;
      status.hidden = !empty;
      status.textContent = empty ? "保存済みの投稿はありません。" : "";
      tools.hidden = empty || (!cursor && !more && data.items.length < 2);
      older.hidden = !cursor;
      if (!more) {
        if (!$("patient-context").contains(document.activeElement)) showLatestPost();
        if (active() && view === hc.view) screenReadSucceeded(recovery);
      }
      else if (restore) restore();
      else if (firstAdded) focusPostStart(firstAdded);
      else (older.hidden ? $("jump-latest") : older).focus();
    } catch (error) {
      if (!active()) return;
      if (!more && room) throw error;  // the chart retries by checking the ledger link again
      const restore = more && reader();
      status.hidden = false;
      status.replaceChildren(readProblem(more ? "以前の投稿を取得できませんでした。" : "投稿を取得できませんでした。", error, more ? null : () => active() && read()));
      if (!more) showPanelStart();
      else if (restore) restore();
      else older.focus();
    } finally {
      if (active()) {
        older.removeAttribute("aria-disabled");
        status.classList.remove("is-loading");
        timeline.removeAttribute("aria-busy");
      }
    }
  }
}
function section(title) {const node = el("section", null, "detail-section"); node.append(el("h3", title)); return node;}
function contextSection(row, {foldEvidence = false} = {}) {
  const evidence = text => {
    const quote = el("blockquote", text);
    return foldEvidence ? el("details", null, "context-quote", el("summary", "根拠の原文"), quote) : quote;
  };
  const context = section("投稿に記録された情報");
  for (const item of row.patient_context || []) {
    context.append(el("p", `対象: ${subjectLabels[item.subject] || "対象未確認"}`, "context-subject"));
    const label = item.text || (foldEvidence ? item.category : item.evidence || item.category);
    if (label) context.append(el("p", label));
    if (item.evidence) context.append(evidence(item.evidence));
    if (item.scope_note) context.append(el("p", item.scope_note, "context-scope"));
    if (item.source_evidence) {
      const source = el("details", null, "context-source");
      source.append(el("summary", "原文全体（どこまでがこの項目かは未判定）"), el("blockquote", item.source_evidence));
      if (item.record_text) source.append(el("p", "保存された記載（どこまでがこの項目かは未判定）"), el("p", item.record_text));
      context.append(source);
    }
    for (const detail of item.details || []) {
      context.append(el("p", `${detail.key}: ${detail.value || detail.text || ""}`));
      if (detail.evidence) context.append(evidence(detail.evidence));
    }
  }
  if (!row.patient_context?.length) context.append(el("p", "表示できる構造化記録はまだありません。"));
  return context;
}
// A request belongs to one open detail. Within it, the attachment selection has its own lifetime.
// A screen may add its own tool to every post and reply of the detail (the chat's 「あとで確認」): a function
// of (row, access) returning a node, or null for none. access.root is the thread's root as read.
let detailToolSlot = null;
function detailTools(row, access, info, selected) {
  const reply = Boolean(row.parent_id), label = `${reply ? "返信" : "投稿"} ${row.message_id}`;
  const tools = el("div", null, "message-tools"), actions = el("div", null, "message-actions");
  const files = el("button", "添付・記録の状態", "text-button"), meds = el("button", reply ? "この返信の薬剤" : "この投稿の薬剤を表示", "text-button");
  files.type = meds.type = "button";
  files.setAttribute("aria-label", `添付・記録の状態（${label}）`);
  files.setAttribute("aria-expanded", "false");
  files.setAttribute("aria-controls", "message-info");
  meds.setAttribute("aria-label", `${meds.textContent}（${label}）`);
  const medsBody = el("div", null, "message-meds");
  meds.onclick = () => showMeds(medsBody, row.message_id, access.request, 0, access);
  actions.append(files, meds);
  const extra = detailToolSlot?.(row, access);
  if (extra) actions.append(extra);
  if (access.room) {
    const jump = el("button", "MCSの詳細で開く", "text-button");
    jump.type = "button";
    jump.onclick = () => access.current() && openLinkedMessage(row.project_id, row.message_id,
      {patient: access.sheet.patient, room: access.room});
    actions.append(jump);
  }
  tools.append(actions, medsBody);
  files.onclick = () => {
    if (!access.current()) return;
    const collapse = info.opener === files && !info.hidden;
    info.opener?.setAttribute("aria-expanded", "false");
    info.opener = files;
    info.hidden = collapse;
    if (collapse) {
      info.infoReads?.cancel();
      info.replaceChildren();
      detailPosition(info.initialRow);
      return;
    }
    files.setAttribute("aria-expanded", "true");
    tools.append(info);
    return showMessageInfo(row, access.request, true, null, access);
  };
  if (selected) {
    files.setAttribute("aria-expanded", "true");
    info.opener = files;
    tools.append(info);
  }
  return tools;
}
function detailReply(row, access, info, selected) {
  const box = el("div", null, "thread-reply");
  box.append(el("h4", `${selected ? "選択した返信" : "返信"} ${row.message_id}`),
    post(namedPost(row, access.root), true, access.room), detailTools(row, access, info, selected));
  if (selected) {box.dataset.selected = "true"; box.tabIndex = -1;}
  return box;
}
// The room and the round read the same paged, newest-first thread.
// A selected reply is shown exactly once even when it lives on an older page.
function replySection({source, project, current, render, read = api, selected = null, selectedId = null, ready = null, inline = false,
                       detail = false, scrollPanel = () => $("detail")}) {
  const thread = section(selectedId && !selected ? "同じ投稿へのほかの返信" : "返信");
  const list = el("div", null, "thread-list");
  const older = el("button", "以前の返信を表示", "load-more"), feedback = el("div", null, "", {role: "status"});
  if (selected) thread.append(selected);
  older.type = "button"; older.hidden = true;
  thread.append(list, feedback, older);
  // Inline replies already have this warning on the parent, even with its secondary actions closed.
  if (!inline && source.reply_count > source.stored_replies) thread.append(el("p", "未取得の返信があります。", "state-note"));
  // While another part of the detail is still arriving, follow a visible target
  // only until the reader scrolls, selects text or takes another action.
  let held = null, pendingInfo = 0;
  function watchReply(target) {
    held?.finish();
    held = target && {target, top: scrollPanel().scrollTop,
      finish: watchActionFocus(target, {reading: true, owner: thread})};
  }
  function stillReading() {
    const previous = held;
    held = null;
    return previous?.finish() && document.activeElement === previous.target && !readerMoved(previous.target) &&
      Math.abs(scrollPanel().scrollTop - previous.top) < 2;
  }
  function holdReply() {
    if (!stillReading()) return;
    const panel = scrollPanel(), active = document.activeElement;
    const anchor = visibleListAnchor(panel, [active], node => node);
    if (!anchor) return;
    return () => {
      if (active !== document.activeElement) return;
      anchor.restore(active, panel);
      watchReply(active);
    };
  }
  // A selected reply can fill the detail. Keep the waiting message next to the reader.
  function focusReplyTarget(target, block) {
    target.tabIndex = 0;
    target.addEventListener("blur", () => target.removeAttribute("tabindex"), {once: true});
    target.focus({preventScroll: true});
    target.scrollIntoView({block, inline: "nearest"});
  }
  const readReplies = async (cursor = null, opening = null) => {
    if (!current() || older.disabled) return;
    older.disabled = true;
    ready?.(false);
    const trigger = feedback.querySelector("button") || older;
    const retry = detail && !cursor && trigger !== older && document.activeElement === trigger;
    const waiting = selected ? feedback : thread.firstElementChild;
    feedback.replaceChildren(el("p", "返信を読み込んでいます…", "side-note"));
    if (retry) focusReplyTarget(waiting, "nearest");
    watchReply(retry ? waiting : null);
    let arrival;
    const reader = cursor ? trackEarlierPage(scrollPanel(), trigger, list.lastElementChild) : null;
    try {
      // The review flow still verifies the thread separately before allowing a record.
      const empty = !cursor && !ready && !selectedId && !source.parent_id && source.stored_replies === 0;
      let page;
      if (empty) page = {items: []};
      else if (opening) {
        const initial = await opening;
        if ("error" in initial) throw initial.error;
        page = initial.page;
      } else page = await read("thread", {project, message: source.message_id, cursor});
      if (!current()) return;
      if (page.project_id != null && page.project_id !== project) throw new Error("返信の投稿先を確認できません。");
      const fragment = document.createDocumentFragment();
      let first;
      for (const reply of newestFirst(page.items)) {
        if (reply.project_id !== project || reply.parent_id !== source.message_id) throw new Error("item_not_found");
        if (reply.message_id === selectedId) continue;
        const entry = render(reply);
        first ||= entry;
        fragment.append(entry);
      }
      const restore = reader?.();
      if (retry && stillReading()) arrival = first?.firstElementChild || (page.next_cursor ? older : waiting);
      list.append(fragment);
      feedback.replaceChildren();
      older.hidden = !page.next_cursor;
      older.onclick = () => readReplies(page.next_cursor);
      if (!list.children.length && (!selected || retry) && !page.next_cursor) {
        feedback.append(el("p", selectedId ? "ほかに保存済みの返信はありません。" : "保存済みの返信はありません。"));
      }
      if (restore) restore();
      else if (cursor) focusPostStart(first || thread);
      ready?.(true);
    } catch (error) {
      if (!current()) return;
      const restore = reader?.();
      older.hidden = true;
      const problem = readProblem("返信を取得できませんでした。", error, () => readReplies(cursor),
        detail && !cursor ? () => current() && problem.isConnected && feedback.firstElementChild === problem : null);
      if (retry && stillReading()) arrival = problem.querySelector("button");
      feedback.replaceChildren(problem);
      if (restore) restore();
      else if (cursor) feedback.querySelector("button").focus();
    } finally {
      older.disabled = false;
      if (arrival && current() && document.activeElement === waiting && !readerMoved(waiting)) {
        // With no new replies, keep the existing focus and guard the result against a late attachment.
        if (arrival !== waiting) {
          if (arrival === older || feedback.contains(arrival)) arrival.focus();
          else focusReplyTarget(arrival, "start");
        }
        if (pendingInfo) watchReply(arrival);
      } else if (retry && current() && document.activeElement === feedback && !feedback.firstChild) {
        // Scrolling or selecting text keeps focus here. Do not leave an empty Tab stop.
        feedback.append(el("p", "返信の読み込みが終わりました。", "side-note"));
      }
    }
  };
  // Attachments and context can also be retried separately, in either order.
  function startInfo() {
    pendingInfo++;
    return () => {
      pendingInfo--;
      if (!pendingInfo && !older.disabled) watchReply(null);
    };
  }
  return {thread, readReplies, holdReply, startInfo};
}
// A post, its parent, and the evidence used before recording a review must
// identify the exact room and message requested, including after a link change.
async function readEvidence(project, message, read = api) {
  const data = await read("evidence", {project, message});
  const row = data?.message;
  if (!row || row.project_id !== project || row.message_id !== message) {
    throw Object.assign(new Error("指定された患者と投稿を確認できません。"), {code: "item_not_found"});
  }
  return row;
}
async function openDetail(row, {expandOriginal = false, fromEvidence = false, hit = null, sheet = null, opener = null,
  onReaderClose = null, focusAttachments = false} = {}) {
  const project = row.project_id ?? state.project;
  // The chat deck has no selected patient: its cards carry their own verified project, so
  // scope membership is the guard there. The patient timeline keeps its channel check.
  const linked = () => sheet ? sheet.current() && channelIds(sheet.room).includes(project)
    : hc.mode === "chats" ? project != null && scopeAllowsProject(project) : inCurrentChannel(project);
  if (!linked()) return;
  // A mixed feed has no selected patient. Its page title and the last open column
  // cannot identify this post. The position line below always carries its exact MCS ID.
  const title = source => sheet?.chatPatient?.name || (hc.mode === "chats" && !sheet
    ? source.patient_name || chatPatientName(project, "投稿の詳細") : $("patient-name").textContent || "投稿の詳細");
  $("detail-title").textContent = title(row);
  detailPosition(row);
  const request = openItemPanel(el("p", "詳細を読み込んでいます…", "empty", {role: "status"}), opener);
  state.detailReturn = onReaderClose;
  state.detailPatient = sheet?.chatPatient || null;
  // The room of the post shown: what the detail belongs to, whoever opened it (a card, the comparison).
  state.detailProject = project;
  // A reply may finish its own lookup before its parent or thread. Keep the same reader
  // for all subsequent fetches, even in the chat feed where no patient is selected.
  const sameReader = state.detailReader = postReadGuard();
  const detailSignal = detailRun?.signal || null;
  const read = (kind, params, {signal = detailSignal} = {}) => (sheet ? sheet.read : patientApi)(kind, params, signal);
  const current = sectionReads.detail.follow(() => sameReader() && linked());
  const root = row.parent_id && row.parent_available !== false ? row.parent_id : row.message_id;
  const orphan = row.parent_id && row.parent_available === false;
  const content = $("detail-content");
  try {
    const evidence = fromEvidence && root === row.message_id ? null : readEvidence(project, root, read);
    // Only a visible MCS root with known stored replies can start both reads. A patient
    // sheet checks its ledger link first, and review actions use their own verified thread.
    const opening = !sheet && !fromEvidence && !row.parent_id && row.project_id === project &&
      row.stored_replies > 0 && visibleChannel(currentChannel())
      ? pendingPage(read("thread", {project, message: root, cursor: null})) : null;
    const source = evidence ? namedPost(await evidence, row) : row;
    if (!current()) return;
    $("detail-title").textContent = title(source);
    const original = section(`${orphan ? "保存済みの返信" : "元の投稿"} ${root}`);
    if (orphan) original.append(el("p", "元の投稿は未取得です。保存済みの返信を表示しています。", "state-note"));
    const info = el("div"); info.id = "message-info"; info.initialRow = row;
    const access = {request, current, project, read, signal: detailSignal, sheet, room: sheet?.room, root: source};
    original.append(post(source, true, access.room), detailTools(source, access, info, root === row.message_id));
    const selected = row.message_id !== root ? detailReply(row, access, info, true) : null;
    // Only an explicit zero in both counts rules out a missing reply or an incomplete thread.
    const noReplies = !selected && !source.parent_id && source.stored_replies === 0 && source.reply_count === 0;
    const replies = noReplies ? null : replySection({source, project, current, read, selected, selectedId: selected ? row.message_id : null,
      detail: true, render: reply => detailReply(reply, access, info, false)});
    if (replies) {
      access.holdReply = replies.holdReply;
      access.startInfo = replies.startInfo;
      content.replaceChildren(original, replies.thread);
      const jump = $("detail-replies");
      jump.hidden = false;
      jump.onclick = () => focusPostStart(selected || replies.thread);
    } else content.replaceChildren(original);
    const match = hit?.message_id === row.message_id ? hit : null;
    const target = selected || original;
    if (expandOriginal || match?.source === "chat") {
      const disclosure = target.querySelector(".post-original");
      if (disclosure) disclosure.open = true;
    }
    if (match?.source === "chat") {
      const mark = searchMark(target.querySelector(".post-body:not(.post-body-missing)"), match);
      const position = mark || el("p", "検索した箇所を照合できませんでした。原文を確認してください。", "state-note");
      if (!mark) target.prepend(position);
      focusSearchTarget(position);
    } else if (selected && !match && !focusAttachments) selected.scrollIntoView({block: "nearest"});
    await Promise.all([replies?.readReplies(null, opening),
      showMessageInfo(selected ? row : source, request, true, isOcrHit(match) ? match : null, {...access, focusAttachments})]);
    return current();
  } catch (error) {
    if (current()) content.replaceChildren(readProblem("投稿を取得できませんでした。", error, () => current() &&
      openDetail(row, {expandOriginal, hit, sheet, opener, onReaderClose, focusAttachments})));
  }
}
function detailPosition(row, source = "") {
  const project = row.project_id ?? state.project;
  const id = project && `MCS ID ${project}`;
  const entry = row.parent_id ? `返信 ${row.message_id}` : `投稿 ${row.message_id}`;
  // Keep the patient identifier whole even if the post reference has to shorten.
  const reference = el("span", (id ? " · " : "") + [entry, source].filter(Boolean).join(" · "), "post-reference");
  $("detail-position").replaceChildren(reference);
  if (id) $("detail-position").prepend(el("span", id, "record-number"));
}
function attachmentSearchMark(entry, file, messageId, hit) {
  if (!hit || file.message_id !== messageId || !Number.isSafeInteger(hit.artifact_id) ||
      hit.artifact_id < 1 || file.ocr?.artifact_id !== hit.artifact_id ||
      !Number.isSafeInteger(hit.page) || hit.page < 1) return null;
  const mark = searchMark(entry.querySelector(`.ocr-text[data-page="${hit.page}"]`), hit);
  if (mark) entry.open = true;
  return mark;
}
async function showMessageInfo(row, request, withContext = true, hit = null, access = null) {
  const info = $("message-info"), project = state.project, source = row.project_id ?? project;
  const linked = () => request === state.detailRequest && (access ? access.current() && source === access.project :
    project === state.project && (project == null || inCurrentChannel(source)));
  if (!info || !linked()) return;
  // Files and context follow the same selection, including later pages and retries.
  const reads = info.infoReads ||= panelReads(access?.signal);
  const {current, signal} = reads.begin(() => linked() && !info.hidden);
  const read = (kind, params) => (access?.read || api)(kind, params, {signal});
  const label = `${row.parent_id ? "返信" : "投稿"} ${row.message_id}`;
  detailPosition(row);
  const files = section(`添付 · ${label}`);
  const list = el("div"), feedback = el("div"), more = el("button", "添付をさらに表示", "text-button");
  more.type = "button"; more.hidden = true;
  files.append(list, feedback, more);
  if (row.attachments_ocr === null) files.append(el("p", "設定を読み取れないため、この投稿の添付のOCR状態を読み取れません。", "state-note"));
  info.replaceChildren(files);
  const flags = row.flags ? flagLines(row.flags) : (row.metadata_flags || []).map(text => el("p", text));
  if (flags.length) {
    const title = row.parent_id ? "この返信の状態" : "記録の状態";
    const complete = row.flags && flags.every(line => !line.className);
    const box = complete ? el("details", null, "detail-section post-flag-details", el("summary", title)) : section(title);
    box.append(...flags);
    info.append(box);
  }
  const detail = $("detail");
  const readFiles = async (cursor = null, fromCard = false) => {
    if (!current()) return;
    const active = document.activeElement;
    const continuing = active === more || feedback.contains(active);
    // Keep focus on a stable node before disabling the load-more button
    // or replacing the retry button. Some browsers blur a disabled button later.
    if (continuing || (hit && feedback.firstChild)) {
      feedback.tabIndex = -1;
      feedback.focus({preventScroll: true});
    }
    more.disabled = true;
    feedback.replaceChildren(el("p", hit ? "一致した添付を読み込んでいます…" : "添付を読み込んでいます…", "side-note", {role: "status"}));
    if (fromCard) focusPostStart(files.firstElementChild);
    // A slow attachment must not pull the reader back after they have moved on.
    const focus = document.activeElement, top = detail.scrollTop;
    const follow = () => (hit || fromCard || continuing) && focus === document.activeElement && Math.abs(detail.scrollTop - top) < 2;
    let restoreReply;
    const finish = access?.startInfo?.();
    try {
      const empty = !cursor && !hit && Array.isArray(row.attachments) && !row.attachments.length;
      const page = empty ? {items: []} : await read("attachments", {project: source, message: row.message_id, cursor});
      if (!current()) return;
      restoreReply = access?.holdReply?.();
      const move = follow();
      const start = list.children.length;
      feedback.replaceChildren();
      let mark;
      for (const file of page.items) {
        const entry = attachmentEntry(file, source, row.message_id, access?.sheet);
        list.append(entry);
        mark ||= attachmentSearchMark(entry, file, row.message_id, hit);
      }
      more.hidden = !page.next_cursor;
      more.onclick = () => readFiles(page.next_cursor);
      if (hit && mark) {
        detailPosition(row, `添付 ${hit.page}ページ`);
        if (move) focusSearchTarget(mark);
        else {
          const jump = el("button", "添付の一致箇所へ", "text-button");
          jump.type = "button";
          jump.onclick = () => {
            mark.closest("details").open = true;
            focusSearchTarget(mark);
          };
          files.insertBefore(jump, list);
        }
        hit = null;
      } else if (hit) {
        const message = page.next_cursor ? "検索した添付を表示するには「添付をさらに表示」で続きを読み込んでください。"
          : "検索した添付の箇所を照合できませんでした。添付の取得状況を確認してください。";
        feedback.append(el("p", message, "state-note"));
        if (move) focusSearchTarget(feedback);
      } else {
        if (!list.children.length && !page.next_cursor) {
          feedback.append(el("p", row.body_state === "deleted" ? "削除された投稿の添付は表示できません。" : "保存済みの添付はありません。"));
        }
        if (move) {
          const next = cursor && list.children[start]?.querySelector("summary");
          if (next) next.focus();
          else if (cursor && !more.hidden) {more.disabled = false; more.focus();}
          else if (!fromCard) focusPostStart(files.firstElementChild);
        }
      }
    } catch (error) {
      if (!current()) return;
      restoreReply ??= access?.holdReply?.();
      const move = follow();
      more.hidden = true;
      feedback.replaceChildren(readProblem(`${label}の${cursor ? "残りの" : ""}添付を取得できませんでした。`, error, () => readFiles(cursor)));
      if (move) {
        const retry = feedback.querySelector("button");
        if (retry) retry.focus();
        else focusSearchTarget(feedback);
      }
    } finally {
      more.disabled = false;
      restoreReply?.();
      finish?.();
    }
  };
  // The timeline, thread and evidence normally include the same scoped context.
  const readContext = async () => {
    if (!withContext || !current()) return;
    if (Array.isArray(row.patient_context)) {
      if (row.patient_context.length) info.append(contextSection(row, {foldEvidence: true}));
      return;
    }
    const target = el("div"); info.append(target);
    const finish = access?.startInfo?.();
    let restoreReply;
    try {
      const original = await readEvidence(source, row.message_id, read);
      if (!current()) return;
      restoreReply = access?.holdReply?.();
      if (Array.isArray(original.patient_context) && !original.patient_context.length) target.remove();
      else target.append(contextSection(original, {foldEvidence: true}));
    } catch (error) {
      if (!current()) return;
      restoreReply ??= access?.holdReply?.();
      target.replaceChildren(readProblem(`${label}の背景情報を取得できませんでした。`, error, () => {target.remove(); return readContext();}));
    } finally {
      restoreReply?.();
      finish?.();
    }
  };
  const jump = access?.focusAttachments && !hit && document.activeElement === $("close-detail") && detail.scrollTop < 2;
  await Promise.all([readFiles(null, jump), readContext()]);
}
const fileStates = () => ({downloaded: "取得済み", pending: acquisitionLabel("not_fetched"), failed: acquisitionLabel("fetch_failed"), pruned: "原本保持期間終了"});
const ocrStates = {complete: "作成済み", empty: "文字なし（読み取れる文字がありませんでした）", unprocessed: "未作成", failed: "作成に失敗", unsupported: "対応していない形式のため作成していません", unavailable: "原本を取得できていないため作成できません", rejected_by_policy: "表の読み取りが不確かなため除外しました", original_pruned: "原本の保持期間が過ぎたため作成できません"};
const fileErrors = {download_failed: "ダウンロードに失敗", download_too_large: "サイズの上限を超えています", download_empty: "空のファイルでした", disk_full: "保存領域が不足しています", url_not_allowed: "許可されていない取得先です", deadline_exceeded: "時間内に終わりませんでした", network_error: "通信エラー", http_error: "MCS サーバーのエラー", session_expired: "ログインの期限切れ", no_token: "ログインしていません", forbidden: "閲覧が許可されていません", response_too_large: "応答が大きすぎます", db_write_failed: "保存に失敗", rate_limited: "MCS サーバーから時間をおくよう求められました"};
// Collector error codes in Japanese; an HTTP status keeps its number, anything else is never shown raw.
const fileErrorText = code => fileErrors[code] || (/^http_\d{3}$/.test(code) ? `MCS サーバーのエラー（HTTP ${code.slice(5)}）` : "理由を判別できません");
// The kind of a file in words, from its name only: the server alone decides what may be shown.
function attachmentKind(name) {
  const extension = /\.([A-Za-z0-9]{1,5})$/.exec(name || "")?.[1].toLowerCase();
  if (!extension) return "ファイル";
  if (["jpg", "jpeg", "png", "gif", "webp", "heic", "heif", "bmp", "tif", "tiff"].includes(extension)) return "画像";
  return extension === "pdf" ? "PDF" : extension.toUpperCase();
}
// A stored image the server offered for this page (``file.preview``), scaled down by the browser.
// ``failed`` runs when it cannot be shown any more, such as after the page's grant has ended.
function attachmentPreview(file, cls, alt, failed) {
  const image = el("img", null, cls, {alt, loading: "lazy", decoding: "async"});
  image.onerror = () => {image.remove(); failed?.();};
  image.src = workspaceRequest(file.preview);
  return image;
}
// A post's first attachments as tiles: a stored image scaled down, otherwise the kind and state in words.
// ``bind`` makes a tile open the post's attachment list.
function attachmentTiles(row, bind) {
  const files = row.attachment_files || [];
  if (!files.length) return null;
  const total = (row.attachments || []).reduce((count, item) => count + item.count, 0);
  const box = el("div", null, "post-files");
  for (const file of files) {
    const name = file.name || `添付 ${file.attachment_id}`;
    const state = file.state === "downloaded" ? "" : fileStates()[file.state] || "状態を確認できません";
    const face = el("span", null, "post-file-face"), kind = el("span", attachmentKind(name), "post-file-kind");
    if (file.preview) face.append(attachmentPreview(file, "post-file-image", "", () => face.prepend(kind)));
    else face.append(kind);
    if (state) face.append(el("span", state, "post-file-state"));
    box.append(bind(el("button", null, "post-file", face, el("span", name, "post-file-name")),
      `添付「${name}」${state ? `（${state}）` : ""}を開く`));
  }
  if (total > files.length) {
    const more = el("button", null, "post-file post-file-more",
      el("span", `ほか ${total - files.length}件`, "post-file-face"));
    box.append(bind(more, `ほか ${total - files.length}件の添付を開く`));
  }
  return box;
}
function attachmentOriginalUrl(file, project, message, sheet) {
  if (!hc.resident || hc.readOnly || !hc.user || file.state !== "downloaded" || file.ocr?.original_available === false) return null;
  const id = Number(file.attachment_id), valid = value => Number.isSafeInteger(value) && value > 0;
  if (!valid(id) || !valid(project)) return null;
  const params = new URLSearchParams({id, project});
  if (sheet) {
    const projects = channelIds(sheet.room);
    if (!valid(sheet.patient) || !valid(message) || !projects.includes(project) || !sheet.scope ||
        sheet.scope !== hc.scope || (file.message_id != null && file.message_id !== message)) return null;
    params.set("patient", sheet.patient);
    params.set("message", message);
    params.set("projects", projects.join(","));
    params.set("scope", sheet.scope);
    params.set("chat", sheet.chatPatient ? "1" : "0");
  }
  return "/api/mcs-attachment?" + params;
}
function attachmentEntry(file, project = file?.project_id ?? null, message = null, sheet = null) {
  // Every recorded attachment fact: file state and reason, size, OCR state, OCR pages and what was found in them.
  const entry = el("details"), ocr = file.ocr || {}, stored = ["downloaded", "pruned"].includes(file.state);
  entry.append(el("summary", file.name || `添付 ${file.attachment_id}`));
  entry.open = !(ocr.pages || []).length;  // only long OCR text starts folded
  const states = el("div", null, "file-states");
  states.append(chip(`ファイル: ${fileStates()[file.state] || "状態を確認できません"}`, ["failed", "pending"].includes(file.state) ? "warn" : "muted"),
    ocr.state === "unknown" && ocr.reason === "config_unreadable" ? chip("文字記録: 状態不明（設定を読み取れません）", "muted")
      : chip(`文字記録: ${ocrStates[ocr.state] || "状態を確認できません"}`, ["failed", "rejected_by_policy", "unprocessed"].includes(ocr.state) ? "warn" : "muted"));
  if (stored && file.bytes > 0) states.append(chip(fileSize(file.bytes), "muted"));
  entry.append(states);
  if (file.preview) entry.append(attachmentPreview(file, "attachment-preview", `${file.name || "添付"} の縮小表示`));
  const original = attachmentOriginalUrl(file, Number(project), message, sheet);
  if (original) {
    const openOriginal = el("a", "原本を開く（新しいタブ）", "text-button", {
      href: original,
      target: "_blank",
      rel: "noreferrer noopener",
    });
    entry.append(openOriginal);
  }
  if (file.state !== "downloaded" && file.error && file.error !== "not_recorded") entry.append(el("p", `理由: ${fileErrorText(file.error)}`, "state-note"));
  // An original that cannot be opened here (excluded reading, not fetched, failed, past retention) is checked in its MCS room.
  const room = ocr.state === "rejected_by_policy" ? ocr.original_project_url : original ? null : file.mcs_url;
  const inMcs = externalLink(room, "MCS で原本を確認する（新しいタブ）", "text-button");
  if (inMcs) entry.append(inMcs);
  if (ocr.state === "complete" && ocr.original_available === false) entry.append(el("p", "原本ファイルは保持期間を過ぎています。文字記録だけが残っています。", "state-note"));
  if (ocr.tables_unrecovered) entry.append(el("p", `読み取れなかった表が ${ocr.tables_unrecovered}件あり、文字記録に含まれていません。原本を確認してください。`, "state-note"));
  for (const page of ocr.pages || []) {
    entry.append(el("h4", `${page.page}ページ`, "ocr-page"));
    const line = el("p", page.text == null ? "このページの文字は記録されていません" : page.text || "（文字なし）", page.text ? "ocr-text" : page.text == null ? "state-note" : "ocr-empty");
    line.dataset.page = String(page.page);
    entry.append(line);
    if (page.tables_unrecovered) entry.append(el("p", `このページの表 ${page.tables_unrecovered}件は読み取れなかったため含まれていません`, "state-note"));
  }
  const medical = ocr.medical || {};
  const headings = [...new Set((medical.sections || []).map(item => item.heading).filter(Boolean))];
  if (headings.length) entry.append(el("p", `文書の見出し: ${headings.join("・")}`, "ocr-found"));
  for (const item of medical.pump_candidates || []) {
    const line = el("p", `${item.page}ページ ${item.label}: ${item.raw_value || "値なし"}`, "ocr-found");
    if (item.status === "needs_review") line.append(" ", chip("要確認", "warn"));
    entry.append(line);
  }
  return entry;
}
