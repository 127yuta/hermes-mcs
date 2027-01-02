"use strict";
// Shared application runtime: core state, sectionRuntime instances, API wrappers, snapshot generation probe,
// channel/scope helpers, and URL hash helpers. Depends only on ui_kit.js and homecare_registry.js.

const state = {
  startupHash: globalThis.location?.hash || "", patients: [], patientPage: {q: "", cursor: null},
  patientListError: null, project: null, lastProject: null, sections: [["", "タイムライン"]], query: "",
  panel: "", panelPage: 0, generation: null, snapshotReady: null, awaitingFirstSnapshot: false,
  mainRequest: 0, detailRequest: 0, navRequest: 0, postLookup: null, patientRequest: 0, contextRequest: 0,
  sideRequest: 0, sideProject: null, countRequest: 0, countBox: null, countNotes: null, openPatient: null,
  listOpener: null, detailOpener: null, detailReturn: null, detailProject: null, onSelect: null, onSearch: null,
};
// The parts of the workspace that read on their own, unified onto sectionRuntime (#1295).
const sectionReads = {
  main: sectionRuntime(state, "mainRequest"),
  context: sectionRuntime(state, "contextRequest"),
  counts: sectionRuntime(state, "countRequest"),
  side: sectionRuntime(state, "sideRequest"),
  patient: sectionRuntime(state, "patientRequest"),
  detail: sectionRuntime(state, "detailRequest"),
  nav: sectionRuntime(state, "navRequest"),
};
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
function acquisitionLabel(value) {
  return (typeof hc === "undefined" ? null : hc.vocabulary)?.acquisition_states?.[value] || acquisitionFallback[value] || value;
}

function dismissDirectoryReturn() {
  $("directory-return")?.remove();
}
function scroller(panel = $("timeline-panel"), page = document.scrollingElement || document.documentElement) {
  const style = globalThis.getComputedStyle?.(panel);
  return !style || /auto|scroll/.test(style.overflowY) ? panel : page;
}
// On a short screen the page scrolls under the patient heading. In a tall
// window the timeline has its own scroll area below the patient background.
// A page heading docked in the first column covers no rows above the content.
function pageHeadingHeight() {
  const head = $("page-head");
  return getComputedStyle(head).gridColumnStart === "1" ? 0 : head.getBoundingClientRect().height;
}
function patientHeadingHeight() {
  if (document.body.classList.contains("short-directory") && getComputedStyle($("page-head")).position === "static") return 0;
  const bar = $("view-bar"), sub = $("page-sub");
  if (sub.classList.contains("pinned")) return parseFloat(getComputedStyle(sub).top) + sub.offsetHeight;
  const site = document.body.classList.contains("pin-site") ? $("site-header").offsetHeight : 0;
  return site + pageHeadingHeight() + (bar.classList.contains("pinned") ? bar.offsetHeight : 0);
}
// True while the reader is where showPanelStart (panels.js) leaves them: at the newest post of a timeline.
// ``shortPage`` also accepts a page too short to bring the panel up to the heading, once it cannot scroll
// further. Only the snapshot check asks for it: a position must never be moved on that ground.
function atPanelStart(shortPage = false) {
  const panel = $("timeline-panel"), scroll = scroller();
  if (scroll === panel || !panel.getBoundingClientRect) return scroll.scrollTop < 2;
  const gap = panel.getBoundingClientRect().top - patientHeadingHeight();
  return Math.abs(gap) < 2 || (shortPage && gap > 0 && scroll.scrollHeight - scroll.clientHeight - scroll.scrollTop < 2);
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
  const recordingSearch = kind === "hc/audio-recordings" && params.has("q");
  if (recordingSearch || (kind === "search-all" && params.has("group"))) {
    // Never place a care-board query in the URL, the service's access record or a referrer.
    params.delete("q");
    if (recordingSearch) params.set("search", "1");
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
const STALE_BAND_S = 3600 + 2 * 600;
function staleBand() {
  return el("p", null, "stale-band", {role: "status", hidden: true});
}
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
    add("analysis-stalled", `要約などの処理が滞留しています（最長${ageText(p.analysis_oldest_age_s)}）。本文は投稿から開けます。`);
  }
  return out;
}
const pipelineWarnings = () => pipelineTroubles().map(trouble => trouble.text);
function syncStaleBands(ageSeconds) {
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
  pipelineDismissed = null;
  return false;
}
function focusScreenHeading() {
  if (document.body.dataset.mode === "chats" && $("page-head").offsetHeight === 0 && state.onFocusChatHeading?.()) return;
  $("patient-name").focus({preventScroll: true});
}
function syncPipelineBand() {
  const band = $("pipeline-band");
  if (!band) return;
  const text$ = $("pipeline-band-text") || band;
  const closed = state.pipeline && pipelineBandClosed();
  const text = !closed ? pipelineWarnings().join("\n") : "";
  if (text$.textContent !== text) text$.textContent = text;
  const close = $("pipeline-band-close");
  if (close && !close.onclick) close.onclick = dismissPipelineBand;
  const rooms = $("pipeline-band-rooms"), system = $("pipeline-band-system");
  // Hiding a focused action can return focus to the document immediately.
  const wasShown = !band.hidden, focused = [close, rooms, system].find(node => node && node === document.activeElement);
  if (rooms && system) {
    rooms.onclick ||= () => setScreen("today", {focusUncounted: true}).catch(fail);
    system.onclick ||= () => openMenuScreen("office", {section: "system"});
    rooms.hidden = !["incomplete_rooms", "missing_rooms", "review_rooms"].some(key => state.pipeline?.[key] > 0);
    system.hidden = typeof hcScreens === "undefined" || !hcScreens.definition("office");
  }
  band.hidden = !text;
  if (wasShown && focused && (band.hidden || focused.hidden)) focusScreenHeading();
}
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

let pendingSnapshotGeneration = null, generationCheckBusy = false, generationCheckRunning = null;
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
  if (asked && data.generation_id === asked && state.generation === asked) {
    if (tag) shownGenerationTag = {generation: asked, tag};
    if (data.pipeline && typeof data.pipeline === "object") {
      state.pipeline = data.pipeline;
      syncPipelineBand();
    }
  } else if (asked && data.generation_id !== asked && state.generation === asked && state.pipeline
             && data.pipeline && typeof data.pipeline === "object"
             && ["ok", "partial", "rechecking", "failed"].includes(data.pipeline.collection_state)) {
    state.pipeline = withCollection(state.pipeline, data.pipeline);
    syncPipelineBand();
  }
  return data;
}
function dirtyInput(input) {
  if (input.type === "checkbox" || input.type === "radio") return input.checked !== input.defaultChecked;
  if (input.tagName?.toLowerCase() === "select") {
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
function readingSnapshot() {
  if (snapshotEditing() || $("detail").classList.contains("open") || document.body.classList.contains("list-open")) return true;
  if (document.querySelector?.(".round-screen, .context-records[open], .post-original[open], .zone-fold[open], .stamp-actors[open], .stamp-unavailable[open], .stamp-restriction[open], .stamp-picker:focus-within, .today-history[open], .hc-acked-notices:not([hidden]), [data-keep-snapshot]")) return true;
  if (globalThis.getSelection?.()?.isCollapsed === false) return true;
  const active = document.activeElement;
  if (active && active !== $("patient-name") && [$("workspace"), $("sidebar")].some(area => area.contains(active))) return true;
  const panel = scroller();
  if (hc.mode !== "patients" || hc.patientView !== "mcs") return panel.scrollTop > 2;
  if (!state.project || state.query || state.panel || $("message-search").value || $("patients").scrollTop > 2) return true;
  // The newest post leads the timeline. Anywhere else, above it or below, the reader stays put:
  // a new snapshot redraws the timeline from its start.
  return !atPanelStart(true);
}
function pendingSnapshot(latest) {
  pendingSnapshotGeneration = latest;
  if (latest) dismissDirectoryReturn();
  $("snapshot-update").hidden = !latest;
  $("refresh-label").hidden = Boolean(latest);
  $("refresh").title = latest ? "新しい内容があります。表示を更新する" : "公開済みの内容で表示を更新する";
}
function usePendingSnapshot() {
  if (!pendingSnapshotGeneration) return;
  state.generation = pendingSnapshotGeneration.generation_id;
  state.snapshotAt = pendingSnapshotGeneration.generated_at;
  state.snapshotWarnings = [];
  const {pipeline} = pendingSnapshotGeneration;
  state.pipeline = pipeline && typeof pipeline === "object" ? latestPipeline(pipeline) : null;
  pendingSnapshot(null);
  snapshotNote();
  state.onSnapshotAdopted?.();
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
      if (!initial) {
        if (!await state.onCheckResidentSession?.() || !state.awaitingFirstSnapshot || state.snapshotReady !== true) return;
      }
      const latest = await generationProbe();
      if (state.generation !== initial) return;
      if (!latest || latest.generation_id === initial) {pendingSnapshot(null); return;}
      if (!initial) state.awaitingFirstSnapshot = false;
      pendingSnapshot(latest);
      state.onPollNotifications?.({force: true});
      if (document.hidden || screen !== hc.view || readingSnapshot()) return;
      adopt = true;
    } catch {
      return;
    } finally {
      generationCheckBusy = false;
      generationCheckRunning = null;
    }
    if (!adopt) return;
    try {
      if (hc.mode === "today" || hc.mode === "summary") await setScreen(hc.mode);
      else if (hc.mode === "patients" && hc.patientView === "mcs") {
        await setScreen("patients", {view: "mcs", project: state.project});
      }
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
  if (pendingSnapshotGeneration && state.onRefreshPublishedChat) {
    await state.onRefreshPublishedChat();
  }
  if (current()) state.onChatRetryFailedVisible?.();
};
globalThis.setInterval?.(pollSnapshotGeneration, 60000);
document.addEventListener?.("visibilitychange", () => {
  if (!document.hidden) {snapshotNote(); pollSnapshotGeneration();}
});
globalThis.addEventListener?.("online", () => {if (!document.hidden) pollSnapshotGeneration();});
globalThis.addEventListener?.("focus", () => {if (!document.hidden) pollSnapshotGeneration();});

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

const pendingPage = read => read.then(page => ({page}), error => ({error}));
let patientReads = null;
function stopPatientReads() {
  state.observationReader = null;
  state.onStopPatientReads?.();
  patientReads?.controller.abort();
  patientReads = null;
}
const selectionPause = () => new Promise(resolve => setTimeout(resolve, 50));
function startPatientReads({defer = true} = {}) {
  const interrupted = defer && patientReads?.pending;
  stopPatientReads();
  if (globalThis.AbortController) {
    patientReads = {controller: new AbortController(), pending: 0, ready: interrupted ? selectionPause() : null};
  }
}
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
