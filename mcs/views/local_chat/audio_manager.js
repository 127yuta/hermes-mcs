"use strict";
// 録音管理画面（事業所タブ）: 訪問・カンファレンスすべての録音データについて、
// 対象の患者・日時・種別、処理進捗、文字起こし文字列、ローカル要約（作成・根拠発言ジャンプ）を確認・操作する。
// 端末保存領域・一時URL・外部クラウド送信は一切使わない。

const AUDIO_MANAGER_STAGE_LABELS = {
  recording: ["録音中", "warn"],
  queued: ["待機中", "planned"],
  unprocessed: ["待機中", "planned"],
  diarize: ["話者分離中", "info"],
  diarizing: ["話者分離中", "info"],
  asr: ["文字起こし中", "info"],
  running: ["文字起こし中", "info"],
  transcribing: ["文字起こし中", "info"],
  align: ["時刻補正中", "info"],
  aligning: ["時刻補正中", "info"],
  deferred: ["資源待ち", "warn"],
  ready: ["文字化済み", "done"],
  failed: ["失敗", "warn"],
  silent: ["無音", "muted"],
  deleted: ["削除済み", "muted"],
  offsite_excluded: ["復元対象外", "muted"],
};

const AUDIO_MANAGER_REVIEW_LABELS = {
  reviewed: ["確認済み", "done"],
  deferred: ["確認保留", "info"],
  unused: ["今回は使わない", "muted"],
  unreviewed: ["未確認", "warn"],
};

const AUDIO_MANAGER_SUMMARY_LABELS = {
  ready: ["要約あり", "done"],
  running: ["要約生成中", "info"],
  queued: ["要約生成中", "info"],
  interrupted: ["要約中断", "warn"],
  failed: ["要約失敗", "warn"],
  unavailable: ["要約未設定", "muted"],
  none: ["要約未作成", "muted"],
};

const AUDIO_MANAGER_STEP_DEFS = [
  ["record", "録音"],
  ["diarize", "話者分離"],
  ["asr", "文字起こし"],
  ["align", "時刻補正"],
  ["ready", "完了"],
];

// The local-AI summary of one recording or meeting, drawn the same way in the recordings tab and in the live conference.
// The run belongs to the server: it goes on while this screen is closed, and a colleague may have started it.
const LOCAL_SUMMARY_ORDER = ["overview", "conveyed", "decided", "next_steps", "issues"];
const LOCAL_SUMMARY_REFUSALS = {
  busy: "ほかの処理が動いています。終わってからもう一度お試しください。",
  daily_limit: "今日の作成回数の上限に達しました。",
};
const LOCAL_SUMMARY_READ_TRIES = 5;
const LOCAL_SUMMARY_GAPS = new Set(["gap", "recording", "unprocessed", "queued", "running", "failed", "offsite_excluded"]);

function localSummaryBusy(summary) {
  return summary.status === "running" || summary.status === "queued";
}
function localSummaryProgress(progress) {
  const count = progress?.total ? `（${progress.completed || 0}/${progress.total}）` : "";
  return `要約を作成しています${count}。画面を離れても続きます。`;
}
function localSummaryState(summary) {
  if (localSummaryBusy(summary)) return localSummaryProgress(summary.progress);
  const reason = summary.can_start ? "" : summary.unavailable_reason || "今は要約を作成できません。";
  if (summary.status === "failed") return `要約を完了できませんでした。${reason}`;
  if (summary.status === "interrupted") return `要約の作成が中断されました。${reason}`;
  if (summary.status === "ready" && summary.retry_failed) return `作り直しを完了できませんでした。${reason}`;
  if (reason) return reason;
  if (summary.status === "ready") return "";
  return hc.readOnly ? "まだ要約は作成されていません。" : "文字起こしが完了しています。この Mac 上のローカルAIで要約を作成できます。";
}
// Notices are about the points on screen, which stay there while a new summary is being made.
function localSummaryNotices(summary) {
  const ready = summary.status === "ready";
  if (!ready && !summary.fields?.length) return [];
  const failed = summary.parts?.failed || 0;
  const notes = [];
  if (summary.stale) notes.push("文字起こしが更新されました。");
  if (failed) notes.push(`一部（${failed}/${summary.parts.total}）を要約できませんでした。`);
  // "more" only counts gaps left out of the list, and part_failed is told above with its number.
  const gaps = (Array.isArray(summary.issues) ? summary.issues : []).map(issue => issue?.state)
    .filter(state => state && state !== "more" && state !== "part_failed");
  if (gaps.some(state => LOCAL_SUMMARY_GAPS.has(state))) notes.push("届いていない音声か、文字になっていない録音があります。");
  else if (gaps.length) notes.push("要約に含まれていない部分があります。");
  if (summary.more) notes.push("件数が多いため、一部の項目を省いています。");
  if (ready && !summary.fields?.length) notes.push(summary.parts ? "要点になる発言は見つかりませんでした。" : "要約の内容を読み込めませんでした。");
  return notes;
}
function localSummaryRef(ref, jump) {
  const n = ref.segment ?? ref.segment_n ?? ref.turn;
  const at = Number.isInteger(ref.start_sample) ? ` ${transcriptTime(ref.start_sample)}` : "";
  return el("button", `発言 #${n ?? "?"}${at}`, "text-button audio-manager-evidence-btn", {
    type: "button", title: "この発言を開く", onclick: () => jump(ref),
  });
}
// A reworded point always shows the words it came from, in full, so they are read before the point is used.
function localSummaryQuotes(item) {
  if (item.verbatim) return [];
  const quotes = (Array.isArray(item.refs) ? item.refs : []).map(ref => ref.quote).filter(Boolean);
  return [...new Set(quotes)].map(quote => el("p", `「${quote}」`, "audio-manager-summary-quote"));
}
// One block per kind of point, in the order of a meeting record; kinds this list does not know keep their own order.
function localSummaryGroups(fields, jump, itemAction) {
  const groups = new Map();
  for (const item of fields) {
    if (!groups.has(item.field)) groups.set(item.field, []);
    groups.get(item.field).push(item);
  }
  const rank = key => (LOCAL_SUMMARY_ORDER.indexOf(key) + 1) || LOCAL_SUMMARY_ORDER.length + 1;
  const blocks = [...groups].sort(([a], [b]) => rank(a) - rank(b)).map(([key, items]) =>
    el("details", null, "audio-manager-summary-group", {open: true},
      el("summary", `${items[0].label || key || "要点"}（${items.length}件）`),
      el("ul", null, "", items.map(item => el("li", null, "audio-manager-summary-item",
        el("p", item.text || "", "audio-manager-summary-text"),
        localSummaryQuotes(item),
        el("div", null, "audio-manager-evidence-refs",
          item.verbatim ? chip("原文", "muted") : null,
          (Array.isArray(item.refs) ? item.refs : []).map(ref => localSummaryRef(ref, jump)),
          itemAction?.(item)))))));
  return el("div", null, "audio-manager-summary-fields", blocks);
}

// read answers {summary} for the same recording; reload draws the owner's part again from the server.
function localSummaryView({read, post, patientId, alive, reload, jump, itemAction = null, api: callApi, intervalMs = 2000}) {
  const chips = el("div", null, "chips"), controls = el("div", null, "schedule-buttons");
  const status = el("p", "", "hc-quiet", {role: "status", tabIndex: -1});
  const notices = el("div"), points = el("div");
  const node = el("div", null, "audio-manager-summary",
    el("div", null, "audio-manager-summary-top", chips, controls), status, notices, points);
  let summary = {}, timer = null, turn = 0;

  function stop() {
    turn += 1;
    if (timer != null) {clearTimeout(timer); timer = null;}
  }
  const say = text => {
    if (status.textContent !== text) status.textContent = text;
    status.hidden = !text;
  };
  function head(key) {
    const [label, tone] = AUDIO_MANAGER_SUMMARY_LABELS[key] || AUDIO_MANAGER_SUMMARY_LABELS.none;
    chips.replaceChildren(chip(label, tone), ...(summary.updated_at ? [el("span", `更新: ${fmt(summary.updated_at)}`, "hc-quiet")] : []));
  }
  function drawControls() {
    controls.replaceChildren();
    if (!summary.can_start || hc.readOnly || localSummaryBusy(summary)) return;
    const again = {ready: "再作成", failed: "再試行", interrupted: "再試行"}[summary.status] || "作成";
    const button = el("button", `ローカルAIで要約を${again}`, summary.status === "ready" ? "button" : "button button-primary", {type: "button"});
    button.onclick = () => start(button);
    controls.append(button);
  }
  function draw(next) {
    stop();
    summary = next || {};
    head(summary.status);
    drawControls();
    say(localSummaryState(summary));
    notices.replaceChildren(...localSummaryNotices(summary).map(text => el("p", text, "state-note")));
    const fields = Array.isArray(summary.fields) ? summary.fields : [];
    points.replaceChildren(...(fields.length ? [localSummaryGroups(fields, jump, itemAction)] : []));
    if (localSummaryBusy(summary)) watch(summary.run_id);
  }
  // A failed remake leaves the earlier points in place, as the server answers it on the next read.
  function failed(text = "") {
    const kept = Boolean(summary.fields?.length);
    summary = {...summary, status: kept ? "ready" : "failed", retry_failed: kept};
    head(summary.status);
    drawControls();
    say(text || localSummaryState(summary));
  }

  // The run answers only the person who started it. For everyone else, and once it is gone, the recording itself says how far it is.
  function watch(runId) {
    stop();
    const mine = turn, slow = intervalMs * 5;
    let run = runId, misses = 0;
    const live = () => mine === turn && alive();
    const later = ms => {timer = setTimeout(step, ms);};
    async function step() {
      if (!live()) return;
      if (document.visibilityState === "hidden") {later(intervalMs); return;}
      let state, progress;
      try {
        if (run) {
          progress = await callApi("hc/inference-run", {patient: patientId, actor: hc.actor, run});
          state = progress?.state;
          if (live() && state === "gone") {run = null; later(0); return;}
        } else {
          const latest = (await read())?.summary || {};
          state = localSummaryBusy(latest) ? "running" : "done";
          progress = latest.progress;
        }
        misses = 0;
      } catch {
        if (!live()) return;
        misses += 1;
        if (misses < LOCAL_SUMMARY_READ_TRIES) {
          say("進み具合を確認できません。もう一度確認しています。");
          later(slow);
          return;
        }
        stop();
        say("進み具合を確認できませんでした。");
        controls.replaceChildren(el("button", "もう一度確認", "button", {type: "button", onclick: () => reload()}));
        return;
      }
      if (!live()) return;
      if (state === "running" || state === "queued") {
        say(localSummaryProgress(progress));
        later(run ? intervalMs : slow);
        return;
      }
      stop();
      if (state === "done") await reload();
      else failed(state === "stale" ? "作成中に文字起こしが変わりました。もう一度作成してください。" : "");
    }
    later(run ? intervalMs : slow);
  }

  async function start(button) {
    if (button.disabled || !alive()) return;
    stop();
    const mine = turn, live = () => mine === turn && alive();
    button.disabled = true;
    say("要約を開始しています…");
    let job;
    try {
      job = await post("inference.start", {
        purpose: summary.purpose, patient: patientId, target: summary.target_id, id: summary.target_id,
      }, {quiet: true});
    } catch (error) {
      if (!live()) return;
      say(error?.message || "要約を開始できませんでした。");
      button.disabled = false;
      return;
    }
    if (!live()) return;
    const run = job?.run || job?.run_id;
    if (job?.state === "done") await reload();
    else if (run && (job.state === "queued" || job.state === "running")) {
      const focused = document.activeElement === button;
      summary = {...summary, status: "running"};
      head("running");
      controls.replaceChildren();
      say(localSummaryProgress(job));
      if (focused) status.focus({preventScroll: true});
      watch(run);
    } else {
      say(LOCAL_SUMMARY_REFUSALS[job?.state] || "今は要約を開始できません。");
      button.disabled = false;
    }
  }
  return {node, draw, stop};
}

function audioManagerStageOf(rec, progress = null) {
  const raw = progress?.stage || progress?.job_stage || rec?.progress_stage || rec?.job_stage || rec?.stage || "";
  if ((rec?.state === "deleted" || rec?.audio_state === "deleted") && !rec?.transcript_state) return "deleted";
  const terminalJob = raw === "done" || raw === "completed" || raw === "finished" || raw === "cancelled";
  const stage = !raw || terminalJob
    ? (rec?.transcript_state || ((rec?.state === "deleted" || rec?.audio_state === "deleted") ? "deleted" : ""))
    : raw;
  return stage || "unprocessed";
}

function audioManagerSpeakerInput(seg) {
  const effectiveSpans = Array.isArray(seg?.effective_speakers) && seg.effective_speakers.length
    ? seg.effective_speakers
    : null;
  if (effectiveSpans) {
    const visible = effectiveSpans.filter(sp =>
      sp && (sp.source !== "unassigned" || Boolean(sp.speaker_label) || (sp.role && sp.role !== "unknown"))
    );
    if (visible.length) return visible;
  }
  const eff = seg?.effective_speaker || null;
  const rawSpans = Array.isArray(seg?.speaker_spans) && seg.speaker_spans.length
    ? seg.speaker_spans
    : Array.isArray(seg?.spans) && seg.spans.length
      ? seg.spans
      : null;
  if (eff && (eff.source === "segment_override" || eff.source === "speaker_role")
      && eff.role && eff.role !== "unknown" && eff.role !== "cleared") {
    return eff;
  }
  if (rawSpans) {
    return eff
      ? rawSpans.map((sp, idx) => idx === 0 && !sp.source ? {...sp, ...eff, kind: sp.kind || eff.kind} : sp)
      : rawSpans;
  }
  if (eff) return eff;
  if (seg?.speaker) return seg.speaker;
  if (seg?.speaker_label) return {speaker_label: seg.speaker_label, role: seg.speaker_role};
  return null;
}

function audioManagerStageMeta(stage) {
  return AUDIO_MANAGER_STAGE_LABELS[stage] || ["状態未確認", "muted"];
}

function audioManagerContextOf(rec) {
  const isMeeting = rec?.context_kind === "meeting" || (rec?.meeting_id != null && rec?.visit_id == null);
  const recordedDate = rec?.date || rec?.recorded_date || "";
  return {
    context_kind: isMeeting ? "meeting" : "visit",
    visit_id: rec?.visit_id ?? null,
    meeting_id: rec?.meeting_id ?? null,
    patient_id: rec?.patient_id ?? null,
    patient_name: rec?.patient_name || "",
    visit_date: isMeeting ? "" : (rec?.visit_date || recordedDate),
    meeting_date: isMeeting ? (rec?.meeting_date || recordedDate) : "",
    start_time: rec?.start_time || "",
    end_time: rec?.end_time || "",
    same_day_index: rec?.same_day_index ?? rec?.same_day_order ?? null,
    kind: rec?.kind || "",
    kind_label: rec?.kind_label || rec?.context_label || "",
  };
}

function audioManagerDurationSeconds(rec) {
  if (Number.isFinite(rec?.duration_seconds) && rec.duration_seconds >= 0) return Math.floor(rec.duration_seconds);
  if (Number.isFinite(rec?.seconds) && rec.seconds >= 0) return Math.floor(rec.seconds);
  const rate = Number.isFinite(rec?.sample_rate) && rec.sample_rate > 0 ? rec.sample_rate : AUDIO_RATE;
  if (Number.isFinite(rec?.samples) && rec.samples >= 0) return Math.floor(rec.samples / rate);
  return 0;
}

function audioManagerStepStates(stage, progress) {
  if (Array.isArray(progress?.steps) && progress.steps.length) {
    return progress.steps.map(step => {
      const raw = step.state || step.status || "pending";
      const mapped = raw === "running" || raw === "in_progress" ? "active" : raw;
      return {
        key: step.key || step.step || "",
        label: step.label || step.key || "",
        state: mapped,
      };
    });
  }
  const indexByStage = {
    recording: 0,
    queued: 1,
    unprocessed: 1,
    deferred: 1,
    diarize: 1,
    diarizing: 1,
    asr: 2,
    running: 2,
    transcribing: 2,
    align: 3,
    aligning: 3,
    ready: 5,
  };
  if (stage === "failed" || stage === "silent" || stage === "deleted" || stage === "offsite_excluded") {
    const tone = stage === "failed" ? "warn" : "muted";
    return AUDIO_MANAGER_STEP_DEFS.map(([key, label], i) => ({
      key,
      label,
      state: i === 0 ? "done" : i === 4 ? tone : "muted",
    }));
  }
  const activeIdx = Object.hasOwn(indexByStage, stage) ? indexByStage[stage] : 1;
  return AUDIO_MANAGER_STEP_DEFS.map(([key, label], i) => {
    if (activeIdx >= 5 || i < activeIdx) return {key, label, state: "done"};
    if (i === activeIdx) return {key, label, state: stage === "deferred" ? "warn" : "active"};
    return {key, label, state: "pending"};
  });
}

function audioManagerProgressSteps(stage, progress) {
  const list = el("ol", null, "audio-progress-steps", {"aria-label": "処理進捗の工程"});
  const states = audioManagerStepStates(stage, progress);
  const stateLabel = {done: "完了", active: "処理中", warn: "保留・確認", muted: "対象外", pending: "未実施"};
  for (const step of states) {
    const li = el("li", null, "audio-progress-step",
      el("span", step.label, "audio-progress-step-label"),
      el("span", stateLabel[step.state] || "", "sr-only"));
    li.dataset.stepState = step.state;
    list.append(li);
  }
  return list;
}

// A return to the same numeric recording must still name the same patient and visit or meeting.
function audioManagerTarget(item) {
  return [item.audio_id, item.patient_id, item.context_kind, item.visit_id, item.meeting_id].join("/");
}

function audioManagerReader() {
  const scope = careScopeGuard();
  const {login, resident, staffAdmin, tenantAdmin, personalViewer, officeWide} = hc;
  const staff = hc.user?.staff_id, level = hc.meta?.write_level;
  const admin = !resident && staffCanManage();
  let valid = true;
  return () => valid &&= scope() && hc.login === login && hc.resident === resident && hc.user?.staff_id === staff &&
    hc.staffAdmin === staffAdmin && hc.tenantAdmin === tenantAdmin && hc.personalViewer === personalViewer &&
    hc.officeWide === officeWide && hc.meta?.write_level === level && (resident || staffCanManage() === admin);
}

function buildAudioManagerPanel(options = {}) {
  const {
    apiFn = null,
    postFn = null,
    onNavigateTarget = null,
    onOpenLocalAI = null,
    initialAudio = null,
    initialPlace = null,
    initialContext = "",
    initialState = "",
    initialPatient = null,
    initialQuery = "",
    current = () => true,
    signal: screenSignal = null,
    pollIntervalMs = 2000,
  } = options;

  const callApi = (path, params, reqOpts) => (typeof apiFn === "function" ? apiFn : api)(path, params, reqOpts);
  const callPost = (op, body, reqOpts) => (typeof postFn === "function" ? postFn : hcPost)(op, body, reqOpts);
  const scopeGuard = typeof careScopeGuard === "function" ? careScopeGuard() : () => true;

  const root = el("section", null, "audio-manager", {"aria-label": "録音管理"});
  const isAlive = () => root.isConnected && current() && scopeGuard();

  const listReads = panelReads(screenSignal);
  const detailReads = panelReads(screenSignal);
  const listLimit = 50;
  let pendingPlace = initialPlace;
  let needsSelection = Boolean(initialPlace?.needsSelection);
  let allItems = [];
  let counts = {};
  let selectedAudioId = Number.isSafeInteger(Number(initialAudio)) && Number(initialAudio) > 0 ? Number(initialAudio) : null;
  let activeDetail = null;
  let activeSummary = null;
  let activePlayBtn = null;
  let activePlayStop = null;

  const stacked = globalThis.matchMedia?.("(max-width: 899px)");
  const backToList = el("button", "録音一覧に戻る", "text-button", {
    type: "button",
    onclick: () => root.focusSelection(),
  });
  function reveal(target) {
    if (!target) return;
    target.focus({preventScroll: true});
    target.scrollIntoView({block: "center", inline: "nearest"});
  }
  function syncBackButton() {backToList.hidden = !stacked?.matches;}
  syncBackButton();
  stacked?.addEventListener?.("change", syncBackButton);

  // ---- Audio playback stop helper (stops immediately on switch, hide, or detach) ----
  function stopClipPlayback() {
    if (typeof activePlayStop === "function") {
      const fn = activePlayStop;
      activePlayStop = null;
      fn();
    }
    if (typeof transcriptPlayer !== "undefined" && typeof transcriptPlayer.stop === "function") {
      transcriptPlayer.stop();
    }
    activePlayBtn = null;
  }

  function stopSummaryPolling() {
    activeSummary?.stop();
    activeSummary = null;
  }

  function onVisibilityOrHide(event) {
    if (event?.type === "pagehide" || document.visibilityState === "hidden") {
      stopClipPlayback();
    }
  }
  document.addEventListener?.("visibilitychange", onVisibilityOrHide);
  globalThis.addEventListener?.("pagehide", onVisibilityOrHide);

  const detachObserver = typeof MutationObserver === "function"
    ? new MutationObserver(() => {
      if (!root.isConnected) dispose();
    })
    : null;
  detachObserver?.observe(document.body, {childList: true, subtree: true});

  function dispose() {
    stopClipPlayback();
    stopSummaryPolling();
    listReads.cancel();
    detailReads.cancel();
    detachObserver?.disconnect();
    stacked?.removeEventListener?.("change", syncBackButton);
    document.removeEventListener?.("visibilitychange", onVisibilityOrHide);
    globalThis.removeEventListener?.("pagehide", onVisibilityOrHide);
  }

  // ---- Top counts strip + filter toolbar ----
  const countsBar = el("div", null, "chips audio-manager-counts", {"aria-label": "録音の件数"});
  const contextSelect = el("select", null, "", {"aria-label": "種別で絞り込み"});
  contextSelect.append(
    new Option("すべて（訪問・カンファレンス）", ""),
    new Option("訪問のみ", "visit"),
    new Option("カンファレンスのみ", "meeting")
  );
  contextSelect.value = initialContext || "";

  const stateSelect = el("select", null, "", {"aria-label": "進捗で絞り込み"});
  stateSelect.append(
    new Option("すべての進捗", ""),
    new Option("録音・処理中", "active"),
    new Option("文字化済み", "ready"),
    new Option("要確認・失敗", "failed"),
    new Option("無音・削除済み", "deleted")
  );
  stateSelect.value = initialState || "";

  const searchInput = el("input", null, "", {
    type: "search",
    placeholder: "患者名・患者IDで検索",
    value: initialQuery || "",
    maxLength: 80,
    autocomplete: "off",
    "aria-label": "患者検索",
  });
  let appliedQuery = (initialQuery || "").trim();

  const refreshBtn = el("button", "更新", "button", {type: "button"});
  const toolbarControls = [
    el("label", null, "audio-manager-filter", el("span", "種別", "audio-manager-filter-label"), contextSelect),
    el("label", null, "audio-manager-filter", el("span", "進捗", "audio-manager-filter-label"), stateSelect),
    el("label", null, "audio-manager-filter audio-manager-search", el("span", "患者検索", "audio-manager-filter-label"), searchInput),
    refreshBtn,
  ];
  const canOpenLocalAI = typeof onOpenLocalAI === "function" ||
    (typeof localAIAllowed === "function" && localAIAllowed());
  if (canOpenLocalAI) {
    toolbarControls.push(el("button", "音声処理の稼働状況", "text-button", {
      type: "button",
      onclick: () => {
        if (typeof onOpenLocalAI === "function") onOpenLocalAI({panel: "audio-ops"});
        else setScreen("office", {section: "local-ai", panel: "audio-ops"});
      },
    }));
  }
  const toolbar = el("div", null, "audio-manager-toolbar", ...toolbarControls);
  const topStatus = el("p", "", "hc-quiet", {role: "status"});

  // ---- Two-column grid: list pane + detail pane ----
  const listPane = el("div", null, "audio-manager-list-pane");
  const listHost = el("div", null, "audio-manager-list", {role: "list", "aria-label": "録音の一覧"});
  const listMoreWrap = el("div", null, "audio-manager-more");
  listPane.append(listHost, listMoreWrap);

  const detailPane = el("div", null, "audio-manager-detail-pane", {"aria-label": "録音の詳細"});
  const grid = el("div", null, "audio-manager-grid", listPane, detailPane);

  root.append(countsBar, toolbar, topStatus, grid);

  function renderCounts() {
    const c = counts || {};
    countsBar.replaceChildren(
      chip(`全件 ${c.total ?? allItems.length}件`, "muted"),
      chip(`訪問 ${c.visit ?? 0}件`, "info"),
      chip(`カンファレンス ${c.meeting ?? 0}件`, "planned"),
      chip(`録音・処理中 ${c.active ?? 0}件`, (c.active || 0) > 0 ? "info" : "muted"),
      chip(`文字化済み ${c.ready ?? 0}件`, (c.ready || 0) > 0 ? "done" : "muted"),
      chip(`要確認・失敗 ${c.failed ?? 0}件`, (c.failed || 0) > 0 ? "warn" : "muted"),
      chip(`削除済み ${c.deleted ?? 0}件`, "muted")
    );
  }

  function releaseDetail() {
    stopClipPlayback();
    stopSummaryPolling();
    activeDetail = null;
  }

  function clearDetail(message) {
    detailReads.cancel();
    selectedAudioId = null;
    releaseDetail();
    detailPane.replaceChildren(...(message ? [el("p", message, "empty")] : []));
  }

  function clearResults() {
    listReads.cancel();
    clearDetail();
    allItems = [];
    countsBar.replaceChildren();
    listHost.replaceChildren();
    listMoreWrap.replaceChildren();
    topStatus.textContent = "";
  }

  function renderList(hasMore = false) {
    renderCounts();
    listMoreWrap.replaceChildren();
    if (!allItems.length) {
      listHost.replaceChildren(el("p", "条件に合う録音データは見つかりませんでした。", "empty"));
      return;
    }
    const nodes = allItems.map(item => {
      const ctx = audioManagerContextOf(item);
      const info = audioContextInfo(ctx, {patient_id: item.patient_id, name: item.patient_name});
      const stage = audioManagerStageOf(item);
      const [stageLabel, stageTone] = audioManagerStageMeta(stage);
      const dur = audioClock(audioManagerDurationSeconds(item));
      const summaryKey = item.summary_status || "none";
      const [sumLabel, sumTone] = AUDIO_MANAGER_SUMMARY_LABELS[summaryKey] || AUDIO_MANAGER_SUMMARY_LABELS.none;
      const reviewKey = item.review_state || (stage === "ready" ? "unreviewed" : "");
      const reviewMeta = reviewKey ? AUDIO_MANAGER_REVIEW_LABELS[reviewKey] : null;
      const selected = selectedAudioId === item.audio_id;

      const chipsRow = el("div", null, "chips",
        chip(info.contextLabel, info.contextTone),
        chip(stageLabel, stageTone),
        ...(item.has_gap ? [chip("欠けあり", "warn")] : []),
        ...(reviewMeta ? [chip(reviewMeta[0], reviewMeta[1])] : []),
        chip(sumLabel, sumTone));

      const btn = el("button", null, selected ? "audio-manager-item is-selected" : "audio-manager-item", {
        type: "button",
        "aria-pressed": String(selected),
        onclick: () => selectRecording(item.audio_id, btn),
      });
      btn.dataset.audioId = String(item.audio_id);
      btn.append(
        el("span", null, "audio-manager-item-head",
          el("strong", info.patientText, "audio-manager-item-patient"),
          el("span", dur, "audio-manager-item-duration")),
        el("span", info.metaText, "audio-manager-item-when"),
        chipsRow
      );
      return el("div", null, "audio-manager-list-row", {role: "listitem"}, btn);
    });
    listHost.replaceChildren(...nodes);
    if (hasMore) {
      const moreBtn = el("button", "さらに表示", "button", {
        type: "button",
        onclick: () => loadList({append: true}),
      });
      listMoreWrap.append(moreBtn);
    }
  }

  function syncSelectionHighlight() {
    for (const btn of listHost.querySelectorAll(".audio-manager-item")) {
      const match = Number(btn.dataset.audioId) === selectedAudioId;
      btn.classList.toggle("is-selected", match);
      btn.setAttribute("aria-pressed", String(match));
    }
  }

  async function loadList({append = false} = {}) {
    if (!isAlive()) return null;
    if (appliedQuery == null) return flushSearch();
    let resume = pendingPlace;
    const {signal, current: stillCurrent} = listReads.begin(isAlive);
    if (!append) topStatus.textContent = "録音の一覧を読み込んでいます…";
    const query = scopeParams({limit: listLimit});
    if (contextSelect.value) query.context = contextSelect.value;
    if (stateSelect.value) query.state = stateSelect.value;
    if (Number.isSafeInteger(Number(initialPatient)) && Number(initialPatient) > 0) query.patient = Number(initialPatient);
    if (appliedQuery.trim()) query.q = appliedQuery.trim();

    try {
      // Re-read only as far as the page that held the selection. Do not open
      // the first row of an intermediate page or retain any old list data.
      const rows = append ? [...allItems] : [];
      let data, hasMore;
      do {
        data = await callApi("hc/audio-recordings", {...query, offset: rows.length}, signal ? {signal} : {});
        if (!stillCurrent()) return null;
        if (!Array.isArray(data?.items)) throw new Error("録音の一覧を読み込めませんでした。");
        rows.push(...data.items);
        // 通常の更新でも、応答を待つ間に選び直した録音を含めて対象を照合する。
        if (!append && !pendingPlace) resume = root.capturePlace();
        // counts.total は絞り込み前の件数なので、続きの有無はサーバーの more で決める。
        hasMore = Boolean(data.more ?? data.has_more);
      } while (resume?.target && hasMore && data.items.length && rows.length < resume.loaded &&
        !rows.some(item => item.audio_id === resume.audio));
      counts = data.counts || {};
      allItems = rows;
      topStatus.textContent = "";
      if (resume) selectedAudioId = resume.audio;
      pendingPlace = null;
      const selected = allItems.find(item => item.audio_id === selectedAudioId);
      const missing = selectedAudioId != null && (!selected || (resume?.target && audioManagerTarget(selected) !== resume.target));
      if (missing) {
        needsSelection = true;
        clearDetail();
      }
      renderList(hasMore);
      if (needsSelection) {
        topStatus.textContent = "指定した録音を確認できませんでした。一覧から選び直してください。";
        return data;
      }
      if (selected) {
        if (!append) await loadDetail(selectedAudioId);
      } else if (!append && allItems.length) {
        await selectRecording(allItems[0].audio_id);
      } else if (!allItems.length) {
        clearDetail("条件に合う録音がありません。絞り込み条件を変えて確認してください。");
      }
      return data;
    } catch (error) {
      if (!stillCurrent()) return null;
      topStatus.textContent = "";
      if (!append) {
        // 再読込では、画面に戻るときと同じ範囲で選択中の録音と対象を照合する。
        if (selectedAudioId != null) pendingPlace = root.capturePlace();
        clearResults();
        listHost.replaceChildren(readProblem("録音の一覧を読み込めませんでした。", error, () => loadList({append: false})));
      } else {
        listMoreWrap.replaceChildren(readProblem("続きの録音を読み込めませんでした。", error, () => loadList({append: true})));
      }
      return null;
    }
  }

  async function selectRecording(audioId, source = null, evidence = null) {
    if (!Number.isSafeInteger(audioId) || audioId <= 0) return;
    if (needsSelection) {
      needsSelection = false;
      topStatus.textContent = "";
    }
    selectedAudioId = audioId;
    syncSelectionHighlight();
    const manual = source && stacked?.matches;
    if (manual) source.focus({preventScroll: true});
    return loadDetail(audioId, manual ? source : null, evidence);
  }

  // ---- Clip playback inside the detail pane (no browser storage / no Blob URL) ----
  async function playDetailSegment(rec, seg, btn) {
    if (activePlayBtn === btn) {
      stopClipPlayback();
      return;
    }
    stopClipPlayback();
    if (!isAlive() || !btn.isConnected || document.visibilityState === "hidden") return;
    const isMeeting = rec.context_kind === "meeting" || (rec.meeting_id != null && rec.visit_id == null);
    const targetParam = isMeeting ? {meeting: rec.meeting_id} : {visit: rec.visit_id};
    const origLabel = btn.textContent;
    const controller = typeof AbortController === "function" ? new AbortController() : null;
    let context = null;
    let stopped = false;
    const sources = [];
    const finishPlay = () => {
      if (stopped) return;
      stopped = true;
      for (const s of sources) {try {s.stop();} catch {/* ended */}}
      sources.length = 0;
      controller?.abort();
      context?.close?.().catch(() => {});
      if (btn.isConnected) btn.textContent = origLabel;
      if (activePlayBtn === btn) activePlayBtn = null;
      if (activePlayStop === finishPlay) activePlayStop = null;
    };
    activePlayBtn = btn;
    activePlayStop = finishPlay;
    btn.textContent = "止める";
    try {
      context = new AudioContext();
      await Promise.resolve(context.resume?.());
      let at = 0;
      let nextOffset = 0;
      while (!stopped && isAlive() && btn.isConnected && document.visibilityState !== "hidden") {
        const clip = await callApi("hc/audio-clip", {
          patient: rec.patient_id,
          ...targetParam,
          audio: rec.audio_id,
          version: rec.version ?? rec.transcript_version ?? 1,
          segment: seg.n,
          offset: nextOffset,
        }, controller ? {signal: controller.signal} : {});
        if (stopped || !isAlive() || !btn.isConnected || document.visibilityState === "hidden") break;
        const samples = transcriptSamples(clip.pcm);
        const buffer = context.createBuffer(1, samples.length, clip.sample_rate);
        buffer.getChannelData(0).set(samples);
        const source = context.createBufferSource();
        source.buffer = buffer;
        source.connect(context.destination);
        at = Math.max(at, context.currentTime || 0);
        source.start(at);
        at += buffer.duration;
        sources.push(source);
        if (clip.next_offset == null) {
          source.onended = () => finishPlay();
          return;
        }
        nextOffset = clip.next_offset;
        await new Promise(resolve => setTimeout(resolve, Math.max(0, (at - (context.currentTime || 0) - 2) * 1000)));
      }
      // 途中で範囲や画面が変わったときは、予約した音も止めて解放する。
      finishPlay();
    } catch {
      finishPlay();
    }
  }

  function renderDetail(data) {
    const rec = data.recording || {};
    const progress = data.progress || {};
    const transcriptData = data.transcript || {};
    const marks = Array.isArray(data.marks) ? data.marks : [];
    const review = data.review || {};
    const summary = data.summary || {};

    const ctx = audioManagerContextOf(rec);
    const isMeeting = ctx.context_kind === "meeting";
    const targetParam = isMeeting ? {meeting: rec.meeting_id} : {visit: rec.visit_id};
    const stage = audioManagerStageOf(rec, progress);
    const [stageLabel, stageTone] = audioManagerStageMeta(stage);
    const transcriptVersion = rec.version ?? rec.transcript_version ?? transcriptData.version ?? null;
    let reviewVersion = Number.isInteger(review.version) ? review.version : 0;

    // 1. Target banner + open original + review buttons
    const banner = audioContextBanner(ctx, {patient_id: rec.patient_id, name: rec.patient_name});
    banner.setAttribute("role", "heading");
    banner.setAttribute("aria-level", "3");
    banner.tabIndex = -1;
    const openOriginalBtn = el("button", isMeeting ? "元の会議を開く" : "元の訪問を開く", "button", {
      type: "button",
      onclick: () => {
        if (!isAlive() || activeDetail !== data) return;
        if (typeof onNavigateTarget === "function") {
          onNavigateTarget(rec);
          return;
        }
        if (isMeeting) {
          return openRegisterSearchHit({source: "meetings", patient_id: rec.patient_id, meeting_id: rec.meeting_id},
            "meetings", {caption: "録音元の会議"});
        } else {
          return setScreen("patients", {patient: rec.patient_id, tab: "visits", section: {visit: rec.visit_id, date: ctx.visit_date}});
        }
      },
    });
    const reviewStatusLine = el("p", "", "hc-quiet", {role: "status"});
    const headerButtons = el("div", null, "schedule-buttons", backToList, openOriginalBtn);

    if (!isMeeting && stage === "ready" && transcriptVersion != null && !hc.readOnly) {
      const saveReview = async (nextState, btn) => {
        if (btn.disabled || !isAlive()) return;
        btn.disabled = true;
        reviewStatusLine.textContent = "確認状態を保存しています…";
        try {
          const res = await callPost("audio.review.save", {
            patient: rec.patient_id,
            ...targetParam,
            audio: rec.audio_id,
            transcript_version: transcriptVersion,
            state: nextState,
            expected_version: reviewVersion,
          }, {quiet: true});
          if (!isAlive()) return;
          if (Number.isInteger(res?.review?.version)) reviewVersion = res.review.version;
          else reviewVersion += 1;
          const [lbl] = AUDIO_MANAGER_REVIEW_LABELS[nextState] || ["保存済み"];
          reviewStatusLine.textContent = `${lbl}として保存しました。`;
          const hit = allItems.find(it => it.audio_id === rec.audio_id);
          if (hit) {
            hit.review_state = nextState;
            renderList(Boolean(listMoreWrap.childElementCount));
          }
        } catch (error) {
          if (!isAlive()) return;
          reviewStatusLine.textContent = error?.code === "version_conflict"
            ? "他の操作で更新されました。「更新」を押して最新状態を確認してください。"
            : (error?.message || "確認状態を保存できませんでした。");
        } finally {
          btn.disabled = false;
        }
      };
      for (const [stKey, stLabel] of [["reviewed", "確認済み"], ["deferred", "あとで確認"], ["unused", "今回は使わない"]]) {
        const b = el("button", stLabel, review.state === stKey ? "button button-primary" : "text-button", {type: "button"});
        b.onclick = () => saveReview(stKey, b);
        headerButtons.append(b);
      }
    }
    const headerBlock = el("div", null, "audio-manager-detail-head", banner, headerButtons, reviewStatusLine);

    // 2. Processing progress section
    const retentionRaw = progress.delete_after ?? progress.retention_until ?? progress.expires_at
      ?? rec.delete_after ?? rec.retention_until ?? rec.expires_at ?? null;
    const retentionText = retentionRaw
      ? (typeof retentionRaw === "number" ? fmt(retentionRaw) : String(retentionRaw))
      : (stage === "deleted" ? "削除済み" : "未設定");
    const progressPairs = [
      ["処理状態", chip(stageLabel, stageTone)],
      ["録音長", audioClock(audioManagerDurationSeconds(rec))],
      ["音声の保存期限", retentionText],
      ["録音の欠け", (progress.has_gap || rec.has_gap)
        ? chip("届いていない区間あり", "warn")
        : chip("欠け検出なし", "done")],
    ];
    if (progress.deferred_reason) progressPairs.push(["保留理由", progress.deferred_reason]);
    if (progress.failure_reason || progress.error_message) {
      progressPairs.push(["エラー詳細", progress.failure_reason || progress.error_message]);
    }
    const progressStrip = el("div", null, "audio-manager-progress-strip",
      el("span", "処理進捗", "audio-manager-strip-label"),
      audioManagerProgressSteps(stage, progress),
      kv(progressPairs));
    const progressExtras = [];
    const retryStatus = el("p", "", "hc-quiet", {role: "status"});
    if (progress.retryable && !hc.readOnly) {
      const retryBtn = el("button", stage === "unprocessed" ? "文字にする" : "もう一度文字にする", "button", {
        type: "button",
        onclick: async () => {
          if (retryBtn.disabled || !isAlive()) return;
          retryBtn.disabled = true;
          retryStatus.textContent = "文字起こしの順番待ちに入れています…";
          try {
            await callPost("audio.transcribe", {
              ...targetParam,
              audio: rec.audio_id,
              expected_version: transcriptVersion,
            }, {quiet: true});
            // 待つ間に別の録音を選んでいたら、その詳細を消さない。
            if (!isAlive() || selectedAudioId !== rec.audio_id) return;
            retryStatus.textContent = "文字にする順番待ちに入れました。";
            await loadDetail(rec.audio_id);
          } catch (error) {
            if (!isAlive() || selectedAudioId !== rec.audio_id) return;
            retryStatus.textContent = error?.message || "再実行を受け付けられませんでした。";
            retryBtn.disabled = false;
          }
        },
      });
      progressExtras.push(el("div", null, "schedule-buttons", retryBtn), retryStatus);
    }
    if (progress.blocked_reason) progressExtras.push(el("p", HC_ERRORS[progress.blocked_reason], "state-note"));
    const overviewCard = el("section", null, "card audio-manager-overview",
      headerBlock, progressStrip, ...progressExtras);

    // 4 (built before 3 so evidence jump buttons can reference segment rows)
    const segRows = new Map();
    const loadedSegments = Array.isArray(transcriptData.items) ? [...transcriptData.items] : [];
    let nextAfter = transcriptData.next_cursor ?? transcriptData.next ?? null;
    const segListEl = el("ol", null, "transcript-segments audio-manager-segments");
    const transcriptStatus = el("p", "", "hc-quiet", {role: "status"});
    const moreSegsWrap = el("div", null, "audio-manager-more");
    let highlightedSegEl = null;

    function buildSegmentRow(seg, focusRange = null) {
      const li = el("li", null, "transcript-segment", {tabIndex: -1});
      li.dataset.n = String(seg.n);
      const timeWrap = el("span", `#${seg.n} ${transcriptTime(seg.start_sample)}`, "transcript-time");
      li.append(timeWrap);
      const speakerInput = audioManagerSpeakerInput(seg);
      if (typeof audioSpeakerBadge === "function" && speakerInput) {
        const speakerList = Array.isArray(speakerInput) ? speakerInput : [speakerInput];
        const hasHumanOverride = speakerList.some(sp =>
          sp?.source === "segment_override" && sp.role && sp.role !== "unknown" && sp.role !== "cleared"
        );
        const badge = audioSpeakerBadge(speakerInput, {
          diarizationState: hasHumanOverride ? "ready" : (rec.diarization_state || "ready"),
          hasGap: Boolean(progress.has_gap || rec.has_gap),
          host: li,
        });
        if (badge) li.append(badge);
      }
      const shownText = seg.confirmed_text ?? seg.text ?? "";
      const textNode = focusRange && typeof transcriptText === "function"
        ? transcriptText(shownText, [{...focusRange, focus: true}])
        : el("span", shownText, "transcript-text");
      const contentWrap = el("div", null, "audio-manager-seg-body", textNode);
      if (seg.is_corrected) contentWrap.append(" ", chip("訂正済み", "info"));
      li.append(contentWrap);
      if (rec.playable) {
        const playBtn = el("button", `${transcriptTime(seg.start_sample)} から聞く`, "text-button transcript-play", {
          type: "button",
          onclick: () => playDetailSegment(rec, seg, playBtn),
        });
        li.append(playBtn);
      }
      const prev = segRows.get(seg.n);
      if (prev) {prev.before(li); prev.remove();}
      segRows.set(seg.n, li);
      return li;
    }

    async function loadMoreSegments() {
      if (nextAfter == null || !isAlive()) return false;
      try {
        const page = await callApi("hc/audio-recording", {
          audio: rec.audio_id,
          cursor: nextAfter,
        });
        if (!isAlive() || selectedAudioId !== rec.audio_id) return false;
        const pageTranscript = page?.transcript || {};
        if (transcriptData.version != null && pageTranscript.version != null
            && Number(pageTranscript.version) !== Number(transcriptData.version)) {
          // 途中で文字起こしがやり直された。新旧の発言を混ぜない。
          nextAfter = null;
          renderMoreSegmentsButton();
          transcriptStatus.textContent = "文字起こしが更新されました。録音を開き直すと新しい内容を表示します。";
          return false;
        }
        const items = Array.isArray(pageTranscript.items) ? pageTranscript.items : [];
        loadedSegments.push(...items);
        nextAfter = pageTranscript.next_cursor ?? null;
        for (const seg of items) segListEl.append(buildSegmentRow(seg));
        renderMoreSegmentsButton();
        return items.length > 0;
      } catch {
        if (isAlive()) transcriptStatus.textContent = "続きの発言を読み込めませんでした。";
        return false;
      }
    }

    function renderMoreSegmentsButton() {
      moreSegsWrap.replaceChildren();
      if (nextAfter == null) return;
      const btn = el("button", "続きの発言を読む", "text-button", {
        type: "button",
        onclick: async () => {
          btn.disabled = true;
          await loadMoreSegments();
          if (btn.isConnected) btn.disabled = false;
        },
      });
      moreSegsWrap.append(btn);
    }

    async function jumpToEvidence(ref) {
      if (!isAlive() || activeDetail !== data) return;
      const refAudioId = Number(ref?.audio_id);
      if (Number.isSafeInteger(refAudioId) && refAudioId > 0 && refAudioId !== rec.audio_id) {
        return selectRecording(refAudioId, null, {owner: rec, ref});
      }
      return showSegment(ref);
    }

    async function showSegment(ref) {
      const refVersion = Number(ref?.version);
      if (Number.isSafeInteger(refVersion) && refVersion > 0 && transcriptVersion != null && refVersion !== Number(transcriptVersion)) {
        transcriptStatus.textContent = `この根拠は別の版（録音 #${rec.audio_id}・版 ${refVersion}）を参照しています。`;
        return;
      }
      const targetSeg = ref?.segment ?? ref?.segment_n ?? ref?.turn;
      if (!Number.isInteger(targetSeg) || targetSeg < 0) return;
      while (!segRows.has(targetSeg) && nextAfter != null && nextAfter < targetSeg) {
        const ok = await loadMoreSegments();
        if (!isAlive() || activeDetail !== data) return;
        if (!ok) break;
      }
      const seg = loadedSegments.find(s => s.n === targetSeg);
      if (!seg) {
        transcriptStatus.textContent = `発言 #${targetSeg} は現在の文字起こしに見つかりませんでした。`;
        return;
      }
      if (highlightedSegEl) highlightedSegEl.classList.remove("is-evidence-hit");
      const hasRange = Number.isInteger(ref.start) && Number.isInteger(ref.end) && ref.end > ref.start;
      const li = buildSegmentRow(seg, hasRange
        ? {start: ref.start, end: ref.end}
        : {start: 0, end: Array.from(seg.confirmed_text ?? seg.text ?? "").length});
      li.classList.add("is-evidence-hit");
      highlightedSegEl = li;
      transcriptStatus.textContent = `根拠の発言 #${targetSeg} を表示しています。`;
      li.scrollIntoView?.({block: "center"});
      li.focus?.({preventScroll: true});
    }

    // 3. Summary section (local AI only, never cloud)
    activeSummary = localSummaryView({
      api: callApi,
      post: callPost,
      patientId: rec.patient_id,
      intervalMs: pollIntervalMs,
      alive: () => selectedAudioId === rec.audio_id && isAlive(),
      read: () => callApi("hc/audio-recording", {audio: rec.audio_id}),
      reload: () => loadDetail(rec.audio_id),
      jump: jumpToEvidence,
    });
    activeSummary.draw(summary);
    const summaryCard = card("要約", [
      el("p", "この Mac 上のローカルAIだけで要約を作成します（外部クラウドへは送信しません）。", "hc-quiet"),
      activeSummary.node,
    ]);
    summaryCard.classList.add("audio-manager-summary-card");

    // 4. Transcript text section
    const transcriptNodes = [transcriptStatus];
    if (marks.length) {
      const markChips = el("div", null, "chips audio-manager-marks",
        el("span", `録音中の印（${marks.length}件）:`, "hc-quiet"));
      for (const mark of marks) {
        const at = transcriptTime(mark.sample_offset || 0);
        const label = `${at}${mark.label ? ` ${mark.label}` : ""}`;
        if (Number.isInteger(mark.segment_n)) {
          markChips.append(el("button", label, "chip", {
            type: "button",
            onclick: () => jumpToEvidence({turn: mark.segment_n}),
          }));
        } else {
          markChips.append(chip(label, "info"));
        }
      }
      transcriptNodes.push(markChips);
    }

    if (stage === "offsite_excluded") {
      transcriptNodes.push(el("p", "この Mac の外のバックアップから戻したため、会話の文字はありません。", "state-note"));
    } else if (stage === "silent") {
      transcriptNodes.push(el("p", "会話の声は見つかりませんでした。", "state-note"));
    } else if (loadedSegments.length) {
      for (const seg of loadedSegments) segListEl.append(buildSegmentRow(seg));
      renderMoreSegmentsButton();
      transcriptNodes.push(segListEl, moreSegsWrap);
    } else if (stage === "failed") {
      transcriptNodes.push(el("p", "文字にできませんでした。手入力の記録を確認してください。", "state-note"));
    } else if (stage === "deleted") {
      transcriptNodes.push(el("p", "音声は削除済みで、保存された文字起こしはありません。", "hc-quiet"));
    } else {
      transcriptNodes.push(el("p", "文字起こしの完了を待っています。", "hc-quiet"));
    }

    const transcriptCard = card("文字起こし文字列", transcriptNodes);
    transcriptCard.classList.add("audio-manager-transcript-card");
    const workspaceSplit = el("div", null, "audio-manager-split", summaryCard, transcriptCard);
    detailPane.replaceChildren(overviewCard, workspaceSplit);
    return {banner, showSegment};
  }

  async function loadDetail(audioId, source = null, evidence = null) {
    const {signal, current: stillCurrent} = detailReads.begin(isAlive);
    releaseDetail();
    detailPane.replaceChildren(el("p", "録音の詳細を読み込んでいます…", "state-note is-loading", {role: "status"}));
    try {
      const data = await callApi("hc/audio-recording", {audio: audioId}, signal ? {signal} : {});
      if (!stillCurrent() || selectedAudioId !== audioId) return null;
      const row = allItems.find(item => item.audio_id === audioId);
      const expected = evidence && {...evidence.owner, audio_id: audioId};
      if (data?.recording?.audio_id !== audioId || [row, expected].some(item =>
        item && audioManagerTarget(item) !== audioManagerTarget(data.recording))) {
        throw new Error("録音の詳細を読み込めませんでした。");
      }
      const {banner, showSegment} = renderDetail(data);
      activeDetail = data;
      if (source && stacked?.matches && document.activeElement === source) reveal(banner);
      if (evidence) await showSegment(evidence.ref);
      return data;
    } catch (error) {
      if (!stillCurrent() || selectedAudioId !== audioId) return null;
      releaseDetail();
      detailPane.replaceChildren(readProblem("録音の詳細を読み込めませんでした。", error, () => loadDetail(audioId, null, evidence)));
      return null;
    }
  }

  // ---- Filter bindings ----
  // Remove the old patient's actions even during debounce. A return to the
  // previous text must fetch again since those results have been discarded.
  searchInput.addEventListener("input", () => {
    if (appliedQuery == null || searchInput.value.trim() === appliedQuery) return;
    appliedQuery = null;
    pendingPlace = null;
    clearResults();
  });
  const flushSearch = bindDebouncedSearch(searchInput, () => appliedQuery, next => {
    appliedQuery = next;
    return loadList();
  }, {delay: 200});

  contextSelect.onchange = stateSelect.onchange = () => {
    pendingPlace = null;
    clearResults();
    return loadList();
  };
  refreshBtn.onclick = () => loadList({append: false});

  root.capturePlace = () => {
    if (pendingPlace) return pendingPlace;
    const row = allItems.find(item => item.audio_id === selectedAudioId);
    return {
      context: contextSelect.value, state: stateSelect.value, patient: initialPatient,
      q: flushSearch.composing() ? appliedQuery || "" : searchInput.value.trim(),
      audio: selectedAudioId, target: row && audioManagerTarget(row), loaded: allItems.length,
      ...(needsSelection ? {needsSelection: true} : {}),
    };
  };
  root.focusSelection = () => reveal(listHost.querySelector(`[data-audio-id="${selectedAudioId}"]`));
  root.load = () => loadList();
  root.selectRecording = selectRecording;
  root.dispose = () => {
    flushSearch?.cancel?.();
    dispose();
  };
  root.getSelectedAudioId = () => selectedAudioId;
  root.getActiveDetail = () => activeDetail;
  return root;
}

async function showAudioManager(options = {}) {
  const current = hcScreen();
  closeDetail();
  markPatient(null);
  shell.heading("録音管理", "訪問・カンファレンスの録音・処理進捗・文字起こし・ローカル要約");
  const page = officePage("recordings");
  const explicit = ["audio", "context", "state", "patient", "q"].some(key => Object.hasOwn(options, key));
  const resume = explicit ? null : page.officePlace?.value;
  const entry = resume || options;
  const valid = audioManagerReader();
  const panel = buildAudioManagerPanel({
    initialPlace: resume,
    initialAudio: entry.audio ?? null,
    initialContext: entry.context || "",
    initialState: entry.state || "",
    initialPatient: entry.patient ?? null,
    initialQuery: entry.q || "",
    current: () => current() && valid(),
    signal: current.signal,
  });
  page.officePlace = hc.actor ? {valid, capture: panel.capturePlace} : null;
  page.querySelector(".office-content").append(panel);
  hcMain(page);
  // Allow the office switcher to take its normal initial focus first.
  if (resume?.target) await Promise.resolve();
  if (!current() || !valid()) return;
  const origin = document.activeElement;
  const focus = resume?.target && (origin === document.body || page.contains(origin) && !panel.contains(origin)) &&
    watchActionFocus(origin, {reading: true, owner: panel});
  await panel.load();
  if (focus && focus() && current() && valid() && panel.getSelectedAudioId() === resume.audio) panel.focusSelection();
}

if (typeof officeScreens !== "undefined") {
  officeScreens.register("recordings", {
    label: "録音管理",
    order: 65,
    show: options => showAudioManager(options),
  });
}
