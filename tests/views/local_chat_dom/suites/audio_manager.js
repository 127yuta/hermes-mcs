"use strict";
// 訪問・カンファレンス録音UI統合、録音管理画面（事業所タブ）、および再生速度・保存済み訂正読込の DOM 契約検証。
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const {document, sandbox, content, find, findAll, button, settle, runTimers, storageUses, timers, listeners} = require("../runtime");
const {collected} = require("../registry");

const run = code => vm.runInContext(code, sandbox);

function ensureAudioManagerLoaded() {
  if (typeof sandbox.buildAudioManagerPanel === "function") return;
  const file = path.join(__dirname, "../../../../mcs/views/local_chat/audio_manager.js");
  vm.runInContext(fs.readFileSync(file, "utf8"), sandbox, {filename: file});
}

async function checkContextBannerAndBandIdentification() {
  const hc = run("hc");
  const priorMeta = hc.meta;
  const savedKeys = ["api", "hcPost"];
  const saved = Object.fromEntries(savedKeys.map(k => [k, sandbox[k]]));
  try {
    hc.meta = {
      ...hc.meta,
      visit_kinds: {regular: "定期訪問"},
      meeting_kinds: {"core.discharge_conference": "退院前カンファレンス"},
    };
    const visitBanner = sandbox.audioContextBanner(
      {context_kind: "visit", visit_id: 11, patient_id: 7, visit_date: "2026-12-28", start_time: "10:00", kind: "regular", same_day_index: 2},
      {patient_id: 7, name: "合成 花子"}
    );
    const vText = content(visitBanner);
    assert.match(vText, /訪問/);
    assert.match(vText, /合成 花子（患者ID 7）/);
    assert.match(vText, /2026年12月28日\(月\) 10:00/);
    assert.match(vText, /同日2回目/);
    assert.match(vText, /定期訪問/);

    const meetingBanner = sandbox.audioContextBanner(
      {context_kind: "meeting", meeting_id: 22, patient_id: 9, meeting_date: "2026-12-29", start_time: "14:00", end_time: "15:00", kind: "core.discharge_conference"},
      {patient_id: 9, name: "合成 太郎"}
    );
    const mText = content(meetingBanner);
    assert.match(mText, /カンファレンス/);
    assert.match(mText, /合成 太郎（患者ID 9）/);
    assert.match(mText, /2026年12月29日\(火\) 14:00〜15:00/);
    assert.match(mText, /退院前カンファレンス/);

    // audioBand shows unmistakable subject/context while recording and after ending
    const band = run("audioBand()");
    band.recording({
      stop: () => {},
      revoke: () => {},
      contextLabel: "カンファレンス",
      subjectSummary: "合成 太郎（患者ID 9） ・ 2026年12月29日(火) 14:00〜15:00 ・ 退院前カンファレンス",
    });
    const ctxEl = band.node.querySelector(".visit-audio-band-context");
    assert.ok(ctxEl && !ctxEl.hidden);
    assert.match(content(ctxEl), /カンファレンス/);
    assert.match(content(ctxEl), /合成 太郎（患者ID 9）/);
    assert.match(content(ctxEl), /退院前カンファレンス/);

    band.ended("録音を止めました。");
    assert.equal(ctxEl.hidden, false, "ended state retains whose recording finished");
    assert.match(content(ctxEl), /合成 太郎（患者ID 9）/);
    button(band.node, "閉じる").onclick();
    assert.equal(band.node.hidden, true);
  } finally {
    hc.meta = priorMeta;
    for (const k of savedKeys) sandbox[k] = saved[k];
  }
}

async function checkMeetingVoiceIntegrationAndLegacyHide() {
  const hc = run("hc");
  const prior = {meta: hc.meta, staff: hc.staff, actor: hc.actor};
  const savedApi = sandbox.api, savedPost = sandbox.hcPost, savedReview = sandbox.reviewAction;
  const apiCalls = [];
  let entry = null;
  try {
    hc.staff = [];
    hc.actor = 1;
    hc.meta = {
      ...hc.meta,
      meeting_kinds: {"core.care_team_meeting": "サービス担当者会議"},
      meeting_reasons: {},
      meeting_attendance: {},
    };
    const patient = {patient_id: 7, name: "合成 花子"};
    const meeting = {
      meeting_id: 55, patient_id: 7, version: 4, kind: "core.care_team_meeting",
      meeting_date: "2026-12-28", start_time: "15:00", end_time: "16:00", staff_ids: [],
    };
    sandbox.api = async (route, query) => {
      apiCalls.push({route, query: {...query}});
      if (route === "hc/audio-status") {
        return {
          meeting_id: 55, patient_id: 7, meeting_version: 4, consent_id: 9,
          recording_enabled: true, blocked: null, can_start: false, consent_agreed: true,
          live: null, segments: [{audio_id: 88, state: "sealed", seconds: 90, has_gap: false}],
          piece_max_samples: 16000, sample_rate: 16000, hold_pieces: 10,
        };
      }
      if (route === "hc/transcript") {
        return {
          meeting_id: 55, patient_id: 7,
          recordings: [{
            audio_id: 88, version: 1, state: "ready", segment_count: 1,
            created_at: 1766901600, samples: 16000 * 90, has_gap: false, playable: true, retryable: false,
          }],
        };
      }
      if (route === "hc/transcript-segments") {
        return {items: [{n: 0, start_sample: 0, end_sample: 16000 * 5, text: "会議の合成発言です。"}], next: null};
      }
      return {items: []};
    };
    entry = sandbox.meetingEntry(patient, meeting, () => {});
    document.body.append(entry);
    await settle();

    const voice = entry.querySelector(".meeting-voice");
    assert.ok(voice, "meetingEntry mounts meetingVoice");
    assert.ok(apiCalls.some(c => c.route === "hc/audio-status" && c.query.meeting === 55));
    assert.ok(apiCalls.some(c => c.route === "hc/transcript" && c.query.meeting === 55));
    assert.ok(apiCalls.some(c => c.route === "hc/transcript-segments" && c.query.meeting === 55 && c.query.audio === 88));
    const txt = content(voice);
    assert.match(txt, /カンファレンス/);
    assert.match(txt, /合成 花子（患者ID 7）/);
    assert.match(txt, /サービス担当者会議/);
    assert.match(txt, /このカンファレンスの録音 01:30/);
    assert.match(txt, /会議の合成発言です。/);
    entry.querySelector(".meeting-audio")?.remove();
    entry.querySelector(".meeting-transcript")?.remove();
    entry.remove();
    run("audioForget()");

    // Legacy tests returning {items: []} keep meeting recorder and transcript cleanly hidden without throwing
    sandbox.api = async () => ({items: []});
    entry = sandbox.meetingEntry(patient, meeting, () => {});
    document.body.append(entry);
    await settle();
    assert.equal(entry.querySelector(".meeting-audio").hidden, true);
    assert.equal(entry.querySelector(".meeting-transcript").hidden, true);
  } finally {
    entry?.querySelector(".meeting-audio")?.remove();
    entry?.querySelector(".meeting-transcript")?.remove();
    entry?.remove();
    run("audioForget()");
    Object.assign(hc, prior);
    sandbox.api = savedApi;
    sandbox.hcPost = savedPost;
  }
}

async function checkAudioManagerPanelAndLocalSummaryFlow() {
  ensureAudioManagerLoaded();
  const hc = run("hc");
  const prior = {meta: hc.meta, actor: hc.actor, readOnly: hc.readOnly, enabled: hc.enabled, scope: hc.scope};
  const savedTimers = {setTimeout: sandbox.setTimeout, clearTimeout: sandbox.clearTimeout};
  const apiCalls = [];
  const postCalls = [];
  const navigated = [];
  const storageBefore = storageUses.length;
  let panel = null;
  const originalMedia = sandbox.matchMedia;
  const stacked = {matches: true};
  sandbox.matchMedia = query => query === "(max-width: 899px)" ? stacked : undefined;
  let summaryDone = false;
  let pollCalls = 0;

  try {
    hc.actor = 1;
    hc.readOnly = false;
    hc.enabled = true;
    hc.scope = "all";
    hc.meta = {
      ...hc.meta,
      visit_kinds: {regular: "定期訪問"},
      meeting_kinds: {"core.discharge_conference": "退院前カンファレンス"},
    };

    const listItems = [
      {
        audio_id: 101, context_kind: "visit", visit_id: 41, patient_id: 7, patient_name: "合成 花子",
        date: "2026-12-28", start_time: "10:00", kind: "regular", kind_label: "定期訪問",
        samples: 16000 * 125, state: "sealed", transcript_state: "ready", job_stage: "done", progress_stage: "done",
        has_gap: false, playable: true, review_state: "unreviewed", summary_status: "interrupted", version: 1,
      },
      {
        audio_id: 102, context_kind: "meeting", meeting_id: 55, patient_id: 9, patient_name: "合成 太郎",
        date: "2026-12-28", start_time: "14:00", end_time: "15:00", kind: "core.discharge_conference",
        kind_label: "退院前カンファレンス", samples: 16000 * 300, state: "sealed", transcript_state: "offsite_excluded",
        progress_stage: "offsite_excluded", has_gap: false, playable: false, review_state: "", summary_status: "none", version: null,
      },
    ];

    const detail101 = () => ({
      recording: listItems[0],
      progress: {
        stage: "ready",
        retention_until: "2027-01-27",
        has_gap: false,
        retryable: false,
      },
      transcript: {
        items: [
          {n: 0, start_sample: 0, end_sample: 16000 * 5, text: "朝の薬は問題なく飲めています。", confirmed_text: "朝の薬は忘れずに飲めています。", is_corrected: true},
          {n: 1, start_sample: 16000 * 60, end_sample: 16000 * 70, text: "めまいは少し減ってきました。"},
        ],
        next: null,
      },
      marks: [{mark_id: 1, sample_offset: 16000 * 60, segment_n: 1, label: "症状変化"}],
      review: {state: "unreviewed", version: 0},
      summary: {
        status: summaryDone ? "ready" : "none",
        purpose: "core.audio_summary",
        target_id: 101,
        run_id: null,
        updated_at: summaryDone ? 1766905200 : null,
        can_start: true,
        unavailable_reason: "",
        fields: summaryDone
          ? [{field: "key_points", label: "会話の要点", text: "めまいは軽減傾向。", refs: [{turn: 1, start: 0, end: 13, quote: "めまいは少し減ってきました。"}]}]
          : [{field: "key_points", label: "会話の要点", text: "朝の服薬は継続できている。", refs: [{turn: 1, start: 0, end: 13, quote: "めまいは少し減ってきました。"}]}],
      },
    });

    const detail102 = {
      recording: listItems[1],
      progress: {stage: "offsite_excluded", has_gap: false, retryable: false, blocked_reason: "transcription_needs_diarization"},
      transcript: {items: [], next: null},
      marks: [],
      review: {},
      summary: {status: "none", can_start: false, blocked_reason: "offsite_excluded",
        unavailable_reason: "この台帳には文字起こしの本文がないため、要約を作成できません。", fields: []},
    };

    let holdList, holdDetail;
    const apiFn = async (route, query) => {
      apiCalls.push({route, query: {...query}});
      if (route === "hc/audio-recordings") {
        if (holdList) return holdList(query);
        let items = [...listItems];
        if (query.context) items = items.filter(i => i.context_kind === query.context);
        if (query.q) items = items.filter(i => i.patient_name.includes(query.q));
        return {
          items,
          counts: {total: listItems.length, visit: 1, meeting: 1, active: 0, ready: 1, failed: 0, deleted: 0},
          summary_purposes: {visit: "core.audio_summary", meeting: "core.audio_summary"},
        };
      }
      if (route === "hc/audio-recording") {
        if (holdDetail) return holdDetail();
        if (query.audio === 101) return detail101();
        if (query.audio === 102) return detail102;
        throw new Error("not_found");
      }
      if (route === "hc/inference-run") {
        pollCalls += 1;
        if (pollCalls === 1) return {state: "running", completed: 1, total: 2};
        summaryDone = true;
        return {state: "done"};
      }
      throw new Error(`unexpected ${route}`);
    };

    const postFn = async (op, body) => {
      postCalls.push({op, body: {...body}});
      if (op === "inference.start") return {state: "running", run: "run-local-1"};
      if (op === "audio.review.save") return {review: {state: body.state, version: (body.expected_version || 0) + 1}};
      return {};
    };

    panel = sandbox.buildAudioManagerPanel({
      apiFn,
      postFn,
      onNavigateTarget: rec => navigated.push(rec.audio_id),
      pollIntervalMs: 10,
    });
    document.body.append(panel);
    const refresh = button(panel, "更新");
    refresh.focus();
    await panel.load();
    assert.equal(document.activeElement, refresh);
    await settle();

    const text = content(panel);
    assert.match(text, /全件 2件/);
    assert.match(text, /訪問 1件/);
    assert.match(text, /カンファレンス 1件/);
    assert.match(text, /合成 花子（患者ID 7）/);
    assert.match(text, /合成 太郎（患者ID 9）/);
    assert.match(text, /処理進捗/);
    assert.match(text, /朝の薬は忘れずに飲めています。/);
    assert.match(text, /訂正済み/);
    assert.match(text, /ローカルAIだけで要約を作成します/);

    // Evidence quote jump focuses and highlights the exact segment
    const evBtn = find(panel, node => node.tagName === "button" && /発言 #1/.test(node.textContent));
    assert.ok(evBtn, "evidence jump button rendered");
    await evBtn.onclick();
    const hitRow = find(panel, node => node.tagName === "li" && node.dataset?.n === "1");
    assert.ok(hitRow.classList.contains("is-evidence-hit"));
    assert.equal(document.activeElement, hitRow);

    // Local AI summary start + poll + completion reload
    const startBtn = button(panel, "ローカルAIで要約を作成");
    assert.ok(startBtn);
    await startBtn.onclick();
    await settle();
    assert.equal(postCalls[0].op, "inference.start");
    assert.equal(postCalls[0].body.purpose, "core.audio_summary");
    assert.equal(postCalls[0].body.target, 101);
    await runTimers();
    await settle();
    assert.match(content(panel), /要約を作成しています（1\/2）。画面を離れても続きます。/);
    document.visibilityState = "hidden";
    try {
      await runTimers();
      assert.equal(pollCalls, 1, "a hidden page does not ask");
    } finally {
      delete document.visibilityState;
    }
    await runTimers();
    await settle();
    assert.match(content(panel), /めまいは軽減傾向。/);

    // Review state save
    await button(panel, "確認済み").onclick();
    await settle();
    assert.ok(postCalls.some(c => c.op === "audio.review.save" && c.body.state === "reviewed"));

    // Navigate to original visit
    button(panel, "元の訪問を開く").onclick();
    assert.deepEqual(navigated, [101]);

    // Switch to conference recording (offsite_excluded)
    await panel.selectRecording(102);
    await settle();
    const confText = content(panel);
    assert.match(confText, /退院前カンファレンス/);
    assert.match(confText, /この台帳には文字起こしの本文がないため、要約を作成できません。/);
    assert.match(confText, /話者分離の同意がないか、設定が無効のため、この録音は文字にできません/);
    assert.doesNotMatch(confText, /ローカルAIで要約を作成$/m, "no start button while a summary cannot start");
    assert.match(confText, /元の会議を開く/);

    const [visit, meeting] = panel.querySelectorAll(".audio-manager-item");
    const first = visit.onclick();
    const last = meeting.onclick();
    await Promise.all([first, last]);
    const heading = panel.querySelector(".audio-context-banner");
    assert.equal(document.activeElement, heading);
    assert.equal(heading.getAttribute("role"), "heading");
    assert.match(content(heading), /合成 太郎/);
    button(panel, "録音一覧に戻る").onclick();
    assert.equal(document.activeElement, meeting);
    const pending = visit.onclick();
    refresh.focus();
    await pending;
    assert.equal(document.activeElement, refresh, "a delayed detail must not steal focus");
    await panel.selectRecording(102);
    assert.equal(document.activeElement, refresh, "programmatic selection keeps focus");
    stacked.matches = false;
    meeting.focus();
    await meeting.onclick();
    assert.equal(document.activeElement, meeting, "wide screen keeps list focus");

    // Filter by context = meeting
    const ctxSelect = find(panel, node => node.tagName === "select" && node.getAttribute?.("aria-label") === "種別で絞り込み");
    assert.ok(ctxSelect, "context filter select found");
    ctxSelect.value = "meeting";
    await ctxSelect.onchange();
    await settle();
    assert.equal(panel.querySelectorAll(".audio-manager-item").length, 1);

    stacked.matches = true;
    const search = find(panel, node => node.getAttribute?.("aria-label") === "患者検索");
    const typeSearch = value => {
      search.focus();
      search.value = value;
      search.dispatchEvent(new sandbox.Event("input"));
    };
    const cleared = () => {
      assert.equal(panel.getSelectedAudioId(), null);
      assert.equal(panel.getActiveDetail(), null);
      assert.equal(panel.querySelectorAll(".audio-manager-item").length, 0);
      assert.equal(panel.querySelector(".audio-manager-detail-pane").querySelectorAll("button").length, 0);
      assert.equal(document.activeElement, search);
    };
    ctxSelect.value = "";
    await ctxSelect.onchange();
    await panel.selectRecording(102);
    refresh.focus();
    await refresh.onclick();
    assert.equal(panel.getSelectedAudioId(), 102);
    assert.equal(document.activeElement, refresh);
    const reads = [];
    holdList = query => new Promise((resolve, reject) => reads.push({query, resolve, reject}));
    typeSearch("花子");
    cleared();
    await runTimers();
    assert.equal(reads[0].query.q, "花子");
    reads[0].reject(new Error("network"));
    await settle();
    cleared();
    assert.match(content(panel), /録音の一覧を読み込めませんでした/);

    typeSearch("太郎");
    await runTimers();
    typeSearch("花子");
    await runTimers();
    reads[2].resolve({items: [listItems[0]]});
    await settle();
    reads[1].resolve({items: [listItems[1]]});
    await settle();
    assert.equal(panel.getSelectedAudioId(), 101);
    assert.equal(document.activeElement, search);
    let finishDetail;
    holdDetail = () => new Promise(resolve => {finishDetail = resolve;});
    const delayed = panel.querySelector(".audio-manager-item").onclick();
    typeSearch("該当なし");
    await runTimers();
    reads[3].resolve({items: []});
    await settle();
    finishDetail(detail101());
    await delayed;
    cleared();
    assert.match(content(panel), /条件に合う録音がありません/);

    // Filter empty state
    const prevCalls = apiCalls.length;
    ctxSelect.value = "";
    const emptyPanel = sandbox.buildAudioManagerPanel({
      apiFn: async route => route === "hc/audio-recordings" ? {items: [], counts: {total: 0}} : {},
      postFn,
    });
    document.body.append(emptyPanel);
    await emptyPanel.load();
    await settle();
    assert.match(content(emptyPanel), /条件に合う録音データは見つかりませんでした/);
    emptyPanel.dispose();
    emptyPanel.remove();

    // Error state with retry
    const errPanel = sandbox.buildAudioManagerPanel({
      apiFn: async () => {throw new Error("network");},
      postFn,
    });
    document.body.append(errPanel);
    await errPanel.load();
    await settle();
    assert.match(content(errPanel), /録音の一覧を読み込めませんでした/);
    errPanel.dispose();
    errPanel.remove();

    assert.equal(storageUses.length, storageBefore, "audio manager uses zero browser storage");
    assert.ok(apiCalls.length >= prevCalls);
  } finally {
    panel?.dispose();
    panel?.remove();
    Object.assign(hc, prior);
    if (originalMedia) sandbox.matchMedia = originalMedia;
    else delete sandbox.matchMedia;
    sandbox.setTimeout = savedTimers.setTimeout;
    sandbox.clearTimeout = savedTimers.clearTimeout;
  }
}

async function checkClipPlaybackReleasesWhenTheRangeChanges() {
  ensureAudioManagerLoaded();
  const hc = run("hc");
  const prior = {meta: hc.meta, actor: hc.actor, readOnly: hc.readOnly, enabled: hc.enabled, scope: hc.scope};
  const savedKeys = ["AudioContext", "atob"];
  const saved = Object.fromEntries(savedKeys.map(k => [k, sandbox[k]]));
  let context = null, panel = null, starts = 0;
  try {
    class AudioContext {
      constructor() {context = this; this.currentTime = 0; this.destination = {};}
      async resume() {}
      async close() {this.closed = true;}
      createBuffer(_channels, length, rate) {
        const data = new Float32Array(length);
        return {duration: length / rate, getChannelData: () => data};
      }
      createBufferSource() {return {connect() {}, start: () => {starts += 1;}, stop() {}, onended: null};}
    }
    Object.assign(sandbox, {AudioContext, atob: t => Buffer.from(t, "base64").toString("binary")});
    Object.assign(hc, {actor: 1, readOnly: false, enabled: true, scope: "all",
      meta: {...hc.meta, visit_kinds: {regular: "定期訪問"}}});
    const recording = {audio_id: 101, context_kind: "visit", visit_id: 41, patient_id: 7, patient_name: "合成 花子",
      date: "2026-12-28", samples: 16000, state: "sealed", transcript_state: "ready", playable: true, version: 1};
    panel = sandbox.buildAudioManagerPanel({
      apiFn: async route => {
        if (route === "hc/audio-recordings") return {items: [recording], counts: {total: 1}};
        if (route === "hc/audio-recording") return {recording, progress: {stage: "ready"}, marks: [], review: {},
          summary: {status: "none", fields: []},
          transcript: {items: [{n: 0, start_sample: 0, end_sample: 16000, text: "合成の発言です。"}], next: null}};
        // 音声の応答を待つ間に表示範囲が変わる。
        hc.scope = "mine";
        return {pcm: "AAA=", sample_rate: 16000, next_offset: 1};
      },
      postFn: async () => ({}),
    });
    document.body.append(panel);
    await panel.load();
    await panel.selectRecording(101);
    await settle();
    const play = find(panel, node => node.tagName === "button" && /から聞く/.test(node.textContent));
    await play.onclick();
    assert.equal(starts, 0, "audio received after the range changed is never played");
    assert.equal(context.closed, true);
    assert.match(play.textContent, /から聞く/);
  } finally {
    panel?.dispose();
    panel?.remove();
    Object.assign(hc, prior);
    Object.assign(sandbox, saved);
  }
}

async function checkTranscriptPlaybackRateAndSavedCorrections() {
  const savedKeys = ["AudioContext", "AbortController", "atob", "setInterval", "clearInterval", "api", "hcPost"];
  const saved = Object.fromEntries(savedKeys.map(k => [k, sandbox[k]]));
  const log = [];
  const reads = [];
  let box = null;

  try {
    const sources = [];
    const ctxRef = {current: null};
    class AudioContext {
      constructor() {this.currentTime = 0; this.destination = {}; ctxRef.current = this;}
      async resume() {}
      async close() {this.closed = true;}
      createBuffer(_ch, len, rate) {
        const data = new Float32Array(len);
        return {duration: len / rate, getChannelData: () => data};
      }
      createBufferSource() {
        const src = {
          playbackRate: {value: 1},
          connect() {},
          start: at => log.push(`start ${at.toFixed(2)}@${src.playbackRate.value}`),
          stop: () => log.push("stop"),
          onended: null,
        };
        sources.push(src);
        return src;
      }
    }
    class AbortController {
      constructor() {this.signal = {aborted: false};}
      abort() {this.signal.aborted = true;}
    }
    const pcm = n => Buffer.from(new Int16Array(n).buffer).toString("base64");
    Object.assign(sandbox, {
      AudioContext,
      AbortController,
      atob: t => Buffer.from(t, "base64").toString("binary"),
      setInterval: () => 1,
      clearInterval: () => {},
    });

    sandbox.api = async (route, query) => {
      reads.push({route, query: {...query}});
      if (route === "hc/transcript") {
        return {
          visit_id: 41, patient_id: 7,
          recordings: [{
            audio_id: 5, version: 2, state: "ready", segment_count: 1,
            created_at: 1766538000, samples: 16000 * 20, has_gap: false, playable: true, retryable: false,
          }],
        };
      }
      if (route === "hc/transcript-segments") {
        return {items: [{n: 0, start_sample: 0, end_sample: 16000 * 20, text: "元の認識テキストです"}], next: null};
      }
      if (route === "hc/transcript-marks") return {marks: []};
      if (route === "hc/transcript-speakers") return {diarization_visible: false, segments: []};
      if (route === "hc/transcript-segment-confirmed") {
        return {
          segment_n: 0,
          raw_text: "元の認識テキストです",
          confirmed_text: "訂正後の確認文です",
          active_corrections: [{correction_id: 77, char_start: 0, char_end: 10, corrected_text: "訂正後の確認文です"}],
          inaudible_spans: [],
          needs_check_spans: [],
          correction_version: 3,
          latest_correction_version: 3,
          is_corrected: true,
        };
      }
      if (route === "hc/audio-clip") {
        return query.offset === 0
          ? {sample_rate: 16000, pcm: pcm(160000), next_offset: 160000}
          : {sample_rate: 16000, pcm: pcm(160000), next_offset: null};
      }
      return {};
    };

    const handle = sandbox.visitTranscript(
      {visit_id: 41, patient_id: 7, visit_date: "2026-12-28", start_time: "10:00", kind: "visit", status: "planned"},
      {patient_id: 7, name: "合成 花子"}
    );
    box = handle.box;
    document.body.append(box);
    await settle();

    // Test playbackRate = 1.5x schedules 2nd 10s clip at 10 / 1.5 = 6.67s (no gap!)
    run("transcriptPlayer.setRate(1.5)");
    const play = button(box, "00:00 から聞く");
    play.onclick();
    await settle();
    await runTimers();
    await settle();
    assert.deepEqual(log.slice(0, 2), ["start 0.00@1.5", "start 6.67@1.5"]);

    // Mid-playback rate change from 1.5x to 0.75x at t=2s:
    // consumed buffer = 2 * 1.5 = 3s, remaining = 7s, new endTime = 2 + 7 / 0.75 = 11.33s!
    // Pending 2nd clip is stopped & rescheduled at 11.33s (no overlap!)
    ctxRef.current.currentTime = 2;
    run("transcriptPlayer.setRate(0.75)");
    assert.equal(log[2], "stop");
    assert.equal(log[3], "start 11.33@0.75");
    run("transcriptPlayer.stop()");
    run("transcriptPlayer.setRate(1)");

    // Open triage tools -> must load hc/transcript-segment-confirmed and show saved confirmed text!
    const tools = box.querySelector(".transcript-review-tools");
    assert.ok(tools);
    tools.open = true;
    await tools.ontoggle();
    await settle();
    assert.ok(reads.some(r => r.route === "hc/transcript-segment-confirmed" && r.query.segment === 0));
    assert.match(content(tools), /訂正後の確認文です/);
  } finally {
    run("transcriptPlayer.stop()");
    run("transcriptPlayer.setRate(1)");
    box?.remove();
    for (const k of savedKeys) sandbox[k] = saved[k];
  }
}

async function checkMeetingRunWorkspaceIntegration() {
  const hc = run("hc");
  const prior = {meta: hc.meta, staff: hc.staff, actor: hc.actor, view: hc.view, patient: hc.patient, readOnly: hc.readOnly};
  const savedApi = sandbox.api, savedPost = sandbox.hcPost, savedReview = sandbox.reviewAction;
  let entry = null;
  try {
    hc.staff = [];
    hc.actor = 1;
    hc.view = "patients";
    hc.patient = 7;
    hc.readOnly = false;
    hc.meta = {
      ...hc.meta,
      meeting_kinds: {"core.discharge_conference": "退院前カンファレンス"},
      meeting_reasons: {discharge: "退院前"},
      meeting_attendance: {attend: "出席"},
    };
    const patient = {patient_id: 7, name: "合成 太郎", birth_date: "1939-11-02", allergies: ["ペニシリン"]};
    const meeting = {
      meeting_id: 66, patient_id: 7, version: 2, kind: "core.discharge_conference",
      meeting_date: "2026-12-28", start_time: "13:30", end_time: "14:15",
      place: "みほん市民病院 3階", attendance: "attend", staff_ids: [],
      decided_note: "退院当日に初回訪問を実施",
    };
    sandbox.api = async (route, query) => {
      if (route === "hc/audio-status") {
        return {
          meeting_id: 66, patient_id: 7, meeting_version: 2, consent_id: 9,
          recording_enabled: true, blocked: null, can_start: true, consent_agreed: true,
          live: null, segments: [{audio_id: 99, state: "sealed", seconds: 120, has_gap: false}],
          piece_max_samples: 16000, sample_rate: 16000, hold_pieces: 10,
        };
      }
      if (route === "hc/transcript") {
        return {
          meeting_id: 66, patient_id: 7,
          recordings: [{
            audio_id: 99, version: 1, state: "ready", segment_count: 1,
            created_at: 1766901600, samples: 16000 * 120, has_gap: false, playable: true, retryable: false,
          }],
        };
      }
      if (route === "hc/transcript-segments") {
        return {items: [{n: 0, start_sample: 0, end_sample: 16000 * 6, text: "1月4日の退院予定です。"}], next: null};
      }
      if (route === "hc/audio-recordings") {
        return {items: [{audio_id: 99, meeting_id: 66, context_kind: "meeting", patient_id: 7}]};
      }
      if (route === "hc/audio-recording") {
        return {
          recording: {audio_id: 99, meeting_id: 66, version: 1},
          summary: {
            status: "ready", can_start: true, purpose: "core.meeting_summary", target_id: 66,
            fields: [{field: "overview", label: "会議の要点", text: "1月4日退院予定。", refs: [{turn: 0, start: 0, end: 11, quote: "1月4日の退院予定です。"}]}],
          },
        };
      }
      if (route === "hc/organizations") return {items: []};
      return {items: []};
    };

    entry = sandbox.meetingEntry(patient, meeting, () => {});
    document.body.append(entry);
    await settle();

    const voiceBefore = entry.querySelector(".meeting-voice");
    assert.ok(voiceBefore);
    const startBtn = button(entry, "カンファレンスを始める（録音・入力）");
    assert.ok(startBtn, "meetingEntry offers live conference run button");
    // The summary card reads only while it is on the page, so it must be asked after the workspace is attached.
    // connectByParent makes the fake DOM keep a part disconnected until then, as a browser does.
    try {
      globalThis.connectByParent = true;
      await startBtn.onclick();
      await settle();
    } finally {
      globalThis.connectByParent = false;
    }

    const runEl = entry.querySelector(".meeting-run");
    assert.ok(runEl, "meeting-run workspace opens inside entry");
    assert.equal(runEl.querySelector(".audio-manager-summary-text")?.textContent, "1月4日退院予定。", "the summary is read once the workspace is on the page");
    assert.equal(runEl.querySelector(".meeting-voice"), voiceBefore, "borrows existing meeting-voice without duplicating recorder");
    const formEl = runEl.querySelector("form");
    assert.ok(formEl && formEl.classList.contains("meeting-form"), "renders live meetingForm alongside recording");
    assert.equal(runEl.querySelector(".meeting-template-bar"), null, "does not render template picker UI in conference screen");
    assert.equal(button(runEl, "退院前カンファレンス用を適用"), null, "no manual template picker button shown");
    assert.equal(button(runEl, "担当者会議（第4表）用を適用"), null, "no care team template picker button shown");
    assert.equal(formEl.querySelector('[name="participants_note"]'), null, "main conference form hides participants input");

    // Start-of-conference structured participants form (role + name, dynamic add) -> save -> disappears from main & moves to separate list card
    const setupCard = runEl.querySelector(".meeting-participants-setup");
    assert.ok(setupCard, "shows start-of-conference participants setup form when unrecorded");
    const firstRow = setupCard.querySelector(".meeting-participant-row");
    firstRow.querySelector("select").value = "主治医";
    firstRow.querySelector("select").onchange();
    firstRow.querySelectorAll("input")[1].value = "合成 医師";
    button(setupCard, "＋ 参加者を追加").onclick();
    const rows = setupCard.querySelectorAll(".meeting-participant-row");
    assert.equal(rows.length, 2, "dynamically adds participant rows");
    rows[1].querySelector("select").value = "家族";
    rows[1].querySelector("select").onchange();
    rows[1].querySelectorAll("input")[1].value = "長男";

    const meetingUpdates = [];
    sandbox.hcPost = async (op, body) => {
      meetingUpdates.push({op, body});
      if (op === "meeting.update") {
        return {record: {...meeting, version: 3, participants_note: body.values.participants_note}};
      }
      return {};
    };
    await button(setupCard, "参加者を保存").onclick();
    await settle();
    assert.equal(meetingUpdates.length, 1);
    assert.equal(meetingUpdates[0].op, "meeting.update");
    assert.equal(meetingUpdates[0].body.values.participants_note, "主治医：合成 医師\n家族：長男");
    assert.equal(runEl.querySelector(".meeting-participants-setup"), null, "participants setup form disappears from main pane after saving");
    const listCard = runEl.querySelector(".meeting-participants-card");
    assert.ok(listCard, "renders separate participants list card");
    assert.match(content(listCard), /参加者一覧（2名）/);
    assert.match(content(listCard), /主治医/);
    assert.match(content(listCard), /合成 医師/);
    assert.match(content(listCard), /家族/);
    assert.match(content(listCard), /長男/);

    // Opening conference workspace auto-expands discharge template into empty fields while preserving pre-filled decided_note
    const decidedInput = formEl.querySelector('[name="decided_note"]');
    const conveyedInput = formEl.querySelector('[name="conveyed_note"]');
    const handoverInput = formEl.querySelector('[name="medication_handover"]');
    const nextInput = formEl.querySelector('[name="next_steps"]');
    assert.equal(decidedInput.value, "退院当日に初回訪問を実施", "never overwrites already-saved field");
    assert.match(conveyedInput.value, /在宅側の受入体制・提案/, "auto-expands discharge template on open");
    assert.match(handoverInput.value, /管理方法/, "auto-expands discharge medication_handover on open");

    // Switching meeting kind auto-swaps unedited template fields to care team (第4表) template & clears discharge-only auto fields
    const kindInput = formEl.querySelector('[name="kind"]');
    kindInput.value = "core.care_team_meeting";
    kindInput.onchange();
    assert.match(conveyedInput.value, /専門的見地からの意見/, "auto-swaps unedited field on kind change");
    assert.match(nextInput.value, /残された課題/, "auto-swaps next_steps to care team template");
    assert.equal(handoverInput.value, "", "clears unedited discharge-only auto field when switching to care team");
    assert.equal(decidedInput.value, "退院当日に初回訪問を実施", "existing user input stays intact");

    // Human-edited field is never overwritten on subsequent kind switch
    conveyedInput.value = "手入力した専門職コメント";
    kindInput.value = "core.discharge_conference";
    kindInput.onchange();
    assert.equal(conveyedInput.value, "手入力した専門職コメント", "human-edited field is preserved");
    assert.match(content(runEl), /合成 太郎/);
    assert.match(content(runEl), /退院前カンファレンス/);
    assert.match(content(runEl), /1月4日退院予定/);
    assert.match(content(runEl), /1月4日の退院予定です/);

    // Creating a new meeting form expands the template automatically when schedule date/time is set
    const freshForm = sandbox.meetingForm(7, null, () => {});
    assert.equal(freshForm.querySelector(".meeting-template-bar"), null, "no template picker bar in fresh meetingForm");
    const freshKind = freshForm.querySelector('[name="kind"]');
    const freshDate = freshForm.querySelector('[name="meeting_date"]');
    const freshDecided = freshForm.querySelector('[name="decided_note"]');
    freshKind.value = "core.care_team_meeting";
    freshKind.onchange();
    assert.equal(freshDecided.value, "", "waits until date/time is set before auto-expanding");
    freshDate.value = "2026-12-29";
    freshDate.dispatchEvent(new sandbox.Event("change", {bubbles: true}));
    assert.match(freshDecided.value, /検討した項目/, "auto-expands template when schedule date is set");

    // Scheduling a conference from the calendar auto-expands the kind's template into the created values
    const savedRecordActions = sandbox.recordActions, savedReadPatients = sandbox.readPatientRows;
    const schedSubmitted = [];
    try {
      hc.staff = [{staff_id: 1, name: "合成 職員", active: true}];
      hc.meta = {
        ...hc.meta,
        meeting_kinds: {
          "core.discharge_conference": "退院前カンファレンス",
          "core.care_team_meeting": "サービス担当者会議",
        },
      };
      sandbox.readPatientRows = async () => [{patient_id: 7, name: "合成 太郎", status: "active"}];
      sandbox.recordActions = (...args) => ({...savedRecordActions(...args), submit: req => schedSubmitted.push(req)});
      const sched = sandbox.scheduleConference("2026-12-29", 1, () => {});
      sched.open = true;
      await sched.ontoggle();
      const [schedKind, schedPatient] = sched.querySelectorAll("select");
      const [schedStart, schedEnd] = sched.querySelectorAll("input").filter(i => i.type === "time");
      for (const f of [sched.querySelector('[name="travel_before"]'), sched.querySelector('[name="travel_after"]')]) {
        f.reportValidity = () => true;
      }
      schedKind.value = "core.discharge_conference";
      schedPatient.value = "7";
      schedStart.value = "10:00";
      schedEnd.value = "10:45";
      button(sched, "会議の予定を確認").onclick();
      assert.equal(schedSubmitted.length, 1);
      assert.equal(schedSubmitted[0].body.values.participants_note, undefined, "participants are entered at conference start");
      assert.match(schedSubmitted[0].body.values.decided_note, /病状・ADL・生活環境/, "scheduleConference auto-expands discharge template");
      assert.match(schedSubmitted[0].body.values.medication_handover, /管理方法/, "scheduleConference includes discharge handover template");
    } finally {
      sandbox.recordActions = savedRecordActions;
      sandbox.readPatientRows = savedReadPatients;
      hc.staff = [];
    }

    // Unsaved template edits are protected by leaveEditors; confirming discard closes cleanly
    sandbox.reviewAction = async () => false;
    await runEl.closeRun();
    await settle();
    assert.ok(entry.querySelector(".meeting-run"), "unsaved template edits block accidental close");

    sandbox.reviewAction = async () => true;
    await runEl.closeRun();
    await settle();
    assert.equal(entry.querySelector(".meeting-run"), null, "workspace closes cleanly after confirm");
    assert.equal(entry.querySelector(".meeting-voice"), voiceBefore, "restores meeting-voice via giveBack");
  } finally {
    entry?.querySelector(".meeting-audio")?.remove();
    entry?.querySelector(".meeting-transcript")?.remove();
    entry?.remove();
    run("audioForget()");
    Object.assign(hc, prior);
    sandbox.api = savedApi;
    sandbox.hcPost = savedPost;
    sandbox.reviewAction = savedReview;
  }
}

async function checkRecordingNavigation() {
  ensureAudioManagerLoaded();
  const hc = run("hc"), saved = {...hc}, setScreen = sandbox.setScreen, active = document.activeElement;
  const rows = Array.from({length: 51}, (_, i) => ({
    audio_id: i + 1, patient_id: 7, patient_name: "合成 訪問", recorded_date: "2026-12-28",
    context_kind: i ? "meeting" : "visit", visit_id: i ? null : 41, meeting_id: i ? 55 : null,
    transcript_state: "ready", transcript_version: 2,
  }));
  const offsets = [], details = [];
  let destination, fail = true, wrongPatient = false;
  const panel = sandbox.buildAudioManagerPanel({apiFn: async (route, {audio, offset, limit}) => {
    if (route === "hc/audio-recordings") {
      offsets.push(offset);
      return {items: rows.slice(offset, offset + limit), more: offset + limit < rows.length};
    }
    details.push(audio);
    if (audio === 50 && fail) {
      fail = false;
      throw new Error("合成の読取失敗");
    }
    return {recording: wrongPatient ? {...rows[audio - 1], patient_id: 8} : rows[audio - 1],
      transcript: {version: 2, items: [{n: 3, start_sample: 0, text: "合成の発言"}]},
      summary: {status: "ready", fields: [{field: "decided", text: "合成の要点",
        refs: [{audio_id: 50, segment: 3, version: 2}]}]}};
  }});
  const page = sandbox.el("div");
  document.body.append(panel, page);
  try {
    sandbox.setScreen = (screen, options) => {
      assert.equal(screen, "patients");
      destination = options;
    };
    await panel.load();
    button(panel, "元の訪問を開く").onclick();
    assert.deepEqual({...destination.section}, {visit: 41, date: "2026-12-28"});
    await button(panel, "さらに表示").onclick();
    await panel.querySelector('[data-audio-id="51"]').onclick();
    await button(panel, "更新").onclick();
    assert.deepEqual(offsets, [0, 50, 0, 50]);
    assert.deepEqual(details, [1, 51, 51]);
    assert.equal(panel.getSelectedAudioId(), 51);
    button(panel, "元の会議を開く").onclick();
    assert.equal(destination.section, "meetings");
    Object.assign(hc, {mode: "patients", patient: 7, patientIdentity: {patient_id: 7}, page});
    const heading = sandbox.el("h3", "会議"), section = sandbox.el("section", null, "", heading);
    section.dataset.registerSection = "meetings";
    const entries = [54, 55].map(meeting_id => sandbox.registerRecord(sandbox.el("article"),
      {meeting_id, patient_id: 7}, "meeting_id"));
    section.append(...entries);
    page.append(section);
    heading.focus();
    await destination.onShown("edit");
    assert.equal(document.activeElement, entries[1]);
    assert.match(content(entries[1]), /録音元の会議/);

    const jump = () => panel.querySelector(".audio-manager-evidence-btn").onclick();
    await jump();
    assert.deepEqual(details.slice(3), [50], "別録音の失敗後に元のジャンプ処理を再帰しない");
    assert.equal(panel.getActiveDetail(), null);
    assert.match(content(panel), /録音の詳細を読み込めませんでした/);
    wrongPatient = true;
    await button(panel, "もう一度読み込む").onclick();
    assert.equal(panel.getActiveDetail(), null);
    wrongPatient = false;
    await button(panel, "もう一度読み込む").onclick();
    assert.ok(document.activeElement.classList.contains("is-evidence-hit"), "再読込で参照先の発言へ移る");
    await panel.selectRecording(51);
    await jump();
    assert.equal(panel.getActiveDetail().recording.audio_id, 50);
    assert.ok(document.activeElement.classList.contains("is-evidence-hit"));
  } finally {
    panel.dispose();
    panel.remove();
    page.remove();
    sandbox.setScreen = setScreen;
    Object.assign(hc, saved);
    document.activeElement = active;
  }
}

async function checkAudioOfficeReturn() {
  ensureAudioManagerLoaded();
  const hc = run("hc"), prior = {...hc}, active = document.activeElement;
  const saved = {api: sandbox.api, csrfPost: sandbox.csrfPost, hcPost: sandbox.hcPost, setScreen: sandbox.setScreen,
    AbortController: sandbox.AbortController};
  const host = document.getElementById("panel-view"), children = [...host.children];
  const closing = run("closingSession"), storage = storageUses.length;
  const originalTimers = timers.splice(0), originalListeners = Object.entries(listeners).map(([name, set]) => [name, [...set]]);
  const lists = [], details = [], writes = [];
  const rows = [81, 82].map(audio_id => ({audio_id, context_kind: "visit", visit_id: audio_id + 10,
    patient_id: 7, patient_name: "合成 訪問", date: "2026-12-28", start_time: "10:00", kind: "regular",
    state: "sealed", progress_stage: "failed", summary_status: "none", playable: false}));
  const detail = recording => ({recording, progress: {stage: "failed"}, transcript: {items: []},
    marks: [], review: {}, summary: {status: "none", can_start: false, fields: []}});
  const panel = () => hc.page?.querySelector(".audio-manager");
  const field = label => find(panel(), n => n.getAttribute?.("aria-label") === label);
  const item = id => panel().querySelector(`[data-audio-id="${id}"]`);
  const open = (section, options = {}) => {
    panel()?.dispose();
    document.activeElement = document.body;
    return sandbox.showOffice({section, ...options});
  };
  const recording = "core.audio.recording_enabled";
  let pending, waitDetail, shown, failList;
  try {
    run("closingSession = false");
    Object.assign(hc, {mode: "office", page: null, actor: 1, user: {staff_id: 1}, login: "synthetic", resident: true,
      enabled: true, readOnly: false, officeWide: false, staffAdmin: true, tenantAdmin: true, localAI: true,
      scope: "all", scopeResolved: null, meta: {...hc.meta, write_level: "clinical_confirm"}});
    sandbox.AbortController = AbortController;
    sandbox.setScreen = (key, options) => {
      assert.equal(key, "office");
      shown = open(options.section, options);
      return shown;
    };
    sandbox.api = async (route, query) => {
      if (route === "hc/audio-recordings") {
        lists.push({...query});
        if (failList) throw new Error("合成の読取失敗");
        return {items: rows.slice(query.offset, query.offset + 1), more: query.offset + 1 < rows.length};
      }
      if (route === "hc/audio-recording") {
        details.push(query.audio);
        if (waitDetail) return new Promise(resolve => {pending = resolve;});
        return detail(rows.find(row => row.audio_id === query.audio));
      }
      if (route === "ops/audio.status") return {at: 1800000000, flags: {recording_enabled: false, transcription_enabled: true},
        selected_config: {state: "configured"}, loaded_entity: {state: "idle"}, current_stage: "idle", queue: {}, timestamps: {},
        health: {installation_state: "installed", observation_state: "fresh", resources: {state: "measured"}}, switch: {status: "idle"}, aggregates: {}};
      if (route === "ops/system.status") throw Object.assign(new Error("denied"), {status: 403});
      if (route === "ops/llm.status") return {at: 1800000000, local: {counts: {}}, cloud: {counts: {}, providers: {}},
        keys: {}, enabled: {}, stops: {}, policy: {state: "auto"}};
      if (route === "ops/model.status") return {enabled: false, metrics: {}, job: {state: "idle"}, models: {}, results: {}};
      if (route === "ops/model.runs") return {enabled: false, state: "idle", models: [], texts: {}};
      if (route === "ops/model.progress") return {patients: {total: 0}, work: null};
      if (route === "hc/settings") return {visit_default: 30, settings: {
        "core.office.name": {module: "core", label: "事業所名", type: "str", value: "合成事業所", default: "", version: 1},
        [recording]: {module: "core", topic: "録音と文字起こし", label: "訪問の会話を録音する",
          type: "bool", security_sensitive: true, resident_required: true, value: false, default: false, version: 1},
      }};
      return {items: [], purposes: []};
    };
    sandbox.hcPost = sandbox.csrfPost = async (path, body) => {
      if (path === "api/ops/model.runs" && body.action === "inspect") return {ok: true, data: {candidates: []}};
      if (path === "api/hc/editor-draft" && body.op === "read") return {ok: true, data: {version: "d".repeat(64), value: null}};
      writes.push(path);
      throw new Error("unexpected write");
    };

    await open("recordings");
    for (const [label, value] of [["種別で絞り込み", "visit"], ["進捗で絞り込み", "failed"]]) {
      field(label).value = value;
      await field(label).onchange();
    }
    const search = field("患者検索");
    search.value = "合成";
    search.dispatchEvent(new sandbox.Event("input"));
    await button(panel(), "更新").onclick();
    await button(panel(), "さらに表示").onclick();
    await item(82).onclick();
    const beforeRetry = details.length;
    failList = true;
    await button(panel(), "更新").onclick();
    assert.equal(panel().getActiveDetail(), null, "更新に失敗したら古い詳細は残さない");
    failList = false;
    await button(panel(), "もう一度読み込む").onclick();
    assert.deepEqual(details.slice(beforeRetry), [82], "再読込でも先頭を開かず、選んだ録音だけを照合する");
    assert.equal(panel().getActiveDetail().recording.audio_id, 82);
    assert.equal(item(82).getAttribute("aria-pressed"), "true");
    button(panel(), "音声処理の稼働状況").onclick();
    await shown;
    await button(hc.page, "事業所の設定で録音・文字起こし設定を開く").onclick();
    const target = hc.page.querySelector(`[name="${recording}"]`);
    assert.ok(target && document.activeElement === target && !target.checked, "既存の設定欄へ移動し、値は変更しない");
    const place = hc.page.querySelector(".office-page").officePlace.value;
    assert.deepEqual(Object.keys(place).sort(), ["audio", "context", "loaded", "patient", "q", "state", "target"]);
    const from = details.length;
    await button(hc.page.querySelector(".tabs"), "録音管理").onclick();
    assert.deepEqual(details.slice(from), [82], "先頭の詳細を開かず、選んだ録音だけを読み直す");
    assert.deepEqual(lists.slice(-2).map(q => q.offset), [0, 1]);
    assert.deepEqual(lists.at(-1), {context: "visit", state: "failed", q: "合成", offset: 1, limit: 50});
    assert.equal(field("患者検索").value, "合成");
    assert.equal(item(82).getAttribute("aria-pressed"), "true");
    assert.equal(document.activeElement, item(82));
    assert.equal(run("currentScreenHash().toString()"), "screen=office&section=recordings");

    await open("system");
    waitDetail = true;
    const returning = open("recordings");
    await settle();
    const editing = field("患者検索");
    editing.focus();
    pending(detail(rows[1]));
    await returning;
    assert.equal(document.activeElement, editing, "待つ間に移ったフォーカスは奪わない");
    assert.equal(panel().getActiveDetail().recording.audio_id, 82);
    waitDetail = false;
    await open("system");
    rows[1] = {...rows[1], patient_id: 8};
    await open("recordings");
    assert.equal(panel().getSelectedAudioId(), null);
    assert.deepEqual(details.slice(from), [82, 82], "対象の対応が変わったら別の詳細を開かない");
    assert.match(content(panel()), /選び直してください/);
    await button(panel(), "更新").onclick();
    await open("system");
    await open("recordings");
    await button(panel(), "さらに表示").onclick();
    assert.deepEqual(details.slice(from), [82, 82], "更新・再訪・追加取得でも明示選択まで別の録音を開かない");
    const notice = find(panel(), n => n.getAttribute?.("role") === "status" && /選び直してください/.test(content(n)));
    assert.ok(notice && !notice.closest(".audio-manager-grid"), "狭幅でも一覧の前で復帰失敗を伝える");
    await item(rows[0].audio_id).onclick();
    assert.equal(details.at(-1), rows[0].audio_id);
    assert.doesNotMatch(content(panel()), /選び直してください/);
    await open("system");
    await open("recordings", {q: ""});
    assert.deepEqual(lists.at(-1), {limit: 50, offset: 0}, "明示条件は以前の条件より優先");

    for (const change of [{scope: "mine"}, {actor: 2}, {staffAdmin: false}, {login: "other"}]) {
      await open("recordings", {q: "合成", patient: 7});
      await open("system");
      const before = {...hc};
      Object.assign(hc, change);
      await open("recordings");
      assert.equal(field("患者検索").value, "");
      assert.equal(lists.at(-1).patient, undefined);
      if (change.scope) assert.deepEqual(lists.at(-1), {scope: "mine", actor: 1, offset: 0, limit: 50});
      for (const key of Object.keys(change)) hc[key] = before[key];
    }
    waitDetail = true;
    pending = null;
    const late = open("recordings", {q: "合成"});
    await settle();
    const old = panel();
    hc.staffAdmin = false;
    pending(detail(rows[0]));
    await late;
    assert.equal(old.getActiveDetail(), null, "権限変更前の応答を描画しない");
    hc.staffAdmin = true;
    waitDetail = false;
    await open("recordings", {q: "合成"});
    await open("system");
    run("closingSession = true");
    const reads = lists.length;
    await open("recordings");
    assert.equal(lists.length, reads);
    assert.equal(field("患者検索").value, "");
    assert.equal(storageUses.length, storage);
    assert.deepEqual(writes, []);
  } finally {
    panel()?.dispose();
    run("hcViewReads.cancel()");
    run(`closingSession = ${closing}`);
    Object.assign(sandbox, saved);
    timers.splice(0, timers.length, ...originalTimers);
    for (const key of Object.keys(listeners)) delete listeners[key];
    Object.assign(listeners, Object.fromEntries(originalListeners));
    host.replaceChildren(...children);
    for (const key of Object.keys(hc)) if (!Object.hasOwn(prior, key)) delete hc[key];
    Object.assign(hc, prior);
    document.activeElement = active;
  }
}

module.exports = [
  collected("録音管理で51件目を更新し元の訪問・会議と別録音の発言を開く", checkRecordingNavigation),
  collected("録音管理は事業所内で対象を再照合して復帰し、録音設定を変更せずに開く", checkAudioOfficeReturn),
  collected("audioContextBanner and audioBand display unmistakable patient, date and context", checkContextBannerAndBandIdentification),
  collected("meetingEntry mounts meetingVoice with recording and transcript and hides cleanly on legacy responses", checkMeetingVoiceIntegrationAndLegacyHide),
  collected("meetingRunButton opens integrated conference recording and input workspace with same visit-run skeleton", checkMeetingRunWorkspaceIntegration),
  collected("buildAudioManagerPanel renders visit/conference list, filters, progress, transcript, local summary and evidence jump", checkAudioManagerPanelAndLocalSummaryFlow),
  collected("録音管理の再生は範囲が変わったら音声を解放する", checkClipPlaybackReleasesWhenTheRangeChanges),
  collected("visitTranscript schedules clips by playbackRate and loads saved confirmed corrections", checkTranscriptPlaybackRateAndSavedCorrections),
];
