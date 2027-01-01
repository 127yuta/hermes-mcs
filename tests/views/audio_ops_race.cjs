"use strict";
// VA17 / VA20 / VA22 競合・レース単体テスト（Node 単体実行）。
// 検証対象:
// 1. 応答逆転（古い遅い GET 応答が新しい応答を上書きせず、先行 AbortSignal が中断される）
// 2. 別事業所応答の破棄（officeId 変更後に旧事業所の遅延応答を破棄）
// 3. 権限変更（操作可能→閲覧専用へ変化した後に実行・確定をブロックし閲覧専用表示へ戻す）
// 4. ネットワーク切断と復旧（切断エラー・処理中切断の継続案内・再取得での復旧）
// 5. 非表示停止（document.hidden=true / isVisible=false でタイマー停止・追加 GET なし）
// 6. 再表示再取得（visibilitychange 復帰で即座に再取得。VA22 もサーバー構成を再取得）
// 7. 画面離脱（dispose / AbortSignal で停止し、cancel API を一切送らない）
// 8. 中止連打（cancel ボタン連打でも POST は 1 回のみ）
// 9. 終了後遅延進捗の破棄（finished 確認後に届いた同一 run_id の遅延 running 進捗を破棄）
// 10. 二重開始防止（start / reserve 連打でも POST は 1 回のみ）

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function createFakeDomHarness() {
  const docListeners = new Map();
  const timers = new Map();
  let nextTimerId = 1;

  class FakeElement {
    constructor(tag) {
      this.tagName = tag;
      this.className = "";
      this.textContent = "";
      this.children = [];
      this.parentNode = null;
      this.hidden = false;
      this.disabled = false;
      this.checked = false;
      this.value = "";
      this.open = false;
      this.dataset = {};
      this.attrs = {};
      this.isConnected = true;
      this.tabIndex = 0;
      this.listeners = {};
    }
    append(...nodes) {
      for (let node of nodes) {
        if (node == null) continue;
        if (typeof node === "string") {
          const t = new FakeElement("#text");
          t.textContent = node;
          node = t;
        }
        node.parentNode = this;
        this.children.push(node);
      }
    }
    replaceChildren(...nodes) {
      this.children = [];
      this.append(...nodes);
    }
    setAttribute(name, value) {
      this.attrs[name] = String(value);
      this[name] = value;
      if (name.startsWith("data-")) {
        const key = name.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
        this.dataset[key] = String(value);
      }
    }
    getAttribute(name) {
      return Object.prototype.hasOwnProperty.call(this.attrs, name) ? this.attrs[name] : (this[name] ?? null);
    }
    removeAttribute(name) {
      delete this.attrs[name];
      delete this[name];
    }
    contains(target) {
      for (let n = target; n; n = n.parentNode) if (n === this) return true;
      return false;
    }
    focus() {
      doc.activeElement = this;
    }
    addEventListener(type, fn) {
      (this.listeners[type] ||= []).push(fn);
    }
    removeEventListener(type, fn) {
      if (this.listeners[type]) this.listeners[type] = this.listeners[type].filter(x => x !== fn);
    }
    click() {
      if (this.disabled) return;
      this.onclick?.({preventDefault() {}});
    }
    querySelector(sel) {
      return this.querySelectorAll(sel)[0] || null;
    }
    querySelectorAll(sel) {
      const out = [];
      const match = node => {
        if (sel.startsWith(".")) return node.className.split(/\s+/).includes(sel.slice(1));
        if (sel.startsWith("[")) {
          const m = sel.match(/^\[([^=\]]+)(?:="([^"]*)")?\]$/);
          if (!m) return false;
          const v = node.getAttribute(m[1]);
          return m[2] == null ? v != null : v === m[2];
        }
        return node.tagName.toLowerCase() === sel.toLowerCase();
      };
      const walk = node => {
        for (const ch of node.children) {
          if (match(ch)) out.push(ch);
          walk(ch);
        }
      };
      walk(this);
      return out;
    }
    set innerHTML(_v) {
      throw new Error("innerHTML is forbidden");
    }
  }

  const doc = {
    hidden: false,
    body: new FakeElement("body"),
    activeElement: null,
    createElement: tag => new FakeElement(tag),
    createElementNS: (_ns, tag) => new FakeElement(tag),
    addEventListener(type, fn) {
      if (!docListeners.has(type)) docListeners.set(type, new Set());
      docListeners.get(type).add(fn);
    },
    removeEventListener(type, fn) {
      docListeners.get(type)?.delete(fn);
    },
    emit(type) {
      for (const fn of [...(docListeners.get(type) || [])]) fn({type});
    },
    listenerCount(type) {
      return (docListeners.get(type) || new Set()).size;
    },
  };

  function setTimer(fn, ms) {
    const id = nextTimerId++;
    timers.set(id, {fn, ms});
    return id;
  }
  function clearTimer(id) {
    timers.delete(id);
  }
  async function flushTimers() {
    const entries = [...timers.entries()];
    timers.clear();
    for (const [, {fn}] of entries) fn();
    await settle();
  }

  function content(node) {
    if (!node) return "";
    return [node.textContent || "", ...(node.children || []).map(content)].join("\n");
  }
  function findAll(node, pred, out = []) {
    if (!node) return out;
    if (pred(node)) out.push(node);
    for (const ch of node.children || []) findAll(ch, pred, out);
    return out;
  }
  function findButton(node, label) {
    return findAll(node, n => n.tagName === "button" && n.textContent === label)[0] || null;
  }

  const context = {
    document: doc,
    AbortController,
    setTimeout: setTimer,
    clearTimeout: clearTimer,
    Date, Math, Number, Object, Array, Set, Map, String, Boolean, Promise, Error, JSON, RegExp,
    globalThis: null,
    postTime: ts => `T:${Math.floor(ts)}`,
    ageText: s => `${Math.floor(s / 60)}分前`,
    acquisitionLabel: () => "未取得",
    api: async () => {throw new Error("unexpected default api");},
    csrfPost: async () => {throw new Error("unexpected default csrfPost");},
  };
  context.globalThis = context;
  vm.createContext(context);

  const viewsDir = path.join(__dirname, "../../mcs/views/local_chat");
  const uiKit = fs.readFileSync(path.join(viewsDir, "ui_kit.js"), "utf8");
  const appRuntime = fs.readFileSync(path.join(viewsDir, "app_runtime.js"), "utf8");
  const audioOps = fs.readFileSync(path.join(viewsDir, "audio_ops.js"), "utf8");

  // ui_kit.js から必要な純粋 DOM・ランタイム関数だけを切り出して読み込む。
  const extractFn = (src, name) => {
    const sig = `function ${name}(`;
    const start = src.indexOf(sig);
    assert.ok(start >= 0, `${name} not found`);
    let pDepth = 0, i = src.indexOf("(", start);
    for (; i < src.length; i++) {
      if (src[i] === "(") pDepth++;
      else if (src[i] === ")") {
        pDepth--;
        if (pDepth === 0) break;
      }
    }
    let depth = 0;
    i = src.indexOf("{", i);
    for (; i < src.length; i++) {
      if (src[i] === "{") depth++;
      else if (src[i] === "}") {
        depth--;
        if (depth === 0) return src.slice(start, i + 1);
      }
    }
    throw new Error(`unclosed ${name}`);
  };

  vm.runInContext("const BLOCKED_EL_PROPS = new Set(['innerhtml','outerhtml','srcdoc','insertadjacenthtml','onload','onerror']); let helpSequence = 0; let panelSequence = 0;", context);
  for (const name of [
    "el", "icon", "actionHelp", "sectionRuntime", "panelReads", "holdFocus", "chip",
    "card", "rowTable", "plainRow", "kv", "tabs", "tabbedPanels", "bindReadButton", "holdReadPlace", "readProblem",
  ]) {
    vm.runInContext(extractFn(uiKit, name), context);
  }
  vm.runInContext(extractFn(appRuntime, "combineSignals"), context);
  vm.runInContext(audioOps, context);

  return {
    context,
    doc,
    timers,
    flushTimers,
    content,
    findAll,
    findButton,
  };
}

const tick = () => new Promise(resolve => setImmediate(resolve));
async function settle() {
  for (let i = 0; i < 15; i++) await tick();
}

function sampleStatus(overrides = {}) {
  return {
    at: 1800000000,
    settings_version: 1,
    settings_digest: "a".repeat(64),
    flags: {
      recording_enabled: true,
      transcription_enabled: true,
      diarization_enabled: false,
      benchmark_enabled: true,
      switch_enabled: true,
    },
    selected_config: {
      state: "configured",
      candidate_id: "a-" + "1".repeat(20),
      config_digest: "1".repeat(64),
      diarizer_mode: "none",
      display_name: "合成モデルA",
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
    timestamps: {last_response_at: 1799999000, last_success_at: 1799998000},
    health: {
      installation_state: "installed",
      observation_state: "fresh",
      deferred_reason: null,
      next_action_code: "none",
      recovery_required: false,
      restored_hold: false,
      resources: {state: "measured", pressure: 1, headroom_bytes: 8 * 1073741824, swap_bytes: 0, age_seconds: 5},
    },
    switch: {status: "idle", version: 2, operation_id: null, reserved_expires_at: null, recovery_required: false},
    aggregates: {
      "24h": {
        window_seconds: 86400, observation_state: "measured", truncated: false,
        recordings: {total: 3, succeeded: 3, silent: 0, with_gap: 0, diarization_failed: 0, failed: 0, cancelled: 0, in_progress: 0},
        attempts: {total_attempts: 3, retries: 0, deferrals: 0, failures: 0, cancellations: 0},
      },
      "7d": {
        window_seconds: 604800, observation_state: "measured", truncated: false,
        recordings: {total: 12, succeeded: 11, silent: 1, with_gap: 0, diarization_failed: 0, failed: 0, cancelled: 0, in_progress: 0},
        attempts: {total_attempts: 13, retries: 1, deferrals: 0, failures: 0, cancellations: 0},
      },
    },
    ...overrides,
  };
}

function sampleCandidate(idChar, extra = {}) {
  return {
    candidate_id: `a-${idChar.repeat(20)}`,
    config_digest: idChar.repeat(64),
    display_name: `合成候補-${idChar.toUpperCase()}`,
    generation_id: `gen-${idChar}`,
    asr: {method: "synthetic_asr", runtime_version: "1.0", quantization: "fp16"},
    aligner: {method: "synthetic_aligner", runtime_version: "1.2", dictionary: "dict-v1"},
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

async function testOutOfOrderAndOfficeMismatch() {
  const h = createFakeDomHarness();
  const pending = [];
  let currentOffice = "office-alpha";
  const panel = h.context.audioOpsStatusPanel({
    officeId: () => currentOffice,
    apiFn: (_path, _params, opts) => new Promise((resolve, reject) => {
      pending.push({resolve, reject, signal: opts.signal});
    }),
  });

  // 1) 応答逆転: 1回目の遅い要求が、2回目の新しい要求の後に到着しても上書きしない。
  const p1 = panel.load();
  const p2 = panel.load();
  assert.equal(pending.length, 2);
  assert.equal(pending[0].signal.aborted, true, "先行 GET は即 abort される");
  assert.equal(pending[1].signal.aborted, false, "最新 GET は有効のまま");

  pending[1].resolve(sampleStatus({
    selected_config: {...sampleStatus().selected_config, display_name: "最新構成-NEW"},
    office_fingerprint: "office-alpha",
  }));
  await p2;
  assert.match(h.content(panel.node), /最新構成-NEW/);

  pending[0].resolve(sampleStatus({
    selected_config: {...sampleStatus().selected_config, display_name: "古い構成-OLD"},
    office_fingerprint: "office-alpha",
  }));
  await p1;
  assert.match(h.content(panel.node), /最新構成-NEW/);
  assert.doesNotMatch(h.content(panel.node), /古い構成-OLD/, "古い応答が最新表示を上書きしてはならない");

  // 2) 別事業所応答の破棄: リクエスト中に事業所が切り替わった応答を破棄する。
  const p3 = panel.load();
  currentOffice = "office-beta";
  pending[2].resolve(sampleStatus({
    selected_config: {...sampleStatus().selected_config, display_name: "旧事業所の構成"},
    office_fingerprint: "office-alpha",
  }));
  await p3;
  assert.doesNotMatch(h.content(panel.node), /旧事業所の構成/, "別事業所へ切り替わった後の旧応答は破棄される");

  panel.dispose();
}

async function testVisibilityPauseAndResumeRefetch() {
  const h = createFakeDomHarness();
  let getCount = 0;
  let cancelCount = 0;
  let visible = true;
  const panel = h.context.audioOpsStatusPanel({
    isVisible: () => visible,
    pollRunningMs: 2500,
    apiFn: async (_path, body, opts) => {
      if (opts?.method === "POST" && body?.action === "cancel") cancelCount++;
      getCount++;
      return sampleStatus({
        loaded_entity: {state: "running", candidate_id: "a-" + "1".repeat(20), config_digest: "1".repeat(64), diarizer_mode: "none", matches_selected: true},
        current_stage: "asr",
        queue: {waiting_count: 1, running_count: 1, recording_count: 0, waiting_audio_seconds: 120, oldest_waiting_age_seconds: 90},
      });
    },
  });

  await panel.load();
  assert.equal(getCount, 1);
  assert.equal(h.timers.size, 1, "running 中のみポーリングタイマーが張られる");

  // 非表示で即停止（タイマーもクリアされ追加通信しない）。
  h.doc.hidden = true;
  h.doc.emit("visibilitychange");
  assert.equal(h.timers.size, 0, "document.hidden=true でポーリング即停止");
  await h.flushTimers();
  assert.equal(getCount, 1, "非表示中は追加 GET が発生しない");

  // 再表示時に即再取得される。
  h.doc.hidden = false;
  h.doc.emit("visibilitychange");
  await settle();
  assert.equal(getCount, 2, "再表示で即座に1回再取得");
  assert.equal(h.timers.size, 1, "running 継続中なので次ポーリングが張られる");

  // 画面離脱（dispose）で全タイマー・リスナー解放。cancel API は呼ばない。
  panel.dispose();
  assert.equal(h.timers.size, 0, "dispose でタイマー即停止");
  assert.equal(h.doc.listenerCount("visibilitychange"), 0, "visibilitychange リスナー解放");
  h.doc.hidden = true;
  h.doc.emit("visibilitychange");
  h.doc.hidden = false;
  h.doc.emit("visibilitychange");
  await settle();
  assert.equal(getCount, 2, "離脱後は再表示しても通信しない");
  assert.equal(cancelCount, 0, "画面を閉じても処理は止めない");

  // 待機正常（idle）では自動ポーリングを張らないことも検証。
  let idleGets = 0;
  const idlePanel = h.context.audioOpsStatusPanel({
    apiFn: async () => {idleGets++; return sampleStatus();},
  });
  await idlePanel.load();
  assert.equal(idleGets, 1);
  assert.equal(h.timers.size, 0, "正常待機中は自動ポーリングしない");
  idlePanel.dispose();
}

async function testDisconnectAndRecovery() {
  const h = createFakeDomHarness();
  let mode = "offline";
  const panel = h.context.audioOpsStatusPanel({
    apiFn: async () => {
      if (mode === "offline") throw new Error("network down");
      return sampleStatus();
    },
  });

  await panel.load();
  assert.match(h.content(panel.node), /稼働状況を取得できませんでした/);
  const retry = h.findButton(panel.node, "もう一度読み込む");
  assert.ok(retry, "切断時に再読み込み導線がある");

  mode = "online";
  retry.click();
  await settle();
  assert.match(h.content(panel.node), /正常待機/);
  panel.dispose();
}

async function testPermissionRevocationDuringFlight() {
  const h = createFakeDomHarness();
  let allowed = true;
  let postResolve;
  const posts = [];

  const runsPanel = h.context.audioOpsRunsPanel({
    canOperate: () => allowed,
    apiFn: async (route, body, opts) => {
      if (opts?.method === "POST") {
        posts.push([route, body]);
        return new Promise(resolve => {postResolve = resolve;});
      }
      return {
        enabled: true,
        state: "idle",
        active_run: null,
        latest: null,
        history: [],
      };
    },
  });

  await runsPanel.load();
  const inspectBtn = h.findButton(runsPanel.node, "登録候補を再検査");
  assert.ok(inspectBtn);

  // inspect 実行中に権限が剥奪された場合、応答が戻っても操作 UI を開かず閲覧専用へ落とす。
  inspectBtn.click();
  await settle();
  assert.equal(posts.length, 1);
  allowed = false;
  postResolve({
    ok: true,
    registry: {candidates: [sampleCandidate("a")]},
    active_config: null,
  });
  await settle();
  assert.match(h.content(runsPanel.node), /閲覧専用/);
  assert.equal(h.findButton(runsPanel.node, "比較計画を確認"), null, "権限剥奪後は計画操作ボタンを出さない");

  // 切替パネルでも権限変更後に POST が飛ばないこと。
  let swAllowed = true;
  const swPosts = [];
  const swPanel = h.context.audioOpsSwitchPanel({
    canOperate: () => swAllowed,
    apiFn: async (route, body, opts) => {
      if (opts?.method === "POST") {
        swPosts.push([route, body]);
        return {ok: true, operation_id: "sw-" + "1".repeat(20), plan_digest: "2".repeat(64), expected_version: 2};
      }
      return {
        ...sampleStatus(),
        candidates: [sampleCandidate("a"), sampleCandidate("b")],
      };
    },
  });
  await swPanel.load();
  const planBtn = h.findButton(swPanel.node, "切替計画を確認");
  assert.ok(planBtn && !planBtn.disabled);
  swAllowed = false;
  planBtn.click();
  await settle();
  assert.equal(swPosts.length, 0, "権限剥奪後は切替計画 POST を送らない");
  assert.match(h.content(swPanel.node), /閲覧専用/);

  runsPanel.dispose();
  swPanel.dispose();
}

async function testCancelSpamAndLateProgressAfterFinish() {
  const h = createFakeDomHarness();
  const getQueue = [];
  const cancelPosts = [];
  let cancelResolve;

  const runningPayload = (trialsDone = 1, cancelling = false) => ({
    enabled: true,
    state: cancelling ? "cancelling" : "running",
    active_run: {
      run_id: "audio-100-abc",
      phase: "running",
      cancel_requested: cancelling,
      recovery_verified: false,
      progress: {
        current_position: 0,
        total_candidates: 2,
        current_candidate_id: "a-" + "1".repeat(20),
        current_stage: "asr",
        completed_trials: trialsDone,
        planned_trials: 4,
      },
      candidates: [sampleCandidate("1")],
    },
    latest: null,
    history: [],
  });

  const finishedPayload = () => ({
    enabled: true,
    state: "idle",
    active_run: null,
    latest: {
      run: {
        run_id: "audio-100-abc",
        phase: "finished",
        outcome: "cancelled",
        recovery_verified: true,
        finished_at: 1800000100,
      },
      summary: {
        run_id: "audio-100-abc",
        recorded_at: 1800000100,
        candidates: [{
          candidate_id: "a-" + "1".repeat(20),
          display_name: "合成候補-1",
          mode: "end_to_end",
          stage_group: "asr_swap",
          status: "cancelled",
          warm_completed_count: 1,
          warm_planned_count: 3,
          warm_elapsed_median: null,
          warm_real_rtf_median: null,
          representative_score: null,
        }],
      },
    },
    history: [{run_id: "audio-100-abc", phase: "finished", outcome: "cancelled", candidate_count: 1}],
  });

  const panel = h.context.audioOpsRunsPanel({
    canOperate: true,
    pollRunningMs: 2000,
    apiFn: (route, body, opts) => {
      if (opts?.method === "POST") {
        assert.equal(body.action, "cancel");
        cancelPosts.push(body);
        return new Promise(resolve => {cancelResolve = resolve;});
      }
      return new Promise(resolve => {getQueue.push(resolve);});
    },
  });

  const init = panel.load();
  getQueue.shift()(runningPayload(1, false));
  await init;
  assert.match(h.content(panel.node), /試行 1 \/ 4回完了/);

  // 中止連打: ボタンを連続押下しても cancel POST は 1 回だけ。
  const cancelBtn = h.findButton(panel.node, "比較を中止");
  assert.ok(cancelBtn);
  cancelBtn.click();
  cancelBtn.click();
  cancelBtn.click();
  await settle();
  assert.equal(cancelPosts.length, 1, "中止連打でも POST は 1 回だけ");
  assert.equal(cancelBtn.disabled, true, "中止送信中はボタン無効");

  // 中止応答が返り、直後の再取得で finished に到達する。
  cancelResolve({ok: true, cancel_state: "release_verified"});
  await settle();
  assert.equal(getQueue.length, 1);
  getQueue.shift()(finishedPayload());
  await settle();
  assert.match(h.content(panel.node), /中止完了/);
  assert.equal(h.timers.size, 0, "終了後は自動ポーリングを止める");

  // 終了後に同じ run_id の遅延 running 進捗がサーバーから返っても破棄し、終了画面を上書きしない。
  const late = panel.load();
  getQueue.shift()(runningPayload(2, false));
  await late;
  assert.match(h.content(panel.node), /中止完了/, "終了後遅延進捗で完了状態を上書きしない");
  assert.doesNotMatch(h.content(panel.node), /試行 2 \/ 4回完了/, "終了した run の古い進捗は破棄される");

  panel.dispose();
}

async function testDoubleStartAndDoubleReservePrevention() {
  const h = createFakeDomHarness();
  const startPosts = [];
  let startResolve;
  const candA = sampleCandidate("a");

  const runsPanel = h.context.audioOpsRunsPanel({
    canOperate: true,
    apiFn: async (_route, body, opts) => {
      if (opts?.method === "POST") {
        if (body.action === "inspect") {
          return {ok: true, registry: {candidates: [candA]}, active_config: null};
        }
        if (body.action === "plan") {
          return {
            ok: true,
            run_id: "audio-200-xyz",
            plan_digest: "9".repeat(64),
            selected_candidates: [candA],
            excluded_candidates: [],
            required_bytes: 512 * 1048576,
            free_bytes: 10 * 1073741824,
            space_sufficient: true,
            business_impact: {defers_heavy_audio_jobs: true},
            fixed_corpus: {available: true},
          };
        }
        if (body.action === "start") {
          startPosts.push(body);
          return new Promise(resolve => {startResolve = resolve;});
        }
      }
      return {enabled: true, state: "idle", active_run: null, latest: null, history: []};
    },
  });

  await runsPanel.load();
  h.findButton(runsPanel.node, "登録候補を再検査").click();
  await settle();
  const cb = h.findAll(runsPanel.node, n => n.tagName === "input" && n.type === "checkbox")[0];
  cb.checked = true;
  cb.onchange();
  h.findButton(runsPanel.node, "比較計画を確認").click();
  await settle();

  const startBtn = h.findButton(runsPanel.node, "この計画で比較を開始");
  assert.ok(startBtn);
  startBtn.click();
  startBtn.click();
  startBtn.click();
  await settle();
  assert.equal(startPosts.length, 1, "比較開始の連打でも start POST は 1 回だけ");
  assert.equal(startBtn.disabled, true);
  startResolve({ok: true, accepted: true, run_id: "audio-200-xyz"});
  await settle();
  runsPanel.dispose();

  // 切替予約の連打防止＋再表示時のサーバー構成再取得。
  const reservePosts = [];
  let reserveResolve;
  let swGets = 0;
  const swPanel = h.context.audioOpsSwitchPanel({
    canOperate: true,
    apiFn: async (_route, body, opts) => {
      if (opts?.method === "POST") {
        if (body.action === "plan") {
          return {
            ok: true,
            operation_id: "sw-" + "a".repeat(20),
            plan_digest: "b".repeat(64),
            expected_version: 2,
            first_activation: false,
          };
        }
        if (body.action === "reserve") {
          reservePosts.push(body);
          return new Promise(resolve => {reserveResolve = resolve;});
        }
      }
      swGets++;
      return {
        ...sampleStatus(),
        candidates: [
          sampleCandidate("1", {asr: {method: "synthetic_asr", runtime_version: "1.0", quantization: "fp16"}}),
          sampleCandidate("2", {asr: {method: "synthetic_asr", runtime_version: "1.0", quantization: "8bit"}}),
        ],
      };
    },
  });

  await swPanel.load();
  assert.equal(swGets, 1);
  // 現行(1)と異なる候補(2)を選ぶ
  const asrSel = h.findAll(swPanel.node, n => n.tagName === "select")[0];
  asrSel.value = asrSel.children[1].value;
  asrSel.onchange();
  h.findButton(swPanel.node, "切替計画を確認").click();
  await settle();
  const reserveBtn = h.findButton(swPanel.node, "切替を予約");
  assert.ok(reserveBtn);
  reserveBtn.click();
  reserveBtn.click();
  await settle();
  assert.equal(reservePosts.length, 1, "切替予約の連打でも reserve POST は 1 回だけ");
  reserveResolve({ok: true, status: "reserved", version: 3});
  await settle();

  // 非表示→再表示でサーバー構成を再取得する。
  const beforeReveal = swGets;
  h.doc.hidden = true;
  h.doc.emit("visibilitychange");
  h.doc.hidden = false;
  h.doc.emit("visibilitychange");
  await settle();
  assert.equal(swGets, beforeReveal + 1, "VA22 は再表示時にサーバー構成を再取得する");

  swPanel.dispose();
}

// 再検査の応答を待つ間に画面を読み直しても、終われば再検査のボタンを押せる。
async function testRereadDuringInspectLeavesNoDisabledButton() {
  const h = createFakeDomHarness();
  let release;
  const panel = h.context.audioOpsRunsPanel({
    canOperate: true,
    apiFn: (_path, _body, opts) => opts?.method === "POST"
      ? new Promise(resolve => {release = () => resolve({registry: {candidates: []}});})
      : Promise.resolve({enabled: true, state: "idle", active_run: null, latest: null, history: []}),
  });
  await panel.load();
  const inspect = () => h.findButton(panel.node, "登録候補を再検査");
  inspect().click();
  await panel.load();
  assert.equal(inspect().disabled, true, "処理中は押せない");
  release();
  await settle();
  assert.equal(inspect().disabled, false, "終わったら押せる");
  panel.dispose();
}

async function main() {
  await testOutOfOrderAndOfficeMismatch();
  await testVisibilityPauseAndResumeRefetch();
  await testDisconnectAndRecovery();
  await testPermissionRevocationDuringFlight();
  await testCancelSpamAndLateProgressAfterFinish();
  await testDoubleStartAndDoubleReservePrevention();
  await testRereadDuringInspectLeavesNoDisabledButton();
  console.log("audio_ops_race: all race & lifecycle checks passed");
}

process.exitCode = 1;
main().then(
  () => {process.exitCode = 0;},
  err => {console.error(err);},
);
