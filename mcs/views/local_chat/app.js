"use strict";
// App shell: state, page frame, patient list and selection, the timeline and the post detail. Needs ui_kit.js; init runs in boot.js.
const state = {startupHash: globalThis.location?.hash || "", patients: [], patientPage: {q: "", cursor: null}, patientListError: null, project: null, lastProject: null, sections: [["", "タイムライン"]], query: "", panel: "", panelPage: 0, generation: null, snapshotReady: null, awaitingFirstSnapshot: false, mainRequest: 0, detailRequest: 0, navRequest: 0, postLookup: null, patientRequest: 0, contextRequest: 0, sideRequest: 0, sideProject: null, countRequest: 0, countBox: null, countNotes: null, openPatient: null, listOpener: null, detailOpener: null, detailReturn: null, detailProject: null, onSelect: null, onSearch: null};
// The parts of the patient view that read on their own: the main column, the background, the heading counts and the side rail.
const sectionReads = {main: sectionRuntime(state, "mainRequest"), context: sectionRuntime(state, "contextRequest"),
  counts: sectionRuntime(state, "countRequest"), side: sectionRuntime(state, "sideRequest")};
const INITIAL_SNAPSHOT_NOTE = "初回のMCS収集が完了すると、ここにMCSの投稿や確認項目が表示されます（在宅台帳の患者登録や訪問予定はそのまま使えます）。";
function initialSnapshotPending() {
  const ready = typeof hc !== "undefined" && typeof hc.snapshotReady === "boolean" ? hc.snapshotReady : state.snapshotReady;
  return ready === false && !state.generation;
}
const subjectLabels = {patient: "本人", family: "家族", other: "他者", unspecified: "本人か家族か未判定"};
const followupKindFallback = {urgent: "緊急", request: "依頼", unanswered: "返信記録なし", silence: "沈黙", unusual: "いつもと違う", handoff: "伝達の確認", unknown_resident: "入居者不明", rx_deadline: "処方の期限", acceptance: "受け入れ待ち", work: "作業"};
function followupKindLabel(kind) {
  return (typeof hc === "undefined" ? null : hc.vocabulary)?.followup_kinds?.[kind] || followupKindFallback[kind] || kind;
}
const acquisitionFallback = {not_fetched: "未取得", fetch_failed: "取得失敗", pending: "判定中"};
function acquisitionLabel(state) {
  return (typeof hc === "undefined" ? null : hc.vocabulary)?.acquisition_states?.[state] || acquisitionFallback[state] || state;
}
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
function dismissDirectoryReturn() {
  $("directory-return")?.remove();
}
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
// The element that scrolls the main column: the column itself, or the page on phones where the page scrolls.
function scroller(panel = $("timeline-panel"), page = document.scrollingElement || document.documentElement) {
  const style = globalThis.getComputedStyle?.(panel);
  return !style || /auto|scroll/.test(style.overflowY) ? panel : page;
}
// ``base`` with the collection observation of ``source``; one ``source`` does not carry is cleared, not kept.
function withCollection(base, source) {
  const {collection_state, run_state, run_at, missing_rooms, review_rooms} = source;
  return {...base, collection_state, run_state, run_at, missing_rooms, review_rooms};
}
async function api(kind, values = {}, {ifNoneMatch = "", onEtag = null, signal = null, checkSnapshot = null} = {}) {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(values)) if (value != null && value !== "") params.set(key, value);
  // Browser errors (offline, a stopped server, a non-JSON reply) are worded for the reader, not passed through.
  let reply, data;
  let fetchOpts;
  if (ifNoneMatch || signal) {
    fetchOpts = {};
    if (ifNoneMatch) fetchOpts.headers = {"If-None-Match": ifNoneMatch};
    if (signal) fetchOpts.signal = signal;
  }
  if (kind === "search-all" && params.has("group")) {
    // Never place a care-board query in the URL, the service's access record or a referrer.
    params.delete("q");
    fetchOpts ||= {};
    fetchOpts.headers = {...fetchOpts.headers, "X-MCS-Search": encodeURIComponent(values.q)};
  }
  try {reply = await workspaceFetch(`api/${kind}?${params}`, fetchOpts);}
  catch (err) {
    if (err?.name === "AbortError" || err?.name === "TimeoutError") throw err;
    // The connection band says it is waiting and retries; each place offers its own way to read again.
    throw Object.assign(new Error("通信できませんでした。電波やネットワークの状態を確かめてください。"), {code: "connection_failed"});
  }
  if (reply.status === 304) return null;
  if (onEtag) onEtag(reply.headers?.get?.("ETag") || "");
  // ``status`` marks an error the server (or a proxy in front of it) answered, unlike a failed connection.
  try {data = await reply.json();}
  catch (err) {
    // Cancelling a read is separate from losing the body after the server has already rejected it.
    if (err?.name === "AbortError" || signal?.aborted) throw signal?.reason || err;
    if (err?.name !== "SyntaxError") {
      // The header already reached reachServer as a success, so the band never starts retrying otherwise.
      connectionFailed(true);
      const failure = Object.assign(new Error("通信できませんでした。電波やネットワークの状態を確かめてください。"), {code: "connection_failed"});
      if (reply.status >= 400) failure.status = reply.status;
      throw failure;
    }
    throw Object.assign(new Error("サーバーの応答を読み取れませんでした。「更新」を押してください。"), {status: reply.status});
  }
  if (signal?.aborted) throw signal.reason || new DOMException("Read cancelled", "AbortError");
  if (kind === "session" && reply.ok) noteServerBuild(data?.build);
  if (!reply.ok) {
    // Only the server's first-day answers mean "wait for the first collection"; closing_unavailable is a ledger fault.
    const pending = data.error === "closing_not_ready" || (initialSnapshotPending() && data.error === "snapshot_unavailable");
    const message = pending ? INITIAL_SNAPSHOT_NOTE : (errorTexts[data.error] || "データを表示できません。保存データと閲覧範囲を確認してください。");
    throw Object.assign(new Error(message), {code: data.error, status: reply.status, initialSnapshotPending: pending});
  }
  if (kind === "session" && typeof data.snapshot_ready === "boolean") {
    state.snapshotReady = data.snapshot_ready;
    // Remembered until a generation is seen, so whichever check sees the first publish, the probe still runs.
    if (data.snapshot_ready === false && !state.generation) state.awaitingFirstSnapshot = true;
    if (typeof hc !== "undefined") hc.snapshotReady = data.snapshot_ready;
  }
  if (!data.snapshot) return data;
  // A late first read can otherwise choose the generation for an entirely different screen.
  checkSnapshot?.(data);
  if (state.generation && data.snapshot.generation_id !== state.generation) {
    throw Object.assign(new Error(errorTexts.cursor_scope_or_generation_changed), {code: "cursor_scope_or_generation_changed"});
  }
  state.generation = data.snapshot.generation_id; state.snapshotAt = data.snapshot.generated_at;
  state.snapshotReady = true; state.awaitingFirstSnapshot = false;
  if (typeof hc !== "undefined") hc.snapshotReady = true;
  if (Array.isArray(data.warnings)) state.snapshotWarnings = data.warnings;
  // The collection/analysis freshness the answer carries belongs to its snapshot generation.
  // The answer itself can be older than what the generation probe has since brought (a failed
  // collection publishes no new generation, and the probe then answers 304 until the state moves):
  // never let it set the collection state back. ``run_at`` is the server's own ordering of collection
  // observations, so an answer without a finite one carries no newer collection observation either.
  if (data.pipeline && typeof data.pipeline === "object") state.pipeline = latestPipeline(data.pipeline);
  snapshotNote();
  return data;
}
function latestPipeline(incoming) {
  const current = state.pipeline, older = Number.isFinite(current?.run_at) &&
    !(Number.isFinite(incoming.run_at) && incoming.run_at >= current.run_at);
  return older ? withCollection(incoming, current) : incoming;
}
const errorTexts = {
  snapshot_unavailable: "保存データを読み込めません。少し待ってからもう一度お試しください。",
  access_log_unavailable: "閲覧記録を保存できません。管理者に連絡してください。",
  screen_changed: "画面の接続情報を確認できませんでした。接続を確かめて「更新」を押してください。",
  cursor_scope_or_generation_changed: "表示内容が変わりました。「更新」を押してください。",
  bad_search_filter: "検索の条件を読み取れませんでした。「残薬 資料:添付」「訪問 開始:2026-01-01」のように、語句と条件を空白で区切ってください。",
  search_cursor_invalid: "検索の続きの位置が使えなくなりました。もう一度検索してください。",
  search_query_empty: "検索する語句を入れてください。資料: 分類: 開始: 終了: は絞り込みの指定なので、それだけでは検索できません。",
  config_unreadable: "設定を読み取れないため表示できません。",
  read_timeout: "読み込みに時間がかかっています。少し待ってから「更新」を押してください。",
  project_not_allowed: "この患者を見る権限がありません。必要なら管理者に担当の追加を依頼してください。",
  admin_required: "この操作は管理者だけができます。",
};
const warningLabels = {
  history_completeness_unverified: "MCS の履歴をすべて取得できたかは確認できていません。",
  snapshot_may_lag_live_state: "MCS の現在の状態より遅れている場合があります。",
};
function ageText(seconds) {
  const minutes = Math.floor(Math.max(0, seconds) / 60);
  return minutes < 1 ? "1分以内" : minutes < 60 ? `${minutes}分前` : minutes < 48 * 60 ? `${Math.floor(minutes / 60)}時間前` : `${Math.floor(minutes / 1440)}日前`;
}
// The band says the shown data is older than normal running ever leaves it. An unchanged ledger is
// still republished hourly (maintenance.SNAPSHOT_MAX_AGE_S, checked each 10-minute tick), so the
// band waits that hour plus two ticks, the same age as health_report.SNAPSHOT_STALE_WARN_S.
// The 30 minutes on the refresh control only marks the button and never raises the band.
const STALE_BAND_S = 3600 + 2 * 600;
function staleBand() {
  return el("p", null, "stale-band", {role: "status", hidden: true});
}
// Where a new arrival is stuck: the collection (MCS取得), the analysis (要約などの処理) or the
// screen's own data (表示データ). Only trouble raises a line; a healthy pipeline shows nothing.
// Each line says what happened, what the shown posts may lack, and what to do.
function pipelineTroubles() {
  const p = state.pipeline;
  if (!p || typeof p !== "object") return [];
  const out = [];
  const at = time => Number.isFinite(time) ?
    fmt(time, {month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit"}) : "";
  const add = (kind, text) => out.push({kind, text});
  const review = Number.isInteger(p.review_rooms) && p.review_rooms > 0;
  const last = p.collected_at ? `（最終取得 ${at(p.collected_at)}）` : "";
  if (p.collection_state === "failed") {
    add("failed", `MCSの取得に失敗しています${last}。${last ? "それより後の" : "新しい"}投稿は、表示されていない場合があります。急ぎの内容はMCSで確認してください。`);
  } else if (p.collection_state === "rechecking") {
    const n = Number.isInteger(p.missing_rooms) && p.missing_rooms > 0 ? `${p.missing_rooms}件` : "";
    add("rechecking", `MCSの一覧から外れた部屋が${n}あり、再確認しています。${review ? "" : "ほかの部屋は取得できています。"}外れた部屋の新しい投稿は、MCSで確認してください。`);
  } else if (p.collection_state === "partial") {
    add("partial", `MCSの一部の部屋を取得できていません${last}。その部屋の新しい投稿は、表示されていない場合があります。急ぎの内容はMCSで確認してください。`);
  }
  if (review) {
    add("review", `再確認後も未取得の部屋が${p.review_rooms}件あります。この部屋の新しい投稿は、自動では取得されません。MCSで参加状況を確認してください。`);
  }
  if (p.analysis_state === "attention") {
    add("analysis-attention", "要約などの処理で失敗または状態不明のものがあります。本文は投稿から開けます。");
  } else if (p.analysis_state === "busy" && p.analysis_pending > 0 && Number.isFinite(p.analysis_oldest_age_s) && p.analysis_oldest_age_s > 2 * 3600) {
    // A disabled analysis still reports what waited before it stopped; that is no stall.
    add("analysis-stalled", `要約などの処理が滞留しています（最長${ageText(p.analysis_oldest_age_s)}）。本文は投稿から開けます。`);
  }
  return out;
}
const pipelineWarnings = () => pipelineTroubles().map(trouble => trouble.text);
function syncStaleBands(ageSeconds) {
  // The list's band leads its controls, which move with the list between the sidebar and the directory.
  const list = $("directory-tools");
  if (list && !list.querySelector(".stale-band")) list.prepend(staleBand());
  const text = Number.isFinite(ageSeconds) && ageSeconds > STALE_BAND_S
    ? `表示は${ageText(ageSeconds)}のものです。新着なしとは限りません。` : "";
  for (const band of [$("reader-age"), ...(list?.querySelectorAll(".stale-band") || []), ...($("panel-view")?.querySelectorAll(".stale-band") || [])]) {
    if (!band) continue;
    if (band.textContent !== text) band.textContent = text;
    band.hidden = !text;
  }
}
// A reader may close the band. It stays closed for the same kinds of trouble (whatever their times and
// counts) and comes back when another kind appears or after a day, so a lasting fault is not
// forgotten. The close lives in this page only: the care board keeps nothing in browser storage, so a
// reload (or the next person on a shared PC opening the page) shows the band again.
const PIPELINE_DISMISS_MS = 24 * 3600 * 1000;
let pipelineDismissed = null;
const pipelineTroubleKey = () => pipelineTroubles().map(trouble => trouble.kind).join("|");
function dismissPipelineBand() {
  const key = pipelineTroubleKey();
  if (!key) return;
  pipelineDismissed = {key, at: Date.now()};
  syncPipelineBand();
}
function pipelineBandClosed() {
  if (!pipelineDismissed) return false;
  if (pipelineDismissed.key === pipelineTroubleKey() && Date.now() - pipelineDismissed.at < PIPELINE_DISMISS_MS) return true;
  // The trouble changed (or the day passed): the close is spent, so a later return to the same
  // combination shows the band until the reader closes it again.
  pipelineDismissed = null;
  return false;
}
function syncPipelineBand() {
  // Pipeline trouble belongs to the snapshot as a whole, not to one list. Keep it in the
  // workspace itself: a phone reading one chat column hides the sidebar and often the header.
  const band = $("pipeline-band");
  if (!band) return;
  const text$ = $("pipeline-band-text") || band;
  // A confirmed recovery ends the dismissal. An in-flight generation change
  // briefly has no status at all and must not be mistaken for recovery.
  const closed = state.pipeline && pipelineBandClosed();
  const text = !closed ? pipelineWarnings().join("\n") : "";
  if (text$.textContent !== text) text$.textContent = text;
  const close = $("pipeline-band-close");
  if (close && !close.onclick) close.onclick = dismissPipelineBand;
  const rooms = $("pipeline-band-rooms"), system = $("pipeline-band-system");
  if (rooms && system) {
    rooms.onclick ||= () => setScreen("today", {focusUncounted: true}).catch(fail);
    system.onclick ||= () => openMenuScreen("office", {section: "system"});
    rooms.hidden = !["incomplete_rooms", "missing_rooms", "review_rooms"].some(key => state.pipeline?.[key] > 0);
    system.hidden = typeof hcScreens === "undefined" || !hcScreens.definition("office");
  }
  const wasShown = !band.hidden, focused = [close, rooms, system].find(node => node && node === document.activeElement);
  band.hidden = !text;
  // Hiding a focused control moves focus to the workspace heading rather than to the page top.
  if (wasShown && focused && (band.hidden || focused.hidden)) $("patient-name")?.focus?.();
}
// Keep freshness warnings on the refresh control. Format the full timestamp and
// coverage notes only for a reader who has opened the patient background.
function snapshotNote() {
  refreshDayHeadings();
  $("panel-view")?.querySelector(".today-visit-line")?.updateVisit?.();
  const ageSeconds = state.snapshotAt == null ? null : Date.now() / 1000 - state.snapshotAt;
  syncStaleBands(ageSeconds);
  syncPipelineBand();
  const refresh = $("refresh"), stale = ageSeconds > 30 * 60;
  if (!refresh) return;
  refresh.classList.toggle("stale", stale);
  if (stale && (document.body.dataset.view === "mcs" || document.body.dataset.mode === "chats")) refresh.setAttribute("aria-description", `表示データは${ageText(ageSeconds)}のものです。`);
  else refresh.removeAttribute("aria-description");
  if (ageSeconds == null) return;
  const details = $("patient-context").querySelector(".context-records");
  if (!details?.open) return;
  const note = details.querySelector(".context-data-time");
  if (!note) return;
  const at = fmt(state.snapshotAt, {year: "numeric", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit"});
  const warnings = (state.snapshotWarnings || []).map(code => warningLabels[code] || `保存データに注意事項があります（${code}）。`);
  const text = [`表示データ　${at} JST（${ageText(ageSeconds)}）`, ...warnings].join("\n");
  if (note.textContent !== text) note.textContent = text;
}
globalThis.setInterval?.(snapshotNote, 60000);
// The generation probe is the only periodic snapshot read: it carries no patient data and, when neither the generation nor
// its status line changed, the server answers 304. A changed generation refreshes only the open snapshot-backed place; a
// changed status line alone (a failed collection publishes no new generation) only redraws the pipeline band.
// The notification poll (notifications.js) is the other periodic read, only while a signed-in staff member's notifications
// are on: every 15 s while the reader is active, less often when idle or in the background.
let pendingSnapshotGeneration = null, generationCheckBusy = false, generationCheckRunning = null;
// The validator of the last probe answer for the shown generation, status line included.
let shownGenerationTag = null;
async function generationProbe({readOnly = false} = {}) {
  let data, tag = "";
  const asked = state.generation;
  try {
    data = await api("generation", {}, {
      ifNoneMatch: asked ? (shownGenerationTag?.generation === asked ? shownGenerationTag.tag : `"${asked}"`) : "",
      onEtag: value => {tag = value;},
      signal: globalThis.AbortSignal?.timeout ? AbortSignal.timeout(15000) : null,
    });
  } catch (error) {
    if (error?.name === "AbortError" || error?.name === "TimeoutError") throw new Error("generation_unavailable");
    throw error;
  }
  if (data === null) return null;
  if (!data?.generation_id) throw new Error("generation_unavailable");
  if (readOnly) return data;
  // Same generation, newer status line: only the band follows; nothing the reader holds moves.
  // A newer generation keeps no validator until it is adopted, so the probe keeps reporting it.
  if (asked && data.generation_id === asked && state.generation === asked) {
    if (tag) shownGenerationTag = {generation: asked, tag};
    if (data.pipeline && typeof data.pipeline === "object") {
      state.pipeline = data.pipeline;
      syncPipelineBand();
    }
  } else if (asked && data.generation_id !== asked && state.generation === asked && state.pipeline
             && data.pipeline && typeof data.pipeline === "object"
             && ["ok", "partial", "rechecking", "failed"].includes(data.pipeline.collection_state)) {
    // A newer generation is held back (the reader is in older posts). Rechecks and
    // rooms awaiting review can change without a collection failure. The
    // shown data's own facts (times, rooms, analysis) stay those of the shown generation until adopted.
    state.pipeline = withCollection(state.pipeline, data.pipeline);
    syncPipelineBand();
  }
  return data;
}
function dirtyInput(input) {
  if (input.type === "checkbox" || input.type === "radio") return input.checked !== input.defaultChecked;
  if (input.tagName?.toLowerCase() === "select") {
    // A single select without a selected attribute initially chooses the first enabled option.
    const options = [...input.options];
    const initial = !input.multiple && !options.some(option => option.defaultSelected) && options.find(option => !option.disabled);
    return options.some(option => option.selected !== (option.defaultSelected || option === initial));
  }
  return input.value !== input.defaultValue;
}
function markSnapshotInput(event) {
  const input = event.target;
  if (input?.matches?.("input, textarea, select")) input.dataset.snapshotDirty = "1";
}
document.addEventListener?.("input", markSnapshotInput, true);
document.addEventListener?.("change", markSnapshotInput, true);
function snapshotEditing() {
  if (document.querySelector?.(".action-review") || (!$("panel-view").hidden && $("panel-view").querySelector(".request-form"))) return true;
  return [...document.querySelectorAll("#panel-view input, #panel-view textarea, #panel-view select")]
    .some(input => input.dataset.snapshotDirty === "1" && dirtyInput(input));
}
// Do not tear down the reader's position, keyboard focus, selection or an open
// decision. The small generation check can still run without requesting any rows.
function readingSnapshot() {
  if (snapshotEditing() || $("detail").classList.contains("open") || document.body.classList.contains("list-open")) return true;
  if (document.querySelector?.(".round-screen, .context-records[open], .post-original[open], .zone-fold[open], .stamp-actors[open], .stamp-unavailable[open], .stamp-restriction[open], .stamp-picker:focus-within, .today-history[open], .hc-acked-notices:not([hidden]), [data-keep-snapshot]")) return true;
  if (globalThis.getSelection?.()?.isCollapsed === false) return true;
  const active = document.activeElement;
  if (active && active !== $("patient-name") && [$("workspace"), $("sidebar")].some(area => area.contains(active))) return true;
  const panel = scroller();
  if (hc.mode !== "patients" || hc.patientView !== "mcs") return panel.scrollTop > 2;
  if (!state.project || state.query || state.panel || $("message-search").value || $("patients").scrollTop > 2) return true;
  return panel.scrollHeight - panel.clientHeight - panel.scrollTop > 2;
}
function pendingSnapshot(latest) {
  pendingSnapshotGeneration = latest;
  if (latest) dismissDirectoryReturn();
  $("snapshot-update").hidden = !latest;
  $("refresh-label").hidden = Boolean(latest);
  $("refresh").title = latest ? "新しい内容があります。表示を更新する" : "公開済みの内容で表示を更新する";
}
// Use a single generation for the whole screen. Reuse the normal entry point so
// identity, access checks, and the rows under a heading cannot age independently.
function usePendingSnapshot() {
  if (!pendingSnapshotGeneration) return;
  state.generation = pendingSnapshotGeneration.generation_id;
  state.snapshotAt = pendingSnapshotGeneration.generated_at;
  state.snapshotWarnings = [];
  // The freshness facts belong to a generation. The probe that found this one brought its own; without them
  // (an older server) the next read names them again.
  const {pipeline} = pendingSnapshotGeneration;
  state.pipeline = pipeline && typeof pipeline === "object" ? latestPipeline(pipeline) : null;
  pendingSnapshot(null);
  snapshotNote();
  // The chat deck forgets the previous generation's cursors and closed columns; saved posts stay as references.
  if (typeof chatCheckEpoch === "function") chatCheckEpoch();
}
const snapshotPollPaused = () => document.hidden || (hc.resident && globalThis.navigator?.onLine === false);
async function checkSnapshotGeneration() {
  if (generationCheckRunning) return generationCheckRunning;
  if (generationCheckBusy || snapshotPollPaused() || (!state.generation && !hc.resident)) return;
  generationCheckBusy = true;
  generationCheckRunning = (async () => {
    const initial = state.generation, screen = hc.view;
    let adopt = false;
    try {
      // A staff member can be working only in the ledger, with no snapshot open yet.
      if (!initial) {
        if (!await checkResidentSession() || !state.awaitingFirstSnapshot || state.snapshotReady !== true) return;
      }
      const latest = await generationProbe();
      if (state.generation !== initial) return;
      if (!latest || latest.generation_id === initial) {pendingSnapshot(null); return;}
      // A failed or empty probe keeps waiting, so the next tick tries again.
      if (!initial) state.awaitingFirstSnapshot = false;
      pendingSnapshot(latest);
      if (typeof pollNotifications === "function") pollNotifications({force: true});
      if (document.hidden || screen !== hc.view || readingSnapshot()) return;
      adopt = true;
    } catch {
      // A failed probe cannot replace open data. The next tick uses the current ETag.
      return;
    } finally {
      // The probe ends here. The screen reads below run outside the busy window,
      // so a check they start never waits on the very run that started them.
      generationCheckBusy = false;
      generationCheckRunning = null;
    }
    if (!adopt) return;
    try {
      if (hc.mode === "today" || hc.mode === "summary") await setScreen(hc.mode);
      else if (hc.mode === "patients" && hc.patientView === "mcs") {
        await setScreen("patients", {view: "mcs", project: state.project});
      }
      // A ledger-backed screen stays put. The next full navigation can take the update.
    } catch { /* the next probe or the reader's own retry reads again */ }
  })();
  return generationCheckRunning;
}
const pollSnapshotGeneration = async () => {
  const screen = hc.view;
  if (!document.hidden) refreshDayHeadings();
  await checkSnapshotGeneration();
  const current = () => screen === hc.view && hc.mode === "chats" && !snapshotPollPaused();
  if (!current()) return;
  if (pendingSnapshotGeneration && typeof refreshPublishedChat === "function") {
    await refreshPublishedChat();
  }
  // Columns whose first page failed while the screen was away read again on return.
  if (current() && typeof chatRetryFailedVisible === "function") chatRetryFailedVisible();
};
globalThis.setInterval?.(pollSnapshotGeneration, 60000);
document.addEventListener?.("visibilitychange", () => {
  if (!document.hidden) {snapshotNote(); pollSnapshotGeneration();}
});
globalThis.addEventListener?.("online", () => {if (!document.hidden) pollSnapshotGeneration();});
// A window focus without a visibility change (a second monitor, the app switcher) is the
// same return: the cheap probe decides whether anything reads again.
globalThis.addEventListener?.("focus", () => {if (!document.hidden) pollSnapshotGeneration();});
// The room's own heading (same names carry facility and ID; group rooms their group name).
const patientTitle = patient => patient.is_group && !patient.group_name && patient.patient_name
  ? patient.patient_name : patient.heading || patient.patient_name || `患者 ${patient.project_id}`;
// The first ID opens the channel. Every action still names the exact source of the post.
function channelIds(patient) {
  // The server omits the key for a single room. A key that is present carries the pair,
  // so a falsy non-array value there is a corrupt answer, not an omitted one.
  if (!patient || !Object.hasOwn(patient, "project_ids")) return patient?.project_id == null ? [] : [patient.project_id];
  const ids = patient.project_ids;
  if (!Array.isArray(ids) || ids.length !== 2 || ids[0] !== patient.project_id || ids[0] === ids[1] ||
      !ids.every(id => Number.isSafeInteger(id) && id > 0)) return [];
  return ids;
}
function sameChannel(a, b) {
  const ids = channelIds(a), other = channelIds(b);
  return ids.length > 0 && ids.length === other.length && ids.every((id, index) => id === other[index]);
}
function currentChannel() {
  return state.openPatient?.project_id === state.project ? state.openPatient : {project_id: state.project};
}
function inCurrentChannel(project) {
  // The chat feed shows every in-scope room at once; there the channel check is the scope check.
  return channelIds(currentChannel()).includes(project)
    || typeof hc !== "undefined" && hc.mode === "chats" && scopeAllowsProject(project);
}
function visibleChannel(row) {
  const ids = channelIds(row);
  return ids.length > 0 && ids.every(id => Number.isSafeInteger(id) && id > 0 && scopeAllowsProject(id));
}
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
const mcsIds = patient => "MCS ID " + channelIds(patient).join(" / ");
const roomSource = row => ({medical: "医療者側", patient: "患者側"})[row.room_kind] || "";
const postFacilityMatch = row => row.facility_affiliation_match === true && row.organization && row.body_state === "full"
  ? chip("投稿時の所属が施設の登録と一致", "muted") : null;
// A thread read can omit the name that its card supplied. Carry only the label, never the access route.
function namedPost(row, source) {
  return !row.patient_name && source?.patient_name && source.project_id === row.project_id ?
    {...row, patient_name: source.patient_name} : row;
}
function postPatient(row, room) {
  const belongs = patient => patient && channelIds(patient).includes(row.project_id) && (patient.heading || patient.patient_name);
  if (belongs(room)) return room;
  if (belongs(state.openPatient)) return state.openPatient;
  return row.patient_name ? {project_id: row.project_id, patient_name: row.patient_name} : null;
}
function patientIdentity(project, patient = state.openPatient) {
  const name = channelIds(patient).includes(project) ? (patient.heading || patient.patient_name) : "";
  return [name, `MCS ID ${project}`].filter(Boolean).join("　");
}
// Facility and group names, unless the heading already carries them.
const placeNames = patient => [patient.station_name, patient.group_name].filter(name => name && !patientTitle(patient).includes(name));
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
// The open patient survives 「更新」 (a page reload) through the address hash, not browser storage.
function hashParams() {return new URLSearchParams((printReturn?.hash ?? globalThis.location?.hash ?? "").replace(/^#/, ""));}
function writeHashParams(params, {push = false} = {}) {
  const text = params.toString(), hash = text ? `#${text}` : "";
  if (printReturn) {printReturn.hash = hash; return;}
  const base = `${globalThis.location?.pathname || ""}${globalThis.location?.search || ""}`;
  const next = hash || base || "./";
  const method = push && globalThis.history?.pushState ? "pushState" : "replaceState";
  if (globalThis.history?.[method]) {
    if (push && (globalThis.location?.hash || "") === hash) return;
    globalThis.history[method](null, "", next);
  } else if (globalThis.location) globalThis.location.hash = hash;
}
function startupHashParams() {return new URLSearchParams(state.startupHash.replace(/^#/, ""));}
function linkedId(params, key) {
  const values = params.getAll(key), id = Number(values[0]);
  return values.length === 1 && /^\d+$/.test(values[0]) && Number.isSafeInteger(id) && id > 0 ? id : null;
}
function rememberedId() {return linkedId(hashParams(), "project");}
function scopeParams(values = {}) {
  if (typeof hc !== "undefined" && hc.enabled && hc.scope !== "all") {
    values.scope = hc.scope;
    if (hc.actor != null) values.actor = hc.actor;
  }
  return values;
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
// The primary read can fail or be superseded before this page is needed. Capture rejection now
// and only surface it to the operation that actually displays the page.
const pendingPage = read => read.then(page => ({page}), error => ({error}));
let patientListRead = null, listedQuery = null;
function samePatientQuery(value) {
  return value === $("patient-search").value.trim() && !!state.patientPage.partial_id === partialPatientId(value);
}
function stopPatientListRead({keepQuery = false} = {}) {
  patientListRead?.controller?.abort();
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
  stopPatientListRead({keepQuery: more});
  const controller = globalThis.AbortController ? new AbortController() : null;
  const read = patientListRead = {controller, live, submitted: false};
  const request = ++state.patientRequest;
  const current = () => request === state.patientRequest && !controller?.signal.aborted && !closingSession;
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
    const page = await api("patients", scopeParams(params), {signal: controller?.signal});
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
let detailReads = null;
function resetDetail() {
  // Whatever closes or replaces the detail drops the way back; only the reader's own closing uses it.
  state.detailReturn = null;
  $("detail").querySelector(".care-search-back")?.remove();
  state.detailProject = null;
  state.detailPatient = null;
  state.detailReader = null;
  ++state.detailRequest;
  stopPostLookup();
  detailReads?.abort();
  detailReads = null;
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
  resetDetail();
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
// Only the selected patient's GETs belong to this lifetime. List paging, edits and screen-wide
// reads stay independent. Keep the request counters too: a response can win the abort race.
let patientReads = null;
function stopPatientReads() {
  state.observationReader = null;
  clearPostSearch();
  patientReads?.controller.abort();
  patientReads = null;
}
const selectionPause = () => new Promise(resolve => setTimeout(resolve, 50));
function startPatientReads({defer = true} = {}) {
  const interrupted = defer && patientReads?.pending;
  stopPatientReads();
  if (globalThis.AbortController) {
    // A new click normally starts at once. During rapid switching, give the next click a
    // chance to supersede this one before starting another group of server-side reads.
    patientReads = {controller: new AbortController(), pending: 0, ready: interrupted ? selectionPause() : null};
  }
}
// Merging two signals registers a forwarding listener on each source. ``once`` drops a listener
// only when that source aborts; a long-lived source (the selected patient's) would otherwise
// collect one listener per finished read until it aborts. release() drops both registrations
// while either abort still propagates to the merged signal during the read.
function combineSignals(first, second) {
  const none = () => {};
  if (!first) return {signal: second || null, release: none};
  if (!second || first === second) return {signal: first, release: none};
  if (!globalThis.AbortController) return {signal: first, release: none};
  const controller = new AbortController();
  if (first.aborted) {controller.abort(first.reason); return {signal: controller.signal, release: none};}
  if (second.aborted) {controller.abort(second.reason); return {signal: controller.signal, release: none};}
  const forwardFirst = () => controller.abort(first.reason);
  const forwardSecond = () => controller.abort(second.reason);
  first.addEventListener?.("abort", forwardFirst, {once: true});
  second.addEventListener?.("abort", forwardSecond, {once: true});
  return {signal: controller.signal, release: () => {
    first.removeEventListener?.("abort", forwardFirst);
    second.removeEventListener?.("abort", forwardSecond);
  }};
}
async function patientApi(kind, values, signal = null, checkSnapshot = null) {
  const reads = patientReads;
  const merged = combineSignals(reads?.controller.signal, signal);
  if (!reads) return api(kind, values, {signal: merged.signal, checkSnapshot});
  ++reads.pending;
  try {
    if (reads.ready) await reads.ready;
    if (merged.signal?.aborted || closingSession) throw merged.signal?.reason || new DOMException("Patient changed", "AbortError");
    return await api(kind, values, {signal: merged.signal, checkSnapshot});
  } finally {
    merged.release();
    --reads.pending;
  }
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
// On a short screen the page scrolls under the patient heading. In a tall
// window the timeline has its own scroll area below the patient background.
function patientHeadingHeight() {
  if (document.body.classList.contains("short-directory") && getComputedStyle($("page-head")).position === "static") return 0;
  const bar = $("view-bar"), sub = $("page-sub");
  if (sub.classList.contains("pinned")) return parseFloat(getComputedStyle(sub).top) + sub.offsetHeight;
  const site = document.body.classList.contains("pin-site") ? $("site-header").offsetHeight : 0;
  return site + $("page-head").getBoundingClientRect().height + (bar.classList.contains("pinned") ? bar.offsetHeight : 0);
}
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
function showLatestPost() {
  const panel = scroller();
  panel.scrollTop = panel.scrollHeight;
  // Start a long post at the sender and date, even when its end falls below the fold.
  const start = postStart(panel, $("timeline").lastElementChild);
  if (start != null && start < 0) panel.scrollTop += start;
}
function atLatestPost(panel, start) {
  return Math.abs(start) < 2 || (start > 0 && panel.scrollHeight - panel.clientHeight - panel.scrollTop < 2);
}
// By the time resize fires the browser has already wrapped the text to its new
// width. Remember the visible item, not the number of pixels from the page top.
function readingAnchor() {
  const timeline = $("timeline"), panel = $("timeline-panel"), scroll = scroller();
  if (scroll.scrollTop < 1 || !document.elementFromPoint) return null;
  const last = !timeline.hidden && timeline.lastElementChild;
  const content = last ? timeline : panel.querySelector(".hc-register");
  if (!content) return null;
  const top = readingEdge(scroll), bounds = content.getBoundingClientRect();
  const latest = last && atLatestPost(scroll, postStart(scroll, last));
  const itemAt = y => document.elementFromPoint(bounds.left + bounds.width / 2, y)?.closest(".post, .ledger-section");
  const item = latest ? last : itemAt(top + 8) || itemAt(top + 44);
  if (!item || !content.contains(item)) return null;
  const rect = item.getBoundingClientRect(), offset = rect.top - top;
  // Preserve progress within long posts. A gap above an item stays in pixels.
  const fraction = offset < 0 && rect.height ? offset / rect.height : 0;
  return {item, request: state.mainRequest, latest, offset, fraction};
}
function restoreReadingAnchor(anchor) {
  if (document.querySelector('dialog[open], [aria-modal="true"]')) return;
  const focus = document.activeElement;
  if (focus?.matches("input, select, textarea, [contenteditable]")) {
    if ($("timeline-panel").contains(focus)) focus.scrollIntoView({block: "nearest", inline: "nearest"});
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
  const last = !timeline.hidden && timeline.lastElementChild;
  if (!last?.getBoundingClientRect) return change();
  const panel = scroller(), start = postStart(panel, last);
  const latest = atLatestPost(panel, start);
  const reading = postStart(panel, timeline) <= 0;
  change();
  if (latest) showLatestPost();
  else if (reading) {
    const next = scroller();
    next.scrollTop += postStart(next, last) - start;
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
  const role = [row.profession, !chatCard && row.organization].filter(Boolean).join(" · ");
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
  if (chatCard && row.organization) footer.append(el("span", "所属　" + row.organization, "post-organization"));
  if (original && !detailed) footer.append(original);
  else content.append(original || body);
  if (detailed && row.urgency) content.append(...urgencyDetail(row.urgency));
  if (!detailed) {
    const showDetail = (action, label, focusAttachments = false) => {
      action.type = "button";
      action.setAttribute("aria-label", `${label}（${name}、${postTime(row.posted_at_ts)}、投稿 ${row.message_id}）`);
      action.setAttribute("aria-controls", "detail");
      action.setAttribute("aria-expanded", "false");
      action.onclick = () => openDetail(row, {sheet, opener: action, focusAttachments});
      footer.append(action);
    };
    const detailLabel = `詳細・返信${row.stored_replies ? ` ${row.stored_replies}件` : ""}`;
    showDetail(el("button", inlineThread ? "詳細" : detailLabel, "reply-link"), detailLabel);
    const files = row.body_state !== "deleted" && attachmentChip(row.attachments, row.attachments_ocr, true);
    if (files) {
      files.classList.add("post-primary");
      showDetail(files, files.textContent + "の状態を開く", true);
    }
    if (row.parent_id && !inlineThread) footer.append(chip(searchResult ? "返信の検索結果" : "返信", "info"));
    const latest = lastReplyChip(row.last_reply, row.reply_count, row.stored_replies);
    if (latest) footer.append(latest);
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
function lastReplyChip(reply, total, stored) {
  if (!reply) return null;
  const who = [reply.sender_name ? `${reply.sender_name}${reply.self ? "（自分）" : ""}` : "投稿者未取得", reply.profession].filter(Boolean).join("・");
  const text = `${reply.posted_at_ts == null ? "時刻未取得" : postTime(reply.posted_at_ts)} ${who}`;
  if (reply.complete) return chip(`最新返信 ${text}`, "muted");
  // The server also marks the result incomplete when the count or a timestamp is unknown.
  const reason = !Number.isSafeInteger(total) || !Number.isSafeInteger(stored) ? "返信総数不明" :
    total > stored ? "未取得の返信あり" : "時刻不明の返信あり";
  return chip(`取得済みの返信 ${text}（${reason}）`, "warn");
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
  // Times are when the collector saw the change, not when the author made it; earlier text is not kept.
  const chips = [];
  if (row.change_observed_at != null) chips.push(chip(`変更を検知（取得側の観測 ${postTime(row.change_observed_at)}）`, "info"));
  if (row.deleted_observed_at != null) chips.push(chip(`削除を観測（取得側の観測 ${postTime(row.deleted_observed_at)}）`, "muted"));
  // observed-change lets a folding view (the chat deck's compact density) keep these in sight.
  for (const item of chips) {
    item.title = "MCS の投稿者が変更・削除した時刻ではなく、取得側がそれを見つけた時刻です。以前の本文は保存していません。";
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
function focusPostStart(article) {
  if (!article) return;
  article.tabIndex = -1;
  article.focus({preventScroll: true});
  if (article === $("timeline").lastElementChild) showLatestPost();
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
// just before prepending a page or displaying an error.
function trackEarlierPage(panel, button, first) {
  const start = panel.scrollTop;
  return () => {
    const top = panel.scrollTop, active = document.activeElement;
    const scrolled = Math.abs(top - start) >= 2;
    if (!scrolled && !readerMoved(button)) return null;
    const anchor = !scrolled && active !== document.body && active !== button ? active : first;
    const before = anchor?.getBoundingClientRect?.().top;
    return () => {
      // Scrolling up goes back to the parent post, above the insertion point.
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
  let cursor = null;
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
    status.hidden = more;
    status.classList.toggle("is-loading", !more);
    status.textContent = more ? "" : "投稿を読込中…";
    // WebKit can defer scrolling a focused control until after the request starts.
    // Settle the button first so this movement isn't mistaken for the reader leaving.
    if (more && document.activeElement === older) older.scrollIntoView({block: "nearest", inline: "nearest"});
    const reader = more && trackEarlierPage(scroller(), older, timeline.querySelector(".post"));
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
      let lastDay = null, lastAdded;
      for (const row of chronological(data.items)) {
        const day = postDay(row.posted_at_ts);
        if (day !== lastDay) {fragment.append(el("h2", day, "date-divider")); lastDay = day;}
        lastAdded = post(row, false, room, {sheet});
        fragment.append(lastAdded);
      }
      const restore = more && reader();
      cursor = data.next_cursor;
      if (more) {
        const first = timeline.firstElementChild;
        if (first?.className === "date-divider" && first.textContent === lastDay) first.remove();
        timeline.prepend(fragment);
      } else timeline.replaceChildren(fragment);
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
      else if (lastAdded) focusPostStart(lastAdded);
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
    if (collapse) {info.replaceChildren(); detailPosition(info.initialRow); return;}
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
  thread.append(older, feedback, list);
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
    const reader = cursor ? trackEarlierPage(scrollPanel(), trigger, list.firstElementChild) : null;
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
      for (const reply of chronological(page.items)) {
        if (reply.project_id !== project || reply.parent_id !== source.message_id) throw new Error("item_not_found");
        if (reply.message_id === selectedId) continue;
        const entry = render(reply);
        first ||= entry;
        fragment.append(entry);
      }
      const restore = reader?.();
      if (retry && stillReading()) arrival = first?.firstElementChild || (page.next_cursor ? older : waiting);
      list.prepend(fragment);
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
  const controller = detailReads = globalThis.AbortController ? new AbortController() : null;
  const read = (kind, params) => (sheet ? sheet.read : patientApi)(kind, params, controller?.signal);
  const current = () => request === state.detailRequest && sameReader() && linked();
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
    const access = {request, current, project, read, sheet, room: sheet?.room, root: source};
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
  const linked = () => access ? access.current() && source === access.project :
    project === state.project && (project == null || inCurrentChannel(source));
  if (!info || request !== state.detailRequest || !linked()) return;
  const read = access?.read || api;
  const token = info.infoToken = (info.infoToken || 0) + 1;
  const current = () => request === state.detailRequest && linked() && token === info.infoToken && !info.hidden;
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
    if (!withContext) return;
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
