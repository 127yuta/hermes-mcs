"use strict";
// 訪問録音の会話確認・話者割当・要確認絞込 UI（#1683 #1690 #1691 #1692 #1694 #1696）:
// VA24・VA31・VA32・VA33・VA35・VA37 の DOM 契約と境界（100/101 跨ぎ、同時発話、不適格時マイク0回、
// 印連打/失敗、N+1なし一括集約、役割変更競合、IME中キー無効、再生中患者切替/撤回/折り畳み）を検証する。
const vm = require("node:vm"), assert = require("node:assert/strict");
const {document, listeners, sandbox, StubEvent, content, find, findAll, button, settle, runTimers} = require("../runtime");
const {collected} = require("../registry");

const run = code => vm.runInContext(code, sandbox);
const VISIT = {
  visit_id: 41,
  patient_id: 7,
  visit_date: "2026-12-28",
  start_time: "10:00",
  kind: "visit",
  kind_label: "定期訪問",
  status: "planned",
  version: 3,
};
const PATIENT = {patient_id: 7, name: "合成 花子", birth_date: "1945-04-01"};

function keyEvent(key, extra = {}) {
  const ev = new StubEvent("keydown", {bubbles: true, cancelable: true});
  ev.key = key;
  ev.keyCode = extra.keyCode ?? 0;
  ev.isComposing = Boolean(extra.isComposing);
  ev.ctrlKey = Boolean(extra.ctrlKey);
  ev.metaKey = Boolean(extra.metaKey);
  ev.altKey = Boolean(extra.altKey);
  return ev;
}

// ---------- VA24 (#1683) ----------

async function checkVa24SpeakerBadgesAndDeduplication() {
  const rendered = new Set();
  const host = document.createElement("div");
  document.body.append(host);
  try {
    // 匿名話者番号を役割へ自動変換せず、色＋文字＋読み上げ＋区間独立注記を描画する。
    const s1 = {span_id: 1, segment_n: 0, char_start: 0, char_end: 8, speaker_label: "S1", kind: "speech"};
    const b1 = sandbox.audioSpeakerBadge(s1, {recordingIndex: 0, diarizationState: "ready", hasGap: false, renderedRanges: rendered, host});
    assert.ok(b1);
    host.append(b1);
    assert.match(content(b1), /話者A/);
    assert.match(content(b1), /録音区間1内だけの仮番号/);
    assert.doesNotMatch(content(b1), /本人|患者|薬剤師|医師/);
    assert.match(b1.getAttribute("aria-label"), /話者A.*役割未確定/);

    // 同一範囲の二重描画を防ぐ（renderedRanges と host の両方で抑止）。
    assert.equal(sandbox.audioSpeakerBadge(s1, {recordingIndex: 0, diarizationState: "ready", hasGap: false, renderedRanges: rendered}), null);
    assert.equal(sandbox.audioSpeakerBadge(s1, {recordingIndex: 0, diarizationState: "ready", hasGap: false, host}), null);

    // 配列内の重複スパンも1回だけ描画する。
    const overlap = {span_id: 2, segment_n: 1, char_start: 0, char_end: 5, speaker_label: "overlap", kind: "overlap", candidates: ["S1", "S2"]};
    const dupBadge = sandbox.audioSpeakerBadge([overlap, {...overlap}], {recordingIndex: 1, diarizationState: "ready", hasGap: true});
    assert.match(content(dupBadge), /重複発話（話者A・話者B）/);
    assert.match(content(dupBadge), /録音欠けあり/);
    assert.equal(findAll(dupBadge, n => n.textContent.includes("重複発話")).length, 1);

    // 未判定話者を患者発言と表示しない。
    const unknown = sandbox.audioSpeakerBadge({segment_n: 2, char_start: 0, char_end: 4, speaker_label: "unknown", kind: "unknown"}, {diarizationState: "ready"});
    assert.match(content(unknown), /話者不明/);
    assert.doesNotMatch(content(unknown), /患者|本人/);

    // 未実行 / 分離失敗 と 録音欠け を区別して表示する。
    const unproc = sandbox.audioSpeakerBadge(null, {diarizationState: "unprocessed", hasGap: false});
    assert.match(content(unproc), /話者分離は未実行/);
    assert.doesNotMatch(content(unproc), /録音欠け/);

    const failedWithGap = sandbox.audioSpeakerBadge(null, {diarizationState: "failed", hasGap: true});
    assert.match(content(failedWithGap), /話者分離に失敗/);
    assert.match(content(failedWithGap), /録音欠けあり/);
  } finally {
    host.remove();
  }
}

async function checkVa24FetchPageSpeakers100101AndFallback() {
  const calls = [];
  const apiFn = async (path, query, options) => {
    calls.push({path, query: {...query}, signal: options?.signal});
    if (query.after == null) {
      return {
        diarization_visible: true,
        diarization_state: "ready",
        diarization_id: 10,
        diarization_version: 1,
        items: Array.from({length: 100}, (_, i) => ({n: i})),
        next: 99,
        spans_by_segment: {
          0: [{segment_n: 0, char_start: 0, char_end: 3, speaker_label: "S1", kind: "speech"},
              {segment_n: 0, char_start: 0, char_end: 3, speaker_label: "S1", kind: "speech"}],
          99: [{segment_n: 99, char_start: 0, char_end: 4, speaker_label: "S2", kind: "speech"}],
        },
        span_count: 2,
        truncated: false,
      };
    }
    return {
      diarization_visible: true,
      diarization_state: "ready",
      diarization_id: 10,
      diarization_version: 1,
      items: [{n: 100}],
      next: null,
      spans_by_segment: {
        100: [{segment_n: 100, char_start: 0, char_end: 5, speaker_label: "overlap", kind: "overlap"}],
      },
      span_count: 1,
      truncated: false,
    };
  };

  // 100/101 跨ぎ: 1ページ目 (0..99) と 2ページ目 (100) をそれぞれ当該ページのみ取得する。
  const page1 = await sandbox.fetchPageSpeakers({patient: 7, visit: 41, audio: 5, version: 2, limit: 100}, {apiFn});
  assert.equal(page1.ok, true);
  assert.equal(page1.next, 99);
  assert.equal(page1.spans_by_segment[0].length, 1, "同一範囲の重複スパンは除去される");
  assert.ok(page1.spans_by_segment[99]);
  assert.equal(page1.spans_by_segment[100], undefined);

  const page2 = await sandbox.fetchPageSpeakers({patient: 7, visit: 41, audio: 5, version: 2, after: 99, limit: 100}, {apiFn});
  assert.equal(page2.ok, true);
  assert.equal(page2.next, null);
  assert.equal(page2.spans_by_segment[100][0].speaker_label, "overlap");
  assert.deepEqual(calls.map(c => [c.path, c.query.after ?? null]), [
    ["hc/transcript-segment-speakers", null],
    ["hc/transcript-segment-speakers", 99],
  ]);

  // 失敗・旧データ時は例外を投げず文字のみで継続する。
  const failed = await sandbox.fetchPageSpeakers({patient: 7, visit: 41, audio: 5, version: 2}, {
    apiFn: async () => {throw Object.assign(new Error("not found"), {code: "not_found"});},
  });
  assert.equal(failed.ok, false);
  assert.equal(failed.textOnly, true);
  assert.deepEqual({...failed.spans_by_segment}, {});

  // demo 時は実APIを呼ばず既成合成結果のみで継続する。
  let calledInDemo = false;
  const demoRes = await sandbox.fetchPageSpeakers({patient: 7, visit: 41, audio: 5, version: 2}, {
    apiFn: async () => {calledInDemo = true; return {};},
    demo: true,
    demoData: {diarization_visible: true, diarization_state: "ready", spans_by_segment: {0: [{segment_n: 0, speaker_label: "S1"}]}},
  });
  assert.equal(calledInDemo, false);
  assert.equal(demoRes.demo, true);
  assert.equal(demoRes.spans_by_segment[0][0].speaker_label, "S1");
}

async function checkVa24GuardPlaybackLifecycle() {
  const hc = run("hc");
  const prevPatient = hc.patient, prevActor = hc.actor;
  const origAbort = sandbox.AbortController;
  sandbox.AbortController = AbortController;

  const details = document.createElement("details");
  details.open = true;
  const panel = document.createElement("div");
  details.append(panel);
  document.body.append(details);

  try {
    // 1. 折り畳みで停止し予約応答を破棄する
    hc.patient = 7; hc.actor = 1;
    const reasons = [];
    const g1 = sandbox.guardPlaybackLifecycle(panel, {onStop: r => reasons.push(r), patientId: 7, visitId: 41});
    const req1 = g1.beginRequest();
    assert.equal(req1.current(), true);
    details.open = false;
    assert.equal(g1.check(), false);
    assert.deepEqual(reasons, ["folded_or_hidden"]);
    assert.equal(req1.signal.aborted, true);
    assert.equal(req1.current(), false);
    g1();

    // 2. 患者切替で停止する
    details.open = true;
    reasons.length = 0;
    const g2 = sandbox.guardPlaybackLifecycle(panel, {onStop: r => reasons.push(r), patientId: 7, visitId: 41});
    const req2 = g2.beginRequest();
    hc.patient = 99;
    assert.equal(g2.check(), false);
    assert.deepEqual(reasons, ["patient_changed"]);
    assert.equal(req2.signal.aborted, true);
    g2.dispose();

    // 3. 失効・撤回・再取得で停止する
    hc.patient = 7;
    for (const reason of ["expired", "revoked", "reload"]) {
      reasons.length = 0;
      const g = sandbox.guardPlaybackLifecycle(panel, {onStop: r => reasons.push(r), patientId: 7, visitId: 41});
      const req = g.beginRequest();
      g.invalidate(reason);
      assert.deepEqual(reasons, [reason]);
      assert.equal(req.signal.aborted, true);
      g();
    }

    // 4. demo 時は実マイク・処理を起動不可
    const gDemo = sandbox.guardPlaybackLifecycle(panel, {patientId: 7, visitId: 41, demo: true});
    assert.equal(gDemo.isDemo, true);
    assert.equal(gDemo.canUseLiveMedia(), false);
    assert.equal(panel.dataset.audioDemo, "true");
    gDemo();

    // 5. dispose 後は visibilitychange リスナーが残らない
    const beforeVis = (listeners.visibilitychange || []).length;
    const gVis = sandbox.guardPlaybackLifecycle(panel, {onStop: () => {}, patientId: 7, visitId: 41});
    assert.equal((listeners.visibilitychange || []).length, beforeVis + 1);
    gVis();
    assert.equal((listeners.visibilitychange || []).length, beforeVis);
  } finally {
    details.remove();
    hc.patient = prevPatient; hc.actor = prevActor;
    if (origAbort === undefined) delete sandbox.AbortController; else sandbox.AbortController = origAbort;
  }
}

// ---------- VA31 (#1690) ----------

async function checkVa31UnifiedEntryGuardAndZeroMicFallback() {
  const hc = run("hc");
  const prevPatient = hc.patient;
  const origNav = sandbox.navigator;
  let micCalls = 0;
  sandbox.navigator = {mediaDevices: {getUserMedia: async () => {micCalls += 1; throw new Error("should not call");}}};
  const boxes = [];

  try {
    // 不適格・未導入・マイク拒否・辞退・患者不一致・demo 時はマイク取得 0 回で手入力へ進める。
    const ineligibleCases = [
      {status: {recording_enabled: false, blocked: "disabled", can_start: false}, expected: /設定で使わない/},
      {status: {recording_enabled: true, blocked: "no_consent", recording_consent: "unrecorded", can_start: false}, expected: /録音の同意が記録されていない/},
      {status: {recording_enabled: true, blocked: "refused", recording_consent: "agreed", can_start: false}, expected: /録音しないと記録/},
      {status: {recording_enabled: true, blocked: "mic_denied", recording_consent: "agreed", can_start: false}, expected: /マイクを使えませんでした/},
      {status: {recording_enabled: true, blocked: null, caller_blocked: "not_assigned", recording_consent: "agreed", can_start: false}, expected: /担当の職員だけ/},
      {status: {recording_enabled: true, blocked: null, recording_consent: "agreed", can_start: true, supported: false}, expected: /ブラウザでは録音できません/},
      {status: {recording_enabled: true, blocked: null, recording_consent: "agreed", can_start: true, demo: true}, expected: /体験表示では実マイクを起動しません/},
    ];
    for (const item of ineligibleCases) {
      let started = 0, manual = 0;
      const box = sandbox.visitAudioEntryGuard({
        patient: PATIENT,
        visit: VISIT,
        sameDayIndex: 2,
        status: item.status,
        onStart: () => {started += 1;},
        onManualFallback: () => {manual += 1;},
      });
      document.body.append(box);
      boxes.push(box);
      assert.match(content(box), item.expected);
      assert.match(content(box), /同日2回目/);
      assert.match(content(box), /録音の同意/);
      assert.match(content(box), /話者分離の同意/);
      assert.equal(button(box, "対象を確認して録音を始める"), null);
      button(box, "手入力でメモを書く").onclick();
      assert.equal(manual, 1);
      assert.equal(started, 0);
      assert.equal(micCalls, 0);
    }

    // 適格時は明示開始で onStart が呼ばれ、患者切替・訪問終了時は送信を閉じて混入を防ぐ。
    hc.patient = 7;
    let startCalls = 0, closedReasons = [];
    const okBox = sandbox.visitAudioEntryGuard({
      patient: PATIENT,
      visit: VISIT,
      sameDayIndex: 2,
      status: {
        recording_enabled: true,
        blocked: null,
        can_start: true,
        recording_consent: "agreed",
        diarization_consent: "declined",
        supported: true,
      },
      onStart: async () => {startCalls += 1;},
      onManualFallback: () => {},
      onCloseTarget: r => closedReasons.push(r),
    });
    document.body.append(okBox);
    boxes.push(okBox);
    assert.match(content(okBox), /合成 花子.*患者ID 7/);
    assert.match(content(okBox), /定期訪問/);
    assert.match(content(okBox), /同意あり/);
    assert.match(content(okBox), /同意しない/);
    assert.equal(startCalls, 0, "描画だけでは自動開始しない");

    await button(okBox, "対象を確認して録音を始める").onclick();
    assert.equal(startCalls, 1);

    // 患者切替後は開始ボタンを押しても別患者へ混入しない。
    hc.patient = 88;
    await button(okBox, "対象を確認して録音を始める").onclick();
    assert.equal(startCalls, 1, "患者切替後は開始されない");
    assert.equal(okBox.isClosed(), true);
    assert.deepEqual(closedReasons, ["patient_changed"]);
    assert.equal(micCalls, 0);
  } finally {
    for (const b of boxes) {b.dispose?.(); b.remove();}
    hc.patient = prevPatient;
    if (origNav === undefined) delete sandbox.navigator; else sandbox.navigator = origNav;
  }
}

// ---------- VA32 (#1691) ----------

async function checkVa32MarkControlRapidTapFailureAndStopSummary() {
  const buttonsHost = document.createElement("div");
  const stopBtn = document.createElement("button"); stopBtn.textContent = "録音を止める";
  const revokeBtn = document.createElement("button"); revokeBtn.textContent = "同意を取り消す";
  buttonsHost.append(stopBtn, revokeBtn);
  document.body.append(buttonsHost);

  try {
    let samples = 16000 * 12, seq = 12;
    const posts = [];
    let releaseFirst, failNext = false;
    const postFn = async (op, body) => {
      posts.push({op, body: {...body}});
      if (posts.length === 1) {
        return new Promise(resolve => {releaseFirst = () => resolve({mark: {mark_id: 1, ...body}});});
      }
      if (failNext) throw new Error("network_down");
      return {mark: {mark_id: posts.length, ...body}};
    };

    const ctrl = sandbox.audioBandMarkControl({
      visit: VISIT,
      patient: PATIENT,
      getAudioState: () => ({audio_id: 5, samples, seq}),
      postFn,
    });
    ctrl.mountInto(buttonsHost);

    // 停止・撤回ボタンを隠さない。
    assert.equal(stopBtn.hidden, false);
    assert.equal(revokeBtn.hidden, false);
    assert.ok(button(buttonsHost, "録音を止める"));
    assert.ok(button(buttonsHost, "同意を取り消す"));

    // 印連打: 送信中の2回目は二重送信を抑止する。
    const markBtn = button(ctrl, "ここに印");
    const first = markBtn.onclick();
    markBtn.onclick();
    assert.equal(posts.length, 1);
    assert.equal(posts[0].op, "audio.mark.add");
    assert.equal(posts[0].body.sample_offset, 16000 * 12);
    assert.ok(posts[0].body.operation_id.length >= 8);
    releaseFirst();
    await first;
    assert.match(content(ctrl), /00:12・1件目/);

    // 失敗時は停止・手入力を妨げず、同じ operation_id で再送できる。
    samples = 16000 * 30; seq = 30;
    failNext = true;
    await markBtn.onclick();
    assert.equal(posts.length, 2);
    assert.notEqual(posts[1].body.operation_id, posts[0].body.operation_id);
    assert.match(content(ctrl), /録音停止や手入力はそのまま続けられます/);
    const retryBtn = button(ctrl, "同じ印を再送");
    assert.equal(retryBtn.hidden, false);

    failNext = false;
    // 録音は続いている。再送は、押し直した時点ではなく最初に印を付けた位置を送る。
    samples = 16000 * 35; seq = 35;
    await retryBtn.onclick();
    assert.equal(posts.length, 3);
    assert.deepEqual({...posts[2].body}, {...posts[1].body}, "再送は同一の本文（位置・operation_id）を維持する");
    assert.equal(ctrl.getMarks().length, 2);

    // 停止後確認ビュー: 未確認を保存済みと表示しない。
    const summaryWithUnconfirmed = sandbox.audioStopSummaryView({
      audio_id: 5,
      audio_state: "interrupted",
      sample_rate: 16000,
      received_samples: 16000 * 25,
      received_seconds: 25,
      client_sent_samples: 16000 * 32,
      unconfirmed_samples: 16000 * 7,
      has_gap: true,
      transcript_state: "queued",
      marks_visible: true,
      marks: [
        {mark_id: 1, sample_offset: 16000 * 12, in_received_range: true, in_missing_range: false, label: ""},
        {mark_id: 2, sample_offset: 16000 * 30, in_received_range: false, in_missing_range: true, label: "服薬確認"},
      ],
    });
    const text = content(summaryWithUnconfirmed);
    assert.match(text, /00:00〜00:25/);
    assert.match(text, /送信未確認あり/);
    assert.match(text, /届いていない区間あり/);
    assert.match(text, /文字にする順番待ち/);
    assert.match(text, /受領済み範囲内/);
    assert.match(text, /未受領・欠け範囲/);
    assert.doesNotMatch(text, /保存済み/, "未確認を保存済みと表示しない");
  } finally {
    buttonsHost.remove();
  }
}

// ---------- VA33 (#1692) ----------

async function checkVa33ResumeCardBatchNoNPlusOneAndSave() {
  const apiCalls = [], postCalls = [], opened = [];
  let reviewVersion = 0, nextAudio = 5, failRead = false;
  const apiFn = async (path, query) => {
    apiCalls.push({path, query: {...query}});
    if (failRead) throw new Error("合成の読取失敗");
    return {
      staff_id: 1,
      include_all_staff: query.all_staff === "1",
      counts: {visits: 3, with_recordings: 2, processing: 1, ready_unreviewed: 1, has_gap: 1, failed: 0, deferred: 0},
      items: [
        {
          visit_id: 41, patient_id: 7, staff_id: 1, visit_date: "2026-12-28", start_time: "10:00",
          assigned_to_self: true, state: "ready_unreviewed", processing: false, ready_unreviewed: true,
          has_gap: true, failed: false, deferred: false, recording_count: 2, multiple_recordings: true,
          same_day_revisit: true, crosses_midnight: false, record_confirmed: false, mark_count: 2,
          resume_target: {audio_id: nextAudio, transcript_version: 2, last_segment_n: 14, last_mark_id: 2},
          review_version: reviewVersion,
        },
        {
          visit_id: 42, patient_id: 8, staff_id: 1, visit_date: "2026-12-28", start_time: "11:30",
          assigned_to_self: true, state: "processing", processing: true, ready_unreviewed: false,
          has_gap: false, failed: false, deferred: false, recording_count: 1, multiple_recordings: false,
          same_day_revisit: false, crosses_midnight: false, record_confirmed: true, mark_count: 0,
          resume_target: null,
        },
      ],
    };
  };
  let conflictOnce = false;
  const postFn = async (op, body) => {
    postCalls.push({op, body: {...body}});
    if (conflictOnce) {
      conflictOnce = false;
      throw Object.assign(new Error("conflict"), {code: "version_conflict"});
    }
    nextAudio = 6;
    reviewVersion = 4;
    return {review: {version: (body.expected_version || 0) + 1, state: body.state}};
  };

  const cardEl = sandbox.visitAudioReviewResumeCard({
    visitIds: [41, 42, 43, 41],
    staffId: 1,
    apiFn,
    postFn,
    onOpenVisit: (item, target) => opened.push({visit_id: item.visit_id, target}),
    visitMeta: {41: {patient_id: 7, name: "合成 花子"}, 42: {patient_id: 8, name: "合成 太郎"}},
  });
  document.body.append(cardEl);
  try {
    await cardEl.ready;
    // N+1 禁止: 複数訪問でも1回の一括照会のみ。
    assert.equal(apiCalls.length, 1);
    assert.equal(apiCalls[0].path, "hc/transcript-review-summary");
    assert.equal(apiCalls[0].query.visits, "41,42,43");
    assert.equal(apiCalls[0].query.all_staff, undefined, "初期は自分担当分");
    assert.match(content(cardEl), /文字あり未確認 1件/);
    assert.match(content(cardEl), /処理待ち 1件/);
    assert.match(content(cardEl), /欠けあり 1件/);
    assert.match(content(cardEl), /訪問記録の確定や日次の締めを止めません/);

    // 1操作で元訪問の resume_target へ復帰する。
    button(cardEl, "続きを確認する").onclick();
    assert.deepEqual(opened, [{visit_id: 41, target: {audio_id: 5, transcript_version: 2, last_segment_n: 14, last_mark_id: 2}}]);

    // 確認済み・今回は使わないが audio.review.save を版付きで呼ぶ。
    const previous = button(cardEl, "確認済み");
    previous.focus();
    await previous.onclick();
    assert.equal(postCalls[0].op, "audio.review.save");
    assert.equal(postCalls[0].body.state, "reviewed");
    assert.equal(postCalls[0].body.expected_version, 0);
    assert.equal(apiCalls.length, 2);
    assert.match(content(cardEl), /録音 #5 を確認済みとして保存しました/);
    assert.match(content(cardEl), /確認対象が録音 #6（版 2）に変わりました/);
    for (const label of ["確認済み", "今回は使わない", "あとで確認"]) assert.equal(button(cardEl, label), null);
    assert.equal(document.activeElement, button(cardEl, "続きを確認する"));
    assert.match(document.activeElement.getAttribute("aria-label"), /合成 花子.*録音 #6/);
    document.activeElement.onclick();
    assert.equal(opened.at(-1).target.audio_id, 6);
    await previous.onclick();
    assert.equal(postCalls.length, 1);

    // 切替先を開いた後、再び最新の一覧から操作する。
    await cardEl.reload();
    await button(cardEl, "今回は使わない").onclick();
    assert.equal(postCalls[1].body.state, "unused");
    assert.equal(postCalls[1].body.audio, 6);
    assert.equal(postCalls[1].body.expected_version, 4, "次の録音の版を使う");

    // 競合エラーを安全に表示する。
    conflictOnce = true;
    await button(cardEl, "確認済み").onclick();
    assert.match(content(cardEl), /他の操作で更新されました/);

    // 「更新」のあとは、ほかの職員の保存で進んだ版を送る。
    reviewVersion = 9;
    button(cardEl, "更新").onclick();
    await cardEl.ready;
    await button(cardEl, "確認済み").onclick();
    assert.equal(postCalls.at(-1).body.expected_version, 9);
    apiCalls.length = 1;

    // 全担当切替で all_staff=1 を1回照会する。
    button(cardEl, "全担当を表示").onclick();
    await cardEl.ready;
    assert.equal(apiCalls.length, 2);
    assert.equal(apiCalls[1].query.all_staff, "1");
    failRead = true;
    await button(cardEl, "あとで確認").onclick();
    assert.match(content(cardEl), /確認保留として保存しました/);
    assert.match(content(cardEl), /録音の確認状態を読み込めませんでした/);
    assert.doesNotMatch(content(cardEl), /続きを確認する/);
  } finally {
    cardEl.remove();
  }
}

async function checkVa33ResumeCardSerializesVisitSaves() {
  let reads = 0;
  const sent = [];
  let finishSave, finishRead;
  const cardEl = sandbox.visitAudioReviewResumeCard({
    visitIds: [41, 42],
    apiFn: async () => {
      if (++reads === 2) await new Promise(resolve => { finishRead = resolve; });
      return {items: [41, 42].map(visit => ({
        visit_id: visit, patient_id: visit + 1, recording_count: 1,
        state: reads > 1 && visit === 41 ? "reviewed" : "ready_unreviewed",
        resume_target: reads > 1 && visit === 41 ? null : {audio_id: visit + 2, transcript_version: 1},
      }))};
    },
    postFn: async (op, body) => {
      sent.push(body.visit);
      if (body.visit === 42) throw new Error("合成の保存失敗");
      return new Promise(resolve => { finishSave = resolve; });
    },
  });
  const row = id => cardEl.querySelector(`[data-visit-id="${id}"]`);
  document.body.append(cardEl);
  try {
    await cardEl.ready;
    const second = button(row(42), "確認済み");
    const first = button(row(41), "確認済み").onclick();
    assert.equal(second.disabled, true);
    await second.onclick();
    await cardEl.reload();
    await button(cardEl, "全担当を表示").onclick();
    assert.deepEqual(sent, [41]);
    assert.equal(reads, 1);
    finishSave({review: {version: 1}});
    await settle();
    assert.equal(reads, 2);
    assert.equal(button(cardEl, "更新").disabled, true);
    await second.onclick();
    assert.deepEqual(sent, [41]);
    finishRead();
    await first;
    assert.equal(button(cardEl, "更新").disabled, false);
    assert.match(content(cardEl), /確認済みとして保存しました/);
    await button(row(42), "確認済み").onclick();
    assert.deepEqual(sent, [41, 42]);
    assert.doesNotMatch(content(cardEl), /保存しました/);
    assert.match(content(row(42)), /合成の保存失敗/);
    assert.equal(button(row(42), "確認済み").disabled, false);
    assert.equal(button(cardEl, "全担当を表示").disabled, false);
  } finally {
    cardEl.remove();
  }
}

async function checkVa33FailureSurvivesAnotherVisitSave() {
  const sent = [];
  let next = 4, version = 1, fail = true;
  const panel = sandbox.visitAudioReviewResumeCard({
    visitIds: [41, 42],
    apiFn: async () => ({items: [41, 42].map(visit => ({
      visit_id: visit, patient_id: visit + 1, recording_count: 3, multiple_recordings: true,
      state: "ready_unreviewed", resume_target: {audio_id: visit === 41 ? 2 : next, transcript_version: version},
    }))}),
    postFn: async (op, body) => {
      sent.push(body.audio);
      if (body.visit === 41 && fail) throw new Error("合成の保存失敗");
      if (body.visit === 42) next++;
      return {review: {version: 1}};
    },
  });
  const row = id => panel.querySelector(`[data-visit-id="${id}"]`);
  document.body.append(panel);
  try {
    await panel.ready;
    await button(row(41), "確認済み").onclick();
    const old = button(row(42), "確認済み");
    await old.onclick();
    await old.onclick();
    assert.deepEqual(sent, [2, 4]);
    assert.match(content(row(41)), /録音 #2 .*合成の保存失敗/);
    assert.match(content(panel), /録音 #4 を確認済みとして保存しました/);
    assert.match(content(row(42)), /確認対象が録音 #5/);
    assert.equal(button(row(42), "確認済み"), null);
    fail = false;
    version = 2;
    await button(row(41), "確認済み").onclick();
    assert.doesNotMatch(content(panel), /合成の保存失敗/);
    assert.match(content(row(41)), /確認対象が録音 #2（版 2）/);
    assert.equal(button(row(41), "確認済み"), null);
    assert.equal(button(row(42), "確認済み"), null);
  } finally {
    panel.remove();
  }
}

async function checkVa33AllRowsAcrossAutomaticRefreshAndRetry() {
  for (const retry of [null, "もう一度読み込む", "更新"]) {
    let reads = 0;
    const sent = [];
    const panel = sandbox.visitAudioReviewResumeCard({
      visitIds: [41, 42],
      apiFn: async () => {
        if (++reads === 2 && retry) throw new Error("合成の読取失敗");
        const audioA = reads === 1 || retry ? 2 : 1;
        return {items: [41, 42].map(visit => ({
          visit_id: visit, patient_id: visit + 1, recording_count: 2, multiple_recordings: true,
          state: "ready_unreviewed", resume_target: {
            audio_id: visit === 41 ? audioA : (reads === 1 ? 4 : 5), transcript_version: 1,
          },
        }))};
      },
      postFn: async (op, body) => {
        sent.push(body.audio);
        if (body.visit === 41) throw new Error("合成の保存失敗");
        return {review: {version: 1}};
      },
    });
    const row = id => panel.querySelector(`[data-visit-id="${id}"]`);
    document.body.append(panel);
    try {
      await panel.ready;
      const oldA = button(row(41), "確認済み");
      if (retry) await oldA.onclick();
      await button(row(42), "確認済み").onclick();
      if (retry) {
        assert.match(content(panel), /合成の読取失敗/);
        await button(panel, retry).onclick();
        await panel.ready;
        assert.match(content(row(41)), /録音 #2 .*合成の保存失敗/);
        assert.match(content(panel), /録音 #4 を確認済みとして保存しました/);
      } else {
        assert.match(content(row(41)), /確認対象が録音 #1/);
        assert.equal(button(row(41), "確認済み"), null);
      }
      await oldA.onclick();
      assert.equal(button(row(42), "確認済み"), null);
      assert.match(content(row(42)), /確認対象が録音 #5/);
      assert.deepEqual(sent, retry ? [2, 4] : [4]);
    } finally {
      panel.remove();
    }
  }
}

// ---------- VA35 (#1694) ----------

async function checkVa35SpeakerRoleAssignmentConflictAndDeletedAudio() {
  const posts = [], played = [];
  let conflictRole = false;
  const postFn = async (op, body) => {
    posts.push({op, body: {...body}});
    if (conflictRole && op === "audio.transcript.speaker_role") {
      conflictRole = false;
      throw Object.assign(new Error("version conflict"), {code: "version_conflict"});
    }
    return {version: (body.expected_version || 0) + 1, ...body};
  };

  const speakerData = {
    diarization_visible: true,
    roles_visible: true,
    diarization_version: 3,
    audio_playable: true,
    speaker_roles: {},
    impact_summary: {S1: {segment_count: 3, override_count: 1, reused_count: 2}},
    segments: [
      {
        segment_n: 0, text: "重なりのある発言です", override_version: 0,
        machine_spans: [
          {segment_n: 0, char_start: 0, char_end: 10, start_sample: 0, end_sample: 32000, speaker_label: "S1", kind: "overlap"},
          {segment_n: 0, char_start: 0, char_end: 10, start_sample: 0, end_sample: 32000, speaker_label: "S2", kind: "overlap"},
        ],
        spans: [],
      },
      {
        segment_n: 1, text: "重なりのない代表発言です", override_version: 1,
        machine_spans: [{segment_n: 1, char_start: 0, char_end: 12, start_sample: 32000, end_sample: 80000, speaker_label: "S1", kind: "speech"}],
        spans: [{source: "segment_override", role: "family"}],
      },
    ],
  };

  const panel = sandbox.speakerRoleAssignmentPanel({
    visit: VISIT, patient: PATIENT, audioId: 5, version: 2,
    speakerData, playable: true, postFn,
    onPlaySegment: info => played.push(info),
  });
  document.body.append(panel);
  try {
    // 自動再生は 0 回、自動推定名もなし。
    assert.equal(played.length, 0);
    const s1Card = find(panel, n => n.dataset?.speakerLabel === "S1");
    assert.ok(s1Card);
    // 影響範囲・例外・既利用件数が事前表示されている。
    assert.match(content(s1Card), /2件の発言に反映（全3件中）/);
    assert.match(content(s1Card), /1件（例外設定は上書きしません）/);
    assert.match(content(s1Card), /既利用件数[\s\S]*2件/);

    // 代表箇所は重なりの少ない segment 1 が先頭に選ばれ、職員操作時のみ再生される。
    button(s1Card, "代表箇所を聞く").onclick();
    assert.equal(played.length, 1);
    assert.equal(played[0].segment_n, 1);

    // 役割だけで保存可（display_name 空欄）。
    const roleSelect = find(s1Card, n => n.tagName === "select" && n.getAttribute("aria-label") === "話者Aの役割");
    roleSelect.value = "patient";
    await button(s1Card, "役割を保存").onclick();
    assert.equal(posts[0].op, "audio.transcript.speaker_role");
    assert.equal(posts[0].body.speaker_label, "S1");
    assert.equal(posts[0].body.role, "patient");
    assert.equal(posts[0].body.display_name, "");
    assert.equal(posts[0].body.expected_version, 0);
    assert.equal(posts[0].body.diarization_version, 3, "見ていた話者分離の版を送る");
    assert.doesNotMatch(content(panel), /付け直してください/);

    // 版競合時は上書きせず警告を表示する。
    conflictRole = true;
    roleSelect.value = "family";
    await button(s1Card, "役割を保存").onclick();
    assert.equal(posts[1].body.expected_version, 1);
    assert.match(content(s1Card), /更新されたため、保存していません/);

    // 発言ごとの分割（一部訂正）と取消。
    const segSection = find(panel, n => n.className?.includes("speaker-segment-override"));
    const startIn = find(segSection, n => n.getAttribute?.("aria-label") === "開始文字位置");
    const endIn = find(segSection, n => n.getAttribute?.("aria-label") === "終了文字位置");
    startIn.value = "0"; endIn.value = "5";
    await button(segSection, "発言の話者を保存").onclick();
    const segPost = posts.find(p => p.op === "audio.transcript.segment_speaker");
    assert.ok(segPost);
    assert.equal(segPost.body.char_start, 0);
    assert.equal(segPost.body.char_end, 5);
    assert.equal(segPost.body.expected_version, 0);

    await button(segSection, "発言の例外を取り消す").onclick();
    const clearPost = posts.at(-1);
    assert.equal(clearPost.op, "audio.transcript.segment_speaker");
    assert.equal(clearPost.body.role, "cleared");
    assert.equal(clearPost.body.expected_version, 1);

    // 原音消去後は再生不可・文字閲覧可。
    const gonePanel = sandbox.speakerRoleAssignmentPanel({
      visit: VISIT, patient: PATIENT, audioId: 5, version: 2,
      speakerData: {...speakerData, audio_playable: false}, playable: false, postFn,
    });
    assert.equal(button(gonePanel, "代表箇所を聞く"), null);
    assert.match(content(gonePanel), /音声は保存期間が過ぎたか取り消されたため聞けません/);
    assert.match(content(gonePanel), /重なりのない代表発言です/);
  } finally {
    panel.remove();
  }
}

// ---------- VA37 (#1696) ----------

async function checkVa37TriageFiltersPlaybackCorrectionAndImeGuard() {
  const jumps = [], filterEvents = [], playCalls = [], corrPosts = [];
  const playbackControl = {
    playSegment: (n, opts) => playCalls.push({type: "play", n, opts}),
    seekBack: (sec, opts) => playCalls.push({type: "back", sec, opts}),
    setRate: rate => playCalls.push({type: "rate", rate}),
  };

  const segments = [
    {n: 0, text: "朝の薬は飲んでいません"},
    {n: 1, text: "合成薬Aを5mgに変更しました"},
    {n: 2, text: "重なりと不明のテスト"},
  ];
  const bar = sandbox.transcriptTriageBar({
    visit: VISIT,
    patient: PATIENT,
    audioId: 5,
    version: 2,
    segments,
    marks: [{mark_id: 1, status: "matched", segment_n: 1, label: "残薬"}],
    segmentMarks: {1: [{start: 0, end: 4, kind: "drug", match: false}, {start: 5, end: 8, kind: "number", match: true}]},
    speakerData: {
      diarization_state: "ready",
      spans_by_segment: {
        0: [{segment_n: 0, speaker_label: "S1", kind: "speech"}],
        2: [{segment_n: 2, speaker_label: "overlap", kind: "overlap"}, {segment_n: 2, speaker_label: "unknown", kind: "unknown"}],
      },
    },
    corrections: {
      0: {raw_text: "朝の薬は飲んでいません", confirmed_text: "朝の薬は飲んでいません", latest_correction_version: 0, active_corrections: []},
    },
    hasGap: true,
    hasMorePages: true,
    playable: true,
    onJumpSegment: info => jumps.push(info),
    onFilterChange: info => filterEvents.push(info),
    onCorrectionSave: async payload => {corrPosts.push(payload); return {version: (payload.expected_version || 0) + 1};},
    playbackControl,
  });
  document.body.append(bar);
  try {
    // 初期表示に7観点の要確認とページ限定範囲表示が含まれる。
    const kinds = new Set(bar.getTriageItems().map(item => item.kind));
    for (const expected of ["mark", "gap", "negation_or_correction", "rx_mismatch", "number_unit", "overlap", "unknown_speaker"]) {
      assert.ok(kinds.has(expected), `missing triage kind: ${expected}`);
    }
    assert.match(content(bar), /表示中のページ限定/);
    assert.doesNotMatch(content(bar), /未確認のみ/);

    // 話者フィルタ適用 → 解除で元の位置へ復帰する。
    const spFilter = find(bar, n => n.getAttribute?.("aria-label") === "話者で絞り込み");
    spFilter.value = "S1";
    spFilter.onchange();
    assert.equal(filterEvents.at(-1).active, true);
    assert.equal(filterEvents.at(-1).scope, "page");
    assert.deepEqual([...filterEvents.at(-1).matchedSegments], [0]);

    button(bar, "絞り込みを解除").onclick();
    assert.equal(filterEvents.at(-1).active, false);
    assert.equal(filterEvents.at(-1).restoreSegment, 0);

    // 再生速度（0.75/1.0/1.25/1.5）・少し戻る・次の要確認。
    const speedSel = find(bar, n => n.getAttribute?.("aria-label") === "再生速度");
    assert.deepEqual(speedSel.options.map(o => o.value), ["0.75", "1", "1.25", "1.5"]);
    speedSel.value = "1.25";
    speedSel.onchange();
    assert.equal(bar.getSpeed(), 1.25);
    assert.deepEqual(playCalls.at(-1), {type: "rate", rate: 1.25});

    button(bar, "少し戻る").onclick();
    assert.equal(playCalls.at(-1).type, "back");
    button(bar, "次の要確認").onclick();
    assert.ok(jumps.length >= 1);

    // IME 変換中（isComposing / keyCode 229 / compositionstart〜end）は再生・移動・確定を発火しない。
    const beforePlay = playCalls.length, beforeCorr = corrPosts.length;
    bar.dispatchEvent(keyEvent(" ", {isComposing: true}));
    bar.dispatchEvent(keyEvent("Enter", {keyCode: 229}));
    bar.dispatchEvent(new StubEvent("compositionstart", {bubbles: true}));
    bar.dispatchEvent(keyEvent("n"));
    bar.dispatchEvent(keyEvent(" "));
    const corrInput = find(bar, n => n.getAttribute?.("aria-label") === "訂正後の文");
    corrInput.value = "朝の薬は飲んでいます";
    corrInput.dispatchEvent(keyEvent("Enter", {ctrlKey: true, isComposing: true}));
    bar.dispatchEvent(new StubEvent("compositionend", {bubbles: true}));
    assert.equal(playCalls.length, beforePlay, "IME中のキーで再生が発火しない");
    assert.equal(corrPosts.length, beforeCorr, "IME中のキーで訂正確定が発火しない");

    // IME 終了後は通常ショートカットと訂正保存が機能する。
    bar.dispatchEvent(keyEvent(" "));
    assert.equal(playCalls.length, beforePlay + 1);

    await button(bar, "訂正を保存").onclick();
    assert.equal(corrPosts.length, 1);
    assert.equal(corrPosts[0].action, "correct");
    assert.equal(corrPosts[0].corrected_text, "朝の薬は飲んでいます");
    assert.match(content(bar), /認識原文（不変）: 朝の薬は飲んでいません/);
    assert.match(content(bar), /確認文（訂正後）: 朝の薬は飲んでいます/);

    // 該当なし / 取得失敗 / 未解析 を区別して表示する。
    const noneBar = sandbox.transcriptTriageBar({visit: VISIT, patient: PATIENT, audioId: 5, version: 2, segments: [{n: 0, text: "こんにちは"}], marks: [], segmentMarks: {}, speakerData: {diarization_state: "ready", spans_by_segment: {}}});
    assert.match(content(noneBar), /要確認に該当なし/);

    const failBar = sandbox.transcriptTriageBar({visit: VISIT, patient: PATIENT, audioId: 5, version: 2, segments: [], marks: null, segmentMarks: {}, analysisState: {speakers: "unprocessed"}});
    assert.match(content(failBar), /一部取得失敗/);
    assert.match(content(failBar), /一部未解析/);
    assert.doesNotMatch(content(failBar), /要確認に該当なし/);
  } finally {
    bar.remove();
    await runTimers();
  }
}

async function checkRolesAreAssignedAgainAfterSeparatingAgain() {
  const posts = [], reads = [];
  const span = {segment_n: 0, char_start: 0, char_end: 5, start_sample: 0, end_sample: 16000, speaker_label: "S1", kind: "speech"};
  const data = (diarization_version, extra = {}) => ({diarization_visible: true, roles_visible: true, diarization_version,
    audio_playable: true, speaker_roles: {}, speaker_role_versions: {S1: 1}, roles_need_reassign: true,
    segments: [{segment_n: 0, text: "合成の発言", override_version: 0, machine_spans: [span], spans: []}], ...extra});
  const panel = sandbox.speakerRoleAssignmentPanel({
    visit: VISIT, patient: PATIENT, audioId: 5, version: 2, speakerData: data(1), playable: true,
    apiFn: async (path, query) => {reads.push({path, query: {...query}}); return data(2);},
    postFn: async (op, body) => {
      posts.push({...body});
      if (body.diarization_version !== 2) throw Object.assign(new Error("conflict"), {code: "version_conflict"});
      return {version: body.expected_version + 1};
    },
  });
  document.body.append(panel);
  try {
    assert.match(content(panel), /以前に付けた役割は、今の話者分離と照合できないため使っていません/);
    const save = async () => {
      find(panel, n => n.getAttribute?.("aria-label") === "話者Aの役割").value = "family";
      await button(panel, "役割を保存").onclick();
    };
    await save();
    assert.equal(posts[0].diarization_version, 1);
    // 断られた後は、その場で今の話者分離を読み直して保存できる。
    await button(panel, "話者を再読込").onclick();
    assert.equal(reads[0].path, "hc/transcript-speakers");
    assert.equal(button(panel, "話者を再読込"), null);
    await save();
    assert.deepEqual([posts[1].diarization_version, posts[1].expected_version], [2, 1]);
    assert.match(content(panel), /「家族」で保存しました/);
  } finally {
    panel.remove();
  }
}

async function checkReviewMarksCanBeCleared() {
  const posts = [];
  const mark = (correction_id, action, char_start, char_end) => ({correction_id, action, char_start, char_end});
  const corrections = {0: {raw_text: "朝の薬は飲んでいません", confirmed_text: "朝の薬は飲んでいます", is_corrected: true,
    active_corrections: [mark(20, "correct", 4, 11)], inaudible_spans: [mark(21, "inaudible", 0, 1)],
    needs_check_spans: [mark(22, "needs_check", 2, 3)], latest_correction_version: 3}};
  const bar = sandbox.transcriptTriageBar({
    visit: VISIT, patient: PATIENT, audioId: 5, version: 2, segments: [{n: 0, text: "朝の薬は飲んでいません"}],
    marks: [], segmentMarks: {}, corrections,
    onCorrectionSave: async payload => {
      posts.push(payload);
      return {correction_id: 30 + posts.length, version: payload.expected_version + 1};
    },
  });
  document.body.append(bar);
  try {
    const select = find(bar, n => n.getAttribute?.("aria-label") === "訂正の種別");
    const clears = () => select.options.filter(o => o.value.startsWith("clear:")).map(o => o.textContent);
    assert.deepEqual([...clears()], ["「聞取不能」の印を消す（朝）", "「要確認」の印を消す（薬）"]);
    select.value = "clear:21";
    select.onchange();
    await button(bar, "訂正を保存").onclick();
    const {action, char_start, char_end, reverts_correction_id, expected_version} = posts[0];
    assert.deepEqual([action, char_start, char_end, reverts_correction_id, expected_version], ["revert", 0, 1, 21, 3]);
    // 訂正ともう一方の印は残る。
    assert.deepEqual([...clears()], ["「要確認」の印を消す（薬）"]);
    assert.match(content(bar), /印を消しました。/);
    assert.match(content(bar), /確認文（訂正後）: 朝の薬は飲んでいます/);
    assert.equal(select.value, "correct");
    // 付けたばかりの印も消せる。
    select.value = "inaudible";
    select.onchange();
    await button(bar, "訂正を保存").onclick();
    assert.equal(posts[1].action, "inaudible");
    assert.equal(clears().length, 2);
    select.value = "clear:32";
    await button(bar, "訂正を保存").onclick();
    assert.deepEqual([posts[2].action, posts[2].reverts_correction_id, posts[2].expected_version], ["revert", 32, 5]);
  } finally {
    bar.remove();
    await runTimers();
  }
}

// 保存を待つ間に別の発言へ移っても、結果は送った発言にだけ付く。割り当てた話者は一覧と絞り込みにも使う。
async function checkCorrectionStaysWithItsStatementAndAssignedSpeakers() {
  const segments = [
    {n: 0, text: "朝の薬は飲んでいます", speakers: [{source: "speaker_role", role: "family", speaker_label: "S1"}]},
    {n: 1, text: "夕の薬も飲んでいます", speakers: [{source: "segment_override", role: "patient", speaker_label: ""}]},
    {n: 2, text: "昼は忘れます"},
  ];
  const corrections = {};
  let release;
  const bar = sandbox.transcriptTriageBar({
    visit: VISIT, patient: PATIENT, audioId: 5, version: 2, segments, marks: [], segmentMarks: {}, corrections,
    speakerData: {diarization_state: "ready", spans_by_segment: {
      0: [{speaker_label: "S1", kind: "speech"}], 1: [{speaker_label: "unknown", kind: "unknown"}],
      2: [{speaker_label: "unknown", kind: "unknown"}]}},
    onFilterChange: info => {bar.lastFilter = info;},
    onCorrectionSave: () => new Promise(resolve => {release = resolve;}),
  });
  document.body.append(bar);
  try {
    assert.deepEqual([...bar.getTriageItems()].filter(item => item.kind === "unknown_speaker").map(item => item.segment_n), [2]);
    assert.match(content(bar), /話者不明/);
    assert.doesNotMatch(content(bar), /unknown_speaker/);
    const speaker = find(bar, n => n.getAttribute?.("aria-label") === "話者で絞り込み");
    assert.deepEqual(speaker.options.map(o => o.value).sort(), ["", "role:family", "role:patient", "unknown"]);
    for (const [value, expected] of [["role:patient", [1]], ["unknown", [2]]]) {
      speaker.value = value;
      speaker.onchange();
      assert.deepEqual([...bar.lastFilter.matchedSegments], expected);
    }
    button(bar, "絞り込みを解除").onclick();
    while (bar.getCurrentSegment() !== 0) button(bar, "前の発言").onclick();

    find(bar, n => n.getAttribute?.("aria-label") === "訂正後の文").value = "朝の薬は残っています";
    const saving = button(bar, "訂正を保存").onclick();
    button(bar, "次の発言").onclick();
    assert.equal(bar.getCurrentSegment(), 1);
    const start = find(bar, n => n.getAttribute?.("aria-label") === "訂正開始位置");
    start.value = "3";
    release({version: 1, correction_id: 70});
    await saving;
    assert.deepEqual(Object.keys(corrections), ["0"]);
    assert.equal(corrections[0].confirmed_text, "朝の薬は残っています");
    assert.equal(start.value, "3", "the position being chosen on the next statement stays");
    assert.match(content(bar), /前に選んでいた発言の訂正を保存しました/);
    assert.match(content(bar), /確認文: 認識原文のまま/);
  } finally {
    bar.remove();
    await runTimers();
  }
}

async function checkFailedCorrectionAfterJump() {
  let rejectSave, allowed = false;
  const bar = sandbox.transcriptTriageBar({
    visit: VISIT, patient: PATIENT, audioId: 5, version: 2,
    segments: [{n: 0, text: "合成の発言"}, {n: 1, text: "合成の返答"}],
    marks: [{segment_n: 1}],
    onSavingChange: busy => !busy || allowed,
    onCorrectionSave: () => new Promise((resolve, reject) => {rejectSave = reject;}),
  });
  document.body.append(bar);
  try {
    const text = find(bar, n => n.getAttribute?.("aria-label") === "訂正後の文");
    const save = button(bar, "訂正を保存");
    text.value = "合成の訂正";
    await save.onclick();
    assert.equal(rejectSave, undefined, "an obsolete editor cannot submit");
    assert.equal(save.disabled, false);
    allowed = true;
    const pending = save.onclick();
    find(bar, n => n.tagName === "button" && n.textContent.startsWith("発言 #1")).onclick();
    assert.equal(bar.getCurrentSegment(), 1);
    assert.ok(text.disabled && save.disabled);
    rejectSave({code: "version_conflict"});
    await pending;
    assert.match(content(bar), /発言 #0 の訂正：他の操作/);
    assert.equal(text.value, "");
    assert.equal(text.disabled, false);
    button(bar, "前の発言").onclick();
    assert.equal(text.value, "合成の訂正");
    const term = find(bar, n => n.getAttribute?.("aria-label") === "用語で絞り込み");
    term.value = "返答";
    term.dispatchEvent(new StubEvent("input", {bubbles: true}));
    text.dispatchEvent(keyEvent("Enter", {metaKey: true}));
    assert.equal(save.disabled, true);
    assert.match(content(bar), /この発言は絞り込みの対象外/);
  } finally {
    bar.remove();
    await runTimers();
  }
}

async function checkStatementDrafts() {
  const posts = [];
  const options = {
    visit: VISIT, patient: PATIENT, audioId: 5, version: 2,
    segments: [{n: 0, text: "合成の発言", start_sample: 0}, {n: 1, text: "合成の返答です", start_sample: 384000,
      speakers: [{source: "speaker_role", role: "family", speaker_label: "S1"}]}],
    marks: [{segment_n: 0}, {segment_n: 1}],
    onCorrectionSave: async payload => {posts.push(payload); return {version: 1};},
  };
  const bar = sandbox.transcriptTriageBar(options);
  document.body.append(bar);
  try {
    const field = label => find(bar, n => n.getAttribute?.("aria-label") === label);
    const text = field("訂正後の文"), start = field("訂正開始位置"), end = field("訂正終了位置");
    const action = field("訂正の種別"), range = field("区間で絞り込み");
    const heard = find(bar, n => n.type === "checkbox");
    const save = button(bar, "訂正を保存");
    text.value = "合成の訂正";
    start.value = "1";
    end.value = "3";
    heard.checked = true;
    button(bar, "次の発言").onclick();
    const compare = bar.querySelector(".transcript-compare-box");
    assert.match(content(compare), /発言 #1.*00:24.*家族/s);
    assert.deepEqual([text.value, start.value, end.value, heard.checked, action.value], ["", "0", "7", false, "correct"]);
    await save.onclick();
    assert.equal(posts.length, 0);
    action.value = "needs_check";
    action.onchange();
    bar.dispatchEvent(keyEvent("p"));
    assert.deepEqual([text.value, start.value, end.value, heard.checked, action.value], ["合成の訂正", "1", "3", true, "correct"]);
    range.value = "second_half";
    range.onchange();
    assert.ok(save.disabled && text.disabled);
    await save.onclick();
    text.dispatchEvent(keyEvent("Enter", {metaKey: true}));
    assert.equal(posts.length, 0);
    bar.dispatchEvent(keyEvent("n"));
    assert.equal(bar.getCurrentSegment(), 1);
    assert.equal(action.value, "needs_check");
    assert.equal(heard.checked, false);
    bar.clearFilters();
    assert.equal(bar.getCurrentSegment(), 0);
    assert.equal(text.value, "合成の訂正");
    assert.equal(save.disabled, false);
    text.dispatchEvent(keyEvent("Enter", {ctrlKey: true}));
    await settle();
    assert.deepEqual(posts.map(p => [p.segment_n, p.action, p.corrected_text, p.heard_audio, p.char_start, p.char_end]),
      [[0, "correct", "合成の訂正", true, 1, 3]]);
    assert.equal(text.value, "");
    assert.equal(heard.checked, false);
    for (const change of [{version: 3}, {audioId: 6}]) {
      const fresh = sandbox.transcriptTriageBar({...options, ...change});
      button(fresh, "次の発言").onclick();
      assert.equal(find(fresh, n => n.getAttribute?.("aria-label") === "訂正の種別").value, "correct");
    }
  } finally {
    bar.remove();
    await runTimers();
  }
}

async function checkN08StopSummaryDeferReasonsAndBoundaries() {
  const hc = run("hc");
  const prevActor = hc.actor, prevScope = hc.scope;
  const origAbort = sandbox.AbortController;
  sandbox.AbortController = AbortController;
  const fixedNowMs = Date.parse("2026-12-31T10:30:00+09:00");
  const fixedNowSec = Math.floor(fixedNowMs / 1000);
  const base = {
    audio_id: 5, visit_id: 41, patient_id: 7, patient_name: "合成 花子",
    audio_state: "sealed", sample_rate: 16000,
    received_samples: 16000 * 60, received_seconds: 60,
    client_sent_samples: 16000 * 60, unconfirmed_samples: 0, has_gap: false,
    marks_visible: true, marks: [],
  };
  try {
    hc.actor = 1; hc.scope = "all";

    // 1. 既知8種の待機理由を区別表示し、同じ文言に潰さず、内部コードを出さない。
    const llmBusy = content(sandbox.audioStopSummaryView({
      ...base, transcript_state: "queued", job_stage: "deferred",
      deferred_reason: "audio_deferred_llm_busy", next_attempt_at: fixedNowSec + 3600,
    }, {now: fixedNowMs}));
    const updating = content(sandbox.audioStopSummaryView({
      ...base, transcript_state: "queued", job_stage: "deferred",
      deferred_reason: "audio_deferred_update", next_attempt_at: fixedNowSec + 7200,
    }, {now: fixedNowMs}));
    assert.match(llmBusy, /処理枠の空き待ち（別のAI処理が終わり次第再開）/);
    assert.match(llmBusy, /再試行の目安: 11:30頃/);
    assert.match(updating, /更新中のため一時待機（更新・再起動後に再開）/);
    assert.match(updating, /再試行の目安: 12:30頃/);
    assert.notEqual(llmBusy, updating);
    assert.doesNotMatch(llmBusy + updating, /audio_deferred_|完了時刻|完了予定/);

    const reasonChecks = [
      ["audio_deferred_memory", /資源待ち（空きメモリの回復待ち）/],
      ["audio_deferred_swap", /資源待ち（システム負荷の落ち着き待ち）/],
      ["audio_deferred_ocr", /資源待ち（添付ファイルの読み取り完了待ち）/],
      ["audio_deferred_busy", /処理枠の空き待ち（別の音声処理が終わり次第再開）/],
      ["audio_deferred_recovery", /復旧中のため一時待機（復旧確認後に再開）/],
      ["audio_deferred_unverifiable", /状態を確認できないため一時待機/],
    ];
    for (const [code, pattern] of reasonChecks) {
      const txt = content(sandbox.audioStopSummaryView({
        ...base, transcript_state: "queued", job_stage: "deferred",
        deferred_reason: code, next_attempt_at: null,
      }, {now: fixedNowMs}));
      assert.match(txt, pattern, code);
      assert.doesNotMatch(txt, /audio_deferred_|再試行の目安/, code);
    }

    // 2. 未知コード・パス・理由欠落 deferred は「処理待ち・理由を確認できません」とし生値を出さない。
    for (const raw of ["/private/var/secret/log.txt", "unexpected_code", "__proto__", null, ""]) {
      const txt = content(sandbox.audioStopSummaryView({
        ...base, transcript_state: "unprocessed", job_stage: "deferred",
        deferred_reason: raw, next_attempt_at: null,
      }, {now: fixedNowMs}));
      assert.match(txt, /処理待ち・理由を確認できません/);
      assert.doesNotMatch(txt, /secret|unexpected_code|__proto__/);
    }

    // 3. 過去・日またぎ未来・無効値（0, -1, 文字列）の next_attempt_at を区別する。
    const pastTxt = content(sandbox.audioStopSummaryView({
      ...base, transcript_state: "queued", job_stage: "deferred",
      deferred_reason: "audio_deferred_recovery", next_attempt_at: fixedNowSec - 120,
    }, {now: fixedNowMs}));
    assert.match(pastTxt, /再試行の目安を過ぎています（最新の状態を再取得して確認してください）/);

    const nextDayTxt = content(sandbox.audioStopSummaryView({
      ...base, transcript_state: "queued", job_stage: "deferred",
      deferred_reason: "audio_deferred_memory", next_attempt_at: fixedNowSec + 14 * 3600,
    }, {now: fixedNowMs}));
    assert.match(nextDayTxt, /再試行の目安: 1\/1 00:30頃/);

    for (const badTs of [0, -10, NaN, "2026-12-31T12:00:00Z"]) {
      const txt = content(sandbox.audioStopSummaryView({
        ...base, transcript_state: "queued", job_stage: "deferred",
        deferred_reason: "audio_deferred_memory", next_attempt_at: badTs,
      }, {now: fixedNowMs}));
      assert.doesNotMatch(txt, /再試行の目安/);
    }

    // 4. 失敗・完了・実処理中は古い deferred_reason / next_attempt_at を表示せず、欠落併存を維持する。
    const failedGapTxt = content(sandbox.audioStopSummaryView({
      ...base, audio_state: "interrupted", has_gap: true,
      received_samples: 16000 * 40, received_seconds: 40,
      client_sent_samples: 16000 * 48, unconfirmed_samples: 16000 * 8,
      transcript_state: "failed", job_stage: "failed",
      deferred_reason: "audio_deferred_llm_busy", next_attempt_at: fixedNowSec + 600,
      marks: [{mark_id: 1, sample_offset: 16000 * 45, in_received_range: false, in_missing_range: true, label: "欠け確認"}],
    }, {now: fixedNowMs}));
    assert.match(failedGapTxt, /文字にできませんでした（手入力できます）/);
    assert.match(failedGapTxt, /送信未確認あり/);
    assert.match(failedGapTxt, /届いていない区間あり/);
    assert.match(failedGapTxt, /未受領・欠け範囲/);
    assert.doesNotMatch(failedGapTxt, /処理枠の空き待ち|再試行の目安/);

    // 待機中＋欠落併存: 欠けと待機理由・再試行目安の両方が独立表示される。
    const waitingGapTxt = content(sandbox.audioStopSummaryView({
      ...base, audio_state: "interrupted", has_gap: true,
      received_samples: 16000 * 40, received_seconds: 40,
      client_sent_samples: 16000 * 48, unconfirmed_samples: 16000 * 8,
      transcript_state: "queued", job_stage: "deferred",
      deferred_reason: "audio_deferred_update", next_attempt_at: fixedNowSec + 1800,
    }, {now: fixedNowMs}));
    assert.match(waitingGapTxt, /届いていない区間あり/);
    assert.match(waitingGapTxt, /更新中のため一時待機/);
    assert.match(waitingGapTxt, /再試行の目安: 11:00頃/);

    for (const nonWaiting of [
      {transcript_state: "ready", job_stage: "done"},
      {transcript_state: "running", job_stage: "asr"},
      {transcript_state: "queued", job_stage: "diarize"},
    ]) {
      const txt = content(sandbox.audioStopSummaryView({
        ...base, ...nonWaiting, deferred_reason: "audio_deferred_update", next_attempt_at: fixedNowSec + 600,
      }, {now: fixedNowMs}));
      assert.doesNotMatch(txt, /更新中のため一時待機|再試行の目安/);
    }

    // 5. 削除済みは待機理由・受領範囲・印を破棄する。
    const deletedTxt = content(sandbox.audioStopSummaryView({
      ...base, audio_state: "deleted", transcript_state: "queued", job_stage: "deferred",
      deferred_reason: "audio_deferred_update", next_attempt_at: fixedNowSec + 600,
      marks: [{mark_id: 2, sample_offset: 16000 * 10, in_received_range: true, in_missing_range: false, label: "削除済み印"}],
    }, {now: fixedNowMs}));
    assert.match(deletedTxt, /削除済みのため/);
    assert.doesNotMatch(deletedTxt, /00:00〜|更新中のため|再試行の目安|削除済み印/);

    // 6. 手動再取得での二重押下抑止・待機以外でボタン非表示・失敗時の古い記録破棄・削除反映・職員切替破棄（自動監視0回）。
    const readyPanel = sandbox.audioStopSummaryView({
      ...base, transcript_state: "ready", job_stage: "done", deferred_reason: null, next_attempt_at: null,
    }, {now: fixedNowMs, onRefresh: async () => base});
    assert.equal(button(readyPanel, "最新の状態を確認"), null, "待機対象がないときは再取得ボタンを出さない");

    let calls = 0, releaseFirst, mode = "defer";
    const panel = sandbox.audioStopSummaryView({
      ...base, transcript_state: "queued", job_stage: "deferred",
      deferred_reason: "audio_deferred_update", next_attempt_at: fixedNowSec - 60,
    }, {
      now: fixedNowMs,
      onRefresh: async () => {
        calls += 1;
        if (mode === "defer") {
          return new Promise(resolve => {
            releaseFirst = () => resolve({...base, transcript_state: "queued", job_stage: "deferred",
              deferred_reason: "audio_deferred_memory", next_attempt_at: fixedNowSec + 900});
          });
        }
        if (mode === "fail") return null;
        if (mode === "mismatch") return {...base, audio_id: 999, transcript_state: "ready", job_stage: "done"};
        if (mode === "deleted") return {...base, audio_state: "deleted"};
        return {...base, transcript_state: "ready", job_stage: "done", deferred_reason: null, next_attempt_at: null};
      },
    });
    document.body.append(panel);
    try {
      assert.equal(calls, 0, "初期描画だけでは再取得しない");
      const refreshBtn = () => button(panel, "最新の状態を確認");
      // 二重押下しても通信は1回のみ。
      const p1 = refreshBtn().onclick();
      refreshBtn().onclick();
      assert.equal(calls, 1, "再取得中の二重押下で二重リクエストしない");
      releaseFirst();
      await p1;
      assert.match(content(panel), /空きメモリの回復待ち/);
      assert.match(content(panel), /再試行の目安: 10:45頃/);

      // 再取得失敗で古い待機情報を残さず、手動再試行のみ残す。
      mode = "fail";
      await refreshBtn().onclick();
      assert.match(content(panel), /最新の状態を読み込めませんでした/);
      assert.doesNotMatch(content(panel), /空きメモリの回復待ち|00:00〜/, "失敗時に古い待機記録を残さない");

      // 対象ID不一致の応答も失敗扱いとして反映しない。
      mode = "mismatch";
      await button(panel, "もう一度確認").onclick();
      assert.match(content(panel), /最新の状態を読み込めませんでした/);
      assert.doesNotMatch(content(panel), /文字化済み/);

      // 完了に更新されると待機対象が消え、再取得ボタンも消える。
      mode = "ready";
      await button(panel, "もう一度確認").onclick();
      assert.match(content(panel), /文字化済み（未確認）/);
      assert.equal(button(panel, "最新の状態を確認"), null);

      // 削除応答で全情報を破棄し、再取得ボタンも出さない。
      mode = "deleted";
      const delPanel = sandbox.audioStopSummaryView({
        ...base, transcript_state: "queued", job_stage: "deferred",
        deferred_reason: "audio_deferred_update", next_attempt_at: fixedNowSec - 60,
      }, {now: fixedNowMs, onRefresh: async () => ({...base, audio_state: "deleted"})});
      document.body.append(delPanel);
      try {
        await button(delPanel, "最新の状態を確認").onclick();
        assert.match(content(delPanel), /削除済みのため/);
        assert.doesNotMatch(content(delPanel), /更新中のため|00:00〜/);
        assert.equal(button(delPanel, "最新の状態を確認"), null);
      } finally {
        delPanel.remove();
      }

      // 職員切替後の押下は通信を行わず即座に古い表示を閉じる。
      let scopeCalls = 0;
      const scopePanel = sandbox.audioStopSummaryView({
        ...base, transcript_state: "queued", job_stage: "deferred",
        deferred_reason: "audio_deferred_update", next_attempt_at: fixedNowSec - 60,
      }, {now: fixedNowMs, onRefresh: async () => {scopeCalls += 1; return base;}});
      document.body.append(scopePanel);
      try {
        hc.actor = 2;
        await button(scopePanel, "最新の状態を確認").onclick();
        assert.equal(scopeCalls, 0);
        assert.match(content(scopePanel), /表示範囲または職員が変わったため/);
        assert.doesNotMatch(content(scopePanel), /更新中のため一時待機|00:00〜/);
      } finally {
        scopePanel.remove();
      }
    } finally {
      panel.remove();
    }
  } finally {
    hc.actor = prevActor; hc.scope = prevScope;
    if (origAbort === undefined) delete sandbox.AbortController; else sandbox.AbortController = origAbort;
  }
}

module.exports = [
  collected("N08-1 audioStopSummaryView distinguishes defer reasons, attempt estimates, and stale/deleted/scope guards", checkN08StopSummaryDeferReasonsAndBoundaries),
  collected("VA37-5 a failed save after a jump keeps the draft and identifies the sender", checkFailedCorrectionAfterJump),
  collected("VA37-4 correction drafts, filters and shortcuts stay with each statement", checkStatementDrafts),
  collected("VA37-3 a correction stays with its statement, assigned speakers win", checkCorrectionStaysWithItsStatementAndAssignedSpeakers),
  collected("VA35-2 roles are assigned again after the speakers were separated again", checkRolesAreAssignedAgainAfterSeparatingAgain),
  collected("VA37-2 transcriptTriageBar clears inaudible and needs-check marks", checkReviewMarksCanBeCleared),
  collected("VA24-1 speaker badges, overlap, gap separation and deduplication", checkVa24SpeakerBadgesAndDeduplication),
  collected("VA24-2 fetchPageSpeakers 100/101 pagination, fallback and demo", checkVa24FetchPageSpeakers100101AndFallback),
  collected("VA24-3 guardPlaybackLifecycle fold, switch, expiry, revoke, reload, demo", checkVa24GuardPlaybackLifecycle),
  collected("VA31-1 unified entry guard, zero-mic fallback and target isolation", checkVa31UnifiedEntryGuardAndZeroMicFallback),
  collected("VA32-1 audioBandMarkControl rapid tap, retry and stop summary view", checkVa32MarkControlRapidTapFailureAndStopSummary),
  collected("VA33-4 guard every row across automatic refresh and retry", checkVa33AllRowsAcrossAutomaticRefreshAndRetry),
  collected("VA33-3 preserve failure and identify changed recording", checkVa33FailureSurvivesAnotherVisitSave),
  collected("VA33-2 prevent overlapping saves across visits", checkVa33ResumeCardSerializesVisitSaves),
  collected("VA33-1 visitAudioReviewResumeCard batch single query and state save", checkVa33ResumeCardBatchNoNPlusOneAndSave),
  collected("VA35-1 speakerRoleAssignmentPanel representative clip, conflict and deleted audio", checkVa35SpeakerRoleAssignmentConflictAndDeletedAudio),
  collected("VA37-1 transcriptTriageBar triage, filters, speed, correction and IME guard", checkVa37TriageFiltersPlaybackCorrectionAndImeGuard),
];
