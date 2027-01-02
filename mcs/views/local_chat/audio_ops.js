"use strict";
// 訪問録音の運用監視（VA17）・固定合成モデル比較（VA20）・承認済み構成切替（VA22）。
// 依存は ui_kit.js と app_runtime.js の既存基盤のみ（単方向依存）。
// 患者情報・職員ID・音声ID・本文・絶対パス・候補名のハードコードを一切持たない。

const _audioOpsModule = (() => {
  const DEFAULT_STATUS_POLL_MS = 4000;
  const DEFAULT_RUNS_POLL_MS = 3000;
  const DEFAULT_SWITCH_POLL_MS = 5000;
  const MIN_WARM_REPEATS_RECOMMENDED = 3;

  const UNSAFE_TEXT_RE = /(?:https?|ftp|ssh|file):\/\/|\b(?:hf_|sk-)[A-Za-z0-9_-]{4,}|Bearer\s+\S+|(?:^|[\s(])(?:\/[A-Za-z0-9._-]+){2,}|[A-Za-z]:\\|\b(?:token|secret|api_key|password)\s*[:=]/i;
  const CONTROL_CHAR_RE = /[\u0000-\u001f\u007f]/g;
  const SHA256_RE = /^[0-9a-f]{64}$/;

  // 既知エラーコード・保留コード・次アクションコードの日本語文言（プロトコルコードのみ）。
  const DEFER_TEXT = {
    audio_deferred_memory: "空きメモリに余裕が戻るまで音声処理を保留しています。",
    audio_deferred_swap: "スワップ使用量の増加が落ち着くまで音声処理を保留しています。",
    audio_deferred_update: "プログラムの更新・再起動が終わるまで音声処理を保留しています。",
    audio_deferred_llm_busy: "ローカルAIの処理が終わるまで音声処理を保留しています。",
    audio_deferred_ocr: "添付ファイルの読み取りが終わるまで音声処理を保留しています。",
    audio_deferred_unverifiable: "ホストの資源・競合状態を確認できないため音声処理を保留しています。",
    audio_deferred_recovery: "復旧が必要な記録が残っているため音声処理を保留しています。",
    audio_deferred_busy: "別の音声処理が終わるまで新しい音声処理を保留しています。",
    audio_release_pending: "前の音声処理の資源解放を待っています。",
    audio_restored_hold: "復元後の安全確認が完了するまで音声処理を保留しています。",
  };

  const NEXT_ACTION_TEXT = {
    release_restored_hold: "導入先の Mac で復元後の安全確認を行い、復元保留を解除してください。",
    run_switch_restore: "構成切替画面から元の承認済み構成へ復帰するか、原因を確認してください。",
    reconcile_benchmark_run: "候補比較画面で中断された比較の復旧状態を確認してください。",
    install_audio_model: "導入先の Mac で音声認識モデルを配置してください。",
    repair_audio_registry: "導入先の Mac で音声構成台帳（registry.json）と実体ファイルを修復してください。",
    wait_memory_headroom: "空きメモリが戻るのを待ってください。重い作業が重なっていれば完了後に再開します。",
    wait_swap_settled: "スワップ使用量が落ち着くのを待ってください。",
    wait_update_settled: "プログラムの更新・再起動が終わるまで待ってください。",
    wait_llm_capacity: "ローカルAIの処理が終わると自動で再開します。",
    wait_ocr_finished: "添付ファイルの読み取りが終わると自動で再開します。",
    verify_host_state: "導入先の Mac でホストのメモリ・ロック状態を確認し、時間をおいて更新してください。",
    complete_llm_recovery: "ローカルAIの復旧を完了してから再確認してください。",
    wait_audio_lock_released: "実行中の音声処理が終わるまで待ってください。",
    wait_audio_release: "前の工程の資源解放が終わるまで待ってください。",
    refresh_host_observation: "資源の観測値が古くなっています。「更新」を押して最新状態を確認してください。",
  };

  const ERROR_TEXT = {
    ...DEFER_TEXT,
    admin_required: "この操作は管理者のみ実行できます。",
    session_required: "職員としてログインし直してから操作してください。",
    session_invalid: "ログイン状態または権限が変わりました。画面を開き直してください。",
    update_only_forbidden: "更新専用アカウントからは操作できません。",
    csrf_invalid: "画面の接続情報が変わりました。画面を更新してからやり直してください。",
    screen_changed: "画面の接続情報が変わりました。状態を取り直してください。",
    office_mismatch: "事業所の切替または参照先の不一致を検出しました。画面を開き直してください。",
    demo_forbidden: "体験版では音声運用機能を利用できません。",
    read_only: "閲覧専用モードでは操作できません。",
    scope_restricted: "全患者を対象とする管理画面からのみ操作できます。",
    benchmark_disabled: "候補比較は現在無効です。事業所の設定で候補比較を有効にしてください。",
    switch_disabled: "構成切替は現在無効です。事業所の設定で構成切替を有効にしてください。",
    synthetic_corpus_required: "固定の合成評価台本が見つかりません。導入先の Mac で配置を確認してください。",
    registry_corrupt: "音声構成台帳を読み取れません。導入先の Mac で台帳の整合性を確認してください。",
    candidate_not_found: "選択した候補が台帳に見つかりません。再検査してください。",
    candidate_unavailable: "選択した候補は現在利用できません。除外理由を確認してください。",
    candidate_artifact_mismatch: "候補の実体ファイルが登録情報と一致しません。導入先の Mac で実体を確認してください。",
    candidate_entity_mismatch: "候補の実行実体が一致しません。導入先の Mac で実体を確認してください。",
    not_available: "実行できる候補がありません。台帳の配置と互換性を確認してください。",
    stale_plan: "計画作成後に構成または状態が変わりました。計画を作り直してください。",
    settings_changed: "計画作成後に事業所設定が変わりました。計画を作り直してください。",
    run_busy: "別の比較実行または切替操作が進行中です。終わってからやり直してください。",
    disk_full: "空き容量が不足しています。導入先の Mac で空き容量を確保してからやり直してください。",
    audio_cancelled: "この比較実行はすでに中止が要求されています。",
    stale: "この操作はすでに完了または失効しています。最新状態を確認してください。",
    not_found: "対象の実行または操作が見つかりません。最新状態を確認してください。",
    version_conflict: "別の操作によって状態が更新されました。最新状態を読み込んでやり直してください。",
    switch_already_reserved: "すでに別の切替予約があります。予約を取り消すか完了を待ってください。",
    active_pointer_invalid: "現行構成の参照情報が破損しています。導入先の Mac で確認してください。",
    target_not_approved: "選択した構成は未承認です。導入先の Mac で手動評価と人承認（--confirm-human と理由の記録）を完了させてください。",
    unapproved_combination: "選択した ASR と話者分離の組合せは承認済みの組と一致しません。承認済みの組合せを選ぶか、手動承認を完了してください。",
    approval_expired: "選択した構成の承認期限が切れています。導入先の Mac で再評価と人承認を完了させてください。",
    switch_state_unreadable: "切替状態ファイルを読み取れません。導入先の Mac で確認してください。",
    nothing_to_restore: "復帰できる前の構成が記録されていません。",
    restore_previous_missing: "元の構成の記録が見つからないため復帰できません。導入先の Mac で確認してください。訪問記録の手入力はそのまま継続できます。",
    active_reference_mismatch: "記録にない構成へ切り替わっているため自動復帰できません。導入先の Mac で確認してください。訪問記録の手入力はそのまま継続できます。",
    previous_config_invalid: "元の構成が失効または破損しているため復帰できません。導入先の Mac で確認してください。訪問記録の手入力はそのまま継続できます。",
    switch_commit_failed: "構成の切替確定に失敗しました。現行状態と導入先の Mac を確認してください。",
    active_verification_failed: "切替後の構成検証に失敗しました。元の構成への復帰または導入先 Mac での確認が必要です。",
    audio_stage_failed: "音声処理の検証または実行工程に失敗しました。状態を確認してください。",
    storage_unavailable: "保存データを読み書きできません。少し待ってから再確認してください。",
    access_log_unavailable: "閲覧・操作記録を保存できないため処理を中止しました。",
    bad_request: "入力内容を確認できませんでした。画面を更新してやり直してください。",
    invalid_fields: "指定された項目が正しくありません。入力内容を確認してください。",
    forbidden: "この操作を実行する権限がありません。",
  };

  const STAGE_LABEL = {
    uninstalled: "未導入",
    idle: "待機中（処理なし）",
    deferred: "資源待ち（保留中）",
    v1_running: "文字起こし実行中（v1）",
    asr: "音声認識（ASR）",
    align: "時刻補正",
    diarize: "話者分離",
    merge: "発言統合",
    score: "品質集計",
    queued: "処理待ち",
    running: "処理中",
  };

  const RUN_PHASE_LABEL = {
    planned: "計画済み（開始前）",
    synthesizing: "合成音声を準備中",
    baseline_asr: "基準 ASR を測定中",
    running: "候補を逐次測定中",
    recovering: "資源解放・復帰確認中",
    publishing: "結果を集計・保存中",
    finished: "完了",
  };

  const RUN_OUTCOME_LABEL = {
    completed: "完了",
    partial_failed: "一部候補で失敗",
    failed: "失敗",
    cancelled: "中止完了",
    deferred: "資源不足のため保留終了",
    aborted: "中断",
    interrupted: "途中で中断",
    summary_write_failed: "結果保存に失敗",
    unexecuted: "未実行",
  };

  const CANDIDATE_STATUS_LABEL = {
    available: "利用可能",
    unavailable: "除外",
    pending: "待機中",
    running: "測定中",
    completed: "測定完了",
    failed: "失敗",
    excluded: "除外",
    cancelled: "中止",
    deferred: "保留",
    aborted: "中断",
    interrupted: "途中中断",
  };

  const SWITCH_STATUS_LABEL = {
    idle: "待機中（予約なし）",
    planned: "切替計画を確認中",
    reserved: "切替予約中（処理完了待ち）",
    committing: "切替を確定中",
    committed: "切替完了",
    cancelled: "予約取消済み",
    expired: "予約期限切れ（現行維持）",
    restored: "元の構成へ復帰完了",
    failed: "切替失敗（現行維持）",
    recovery_required: "要復旧",
    corrupt: "状態ファイル異常（要復旧）",
  };

  const MODE_LABEL = {
    end_to_end: "全工程比較",
    diarization_stage: "話者分離の段階比較",
  };

  const PRESSURE_LABEL = {1: "正常", 2: "警告", 4: "重大"};

  const REASON_LABEL = {
    missing_artifact: "構成ファイルが見つかりません",
    hash_mismatch: "構成ファイルのハッシュが一致しません",
    size_mismatch: "構成ファイルのサイズが一致しません",
    permissions: "構成ファイルの権限設定が安全基準を満たしていません",
    symlink_rejected: "シンボリックリンクが含まれるため除外されました",
    incompatible_arch: "この Mac の CPU 構成と互換性がありません",
    incompatible_os: "この OS バージョンと互換性がありません",
    runtime_unavailable: "実行ランタイムが利用できません",
    baseline_asr_failed: "基準 ASR の測定に失敗したため除外されました",
    candidate_not_found: "構成台帳に存在しません",
    candidate_unavailable: "利用条件を満たしていません",
  };

  function safeText(raw, fallback = "") {
    if (raw == null) return fallback;
    const cleaned = String(raw).replace(CONTROL_CHAR_RE, " ").replace(/\s+/g, " ").trim();
    if (!cleaned) return fallback;
    if (UNSAFE_TEXT_RE.test(cleaned)) return fallback || "表示できない形式の値";
    return cleaned;
  }

  function shortDigest(digest) {
    if (typeof digest !== "string" || !digest) return "";
    if (SHA256_RE.test(digest)) return digest.slice(0, 12);
    return safeText(digest).slice(0, 16);
  }

  function codeText(code, fallback = "状態を確認できませんでした。画面を更新して確認してください。") {
    if (!code || typeof code !== "string") return fallback;
    if (Object.prototype.hasOwnProperty.call(ERROR_TEXT, code)) return ERROR_TEXT[code];
    if (Object.prototype.hasOwnProperty.call(REASON_LABEL, code)) return `${REASON_LABEL[code]}。`;
    return fallback;
  }

  function reasonText(code) {
    if (!code || typeof code !== "string") return "理由を確認できません";
    if (Object.prototype.hasOwnProperty.call(REASON_LABEL, code)) return REASON_LABEL[code];
    if (Object.prototype.hasOwnProperty.call(ERROR_TEXT, code)) return ERROR_TEXT[code].replace(/。$/, "");
    return "利用条件を満たしていません";
  }

  function formatBytes(bytes) {
    if (typeof bytes !== "number" || !Number.isFinite(bytes) || bytes < 0) return "未測定";
    if (bytes >= 1073741824) return `${(bytes / 1073741824).toFixed(2)} GiB`;
    if (bytes >= 1048576) return `${(bytes / 1048576).toFixed(1)} MiB`;
    if (bytes >= 1024) return `${Math.round(bytes / 1024)} KiB`;
    return `${Math.round(bytes)} B`;
  }

  function formatDurationSeconds(seconds) {
    if (typeof seconds !== "number" || !Number.isFinite(seconds) || seconds < 0) return "未測定";
    if (seconds < 60) return `${seconds.toFixed(seconds < 10 ? 2 : 1)}秒`;
    const mins = Math.floor(seconds / 60);
    const rem = Math.round(seconds % 60);
    return rem ? `${mins}分${rem}秒` : `${mins}分`;
  }

  function formatRate(value) {
    if (typeof value !== "number" || !Number.isFinite(value) || value < 0) return "未測定";
    return `${(value * 100).toFixed(1)}%`;
  }

  function formatCount(value, unit = "件") {
    if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 0) return "未測定";
    return `${value}${unit}`;
  }

  function formatTimestamp(ts) {
    if (typeof ts !== "number" || !Number.isFinite(ts) || ts <= 0) return "時刻未取得";
    return postTime(ts);
  }

  function diarizerLabel(mode) {
    if (!mode || mode === "none") return "話者分離なし（文字起こしのみ）";
    return safeText(mode, "方式未確認");
  }

  function alignerLabel(aligner) {
    if (!aligner || typeof aligner !== "object" || !aligner.method || aligner.method === "none") {
      return "時刻補正なし";
    }
    const parts = [safeText(aligner.method, "方式未確認")];
    if (aligner.runtime_version && aligner.runtime_version !== "none") {
      parts.push(`版 ${safeText(aligner.runtime_version)}`);
    }
    if (aligner.dictionary && aligner.dictionary !== "none") {
      parts.push(`辞書 ${safeText(aligner.dictionary)}`);
    }
    return parts.join("・");
  }

  function candidateLabelText(cand) {
    const name = safeText(cand?.display_name) || safeText(cand?.candidate_id) || "識別子未確認の候補";
    const id = safeText(cand?.candidate_id) || shortDigest(cand?.config_digest);
    return id && id !== name ? `${name}（${id}）` : name;
  }

  function candidateDetailNode(cand) {
    const name = safeText(cand?.display_name) || safeText(cand?.candidate_id) || "識別子未確認の候補";
    const meta = [];
    const shortId = safeText(cand?.candidate_id) || shortDigest(cand?.config_digest);
    if (shortId) meta.push(`識別子 ${shortId}`);
    if (cand?.asr?.quantization) meta.push(`量子化 ${safeText(cand.asr.quantization)}`);
    if (cand?.asr?.runtime_version) meta.push(`版 ${safeText(cand.asr.runtime_version)}`);
    if (cand?.generation_id) meta.push(`世代 ${safeText(cand.generation_id)}`);
    if (cand?.diarizer?.method) meta.push(diarizerLabel(cand.diarizer.method));
    return el("span", null, "model-run-name",
      el("b", name),
      meta.length ? el("small", meta.join("・")) : null);
  }

  function compatibilityText(compat) {
    if (!compat || typeof compat !== "object") return "未確認";
    const entries = Object.entries(compat).filter(([, v]) => v != null && v !== "");
    if (!entries.length) return "未確認";
    const labels = {arch: "CPU", os: "OS", runtime: "実行系", status: "互換性"};
    const states = {ok: "適合", compatible: "適合", incompatible: "非互換", unknown: "未確認", missing: "未配置"};
    return entries.map(([k, v]) => `${labels[k] || safeText(k)}: ${states[v] || safeText(v)}`).join(" / ");
  }

  function resolveBool(opt, fallback = true) {
    if (typeof opt === "function") return Boolean(opt());
    if (typeof opt === "boolean") return opt;
    return fallback;
  }

  function resolveValue(opt) {
    return typeof opt === "function" ? opt() : opt;
  }

  function normalizePostReply(raw) {
    if (raw && typeof raw === "object" && "ok" in raw && "data" in raw && ("unknown" in raw || "status" in raw)) {
      return {
        ok: Boolean(raw.ok),
        unknown: Boolean(raw.unknown),
        status: Number.isInteger(raw.status) ? raw.status : (raw.ok ? 200 : 400),
        data: raw.data && typeof raw.data === "object" ? raw.data : {},
      };
    }
    if (raw && typeof raw === "object") {
      const hasErr = Boolean(raw.error) || raw.ok === false;
      const status = Number.isInteger(raw.status) ? raw.status : (hasErr ? 409 : 200);
      return {ok: !hasErr, unknown: false, status, data: raw};
    }
    return {ok: false, unknown: true, status: 0, data: {}};
  }

  function makeClient({apiFn = null, postFn = null, csrf = null} = {}) {
    async function get(path, {signal = null} = {}) {
      if (typeof apiFn === "function") {
        return await apiFn(path, {}, {method: "GET", signal});
      }
      return await api(path, {}, {signal});
    }
    async function post(route, payload, {signal = null} = {}) {
      // サインインの無いローカル起動では、サーバーは本文の操作者で権限を確かめる。
      const body = typeof hc !== "undefined" && hc.actor ? {...payload, actor: hc.actor} : payload;
      try {
        if (typeof postFn === "function") {
          return normalizePostReply(await postFn(route, body, {signal}));
        }
        if (typeof apiFn === "function") {
          return normalizePostReply(await apiFn(route, body, {method: "POST", signal}));
        }
        const token = typeof csrf === "function" ? csrf() : (typeof csrf === "string" ? csrf : "");
        return await csrfPost(route, body, token, {signal});
      } catch (err) {
        if (err?.name === "AbortError") throw err;
        const errCode = typeof err?.code === "string" ? err.code : (typeof err?.error === "string" ? err.error : "");
        const status = Number.isInteger(err?.status) ? err.status : 0;
        if (errCode || (status >= 400 && status < 500)) {
          return {
            ok: false,
            unknown: false,
            status: status || 409,
            data: {error: errCode, ...(err?.data && typeof err.data === "object" ? err.data : {})},
          };
        }
        return {ok: false, unknown: true, status, data: {}};
      }
    }
    return {get, post};
  }

  // 表示状態・visibilitychange・画面離脱に連動する単一ポーリング制御。
  function createVisibilityController({host, isVisible, signal, onReveal, onHide}) {
    let disposed = false;
    let timer = null;
    let timerCallback = null;
    let manualVisible = true;
    let lastShown = null;

    function shown() {
      if (disposed || signal?.aborted) return false;
      if (document.hidden) return false;
      if (!manualVisible) return false;
      if (typeof isVisible === "function" && !isVisible()) return false;
      if (host && host.hidden) return false;
      if (host && host.isConnected === false) return false;
      return true;
    }

    function clearTimer() {
      if (timer != null) {
        clearTimeout(timer);
        timer = null;
      }
      timerCallback = null;
    }

    function schedule(delayMs, callback) {
      clearTimer();
      if (!shown() || !(delayMs > 0)) return;
      timerCallback = callback;
      timer = setTimeout(() => {
        const fn = timerCallback;
        timer = null;
        timerCallback = null;
        if (shown() && typeof fn === "function") fn();
      }, delayMs);
    }

    function checkVisibility() {
      if (disposed) return;
      const nowShown = shown();
      if (nowShown === lastShown) return;
      lastShown = nowShown;
      if (!nowShown) {
        clearTimer();
        onHide?.();
      } else {
        return onReveal?.();
      }
    }

    const onVisibilityChange = () => checkVisibility();
    document.addEventListener?.("visibilitychange", onVisibilityChange);

    let observer = null;
    if (typeof MutationObserver === "function" && host) {
      observer = new MutationObserver(() => {
        if (host.isConnected === false) dispose();
      });
      if (document.body) {
        try {observer.observe(document.body, {childList: true, subtree: true});} catch {}
      }
    }

    const onAbort = () => dispose();
    signal?.addEventListener?.("abort", onAbort, {once: true});

    function setVisible(next) {
      manualVisible = Boolean(next);
      return checkVisibility();
    }

    function dispose() {
      if (disposed) return;
      disposed = true;
      clearTimer();
      document.removeEventListener?.("visibilitychange", onVisibilityChange);
      observer?.disconnect();
      observer = null;
      signal?.removeEventListener?.("abort", onAbort);
      onHide?.();
    }

    lastShown = shown();
    return {shown, schedule, clearTimer, setVisible, dispose, isDisposed: () => disposed};
  }

  function makeSettingsLink(onOpenSettings, label = "事業所の設定で録音・文字起こし設定を開く") {
    if (typeof onOpenSettings !== "function") return null;
    return el("button", label, "text-button", {type: "button", onclick: () => onOpenSettings()});
  }

  // =========================================================================
  // VA17 (#1676): 訪問録音の稼働状況監視パネル
  // =========================================================================
  function createStatusPanel(options = {}) {
    const {
      apiFn = null,
      postFn = null,
      csrf = null,
      onOpenSettings = null,
      isVisible = null,
      signal = null,
      officeId = null,
      pollRunningMs = DEFAULT_STATUS_POLL_MS,
    } = options;

    const client = makeClient({apiFn, postFn, csrf});
    const reads = panelReads(signal);
    let generation = 0;
    let lastData = null;

    const refreshBtn = el("button", "更新", "text-button", {type: "button"});
    const body = el("div", null, "ai-progress-content", {"aria-live": "polite"},
      el("p", "訪問録音の稼働状況を読み込んでいます…", "hc-quiet", {role: "status"}));
    const help = actionHelp("訪問録音の稼働状況",
      "音声認識モデルの待機・処理状況と直近24時間・7日間の実績を表示します。この画面を閉じても実行中の文字起こしは止まりません。");
    const node = card("訪問録音の稼働状況", [body], {wide: true, actions: [help, refreshBtn]});

    const vis = createVisibilityController({
      host: node,
      isVisible,
      signal,
      onHide: () => {
        generation++;
        reads.cancel();
      },
      onReveal: load,
    });

    function classifyStatus(data) {
      const health = data?.health || {};
      const flags = data?.flags || {};
      const selected = data?.selected_config || {};
      const loaded = data?.loaded_entity || {};
      const queue = data?.queue || {};
      const sw = data?.switch || {};
      const installState = health.installation_state;

      if (installState === "uninstalled") {
        return {
          key: "uninstalled",
          label: "未導入",
          tone: "muted",
          nextAction: NEXT_ACTION_TEXT[health.next_action_code] || NEXT_ACTION_TEXT.install_audio_model,
          running: false,
        };
      }
      if (health.recovery_required === true || installState === "broken" || health.restored_hold === true || sw.recovery_required === true) {
        return {
          key: "recovery_required",
          label: "要復旧",
          tone: "warn",
          nextAction: NEXT_ACTION_TEXT[health.next_action_code] || "導入先の Mac で音声構成と復旧状態を確認してください。",
          running: false,
        };
      }
      if (selected.state === "unselected" || selected.state === "invalid" || (!selected.config_digest && !selected.v1_present)) {
        return {
          key: "unapproved",
          label: "未承認・未選択",
          tone: "warn",
          nextAction: "導入先の Mac で手動評価と人承認を完了させ、構成切替画面から初回構成を設定してください。",
          running: false,
        };
      }
      const isRunning = loaded.state === "running" || (Number.isSafeInteger(queue.running_count) && queue.running_count > 0) || sw.status === "committing";
      if (isRunning) {
        return {
          key: "running",
          label: "処理中",
          tone: "planned",
          nextAction: "文字起こし処理が進行中です。この画面を閉じても処理は止まりません。",
          running: true,
        };
      }
      if (data?.current_stage === "deferred" || health.deferred_reason) {
        const reasonLine = DEFER_TEXT[health.deferred_reason] || "資源または競合のため一時保留しています。";
        const actionLine = NEXT_ACTION_TEXT[health.next_action_code] || "時間をおいて再確認してください。";
        return {
          key: "waiting_resource",
          label: "資源待ち",
          tone: "warn",
          nextAction: `${reasonLine}${actionLine}`,
          running: false,
        };
      }
      if (flags.recording_enabled === false && flags.transcription_enabled === false) {
        return {
          key: "stopped",
          label: "停止中",
          tone: "muted",
          nextAction: "事業所の設定で録音・文字起こしが無効になっています。利用するときは事業所の設定を確認してください。",
          running: false,
        };
      }
      if (flags.transcription_enabled === false) {
        return {
          key: "stopped",
          label: "文字起こし停止中",
          tone: "muted",
          nextAction: "文字起こし設定が無効です。再開するときは事業所の設定で確認してください。",
          running: false,
        };
      }
      return {
        key: "idle_ok",
        label: "正常待機（未ロード正常）",
        tone: "done",
        nextAction: "待機中です（モデル未ロードは正常な省メモリ状態です）。次の録音が届くと自動で文字起こしを行います。",
        running: false,
      };
    }

    function renderWindowAggregate(title, agg) {
      const box = el("div", null, "ai-progress-metric");
      const head = el("div", null, "ai-progress-heading", el("b", title));
      box.append(head);
      if (!agg || typeof agg !== "object" || agg.observation_state === "unmeasured") {
        head.append(chip("未測定", "muted"));
        box.append(el("p", "観測データが不足しているため未測定です（前回の値は流用しません）。", "hc-quiet"));
        return box;
      }
      if (agg.observation_state === "uninstalled") {
        head.append(chip("未導入", "muted"));
        box.append(el("p", "音声モデル未導入のため集計対象がありません。", "hc-quiet"));
        return box;
      }
      const rec = agg.recordings || {};
      const att = agg.attempts || {};
      head.append(chip(agg.truncated ? "上限まで集計" : "計測済み", agg.truncated ? "warn" : "info"));
      const recLine = el("div", null, "ai-progress-reasons",
        el("span", `録音総数 ${formatCount(rec.total)}`),
        el("span", `成功 ${formatCount(rec.succeeded)}`),
        el("span", `無音 ${formatCount(rec.silent)}`),
        el("span", `欠けあり ${formatCount(rec.with_gap)}`, rec.with_gap > 0 ? "ai-progress-warning" : ""),
        el("span", `分離失敗 ${formatCount(rec.diarization_failed)}`, rec.diarization_failed > 0 ? "ai-progress-warning" : ""),
        el("span", `失敗 ${formatCount(rec.failed)}`, rec.failed > 0 ? "ai-progress-warning" : ""),
        el("span", `取消 ${formatCount(rec.cancelled)}`),
        rec.in_progress > 0 ? el("span", `処理中 ${formatCount(rec.in_progress)}`) : null);
      const attLine = el("div", null, "ai-progress-reasons ai-progress-source",
        el("span", `試行総数 ${formatCount(att.total_attempts, "回")}`),
        el("span", `再試行 ${formatCount(att.retries, "回")}`, att.retries > 0 ? "ai-progress-warning" : ""),
        el("span", `資源保留 ${formatCount(att.deferrals, "回")}`),
        el("span", `試行失敗 ${formatCount(att.failures, "回")}`, att.failures > 0 ? "ai-progress-warning" : ""),
        el("span", `取消 ${formatCount(att.cancellations, "回")}`));
      box.append(recLine, attLine);
      return box;
    }

    function renderData(data) {
      const restore = holdFocus(body);
      const summary = classifyStatus(data);
      const flags = data?.flags || {};
      const selected = data?.selected_config || {};
      const loaded = data?.loaded_entity || {};
      const queue = data?.queue || {};
      const timestamps = data?.timestamps || {};
      const health = data?.health || {};
      const resources = health.resources || {};

      const statusHead = el("div", null, "ai-progress-heading",
        el("b", "現在の状態"),
        chip(summary.label, summary.tone));
      const nextGuide = el("p", `次の操作: ${summary.nextAction}`,
        summary.tone === "warn" ? "stale-band" : "hc-quiet", {role: "status"});

      // 設定済み構成と稼働中実体、録音可否と文字起こし可否を分離表示。
      const selectedDesc = selected.state === "configured"
        ? `${candidateLabelText(selected)} / ${diarizerLabel(selected.diarizer_mode)}` +
          (selected.activated_at ? `（有効化 ${formatTimestamp(selected.activated_at)}）` : "")
        : selected.state === "uninstalled" ? "未導入"
        : selected.state === "invalid" ? "構成参照が不正（要確認）"
        : selected.v1_present ? "v1 構成あり（v2 未選択）" : "未選択";

      let loadedDesc;
      if (loaded.state === "running") {
        const mismatch = loaded.matches_selected === false ? "（設定済み構成と異なる実体が処理中）" : "";
        loadedDesc = `稼働中: ${candidateLabelText(loaded)} / ${diarizerLabel(loaded.diarizer_mode)}${mismatch}`;
      } else if (loaded.state === "uninstalled") {
        loadedDesc = "未導入";
      } else if (loaded.state === "idle") {
        loadedDesc = "未ロード（待機正常・処理時のみ読み込み）";
      } else {
        loadedDesc = "未確認";
      }

      const recFlagText = flags.recording_enabled === true ? "有効" : flags.recording_enabled === false ? "停止中" : "未確認";
      const trFlagText = flags.transcription_enabled === true
        ? (health.restored_hold ? "復元保留中のため停止" : "有効")
        : flags.transcription_enabled === false ? "停止中" : "未確認";
      const diarFlagText = flags.diarization_enabled === true ? "有効" : flags.diarization_enabled === false ? "無効" : "未確認";

      const stageText = STAGE_LABEL[data?.current_stage] || safeText(data?.current_stage, "未確認");
      const waitingAudioText = typeof queue.waiting_audio_seconds === "number" && Number.isFinite(queue.waiting_audio_seconds)
        ? formatDurationSeconds(queue.waiting_audio_seconds) : "未測定";
      const oldestWaitText = queue.waiting_count > 0
        ? (typeof queue.oldest_waiting_age_seconds === "number" && Number.isFinite(queue.oldest_waiting_age_seconds)
          ? ageText(queue.oldest_waiting_age_seconds) : "未測定")
        : "待ちなし";

      // 観測数不足の予測禁止（ETA が明示的に観測済みとして提供されない限り常に未測定）。
      const etaText = typeof queue.estimated_completion_seconds === "number" &&
        Number.isFinite(queue.estimated_completion_seconds) && queue.eta_observation_sufficient === true
        ? `約 ${formatDurationSeconds(queue.estimated_completion_seconds)}`
        : "未測定（観測数が不足しているため完了予測を表示しません）";

      const coreKv = kv([
        ["設定済みの構成", selectedDesc],
        ["稼働中の実体", loadedDesc],
        ["録音機能", recFlagText],
        ["文字起こし機能", trFlagText],
        ["話者分離設定", diarFlagText],
        ["現在工程", stageText],
        ["待ち件数 / 処理中 / 録音中",
          `待ち ${formatCount(queue.waiting_count)} ／ 処理中 ${formatCount(queue.running_count)} ／ 録音中 ${formatCount(queue.recording_count)}`],
        ["待ち録音時間", waitingAudioText],
        ["最も古い待ちの経過", oldestWaitText],
        ["完了予測", etaText],
        ["最終応答 / 最終成功", `${formatTimestamp(timestamps.last_response_at)} ／ ${formatTimestamp(timestamps.last_success_at)}`],
      ]);

      const agg = data?.aggregates || {};
      const metricsBox = el("div", null, "ai-progress-metrics",
        renderWindowAggregate("直近24時間の実績", agg["24h"]),
        renderWindowAggregate("直近7日間の実績", agg["7d"]));

      // ホスト資源の詳細（未測定は 0 に丸めず未測定と明示）。
      const resStateText = {
        measured: "計測済み", partial: "一部未測定", stale: "古い観測値", unmeasured: "未測定",
      }[resources.state] || "未測定";
      const resDetail = el("details", null, "ai-progress-detail",
        el("summary", "ホスト資源と詳細状態", "", chip(resStateText, resources.state === "measured" ? "info" : "muted")),
        kv([
          ["メモリ負荷", PRESSURE_LABEL[resources.pressure] || "未測定"],
          ["空きメモリ余裕", formatBytes(resources.headroom_bytes)],
          ["スワップ使用量", formatBytes(resources.swap_bytes)],
          ["観測からの経過", typeof resources.age_seconds === "number" && Number.isFinite(resources.age_seconds) ? ageText(resources.age_seconds) : "未測定"],
          ["切替状態", SWITCH_STATUS_LABEL[data?.switch?.status] || "未確認"],
        ]));

      const settingsLink = makeSettingsLink(onOpenSettings);
      const footer = el("div", null, "hc-actions",
        settingsLink,
        el("span", "この画面を閉じても実行中の文字起こしは止まりません。", "hc-quiet"));

      body.replaceChildren(statusHead, nextGuide, coreKv, metricsBox, resDetail, footer);
      restore(refreshBtn);
      return summary.running;
    }

    async function load() {
      if (!vis.shown()) return;
      vis.clearTimer();
      const myGen = ++generation;
      const expectedOffice = resolveValue(officeId);
      const read = reads.begin(() => myGen === generation && vis.shown());
      const merged = typeof combineSignals === "function"
        ? combineSignals(signal, read.signal)
        : {signal: read.signal || signal || null, release() {}};

      body.setAttribute("aria-busy", "true");
      refreshBtn.disabled = true;
      try {
        const data = await client.get("ops/audio.status", {signal: merged.signal});
        if (!read.current()) return;
        const currentOffice = resolveValue(officeId);
        if (expectedOffice != null && currentOffice !== expectedOffice) return;
        if (expectedOffice != null && data?.office_fingerprint && data.office_fingerprint !== expectedOffice) return;
        if (!data || typeof data !== "object") throw new Error("応答を読み取れませんでした。");
        lastData = data;
        const shouldPoll = renderData(data);
        if (shouldPoll && read.current()) {
          vis.schedule(pollRunningMs, () => void load());
        }
      } catch (error) {
        if (error?.name === "AbortError" || !read.current()) return;
        const currentOffice = resolveValue(officeId);
        if (expectedOffice != null && currentOffice !== expectedOffice) return;
        const msg = codeText(error?.code, "訪問録音の稼働状況を取得できませんでした。時間をおいて再読み込みしてください。");
        body.replaceChildren(readProblem(msg, null, () => load()));
      } finally {
        merged.release();
        if (myGen === generation && !vis.isDisposed()) {
          body.removeAttribute("aria-busy");
          refreshBtn.disabled = false;
        }
      }
    }

    refreshBtn.onclick = () => void load();

    return {
      node,
      box: node,
      load,
      refresh: load,
      setVisible: vis.setVisible,
      dispose: () => {
        generation++;
        reads.cancel();
        vis.dispose();
      },
      state: () => lastData,
    };
  }

  // =========================================================================
  // VA20 (#1679): 固定合成モデル比較パネル
  // =========================================================================
  function createRunsPanel(options = {}) {
    const {
      apiFn = null,
      postFn = null,
      csrf = null,
      canOperate = true,
      onJumpToSwitch = null,
      isVisible = null,
      signal = null,
      officeId = null,
      pollRunningMs = DEFAULT_RUNS_POLL_MS,
    } = options;

    const client = makeClient({apiFn, postFn, csrf});
    const reads = panelReads(signal);
    let generation = 0;
    let statusData = null;
    let inspectData = null;
    let planData = null;
    let selectedIds = new Set();
    let selectedMode = "end_to_end";
    let selectedWarmRepeats = 3;
    let mode = "loading"; // loading | idle | planning | running | recovery | problem
    let busyAction = false;
    let startingRunKey = null;
    let cancellingRunId = null;
    const finishedRunIds = new Set();

    const refreshBtn = el("button", "更新", "text-button", {type: "button"});
    const help = actionHelp("音声モデルの比較",
      "固定の合成音声で登録済みの候補を1件ずつ測定します。比較は診断専用で、本番の構成を自動変更しません。");
    const body = el("div", null, "model-runs", {"aria-live": "polite"},
      el("p", "モデル比較の状態を読み込んでいます…", "hc-quiet", {role: "status"}));
    const node = card("音声モデルの比較（固定合成・診断専用）", [body], {wide: true, actions: [help, refreshBtn]});

    const vis = createVisibilityController({
      host: node,
      isVisible,
      signal,
      onHide: () => {
        generation++;
        reads.cancel();
      },
      onReveal: load,
    });

    function operateAllowed() {
      return resolveBool(canOperate, true) && statusData?.enabled === true;
    }

    function officeMatches(expectedOffice, payload) {
      const cur = resolveValue(officeId);
      if (expectedOffice != null && cur !== expectedOffice) return false;
      if (expectedOffice != null && payload?.office_fingerprint && payload.office_fingerprint !== expectedOffice) return false;
      return true;
    }

    // すでに終了を確認した run_id に対する古い遅延進捗を破棄する。
    function isStaleRunningProgress(data) {
      if (!data || typeof data !== "object") return false;
      const active = data.active_run;
      if (active && active.run_id && finishedRunIds.has(active.run_id)) {
        return true;
      }
      if (data.latest?.run?.run_id && data.latest.run.phase === "finished") {
        finishedRunIds.add(data.latest.run.run_id);
      }
      if (Array.isArray(data.history)) {
        for (const h of data.history) {
          if (h?.run_id && h.phase === "finished") finishedRunIds.add(h.run_id);
        }
      }
      return false;
    }

    function renderCriticalCell(cand) {
      const score = cand?.representative_score;
      if (!score || typeof score !== "object") return "未測定";
      const parts = [];
      const mis = score.critical_misattribution_rate;
      parts.push(`重大誤帰属 ${formatRate(mis)}`);
      const terms = score.critical_terms;
      if (terms && typeof terms === "object") {
        if (terms.drug_error_rate != null) parts.push(`薬名 ${formatRate(terms.drug_error_rate)}`);
        if (terms.number_error_rate != null) parts.push(`数値 ${formatRate(terms.number_error_rate)}`);
        if (terms.negation_error_rate != null) parts.push(`否定 ${formatRate(terms.negation_error_rate)}`);
      }
      return parts.join(" / ");
    }

    function renderDerCell(cand) {
      const score = cand?.representative_score;
      if (!score || typeof score !== "object") return "未測定";
      const total = formatRate(score.der);
      const bd = score.der_breakdown;
      if (bd && typeof bd === "object") {
        const sub = [];
        if (bd.missed_speech != null) sub.push(`漏れ ${formatRate(bd.missed_speech)}`);
        if (bd.false_alarm != null) sub.push(`誤検出 ${formatRate(bd.false_alarm)}`);
        if (bd.speaker_confusion != null) sub.push(`話者混同 ${formatRate(bd.speaker_confusion)}`);
        if (sub.length) return `${total}（${sub.join("・")}）`;
      }
      return total;
    }

    function renderTimeCell(cand) {
      const actual = formatDurationSeconds(cand?.warm_elapsed_median);
      const rtf = typeof cand?.warm_real_rtf_median === "number" && Number.isFinite(cand.warm_real_rtf_median)
        ? cand.warm_real_rtf_median : null;
      const est30 = typeof cand?.estimated_30m_seconds === "number" && Number.isFinite(cand.estimated_30m_seconds)
        ? cand.estimated_30m_seconds
        : (rtf != null ? rtf * 1800 : null);
      const estText = est30 != null
        ? `30分換算（計算値） ${formatDurationSeconds(est30)}${rtf != null ? `（RTF ${rtf.toFixed(2)}）` : ""}`
        : "30分換算: 未測定";
      return `実測 ${actual} / ${estText}`;
    }

    function renderMemoryDelayCell(cand) {
      const mem = formatBytes(cand?.rss_peak_bytes);
      const delay = typeof cand?.business_delay_seconds === "number" && Number.isFinite(cand.business_delay_seconds)
        ? `通常業務遅延 ${formatDurationSeconds(cand.business_delay_seconds)}`
        : "通常業務遅延 未測定";
      return `最大メモリ ${mem} / ${delay}`;
    }

    function sameCondition(base, cand) {
      if (!base || !cand) return false;
      if (base.mode !== cand.mode) return false;
      if (base.stage_group !== cand.stage_group) return false;
      if (base.condition_key && cand.condition_key && base.condition_key !== cand.condition_key) return false;
      return true;
    }

    function formatSignedPct(delta) {
      if (typeof delta !== "number" || !Number.isFinite(delta)) return "";
      const pct = delta * 100;
      const sign = pct > 0 ? "+" : pct < 0 ? "−" : "±";
      return `${sign}${Math.abs(pct).toFixed(1)}pt`;
    }

    function renderSummarySection(latest) {
      const run = latest?.run;
      const summary = latest?.summary;
      const out = [];
      if (!run && !summary) return out;

      const wrap = el("section", null, "model-run-task");
      const title = el("h4", "直近の比較結果");
      const badges = el("span", null, "chips",
        chip("診断専用・未承認", "muted"),
        run?.outcome ? chip(RUN_OUTCOME_LABEL[run.outcome] || safeText(run.outcome),
          run.outcome === "completed" ? "done" : "warn") : null,
        run?.recovery_verified === true ? chip("資源解放・復帰確認済み", "info") : null);
      wrap.append(title, badges);

      if (run?.finished_at || summary?.recorded_at) {
        wrap.append(el("p", `記録日時 ${formatTimestamp(summary?.recorded_at || run?.finished_at)}・固定合成データ（自動適用は行いません）`, "hc-quiet"));
      }
      if (run?.error_code) {
        wrap.append(el("p", codeText(run.error_code), "state-note"));
      }

      const cands = Array.isArray(summary?.candidates) ? summary.candidates : [];
      if (!cands.length) {
        wrap.append(el("p", "集計済みの比較結果はありません。", "hc-quiet"));
      } else {
        const baseline = cands.find(c => c.status === "completed") || cands[0];
        const headers = [
          "候補",
          "重大な誤帰属・薬名・数値・否定",
          "CER",
          "DER 内訳",
          "cpCER",
          "欠測・試行数",
          "実測 / 30分換算",
          "メモリ・通常業務遅延",
        ];
        const {table, body: tbody} = rowTable(headers, {label: "モデル比較結果", className: "model-run-table"});
        for (const cand of cands) {
          const isBase = cand === baseline;
          const isSame = sameCondition(baseline, cand);
          const completedN = Number.isSafeInteger(cand.warm_completed_count) ? cand.warm_completed_count : 0;
          const plannedN = Number.isSafeInteger(cand.warm_planned_count) ? cand.warm_planned_count : 0;
          const lowTrials = cand.status === "completed" && (plannedN === 0 || completedN < plannedN || completedN < MIN_WARM_REPEATS_RECOMMENDED);

          const candChips = el("span", null, "chips",
            isBase ? chip("比較基準", "planned") : null,
            !isBase && !isSame ? chip("異条件（比較対象外）", "warn") : null,
            lowTrials ? chip("試行不足", "warn") : null,
            cand.status && cand.status !== "completed" ? chip(CANDIDATE_STATUS_LABEL[cand.status] || safeText(cand.status), "warn") : null,
            cand.approved === true ? chip("承認済み", "done") : chip("未承認", "muted"));

          const candCell = el("div", null, "",
            el("span", null, "model-run-name",
              el("b", safeText(cand.display_name) || safeText(cand.candidate_id) || "候補"),
              el("small", [
                safeText(cand.candidate_id) ? `識別子 ${safeText(cand.candidate_id)}` : "",
                MODE_LABEL[cand.mode] || "",
              ].filter(Boolean).join("・"))),
            candChips,
            cand.excluded_reason ? el("p", `除外理由: ${reasonText(cand.excluded_reason)}`, "hc-quiet") : null,
            cand.error_code ? el("p", `失敗理由: ${codeText(cand.error_code)}`, "ai-progress-warning") : null);

          // 同条件かつ試行十分な場合だけ基準との差を強調する。
          let critText = renderCriticalCell(cand);
          let cerText = formatRate(cand?.representative_score?.text_cer);
          let derText = renderDerCell(cand);
          let cpCerText = formatRate(cand?.representative_score?.cp_cer);

          const canHighlightDiff = !isBase && isSame && !lowTrials && cand.status === "completed" && baseline?.status === "completed";
          const critNode = el("span", critText);
          const cerNode = el("span", cerText);
          const derNode = el("span", derText);
          const cpCerNode = el("span", cpCerText);

          if (canHighlightDiff && cand.representative_score && baseline.representative_score) {
            const bScore = baseline.representative_score;
            const cScore = cand.representative_score;
            const appendDiff = (target, cVal, bVal) => {
              if (typeof cVal === "number" && Number.isFinite(cVal) && typeof bVal === "number" && Number.isFinite(bVal)) {
                const diff = cVal - bVal;
                target.append(" ", chip(`同条件差 ${formatSignedPct(diff)}`, diff < 0 ? "done" : diff > 0 ? "warn" : "muted"));
              }
            };
            appendDiff(critNode, cScore.critical_misattribution_rate, bScore.critical_misattribution_rate);
            appendDiff(cerNode, cScore.text_cer, bScore.text_cer);
            appendDiff(derNode, cScore.der, bScore.der);
            appendDiff(cpCerNode, cScore.cp_cer, bScore.cp_cer);
          }

          const score = cand.representative_score || {};
          const missingFields = [
            score.critical_misattribution_rate == null ? "重大誤帰属" : null,
            score.text_cer == null ? "CER" : null,
            score.der == null ? "DER" : null,
            score.cp_cer == null ? "cpCER" : null,
            cand.warm_elapsed_median == null ? "実測時間" : null,
          ].filter(Boolean);
          const trialSummary = `${completedN}/${plannedN}回` +
            (missingFields.length ? `（欠測: ${missingFields.join("・")}）` : "（欠測なし）");

          const row = plainRow([
            candCell,
            critNode,
            cerNode,
            derNode,
            cpCerNode,
            trialSummary,
            renderTimeCell(cand),
            renderMemoryDelayCell(cand),
          ], {rowHeader: true});
          [...row.children].forEach((cell, idx) => {if (idx) cell.dataset.label = headers[idx];});
          tbody.append(row);
        }
        wrap.append(table);
      }

      // 自動適用なし・手動承認手順の案内・切替画面への導線。
      const guide = el("p",
        "比較結果から本番構成への自動適用は行いません。未承認の候補を本番で使うには、導入先の Mac で手動評価と人承認（--confirm-human と理由の記録）を完了してから、構成切替画面へ進んでください。",
        "hc-quiet");
      wrap.append(guide);
      if (typeof onJumpToSwitch === "function") {
        const firstDigest = cands.find(c => c.status === "completed" && c.config_digest)?.config_digest || null;
        const jumpBtn = el("button", "承認済み構成の切替画面を確認する", "text-button", {
          type: "button",
          onclick: () => onJumpToSwitch(firstDigest),
        });
        wrap.append(el("div", null, "hc-actions", jumpBtn));
      }

      out.push(wrap);
      return out;
    }

    function renderHistorySection(history) {
      if (!Array.isArray(history) || !history.length) return null;
      const details = el("details", null, "system-notes", el("summary", `以前の比較履歴（${history.length}件）`));
      for (const item of history) {
        const line = [
          formatTimestamp(item.finished_at || item.created_at),
          `実行 ${safeText(item.run_id)}`,
          RUN_OUTCOME_LABEL[item.outcome] || RUN_PHASE_LABEL[item.phase] || "状態未確認",
          `候補 ${formatCount(item.candidate_count)}`,
          item.recovery_required ? "要復旧" : item.recovery_verified ? "復帰確認済み" : "",
        ].filter(Boolean).join("　");
        details.append(el("p", line));
      }
      return details;
    }

    function renderRunningView(data) {
      const restore = holdFocus(body);
      const active = data.active_run || {};
      const prog = active.progress || {};
      const cands = Array.isArray(active.candidates) ? active.candidates : [];
      const curCand = cands.find(c => c.candidate_id === prog.current_candidate_id) ||
        (Number.isInteger(prog.current_position) ? cands[prog.current_position] : null);

      const isCancelling = Boolean(active.cancel_requested) || data.state === "cancelling";
      const holdBand = el("p", "診断用の固定合成比較を実行中です。通常業務の手入力・録音停止・同意取消は妨げません。", "model-run-hold");
      const phaseText = isCancelling
        ? "中止を受け付けました。実行中の工程終了と資源解放を待っています。"
        : (RUN_PHASE_LABEL[active.phase] || "実行中");
      const stageEl = el("p", phaseText, "model-run-stage", {role: "status"});

      const posText = Number.isInteger(prog.current_position) && Number.isInteger(prog.total_candidates) && prog.total_candidates > 0
        ? `候補 ${prog.current_position + 1} / ${prog.total_candidates}`
        : (cands.length ? `対象候補 ${cands.length}件` : "候補位置を確認中");
      const candTitle = curCand ? candidateLabelText(curCand) : safeText(prog.current_candidate_id, "");
      const subStage = [
        posText,
        candTitle,
        prog.current_stage ? (STAGE_LABEL[prog.current_stage] || safeText(prog.current_stage)) : "",
        prog.current_trial_kind ? (prog.current_trial_kind === "cold" ? "初回測定" : `反復 ${Number.isInteger(prog.current_repeat_index) ? prog.current_repeat_index : ""}`) : "",
      ].filter(Boolean).join("・");
      const stepEl = el("p", subStage);

      // 未計測の進捗率（%）は推測しない。
      const hasPlanned = Number.isSafeInteger(prog.planned_trials) && prog.planned_trials > 0 &&
        Number.isSafeInteger(prog.completed_trials) && prog.completed_trials >= 0;
      const progressNodes = hasPlanned
        ? [
            el("progress", `${prog.completed_trials} / ${prog.planned_trials}回`, "", {
              max: prog.planned_trials,
              value: Math.min(prog.completed_trials, prog.planned_trials),
              "aria-label": "測定完了試行数",
            }),
            el("p", `試行 ${prog.completed_trials} / ${prog.planned_trials}回完了（終了待ち: ${isCancelling ? "中止処理中" : "継続中"} / 復帰確認: ${active.recovery_verified ? "済み" : "終了後に確認"}）`, "hc-quiet"),
          ]
        : [
            el("p", `試行進捗: 未計測（推測した進捗率は表示しません。終了待ち: ${isCancelling ? "中止処理中" : "継続中"} / 復帰確認: ${active.recovery_verified ? "済み" : "終了後に確認"}）`, "hc-quiet"),
          ];

      const noteEl = el("p", "この画面を閉じても比較は続きます。再度開くと同じ実行状態へ復帰します。", "hc-quiet", {role: "status"});

      const actionNodes = [];
      if (resolveBool(canOperate, true)) {
        const cancelBtn = el("button", isCancelling ? "中止を受け付けました（終了待ち）" : "比較を中止", "button", {
          type: "button",
          disabled: isCancelling || cancellingRunId === active.run_id,
          onclick: () => void requestCancel(active.run_id, cancelBtn, noteEl),
        });
        actionNodes.push(cancelBtn);
      } else {
        actionNodes.push(el("span", "閲覧専用のため中止操作はできません。", "hc-quiet"));
      }

      mode = "running";
      body.replaceChildren(
        holdBand,
        stageEl,
        stepEl,
        ...progressNodes,
        el("div", null, "hc-actions", ...actionNodes),
        noteEl);
      const cancelTarget = actionNodes[0]?.tagName?.toLowerCase() === "button" ? actionNodes[0] : refreshBtn;
      restore(cancelTarget);
    }

    function renderRecoveryView(data) {
      const restore = holdFocus(body);
      mode = "recovery";
      const nodes = [
        el("p", "以前の比較または切替操作が途中で止まり、復旧確認が必要です。新しい比較は開始できません。", "stale-band", {role: "status"}),
        el("p", "導入先の Mac で作業領域・ロック・現行構成を確認して復旧を完了させてください。訪問記録の手入力は継続できます。", "hc-quiet"),
      ];
      if (data.latest) nodes.push(...renderSummarySection(data.latest));
      const hist = renderHistorySection(data.history);
      if (hist) nodes.push(hist);
      body.replaceChildren(...nodes);
      restore(refreshBtn);
    }

    function renderPlanView() {
      const restore = holdFocus(body);
      const plan = planData;
      if (!plan) return renderIdleView();
      mode = "planning";

      const heading = el("h4", "比較計画の確認", null, {tabIndex: -1});
      const note = el("p", "", "hc-quiet", {role: "status"});
      const selected = Array.isArray(plan.selected_candidates) ? plan.selected_candidates : [];
      const excluded = Array.isArray(plan.excluded_candidates) ? plan.excluded_candidates : [];
      const impact = plan.business_impact || {};

      const orderList = el("ol", null, "model-run-order", {"aria-label": "測定する候補の順番"},
        ...selected.map(cand => el("li", null, "",
          candidateDetailNode(cand),
          el("span", null, "chips", chip(MODE_LABEL[cand.mode] || safeText(cand.mode), "info")))));

      const excludedNodes = excluded.length
        ? [el("p", `除外された候補（${excluded.length}件）: ${excluded.map(e => `${safeText(e.display_name || e.candidate_id)}（${reasonText(e.excluded_reason)}）`).join("、")}`, "state-note")]
        : [];

      const estText = typeof plan.estimated_duration_seconds === "number" && Number.isFinite(plan.estimated_duration_seconds)
        ? `目安 ${formatDurationSeconds(plan.estimated_duration_seconds)}`
        : "未測定（実測データが不足しているため推測しません）";

      const impactList = el("ul", null, "model-run-terms",
        el("li", "候補を1件ずつ直列で測定します（同時実行は最大1本）。"),
        el("li", "診断専用・固定合成音声のみを使用します。本番の構成および承認状態は自動変更されません。"),
        el("li", impact.defers_heavy_audio_jobs !== false ? "比較中は重い通常音声処理を一時保留し、通常 LLM の最終枠・手入力・録音停止・同意取消は保護します。" : "通常業務への影響を確認してから開始してください。"));

      const metaKv = kv([
        ["対象候補数", `${selected.length}件`],
        ["試験時間目安", estText],
        ["必要空き容量 / 現在の空き", `${formatBytes(plan.required_bytes)} ／ ${formatBytes(plan.free_bytes)}${plan.space_sufficient === false ? "（容量不足）" : ""}`],
        ["固定合成コーパス", plan.fixed_corpus?.available ? "固定合成台本（承認対象外・診断専用）" : "利用不可"],
      ]);

      const startKey = `${plan.run_id}:${plan.plan_digest}`;
      const startBtn = el("button", "この計画で比較を開始", "button button-primary", {
        type: "button",
        disabled: busyAction || startingRunKey === startKey || plan.space_sufficient === false || !operateAllowed(),
        onclick: () => void requestStart(plan, startBtn, backBtn, note),
      });
      const backBtn = el("button", "候補を選び直す", "button", {
        type: "button",
        disabled: busyAction,
        onclick: () => {
          planData = null;
          renderIdleView(true);
        },
      });

      body.replaceChildren(
        heading,
        orderList,
        ...excludedNodes,
        metaKv,
        impactList,
        el("div", null, "hc-actions", startBtn, backBtn),
        note);
      restore(heading);
    }

    function renderChooserSection() {
      const box = el("section", null, "model-run-chooser");
      const canOp = resolveBool(canOperate, true);

      if (!canOp) {
        box.append(el("p", "閲覧専用（または一般職員権限）のため、候補の再検査・比較の開始・中止はできません。", "state-note"));
        return box;
      }
      if (statusData?.state === "busy") {
        box.append(el("p", "別の音声処理または比較操作が進行中です。終わると候補を選んで比較できます。", "hc-quiet"));
        return box;
      }
      if (!statusData?.enabled) {
        box.append(el("p", "候補比較は無効です。事業所の設定で「候補比較」を有効にすると利用できます。", "hc-quiet"));
        return box;
      }

      const heading = el("h4", "候補の選択（再検査・計画確認）");
      const note = el("p", "", "hc-quiet", {role: "status"});
      const inspectBtn = el("button", "登録候補を再検査", "button", {
        type: "button",
        disabled: busyAction,
        onclick: () => void requestInspect(inspectBtn, note),
      });

      if (!inspectData) {
        box.append(
          heading,
          el("p", "候補一覧はサーバーの構成台帳から都度検査して表示します。「登録候補を再検査」を押してください。", "hc-quiet"),
          el("div", null, "hc-actions", inspectBtn),
          note);
        return box;
      }

      const registry = inspectData.registry || {};
      const activeDigest = inspectData.active_config?.config_digest || null;
      const candidates = Array.isArray(registry.candidates) ? registry.candidates : [];
      const usable = c => c && c.status === "available" && typeof c.candidate_id === "string";

      // 再検査で消えた・利用不可になった候補は選択から落とす。
      const usableIds = new Set(candidates.filter(usable).map(c => c.candidate_id));
      selectedIds = new Set([...selectedIds].filter(id => usableIds.has(id)));

      const listNodes = [];
      if (registry.registry_broken) {
        listNodes.push(el("p", "構成台帳（registry.json）を読み取れません。導入先の Mac で修正してから再検査してください。", "stale-band"));
      }
      if (!candidates.length) {
        listNodes.push(el("p", "登録されている候補がありません。導入先の Mac で候補を配置してから再検査してください。", "hc-quiet"));
      } else {
        const ul = el("ul", null, "model-run-choices", {"aria-label": "比較候補一覧"});
        for (const cand of candidates) {
          const isUsable = usable(cand);
          const isCurrent = Boolean(cand.matches_running || (activeDigest && cand.config_digest === activeDigest));
          const cb = el("input", null, "", {
            type: "checkbox",
            checked: isUsable && selectedIds.has(cand.candidate_id),
            disabled: !isUsable || busyAction,
          });
          cb.dataset.candidate = cand.candidate_id || "";
          cb.onchange = () => {
            if (cb.checked) selectedIds.add(cand.candidate_id);
            else selectedIds.delete(cand.candidate_id);
            planBtn.disabled = busyAction || selectedIds.size === 0 || !operateAllowed();
          };

          const chips = el("span", null, "chips",
            isCurrent ? chip("現行構成", "planned") : null,
            chip(CANDIDATE_STATUS_LABEL[cand.status] || safeText(cand.status, "未確認"), isUsable ? "done" : "warn"),
            cand.approved === true ? chip("承認済み", "info") : chip("未承認", "muted"));

          const compatLine = el("p",
            `互換性: ${compatibilityText(cand.compatibility)} / 必要容量: ${formatBytes(cand.required_bytes)}`,
            "model-run-why");
          const whyLine = !isUsable
            ? el("p", `除外理由: ${(Array.isArray(cand.reasons) && cand.reasons.length ? cand.reasons.map(reasonText).join("・") : "利用条件を満たしていません")}`, "model-run-why ai-progress-warning")
            : null;

          ul.append(el("li", null, "model-run-choice",
            el("label", null, "", cb, candidateDetailNode(cand)),
            chips,
            compatLine,
            whyLine));
        }
        listNodes.push(ul);
        if (usableIds.size === 0) {
          listNodes.push(el("p", "すべての候補が除外されているため、比較計画を作成できません。除外理由を確認してください。", "state-note"));
        }
      }

      const modeSelect = el("select", null, "", {"aria-label": "比較方式", disabled: busyAction || usableIds.size === 0},
        el("option", "全工程比較（ASR＋時刻補正＋話者分離）", "", {value: "end_to_end"}),
        el("option", "話者分離の段階比較（基準 ASR 再利用）", "", {value: "diarization_stage"}));
      modeSelect.value = selectedMode;
      modeSelect.onchange = () => {selectedMode = modeSelect.value;};

      const repeatsInput = el("input", null, "", {
        type: "number",
        min: "0",
        max: "10",
        step: "1",
        value: String(selectedWarmRepeats),
        disabled: busyAction || usableIds.size === 0,
        "aria-label": "反復測定回数",
      });
      repeatsInput.onchange = () => {
        const parsed = Number.parseInt(repeatsInput.value, 10);
        if (Number.isInteger(parsed) && parsed >= 0 && parsed <= 10) selectedWarmRepeats = parsed;
        else repeatsInput.value = String(selectedWarmRepeats);
      };

      const planBtn = el("button", "比較計画を確認", "button button-primary", {
        type: "button",
        disabled: busyAction || selectedIds.size === 0 || !operateAllowed(),
        onclick: () => void requestPlan(planBtn, note),
      });

      const optsRow = el("div", null, "hc-actions",
        el("label", null, "hc-field", el("span", "比較方式"), modeSelect),
        el("label", null, "hc-field", el("span", "反復回数"), repeatsInput));

      box.append(
        heading,
        el("p", "候補を選んだだけでは比較は始まりません。「比較計画を確認」で対象・除外理由・業務影響を確認してから開始します。", "hc-quiet"),
        ...listNodes,
        ...(usableIds.size > 0 ? [optsRow] : []),
        el("div", null, "hc-actions", planBtn, inspectBtn),
        note);
      return box;
    }

    function renderIdleView(focusHeading = false) {
      const restore = holdFocus(body);
      mode = "idle";
      const nodes = [];
      if (statusData?.latest) nodes.push(...renderSummarySection(statusData.latest));
      const hist = renderHistorySection(statusData?.history);
      if (hist) nodes.push(hist);
      nodes.push(renderChooserSection());
      body.replaceChildren(...nodes);
      if (focusHeading) {
        const target = body.querySelector("h4") || refreshBtn;
        target.tabIndex = -1;
        target.focus?.({preventScroll: true});
      } else {
        restore(refreshBtn);
      }
    }

    // 処理中に読み直した画面は、操作を無効にして描かれている。終わったら今の状態で描き直す。
    function releaseAction(myGen) {
      const redrawn = busyAction && myGen !== generation;
      busyAction = false;
      if (!redrawn || vis.isDisposed()) return;
      if (mode === "idle") renderIdleView();
      else if (mode === "planning") renderPlanView();
    }

    async function requestInspect(triggerBtn, noteEl) {
      if (busyAction || !operateAllowed()) {
        if (!operateAllowed()) renderIdleView();
        return;
      }
      busyAction = true;
      const expectedOffice = resolveValue(officeId);
      const myGen = generation;
      if (triggerBtn) triggerBtn.disabled = true;
      if (noteEl) noteEl.textContent = "登録候補を再検査しています…";
      try {
        const reply = await client.post("api/ops/audio.runs", {action: "inspect"}, {signal});
        if (myGen !== generation || !vis.shown() || !officeMatches(expectedOffice, reply.data)) return;
        if (!operateAllowed()) {
          planData = null;
          renderIdleView();
          return;
        }
        if (!reply.ok) {
          if (noteEl) noteEl.textContent = reply.unknown
            ? "再検査の結果を確認できませんでした。時間をおいてもう一度試してください。"
            : codeText(reply.data.error);
          return;
        }
        inspectData = reply.data;
        planData = null;
        busyAction = false;
        renderIdleView();
      } catch (err) {
        if (err?.name === "AbortError") return;
        if (noteEl && myGen === generation) noteEl.textContent = "再検査に失敗しました。接続を確認してください。";
      } finally {
        releaseAction(myGen);
        if (triggerBtn && myGen === generation && !vis.isDisposed()) triggerBtn.disabled = false;
      }
    }

    async function requestPlan(triggerBtn, noteEl) {
      if (busyAction || !operateAllowed() || selectedIds.size === 0) {
        if (!operateAllowed()) renderIdleView();
        return;
      }
      busyAction = true;
      const expectedOffice = resolveValue(officeId);
      const myGen = generation;
      if (triggerBtn) triggerBtn.disabled = true;
      if (noteEl) noteEl.textContent = "比較計画を作成しています…";
      const ordered = (inspectData?.registry?.candidates || [])
        .map(c => c.candidate_id)
        .filter(id => selectedIds.has(id));
      try {
        const reply = await client.post("api/ops/audio.runs", {
          action: "plan",
          candidates: ordered,
          mode: selectedMode,
          warm_repeats: selectedWarmRepeats,
        }, {signal});
        if (myGen !== generation || !vis.shown() || !officeMatches(expectedOffice, reply.data)) return;
        if (!operateAllowed()) {
          planData = null;
          renderIdleView();
          return;
        }
        if (!reply.ok) {
          if (noteEl) noteEl.textContent = reply.unknown
            ? "計画を作成できたか確認できません。何も開始していないため、もう一度試してください。"
            : codeText(reply.data.error);
          if (["run_busy", "audio_deferred_recovery"].includes(reply.data.error)) void load();
          return;
        }
        planData = reply.data;
        busyAction = false;
        renderPlanView();
      } catch (err) {
        if (err?.name === "AbortError") return;
        if (noteEl && myGen === generation) noteEl.textContent = "計画作成に失敗しました。";
      } finally {
        releaseAction(myGen);
        if (triggerBtn && myGen === generation && !vis.isDisposed() && mode === "idle") {
          triggerBtn.disabled = selectedIds.size === 0 || !operateAllowed();
        }
      }
    }

    async function requestStart(plan, startBtn, backBtn, noteEl) {
      const startKey = `${plan.run_id}:${plan.plan_digest}`;
      if (busyAction || startingRunKey === startKey || !operateAllowed()) {
        if (!operateAllowed()) renderIdleView();
        return;
      }
      busyAction = true;
      startingRunKey = startKey;
      const expectedOffice = resolveValue(officeId);
      const myGen = generation;
      startBtn.disabled = true;
      backBtn.disabled = true;
      noteEl.textContent = "比較を開始しています…";
      try {
        const reply = await client.post("api/ops/audio.runs", {
          action: "start",
          run_id: plan.run_id,
          plan_digest: plan.plan_digest,
        }, {signal});
        if (myGen !== generation || !vis.shown() || !officeMatches(expectedOffice, reply.data)) return;
        if (reply.ok) {
          planData = null;
          busyAction = false;
          startingRunKey = null;
          await load();
          return;
        }
        if (reply.unknown) {
          noteEl.textContent = "開始を受け付けたか確認できません。同じ計画で再確認しても二重には始まりません。状態を取り直します。";
          busyAction = false;
          startingRunKey = null;
          await load();
          return;
        }
        noteEl.textContent = codeText(reply.data.error);
        backBtn.disabled = false;
        if (["run_busy", "audio_deferred_recovery", "settings_changed", "stale_plan"].includes(reply.data.error)) {
          startBtn.disabled = true;
        } else {
          startBtn.disabled = false;
        }
      } catch (err) {
        if (err?.name === "AbortError") return;
        if (myGen === generation) {
          noteEl.textContent = "開始結果を確認できませんでした。最新状態を取り直します。";
          busyAction = false;
          startingRunKey = null;
          await load();
          return;
        }
      } finally {
        startingRunKey = null;
        releaseAction(myGen);
      }
    }

    async function requestCancel(runId, cancelBtn, noteEl) {
      if (!runId || cancellingRunId === runId || !resolveBool(canOperate, true)) return;
      cancellingRunId = runId;
      cancelBtn.disabled = true;
      const expectedOffice = resolveValue(officeId);
      const myGen = generation;
      noteEl.textContent = "中止を要求しています…";
      try {
        const reply = await client.post("api/ops/audio.runs", {action: "cancel", run_id: runId}, {signal});
        if (myGen !== generation || !vis.shown() || !officeMatches(expectedOffice, reply.data)) return;
        if (reply.ok) {
          noteEl.textContent = reply.data.cancel_state === "release_verified"
            ? "中止と資源解放を確認しました。"
            : "中止を受け付けました。実行中の工程終了と資源解放を待っています。";
          await load();
          return;
        }
        noteEl.textContent = reply.data.error === "stale"
          ? "この比較はすでに終了しています。最新状態を読み込みます。"
          : reply.unknown ? "中止を受け付けたか確認できません。最新状態を取り直します。"
          : codeText(reply.data.error);
        await load();
      } catch (err) {
        if (err?.name === "AbortError") return;
        if (myGen === generation) noteEl.textContent = "中止要求を確認できませんでした。最新状態を取り直します。";
      } finally {
        cancellingRunId = null;
      }
    }

    async function load() {
      if (!vis.shown()) return;
      vis.clearTimer();
      const myGen = ++generation;
      const expectedOffice = resolveValue(officeId);
      const read = reads.begin(() => myGen === generation && vis.shown());
      const merged = typeof combineSignals === "function"
        ? combineSignals(signal, read.signal)
        : {signal: read.signal || signal || null, release() {}};

      body.setAttribute("aria-busy", "true");
      refreshBtn.disabled = true;
      try {
        const data = await client.get("ops/audio.runs", {signal: merged.signal});
        if (!read.current()) return;
        if (!officeMatches(expectedOffice, data)) return;
        if (!data || typeof data !== "object") throw new Error("応答を読み取れませんでした。");
        if (isStaleRunningProgress(data)) {
          // すでに終了済みの run に対する遅延進捗は無視する。
          return;
        }
        statusData = data;
        if (data.state === "running" || data.state === "cancelling") {
          planData = null;
          renderRunningView(data);
          if (read.current()) vis.schedule(pollRunningMs, () => void load());
        } else if (data.state === "recovery_required") {
          planData = null;
          renderRecoveryView(data);
        } else if (mode === "planning" && planData && operateAllowed()) {
          // 計画確認中かつ待機中なら確認画面を維持する。
          renderPlanView();
        } else {
          renderIdleView();
        }
      } catch (error) {
        if (error?.name === "AbortError" || !read.current()) return;
        if (!officeMatches(expectedOffice, null)) return;
        if (mode === "running") {
          const note = body.querySelector('[role="status"]:last-child') || body.querySelector(".hc-quiet");
          if (note) note.textContent = "状態を取得できません。比較処理は続いています。自動で取り直します。";
          if (read.current()) vis.schedule(pollRunningMs, () => void load());
        } else {
          mode = "problem";
          const msg = codeText(error?.code, "モデル比較の状態を取得できませんでした。時間をおいて再読み込みしてください。");
          body.replaceChildren(readProblem(msg, null, () => load()));
        }
      } finally {
        merged.release();
        if (myGen === generation && !vis.isDisposed()) {
          body.removeAttribute("aria-busy");
          refreshBtn.disabled = false;
        }
      }
    }

    refreshBtn.onclick = () => void load();

    return {
      node,
      box: node,
      load,
      refresh: load,
      setVisible: vis.setVisible,
      dispose: () => {
        generation++;
        reads.cancel();
        vis.dispose();
      },
      state: () => statusData,
    };
  }

  // =========================================================================
  // VA22 (#1681): 承認済み構成切替パネル
  // =========================================================================
  function createSwitchPanel(options = {}) {
    const {
      apiFn = null,
      postFn = null,
      csrf = null,
      canOperate = true,
      onOpenSettings = null,
      initialConfigDigest = null,
      isVisible = null,
      signal = null,
      officeId = null,
      pollReservedMs = DEFAULT_SWITCH_POLL_MS,
    } = options;

    const client = makeClient({apiFn, postFn, csrf});
    const reads = panelReads(signal);
    let generation = 0;
    let statusData = null;
    let candidates = [];
    let candidatesRead = false; // 候補を読み取れたときだけ 0 件と言える
    let candidatesError = "";
    let selectedAsrKey = "";
    let selectedDiarizer = "none";
    let pendingDigest = initialConfigDigest || null;
    let plannedSwitch = null;
    let busyAction = false;
    let readFailed = false;
    let feedbackMessage = "";
    let feedbackTone = "";

    const refreshBtn = el("button", "構成を再取得", "text-button", {type: "button"});
    const help = actionHelp("承認済み構成の切替",
      "承認済みの ASR と話者分離構成を予約切替します。録音・処理待ちがすべて完了してから安全に切り替わります。録音・文字起こし・要約の有効設定は事業所の設定で管理します。");
    const body = el("div", null, "model-runs", {"aria-live": "polite"},
      el("p", "構成切替の状態を読み込んでいます…", "hc-quiet", {role: "status"}));
    const node = card("承認済み構成の切替", [body], {wide: true, actions: [help, refreshBtn]});

    const vis = createVisibilityController({
      host: node,
      isVisible,
      signal,
      onHide: () => {
        generation++;
        reads.cancel();
      },
      onReveal: () => {
        // 再表示時は必ずサーバー構成を再取得する。
        plannedSwitch = null;
        return load();
      },
    });

    function officeMatches(expectedOffice, payload) {
      const cur = resolveValue(officeId);
      if (expectedOffice != null && cur !== expectedOffice) return false;
      if (expectedOffice != null && payload?.office_fingerprint && payload.office_fingerprint !== expectedOffice) return false;
      return true;
    }

    function asrGroupKey(cand) {
      const a = cand?.asr || {};
      const base = [a.method || "", a.runtime_version || "", a.quantization || ""].join("|");
      const dm = cand?.diarizer?.method || "none";
      const dup = candidates.some(other =>
        other !== cand &&
        other.config_digest !== cand.config_digest &&
        [other?.asr?.method || "", other?.asr?.runtime_version || "", other?.asr?.quantization || ""].join("|") === base &&
        (other?.diarizer?.method || "none") === dm);
      if (!dup) return base;
      return `${base}|${cand?.generation_id || cand?.candidate_id || cand?.config_digest || ""}`;
    }

    function asrGroupLabel(cand) {
      const a = cand?.asr || {};
      const parts = [
        safeText(cand?.display_name) || safeText(a.method, "ASR未確認"),
        a.quantization ? `量子化 ${safeText(a.quantization)}` : "",
        a.runtime_version ? `版 ${safeText(a.runtime_version)}` : "",
      ].filter(Boolean);
      return parts.join("・");
    }

    function asrGroups() {
      const map = new Map();
      for (const cand of candidates) {
        const key = asrGroupKey(cand);
        if (!map.has(key)) map.set(key, {key, label: asrGroupLabel(cand), items: []});
        map.get(key).items.push(cand);
      }
      return [...map.values()];
    }

    function diarizerChoicesForAsr(asrKey) {
      const items = candidates.filter(c => asrGroupKey(c) === asrKey);
      const seen = new Set();
      const out = [];
      for (const cand of items) {
        const dm = cand?.diarizer?.method || "none";
        if (seen.has(dm)) continue;
        seen.add(dm);
        out.push(dm);
      }
      if (!out.includes("none")) out.unshift("none");
      return out;
    }

    function matchedCandidate() {
      return candidates.find(c => asrGroupKey(c) === selectedAsrKey && (c?.diarizer?.method || "none") === selectedDiarizer) || null;
    }

    function syncInitialSelection() {
      if (!candidates.length) {
        selectedAsrKey = "";
        selectedDiarizer = "none";
        return;
      }
      if (pendingDigest) {
        const found = candidates.find(c => c.config_digest === pendingDigest);
        if (found) {
          selectedAsrKey = asrGroupKey(found);
          selectedDiarizer = found?.diarizer?.method || "none";
          pendingDigest = null;
          return;
        }
      }
      if (selectedAsrKey && candidates.some(c => asrGroupKey(c) === selectedAsrKey)) return;
      const activeDigest = statusData?.selected_config?.config_digest;
      const activeCand = (activeDigest && candidates.find(c => c.config_digest === activeDigest)) ||
        candidates.find(c => c.status === "available") || candidates[0];
      selectedAsrKey = asrGroupKey(activeCand);
      selectedDiarizer = activeCand?.diarizer?.method || "none";
    }

    function approvalSummary(cand) {
      if (!cand) {
        return {
          ok: false,
          label: "該当する承認済み組合せなし",
          tone: "warn",
          reason: "この ASR と話者分離の組合せは登録されていません。別の組合せを選ぶか、導入先の Mac で登録・手動承認を行ってください。",
        };
      }
      if (cand.status !== "available") {
        const why = Array.isArray(cand.reasons) && cand.reasons.length
          ? cand.reasons.map(reasonText).join("・")
          : "実体ファイルが一致しないか利用条件を満たしていません";
        return {
          ok: false,
          label: "実体不一致・利用不可",
          tone: "warn",
          reason: `${why}。導入先の Mac でファイルと構成台帳を確認してください。`,
        };
      }
      if (cand.approval_state === "expired") {
        return {
          ok: false,
          label: "承認期限切れ",
          tone: "warn",
          reason: "承認期限が切れています。導入先の Mac で再評価と人承認（--confirm-human と理由の記録）を完了してください。",
        };
      }
      if (cand.approved === false || cand.approval_state === "unapproved") {
        return {
          ok: false,
          label: "未承認",
          tone: "warn",
          reason: "この構成は未承認です。導入先の Mac で手動評価と人承認（--confirm-human と理由の記録）を完了させてください。",
        };
      }
      if (cand.approved === true || cand.approval_state === "approved") {
        return {ok: true, label: "承認済み", tone: "done", reason: ""};
      }
      return {
        ok: true,
        label: "計画確認時に承認状態を検証",
        tone: "info",
        reason: "「切替計画を確認」を押すと、サーバー側で承認記録と実体の一致を厳密検証します。",
      };
    }

    function renderView(focusKey = "") {
      readFailed = false;
      const restore = holdFocus(body);
      const canOp = resolveBool(canOperate, true);
      const flags = statusData?.flags || {};
      const sw = statusData?.switch || {};
      const queue = statusData?.queue || {};
      const health = statusData?.health || {};
      const curCfg = statusData?.selected_config || {};
      const focusTargets = {};

      const switchEnabled = flags.switch_enabled === true;
      const restoredHold = health.restored_hold === true;
      const swStatus = sw.status || "idle";
      const isReserved = swStatus === "reserved";
      const isCommitting = swStatus === "committing";
      const isExpired = swStatus === "expired";
      const isRecovery = Boolean(sw.recovery_required || swStatus === "recovery_required" || swStatus === "corrupt");
      const isBusyOther = statusData?.current_stage === "deferred" && health.deferred_reason === "audio_deferred_busy";

      const nodes = [];

      // 状態ヘッダ
      const statusChipTone = isRecovery ? "warn"
        : isReserved || isCommitting ? "planned"
        : isExpired || swStatus === "failed" ? "warn"
        : swStatus === "committed" || swStatus === "restored" ? "done"
        : "muted";
      nodes.push(el("div", null, "ai-progress-heading",
        el("b", "切替の状態"),
        chip(SWITCH_STATUS_LABEL[swStatus] || safeText(swStatus, "未確認"), statusChipTone)));

      // 権限・初期 OFF・保留・別操作・期限切れ・要復旧の理由と次の一手
      if (!canOp) {
        nodes.push(el("p", "閲覧専用（または一般職員権限）のため、構成の計画・予約・取消・復帰は操作できません。", "state-note"));
      }
      if (!switchEnabled) {
        nodes.push(el("p", "構成切替は初期設定で無効（OFF）です。切替を利用するときは事業所の設定で構成切替を有効にしてください。", "state-note"));
      }
      if (restoredHold) {
        nodes.push(el("p", "復元保留中のため、構成切替および復帰を実行できません。導入先の Mac で復元後の安全確認を完了してください。", "stale-band"));
      }
      if (isExpired) {
        nodes.push(el("p", "前回の切替予約は期限切れになりました。現行構成が維持されています。切り替える場合は計画を作り直してください。", "stale-band"));
      }
      if (isBusyOther) {
        nodes.push(el("p", "別の音声操作が進行中です。終了してから切替を操作してください。", "state-note"));
      }
      if (isRecovery) {
        nodes.push(el("p",
          "切替状態の復旧が必要です。下の「元の構成へ復帰」を実行するか、復帰できない場合は導入先の Mac で現行構成と実体を確認してください。訪問記録の手入力はそのまま継続できます。",
          "stale-band", {role: "status"}));
      }
      if (feedbackMessage) {
        nodes.push(el("p", feedbackMessage, feedbackTone === "warn" ? "stale-band" : "hc-quiet", {role: "status"}));
      }

      // 現行構成・稼働中件数・切替時点の明示
      const activeTotal = (Number.isSafeInteger(queue.recording_count) ? queue.recording_count : 0) +
        (Number.isSafeInteger(queue.waiting_count) ? queue.waiting_count : 0) +
        (Number.isSafeInteger(queue.running_count) ? queue.running_count : 0);
      const timingText = activeTotal > 0
        ? `現在 録音中 ${formatCount(queue.recording_count)}・待ち ${formatCount(queue.waiting_count)}・処理中 ${formatCount(queue.running_count)} が残っているため、すべて終了し資源解放・短い合成確認が完了した時点で切り替わります（それまでは現行構成を維持）。`
        : "録音中・処理待ちは 0 件です。予約後、資源解放と短い合成確認が完了次第切り替わります。";

      const curSummaryText = curCfg.state === "configured"
        ? `${candidateLabelText(curCfg)} / ${diarizerLabel(curCfg.diarizer_mode)}`
        : "未設定（初回有効化）";

      nodes.push(kv([
        ["現行構成", curSummaryText],
        ["録音中 / 処理待ち / 実行中",
          `録音中 ${formatCount(queue.recording_count)} ／ 待ち ${formatCount(queue.waiting_count)} ／ 処理中 ${formatCount(queue.running_count)}`],
        ["切替時点", timingText],
        isReserved && sw.reserved_expires_at ? ["予約期限", formatTimestamp(sw.reserved_expires_at)] : null,
      ].filter(Boolean)));

      // 予約中の取消パネル
      if (isReserved) {
        const cancelBtn = canOp ? el("button", "切替予約を取り消す", "button", {
          type: "button",
          disabled: busyAction,
          onclick: () => void requestSwitchCancel(sw.operation_id),
        }) : null;
        nodes.push(el("section", null, "model-run-chooser",
          el("h4", "切替予約が進行中です"),
          el("p", "現在の録音・文字起こしが終わるまで現行構成を維持します。予約を取り消しても現行構成は変わりません。", "hc-quiet"),
          cancelBtn ? el("div", null, "hc-actions", cancelBtn) : null));
      } else if (isCommitting) {
        nodes.push(el("p", "切替を確定中です。完了までそのままお待ちください。", "model-run-hold", {role: "status"}));
      } else {
        // ASR と話者分離の独立選択 + 互換時刻補正の自動選択（詳細で版確認）
        const groups = asrGroups();
        const selectorBox = el("section", null, "model-run-chooser", el("h4", "切替先の構成を選ぶ"));
        selectorBox.append(el("p",
          "ASR と話者分離を独立して選びます。候補を選んでもモデルは起動せず、切替も始まりません。",
          "hc-quiet"));

        if (candidatesError) {
          selectorBox.append(readProblem(candidatesError, null, () => load()));
        } else if (!groups.length) {
          selectorBox.append(el("p", "選択できる登録構成が見つかりません。導入先の Mac で候補の登録と承認を確認してください。", "hc-quiet"));
        } else {
          const asrSelect = el("select", null, "", {
            "aria-label": "ASR 構成の選択",
            disabled: !canOp || !switchEnabled || restoredHold || busyAction,
          }, ...groups.map(g => el("option", g.label, "", {value: g.key})));
          asrSelect.value = selectedAsrKey;
          focusTargets.asr = asrSelect;
          asrSelect.onchange = () => {
            selectedAsrKey = asrSelect.value;
            const choices = diarizerChoicesForAsr(selectedAsrKey);
            if (!choices.includes(selectedDiarizer)) selectedDiarizer = choices[0] || "none";
            plannedSwitch = null;
            feedbackMessage = "";
            renderView("asr");
          };

          const diarChoices = diarizerChoicesForAsr(selectedAsrKey);
          const diarSelect = el("select", null, "", {
            "aria-label": "話者分離方式の選択",
            disabled: !canOp || !switchEnabled || restoredHold || busyAction,
          }, ...diarChoices.map(dm => el("option", diarizerLabel(dm), "", {value: dm})));
          diarSelect.value = selectedDiarizer;
          focusTargets.diarizer = diarSelect;
          diarSelect.onchange = () => {
            selectedDiarizer = diarSelect.value;
            plannedSwitch = null;
            feedbackMessage = "";
            renderView("diarizer");
          };

          const matched = matchedCandidate();
          const appr = approvalSummary(matched);

          // 互換時刻補正を自動選択して詳細で版確認
          const alignDetails = el("details", null, "ai-progress-detail",
            el("summary", `互換時刻補正（自動選択）: ${alignerLabel(matched?.aligner)}`),
            kv([
              ["時刻補正方式", matched?.aligner?.method ? safeText(matched.aligner.method) : "なし"],
              ["時刻補正の版", matched?.aligner?.runtime_version && matched.aligner.runtime_version !== "none" ? safeText(matched.aligner.runtime_version) : "なし"],
              ["辞書", matched?.aligner?.dictionary && matched.aligner.dictionary !== "none" ? safeText(matched.aligner.dictionary) : "なし"],
              ["発言統合ルール・版", matched?.merge_rule ? `${safeText(matched.merge_rule.rule)} / 版 ${safeText(matched.merge_rule.version)}` : "未確認"],
              ["構成識別子", matched?.config_digest ? shortDigest(matched.config_digest) : "該当なし"],
            ]));

          // 差分・承認状態表示
          const targetDesc = matched
            ? `${candidateLabelText(matched)} / ${diarizerLabel(selectedDiarizer)}`
            : `未登録の組合せ（${diarizerLabel(selectedDiarizer)}）`;
          const isSameAsActive = Boolean(matched && curCfg.config_digest && matched.config_digest === curCfg.config_digest && curCfg.diarizer_mode === selectedDiarizer);

          selectorBox.append(
            el("div", null, "settings-row",
              el("div", null, "settings-head", el("label", "音声認識（ASR）", "settings-label")),
              el("div", null, "settings-input", asrSelect)),
            el("div", null, "settings-row",
              el("div", null, "settings-head", el("label", "話者分離", "settings-label")),
              el("div", null, "settings-input", diarSelect)),
            alignDetails,
            kv([
              ["現行 → 切替先", `${curSummaryText} → ${targetDesc}${isSameAsActive ? "（現行と同じ構成）" : ""}`],
              ["承認状態", el("span", null, "chips", chip(appr.label, appr.tone))],
            ]),
            ...(appr.reason ? [el("p", appr.reason, appr.ok ? "hc-quiet" : "state-note")] : []));

          if (canOp && switchEnabled && !restoredHold) {
            if (!plannedSwitch) {
              const planBtn = el("button", "切替計画を確認", "button button-primary", {
                type: "button",
                disabled: busyAction || !matched || !appr.ok || isSameAsActive || isRecovery,
                onclick: () => void requestSwitchPlan(matched),
              });
              selectorBox.append(el("div", null, "hc-actions", planBtn));
            } else {
              const reserveBtn = el("button", "切替を予約", "button button-primary", {
                type: "button",
                disabled: busyAction,
                onclick: () => void requestSwitchReserve(plannedSwitch),
              });
              focusTargets.reserve = reserveBtn;
              const cancelPlanBtn = el("button", "計画を取り消す", "button", {
                type: "button",
                disabled: busyAction,
                onclick: () => void requestSwitchCancel(plannedSwitch.operation_id),
              });
              selectorBox.append(
                el("p",
                  plannedSwitch.first_activation
                    ? "初回構成の切替計画を確認しました。予約しても録音・文字起こし・要約設定は自動で有効になりません。"
                    : "切替計画を確認しました。「切替を予約」を押すと、進行中の録音・待ち処理がすべて終わったタイミングで安全に切り替わります。",
                  "stale-band", {role: "status"}),
                el("div", null, "hc-actions", reserveBtn, cancelPlanBtn));
            }
          }
        }
        if (candidatesRead || candidatesError) nodes.push(selectorBox);
      }

      // 復帰パネル（previous がある、または要復旧時）
      const canOfferRestore = canOp && !restoredHold && (isRecovery || swStatus === "committed" || swStatus === "failed");
      if (canOfferRestore) {
        const restoreBtn = el("button", "元の構成へ復帰", "button", {
          type: "button",
          disabled: busyAction,
          onclick: () => void requestSwitchRestore(sw),
        });
        nodes.push(el("section", null, "model-run-chooser",
          el("h4", "元の構成への復帰"),
          el("p", "切替前の承認済み構成へ戻します。復帰できない場合でも訪問記録の手入力は継続できます。", "hc-quiet"),
          el("div", null, "hc-actions", restoreBtn)));
      }

      // 録音・要約設定の二重スイッチを作らず、既存事業所設定への誘導リンクのみ置く。
      const settingsLink = makeSettingsLink(onOpenSettings, "事業所の設定を開く（録音・文字起こし・要約・切替の有効設定）");
      nodes.push(el("div", null, "hc-actions",
        settingsLink,
        el("span", "構成を切り替えても、録音・文字起こし・要約の有効設定は自動で変わりません。", "hc-quiet")));

      body.replaceChildren(...nodes);
      const focusNode = (focusKey && focusTargets[focusKey]) || refreshBtn;
      restore(focusNode);
    }

    // 途中で抜けた操作は、無効にして描いたボタンを今の状態で描き直す。読み取れなかった画面はそのまま残す。
    function releaseAction() {
      if (!busyAction) return;
      busyAction = false;
      if (!readFailed && !vis.isDisposed()) renderView();
    }

    async function requestSwitchPlan(cand) {
      if (busyAction || !cand || !resolveBool(canOperate, true)) {
        if (!resolveBool(canOperate, true)) renderView();
        return;
      }
      busyAction = true;
      const expectedOffice = resolveValue(officeId);
      const myGen = generation;
      feedbackMessage = "切替計画を確認しています…";
      feedbackTone = "";
      renderView();
      try {
        const reply = await client.post("api/ops/audio.switch", {
          action: "plan",
          target_config_digest: cand.config_digest,
          target_diarizer_mode: selectedDiarizer,
          expected_version: Number.isInteger(statusData?.switch?.version) ? statusData.switch.version : 0,
        }, {signal});
        if (myGen !== generation || !vis.shown() || !officeMatches(expectedOffice, reply.data)) return;
        if (!resolveBool(canOperate, true)) {
          plannedSwitch = null;
          renderView();
          return;
        }
        if (!reply.ok) {
          plannedSwitch = null;
          feedbackMessage = reply.unknown
            ? "切替計画を確認できませんでした。最新状態を取得してやり直してください。"
            : codeText(reply.data.error);
          feedbackTone = "warn";
          renderView();
          return;
        }
        plannedSwitch = reply.data;
        feedbackMessage = "";
        feedbackTone = "";
        busyAction = false;
        renderView("reserve");
      } catch (err) {
        if (err?.name === "AbortError") return;
        if (myGen === generation) {
          feedbackMessage = "切替計画の確認に失敗しました。";
          feedbackTone = "warn";
          busyAction = false;
          renderView();
        }
      } finally {
        releaseAction();
      }
    }

    async function requestSwitchReserve(plan) {
      if (busyAction || !plan || !resolveBool(canOperate, true)) return;
      busyAction = true;
      const expectedOffice = resolveValue(officeId);
      const myGen = generation;
      feedbackMessage = "切替を予約しています…";
      feedbackTone = "";
      renderView();
      try {
        const reply = await client.post("api/ops/audio.switch", {
          action: "reserve",
          operation_id: plan.operation_id,
          expected_version: plan.expected_version,
          plan_digest: plan.plan_digest,
        }, {signal});
        if (myGen !== generation || !vis.shown() || !officeMatches(expectedOffice, reply.data)) return;
        if (!reply.ok) {
          feedbackMessage = reply.unknown
            ? "予約結果を確認できませんでした。最新状態を再取得して確認してください。"
            : codeText(reply.data.error);
          feedbackTone = "warn";
          busyAction = false;
          await load();
          return;
        }
        plannedSwitch = null;
        feedbackMessage = "切替を予約しました。録音・待ち処理がすべて終わった時点で切り替わります（現行構成は維持中）。";
        feedbackTone = "";
        busyAction = false;
        await load();
      } catch (err) {
        if (err?.name === "AbortError") return;
        if (myGen === generation) {
          feedbackMessage = "予約結果を確認できませんでした。最新状態を再取得します。";
          feedbackTone = "warn";
          busyAction = false;
          await load();
        }
      } finally {
        releaseAction();
      }
    }

    async function requestSwitchCancel(operationId) {
      if (busyAction || !operationId || !resolveBool(canOperate, true)) return;
      busyAction = true;
      const expectedOffice = resolveValue(officeId);
      const myGen = generation;
      feedbackMessage = "予約を取り消しています…";
      feedbackTone = "";
      renderView();
      try {
        const reply = await client.post("api/ops/audio.switch", {
          action: "cancel",
          operation_id: operationId,
        }, {signal});
        if (myGen !== generation || !vis.shown() || !officeMatches(expectedOffice, reply.data)) return;
        plannedSwitch = null;
        if (reply.ok) {
          feedbackMessage = "切替予約を取り消しました。現行構成を維持しています。";
          feedbackTone = "";
        } else {
          feedbackMessage = reply.unknown
            ? "取消結果を確認できませんでした。最新状態を確認してください。"
            : codeText(reply.data.error);
          feedbackTone = "warn";
        }
        busyAction = false;
        await load();
      } catch (err) {
        if (err?.name === "AbortError") return;
        if (myGen === generation) {
          feedbackMessage = "取消結果を確認できませんでした。";
          feedbackTone = "warn";
          busyAction = false;
          await load();
        }
      } finally {
        releaseAction();
      }
    }

    async function requestSwitchRestore(sw) {
      if (busyAction || !resolveBool(canOperate, true)) return;
      busyAction = true;
      const expectedOffice = resolveValue(officeId);
      const myGen = generation;
      feedbackMessage = "元の承認済み構成へ復帰しています…";
      feedbackTone = "";
      renderView();
      try {
        const bodyReq = {action: "restore"};
        if (sw?.operation_id) bodyReq.operation_id = sw.operation_id;
        if (Number.isInteger(sw?.version)) bodyReq.expected_version = sw.version;
        const reply = await client.post("api/ops/audio.switch", bodyReq, {signal});
        if (myGen !== generation || !vis.shown() || !officeMatches(expectedOffice, reply.data)) return;
        if (reply.ok) {
          feedbackMessage = "元の承認済み構成へ復帰しました。";
          feedbackTone = "";
        } else {
          feedbackMessage = reply.unknown
            ? "復帰結果を確認できませんでした。最新状態を確認してください。訪問記録の手入力は継続できます。"
            : `${codeText(reply.data.error)} 訪問記録の手入力はそのまま継続できます。`;
          feedbackTone = "warn";
        }
        busyAction = false;
        await load();
      } catch (err) {
        if (err?.name === "AbortError") return;
        if (myGen === generation) {
          feedbackMessage = "復帰結果を確認できませんでした。訪問記録の手入力は継続できます。";
          feedbackTone = "warn";
          busyAction = false;
          await load();
        }
      } finally {
        releaseAction();
      }
    }

    async function load() {
      if (!vis.shown()) return;
      vis.clearTimer();
      const myGen = ++generation;
      const expectedOffice = resolveValue(officeId);
      const read = reads.begin(() => myGen === generation && vis.shown());
      const merged = typeof combineSignals === "function"
        ? combineSignals(signal, read.signal)
        : {signal: read.signal || signal || null, release() {}};

      body.setAttribute("aria-busy", "true");
      refreshBtn.disabled = true;
      try {
        const status = await client.get("ops/audio.status", {signal: merged.signal});
        if (!read.current() || !officeMatches(expectedOffice, status)) return;
        if (!status || typeof status !== "object") throw new Error("応答を読み取れませんでした。");
        // 読取りがすべて終わるまで表示中の状態は変えない。前回の候補と承認状態は持ち越さない。
        let nextCandidates = [];
        let nextCandidatesRead = false;
        let nextCandidatesError = "";
        const takeCandidates = (reply, list) => {
          if (reply.ok && Array.isArray(list)) {
            nextCandidates = list;
            nextCandidatesRead = true;
          } else {
            nextCandidatesError = `登録構成を取得できませんでした。${codeText(reply.data?.error, "時間をおいて再読み込みしてください。")}`;
          }
        };

        // 候補は管理者を照合する切替 API から取得する。切替が無効なら、従来どおり比較有効時のみ inspect で取得。
        if (status.selected_config?.registry_broken === true) {
          nextCandidatesError = codeText("registry_corrupt");
        } else if (Array.isArray(status.candidates)) {
          takeCandidates({ok: true}, status.candidates);
        } else if (Array.isArray(status.registry?.candidates)) {
          takeCandidates({ok: true}, status.registry.candidates);
        } else if (resolveBool(canOperate, true) && status.flags?.switch_enabled === true) {
          // 予約中・確定中は選択欄を出さないので取り直さない。
          if (status.switch?.status !== "reserved" && status.switch?.status !== "committing") {
            const list = await client.post("api/ops/audio.switch", {action: "candidates"}, {signal: merged.signal});
            if (!read.current() || !officeMatches(expectedOffice, list.data)) return;
            takeCandidates(list, list.data?.candidates);
          }
        } else if (resolveBool(canOperate, true) && status.flags?.benchmark_enabled === true) {
          const insp = await client.post("api/ops/audio.runs", {action: "inspect"}, {signal: merged.signal});
          if (!read.current() || !officeMatches(expectedOffice, insp.data)) return;
          takeCandidates(insp, insp.data?.registry?.candidates);
        }
        statusData = status;
        candidates = nextCandidates;
        candidatesRead = nextCandidatesRead;
        candidatesError = nextCandidatesError;
        if (candidatesError) plannedSwitch = null;

        syncInitialSelection();
        renderView();
        if (read.current() && (status.switch?.status === "reserved" || status.switch?.status === "committing")) {
          vis.schedule(pollReservedMs, () => void load());
        }
      } catch (error) {
        if (error?.name === "AbortError" || !read.current()) return;
        if (!officeMatches(expectedOffice, null)) return;
        const msg = codeText(error?.code, "構成切替の状態を取得できませんでした。時間をおいて再読み込みしてください。");
        readFailed = true;
        body.replaceChildren(readProblem(msg, null, () => load()));
      } finally {
        merged.release();
        if (myGen === generation && !vis.isDisposed()) {
          body.removeAttribute("aria-busy");
          refreshBtn.disabled = false;
        }
      }
    }

    function selectDigest(digest) {
      pendingDigest = digest || null;
      plannedSwitch = null;
      syncInitialSelection();
      if (statusData) renderView();
    }

    refreshBtn.onclick = () => {
      plannedSwitch = null;
      feedbackMessage = "";
      void load();
    };

    return {
      node,
      box: node,
      load,
      refresh: load,
      selectDigest,
      setVisible: vis.setVisible,
      dispose: () => {
        generation++;
        reads.cancel();
        vis.dispose();
      },
      state: () => statusData,
    };
  }

  // =========================================================================
  // 統合パネル: VA17 + VA20 + VA22 をタブで連携マウント
  // =========================================================================
  function buildPanel(options = {}) {
    const {
      apiFn = null,
      postFn = null,
      csrf = null,
      canOperate = true,
      onOpenSettings = null,
      initialConfigDigest = null,
      initialTab = "status",
      isVisible = null,
      signal = null,
      officeId = null,
      pollRunningMs = DEFAULT_STATUS_POLL_MS,
    } = options;

    let activeTab = ["status", "runs", "switch"].includes(initialTab) ? initialTab : "status";
    const tabVisible = key => activeTab === key && resolveBool(isVisible, true);

    const statusPanel = createStatusPanel({
      apiFn, postFn, csrf, onOpenSettings, signal, officeId, pollRunningMs,
      isVisible: () => tabVisible("status"),
    });
    const switchPanel = createSwitchPanel({
      apiFn, postFn, csrf, canOperate, onOpenSettings, initialConfigDigest, signal, officeId,
      isVisible: () => tabVisible("switch"),
    });
    const runsPanel = createRunsPanel({
      apiFn, postFn, csrf, canOperate, signal, officeId,
      isVisible: () => tabVisible("runs"),
      onJumpToSwitch: digest => {
        switchPanel.selectDigest(digest);
        tabsView.select("switch");
      },
    });

    const panels = {status: statusPanel, runs: runsPanel, switch: switchPanel};
    function showTab(key) {
      activeTab = key;
      for (const [name, panel] of Object.entries(panels)) {
        if (name !== key) panel.setVisible(false);
      }
      return panels[key].setVisible(true);
    }
    const tabsView = tabbedPanels([
      ["status", "稼働状況", [statusPanel.node]],
      ["runs", "候補比較", [runsPanel.node]],
      ["switch", "構成切替", [switchPanel.node]],
    ], activeTab, {
      label: "訪問録音の運用管理",
      onSelect: showTab,
    });

    const node = el("section", null, "audio-ops", tabsView.node);

    async function load() {
      // Mounting a detached panel triggers its reveal read. Only refresh explicitly if already shown.
      await (showTab(activeTab) ?? panels[activeTab].load());
    }

    function dispose() {
      statusPanel.dispose();
      runsPanel.dispose();
      switchPanel.dispose();
    }

    return {
      node,
      box: node,
      statusPanel,
      runsPanel,
      switchPanel,
      select: key => tabsView.select(key),
      currentTab: () => activeTab,
      load,
      dispose,
    };
  }

  return {createStatusPanel, createRunsPanel, createSwitchPanel, buildPanel};
})();

function audioOpsStatusPanel(options = {}) {
  return _audioOpsModule.createStatusPanel(options);
}

function audioOpsRunsPanel(options = {}) {
  return _audioOpsModule.createRunsPanel(options);
}

function audioOpsSwitchPanel(options = {}) {
  return _audioOpsModule.createSwitchPanel(options);
}

function buildAudioOpsPanel(options = {}) {
  return _audioOpsModule.buildPanel(options);
}
