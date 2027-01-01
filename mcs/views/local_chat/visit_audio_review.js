"use strict";
// 訪問録音の会話確認・話者割当・要確認絞込 UI（#1683 #1690 #1691 #1692 #1694 #1696）:
// VA24 話者・重複・欠け表示と再生停止監視、VA31 統一録音入口と拒否時手入力、
// VA32 訪問中の「ここに印」と停止後確認、VA33 帰局後の確認再開パネル、
// VA35 代表音声での役割割当・統合/分割/訂正、VA37 要確認起点の絞込・比較・訂正・再生制御。
// 端末保存領域・一時URL・自動録音・自動再生・自動推論は一切使わず、
// ui_kit.js / homecare_registry.js / app_runtime.js のみへ単方向に依存する。

const AUDIO_REVIEW_RATE = 16000;
const AUDIO_REVIEW_SPEEDS = [0.75, 1.0, 1.25, 1.5];
const AUDIO_REVIEW_SPEAKER_TONES = ["planned", "info", "done", "muted"];
const AUDIO_REVIEW_ROLES = {
  patient: "本人（患者）",
  family: "家族",
  pharmacist: "専門職（薬）",
  physician: "医師",
  nurse: "看護師",
  caregiver: "介護職",
  other: "その他",
  unknown: "話者不明",
};
const AUDIO_REVIEW_SUBJECT_ROLES = {
  unknown: "対象未判定",
  patient: "本人について",
  family: "家族について",
  staff: "職員について",
  other: "その他について",
};
const AUDIO_REVIEW_CERTAINTIES = {
  direct: "直接発言",
  reported: "伝聞（別の人の話）",
  unknown: "未判定",
};
const AUDIO_REVIEW_CONSENT_LABELS = {
  agreed: "同意あり",
  declined: "同意しない",
  revoked: "取り消し済み",
  unrecorded: "未記録",
};
const AUDIO_REVIEW_STOP_TRANSCRIPT_LABELS = {
  queued: ["文字にする順番待ちです", "planned"],
  unprocessed: ["文字にする前です（待機中）", "planned"],
  running: ["文字にしています", "info"],
  ready: ["文字化済み（未確認）", "done"],
  failed: ["文字にできませんでした（手入力できます）", "warn"],
  silent: ["会話の声は見つかりませんでした", "muted"],
  offsite_excluded: ["外部バックアップ復元の対象外です", "muted"],
  recording: ["停止処理を反映中です", "warn"],
};
const AUDIO_REVIEW_RESUME_LABELS = {
  ready_unreviewed: ["文字あり未確認", "warn"],
  deferred: ["確認保留", "info"],
  processing: ["処理待ち", "planned"],
  failed: ["文字化失敗", "warn"],
  reviewed: ["確認済み", "done"],
  unused: ["今回は使わない", "muted"],
  offsite_excluded: ["復元対象外", "muted"],
  none: ["録音なし", "muted"],
};
const AUDIO_REVIEW_ENTRY_BLOCKED = {
  disabled: "録音はいま設定で使わないことになっています。手入力でメモを書けます。",
  no_consent: "録音の同意が記録されていないため録音できません。手入力でメモを書けます。",
  refused: "この訪問では録音しないと記録されています。手入力でメモを書けます。",
  visit_closed: "この訪問は終了または中止のため録音できません。手入力でメモを書けます。",
  not_today: "当日の予定訪問以外は録音できません。手入力でメモを書けます。",
  transcription_not_ready: "会話を文字にする準備が整っていないため録音できません。手入力でメモを書けます。",
  too_long: "この訪問の録音は上限に達しました。手入力でメモを書けます。",
  mic_denied: "マイクを使えませんでした。手入力で訪問メモを続けられます。",
  unsupported: "この端末のブラウザでは録音できません。手入力でメモを書けます。",
};
const AUDIO_REVIEW_CALLER_BLOCKED = {
  auth_required: "職員認証でサインインした端末から録音してください。手入力でメモを書けます。",
  actor_required: "この職員では録音できません。職員の登録を確かめてください。",
  unassigned: "担当の職員が決まっていない訪問は録音できません。手入力でメモを書けます。",
  not_assigned: "この訪問は担当の職員だけが録音できます。手入力でメモを書けます。",
};
const AUDIO_REVIEW_NEGATION_RE = /ない|ません|ぬ|中止|やめ|止め|違う|ちがう|じゃなくて|誤り|間違い|訂正|取り消|なし|飲めてい|飲んでい|忘れ/;
const AUDIO_REVIEW_NUMBER_UNIT_RE = /[0-9０-９]+\s*(?:mg|mL|ml|g|μg|ug|mcg|錠|包|回|日|週|か月|ヶ月|時間|時|分|℃|度|mmHg|kg|%|単位|滴|枚|本|個|回分|日分)/i;

let audioReviewOpSeq = 0;

function audioReviewClock(seconds) {
  const safe = Number.isFinite(seconds) && seconds > 0 ? Math.floor(seconds) : 0;
  return `${String(Math.floor(safe / 60)).padStart(2, "0")}:${String(safe % 60).padStart(2, "0")}`;
}

function audioReviewSampleTime(sample, rate = AUDIO_REVIEW_RATE) {
  const safeRate = Number.isFinite(rate) && rate > 0 ? rate : AUDIO_REVIEW_RATE;
  const safeSample = Number.isFinite(sample) && sample > 0 ? sample : 0;
  return audioReviewClock(Math.floor(safeSample / safeRate));
}

function audioReviewOpId(prefix = "op") {
  audioReviewOpSeq += 1;
  const cleanPrefix = String(prefix).replace(/[^A-Za-z0-9_-]/g, "").slice(0, 12) || "op";
  const uuid = typeof globalThis.crypto?.randomUUID === "function" ? globalThis.crypto.randomUUID() : "";
  const raw = uuid
    ? `${cleanPrefix}-${uuid}`
    : `${cleanPrefix}-${Date.now().toString(36)}-${audioReviewOpSeq}-${Math.random().toString(36).slice(2, 10)}`;
  return raw.replace(/[^A-Za-z0-9_-]/g, "").slice(0, 64);
}

function audioReviewIsComposing(event, composingFlag = false) {
  return Boolean(
    composingFlag ||
    event?.isComposing ||
    event?.keyCode === 229 ||
    event?.key === "Process"
  );
}

function audioReviewCharLen(text) {
  return Array.from(String(text || "")).length;
}

function audioReviewCharSlice(text, start, end) {
  return Array.from(String(text || "")).slice(start, end).join("");
}

function audioReviewNodeShown(node) {
  if (!node) return false;
  for (let at = node; at; at = at.parentNode) {
    if (at.hidden || at.inert || at.isConnected === false) return false;
    const parent = at.parentElement;
    if (parent && parent.matches?.("details") && !parent.open) {
      const firstSummary = [...(parent.children || [])].find(child => child.matches?.("summary"));
      if (at !== firstSummary) return false;
    }
  }
  return true;
}

function audioReviewPositiveId(value) {
  return Number.isSafeInteger(value) && value > 0;
}

function audioReviewParseSpeakerIndex(label) {
  if (typeof label !== "string") return null;
  const match = /^(?:S|speaker_)([1-9][0-9]{0,2})$/.exec(label.trim());
  if (!match) return null;
  const num = Number(match[1]);
  return Number.isInteger(num) && num >= 1 ? num : null;
}

function audioReviewAnonName(label) {
  if (label === "overlap") return "重複発話";
  if (!label || label === "unknown") return "話者不明";
  const idx = audioReviewParseSpeakerIndex(label);
  if (idx == null) return "話者不明";
  if (idx <= 26) return `話者${String.fromCharCode(64 + idx)}`;
  return `話者${idx}`;
}

function audioReviewAnonTone(label) {
  if (label === "overlap") return "warn";
  const idx = audioReviewParseSpeakerIndex(label);
  if (idx == null) return "muted";
  return AUDIO_REVIEW_SPEAKER_TONES[(idx - 1) % AUDIO_REVIEW_SPEAKER_TONES.length];
}

function audioReviewSpanRangeKey(span, recordingIndex = null) {
  if (!span || typeof span !== "object") return "";
  const rec = Number.isInteger(recordingIndex) ? recordingIndex : "";
  const seg = span.segment_n ?? span.n ?? "";
  const start = Number.isInteger(span.char_start) ? span.char_start : 0;
  const end = Number.isInteger(span.char_end) ? span.char_end : "";
  const label = span.speaker_label || span.kind || span.role || "unknown";
  return `${rec}:${seg}:${start}-${end}:${label}`;
}

function audioReviewRecorderCapable() {
  return Boolean(
    globalThis.isSecureContext &&
    globalThis.navigator?.mediaDevices?.getUserMedia &&
    globalThis.AudioContext &&
    globalThis.AudioWorkletNode
  );
}

function audioReviewCallApi(apiFn, path, params, options = {}) {
  const fn = typeof apiFn === "function" ? apiFn : (typeof api === "function" ? api : null);
  if (!fn) return Promise.reject(new Error("api_unavailable"));
  return fn(path, params, options);
}

function audioReviewCallPost(postFn, op, body, options = {quiet: true}) {
  const fn = typeof postFn === "function" ? postFn : (typeof hcPost === "function" ? hcPost : null);
  if (!fn) return Promise.reject(new Error("post_unavailable"));
  return fn(op, body, options);
}

function audioReviewPatientLabel(patient, fallbackPatientId = null) {
  const pid = patient?.patient_id ?? fallbackPatientId;
  const name = (patient?.name || "").trim();
  const birth = (patient?.birth_date || "").trim();
  const idPart = audioReviewPositiveId(pid) ? `患者ID ${pid}` : "患者ID未取得";
  const parts = [name || "患者名未取得", birth, idPart].filter(Boolean);
  return parts.join("・");
}

function audioReviewVisitWhen(visit) {
  if (!visit) return "訪問日時未取得";
  if (typeof visitWhen === "function" && visit.visit_date) {
    try {return visitWhen(visit);} catch {/* fallback below */}
  }
  return [visit.visit_date || "日付未定", visit.start_time || "時刻未定"].join(" ");
}

function audioReviewVisitKind(visit) {
  if (!visit) return "訪問";
  if (visit.kind_label) return visit.kind_label;
  if (typeof kindLabel === "function" && visit.kind) {
    try {return kindLabel(visit.kind);} catch {/* fallback below */}
  }
  return visit.kind || "訪問";
}

// ---------- VA24 (#1683): 話者・重複・欠け表示と再生停止監視 ----------

// 録音区間内の匿名話者（話者A/B…、不明、重複）を色＋文字（読み上げ対応）で描画する。
// 番号を役割へ自動変換せず、未実行/分離失敗と録音欠けを区別し、同一範囲の二重描画を防ぐ。
function audioSpeakerBadge(span, {
  recordingIndex = null,
  diarizationState = "ready",
  hasGap = false,
  renderedRanges = null,
  host = null,
} = {}) {
  const sectionNo = Number.isInteger(recordingIndex) && recordingIndex >= 0 ? recordingIndex + 1 : null;
  const scopeNote = sectionNo != null
    ? `録音区間${sectionNo}内だけの仮番号です（別の録音とは別番号）`
    : "この録音区間内だけの仮番号です（別の録音とは別番号）";

  const spans = Array.isArray(span) ? span : (span ? [span] : []);
  const seen = renderedRanges && typeof renderedRanges.has === "function" && typeof renderedRanges.add === "function"
    ? renderedRanges
    : new Set();
  const uniqueSpans = [];
  for (const item of spans) {
    if (!item || typeof item !== "object") continue;
    const key = audioReviewSpanRangeKey(item, recordingIndex);
    if (key && seen.has(key)) continue;
    if (key && host?.querySelector?.(`[data-speaker-range="${key}"]`)) continue;
    if (key) seen.add(key);
    uniqueSpans.push({item, key});
  }

  // 配列または単一spanが渡されたのに全て重複描画済みの場合は二重描画しない。
  if (spans.length && !uniqueSpans.length && !hasGap && diarizationState === "ready") return null;

  const wrap = el("span", null, "chips transcript-speaker-badge");
  if (sectionNo != null) wrap.dataset.recordingIndex = String(recordingIndex);
  if (uniqueSpans.length === 1 && uniqueSpans[0].key) wrap.dataset.speakerRange = uniqueSpans[0].key;

  const ariaParts = [];
  const state = diarizationState || "ready";

  if (state === "unprocessed" || state === "queued" || state === "running" || state === "none") {
    const label = "話者分離は未実行";
    wrap.append(chip(label, "muted"));
    ariaParts.push(label);
  } else if (state === "failed") {
    const label = "話者分離に失敗（文字のみ表示）";
    wrap.append(chip(label, "warn"));
    ariaParts.push(label);
  } else if (state === "hidden" || state === "withdrawn" || state === "expired" || state === "offsite_excluded") {
    const label = "話者区分は非表示（文字のみ表示）";
    wrap.append(chip(label, "muted"));
    ariaParts.push(label);
  } else if (!uniqueSpans.length) {
    wrap.append(chip("話者不明", "muted"));
    ariaParts.push("話者不明（話者を特定できません）");
  } else {
    let usedAnon = false;
    for (const {item, key} of uniqueSpans) {
      const isHumanConfirmed = (item.source === "speaker_role" || item.source === "segment_override") &&
        item.role && item.role !== "unknown" && item.role !== "cleared" && Boolean(AUDIO_REVIEW_ROLES[item.role]);
      const isOverlap = item.kind === "overlap" || item.speaker_label === "overlap" || item.machine_kind === "overlap";

      let text, tone, desc;
      if (isHumanConfirmed) {
        const roleText = AUDIO_REVIEW_ROLES[item.role];
        const namePart = item.display_name ? `（${item.display_name}）` : "";
        const certPart = item.certainty === "reported" ? "・伝聞" : "";
        text = `${roleText}${namePart}${certPart}`;
        tone = item.role === "patient" ? "done" : "planned";
        desc = `人が設定した役割: ${text}`;
      } else if (isOverlap) {
        const candNames = Array.isArray(item.candidates)
          ? [...new Set(item.candidates.map(c => audioReviewAnonName(typeof c === "string" ? c : c?.speaker_label)).filter(n => n !== "話者不明"))]
          : [];
        text = candNames.length ? `重複発話（${candNames.join("・")}）` : "重複発話";
        tone = "warn";
        desc = `${text}（複数の声が重なっています）`;
        usedAnon = true;
      } else {
        const rawLabel = item.speaker_label || item.machine_speaker_label || "unknown";
        text = audioReviewAnonName(rawLabel);
        tone = audioReviewAnonTone(rawLabel);
        if (text === "話者不明") {
          desc = "話者不明（患者発言と自動判定しません）";
        } else {
          desc = `${text}（仮番号・役割未確定）`;
          usedAnon = true;
        }
      }

      const badge = chip(text, tone);
      if (key) badge.dataset.speakerRange = key;
      wrap.append(badge);
      ariaParts.push(desc);
    }
    if (usedAnon) {
      wrap.append(el("span", scopeNote, "hc-quiet"));
      ariaParts.push(scopeNote);
    }
  }

  if (hasGap) {
    const gapBadge = chip("録音欠けあり", "warn");
    gapBadge.dataset.audioGap = "true";
    wrap.append(gapBadge);
    ariaParts.push("録音に届いていない区間があります");
  }

  wrap.setAttribute("aria-label", ariaParts.join("。"));
  return wrap;
}

// hc/transcript-segment-speakers から当該ページの話者範囲のみを取得する。
// 旧データ・非対応サーバー・通信失敗時は例外を投げず文字のみ継続する応答を返す。
async function fetchPageSpeakers(params, {apiFn = null, signal = null, demo = false, demoData = null} = {}) {
  const empty = (state, reason, aborted = false) => ({
    ok: false,
    aborted,
    diarization_visible: false,
    diarization_state: state,
    diarization_reason: reason,
    diarization_id: null,
    diarization_version: null,
    spans_by_segment: {},
    span_count: 0,
    truncated: false,
    truncated_reason: null,
    items: null,
    next: null,
    textOnly: true,
  });

  if (demo) {
    if (demoData && typeof demoData === "object") {
      return {
        ok: true,
        aborted: false,
        diarization_visible: Boolean(demoData.diarization_visible),
        diarization_state: demoData.diarization_state || "ready",
        diarization_reason: demoData.diarization_reason ?? null,
        diarization_id: demoData.diarization_id ?? null,
        diarization_version: demoData.diarization_version ?? null,
        spans_by_segment: demoData.spans_by_segment || {},
        span_count: Number(demoData.span_count || 0),
        truncated: Boolean(demoData.truncated),
        truncated_reason: demoData.truncated_reason ?? null,
        items: Array.isArray(demoData.items) ? demoData.items : null,
        next: demoData.next ?? null,
        textOnly: !demoData.diarization_visible,
        demo: true,
      };
    }
    return {...empty("unprocessed", "demo_text_only", false), demo: true};
  }

  if (signal?.aborted) return empty("hidden", "aborted", true);

  const patient = params?.patient ?? params?.patient_id;
  const visit = params?.visit ?? params?.visit_id;
  const audio = params?.audio ?? params?.audio_id;
  const version = params?.version ?? params?.transcript_version;
  if (!audioReviewPositiveId(patient) || !audioReviewPositiveId(visit) ||
      !audioReviewPositiveId(audio) || !audioReviewPositiveId(version)) {
    return empty("unprocessed", "invalid_params", false);
  }

  const query = {patient, visit, audio, version};
  if (params.after != null) query.after = params.after;
  if (params.limit != null) query.limit = params.limit;

  let data;
  try {
    data = await audioReviewCallApi(apiFn, "hc/transcript-segment-speakers", query, signal ? {signal} : {});
  } catch (error) {
    const aborted = Boolean(signal?.aborted || error?.name === "AbortError");
    if (aborted) return empty("hidden", "aborted", true);
    const reason = error?.code || "fetch_failed";
    const state = reason === "not_found" ? "unprocessed" : "unavailable";
    return empty(state, reason, false);
  }

  if (signal?.aborted) return empty("hidden", "aborted", true);
  if (!data || typeof data !== "object") return empty("unavailable", "invalid_response", false);

  const visible = Boolean(data.diarization_visible);
  const normalizedSpans = {};
  let spanCount = 0;
  if (visible && data.spans_by_segment && typeof data.spans_by_segment === "object") {
    for (const [segKey, rawList] of Object.entries(data.spans_by_segment)) {
      if (!Array.isArray(rawList)) continue;
      const seen = new Set();
      const cleaned = [];
      for (const item of rawList) {
        if (!item || typeof item !== "object") continue;
        const rangeKey = audioReviewSpanRangeKey(item);
        if (rangeKey && seen.has(rangeKey)) continue;
        if (rangeKey) seen.add(rangeKey);
        cleaned.push(item);
      }
      if (cleaned.length) {
        normalizedSpans[segKey] = cleaned;
        spanCount += cleaned.length;
      }
    }
  }

  return {
    ok: true,
    aborted: false,
    diarization_visible: visible,
    diarization_state: data.diarization_state || (visible ? "ready" : "unprocessed"),
    diarization_reason: data.diarization_reason ?? null,
    diarization_id: data.diarization_id ?? null,
    diarization_version: data.diarization_version ?? null,
    spans_by_segment: normalizedSpans,
    span_count: spanCount,
    truncated: Boolean(data.truncated),
    truncated_reason: data.truncated_reason ?? null,
    items: Array.isArray(data.items) ? data.items : null,
    next: data.next ?? null,
    textOnly: !visible,
  };
}

// パネル折り畳み・患者切替・失効・撤回・再取得で再生停止と予約応答破棄を確実に行う。
// 返却値は直接呼び出せるイベント解除関数（dispose）であり、signal / check / invalidate / beginRequest も併設する。
function guardPlaybackLifecycle(panelEl, {
  onStop = null,
  patientId = null,
  visitId = null,
  demo = false,
  getContext = null,
  observeMutations = true,
} = {}) {
  const initialActor = typeof hc !== "undefined" ? hc.actor : undefined;
  let stopped = false;
  let disposed = false;
  let stopReason = null;
  let turn = 0;
  let controller = typeof AbortController === "function" ? new AbortController() : null;
  let watchedDetails = [];

  if (demo && panelEl?.dataset) panelEl.dataset.audioDemo = "true";

  function collectDetails() {
    const out = [];
    for (let node = panelEl; node?.parentElement; node = node.parentElement) {
      const parent = node.parentElement;
      if (!parent.matches?.("details")) continue;
      const firstSummary = [...(parent.children || [])].find(child => child.matches?.("summary"));
      if (node === firstSummary) continue;
      out.push(parent);
    }
    return out;
  }

  function abortPending() {
    turn += 1;
    try {controller?.abort();} catch {/* ignore */}
    controller = null;
  }

  function triggerStop(reason) {
    if (stopped) return false;
    stopped = true;
    stopReason = reason;
    abortPending();
    detach();
    if (typeof onStop === "function") onStop(reason);
    return true;
  }

  function isInvalid(records = []) {
    if (stopped || disposed) return stopReason || "disposed";
    if (document.visibilityState === "hidden") return "page_hidden";
    if (panelEl && !audioReviewNodeShown(panelEl)) return "folded_or_hidden";
    const detailsNow = panelEl ? collectDetails() : [];
    if (detailsNow.some(d => !d.open)) return "folded";
    if (records.some(r => r.oldValue === null && detailsNow.includes(r.target))) return "folded";
    if (typeof hc !== "undefined") {
      if (initialActor !== undefined && hc.actor !== initialActor) return "expired";
      if (patientId != null && hc.patient != null && hc.patient !== patientId) return "patient_changed";
    }
    if (panelEl?.dataset) {
      if (patientId != null && panelEl.dataset.patientId && Number(panelEl.dataset.patientId) !== Number(patientId)) {
        return "patient_changed";
      }
      if (visitId != null && panelEl.dataset.visitId && Number(panelEl.dataset.visitId) !== Number(visitId)) {
        return "visit_changed";
      }
    }
    if (typeof getContext === "function") {
      const ctx = getContext() || {};
      if (ctx.revoked) return "revoked";
      if (ctx.expired) return "expired";
      if (ctx.reloading) return "reload";
      if (patientId != null && ctx.patientId != null && ctx.patientId !== patientId) return "patient_changed";
      if (visitId != null && ctx.visitId != null && ctx.visitId !== visitId) return "visit_changed";
    }
    return null;
  }

  const observer = observeMutations && typeof MutationObserver === "function"
    ? new MutationObserver(records => {check(records);})
    : null;

  function onToggle() {check();}
  function onVisibility(event) {
    if (event?.type === "pagehide" || document.visibilityState === "hidden") triggerStop("page_hidden");
  }

  function bindDetails() {
    const next = panelEl ? collectDetails() : [];
    const same = next.length === watchedDetails.length && next.every((node, i) => node === watchedDetails[i]);
    if (same) return;
    for (const node of watchedDetails) node.removeEventListener?.("toggle", onToggle);
    watchedDetails = next;
    for (const node of watchedDetails) {
      if (observer) observer.observe(node, {attributeFilter: ["open"], attributeOldValue: true});
      node.addEventListener?.("toggle", onToggle);
    }
  }

  function check(records = observer?.takeRecords?.() || []) {
    const reason = isInvalid(records);
    if (reason) {
      triggerStop(reason);
      return false;
    }
    bindDetails();
    return true;
  }

  if (observer && panelEl) {
    observer.observe(document.body, {childList: true, subtree: true, attributes: true, attributeFilter: ["hidden", "inert"]});
    bindDetails();
  }
  document.addEventListener?.("visibilitychange", onVisibility);
  globalThis.addEventListener?.("pagehide", onVisibility);

  function detach() {
    observer?.disconnect?.();
    for (const node of watchedDetails) node.removeEventListener?.("toggle", onToggle);
    watchedDetails = [];
    document.removeEventListener?.("visibilitychange", onVisibility);
    globalThis.removeEventListener?.("pagehide", onVisibility);
  }

  function dispose() {
    if (disposed) return;
    disposed = true;
    abortPending();
    detach();
  }

  dispose.dispose = dispose;
  dispose.check = () => check();
  dispose.invalidate = (reason = "reload") => triggerStop(reason);
  dispose.beginRequest = () => {
    if (stopped || disposed || !check()) {
      return {signal: null, current: () => false, aborted: true};
    }
    abortPending();
    const myTurn = turn;
    controller = typeof AbortController === "function" ? new AbortController() : null;
    const sig = controller?.signal || null;
    return {
      signal: sig,
      current: () => !stopped && !disposed && myTurn === turn && !sig?.aborted && check(),
      aborted: false,
    };
  };
  dispose.active = () => !stopped && !disposed && check();
  dispose.stopped = () => stopped;
  dispose.reason = () => stopReason;
  dispose.isDemo = Boolean(demo);
  dispose.canUseLiveMedia = () => !demo && !stopped && !disposed;
  Object.defineProperty(dispose, "signal", {get: () => controller?.signal || null});
  return dispose;
}

// ---------- VA31 (#1690): 統一録音入口と拒否時手入力 ----------

// 今日・予定・患者詳細のどの入口からも同一の実行経路へ誘導する。
// 本人・日時・同日何回目・訪問種別・録音同意/分離同意を別々に確認してから明示開始し、
// 不適格・未導入・マイク拒否・辞退時はマイク取得0回で手入力へ進める。
function visitAudioEntryGuard({
  patient,
  visit,
  sameDayIndex = null,
  status = null,
  onOpenConsent = null,
  onStart = null,
  onManualFallback = null,
  onCloseTarget = null,
} = {}) {
  const box = el("section", null, "visit-audio visit-audio-entry", {"aria-label": "訪問録音の開始確認"});
  const targetPatientId = patient?.patient_id ?? visit?.patient_id ?? null;
  const targetVisitId = visit?.visit_id ?? null;
  const initialActor = typeof hc !== "undefined" ? hc.actor : undefined;
  let closed = false;
  let starting = false;
  let closeReason = null;

  const recConsentState = status?.recording_consent ||
    (status?.consent_agreed === true ? "agreed" : status?.blocked === "no_consent" ? "unrecorded" : "unrecorded");
  const diarConsentState = status?.diarization_consent ||
    (status?.diarization_allowed === true ? "agreed" : "unrecorded");

  const supported = status && Object.hasOwn(status, "supported")
    ? Boolean(status.supported)
    : audioReviewRecorderCapable();
  const demoMode = Boolean(status?.demo);
  const patientMismatch = audioReviewPositiveId(patient?.patient_id) &&
    audioReviewPositiveId(visit?.patient_id) &&
    patient.patient_id !== visit.patient_id;
  const visitEnded = visit?.status === "done" || visit?.status === "cancelled" || status?.blocked === "visit_closed";

  let blockCode = null;
  let blockText = "";
  if (patientMismatch) {
    blockCode = "patient_mismatch";
    blockText = "対象の患者と訪問が一致しないため録音できません。対象を確認してから操作してください。";
  } else if (visitEnded) {
    blockCode = "visit_closed";
    blockText = AUDIO_REVIEW_ENTRY_BLOCKED.visit_closed;
  } else if (demoMode) {
    blockCode = "demo";
    blockText = "体験表示では実マイクを起動しません。手入力のメモを確認できます。";
  } else if (!status) {
    blockCode = "status_unread";
    blockText = "録音の可否を確認できませんでした。手入力で訪問メモを続けられます。";
  } else if (status.recording_enabled === false || status.blocked === "disabled") {
    blockCode = "disabled";
    blockText = AUDIO_REVIEW_ENTRY_BLOCKED.disabled;
  } else if (status.blocked === "refused") {
    blockCode = "refused";
    blockText = AUDIO_REVIEW_ENTRY_BLOCKED.refused;
  } else if (status.blocked === "mic_denied") {
    blockCode = "mic_denied";
    blockText = AUDIO_REVIEW_ENTRY_BLOCKED.mic_denied;
  } else if (status.blocked === "no_consent" || recConsentState !== "agreed") {
    blockCode = "no_consent";
    blockText = AUDIO_REVIEW_ENTRY_BLOCKED.no_consent;
  } else if (status.blocked && AUDIO_REVIEW_ENTRY_BLOCKED[status.blocked]) {
    blockCode = status.blocked;
    blockText = AUDIO_REVIEW_ENTRY_BLOCKED[status.blocked];
  } else if (status.caller_blocked) {
    blockCode = status.caller_blocked;
    blockText = AUDIO_REVIEW_CALLER_BLOCKED[status.caller_blocked] || AUDIO_REVIEW_CALLER_BLOCKED.auth_required;
  } else if (!supported) {
    blockCode = "unsupported";
    blockText = AUDIO_REVIEW_ENTRY_BLOCKED.unsupported;
  } else if (!status.can_start) {
    blockCode = status.blocked || "cannot_start";
    blockText = "いまはこの訪問を録音できません。手入力で訪問メモを続けられます。";
  }

  const eligible = !blockCode;
  const sameDayLabel = Number.isInteger(sameDayIndex) && sameDayIndex >= 1
    ? (sameDayIndex > 1
      ? el("span", null, "chips", chip(`同日${sameDayIndex}回目`, "warn"))
      : `同日${sameDayIndex}回目`)
    : "同日1回目";

  const recTone = recConsentState === "agreed" ? "done" : recConsentState === "revoked" ? "warn" : "muted";
  const diarTone = diarConsentState === "agreed" ? "done" : diarConsentState === "revoked" ? "warn" : "muted";
  const diarNote = diarConsentState === "agreed"
    ? (status?.diarization_enabled === false ? "（設定オフのため文字のみ）" : "")
    : "（なしでも録音・文字化は可能）";

  const summary = kv([
    ["対象患者", audioReviewPatientLabel(patient, visit?.patient_id)],
    ["訪問日時", audioReviewVisitWhen(visit)],
    ["同日回数", sameDayLabel],
    ["訪問種別", audioReviewVisitKind(visit)],
    ["録音の同意", chip(AUDIO_REVIEW_CONSENT_LABELS[recConsentState] || recConsentState, recTone)],
    ["話者分離の同意", el("span", null, "chips",
      chip(AUDIO_REVIEW_CONSENT_LABELS[diarConsentState] || diarConsentState, diarTone),
      diarNote ? el("span", diarNote, "hc-quiet") : null)],
  ]);

  const notice = el("p", blockText, blockText ? "state-note" : "hc-quiet", {role: "status", tabIndex: -1});
  const actions = el("div", null, "schedule-buttons");

  let startBtn = null;
  const manualBtn = el("button", "手入力でメモを書く", eligible ? "text-button" : "button button-primary", {
    type: "button",
    onclick: () => {
      if (typeof onManualFallback === "function") {
        onManualFallback({patient, visit, sameDayIndex, reason: closeReason || blockCode || "manual"});
      }
    },
  });

  function closeTarget(reason = "target_changed") {
    if (closed) return;
    closed = true;
    closeReason = reason;
    if (startBtn) startBtn.disabled = true;
    notice.textContent = reason === "visit_ended"
      ? "訪問が終了したため、この対象の録音送信を閉じました。"
      : "対象が切り替わったため、この対象の録音送信を閉じました。";
    observer?.disconnect?.();
    if (typeof onCloseTarget === "function") onCloseTarget(reason);
  }

  function contextChanged() {
    if (closed) return true;
    if (!box.isConnected) return true;
    if (typeof hc !== "undefined") {
      if (initialActor !== undefined && hc.actor !== initialActor) return true;
      if (targetPatientId != null && hc.patient != null && hc.patient !== targetPatientId) return true;
    }
    return false;
  }

  const observer = typeof MutationObserver === "function"
    ? new MutationObserver(() => {
      if (!closed && !box.isConnected) closeTarget("detached");
    })
    : null;
  observer?.observe(document.body, {childList: true, subtree: true});

  if (eligible) {
    startBtn = el("button", "対象を確認して録音を始める", "button button-primary", {
      type: "button",
      onclick: async () => {
        if (starting || closed) return;
        if (contextChanged()) {
          closeTarget("patient_changed");
          return;
        }
        starting = true;
        startBtn.disabled = true;
        try {
          await onStart?.({
            patient,
            visit,
            sameDayIndex,
            status,
            closeTarget,
          });
        } catch (error) {
          const denied = error?.name === "NotAllowedError" || error?.code === "mic_denied";
          notice.textContent = denied
            ? AUDIO_REVIEW_ENTRY_BLOCKED.mic_denied
            : (error?.message || "録音を始められませんでした。手入力で訪問メモを続けられます。");
          manualBtn.focus?.({preventScroll: true});
        } finally {
          starting = false;
          if (!closed && startBtn) startBtn.disabled = false;
        }
      },
    });
    actions.append(startBtn);
  }

  actions.append(manualBtn);

  if (typeof onOpenConsent === "function" && !visitEnded && !patientMismatch && blockCode !== "disabled") {
    if (recConsentState !== "agreed") {
      actions.append(el("button", "録音の同意を確認する", "text-button", {
        type: "button",
        onclick: () => onOpenConsent("recording", {patient, visit}),
      }));
    } else if (diarConsentState !== "agreed") {
      actions.append(el("button", "話者分離の同意を確認する", "text-button", {
        type: "button",
        onclick: () => onOpenConsent("diarization", {patient, visit}),
      }));
    }
  }

  box.append(el("h4", "録音対象の確認"), summary, notice, actions);
  box.closeTarget = closeTarget;
  box.checkTarget = () => {
    if (contextChanged()) {
      closeTarget("patient_changed");
      return false;
    }
    return true;
  };
  box.isClosed = () => closed;
  box.dispose = () => observer?.disconnect?.();
  box.guardState = () => ({
    eligible,
    blockCode,
    closed,
    patientId: targetPatientId,
    visitId: targetVisitId,
    recordingConsent: recConsentState,
    diarizationConsent: diarConsentState,
  });
  return box;
}

// ---------- VA32 (#1691): 訪問中の「ここに印」と停止後確認 ----------

// audioBand に副操作「ここに印」を追加する（停止・撤回を隠さない）。
// 録音区間・取得サンプル・一意 operation_id を付けて audio.mark.add を送信する。
// 録音中に新規バッファや逐次 ASR を起動せず、失敗しても録音停止・手入力を妨げない。
function audioBandMarkControl({
  visit,
  patient,
  getAudioState,
  postFn = null,
} = {}) {
  const wrap = el("div", null, "visit-audio-mark-control");
  const markBtn = el("button", "ここに印", "button", {type: "button"});
  const retryBtn = el("button", "同じ印を再送", "text-button", {type: "button", hidden: true});
  const statusLine = el("span", "", "hc-quiet", {role: "status"});
  wrap.append(markBtn, retryBtn, statusLine);

  const savedMarks = [];
  let sending = false;
  let failedPayload = null;

  async function sendPayload(payload) {
    if (sending) return null;
    sending = true;
    markBtn.setAttribute("aria-busy", "true");
    retryBtn.disabled = true;
    try {
      const answer = await audioReviewCallPost(postFn, "audio.mark.add", payload, {quiet: true});
      const mark = answer?.mark || {
        audio_id: payload.audio,
        sample_offset: payload.sample_offset,
        operation_id: payload.operation_id,
      };
      if (!savedMarks.some(m => m.operation_id === payload.operation_id)) savedMarks.push(mark);
      failedPayload = null;
      retryBtn.hidden = true;
      const at = audioReviewSampleTime(payload.sample_offset);
      statusLine.textContent = `印を付けました（${at}・${savedMarks.length}件目）`;
      return mark;
    } catch {
      failedPayload = payload;
      retryBtn.hidden = false;
      statusLine.textContent = "印を保存できませんでした。録音停止や手入力はそのまま続けられます。";
      return null;
    } finally {
      sending = false;
      markBtn.removeAttribute("aria-busy");
      retryBtn.disabled = false;
    }
  }

  markBtn.onclick = () => {
    if (sending) return;
    const state = typeof getAudioState === "function" ? getAudioState() : null;
    const audioId = state?.audio_id ?? state?.audioId;
    const samples = state?.samples ?? state?.sample_offset ?? 0;
    const seq = state?.seq ?? state?.client_seq ?? null;
    if (!audioReviewPositiveId(audioId) || !audioReviewPositiveId(visit?.visit_id) ||
        !audioReviewPositiveId(patient?.patient_id) || !Number.isInteger(samples) || samples < 0) {
      statusLine.textContent = "録音中の区間を確認できませんでした。手入力のメモは続けられます。";
      return;
    }
    const payload = {
      visit: visit.visit_id,
      patient: patient.patient_id,
      audio: audioId,
      sample_offset: samples,
      ...(Number.isInteger(seq) && seq >= 0 ? {client_seq: seq} : {}),
      operation_id: audioReviewOpId("mark"),
      label: "",
    };
    return sendPayload(payload);
  };

  retryBtn.onclick = () => {
    if (!failedPayload || sending) return;
    return sendPayload(failedPayload);
  };

  wrap.getMarks = () => [...savedMarks];
  wrap.isSending = () => sending;
  wrap.mountInto = buttonsEl => {
    // 停止・撤回ボタンを隠さず末尾へ副操作として追加する。
    if (buttonsEl && !buttonsEl.contains(wrap)) buttonsEl.append(wrap);
    return wrap;
  };
  return wrap;
}

// 停止時に受領済み範囲・送信未確認・欠け・文字化待ち（待機理由・再試行目安）・この録音の印一覧を区別表示する。
// 未確認を保存済みと表示しない。削除・権限変更・古い応答では情報を破棄し、自動監視や音声再生は行わない。
function audioStopSummaryView(summary, options = {}) {
  const DEFER_LABELS = {
    audio_deferred_memory: "資源待ち（空きメモリの回復待ち）",
    audio_deferred_swap: "資源待ち（システム負荷の落ち着き待ち）",
    audio_deferred_llm_busy: "処理枠の空き待ち（別のAI処理が終わり次第再開）",
    audio_deferred_ocr: "資源待ち（添付ファイルの読み取り完了待ち）",
    audio_deferred_busy: "処理枠の空き待ち（別の音声処理が終わり次第再開）",
    audio_deferred_update: "更新中のため一時待機（更新・再起動後に再開）",
    audio_deferred_recovery: "復旧中のため一時待機（復旧確認後に再開）",
    audio_deferred_unverifiable: "状態を確認できないため一時待機",
  };
  const ACTIVE_STAGES = new Set(["diarize", "asr", "align", "merge", "saving"]);
  const WAITING_STATES = new Set(["queued", "unprocessed"]);
  const TERMINAL_STATES = new Set(["ready", "silent", "offsite_excluded", "recording"]);
  const UNKNOWN_DEFER_LABEL = "処理待ち・理由を確認できません";

  const box = el("section", null, "visit-audio visit-audio-stop-summary", {"aria-label": "録音停止後の確認"});
  const scopeGuard = typeof careScopeGuard === "function" ? careScopeGuard() : () => true;
  const initialActor = typeof hc !== "undefined" ? hc.actor : null;
  const stillCurrent = () => !options?.signal?.aborted && scopeGuard() &&
    (typeof hc === "undefined" || hc.actor === initialActor);
  const reads = typeof panelReads === "function" ? panelReads(options?.signal || null) : null;

  function formatAttemptEstimate(tsSeconds, nowMs) {
    if (typeof tsSeconds !== "number" || !Number.isFinite(tsSeconds) || tsSeconds <= 0) return "";
    const attemptMs = tsSeconds * 1000;
    const attemptDate = new Date(attemptMs);
    if (Number.isNaN(attemptDate.getTime())) return "";
    if (attemptMs <= nowMs) return "再試行の目安を過ぎています（最新の状態を再取得して確認してください）";
    const dayFmt = new Intl.DateTimeFormat("ja-JP", {timeZone: "Asia/Tokyo", year: "numeric", month: "numeric", day: "numeric"});
    const sameDay = dayFmt.format(attemptDate) === dayFmt.format(new Date(nowMs));
    const clockFmt = sameDay
      ? new Intl.DateTimeFormat("ja-JP", {timeZone: "Asia/Tokyo", hour: "2-digit", minute: "2-digit", hour12: false})
      : new Intl.DateTimeFormat("ja-JP", {timeZone: "Asia/Tokyo", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false});
    return `再試行の目安: ${clockFmt.format(attemptDate)}頃`;
  }

  function buildTranscriptNode(data) {
    const tState = typeof data.transcript_state === "string" ? data.transcript_state : "";
    const jStage = typeof data.job_stage === "string" ? data.job_stage : "";
    if (tState === "failed" || jStage === "failed") {
      return {node: el("span", null, "chips", chip("文字にできませんでした（手入力できます）", "warn")), waiting: false};
    }
    if (TERMINAL_STATES.has(tState) || jStage === "done") {
      const [label, tone] = AUDIO_REVIEW_STOP_TRANSCRIPT_LABELS[tState] || ["状態未確認", "muted"];
      return {node: el("span", null, "chips", chip(label, tone)), waiting: false};
    }
    if (tState === "running" || ACTIVE_STAGES.has(jStage)) {
      return {node: el("span", null, "chips", chip("文字にしています", "info")), waiting: false};
    }
    const isWaiting = WAITING_STATES.has(tState) || jStage === "deferred";
    if (!isWaiting) {
      const [label, tone] = AUDIO_REVIEW_STOP_TRANSCRIPT_LABELS[tState] || ["状態未確認", "muted"];
      return {node: el("span", null, "chips", chip(label, tone)), waiting: false};
    }
    const [label, tone] = AUDIO_REVIEW_STOP_TRANSCRIPT_LABELS[tState] || ["処理待ち", "planned"];
    const rawReason = typeof data.deferred_reason === "string" ? data.deferred_reason.trim() : "";
    let reasonText = "";
    if (rawReason) {
      reasonText = Object.hasOwn(DEFER_LABELS, rawReason) ? DEFER_LABELS[rawReason] : UNKNOWN_DEFER_LABEL;
    } else if (jStage === "deferred") {
      reasonText = UNKNOWN_DEFER_LABEL;
    }
    const nowMs = typeof options?.now === "function"
      ? options.now()
      : (typeof options?.now === "number" && Number.isFinite(options.now) ? options.now : Date.now());
    const attemptText = formatAttemptEstimate(data.next_attempt_at, nowMs);
    return {
      node: el("span", null, "chips",
        chip(label, tone),
        reasonText ? el("span", reasonText, "hc-quiet") : null,
        attemptText ? el("span", attemptText, "hc-quiet") : null),
      waiting: true,
    };
  }

  let refreshing = false;
  const expectedAudioId = summary && typeof summary === "object" ? summary.audio_id : null;
  const expectedVisitId = summary && typeof summary === "object" ? summary.visit_id : null;
  const expectedPatientId = summary && typeof summary === "object" ? summary.patient_id : null;

  function matchesTarget(data) {
    if (!data || typeof data !== "object") return false;
    if (expectedAudioId != null && data.audio_id != null && data.audio_id !== expectedAudioId) return false;
    if (expectedVisitId != null && data.visit_id != null && data.visit_id !== expectedVisitId) return false;
    if (expectedPatientId != null && data.patient_id != null && data.patient_id !== expectedPatientId) return false;
    return true;
  }

  function makeRefreshControl(label) {
    const refreshStatus = el("p", "", "hc-quiet", {role: "status"});
    const refreshBtn = el("button", label, "text-button", {type: "button"});
    refreshBtn.onclick = async () => {
      if (refreshing || refreshBtn.disabled) return;
      if (!stillCurrent()) {render(null); return;}
      refreshing = true;
      refreshBtn.disabled = true;
      const turn = reads ? reads.begin(() => stillCurrent() && box.isConnected) : {signal: null, current: () => stillCurrent() && box.isConnected};
      refreshStatus.textContent = "最新の状態を確認しています…";
      try {
        const fresh = await options.onRefresh({signal: turn.signal});
        if (!turn.current()) {
          if (!stillCurrent() && box.isConnected) render(null);
          return;
        }
        if (fresh === undefined) {
          refreshStatus.textContent = "";
          refreshBtn.disabled = false;
          return;
        }
        if (!matchesTarget(fresh)) {
          render(null, {failed: true});
          return;
        }
        render(fresh);
      } catch {
        if (!turn.current()) {
          if (!stillCurrent() && box.isConnected) render(null);
          return;
        }
        render(null, {failed: true});
      } finally {
        refreshing = false;
        if (refreshBtn.isConnected && stillCurrent()) refreshBtn.disabled = false;
      }
    };
    return [el("div", null, "schedule-buttons", refreshBtn), refreshStatus];
  }

  function render(data, {failed = false} = {}) {
    if (!stillCurrent()) {
      reads?.cancel();
      box.replaceChildren(
        el("h4", "録音停止後の確認"),
        el("p", "表示範囲または職員が変わったため、停止後の状態表示を閉じました。", "hc-quiet", {role: "status"})
      );
      return;
    }
    if (failed || !data || typeof data !== "object") {
      const nodes = [
        el("h4", "録音停止後の確認"),
        el("p", failed
          ? "最新の状態を読み込めませんでした。手入力のメモはそのまま続けられます。"
          : "停止後の受領状況を確認できませんでした。手入力のメモはそのまま続けられます。", "state-note", {role: "status"}),
      ];
      if (failed && typeof options?.onRefresh === "function") nodes.push(...makeRefreshControl("もう一度確認"));
      box.replaceChildren(...nodes);
      return;
    }
    if (data.audio_state === "deleted") {
      reads?.cancel();
      box.replaceChildren(
        el("h4", "録音停止後の確認"),
        el("p", "この録音は削除済みのため、受領状況や待機状態は表示しません。手入力のメモはそのまま続けられます。", "hc-quiet", {role: "status"})
      );
      return;
    }

    const rate = Number.isFinite(data.sample_rate) && data.sample_rate > 0 ? data.sample_rate : AUDIO_REVIEW_RATE;
    const receivedSamples = Number.isInteger(data.received_samples) && data.received_samples >= 0 ? data.received_samples : 0;
    const receivedSeconds = Number.isInteger(data.received_seconds)
      ? data.received_seconds
      : Math.floor(receivedSamples / rate);
    const unconfirmedSamples = Number.isInteger(data.unconfirmed_samples) && data.unconfirmed_samples > 0
      ? data.unconfirmed_samples
      : 0;
    const hasGap = Boolean(data.has_gap || unconfirmedSamples > 0);

    const receivedText = receivedSamples > 0
      ? `00:00〜${audioReviewClock(receivedSeconds)}（受領済み）`
      : "受領済みの音声はありません（00:00）";

    let unconfirmedNode;
    if (unconfirmedSamples > 0) {
      const sec = Math.max(1, Math.ceil(unconfirmedSamples / rate));
      unconfirmedNode = el("span", null, "chips",
        chip("送信未確認あり", "warn"),
        el("span", `約${sec}秒分は未確認のため受領確定していません`));
    } else if (data.client_sent_samples == null) {
      unconfirmedNode = el("span", "端末の送信量と未照合（受領済み範囲のみ表示）", "hc-quiet");
    } else if (data.audio_state === "recording") {
      unconfirmedNode = el("span", null, "chips", chip("停止反映待ち", "warn"), el("span", "最終区間の受領を確認中です"));
    } else {
      unconfirmedNode = chip("送信未確認なし", "done");
    }

    const gapNode = hasGap
      ? el("span", null, "chips", chip("届いていない区間あり", "warn"), el("span", "録音に欠けがあります"))
      : chip("欠け検出なし", "done");

    const transcript = buildTranscriptNode(data);

    const subjectPairs = [];
    if (data.patient_name || audioReviewPositiveId(data.patient_id)) {
      subjectPairs.push(["対象患者", audioReviewPatientLabel(
        {patient_id: data.patient_id, name: data.patient_name},
        data.patient_id
      )]);
    }
    const whenDate = data.meeting_date || data.visit_date || data.date || "";
    if (whenDate || data.start_time) {
      const datePart = whenDate && typeof longDay === "function" ? longDay(whenDate) : whenDate;
      subjectPairs.push(["実施日時", [datePart, data.start_time || ""].filter(Boolean).join(" ")]);
    }
    const nodes = [
      el("h4", "録音停止後の確認"),
      kv([
        ...subjectPairs,
        ["受領済み範囲", receivedText],
        ["送信未確認", unconfirmedNode],
        ["録音の欠け", gapNode],
        ["文字化の状態", transcript.node],
      ]),
    ];

    if (data.marks_visible === false) {
      nodes.push(el("p", "この録音の印は表示できません。", "hc-quiet"));
    } else if (Array.isArray(data.marks) && data.marks.length) {
      const list = el("ol", null, "transcript-segments");
      for (const mark of data.marks) {
        const missing = Boolean(mark.in_missing_range || mark.in_received_range === false);
        const item = el("li", null, "transcript-segment",
          el("span", audioReviewSampleTime(mark.sample_offset, rate), "transcript-time"),
          el("span", null, "chips",
            mark.label ? el("span", mark.label) : el("span", "訪問中の印"),
            missing ? chip("未受領・欠け範囲", "warn") : chip("受領済み範囲内", "info")));
        list.append(item);
      }
      nodes.push(el("h5", `この録音の印（${data.marks.length}件）`), list);
    } else {
      nodes.push(el("p", "この録音に付けた印はありません。", "hc-quiet"));
    }

    if (transcript.waiting && typeof options?.onRefresh === "function") {
      nodes.push(...makeRefreshControl("最新の状態を確認"));
    }
    box.replaceChildren(...nodes);
  }

  render(summary);
  return box;
}

// ---------- VA33 (#1692): 帰局後の確認再開パネル ----------

// hc/transcript-review-summary を一括1回だけ照会し（行単位N+1禁止）、
// 処理待ち・文字あり未確認・欠け・失敗・確認保留を訪問単位で集約表示する。
function visitAudioReviewResumeCard({
  visitIds = [],
  staffId = null,
  screenSignal = null,
  refreshSchedule = null,
  apiFn = null,
  postFn = null,
  onOpenVisit = null,
  includeAllStaff = false,
  onStaffChange = null,
  visitMeta = null,
} = {}) {
  const uniqueIds = new Set((Array.isArray(visitIds) ? visitIds : []).filter(audioReviewPositiveId));
  const scopeGuard = typeof careScopeGuard === "function" ? careScopeGuard() : () => true;
  const initialActor = typeof hc !== "undefined" ? hc.actor : null;
  const stillCurrent = () => !screenSignal?.aborted && box.isConnected && scopeGuard() &&
    (typeof hc === "undefined" || hc.actor === initialActor);
  let allStaff = Boolean(includeAllStaff);
  const reads = panelReads(screenSignal);
  // 保存していない訪問も、自動再照会で別の録音に切り替わり得る。
  const rowStates = new Map();
  let retryMessage = null;
  const scopeToggle = el("button", "", "text-button", {type: "button"});
  const refreshBtn = el("button", uniqueIds.size ? "更新" : "訪問予定を更新する", "text-button", {type: "button"});
  const body = el("div", null, "visit-audio-resume-body");
  const statusLine = el("p", "", "hc-quiet", {role: "status"});
  const noteLine = el("p", "会話の確認状態は訪問記録の確定や日次の締めを止めません。", "hc-quiet");
  const box = card("録音の確認再開", [noteLine, statusLine, body], {
    wide: true,
    actions: uniqueIds.size ? [scopeToggle, refreshBtn] : refreshSchedule ? [refreshBtn] : [],
  });

  function syncToggle() {
    scopeToggle.textContent = allStaff ? "自分担当のみに戻す" : "全担当を表示";
    scopeToggle.setAttribute("aria-pressed", String(allStaff));
  }
  syncToggle();

  async function saveState(item, nextState, btn, rowStatus, current) {
    const target = item.resume_target;
    if (!target || btn.disabled || !current() || !audioReviewNodeShown(btn)) return;
    const rowState = rowStates.get(item.visit_id);
    const focus = document.activeElement === btn && watchActionFocus(btn, {reading: true, owner: box});
    // 1件の成功で一覧全体を差し替える。別の訪問の保存結果を失わないよう再照会まで直列化する。
    const actions = [scopeToggle, refreshBtn, ...body.querySelectorAll("button")];
    for (const action of actions) action.disabled = true;
    statusLine.textContent = "";
    const expectedVersion = Number.isInteger(item.review_version) ? item.review_version : 0;
    rowStatus.textContent = "確認状態を保存しています…";
    try {
      await audioReviewCallPost(postFn, "audio.review.save", {
        patient: item.patient_id,
        visit: item.visit_id,
        audio: target.audio_id,
        transcript_version: target.transcript_version,
        state: nextState,
        last_segment_n: target.last_segment_n ?? null,
        last_mark_id: target.last_mark_id ?? null,
        expected_version: expectedVersion,
      }, {quiet: true});
      if (!stillCurrent()) return;
      const label = nextState === "reviewed" ? "確認済み" : nextState === "unused" ? "今回は使わない" : "確認保留";
      // 次に確認する録音とその版は訪問単位の集計で決まる。保存した録音の版を流用しない。
      rowState.error = "";
      box.ready = load(`録音 #${target.audio_id} を${label}として保存しました。`);
      await box.ready;
    } catch (error) {
      if (!current()) return;
      rowState.error = error?.code === "version_conflict"
        ? `録音 #${target.audio_id} は他の操作で更新されました。「更新」を押して最新状態を確認してください。`
        : `録音 #${target.audio_id} の保存結果を確認できませんでした。${error?.message || "「更新」で最新状態を確認してください。"}`;
      rowStatus.textContent = rowState.error;
    } finally {
      for (const action of actions) action.disabled = false;
      if (focus && focus() && stillCurrent() && audioReviewNodeShown(box)) {
        const row = body.querySelector(`[data-visit-id="${item.visit_id}"]`);
        (current() ? btn : row?.querySelector("button") || refreshBtn).focus({preventScroll: true});
      }
    }
  }

  function renderSummary(data, current) {
    const counts = data?.counts || {};
    const items = Array.isArray(data?.items) ? data.items : [];
    const summaryStrip = el("div", null, "chips",
      chip(`文字あり未確認 ${counts.ready_unreviewed ?? 0}件`, (counts.ready_unreviewed || 0) > 0 ? "warn" : "muted"),
      chip(`処理待ち ${counts.processing ?? 0}件`, (counts.processing || 0) > 0 ? "planned" : "muted"),
      chip(`欠けあり ${counts.has_gap ?? 0}件`, (counts.has_gap || 0) > 0 ? "warn" : "muted"),
      chip(`失敗 ${counts.failed ?? 0}件`, (counts.failed || 0) > 0 ? "warn" : "muted"),
      chip(`確認保留 ${counts.deferred ?? 0}件`, (counts.deferred || 0) > 0 ? "info" : "muted"));

    // 読込みの失敗時は直前の対象を維持する。切替後は再照会を重ねても保存操作を戻さない。
    for (const item of items) {
      const previous = rowStates.get(item.visit_id);
      const samePatient = previous && previous.patient === item.patient_id;
      const audio = item.resume_target?.audio_id, version = item.resume_target?.transcript_version;
      rowStates.set(item.visit_id, {
        patient: item.patient_id, audio, version,
        changed: previous && (!samePatient || previous.changed || previous.audio !== audio || previous.version !== version),
        error: samePatient ? previous.error : "",
      });
    }
    const visibleItems = items.filter(item => (item.recording_count || 0) > 0 || item.state !== "none");
    if (!visibleItems.length) {
      body.replaceChildren(summaryStrip, el("p", "対象範囲に確認が必要な録音はありません。", "hc-quiet"));
      return;
    }

    const list = el("div", null, "visit-audio-resume-list");
    for (const item of visibleItems) {
      const meta = visitMeta?.[item.visit_id] || null;
      const patientText = audioReviewPatientLabel(meta || {patient_id: item.patient_id}, item.patient_id);
      const [stateLabel, stateTone] = AUDIO_REVIEW_RESUME_LABELS[item.state] || ["状態未確認", "muted"];
      const badges = [chip(stateLabel, stateTone)];
      if (item.has_gap) badges.push(chip("欠けあり", "warn"));
      if (item.failed && item.state !== "failed") badges.push(chip("失敗あり", "warn"));
      if (item.processing && item.state !== "processing") badges.push(chip("処理待ちあり", "planned"));
      if (item.same_day_revisit) badges.push(chip("同日再訪", "info"));
      if (item.multiple_recordings) badges.push(chip(`複数録音(${item.recording_count})`, "muted"));
      if (item.crosses_midnight) badges.push(chip("日またぎ", "muted"));
      if ((item.mark_count || 0) > 0) badges.push(chip(`印 ${item.mark_count}件`, "info"));
      if (item.record_confirmed) badges.push(chip("記録確定済み", "done"));

      const target = item.resume_target;
      const targetLabel = target && `録音 #${target.audio_id}（版 ${target.transcript_version}）`;
      const {changed, error} = rowStates.get(item.visit_id);
      const rowStatus = el("p", error, "hc-quiet", {role: "status"});
      const rowActions = [];
      const openBtn = el("button", target ? "続きを確認する" : "訪問を開く", "button button-primary", {
        type: "button",
        onclick: () => {
          if (!openBtn.disabled && current() && audioReviewNodeShown(openBtn)) return onOpenVisit?.(item, item.resume_target || null);
        },
      });
      if (target) openBtn.setAttribute("aria-label", `続きを確認する（${patientText}・${targetLabel}）`);
      rowActions.push(openBtn);

      // すぐ次の録音を同じ位置のボタンで確認済みにしない。まず切替先の内容へ案内する。
      if (target && !changed) {
        const markReviewed = el("button", "確認済み", "button", {
          type: "button",
          onclick: () => saveState(item, "reviewed", markReviewed, rowStatus, current),
        });
        const markUnused = el("button", "今回は使わない", "text-button", {
          type: "button",
          onclick: () => saveState(item, "unused", markUnused, rowStatus, current),
        });
        const markDeferred = el("button", "あとで確認", "text-button", {
          type: "button",
          onclick: () => saveState(item, "deferred", markDeferred, rowStatus, current),
        });
        rowActions.push(markReviewed, markUnused, markDeferred);
      }

      const when = `${item.visit_date || ""} ${item.start_time || "時刻未定"}`.trim();
      const targetText = changed
        ? `確認対象が${targetLabel}に変わりました。「続きを確認する」で内容を確認してください。`
        : `確認対象は${targetLabel}です。`;
      const row = el("article", null, "item-row",
        el("div", null, "item-row-head", el("b", patientText), ...badges),
        el("p", `訪問日時: ${when}${item.assigned_to_self ? "（自分担当）" : ""}`, "hc-quiet"),
        target && el("p", targetText, changed ? "state-note" : "hc-quiet"),
        el("div", null, "schedule-buttons", ...rowActions),
        rowStatus);
      row.dataset.visitId = String(item.visit_id);
      list.append(row);
    }
    body.replaceChildren(summaryStrip, list);
  }

  async function load(saved = "") {
    if (!uniqueIds.size) {
      statusLine.textContent = "";
      body.replaceChildren(el("p", "確認対象の訪問はありません。", "hc-quiet"));
      return null;
    }
    const {signal, current} = reads.begin(stillCurrent);
    body.replaceChildren();
    statusLine.textContent = saved + "録音の確認状態を読み込んでいます…";
    const query = {visits: [...uniqueIds].join(",")};
    if (allStaff) query.all_staff = "1";
    if (audioReviewPositiveId(staffId)) query.staff = staffId;
    try {
      const data = await audioReviewCallApi(apiFn, "hc/transcript-review-summary", query, signal ? {signal} : {});
      if (!current()) return null;
      if (!Array.isArray(data?.items) || data.items.some(item => !uniqueIds.has(item?.visit_id) ||
          visitMeta?.[item.visit_id]?.patient_id != null && visitMeta[item.visit_id].patient_id !== item.patient_id)) {
        throw new Error("訪問予定と録音の対象を確認できませんでした。");
      }
      statusLine.textContent = saved;
      renderSummary(data, current);
      retryMessage = null;
      return data;
    } catch (error) {
      if (!current()) return null;
      statusLine.textContent = saved;
      retryMessage = saved;
      body.replaceChildren(readProblem("録音の確認状態を読み込めませんでした。", error, box.reload, current));
      return null;
    }
  }

  function reload(toggle = false) {
    if (refreshBtn.disabled || !stillCurrent() || !audioReviewNodeShown(box)) return;
    // 「もう一度読み込む」と読込失敗後の「更新」は、失敗した照会の続きとして扱う。
    if (toggle || retryMessage === null) {
      rowStates.clear();
      retryMessage = null;
    }
    if (toggle) {
      allStaff = !allStaff;
      syncToggle();
      onStaffChange?.(allStaff);
    }
    box.ready = !uniqueIds.size && refreshSchedule ? refreshSchedule() : load(retryMessage ?? "");
    return box.ready;
  }
  scopeToggle.onclick = () => reload(true);
  box.reload = () => reload();
  refreshBtn.onclick = box.reload;
  box.ready = load();
  return box;
}

// ---------- VA35 (#1694): 代表音声での役割割当・統合/分割/訂正 ----------

function audioReviewPickRepresentatives(speakerData) {
  const byLabel = new Map();
  const segments = Array.isArray(speakerData?.segments) ? speakerData.segments : [];
  const textMap = speakerData?.segment_texts || {};

  for (const seg of segments) {
    const segN = seg.segment_n ?? seg.n;
    const text = seg.text ?? textMap[segN] ?? "";
    const machineSpans = Array.isArray(seg.machine_spans) && seg.machine_spans.length
      ? seg.machine_spans
      : (Array.isArray(seg.spans) ? seg.spans : []);
    const hasOverlapInSeg = machineSpans.some(sp => sp.kind === "overlap" || sp.speaker_label === "overlap" || sp.machine_kind === "overlap") ||
      new Set(machineSpans.map(sp => sp.speaker_label || sp.machine_speaker_label).filter(Boolean)).size > 1;
    const hasOverride = Array.isArray(seg.spans) && seg.spans.some(sp => sp.source === "segment_override");

    for (const sp of machineSpans) {
      const label = sp.speaker_label || sp.machine_speaker_label;
      if (!audioReviewParseSpeakerIndex(label)) continue;
      if (!byLabel.has(label)) byLabel.set(label, {label, candidates: [], segmentSet: new Set(), overrideSet: new Set()});
      const entry = byLabel.get(label);
      entry.segmentSet.add(segN);
      if (hasOverride) entry.overrideSet.add(segN);
      const isOverlap = sp.kind === "overlap" || sp.machine_kind === "overlap" || hasOverlapInSeg;
      const charCount = Number.isInteger(sp.char_end) && Number.isInteger(sp.char_start)
        ? Math.max(0, sp.char_end - sp.char_start)
        : audioReviewCharLen(text);
      const sampleCount = Number.isInteger(sp.end_sample) && Number.isInteger(sp.start_sample)
        ? Math.max(0, sp.end_sample - sp.start_sample)
        : 0;
      const confidence = Number.isFinite(sp.confidence) ? sp.confidence : 0;
      entry.candidates.push({
        segment_n: segN,
        start_sample: sp.start_sample ?? seg.start_sample ?? 0,
        end_sample: sp.end_sample ?? seg.end_sample ?? 0,
        char_start: sp.char_start ?? 0,
        char_end: sp.char_end ?? audioReviewCharLen(text),
        text,
        isOverlap,
        charCount,
        sampleCount,
        confidence,
      });
    }
  }

  for (const label of Object.keys(speakerData?.speaker_roles || {})) {
    if (!audioReviewParseSpeakerIndex(label)) continue;
    if (!byLabel.has(label)) byLabel.set(label, {label, candidates: [], segmentSet: new Set(), overrideSet: new Set()});
  }

  for (const entry of byLabel.values()) {
    entry.candidates.sort((a, b) => {
      if (a.isOverlap !== b.isOverlap) return a.isOverlap ? 1 : -1;
      if (b.sampleCount !== a.sampleCount) return b.sampleCount - a.sampleCount;
      if (b.charCount !== a.charCount) return b.charCount - a.charCount;
      if (b.confidence !== a.confidence) return b.confidence - a.confidence;
      return a.segment_n - b.segment_n;
    });
  }

  return [...byLabel.values()].sort((a, b) =>
    (audioReviewParseSpeakerIndex(a.label) || 0) - (audioReviewParseSpeakerIndex(b.label) || 0)
  );
}

// 話者ごとに重なりの少ない代表箇所を提示（別箇所選択可・職員操作時のみ再生・自動推定名なし）。
// 役割だけでも保存可・名簿検索不要。全体変更前に影響範囲・例外・既利用件数を表示し、
// audio.transcript.speaker_role / audio.transcript.segment_speaker による統合・分割・一部訂正・取消を版付きで実行する。
function speakerRoleAssignmentPanel({
  visit,
  patient,
  audioId,
  version,
  speakerData = null,
  playable = null,
  apiFn = null,
  postFn = null,
  onPlaySegment = null,
  onUpdated = null,
} = {}) {
  const box = el("section", null, "visit-transcript speaker-role-panel", {"aria-label": "話者の役割割当"});
  const statusLine = el("p", "", "hc-quiet", {role: "status", tabIndex: -1});
  const contentBox = el("div", null, "speaker-role-content");
  box.append(el("h4", "話者の役割割当"), statusLine, contentBox);

  let data = speakerData;
  const roleVersions = new Map();
  const segVersions = new Map();

  function syncVersions(source) {
    for (const [label, ver] of Object.entries(source?.speaker_role_versions || {})) {
      if (Number.isInteger(ver)) roleVersions.set(label, ver);
    }
    for (const [label, row] of Object.entries(source?.speaker_roles || {})) {
      if (Number.isInteger(row?.version)) roleVersions.set(label, Math.max(roleVersions.get(label) || 0, row.version));
    }
    for (const seg of source?.segments || []) {
      const n = seg.segment_n ?? seg.n;
      if (Number.isInteger(seg.override_version)) segVersions.set(n, seg.override_version);
    }
  }

  function render() {
    if (!data) {
      contentBox.replaceChildren(el("p", "話者情報を読み込んでいます…", "hc-quiet", {role: "status"}));
      return;
    }
    syncVersions(data);
    const canPlay = playable !== null ? Boolean(playable) : Boolean(data.audio_playable);
    const nodes = [];

    if (!canPlay) {
      nodes.push(el("p", "音声は保存期間が過ぎたか取り消されたため聞けません。文字の閲覧と確認は続けられます。", "state-note"));
    }

    const groups = audioReviewPickRepresentatives(data);
    const rolesVisible = data.roles_visible !== false && data.diarization_visible !== false;

    if (!rolesVisible) {
      nodes.push(el("p", "話者区分は現在非表示です。文字の閲覧と発言ごとの確認は続けられます。", "state-note"));
    } else if (!groups.length) {
      nodes.push(el("p", "割り当て対象の話者区間はありません。", "hc-quiet"));
    } else {
      if (data.roles_need_reassign) {
        nodes.push(el("p", "以前に付けた役割は、今の話者分離と照合できないため使っていません。話者ごとに発言を確かめて付け直してください。", "state-note"));
      }
      nodes.push(el("p", "匿名番号は自動で役割に変換されません。役割だけでも保存でき、名簿検索は不要です。", "hc-quiet"));

      for (const group of groups) {
        const currentRole = data.speaker_roles?.[group.label] || null;
        const anonName = audioReviewAnonName(group.label);
        const itemBox = el("article", null, "item-row");
        itemBox.dataset.speakerLabel = group.label;

        const roleChip = currentRole?.role && currentRole.role !== "cleared"
          ? chip(`現在: ${AUDIO_REVIEW_ROLES[currentRole.role] || currentRole.role}${currentRole.display_name ? `（${currentRole.display_name}）` : ""}`, "done")
          : chip("役割未設定", "muted");
        const head = el("div", null, "item-row-head",
          chip(anonName, audioReviewAnonTone(group.label)),
          roleChip);
        itemBox.append(head);

        // 代表箇所と別箇所の選択（職員操作時のみ再生）
        let selectedIdx = 0;
        if (group.candidates.length) {
          const repSelect = el("select", null, "", {"aria-label": `${anonName}の確認箇所を選択`});
          group.candidates.forEach((cand, idx) => {
            const prefix = idx === 0 && !cand.isOverlap ? "代表（重なり少） " : cand.isOverlap ? "重なりあり " : "別箇所 ";
            const snippet = audioReviewCharSlice(cand.text, 0, 24) || `発言 #${cand.segment_n}`;
            repSelect.append(new Option(`${prefix}${audioReviewSampleTime(cand.start_sample)} ${snippet}`, String(idx)));
          });
          repSelect.value = "0";
          const repText = el("p", group.candidates[0].text || `発言 #${group.candidates[0].segment_n}`, "hc-quiet");
          repSelect.onchange = () => {
            selectedIdx = Number(repSelect.value) || 0;
            const chosen = group.candidates[selectedIdx];
            repText.textContent = chosen?.text || `発言 #${chosen?.segment_n ?? ""}`;
          };
          const repRow = el("div", null, "schedule-buttons", reviewField("確認する発言", repSelect));
          if (canPlay) {
            const playBtn = el("button", "代表箇所を聞く", "button", {
              type: "button",
              onclick: () => {
                const chosen = group.candidates[selectedIdx] || group.candidates[0];
                if (!chosen) return;
                onPlaySegment?.({
                  audioId,
                  version,
                  segment_n: chosen.segment_n,
                  start_sample: chosen.start_sample,
                  end_sample: chosen.end_sample,
                  speaker_label: group.label,
                });
              },
            });
            repRow.append(playBtn);
          }
          itemBox.append(repRow, repText);
        }

        // 影響範囲・例外・既利用件数の事前表示
        const impactMeta = data.impact_summary?.[group.label] || null;
        const totalSegs = impactMeta?.segment_count ?? group.segmentSet.size;
        const overrideSegs = impactMeta?.override_count ?? group.overrideSet.size;
        const affectedSegs = Math.max(0, totalSegs - overrideSegs);
        const reusedRaw = impactMeta?.reused_count ?? data.reused_counts?.[group.label];
        const reusedText = Number.isInteger(reusedRaw) ? `${reusedRaw}件` : "未照会";
        itemBox.append(kv([
          ["全体変更の影響範囲", `${affectedSegs}件の発言に反映（全${totalSegs}件中）`],
          ["発言ごとの個別例外", `${overrideSegs}件（例外設定は上書きしません）`],
          ["既利用件数", reusedText],
        ]));

        // 役割選択・任意表示名（自動推定名なし・役割だけで保存可）
        const roleSelect = el("select", null, "", {"aria-label": `${anonName}の役割`});
        roleSelect.append(new Option("役割を選択", ""));
        for (const [roleKey, roleLabel] of Object.entries(AUDIO_REVIEW_ROLES)) {
          roleSelect.append(new Option(roleLabel, roleKey));
        }
        roleSelect.value = currentRole?.role && currentRole.role !== "cleared" ? currentRole.role : "";

        const nameInput = el("input", null, "", {
          type: "text",
          maxLength: 40,
          autocomplete: "off",
          placeholder: "表示名（任意・空欄で保存可）",
          value: currentRole?.display_name || "",
          "aria-label": `${anonName}の表示名（任意）`,
        });

        // 話者統合（別の匿名話者と同じ役割へ合わせる）
        const mergeSelect = el("select", null, "", {"aria-label": `${anonName}を別話者と統合`});
        mergeSelect.append(new Option("統合しない", ""));
        for (const other of groups) {
          if (other.label === group.label) continue;
          const otherRole = data.speaker_roles?.[other.label];
          const suffix = otherRole?.role && otherRole.role !== "cleared"
            ? `（${AUDIO_REVIEW_ROLES[otherRole.role] || otherRole.role}）`
            : "（役割未設定）";
          mergeSelect.append(new Option(`${audioReviewAnonName(other.label)}に合わせる${suffix}`, other.label));
        }
        mergeSelect.onchange = () => {
          const targetRole = data.speaker_roles?.[mergeSelect.value];
          if (targetRole?.role && targetRole.role !== "cleared") {
            roleSelect.value = targetRole.role;
            nameInput.value = targetRole.display_name || "";
          }
        };

        const rowFeedback = el("p", "", "hc-quiet", {role: "status"});
        let saving = false;

        async function submitRole(roleValue, displayNameValue) {
          if (saving) return;
          if (!roleValue) {
            rowFeedback.textContent = "役割を選んでください。";
            return;
          }
          saving = true;
          rowFeedback.textContent = "話者の役割を保存しています…";
          const expectedVersion = roleVersions.get(group.label) || 0;
          try {
            const saved = await audioReviewCallPost(postFn, "audio.transcript.speaker_role", {
              patient: patient.patient_id,
              visit: visit.visit_id,
              audio: audioId,
              transcript_version: version,
              speaker_label: group.label,
              role: roleValue,
              display_name: roleValue === "cleared" ? "" : displayNameValue.trim(),
              diarization_version: data.diarization_version,
              expected_version: expectedVersion,
              operation_id: audioReviewOpId("role"),
            }, {quiet: true});
            const nextVer = Number.isInteger(saved?.version) ? saved.version : expectedVersion + 1;
            roleVersions.set(group.label, nextVer);
            data.speaker_roles ||= {};
            if (roleValue === "cleared") {
              delete data.speaker_roles[group.label];
              roleChip.textContent = "役割未設定";
              roleChip.className = "chip chip-muted";
            } else {
              data.speaker_roles[group.label] = {...saved, role: roleValue, display_name: displayNameValue.trim(), version: nextVer};
              roleChip.textContent = `現在: ${AUDIO_REVIEW_ROLES[roleValue]}${displayNameValue.trim() ? `（${displayNameValue.trim()}）` : ""}`;
              roleChip.className = "chip chip-done";
            }
            rowFeedback.textContent = roleValue === "cleared"
              ? `${anonName}の役割を取り消しました。`
              : `${anonName}の役割を「${AUDIO_REVIEW_ROLES[roleValue]}」で保存しました。`;
            onUpdated?.({kind: "speaker_role", speaker_label: group.label, result: saved});
          } catch (error) {
            rowFeedback.setAttribute("role", "alert");
            if (error?.code === "version_conflict") {
              rowFeedback.replaceChildren(
                "話者分離か話者の役割が更新されたため、保存していません。最新の状態を読み込んでから、もう一度選んでください。",
                el("button", "話者を再読込", "text-button", {type: "button", onclick: async () => {
                  await reload();
                  statusLine.focus({preventScroll: true});
                }}));
              return;
            }
            rowFeedback.textContent = error?.code === "audio_not_allowed"
              ? "原音または話者分離の同意が無効になったため保存できません。文字の閲覧は続けられます。"
              : (error?.message || "話者の役割を保存できませんでした。");
          } finally {
            saving = false;
          }
        }

        const saveBtn = el("button", "役割を保存", "button button-primary", {
          type: "button",
          onclick: () => submitRole(roleSelect.value, nameInput.value),
        });
        const clearBtn = el("button", "役割を取り消す", "text-button", {
          type: "button",
          onclick: () => submitRole("cleared", ""),
        });

        itemBox.append(
          el("div", null, "schedule-buttons",
            reviewField("役割", roleSelect),
            reviewField("表示名（任意）", nameInput),
            groups.length > 1 ? reviewField("話者の統合", mergeSelect) : null),
          el("div", null, "schedule-buttons", saveBtn, clearBtn),
          rowFeedback
        );
        nodes.push(itemBox);
      }
    }

    // 発言ごとの分割・一部訂正・取消（audio.transcript.segment_speaker）
    const segList = Array.isArray(data.segments) ? data.segments : [];
    if (segList.length) {
      const segForm = el("section", null, "hc-details speaker-segment-override", {"aria-label": "発言ごとの話者分割と一部訂正"});
      const segSelect = el("select", null, "", {"aria-label": "対象の発言"});
      for (const seg of segList) {
        const n = seg.segment_n ?? seg.n;
        const snippet = audioReviewCharSlice(seg.text ?? data.segment_texts?.[n] ?? "", 0, 24);
        segSelect.append(new Option(`発言 #${n}${snippet ? ` ${snippet}` : ""}`, String(n)));
      }
      segSelect.value = String(segList[0].segment_n ?? segList[0].n);
      const startInput = el("input", null, "", {type: "number", min: "0", placeholder: "開始文字位置（空欄=全体）", "aria-label": "開始文字位置"});
      const endInput = el("input", null, "", {type: "number", min: "1", placeholder: "終了文字位置（空欄=全体）", "aria-label": "終了文字位置"});
      const segRole = el("select", null, "", {"aria-label": "発言の役割"});
      for (const [k, label] of Object.entries(AUDIO_REVIEW_ROLES)) segRole.append(new Option(label, k));
      segRole.value = "unknown";
      const segCertainty = el("select", null, "", {"aria-label": "発言区分"});
      for (const [k, label] of Object.entries(AUDIO_REVIEW_CERTAINTIES)) segCertainty.append(new Option(label, k));
      segCertainty.value = "direct";
      const segSubject = el("select", null, "", {"aria-label": "対象区分"});
      for (const [k, label] of Object.entries(AUDIO_REVIEW_SUBJECT_ROLES)) segSubject.append(new Option(label, k));
      segSubject.value = "unknown";
      const segFeedback = el("p", "", "hc-quiet", {role: "status"});
      let segSaving = false;

      async function submitSegmentOverride(clearMode) {
        if (segSaving) return;
        const segN = Number(segSelect.value);
        if (!Number.isInteger(segN) || segN < 0) return;
        const hasRange = startInput.value !== "" || endInput.value !== "";
        const charStart = hasRange ? Number(startInput.value) : null;
        const charEnd = hasRange ? Number(endInput.value) : null;
        if (hasRange && (!Number.isInteger(charStart) || !Number.isInteger(charEnd) || charStart < 0 || charEnd <= charStart)) {
          segFeedback.textContent = "開始・終了の文字位置を正しく入力してください。";
          return;
        }
        segSaving = true;
        segFeedback.textContent = "発言の話者例外を保存しています…";
        const expectedVersion = segVersions.get(segN) || 0;
        try {
          const saved = await audioReviewCallPost(postFn, "audio.transcript.segment_speaker", {
            patient: patient.patient_id,
            visit: visit.visit_id,
            audio: audioId,
            transcript_version: version,
            segment_n: segN,
            char_start: charStart,
            char_end: charEnd,
            speaker_label: "",
            role: clearMode ? "cleared" : segRole.value,
            display_name: "",
            subject_role: segSubject.value,
            certainty: segCertainty.value,
            expected_version: expectedVersion,
            operation_id: audioReviewOpId("segspk"),
          }, {quiet: true});
          const nextVer = Number.isInteger(saved?.version) ? saved.version : expectedVersion + 1;
          segVersions.set(segN, nextVer);
          segFeedback.textContent = clearMode
            ? `発言 #${segN} の話者例外を取り消しました。`
            : `発言 #${segN} の話者例外を保存しました。`;
          onUpdated?.({kind: "segment_speaker", segment_n: segN, result: saved});
        } catch (error) {
          segFeedback.setAttribute("role", "alert");
          segFeedback.textContent = error?.code === "version_conflict"
            ? "他の操作で発言の話者設定が更新されました。最新状態を確認してください。"
            : (error?.message || "発言の話者例外を保存できませんでした。");
        } finally {
          segSaving = false;
        }
      }

      segForm.append(
        el("h5", "発言ごとの分割・一部訂正・取消"),
        el("div", null, "schedule-buttons",
          reviewField("対象の発言", segSelect),
          reviewField("役割", segRole),
          reviewField("開始位置", startInput),
          reviewField("終了位置", endInput),
          reviewField("発言区分", segCertainty),
          reviewField("対象区分", segSubject)),
        el("div", null, "schedule-buttons",
          el("button", "発言の話者を保存", "button", {type: "button", onclick: () => submitSegmentOverride(false)}),
          el("button", "発言の例外を取り消す", "text-button", {type: "button", onclick: () => submitSegmentOverride(true)})),
        segFeedback
      );
      nodes.push(segForm);
    }

    contentBox.replaceChildren(...nodes);
  }

  async function reload() {
    if (!apiFn && typeof api !== "function") return data;
    statusLine.textContent = "話者情報を読み込んでいます…";
    try {
      const fresh = await audioReviewCallApi(apiFn, "hc/transcript-speakers", {
        patient: patient.patient_id,
        visit: visit.visit_id,
        audio: audioId,
        version,
      });
      if (fresh && typeof fresh === "object") data = fresh;
      statusLine.textContent = "";
      render();
      return data;
    } catch (error) {
      statusLine.textContent = "";
      contentBox.replaceChildren(readProblem("話者情報を読み込めませんでした。", error, reload));
      return null;
    }
  }

  if (data) render();
  else box.ready = reload();

  box.reload = reload;
  return box;
}

// ---------- VA37 (#1696): 要確認起点の絞込・比較・訂正・再生制御 ----------

function audioReviewBuildTriageItems({
  segments = [],
  marks = [],
  segmentMarks = {},
  speakerData = null,
  corrections = {},
  hasGap = false,
} = {}) {
  const items = [];
  const segByN = new Map(segments.map(s => [s.n ?? s.segment_n, s]));

  // 1. 未確認の印
  if (Array.isArray(marks)) {
    for (const mark of marks) {
      if (mark?.reviewed) continue;
      const targetN = Number.isInteger(mark.segment_n)
        ? mark.segment_n
        : (Array.isArray(mark.candidate_segments) && Number.isInteger(mark.candidate_segments[0]) ? mark.candidate_segments[0] : null);
      const reason = mark.status === "unresolvable"
        ? `訪問中の印（位置未特定: ${mark.reason || "該当発言なし"}）`
        : mark.status === "boundary"
          ? `訪問中の印（発言の境界付近${mark.label ? `・${mark.label}` : ""}）`
          : `訪問中の印${mark.label ? `（${mark.label}）` : ""}`;
      items.push({kind: "mark", segment_n: targetN, reason, mark});
    }
  }

  // 2. 録音の欠け
  if (hasGap) {
    const firstN = segments[0]?.n ?? segments[0]?.segment_n ?? null;
    items.push({kind: "gap", segment_n: firstN, reason: "録音に届いていない区間があります"});
  }

  // 話者データのマップ化
  const spansBySeg = new Map();
  if (speakerData?.spans_by_segment && typeof speakerData.spans_by_segment === "object") {
    for (const [k, list] of Object.entries(speakerData.spans_by_segment)) {
      if (Array.isArray(list)) spansBySeg.set(Number(k), list);
    }
  }
  if (Array.isArray(speakerData?.segments)) {
    for (const seg of speakerData.segments) {
      const n = seg.segment_n ?? seg.n;
      const list = Array.isArray(seg.spans) && seg.spans.length ? seg.spans : (Array.isArray(seg.machine_spans) ? seg.machine_spans : []);
      if (list.length) spansBySeg.set(n, list);
    }
  }
  // 職員が割り当てた話者は、機械の判定より優先する（発言の一覧と同じ）。
  for (const seg of segments) {
    const assigned = seg.speakers?.filter(sp => sp.source !== "unassigned") || [];
    if (assigned.length) spansBySeg.set(seg.n ?? seg.segment_n, assigned);
  }

  for (const seg of segments) {
    const n = seg.n ?? seg.segment_n;
    const text = String(seg.text || "");
    const corr = corrections?.[n] || null;

    // 3. 否定と訂正 / 要確認・聞取不能
    const hasNeedsCheck = Boolean(corr?.needs_check_spans?.length || corr?.inaudible_spans?.length);
    const hasCorrection = Boolean(corr?.active_corrections?.length || corr?.is_corrected);
    if (AUDIO_REVIEW_NEGATION_RE.test(text) || hasNeedsCheck || hasCorrection) {
      const reason = hasNeedsCheck
        ? "要確認・聞取不能の印がある発言"
        : hasCorrection
          ? "訂正履歴がある発言（原文比較を確認）"
          : "否定・言い直し表現を含むため確認";
      items.push({kind: "negation_or_correction", segment_n: n, reason});
    }

    // 4. 処方不一致・5. 数値と単位
    const smList = Array.isArray(segmentMarks?.[n]) ? segmentMarks[n] : [];
    const unmatched = smList.filter(m => m.match === false);
    if (unmatched.length) {
      items.push({kind: "rx_mismatch", segment_n: n, reason: "処方と辞書に一致しない語を含む発言"});
    }
    const hasNumMark = smList.some(m => m.kind === "number" || m.kind === "date");
    if (hasNumMark || AUDIO_REVIEW_NUMBER_UNIT_RE.test(text)) {
      items.push({kind: "number_unit", segment_n: n, reason: "数値・単位・日時を含む発言"});
    }

    // 6. 重なり・7. 話者不明
    const spList = spansBySeg.get(n) || [];
    if (spList.some(sp => sp.kind === "overlap" || sp.speaker_label === "overlap" || sp.machine_kind === "overlap")) {
      items.push({kind: "overlap", segment_n: n, reason: "複数人の声が重なっている区間"});
    }
    if (spList.some(sp => (sp.speaker_label === "unknown" || sp.kind === "unknown") && sp.source !== "speaker_role" && sp.source !== "segment_override")) {
      items.push({kind: "unknown_speaker", segment_n: n, reason: "話者が特定できない発言"});
    }
  }

  // 発言番号順に安定整列
  items.sort((a, b) => {
    const na = a.segment_n == null ? -1 : a.segment_n;
    const nb = b.segment_n == null ? -1 : b.segment_n;
    return na - nb;
  });
  return {items, segByN, spansBySeg};
}

// 初期表示は未確認の印・欠け・否定と訂正・処方不一致・数値と単位・重なり・話者不明（理由付き）。
// 選択訪問内で話者・区間・用語を絞り込み（ページ限定か全区間か明示、解除で元位置復帰）。
// 前後発言・再生速度（0.75/1.0/1.25/1.5）・少し戻る・次の要確認・原文比較と訂正（audio.transcript.correction）を接続。
// IME 中のキー操作は無視する。
function transcriptTriageBar({
  visit,
  patient,
  audioId,
  version,
  segments = [],
  marks = [],
  segmentMarks = {},
  speakerData = null,
  corrections = {},
  hasGap = false,
  hasMorePages = false,
  analysisState = null,
  playable = true,
  onJumpSegment = null,
  onFilterChange = null,
  onCorrectionSave = null,
  onCorrected = null,
  onSavingChange = null,
  playbackControl = null,
  postFn = null,
} = {}) {
  const box = el("section", null, "visit-transcript transcript-triage-bar", {"aria-label": "要確認の確認と絞り込み"});
  let composing = false;
  box.addEventListener("compositionstart", () => {composing = true;});
  box.addEventListener("compositionend", () => {composing = false;});

  const {items: triageItems, segByN, spansBySeg} = audioReviewBuildTriageItems({
    segments,
    marks,
    segmentMarks,
    speakerData,
    corrections,
    hasGap,
  });

  // 該当なし / 取得失敗 / 未解析 の3状態を区別する
  const states = analysisState || {};
  const anyFailed = states.marks === "failed" || states.speakers === "failed" || states.terms === "failed" ||
    marks === null || segmentMarks === null;
  const anyUnprocessed = states.marks === "unprocessed" || states.speakers === "unprocessed" || states.terms === "unprocessed" ||
    speakerData?.diarization_state === "unprocessed";

  const statusChips = el("div", null, "chips");
  if (anyFailed) statusChips.append(chip("一部取得失敗（取得済みの範囲のみ表示）", "warn"));
  if (anyUnprocessed) statusChips.append(chip("一部未解析", "muted"));
  if (!triageItems.length && !anyFailed && !anyUnprocessed) {
    statusChips.append(chip("要確認に該当なし", "done"));
  } else {
    statusChips.append(chip(`要確認 ${triageItems.length}件`, triageItems.length ? "warn" : "muted"));
  }

  const scopeLabel = hasMorePages
    ? "絞込範囲: 表示中のページ限定（未読込の続きは対象外）"
    : "絞込範囲: この録音の全区間";
  const scopeNote = el("p", scopeLabel, "hc-quiet");
  const liveStatus = el("p", "", "hc-quiet", {role: "status"});

  let currentIndex = 0;
  let currentSegN = segments[0]?.n ?? segments[0]?.segment_n ?? null;
  let triageCursor = -1;
  let speed = 1.0;
  let filterOrigin = null;
  const corrVersions = new Map();
  for (const [k, val] of Object.entries(corrections || {})) {
    if (Number.isInteger(val?.latest_correction_version)) corrVersions.set(Number(k), val.latest_correction_version);
    else if (Number.isInteger(val?.correction_version)) corrVersions.set(Number(k), val.correction_version);
  }

  // ---- 要確認リスト ----
  const triageButtons = [];
  const triageList = el("ul", null, "transcript-segments");
  for (const [idx, item] of triageItems.entries()) {
    const label = item.segment_n != null ? `発言 #${item.segment_n} — ${item.reason}` : item.reason;
    const jumpBtn = el("button", label, "text-button", {
      type: "button",
      onclick: () => {
        triageCursor = idx;
        if (item.segment_n != null) moveToSegment(item.segment_n, item);
        else onJumpSegment?.({...item, audioId, version});
      },
    });
    triageButtons.push(jumpBtn);
    const triageKindLabel = {
      mark: "未確認の印",
      gap: "録音欠け",
      negation_or_correction: "否定・訂正",
      rx_mismatch: "処方不一致",
      number_unit: "数値・単位",
      overlap: "重なり",
      unknown_speaker: "話者不明",
    }[item.kind] || item.kind;
    triageList.append(el("li", null, "transcript-segment", chip(triageKindLabel, item.kind === "gap" || item.kind === "rx_mismatch" ? "warn" : "info"), jumpBtn));
  }

  // ---- 絞込コントロール ----
  const speakerKey = sp => sp.role && sp.role !== "unknown" && (sp.source === "speaker_role" || sp.source === "segment_override")
    ? `role:${sp.role}` : (sp.speaker_label || sp.kind || "unknown");
  const speakerOptions = new Set();
  for (const list of spansBySeg.values()) {
    for (const sp of list) {
      speakerOptions.add(speakerKey(sp));
    }
  }
  const speakerFilter = el("select", null, "", {"aria-label": "話者で絞り込み"});
  speakerFilter.append(new Option("すべての話者", ""));
  for (const key of speakerOptions) {
    const label = key.startsWith("role:")
      ? (AUDIO_REVIEW_ROLES[key.slice(5)] || key.slice(5))
      : audioReviewAnonName(key);
    speakerFilter.append(new Option(label, key));
  }

  const rangeFilter = el("select", null, "", {"aria-label": "区間で絞り込み"});
  rangeFilter.append(
    new Option("すべての区間", ""),
    new Option("前半", "first_half"),
    new Option("後半", "second_half"),
    new Option("要確認のある区間のみ", "triage_only")
  );

  const termInput = el("input", null, "", {
    type: "search",
    placeholder: "訪問内の用語で絞り込み",
    maxLength: 100,
    autocomplete: "off",
    "aria-label": "用語で絞り込み",
  });
  const clearFilterBtn = el("button", "絞り込みを解除", "text-button", {type: "button", hidden: true});

  let appliedQuery = "";
  const triageSegSet = new Set(triageItems.map(item => item.segment_n).filter(n => n != null));
  // The list can read further pages into the same array. They stay outside the filter, as the scope note says.
  const filterable = [...segments];
  let skipped = new Set();
  // What the list shows: the confirmed text of a corrected statement.
  const shownText = seg => String((seg.is_corrected && typeof seg.confirmed_text === "string" ? seg.confirmed_text : seg.text) || "");

  function computeFiltered() {
    const spVal = speakerFilter.value;
    const rangeVal = rangeFilter.value;
    const q = appliedQuery;
    const active = Boolean(spVal || rangeVal || q);

    const mid = Math.ceil(filterable.length / 2);
    const matched = [];
    filterable.forEach((seg, idx) => {
      const n = seg.n ?? seg.segment_n;
      if (rangeVal === "first_half" && idx >= mid) return;
      if (rangeVal === "second_half" && idx < mid) return;
      if (rangeVal === "triage_only" && !triageSegSet.has(n)) return;
      if (q && !shownText(seg).includes(q)) return;
      if (spVal) {
        const list = spansBySeg.get(n) || [];
        if (!list.some(sp => speakerKey(sp) === spVal)) return;
      }
      matched.push(n);
    });
    return {active, speaker: spVal, range: rangeVal, query: q, matchedSegments: matched};
  }

  function applyFilter(restoring = false) {
    const state = computeFiltered();
    if (state.active && !filterOrigin) {
      filterOrigin = {segment_n: currentSegN, focusEl: document.activeElement};
    }
    clearFilterBtn.hidden = !state.active;
    const matched = new Set(state.matchedSegments);
    skipped = new Set(filterable.map(seg => seg.n ?? seg.segment_n).filter(n => !matched.has(n)));
    triageButtons.forEach((btn, i) => {btn.disabled = skipped.has(triageItems[i].segment_n);});
    nextTriageBtn.disabled = triageButtons.every(btn => btn.disabled);
    syncActionFields();
    const restoreSegment = restoring ? (filterOrigin?.segment_n ?? null) : null;
    onFilterChange?.({
      ...state,
      hiddenSegments: [...skipped],
      scope: hasMorePages ? "page" : "all",
      restoreSegment,
    });
    if (restoring && filterOrigin) {
      const targetSeg = filterOrigin.segment_n;
      const targetFocus = filterOrigin.focusEl;
      filterOrigin = null;
      if (targetSeg != null) moveToSegment(targetSeg, {restored: true});
      if (targetFocus?.isConnected) targetFocus.focus?.({preventScroll: true});
      liveStatus.textContent = "絞り込みを解除し、元の位置へ戻りました。";
    } else if (state.active) {
      liveStatus.textContent = `${state.matchedSegments.length}件の発言が一致しました（${hasMorePages ? "表示中ページ限定" : "全区間"}）。`;
    } else {
      filterOrigin = null;
      liveStatus.textContent = "";
    }
  }

  const flushSearch = bindDebouncedSearch(termInput, () => appliedQuery, next => {
    appliedQuery = next;
    applyFilter(false);
  }, {delay: 150});

  speakerFilter.onchange = () => applyFilter(false);
  rangeFilter.onchange = () => applyFilter(false);
  clearFilterBtn.onclick = () => {
    flushSearch.cancel?.();
    speakerFilter.value = "";
    rangeFilter.value = "";
    termInput.value = "";
    appliedQuery = "";
    applyFilter(true);
  };

  // ---- 再生制御（既存10秒再生へ接続） ----
  const prevBtn = el("button", "前の発言", "button", {type: "button"});
  const playBtn = el("button", "この発言を聞く", "button button-primary", {type: "button", disabled: !playable});
  const backBtn = el("button", "少し戻る", "button", {type: "button", disabled: !playable});
  const nextBtn = el("button", "次の発言", "button", {type: "button"});
  const nextTriageBtn = el("button", "次の要確認", "button", {type: "button", disabled: !triageItems.length});
  const speedSelect = el("select", null, "", {"aria-label": "再生速度"});
  for (const rate of AUDIO_REVIEW_SPEEDS) speedSelect.append(new Option(`${rate}x`, String(rate)));
  speedSelect.value = "1";

  function moveToSegment(segN, meta = null) {
    if (skipped.has(segN) || composing) return;
    if (segN !== currentSegN) {
      if (segByN.has(currentSegN)) {
        drafts.set(currentSegN, {
          action: actionSelect.value, text: corrTextInput.value,
          start: corrStartInput.value, end: corrEndInput.value, heard: heardCheck.checked,
        });
      }
      const idx = segments.findIndex(s => (s.n ?? s.segment_n) === segN);
      if (idx >= 0) currentIndex = idx;
      currentSegN = segN;
      corrFeedback.textContent = "";
      renderComparison();
    }
    onJumpSegment?.({segment_n: segN, audioId, version, ...meta});
  }

  function stepSegment(delta) {
    if (!segments.length) return;
    let nextIdx = currentIndex + delta;
    while (skipped.has(segments[nextIdx]?.n ?? segments[nextIdx]?.segment_n)) nextIdx += delta;
    const seg = segments[nextIdx];
    if (!seg) {
      liveStatus.textContent = `${delta > 0 ? "この後" : "この前"}に一致する発言はありません。`;
      return;
    }
    const n = seg.n ?? seg.segment_n;
    moveToSegment(n, {direction: delta > 0 ? "next" : "prev"});
  }

  function jumpNextTriage() {
    if (nextTriageBtn.disabled || composing) return;
    const previous = triageCursor;
    do {
      triageCursor = (triageCursor + 1) % triageItems.length;
    } while (triageButtons[triageCursor].disabled);
    const item = triageItems[triageCursor];
    if (triageCursor <= previous) liveStatus.textContent = "先頭の要確認に戻りました。";
    if (item.segment_n != null) moveToSegment(item.segment_n, item);
    else onJumpSegment?.({...item, audioId, version});
  }

  function playCurrent() {
    if (!playable || currentSegN == null) return;
    playbackControl?.playSegment?.(currentSegN, {audioId, version, rate: speed});
  }

  function seekBack() {
    if (!playable || currentSegN == null) return;
    playbackControl?.seekBack?.(3, {segment_n: currentSegN, audioId, version, rate: speed});
  }

  prevBtn.onclick = () => stepSegment(-1);
  nextBtn.onclick = () => stepSegment(1);
  playBtn.onclick = () => playCurrent();
  backBtn.onclick = () => seekBack();
  nextTriageBtn.onclick = () => jumpNextTriage();
  speedSelect.onchange = () => {
    const parsed = Number(speedSelect.value);
    if (!AUDIO_REVIEW_SPEEDS.includes(parsed)) return;
    speed = parsed;
    playbackControl?.setRate?.(speed);
    liveStatus.textContent = `再生速度を ${speed}x に変更しました。`;
  };

  // ---- 原文比較と訂正（audio.transcript.correction） ----
  const compareBox = el("section", null, "hc-details transcript-compare-box", {"aria-label": "原文比較と訂正"});
  // この欄は録音・文字起こしの版ごとに作り直される。画面外には下書きを残さない。
  const drafts = new Map();
  const target = el("div", null, "chips", {role: "status"});
  const unavailable = el("p", "", "hc-quiet", {role: "status"});
  const rawView = el("p", "", "hc-memo-old");
  const confirmedView = el("p", "", "");
  const actionSelect = el("select", null, "", {"aria-label": "訂正の種別"});
  const markLabels = {inaudible: "聞取不能", needs_check: "要確認"};
  // この発言に付いている印。1件ずつ選んで消せるように、操作の選択肢へ並べる。
  const markSpans = () => {
    const corr = corrections?.[currentSegN];
    return [...(corr?.inaudible_spans || []), ...(corr?.needs_check_spans || [])];
  };
  function renderActionOptions(rawText, selected = "correct") {
    actionSelect.replaceChildren(
      new Option("訂正を記録", "correct"),
      new Option("聞取不能として印", "inaudible"),
      new Option("要確認として印", "needs_check"),
      new Option("元の原文に戻す", "revert"),
      ...markSpans().map(mark => {
        const quote = audioReviewCharSlice(rawText, mark.char_start, mark.char_end);
        const short = audioReviewCharLen(quote) > 12 ? audioReviewCharSlice(quote, 0, 12) + "…" : quote;
        return new Option(`「${markLabels[mark.action]}」の印を消す（${short}）`, `clear:${mark.correction_id}`);
      })
    );
    actionSelect.value = [...actionSelect.options].some(option => option.value === selected) ? selected : "correct";
  }
  const corrStartInput = el("input", null, "", {type: "number", min: "0", value: "0", "aria-label": "訂正開始位置"});
  const corrEndInput = el("input", null, "", {type: "number", min: "1", value: "1", "aria-label": "訂正終了位置"});
  const corrTextInput = el("textarea", null, "", {
    rows: 2,
    maxLength: 500,
    autocomplete: "off",
    placeholder: "訂正後の文を入力（原文は上書きされません）",
    "aria-label": "訂正後の文",
  });
  const heardCheck = el("input", null, "", {type: "checkbox", disabled: !playable});
  const saveCorrBtn = el("button", "訂正を保存", "button button-primary", {type: "button"});
  const corrFeedback = el("p", "", "hc-quiet", {role: "status"});

  let savingSegN = null;
  let otherSaving = false;
  function syncActionFields() {
    const filtered = skipped.has(currentSegN);
    const locked = filtered || !segByN.has(currentSegN) || savingSegN != null || otherSaving;
    actionSelect.disabled = corrStartInput.disabled = corrEndInput.disabled = locked;
    heardCheck.disabled = locked || !playable;
    corrTextInput.disabled = locked || actionSelect.value !== "correct";
    saveCorrBtn.disabled = locked;
    unavailable.textContent = filtered ? "この発言は絞り込みの対象外です。前後の発言へ移るか、絞り込みを解除してください。"
      : savingSegN != null ? `発言 #${savingSegN} の訂正を保存しています…`
      : otherSaving ? "ほかの録音の訂正を保存しています…" : "";
    unavailable.hidden = !unavailable.textContent;
  }
  actionSelect.onchange = syncActionFields;

  function renderComparison() {
    const seg = segByN.get(currentSegN);
    const corr = corrections?.[currentSegN];
    const rawText = corr?.raw_text ?? seg?.text ?? "";
    const draft = drafts.get(currentSegN);
    renderActionOptions(rawText, draft?.action);
    corrStartInput.value = draft?.start ?? "0";
    corrEndInput.value = draft?.end ?? String(Math.max(1, audioReviewCharLen(rawText)));
    corrTextInput.value = draft?.text ?? "";
    heardCheck.checked = Boolean(draft?.heard);
    syncActionFields();
    target.replaceChildren();
    if (!seg) {
      rawView.textContent = "比較する発言を選択してください。";
      confirmedView.textContent = "";
      return;
    }
    const time = Number.isFinite(seg.start_sample) ? audioReviewSampleTime(seg.start_sample) : "時刻未取得";
    const spans = spansBySeg.get(currentSegN);
    const assigned = spans?.some(sp => sp.source === "speaker_role" || sp.source === "segment_override");
    target.append(el("strong", `発言 #${currentSegN} ・ ${time}`), audioSpeakerBadge(spans, {
      diarizationState: assigned ? "ready" : speakerData?.diarization_state || states.speakers,
    }));
    const confText = corr?.confirmed_text ?? rawText;
    rawView.textContent = `認識原文（不変）: ${rawText}`;
    confirmedView.textContent = corr?.is_corrected ? `確認文（訂正後）: ${confText}` : "確認文: 認識原文のまま";
  }

  async function submitCorrection() {
    if (composing || saveCorrBtn.disabled || currentSegN == null) return;
    flushSearch();
    if (saveCorrBtn.disabled) return;
    // 保存を待つ間に別の発言へ移れる。結果は送った発言にだけ反映する。
    const sentSegN = currentSegN;
    const seg = segByN.get(sentSegN);
    if (!seg) return;
    const clearedMark = markSpans().find(mark => actionSelect.value === `clear:${mark.correction_id}`) || null;
    const action = clearedMark ? "revert" : actionSelect.value;
    const charStart = Number(corrStartInput.value);
    const charEnd = Number(corrEndInput.value);
    const rawText = corrections?.[sentSegN]?.raw_text ?? seg.text ?? "";
    const rawLen = audioReviewCharLen(rawText);
    if (!Number.isInteger(charStart) || !Number.isInteger(charEnd) || charStart < 0 || charEnd <= charStart || charEnd > rawLen) {
      corrFeedback.textContent = "訂正する文字範囲を正しく指定してください。";
      return;
    }
    const correctedText = action === "correct" ? corrTextInput.value : "";
    if (action === "correct" && (!correctedText || correctedText === audioReviewCharSlice(rawText, charStart, charEnd))) {
      corrFeedback.textContent = "原文と異なる訂正後の文を入力してください。";
      return;
    }
    const activeList = corrections?.[sentSegN]?.active_corrections || [];
    const revertTarget = action === "revert" ? clearedMark || activeList[activeList.length - 1] : null;
    if (action === "revert" && !revertTarget?.correction_id) {
      corrFeedback.textContent = "取り消せる訂正がありません。";
      return;
    }

    const expectedVersion = corrVersions.get(sentSegN) || 0;
    const payload = {
      patient: patient?.patient_id,
      visit: visit?.visit_id,
      audio: audioId,
      transcript_version: version,
      segment_n: sentSegN,
      char_start: action === "revert" ? revertTarget.char_start : charStart,
      char_end: action === "revert" ? revertTarget.char_end : charEnd,
      action,
      corrected_text: correctedText,
      reverts_correction_id: action === "revert" ? revertTarget.correction_id : null,
      heard_audio: Boolean(playable && heardCheck.checked),
      expected_version: expectedVersion,
      operation_id: audioReviewOpId("corr"),
    };

    if (onSavingChange?.(true) === false) return;
    savingSegN = sentSegN;
    let saveError = null;
    syncActionFields();
    corrFeedback.setAttribute("role", "status");
    corrFeedback.textContent = "";
    try {
      const saved = typeof onCorrectionSave === "function"
        ? await onCorrectionSave(payload)
        : await audioReviewCallPost(postFn, "audio.transcript.correction", payload, {quiet: true});
      const nextVer = Number.isInteger(saved?.version) ? saved.version : expectedVersion + 1;
      corrVersions.set(sentSegN, nextVer);
      if (corrections && typeof corrections === "object") {
        const prev = corrections[sentSegN] || {raw_text: rawText, confirmed_text: rawText, active_corrections: []};
        if (saved?.confirmed_text != null) {
          corrections[sentSegN] = {...prev, ...saved, latest_correction_version: nextVer, correction_version: nextVer};
        } else if (action === "correct") {
          const nextConfirmed = audioReviewCharSlice(rawText, 0, charStart) + correctedText + audioReviewCharSlice(rawText, charEnd, rawLen);
          const nextActive = [...(prev.active_corrections || []),
            ...(saved?.correction_id ? [{correction_id: saved.correction_id, char_start: charStart, char_end: charEnd, corrected_text: correctedText}] : [])];
          corrections[sentSegN] = {...prev, confirmed_text: nextConfirmed, is_corrected: true, active_corrections: nextActive, latest_correction_version: nextVer, correction_version: nextVer};
        } else if (clearedMark || markLabels[action]) {
          const key = (clearedMark?.action || action) + "_spans";
          const kept = (prev[key] || []).filter(mark => mark !== clearedMark);
          const added = !clearedMark && saved?.correction_id ? [{correction_id: saved.correction_id, action, char_start: charStart, char_end: charEnd}] : [];
          corrections[sentSegN] = {...prev, [key]: [...kept, ...added], latest_correction_version: nextVer, correction_version: nextVer};
        } else if (action === "revert") {
          const remaining = (prev.active_corrections || []).filter(c => c.correction_id !== revertTarget.correction_id);
          corrections[sentSegN] = {...prev, confirmed_text: remaining.length ? prev.confirmed_text : rawText, is_corrected: Boolean(remaining.length), active_corrections: remaining, latest_correction_version: nextVer, correction_version: nextVer};
        } else {
          corrections[sentSegN] = {...prev, latest_correction_version: nextVer, correction_version: nextVer};
        }
      }
      drafts.delete(sentSegN);
      const moved = currentSegN !== sentSegN ? "前に選んでいた発言の" : "";
      corrFeedback.textContent = moved + (clearedMark ? "印を消しました。" : "訂正を保存しました（認識原文は保持されています）。");
      if (!moved) renderComparison();
      await onCorrected?.(saved);
    } catch (error) {
      saveError = error;
      corrFeedback.setAttribute("role", "alert");
      const problem = error?.code === "version_conflict"
        ? "他の操作で訂正が更新されました。最新状態を確認してからやり直してください。"
        : error?.code === "audio_not_allowed"
          ? "音声が消去済みのため「音声を聞いて確認」は記録できません。"
          : (error?.message || "訂正を保存できませんでした。");
      corrFeedback.textContent = currentSegN === sentSegN ? problem : `発言 #${sentSegN} の訂正：${problem}`;
    } finally {
      savingSegN = null;
      onSavingChange?.(false, saveError);
      syncActionFields();
    }
  }

  saveCorrBtn.onclick = () => submitCorrection();

  // IME 変換中は再生・移動・確定のショートカットをすべて無視する。
  box.addEventListener("keydown", event => {
    if (audioReviewIsComposing(event, composing)) return;
    const tag = event.target?.tagName?.toLowerCase() || "";
    const inTextField = tag === "input" || tag === "textarea" || tag === "select";

    if ((event.ctrlKey || event.metaKey) && event.key === "Enter" && event.target === corrTextInput) {
      event.preventDefault();
      submitCorrection();
      return;
    }
    if (inTextField || event.altKey || event.ctrlKey || event.metaKey) return;

    if (event.key === " " || event.key === "Enter") {
      if (tag === "button") return;
      event.preventDefault();
      playCurrent();
    } else if (event.key === "n" || event.key === "N") {
      event.preventDefault();
      jumpNextTriage();
    } else if (event.key === "p" || event.key === "P") {
      event.preventDefault();
      stepSegment(-1);
    } else if (event.key === "b" || event.key === "B") {
      event.preventDefault();
      seekBack();
    }
  });

  compareBox.append(
    el("h5", "原文比較と訂正"),
    target,
    unavailable,
    rawView,
    confirmedView,
    el("div", null, "schedule-buttons",
      reviewField("操作", actionSelect),
      reviewField("開始位置", corrStartInput),
      reviewField("終了位置", corrEndInput)),
    reviewField("訂正後の文", corrTextInput),
    el("label", null, "hc-check", heardCheck, el("span", playable ? "音声を聞いて確認した" : "音声消去済みのため再生確認は不可")),
    ...(onCorrected ? [el("p", "保存すると会話の文字を再読み込みします。ほかの発言や録音の未保存の入力は消えます。", "hc-quiet")] : []),
    el("div", null, "schedule-buttons", saveCorrBtn),
    corrFeedback
  );

  box.append(
    el("h4", "要確認起点の確認と絞り込み"),
    statusChips,
    scopeNote,
    liveStatus,
    el("div", null, "schedule-buttons",
      prevBtn, playBtn, backBtn, nextBtn, nextTriageBtn, reviewField("速度", speedSelect)),
    el("div", null, "schedule-buttons",
      reviewField("話者", speakerFilter),
      reviewField("区間", rangeFilter),
      reviewField("用語", termInput),
      clearFilterBtn),
    ...(triageItems.length ? [triageList] : []),
    compareBox
  );

  renderComparison();

  box.setOtherSaving = busy => {
    otherSaving = busy;
    syncActionFields();
  };
  box.getTriageItems = () => [...triageItems];
  box.getSpeed = () => speed;
  box.getCurrentSegment = () => currentSegN;
  box.clearFilters = () => clearFilterBtn.onclick();
  return box;
}
