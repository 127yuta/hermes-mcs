"use strict";
// VA17 (稼働状況監視)・VA20 (固定合成モデル比較)・VA22 (承認済み構成切替) の DOM 契約テスト。
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {Element, document, listeners, timers, sandbox, content, find, findAll, button, settle, runTimers} = require("../runtime");
const {collected} = require("../registry");

const MARKUP = "<img src=x onerror=alert(1)>";
const LONG_NAME = "合成音声モデル表示名称" + "長".repeat(120);

function ensureAudioOpsLoaded() {
  if (typeof sandbox.buildAudioOpsPanel === "function") return;
  const scriptPath = path.join(__dirname, "../../../../mcs/views/local_chat/audio_ops.js");
  vm.runInContext(fs.readFileSync(scriptPath, "utf8"), sandbox);
}

function makeStatus(overrides = {}) {
  return {
    at: 1800000000,
    settings_version: 2,
    settings_digest: "a".repeat(64),
    flags: {
      recording_enabled: true,
      transcription_enabled: true,
      diarization_enabled: true,
      benchmark_enabled: true,
      switch_enabled: true,
    },
    selected_config: {
      state: "configured",
      candidate_id: "a-" + "1".repeat(20),
      config_digest: "1".repeat(64),
      diarizer_mode: "none",
      display_name: "合成構成アルファ",
      activated_at: 1799990000,
      v1_present: false,
      registry_present: true,
      registry_broken: false,
    },
    loaded_entity: {
      state: "idle",
      candidate_id: "a-" + "1".repeat(20),
      config_digest: "1".repeat(64),
      diarizer_mode: "none",
      matches_selected: true,
    },
    current_stage: "idle",
    queue: {waiting_count: 0, running_count: 0, recording_count: 0, waiting_audio_seconds: 0, oldest_waiting_age_seconds: null},
    timestamps: {last_response_at: 1799999000, last_success_at: 1799998500},
    health: {
      installation_state: "installed",
      observation_state: "fresh",
      deferred_reason: null,
      next_action_code: "none",
      recovery_required: false,
      restored_hold: false,
      resources: {state: "measured", pressure: 1, headroom_bytes: 8 * 1073741824, swap_bytes: 0, age_seconds: 12},
    },
    switch: {status: "idle", version: 3, operation_id: null, reserved_expires_at: null, recovery_required: false},
    aggregates: {
      "24h": {
        window_seconds: 86400,
        observation_state: "measured",
        truncated: false,
        recordings: {total: 10, succeeded: 6, silent: 1, with_gap: 1, diarization_failed: 1, failed: 0, cancelled: 1, in_progress: 0},
        attempts: {total_attempts: 14, retries: 2, deferrals: 1, failures: 1, cancellations: 1},
      },
      "7d": {
        window_seconds: 604800,
        observation_state: "measured",
        truncated: false,
        recordings: {total: 40, succeeded: 34, silent: 2, with_gap: 2, diarization_failed: 1, failed: 1, cancelled: 0, in_progress: 0},
        attempts: {total_attempts: 45, retries: 4, deferrals: 2, failures: 1, cancellations: 0},
      },
    },
    ...overrides,
  };
}

function makeCandidate(ch, extra = {}) {
  return {
    candidate_id: `a-${ch.repeat(20)}`,
    config_digest: ch.repeat(64),
    display_name: `合成候補-${ch.toUpperCase()}`,
    generation_id: `gen-${ch}`,
    asr: {method: "synthetic_asr", runtime_version: "2.1", quantization: "fp16"},
    aligner: {method: "synthetic_aligner", runtime_version: "1.4", dictionary: "dict-v2"},
    diarizer: {method: "none", runtime_version: "none"},
    merge_rule: {rule: "asr_only", version: "1.0"},
    device_policy: "auto_local",
    status: "available",
    reasons: [],
    compatibility: {arch: "ok", os: "ok"},
    required_bytes: 512 * 1048576,
    approved: true,
    ...extra,
  };
}

async function checkStatusIdleNormalAndSeparation() {
  ensureAudioOpsLoaded();
  let openedSettings = 0;
  const panel = sandbox.audioOpsStatusPanel({
    apiFn: async () => makeStatus(),
    onOpenSettings: () => {openedSettings++;},
  });
  await panel.load();
  const text = content(panel.node);
  assert.match(text, /正常待機（未ロード正常）/);
  assert.match(text, /未ロード（待機正常/);
  assert.match(text, /設定済みの構成[\s\S]*合成構成アルファ/);
  assert.match(text, /録音機能[\s\S]*有効/);
  assert.match(text, /文字起こし機能[\s\S]*有効/);
  assert.match(text, /成功 6件/);
  assert.match(text, /無音 1件/);
  assert.match(text, /欠けあり 1件/);
  assert.match(text, /分離失敗 1件/);
  assert.match(text, /再試行 2回/);
  assert.match(text, /取消 1件/);
  assert.match(text, /この画面を閉じても実行中の文字起こしは止まりません/);
  // 未ロード正常を warn チップで異常扱いしない。
  const statusChip = find(panel.node, n => n.className?.includes("chip") && /正常待機/.test(n.textContent));
  assert.ok(statusChip && !statusChip.className.includes("chip-warn"), "未ロード正常を異常表示しない");
  const settingsBtn = button(panel.node, "事業所の設定で録音・文字起こし設定を開く");
  assert.ok(settingsBtn);
  settingsBtn.click();
  assert.equal(openedSettings, 1);
  panel.dispose();
}

async function checkStatusAllStatesAndUnmeasuredNoCarryOver() {
  ensureAudioOpsLoaded();
  let currentStatus = makeStatus();
  const panel = sandbox.audioOpsStatusPanel({apiFn: async () => currentStatus});

  // 1) 正常データ表示後に欠測データへ切替え → 前回の成功値を流用しない & 予測なし。
  await panel.load();
  assert.match(content(panel.node), /成功 6件/);
  assert.match(content(panel.node), /ホスト資源と詳細状態\s*計測済み/);
  assert.match(content(panel.node), /完了予測[\s\S]*未測定/);

  currentStatus = makeStatus({
    health: {
      installation_state: "installed",
      observation_state: "unmeasured",
      deferred_reason: null,
      next_action_code: "verify_host_state",
      recovery_required: false,
      restored_hold: false,
      resources: {state: "unmeasured", pressure: null, headroom_bytes: null, swap_bytes: null, age_seconds: null},
    },
    aggregates: {
      "24h": {window_seconds: 86400, observation_state: "unmeasured", truncated: false, recordings: {}, attempts: {}},
      "7d": {window_seconds: 604800, observation_state: "unmeasured", truncated: false, recordings: {}, attempts: {}},
    },
  });
  await panel.load();
  const afterMissing = content(panel.node);
  assert.doesNotMatch(afterMissing, /成功 6件/, "前回の成功値を欠測欄へ流用しない");
  assert.match(afterMissing, /未測定/);

  // 2) 各状態ごとの次の 1 操作を検証。
  const cases = [
    ["未導入", makeStatus({health: {...makeStatus().health, installation_state: "uninstalled", next_action_code: "install_audio_model"}, selected_config: {state: "uninstalled"}, loaded_entity: {state: "uninstalled"}}), /未導入/, /音声認識モデルを配置/],
    ["未承認", makeStatus({selected_config: {state: "unselected", config_digest: null, v1_present: false}}), /未承認・未選択/, /手動評価と人承認/],
    ["処理中", makeStatus({loaded_entity: {state: "running", candidate_id: "a-" + "1".repeat(20), config_digest: "1".repeat(64), diarizer_mode: "none", matches_selected: true}, current_stage: "asr", queue: {waiting_count: 2, running_count: 1, recording_count: 0, waiting_audio_seconds: 180, oldest_waiting_age_seconds: 65}}), /処理中/, /画面を閉じても処理は止まりません/],
    ["資源待ち", makeStatus({current_stage: "deferred", health: {...makeStatus().health, deferred_reason: "audio_deferred_memory", next_action_code: "wait_memory_headroom"}}), /資源待ち/, /空きメモリ/],
    ["停止", makeStatus({flags: {...makeStatus().flags, recording_enabled: false, transcription_enabled: false}}), /停止中/, /事業所の設定/],
    ["要復旧", makeStatus({health: {...makeStatus().health, recovery_required: true, next_action_code: "run_switch_restore"}}), /要復旧/, /構成切替画面から元の承認済み構成へ復帰/],
  ];
  for (const [label, payload, stateRe, nextRe] of cases) {
    currentStatus = payload;
    await panel.load();
    const txt = content(panel.node);
    assert.match(txt, stateRe, `${label}: 状態表示`);
    assert.match(txt, nextRe, `${label}: 次の1操作案内`);
  }
  panel.dispose();
}

async function checkStatusLongTextXssAndNoSensitiveLeak() {
  ensureAudioOpsLoaded();
  const panel = sandbox.audioOpsStatusPanel({
    apiFn: async () => makeStatus({
      selected_config: {
        ...makeStatus().selected_config,
        display_name: `${LONG_NAME} ${MARKUP}`,
      },
      // 絶対パスを含む異常値が紛れても表示をマスクする。
      current_stage: "/Users/admin/private/audio.pcm",
    }),
  });
  await panel.load();
  const txt = content(panel.node);
  assert.ok(txt.includes(LONG_NAME), "長文表示名が欠落しない");
  assert.ok(txt.includes(MARKUP), "HTMLタグはテキストとして描画される");
  assert.equal(panel.node.querySelector("img"), null, "HTML注入が実行されない");
  assert.doesNotMatch(txt, /\/Users\/admin\/private/, "絶対パスを表示しない");
  panel.dispose();
}

async function checkRunsFullFlowResumeAndResultTable() {
  ensureAudioOpsLoaded();
  const candA = makeCandidate("a", {matches_running: true, asr: {method: "synthetic_asr", runtime_version: "1.0", quantization: "fp16"}});
  const candB = makeCandidate("b", {asr: {method: "synthetic_asr", runtime_version: "1.0", quantization: "8bit"}, diarizer: {method: "synthetic_diar", runtime_version: "2.0"}});
  const candBad = makeCandidate("c", {status: "unavailable", reasons: ["incompatible_arch"]});

  let runState = {enabled: true, state: "idle", active_run: null, latest: null, history: []};
  let jumpedDigest = null;
  const posted = [];

  const apiFn = async (_route, body, opts) => {
    if (opts?.method === "POST") {
      posted.push(body);
      if (body.action === "inspect") {
        return {
          ok: true,
          active_config: {config_digest: candA.config_digest},
          registry: {candidates: [candA, candB, candBad], registry_broken: false},
        };
      }
      if (body.action === "plan") {
        return {
          ok: true,
          run_id: "audio-500-run",
          plan_digest: "d".repeat(64),
          selected_candidates: [candA, candB],
          excluded_candidates: [{candidate_id: candBad.candidate_id, display_name: candBad.display_name, excluded_reason: "incompatible_arch"}],
          required_bytes: 1073741824,
          free_bytes: 20 * 1073741824,
          space_sufficient: true,
          business_impact: {defers_heavy_audio_jobs: true, max_concurrent_runs: 1},
          fixed_corpus: {available: true, synthetic_only: true, approval_eligible: false, diagnostic_only: true},
        };
      }
      if (body.action === "start") {
        runState = {
          enabled: true,
          state: "running",
          active_run: {
            run_id: "audio-500-run",
            phase: "running",
            cancel_requested: false,
            recovery_verified: false,
            progress: {
              current_position: 1,
              total_candidates: 2,
              current_candidate_id: candB.candidate_id,
              current_stage: "diarize",
              completed_trials: null,
              planned_trials: null,
            },
            candidates: [candA, candB],
          },
          latest: null,
          history: [],
        };
        return {ok: true, accepted: true, run_id: "audio-500-run"};
      }
    }
    return runState;
  };

  const panel = sandbox.audioOpsRunsPanel({
    apiFn,
    canOperate: true,
    onJumpToSwitch: digest => {jumpedDigest = digest;},
  });
  await panel.load();
  button(panel.node, "登録候補を再検査").click();
  await settle();

  const chooserText = content(panel.node);
  assert.match(chooserText, /合成候補-A/);
  assert.match(chooserText, /量子化 fp16/);
  assert.match(chooserText, /量子化 8bit/);
  assert.match(chooserText, /この Mac の CPU 構成と互換性がありません/);
  assert.equal(button(panel.node, "比較計画を確認").disabled, true, "未選択時は計画ボタン無効");

  const boxes = findAll(panel.node, n => n.tagName === "input" && n.type === "checkbox");
  assert.equal(boxes.length, 3);
  assert.equal(boxes[2].disabled, true, "除外候補は選択不可");
  boxes[0].checked = true; boxes[0].onchange();
  boxes[1].checked = true; boxes[1].onchange();
  assert.equal(posted.filter(b => b.action === "start").length, 0, "候補選択だけでは開始しない");

  button(panel.node, "比較計画を確認").click();
  await settle();
  const planText = content(panel.node);
  assert.match(planText, /比較計画の確認/);
  assert.match(planText, /試験時間目安[\s\S]*未測定/);
  assert.match(planText, /通常 LLM の最終枠・手入力・録音停止・同意取消は保護/);
  assert.match(planText, /除外された候補（1件）/);

  button(panel.node, "この計画で比較を開始").click();
  await settle();
  const liveText = content(panel.node);
  assert.match(liveText, /候補 2 \/ 2・合成候補-B/);
  assert.match(liveText, /未計測（推測した進捗率は表示しません/);
  assert.equal(panel.node.querySelector("progress"), null, "未計測時に推測プログレスバーを出さない");

  // 途中離脱後に別インスタンスで開き直しても同一実行へ復帰する。
  panel.dispose();
  const resumed = sandbox.audioOpsRunsPanel({
    apiFn,
    canOperate: true,
    onJumpToSwitch: digest => {jumpedDigest = digest;},
  });
  await resumed.load();
  assert.match(content(resumed.node), /候補 2 \/ 2・合成候補-B/);

  // 完了後の結果表検証: 重大誤帰属が先頭、同条件差強調、異条件・試行不足・未承認明示、30分換算と実測区別。
  runState = {
    enabled: true,
    state: "idle",
    active_run: null,
    latest: {
      run: {run_id: "audio-500-run", phase: "finished", outcome: "completed", recovery_verified: true, finished_at: 1800001000},
      summary: {
        run_id: "audio-500-run",
        recorded_at: 1800001000,
        candidates: [
          {
            candidate_id: candA.candidate_id, display_name: candA.display_name, config_digest: candA.config_digest,
            mode: "end_to_end", stage_group: "asr_swap", status: "completed", approved: false,
            warm_completed_count: 3, warm_planned_count: 3, warm_elapsed_median: 12.5, warm_real_rtf_median: 0.2,
            rss_peak_bytes: 2 * 1073741824, business_delay_seconds: 0.5,
            representative_score: {
              critical_misattribution_rate: 0.05,
              critical_terms: {drug_error_rate: 0.02, number_error_rate: 0.01, negation_error_rate: 0.0},
              text_cer: 0.08, der: 0.12, der_breakdown: {missed_speech: 0.03, false_alarm: 0.04, speaker_confusion: 0.05}, cp_cer: 0.11,
            },
          },
          {
            candidate_id: candB.candidate_id, display_name: candB.display_name, config_digest: candB.config_digest,
            mode: "end_to_end", stage_group: "asr_swap", status: "completed", approved: false,
            warm_completed_count: 3, warm_planned_count: 3, warm_elapsed_median: 10.0, warm_real_rtf_median: 0.15,
            rss_peak_bytes: 1.5 * 1073741824, business_delay_seconds: 0.2,
            representative_score: {
              critical_misattribution_rate: 0.02,
              text_cer: 0.06, der: 0.09, cp_cer: 0.08,
            },
          },
          {
            candidate_id: "a-" + "e".repeat(20), display_name: "合成候補-異条件", config_digest: "e".repeat(64),
            mode: "diarization_stage", stage_group: "diarization_fluidaudio_standard", status: "completed", approved: false,
            warm_completed_count: 1, warm_planned_count: 3, warm_elapsed_median: null, warm_real_rtf_median: null,
            representative_score: {critical_misattribution_rate: null, text_cer: null, der: 0.1, cp_cer: null},
          },
        ],
      },
    },
    history: [{run_id: "audio-500-run", phase: "finished", outcome: "completed", candidate_count: 3, recovery_verified: true}],
  };
  await runTimers();
  const resText = content(resumed.node);
  const ths = findAll(resumed.node, n => n.tagName === "th" && n.getAttribute("role") === "columnheader").map(n => n.textContent);
  assert.equal(ths[1], "重大な誤帰属・薬名・数値・否定", "結果表の先頭評価列が重大誤帰属・薬名・数値・否定");
  assert.match(resText, /薬名 2\.0%/);
  assert.match(resText, /漏れ 3\.0%・誤検出 4\.0%・話者混同 5\.0%/);
  assert.match(resText, /実測 12\.5秒 \/ 30分換算（計算値） 6分（RTF 0\.20）/);
  assert.match(resText, /同条件差 −3\.0pt/);
  assert.match(resText, /異条件（比較対象外）/);
  assert.match(resText, /試行不足/);
  assert.match(resText, /未承認/);
  assert.match(resText, /--confirm-human/);
  assert.equal(button(resumed.node, "適用する"), null, "自動適用ボタンは存在しない");

  button(resumed.node, "承認済み構成の切替画面を確認する").click();
  assert.equal(jumpedDigest, candA.config_digest);
  resumed.dispose();
}

async function checkRunsEmptyAllExcludedOneFailedAndReadOnly() {
  ensureAudioOpsLoaded();
  const candFail = makeCandidate("f");
  const candExcl = makeCandidate("x", {status: "unavailable", reasons: ["hash_mismatch"]});
  let inspectCandidates = [];

  const panel = sandbox.audioOpsRunsPanel({
    canOperate: true,
    apiFn: async (_route, body, opts) => {
      if (opts?.method === "POST" && body.action === "inspect") {
        return {ok: true, active_config: null, registry: {candidates: inspectCandidates}};
      }
      return {
        enabled: true,
        state: "idle",
        active_run: null,
        latest: {
          run: {run_id: "audio-partial", phase: "finished", outcome: "partial_failed", finished_at: 1800002000},
          summary: {
            run_id: "audio-partial",
            recorded_at: 1800002000,
            candidates: [
              {
                candidate_id: candFail.candidate_id, display_name: "合成候補-成功側",
                mode: "end_to_end", stage_group: "asr_swap", status: "completed",
                warm_completed_count: 3, warm_planned_count: 3, warm_elapsed_median: 9.2, warm_real_rtf_median: 0.18,
                representative_score: {critical_misattribution_rate: 0.01, text_cer: 0.05, der: 0.08, cp_cer: 0.07},
              },
              {
                candidate_id: "a-" + "9".repeat(20), display_name: "合成候補-失敗側",
                mode: "end_to_end", stage_group: "asr_swap", status: "failed", error_code: "audio_stage_failed",
                warm_completed_count: 0, warm_planned_count: 3, warm_elapsed_median: null, warm_real_rtf_median: null,
                representative_score: null,
              },
            ],
          },
        },
        history: [],
      };
    },
  });

  await panel.load();
  // 1候補失敗でも成功候補の結果表と失敗理由が両方表示される。
  assert.match(content(panel.node), /一部候補で失敗/);
  assert.match(content(panel.node), /合成候補-成功側/);
  assert.match(content(panel.node), /合成候補-失敗側/);
  assert.match(content(panel.node), /失敗理由/);

  // 空候補
  button(panel.node, "登録候補を再検査").click();
  await settle();
  assert.match(content(panel.node), /登録されている候補がありません/);

  // 全件除外
  inspectCandidates = [candExcl];
  button(panel.node, "登録候補を再検査").click();
  await settle();
  assert.match(content(panel.node), /すべての候補が除外/);
  assert.match(content(panel.node), /ハッシュが一致しません/);
  assert.equal(button(panel.node, "比較計画を確認").disabled, true);
  panel.dispose();

  // 権限なし（観察専用）
  const readOnly = sandbox.audioOpsRunsPanel({
    canOperate: false,
    apiFn: async () => ({enabled: true, state: "idle", active_run: null, latest: null, history: []}),
  });
  await readOnly.load();
  assert.match(content(readOnly.node), /閲覧専用/);
  assert.equal(button(readOnly.node, "登録候補を再検査"), null);
  readOnly.dispose();
}

async function checkSwitchIndependentSelectAlignerAndLifecycle() {
  ensureAudioOpsLoaded();
  const candNone = makeCandidate("1", {
    display_name: "合成ASR-1",
    asr: {method: "synthetic_asr_a", runtime_version: "1.0", quantization: "fp16"},
    aligner: {method: "none", runtime_version: "none", dictionary: "none"},
    diarizer: {method: "none", runtime_version: "none"},
  });
  const candDiar = makeCandidate("2", {
    display_name: "合成ASR-1",
    asr: {method: "synthetic_asr_a", runtime_version: "1.0", quantization: "fp16"},
    aligner: {method: "synthetic_aligner_x", runtime_version: "2.3", dictionary: "med-dict-v3"},
    diarizer: {method: "synthetic_diar_v1", runtime_version: "1.1"},
  });
  const candUnapproved = makeCandidate("3", {
    display_name: "合成ASR-2未承認",
    asr: {method: "synthetic_asr_b", runtime_version: "2.0", quantization: "8bit"},
    diarizer: {method: "none", runtime_version: "none"},
    approved: false,
    approval_state: "unapproved",
  });

  let swStatus = {status: "idle", version: 3, operation_id: null, reserved_expires_at: null, recovery_required: false};
  let openedSettings = 0;
  const posts = [];

  const panel = sandbox.audioOpsSwitchPanel({
    canOperate: true,
    onOpenSettings: () => {openedSettings++;},
    apiFn: async (_route, body, opts) => {
      if (opts?.method === "POST") {
        posts.push(body);
        if (body.action === "plan") {
          return {ok: true, operation_id: "sw-" + "b".repeat(20), plan_digest: "c".repeat(64), expected_version: 3, first_activation: false};
        }
        if (body.action === "reserve") {
          swStatus = {status: "reserved", version: 4, operation_id: "sw-" + "b".repeat(20), reserved_expires_at: 1800001800, recovery_required: false};
          return {ok: true, status: "reserved", version: 4};
        }
        if (body.action === "cancel") {
          swStatus = {status: "cancelled", version: 5, operation_id: "sw-" + "b".repeat(20), reserved_expires_at: null, recovery_required: false};
          return {ok: true, status: "cancelled", version: 5};
        }
        if (body.action === "restore") {
          return {ok: false, status: 409, data: {error: "previous_config_invalid"}};
        }
      }
      return {
        ...makeStatus({
          queue: {waiting_count: 1, running_count: 0, recording_count: 1, waiting_audio_seconds: 90, oldest_waiting_age_seconds: 30},
          switch: swStatus,
        }),
        candidates: [candNone, candDiar, candUnapproved],
      };
    },
  });

  await panel.load();
  // 録音・要約の二重スイッチ（checkbox）が存在せず、事業所設定リンクのみ。
  assert.equal(findAll(panel.node, n => n.tagName === "input" && n.type === "checkbox").length, 0, "切替画面に二重スイッチを作らない");
  const settingsBtn = button(panel.node, "事業所の設定を開く（録音・文字起こし・要約・切替の有効設定）");
  assert.ok(settingsBtn);
  settingsBtn.click();
  assert.equal(openedSettings, 1);

  // 分離なしが明示され、候補選択だけでは起動・POST しない。
  assert.match(content(panel.node), /話者分離なし（文字起こしのみ）/);
  assert.match(content(panel.node), /録音中 1件 ／ 待ち 1件/);
  const selects = findAll(panel.node, n => n.tagName === "select");
  assert.equal(selects.length, 2, "ASR と話者分離が独立選択");

  // 話者分離を選択すると互換時刻補正が自動選択され、詳細で版確認できる。選択時に POST しない。
  selects[1].focus();
  selects[1].value = "synthetic_diar_v1";
  selects[1].onchange();
  assert.equal(posts.length, 0, "候補選択時は起動・送信しない");
  assert.equal(document.activeElement.getAttribute("aria-label"), "話者分離方式の選択", "選択変更後もフォーカス維持");
  const afterPick = content(panel.node);
  assert.match(afterPick, /互換時刻補正（自動選択）: synthetic_aligner_x・版 2\.3・辞書 med-dict-v3/);

  // plan → reserve → cancel
  button(panel.node, "切替計画を確認").click();
  await settle();
  assert.equal(posts.at(-1).action, "plan");
  button(panel.node, "切替を予約").click();
  await settle();
  assert.equal(posts.at(-1).action, "reserve");
  assert.match(content(panel.node), /切替予約が進行中です/);

  button(panel.node, "切替予約を取り消す").click();
  await settle();
  assert.equal(posts.at(-1).action, "cancel");
  assert.match(content(panel.node), /予約を取り消しました/);

  // 未承認候補を選ぶと理由と手動承認手順が出て計画ボタン無効。
  const selects2 = findAll(panel.node, n => n.tagName === "select");
  selects2[0].value = selects2[0].children[1].value;
  selects2[0].onchange();
  assert.match(content(panel.node), /未承認/);
  assert.match(content(panel.node), /--confirm-human/);
  assert.equal(button(panel.node, "切替計画を確認").disabled, true);

  // 期限切れ & 要復旧・復帰不可時の手入力継続案内。
  swStatus = {status: "expired", version: 6, operation_id: "sw-" + "b".repeat(20), reserved_expires_at: 1799999999, recovery_required: false};
  await panel.load();
  assert.match(content(panel.node), /期限切れ/);

  swStatus = {status: "recovery_required", version: 7, operation_id: "sw-" + "b".repeat(20), reserved_expires_at: null, recovery_required: true};
  await panel.load();
  assert.match(content(panel.node), /訪問記録の手入力はそのまま継続できます/);
  button(panel.node, "元の構成へ復帰").click();
  await settle();
  assert.match(content(panel.node), /元の構成が失効または破損しているため復帰できません/);
  assert.match(content(panel.node), /訪問記録の手入力はそのまま継続できます/);

  panel.dispose();
}

async function checkSwitchReadsCandidatesWithoutBenchmark() {
  ensureAudioOpsLoaded();
  const posts = [];
  const panel = sandbox.audioOpsSwitchPanel({
    canOperate: true,
    apiFn: async (route, body, opts) => {
      if (opts?.method !== "POST") return makeStatus({flags: {...makeStatus().flags, benchmark_enabled: false}});
      posts.push([route, body.action]);
      return {ok: true, candidates: [makeCandidate("1", {approval_state: "unapproved", approved: undefined})]};
    },
  });
  await panel.load();
  assert.deepEqual(posts, [["api/ops/audio.switch", "candidates"]], "比較の検査は呼ばない");
  assert.match(content(panel.node), /合成候補-1/);
  assert.match(content(panel.node), /未承認/);
  panel.dispose();
}

async function checkSwitchKeepsCandidateFailuresApartFromNone() {
  ensureAudioOpsLoaded();
  let list = {ok: true, candidates: [makeCandidate("1")]};
  let overrides = {};
  let canOperate = true;
  const panel = sandbox.audioOpsSwitchPanel({
    canOperate: () => canOperate,
    apiFn: async (_route, _body, opts) => (opts?.method === "POST" ? list : makeStatus(overrides)),
  });
  const shows = async () => {
    await panel.load();
    return content(panel.node);
  };
  assert.match(await shows(), /合成候補-1/);
  // 失敗したら前回の候補を残さず、0 件とも言わない。
  list = {ok: false, status: 503, data: {error: "storage_unavailable"}};
  const failed = await shows();
  assert.match(failed, /登録構成を取得できませんでした。/);
  assert.doesNotMatch(failed, /合成候補-1|見つかりません/);
  assert.equal(button(panel.node, "切替計画を確認"), null);
  list = {ok: false, status: 403, data: {error: "admin_required"}};
  assert.match(await shows(), /登録構成を取得できませんでした。この操作は管理者のみ実行できます。/);
  list = {ok: true, candidates: []};
  assert.match(await shows(), /選択できる登録構成が見つかりません/);
  list = {ok: true, candidates: [makeCandidate("1")]};
  assert.match(await shows(), /合成候補-1/);
  overrides = {flags: {...makeStatus().flags, switch_enabled: false, benchmark_enabled: false}};
  assert.doesNotMatch(await shows(), /合成候補-1|見つかりません/);
  overrides = {};
  canOperate = false;
  assert.doesNotMatch(await shows(), /合成候補-1|見つかりません/);
  canOperate = true;
  overrides = {selected_config: {...makeStatus().selected_config, registry_broken: true}};
  assert.match(await shows(), /音声構成台帳を読み取れません。/);
  panel.dispose();
}

async function checkSwitchKeepsShownCandidatesWhileReloading() {
  ensureAudioOpsLoaded();
  const list = {ok: true, candidates: [makeCandidate("1")]};
  let release = null, hold = false;
  const panel = sandbox.audioOpsSwitchPanel({
    canOperate: true,
    apiFn: async (_route, _body, opts) => {
      if (opts?.method !== "POST") return makeStatus();
      return hold ? new Promise(resolve => {release = () => resolve(list);}) : list;
    },
  });
  await panel.load();
  hold = true;
  const reading = panel.load();
  await settle();
  panel.selectDigest("1".repeat(64)); // 読取り中の再描画
  assert.match(content(panel.node), /切替先の構成を選ぶ[\s\S]*合成候補-1/);
  release();
  await reading;
  assert.match(content(panel.node), /合成候補-1/);
  panel.dispose();
}

async function checkSwitchBlockedStatesAndReadOnly() {
  ensureAudioOpsLoaded();
  const candMismatch = makeCandidate("4", {status: "unavailable", reasons: ["hash_mismatch"]});
  // 初期 OFF
  const offPanel = sandbox.audioOpsSwitchPanel({
    canOperate: true,
    apiFn: async () => ({
      ...makeStatus({flags: {...makeStatus().flags, switch_enabled: false}}),
      candidates: [candMismatch],
    }),
  });
  await offPanel.load();
  assert.match(content(offPanel.node), /初期設定で無効（OFF）/);
  assert.match(content(offPanel.node), /実体不一致・利用不可/);
  assert.equal(button(offPanel.node, "切替計画を確認"), null);
  offPanel.dispose();

  // 観察専用・一般職員（canOperate: false）
  const roPanel = sandbox.audioOpsSwitchPanel({
    canOperate: false,
    apiFn: async () => ({
      ...makeStatus(),
      candidates: [makeCandidate("1"), makeCandidate("2", {asr: {method: "synthetic_asr", runtime_version: "1.0", quantization: "8bit"}})],
    }),
  });
  await roPanel.load();
  assert.match(content(roPanel.node), /閲覧専用（または一般職員権限）/);
  assert.equal(button(roPanel.node, "切替計画を確認"), null);
  for (const sel of findAll(roPanel.node, n => n.tagName === "select")) {
    assert.equal(sel.disabled, true);
  }
  roPanel.dispose();
}

async function checkIntegratedInitialRead() {
  ensureAudioOpsLoaded();
  const previous = globalThis.connectByParent;
  try {
    globalThis.connectByParent = true;
    for (const initialTab of ["status", "runs", "switch"]) {
      const calls = [], route = initialTab === "runs" ? "ops/audio.runs" : "ops/audio.status";
      const panel = sandbox.buildAudioOpsPanel({initialTab, canOperate: false, apiFn: async (path, _, options) => {
        calls.push([path, options.method]);
        return initialTab === "runs" ? {state: "idle", enabled: false, history: []} : makeStatus();
      }});
      try {
        document.body.append(panel.node);
        await panel.load();
        assert.deepEqual(calls, [[route, "GET"]], initialTab + " は初回表示で一度だけ取得する");
        assert.ok(panel[initialTab + "Panel"].state(), "表示時の読取りが終わるまで待つ");
        await panel.load();
        assert.deepEqual(calls, [[route, "GET"], [route, "GET"]], "表示中の明示更新では取り直す");
      } finally {
        panel.dispose();
        panel.node.remove();
      }
    }
  } finally {globalThis.connectByParent = previous;}
}

async function checkIntegratedPanelJumpAndFocusRetention() {
  ensureAudioOpsLoaded();
  const candA = makeCandidate("a", {asr: {method: "synthetic_asr", runtime_version: "1.0", quantization: "fp16"}});
  const candB = makeCandidate("b", {asr: {method: "synthetic_asr", runtime_version: "1.0", quantization: "8bit"}});
  const integrated = sandbox.buildAudioOpsPanel({
    canOperate: true,
    apiFn: async (route, _body, opts) => {
      if (opts?.method === "GET" && route === "ops/audio.runs") {
        return {
          enabled: true,
          state: "idle",
          active_run: null,
          latest: {
            run: {run_id: "audio-jump", phase: "finished", outcome: "completed", recovery_verified: true, finished_at: 1800001000},
            summary: {
              run_id: "audio-jump",
              recorded_at: 1800001000,
              candidates: [{
                candidate_id: candB.candidate_id, display_name: candB.display_name, config_digest: candB.config_digest,
                mode: "end_to_end", stage_group: "asr_swap", status: "completed",
                warm_completed_count: 3, warm_planned_count: 3, warm_elapsed_median: 8.0, warm_real_rtf_median: 0.16,
                representative_score: {critical_misattribution_rate: 0.01, text_cer: 0.04, der: 0.07, cp_cer: 0.06},
              }],
            },
          },
          history: [],
        };
      }
      return {...makeStatus(), candidates: [candA, candB]};
    },
  });

  await integrated.load();
  assert.equal(integrated.currentTab(), "status");

  // 候補比較タブへ切替えて「承認済み構成の切替画面を確認する」を押すと構成切替タブへ遷移し candB が選択される。
  integrated.select("runs");
  await settle();
  assert.equal(integrated.currentTab(), "runs");
  button(integrated.runsPanel.node, "承認済み構成の切替画面を確認する").click();
  await settle();
  assert.equal(integrated.currentTab(), "switch");
  assert.match(content(integrated.switchPanel.node), /合成候補-B/);

  // 実行中ポーリング更新時のフォーカス維持を検証。
  let trial = 1;
  const focusRuns = sandbox.audioOpsRunsPanel({
    canOperate: true,
    pollRunningMs: 2000,
    apiFn: async () => ({
      enabled: true,
      state: "running",
      active_run: {
        run_id: "audio-focus",
        phase: "running",
        cancel_requested: false,
        progress: {current_position: 0, total_candidates: 1, current_candidate_id: candA.candidate_id, current_stage: "asr", completed_trials: trial++, planned_trials: 3},
        candidates: [candA],
      },
      latest: null,
      history: [],
    }),
  });
  await focusRuns.load();
  const stopBtn = button(focusRuns.node, "比較を中止");
  assert.ok(stopBtn);
  stopBtn.focus();
  await runTimers();
  assert.match(content(focusRuns.node), /試行 2 \/ 3回完了/);
  assert.equal(document.activeElement.textContent, "比較を中止", "ポーリング更新後も中止ボタンのフォーカスを維持する");

  // 画面外のフォーカスは奪わない。
  const outside = new Element("button");
  outside.textContent = "別の場所";
  outside.focus();
  await runTimers();
  assert.equal(document.activeElement, outside, "パネル外にあるフォーカスを奪わない");

  focusRuns.dispose();
  integrated.dispose();
}

module.exports = [
  collected("VA17: 未ロード正常・設定済みと稼働中の分離・録音と文字起こしの分離・24h/7d実績", checkStatusIdleNormalAndSeparation),
  collected("VA17: 7状態ごとの次操作案内と観測不足（予測なし・前回値流用なし）", checkStatusAllStatesAndUnmeasuredNoCarryOver),
  collected("VA17: 長文・XSS文字列・絶対パス非表示の安全描画", checkStatusLongTextXssAndNoSensitiveLeak),
  collected("VA20: 再検査・計画確認・開始・実行中・離脱復帰・結果表（重大誤帰属先頭・同条件差・30分換算区別・自動適用なし）", checkRunsFullFlowResumeAndResultTable),
  collected("VA20: 空・全件除外・1候補失敗・閲覧専用の制限", checkRunsEmptyAllExcludedOneFailedAndReadOnly),
  collected("VA22: ASR/話者分離独立選択・分離なし明示・互換時刻補正自動選択・予約取消・期限切れ・復帰不可と手入力継続", checkSwitchIndependentSelectAlignerAndLifecycle),
  collected("構成切替は比較が無効でも候補と承認状態を読む", checkSwitchReadsCandidatesWithoutBenchmark),
  collected("構成切替は候補の取得失敗と 0 件を区別し古い候補を残さない", checkSwitchKeepsCandidateFailuresApartFromNone),
  collected("構成切替は再読込みの待ち時間も表示中の候補を残す", checkSwitchKeepsShownCandidatesWhileReloading),
  collected("VA22: 初期OFF・実体不一致・権限なし（観察専用）", checkSwitchBlockedStatesAndReadOnly),
  collected("VA17/20/22統合: 取付け後の初回読取りと明示更新は各1回", checkIntegratedInitialRead),
  collected("VA17/20/22統合: 比較→切替遷移とポーリング・選択変更でのフォーカス維持", checkIntegratedPanelJumpAndFocusRetention),
];
