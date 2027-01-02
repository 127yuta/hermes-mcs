"use strict";
// The round, the closing review and the saved record share these labels.
const recordedLabels = {confirmed: "確認済み", assigned: "担当あり", deferred: "まとめへ移動済み", external_done: "MCSの外で対応済み"};
// Actual daily snapshots are immutable. Unknown totals and incomplete room counts are distinct from zero.
function observedCount(value, unit = "件") {
  return Number.isSafeInteger(value) && value >= 0 ? `${value}${unit}` : acquisitionLabel("not_fetched");
}
function closingFields(counts = {}) {
  return [...Object.entries(recordedLabels).map(([action, name]) => [name, counts[action]]), ["未確認", counts.unconfirmed]]
    .map(([name, value]) => [name, observedCount(value)]);
}
function uncountedRooms(row) {
  return observedCount(row.uncounted_count ?? (Array.isArray(row.uncounted) ? row.uncounted.length : null), "室");
}
function closingEntry(row) {
  const record = el("details", null, "closing-entry", el("summary", `${row.close_date}　第${row.version}版`));
  record.append(closingNumbers(row));
  return record;
}
function closingNumbers(row) {
  return kv([["記録日時", postTime(row.at)], ...closingFields(row.counts || {}), ["未集計の部屋", uncountedRooms(row)]]);
}

function previousClosings(row, period) {
  const panel = el("div", null, "closing-versions"), tail = el("div");
  const current = () => period.current() && panel.isConnected;
  const load = async before => {
    if (!current()) return;
    tail.replaceChildren(el("p", "以前の版を読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const {items, next_before} = await api("ops/closing.history", {date: row.close_date, before}, {signal: period.signal});
      if (!current()) return;
      if (!Array.isArray(items) || !items.length || items.some(r => r.close_date !== row.close_date || !(r.version < before))) throw new Error();
      const entries = items.map(closingEntry);
      tail.before(...entries);
      entries[0].querySelector("summary").focus();
      tail.replaceChildren();
      if (next_before) tail.append(button("さらに前の版を表示", next_before));
    } catch (error) {
      if (current()) tail.replaceChildren(readProblem("以前の版を読み込めませんでした。", error, () => load(before)));
    }
  };
  const button = (text, before) => el("button", text, "text-button", {type: "button", onclick: () => load(before)});
  tail.append(button(`以前の版を表示（${row.revisions - 1}件）`, row.version));
  panel.append(tail);
  return panel;
}

function closingDayRow(day, row, period) {
  const label = el("b", dayLabel(day));
  if (!row) return el("div", null, "closing-day closing-blank", label, el("span", "記録なし", "hc-quiet"));
  const n = row.counts?.unconfirmed;
  const heading = el("summary", null, "", label, el("span", `第${row.version}版`, "hc-quiet"),
    chip(`未確認 ${observedCount(n)}`, n === 0 ? "muted" : "warn"), el("span", `未集計 ${uncountedRooms(row)}`, "hc-quiet"));
  const details = el("details", null, "closing-day", heading, closingNumbers(row));
  if (row.revisions > 1) details.append(previousClosings(row, period));
  return details;
}

async function showClosingHistory() {
  const current = hcScreen(); closeDetail(); markPatient(null);
  shell.heading("締めの履歴", "日ごとの集計と、締め直す前の記録を確認する");
  if (!opsAvailable()) {
    hcMain(officePage("closing", el("p", "締めの履歴は、記録操作が有効なまちそいで職員としてログインすると確認できます。", "state-note")));
    return;
  }
  const today = siteToday();
  const previous = el("button", "前の14日", "button", {type: "button"});
  const next = el("button", "次の14日", "button", {type: "button"});
  const latest = el("button", "今日まで", "button", {type: "button"});
  const day = el("input", null, "", {type: "date", max: today, value: today, required: true});
  const go = el("button", "表示", "button", {type: "submit"});
  const form = el("form", null, "closing-range", el("label", null, "", "最終日", day), go);
  const bar = el("div", null, "closing-controls", el("div", null, "closing-buttons", previous, latest, next), form);
  const area = el("div", null, "closing-calendar");
  hcMain(officePage("closing", bar, area));
  const reads = panelReads(current.signal);
  let through = today, recordedOnly = false;
  const load = async end => {
    if (!current()) return;
    const read = reads.begin(current);
    through = end; day.value = end;
    latest.disabled = next.disabled = end === today;
    previous.disabled = end <= "0001-01-14";
    area.replaceChildren(el("p", "締めの履歴を読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const data = await api("ops/closing.history", {through: end}, {signal: read.signal});
      if (!read.current()) return;
      if (!Array.isArray(data.items) || data.end !== end || !data.start || data.start > end || data.start < shiftDay(end, -13)) throw new Error();
      const byDay = new Map(data.items.map(row => [row.close_date, row]));
      const list = el("div", null, "closing-days");
      const toggle = el("input", null, "", {type: "checkbox", checked: recordedOnly});
      const count = el("p", null, "hc-quiet", {role: "status"});
      const change = () => {
        recordedOnly = toggle.checked;
        list.replaceChildren();
        let total = 0;
        for (let date = end; date >= data.start && total < 14; date = shiftDay(date, -1)) {
          total++;
          const row = byDay.get(date);
          if (row || !recordedOnly) list.append(closingDayRow(date, row, read));
        }
        count.textContent = byDay.size ? `${total}日中 ${byDay.size}日に記録` : "この期間の記録なし";
      };
      toggle.onchange = change;
      const heading = el("h2", `${dayLabel(data.start)} 〜 ${dayLabel(end)}`);
      const selection = el("label", null, "closing-toggle", toggle, "記録がある日だけ");
      const intro = el("div", null, "closing-intro", heading, count);
      const scope = data.restricted ? "投稿は締め時点の集計です。未集計は閲覧範囲のみ。" : "投稿は締め時点の集計です。";
      const options = el("div", null, "closing-options", selection, el("p", scope, "hc-quiet"));
      area.replaceChildren(intro, options, list,
        el("p", "患者の絞り込みは集計に反映されません。日付を開いて内訳を確認できます。対応が完了したかは各投稿で確認してください。", "hc-quiet"));
      change();
    } catch (error) {
      if (read.current()) area.replaceChildren(readProblem("締めの履歴を読み込めませんでした。", error, () => load(end)));
    }
  };
  previous.onclick = () => load(shiftDay(through, -14));
  next.onclick = () => {const end = shiftDay(through, 14); load(end > today ? today : end);};
  latest.onclick = () => load(today);
  form.onsubmit = event => {event.preventDefault(); if (day.value && day.value <= today) load(day.value);};
  await load(today);
}

const OPERATION_TITLES = {
  ok: "運用記録は正常", degraded: "確認が必要な項目があります", failed: "処理に失敗した記録があります",
  stale: "運用記録が古くなっています", missing: "運用記録がありません", invalid: "運用記録の内容を確認できません",
  unavailable: "運用記録を読み込めません", unknown: "現在の稼働状況は未確認です",
};
// Not read, failed to read, no copy found and a counted 0 are four different answers.
function fileRows(info) {
  if (info?.available !== true) return [["台帳と添付ファイルの照合", info?.available === false
    ? `${acquisitionLabel("fetch_failed")}（台帳か添付ファイルを読み取れません）` : acquisitionLabel("not_fetched")]];
  const absent = info.copy_state === "missing";
  const stamp = info.last_backup, date = /^\d{8}$/.test(stamp || "") ?
    `${stamp.slice(0, 4)}/${stamp.slice(4, 6)}/${stamp.slice(6)}` : "";
  const status = {verified: "検証記録と一致", unverified: "検証記録と照合できず"}[info.copy_state] || "検証状態は未確認";
  return [["在宅台帳の日次の写し", absent ? "写しが見つかりません" : date ? `${date}（${status}）` : "日付未確認"],
    ...(absent ? [] : [["ファイル一覧のある日数", observedCount(info.days_with_content, "日")]]),
    ["実体がないファイル", observedCount(info.missing_content)], ["サイズが合わないファイル", observedCount(info.size_mismatch)],
    ["台帳に記載がないファイル", observedCount(info.orphan_content)]];
}

function configSummaryCard(summary, notes) {
  const NOTIFY_KIND = {slack: "Slack", discord: "Discord", lineworks: "LINE WORKS", off: "無効", configured: "設定済み"};
  const ESCALATION = {on: "有効", shadow: "比較のみ", off: "無効"};
  const cloudModes = new Map([["auto", "自動"], ["on", "有効"], ["off", "無効"],
    ["shadow", "比較のみ"], ["dry_run", "送信せずに試すだけ"]]);
  const moduleNames = names => [...new Set(names.map(name =>
    (hc.meta.modules || []).find(module => module.name === name)?.label || "名称を確認できない機能"))].join("、");
  const cli = el("details", null, "system-cli",
    el("summary", "運用構成を確認・変更するコマンド"),
    el("p", "収集や通知・クラウド費用上限などの運用構成は、事業所のMacで次のコマンドから確認・変更できます。", "hc-quiet"),
    el("pre", [
      "python3 mcs/ops/mcs_setup.py settings",
      "python3 mcs/ops/mcs_setup.py check",
      "python3 mcs/ops/mcs_setup.py cloud-llm budget",
    ].join("\n"), "model-run-command"));
  const canCheckCloud = localAIAllowed();
  const cloudHelp = canCheckCloud
    ? el("button", "LLM稼働状況で送信先と上限を確認", "text-button", {type: "button"})
    : el("p", "送信先と適用中の上限は管理者に確認してください。", "hc-quiet");
  if (canCheckCloud) cloudHelp.onclick = () => setScreen("office", {section: "local-ai", panel: "cloud"});
  if (!summary || summary.available !== true) {
    const fallbackRows = [];
    if (Number.isInteger(summary?.collection_interval_min)) fallbackRows.push(["収集間隔", `${summary.collection_interval_min}分ごと`]);
    if (Array.isArray(summary?.homecare_modules) && summary.homecare_modules.length) {
      fallbackRows.push(["有効な機能", moduleNames(summary.homecare_modules)]);
    }
    fallbackRows.push(["運用構成ファイル", "未取得（事業所のMacで確認してください）"]);
    return card("運用構成のサマリ", [kv(fallbackRows), cloudHelp, cli]);
  }
  const budget = summary.cloud_llm_budget || {};
  // Older responses collapsed omitted fields into off/null, so neither is conclusive there.
  const defaults = Array.isArray(budget.default_caps) ? budget.default_caps : null;
  const mode = budget.mode === "off" && !defaults ? null : cloudModes.get(budget.mode);
  const caps = [];
  for (const [key, period] of [["daily_cost_limit_usd", "日次"], ["monthly_cost_limit_usd", "月次"]]) {
    const label = period + "の費用上限";
    if (Number.isFinite(budget[key])) caps.push([label, `$${budget[key]}${defaults?.includes(key) ? "（既定）" : ""}`]);
    else if (defaults && budget[key] === null) caps.push([label, "上限なし"]);
  }
  const warnCount = Number.isInteger(summary.validation_warnings) ? summary.validation_warnings : null;
  const errCount = Number.isInteger(summary.validation_errors) ? summary.validation_errors : null;
  // The check names config.json entries, which this board neither shows nor edits: the count leads, and the
  // host Mac's check command (listed in this card) names each item.
  if (errCount > 0) notes.push(`運用構成の検証でエラーが${errCount}件あります。どの項目かは、事業所のMacで構成チェック（下の「運用構成を確認・変更するコマンド」の check）を実行すると確認できます。`);
  else if (warnCount > 0) notes.push(`運用構成の検証で警告が${warnCount}件あります。どの項目かは、事業所のMacで構成チェックを実行すると確認できます。`);
  const mods = Array.isArray(summary.homecare_modules) && summary.homecare_modules.length ?
    moduleNames(summary.homecare_modules) : "未確認";
  const rows = [
    ["構成チェックのエラー", errCount == null ? "未確認" : `${errCount}件`],
    ["構成チェックの警告", warnCount == null ? "未確認" : `${warnCount}件`],
    ["収集間隔", Number.isInteger(summary.collection_interval_min) ? `${summary.collection_interval_min}分ごと` : "未確認"],
    ["通知の種別", NOTIFY_KIND[summary.notify_target_kind] || "未確認"],
    ["緊急の再確認通知", ESCALATION[summary.urgency_escalation] || "未確認"],
    ["まとめ配信（構成）", summary.periodic_summary_record_only === true ? "記録のみ" :
      summary.periodic_summary === true ? "有効" : summary.periodic_summary === false ? "無効" : "未確認"],
    ["有効な機能", mods],
    ["クラウドLLMの設定", mode || "未確認"],
    ...caps,
  ];
  return card("運用構成のサマリ", [kv(rows), cloudHelp, cli]);
}

// The people who can repair the office Mac read what stops the stamps and where to look; others read whom to ask.
function stampSystemStatus() {
  const problem = stampRestriction()?.message;
  if (!problem) return "利用可";
  const cause = canManageStampOperators() && {
    sending_disabled: "スタンプの送信が停止中か、送信に使うMCSアカウントが未設定です。",
    config_unreadable: "スタンプの送信設定を読み取れません。",
    intake_unavailable: "スタンプの受付先が見つかりません。",
  }[hc.stamps];
  return cause ? `利用不可。${cause}事業所のMacで運用構成を確認すると、直す項目が分かります（コマンドは「運用構成のサマリ」にあります）。` : problem;
}

// Every state the server reports for the road data. A map saved in the office settings also draws roads in the manual
// states, and this answer does not say whether one is saved, so the line names where to look.
const MANUAL_ROUTE = "移動時間は手入力（事業所の設定で「訪問地図」をダウンロードすると道路でも計算）";
const ROUTE_STATES = {
  ready: "端末内の道路データで計算・手入力も可",
  addresses: `住所の検索に対応・${MANUAL_ROUTE}`,
  manual: MANUAL_ROUTE,
  unconfigured: MANUAL_ROUTE,
  invalid_region: "道路データを読み取れないため停止中・手入力は可",
  legacy: "以前の形式の設定のため停止中",
};

function systemDetails(data) {
  const operation = data.operation || {}, patients = data.patients || {}, files = data.homecare_files;
  const notes = [];
  const configCard = configSummaryCard(data.config_summary, notes);
  const snapshot = Number.isFinite(data.snapshot?.generated_at) ? postTime(data.snapshot.generated_at) :
    data.snapshot_error && hc.snapshotReady !== false ? "読み取れません" : acquisitionLabel("not_fetched");
  const incomplete = Number.isInteger(patients.not_complete) && Number.isInteger(patients.total) ?
    `${observedCount(patients.not_complete)}（対象${observedCount(patients.total)}）` : "未確認";
  const recorded = Number.isFinite(operation.recorded_at);
  const captured = recorded && Number.isFinite(operation.observed_at) ?
    `${postTime(operation.recorded_at)}（${ageText(operation.observed_at - operation.recorded_at)}）` : "未確認";
  const flag = operation.status || "unknown";
  if (flag === "stale") notes.push("以下は前回記録された値です。更新後も記録が古い場合は収集処理の稼働を確認してください。");
  else if (!recorded) notes.push("運用記録から待ち件数や直近の処理結果を確認できません。時間を置いて更新してください。");
  if (patients.not_complete > 0) notes.push(`取得が完了していない患者が${patients.not_complete}件あります。投稿は各部屋の取得状況を確認してください。`);
  if (files?.missing_content > 0 || files?.size_mismatch > 0 || files?.orphan_content > 0) {
    notes.push("台帳と添付ファイルに一致しない項目があります。ファイルを削除せず、管理者に照合を依頼してください。");
  }
  // A configuration error outranks a healthy operation record in the page heading.
  const configErrors = data.config_summary?.available === true && data.config_summary.validation_errors > 0;
  const title = flag === "ok" && configErrors ? "運用構成にエラーがあります" : OPERATION_TITLES[flag] || OPERATION_TITLES.unknown;
  const head = el("section", null, "system-state", el("h2", title));
  head.dataset.tone = flag === "ok" && !notes.length ? "ok" : flag === "failed" ? "failed" : "check";
  head.append(el("p", `運用記録の日時　${captured}`));
  for (const note of notes) head.append(el("p", note));
  const coverage = operation.extraction_coverage;
  const covered = Number.isInteger(coverage?.current) && Number.isInteger(coverage?.eligible)
    ? `${coverage.current} / ${coverage.eligible}投稿${coverage.status === "stale" ? "（集計が古い）" : ""}` : "未確認";
  const queue = name => {
    const entry = operation.queues?.[name];
    if (entry?.pending == null) return "未確認";
    const age = entry.pending > 0 && Number.isFinite(entry.oldest_age_s) ? `（最も古い受付は${ageText(entry.oldest_age_s)}）` : "";
    return observedCount(entry.pending) + age;
  };
  const interruptions = operation.last_interrupt?.count_24h;
  const interruptReasons = {watchdog_exit: "制限時間超過で打ち切り", update_preempted: "更新処理による中断",
    run_lock_lost: "実行排他の喪失による中断", host_restart: "端末の再起動", unknown: "原因を特定できません"};
  const interruptionStatus = () => {
    if (interruptions == null) return "未確認";
    const count = `記録時点の24時間で${observedCount(interruptions)}`;
    const detected = operation.last_interrupt?.detected_at;
    if (!Number.isFinite(detected)) return count + (interruptions ? "（直近の時点と原因は未確認）" : "");
    const reason = interruptReasons[operation.last_interrupt?.reason] || "原因を確認できません";
    return `${count}（直近 ${postTime(detected)}・${reason}）`;
  };
  const external = {disabled: "無効", ok: "記録上は正常", degraded: "要確認", failed: "失敗"};
  const local = {missing: "記録なし", unreadable: "読み取り不可", unverified: "検証記録が一致せず", verified: "検証記録と一致"};
  const sections = el("div", null, "system-sections",
    card("データの取得", [kv([["閲覧用データの作成", snapshot], ["取得できていない患者", incomplete],
      ["未読収集の確認", Number.isFinite(operation.unread_observed_at) ? postTime(operation.unread_observed_at) : "未確認"],
      ["抽出済みの投稿", covered]])]),
    card("処理の待ち件数", [kv([["通知の待ち", queue("notify")], ["要約・意味チェックの待ち", queue("semantic_jobs")],
      ["抽出品質チェックの待ち", queue("extract_qc_jobs")], ["前回未完了の検出", interruptionStatus()]])]),
    card("バックアップと添付ファイル", [kv([
      ["収集台帳の日次の写し", local[operation.backup?.local?.state] || "未確認"],
      ["外部バックアップ", external[operation.backup?.offsite_state] || "未確認"], ...fileRows(files)]),
      el("p", "日付と検証記録は台帳の写しに関する情報です。ファイル一覧だけでは添付ファイルの保存完了は確認できません。", "hc-quiet")]),
    card("この画面で使える機能", [kv([["まちそいの常駐", hc.resident ? "有効" : "無効"],
      ["職員のログイン", hc.user ? "ログイン済み" : "なし"],
      ["スタンプ送信", stampSystemStatus()], ["まとめ配信の閲覧", hc.summary == null ? "未確認" : hc.summary ? "有効" : "無効"],
      ["訪問ルートの計算", !hc.visitMap ? "利用不可" : ROUTE_STATES[hc.routeState] || "状態を確認できません"]])]),
    configCard);
  const lines = Array.isArray(operation.lines) ? operation.lines : [];
  const details = el("details", null, "system-notes", el("summary", "運用記録の詳細"));
  if (lines.length) details.append(...lines.map(line => el("p", line)));
  else details.append(el("p", "運用記録の詳細は未取得です。", "hc-quiet"));
  return [head, sections, details];
}

async function showOfficeSystem() {
  const current = hcScreen(); closeDetail(); markPatient(null);
  shell.heading("システムの状態", "お知らせ・データの取得・処理待ち・バックアップを確認する");
  officeLoading("system");
  try {
    const data = await api("ops/system.status", undefined, {signal: current.signal});
    if (current()) {
      const models = el("div"), news = el("section", null, "card system-news", {id: "system-news", tabindex: "-1"});
      hcMain(officePage("system", news, ...systemDetails(data), models));
      news.newsShown = loadSystemNews(news, current);
      if (localAIAllowed()) showModelPanels(models, current);
    }
  } catch (error) {
    if (!current()) return;
    if (error?.status === 403) {
      hcMain(officePage("system", readProblem("現在の接続ではシステムの状態を表示できません。閲覧できる範囲を確認してください。", null, null)));
    } else officeReadProblem("system");
  }
}

// A chart is counted once. Its last stored publication and the worker's overlapping room counts
// have different units and observation times, so the latter never fills a missing patient count.
function modelProgressContents(data, open) {
  const count = n => Number.isSafeInteger(n) && n >= 0;
  const valid = n => Number.isFinite(n) && n > 0 && n < 253402300800;
  const observed = valid(data.observed_at);
  const stamp = n => valid(n) && (!observed || n <= data.observed_at) ? postTime(n) + "時点" : "時刻未取得";
  const {patients, work} = data, total = patients?.total;
  const nodes = [el("p", null, "hc-quiet ai-progress-reasons",
    el("span", "事業所全体（クラウド分を含む）"), el("span", stamp(data.snapshot_at)))];
  if (observed && valid(data.snapshot_at) && data.observed_at - data.snapshot_at > STALE_BAND_S) {
    nodes.push(el("p", `人数は${ageText(data.observed_at - data.snapshot_at)}のデータです。`, "ai-progress-warning"));
  }
  function metric(label, values, main, rows) {
    const box = el("div", null, "ai-progress-metric"), heading = el("div", null, "ai-progress-heading", el("b", label));
    box.append(heading);
    const keys = [main, ...rows.map(([key]) => key)];
    if (!keys.every(key => count(values?.[key])) || keys.reduce((sum, key) => sum + values[key], 0) !== total) {
      heading.append(chip(acquisitionLabel("not_fetched"), "warn"));
      return box;
    }
    const done = values[main], ratio = `${done} / ${total}人`;
    heading.append(el("span", null, "ai-progress-count", el("strong", done), ` / ${total}人`));
    box.append(el("progress", ratio, "", {max: total, value: done, "aria-label": label, "aria-valuetext": ratio}));
    const reasons = el("div", null, "ai-progress-reasons");
    for (const [key, name, warn] of rows) {
      if (values[key]) reasons.append(el("span", `${name} ${values[key]}人`, warn ? "ai-progress-warning" : ""));
    }
    if (reasons.children.length) box.append(reasons);
    if (main === "published" && done) {
      const sources = values.producers;
      const kinds = [["local", "ローカル"], ["cloud", "クラウド"], ["mixed", "両方"], ["unknown", "作成元不明"]];
      if (kinds.every(([key]) => count(sources?.[key])) && kinds.reduce((sum, [key]) => sum + sources[key], 0) === done) {
        const origin = el("div", null, "ai-progress-reasons ai-progress-source", el("b", "公開分の作成元"));
        for (const [key, name] of kinds) if (sources[key] || key === "local") origin.append(el("span", `${name} ${sources[key]}人`));
        box.append(origin);
      } else box.append(el("p", "公開分の作成元は未取得です。", "hc-quiet"));
    }
    return box;
  }
  if (!count(total)) nodes.push(readProblem("患者数を集計できませんでした。"));
  else if (!total) nodes.push(el("p", "集計対象の患者はいません。"));
  else nodes.push(el("div", null, "ai-progress-metrics",
    metric("投稿の解析済み", patients.posts, "complete", [
      ["pending", "解析待ち"], ["held", "再解析保留", true], ["incomplete", "取得未完了", true], ["empty", "対象投稿なし"]]),
    metric("患者コンテキスト公開済み", patients.context, "published", [
      ["partial", "一部公開"], ["in_progress", "作成途中"], ["no_record", "記録なし"],
      ["held", "保留", true], ["failed", "失敗", true], ["dependency_gap", "根拠不足", true], ["invalid", "状態不明", true]])));
  if (count(patients?.unmatched_rooms) && patients.unmatched_rooms) {
    nodes.push(el("p", `カルテを特定できない${patients.unmatched_rooms}室は人数に含めていません。`, "hc-quiet"));
  }
  const extra = el("details", null, "ai-progress-detail", {open});
  const summary = el("summary", "作成・更新の内訳と集計条件");
  extra.append(summary);
  const fields = [["complete", "完了"], ["initial_pending", "初回作成待ち"], ["delta_pending", "更新待ち"],
    ["history_pending", "過去分の解析待ち"], ["audit_pending", "根拠の照合待ち"], ["failed", "失敗"], ["invalid", "状態不明"]];
  if (["fresh", "stale"].includes(work?.state) && count(work.rooms) && fields.every(([key]) =>
      count(work.counts?.[key]) && work.counts[key] <= work.rooms)) {
    if (work.state === "stale") summary.append(chip("前回の集計が古い", "warn"));
    extra.append(el("p", `患者コンテキストの作成状況　${stamp(work.computed_at)}・${work.rooms}室`),
      kv(fields.map(([key, label]) => [label, `${work.counts[key]}室`])),
      el("p", "作業は部屋ごとに集計します。同じ部屋で複数の作業が重なることがあります。", "hc-quiet"));
  } else {
    summary.append(chip(work?.state === "missing" ? "作業集計の記録なし" : "作業集計は未取得", "warn"));
  }
  extra.append(el("p", "人数は利用中の個人カルテごとに数えます。医療者側と患者側の両方があれば1人です。" +
    (count(patients?.paired) && patients.paired ? `今回は${patients.paired}人が該当します。` : ""), "hc-quiet"),
    el("p", "投稿の解析済みは、対象の本文があり、全室で過去分の取得まで済み、解析待ちや再解析の保留がない患者です。患者コンテキストは全室の直近の記録が公開済みの患者を数えます。", "hc-quiet"),
    el("p", "作成元は公開したコンテキストの要約を作ったAIです。部屋によって違えば「両方」、確認できない部屋があれば「作成元不明」とします。", "hc-quiet"));
  return [...nodes, extra];
}

function modelObservationPanel(current, {path, title, action, loading, failed, tone, contents, onFailure}) {
  const {actor, user} = hc, update = el("button", action, "text-button", {disabled: true});
  const body = el("div", null, "ai-progress-content", {"aria-live": "polite"}, el("p", loading, "hc-quiet"));
  const box = card(title, [body], {wide: true, tone, actions: [update]});
  const selected = () => current() && !closingSession && actor === hc.actor && user === hc.user && localAIAllowed();
  const reads = panelReads(current.signal);
  let open = false;
  const replace = render => {
    const details = body.querySelector("details");
    open = details?.open ?? open;
    // Provider controls are reused, but the summary a reader reached during the read is rebuilt.
    const active = document.activeElement, held = body.contains(active);
    const onSummary = held && active === details?.querySelector("summary");
    body.replaceChildren(...render());
    if (onSummary && (document.activeElement === document.body || document.activeElement === active)) {
      return body.querySelector("summary") || update;
    }
    if (held && body.contains(active) && !active.hidden && document.activeElement === document.body) return active;
  };
  const load = async () => {
    if (!selected()) return;
    const read = reads.begin(selected);
    body.setAttribute("aria-busy", "true");
    let focusTarget;
    try {
      const data = await api(path, {}, {signal: read.signal || current.signal});
      if (read.current()) focusTarget = replace(() => contents(data, open));
    } catch {
      if (read.current()) focusTarget = replace(() => [...(onFailure?.() || []), readProblem(failed)]);
    } finally {
      if (read.current()) {
        body.removeAttribute("aria-busy");
        // A save keeps the update button disabled through the follow-up read.
        update.disabled = false;
        focusTarget?.focus({preventScroll: focusTarget !== update});
      }
    }
  };
  bindReadButton(update, load, selected);
  return {box, load, selected, update};
}

function modelProgressPanel(current) {
  return modelObservationPanel(current, {path: "ops/model.progress", title: "患者の処理状況", action: "進捗を更新",
    loading: "処理状況を読み込んでいます…", failed: "処理状況を取得できませんでした。「進捗を更新」を押してください。",
    tone: "ai-progress", contents: modelProgressContents});
}

// Why an operation did not start, or why the way back did not finish. The two unfinished records have their own state in data.
const LOCAL_AI_REASONS = {
  llm_operation_busy: "ローカルAIの比較・切替か、プログラムの更新・導入が進行中のため、始めませんでした。終わってからやり直してください。",
  llm_update_pending: "プログラムの更新か復元が終わっていないため、始めませんでした。Macの端末で mcs update status を実行して確認してください。",
  llm_ocr_running: "添付ファイルの読み取り中のため、始めませんでした。終わってからやり直してください。",
  llm_operation_unverifiable: "ほかの操作と重なっていないか確認できないため、始めませんでした。Macで ~/.mcs-llm-switch の所有者と更新の状態を確認してください。",
  llm_requests_active: "AIサーバーが処理中です。終わってからやり直してください。",
  llm_reload_pending: "AIサーバーの新しい起動設定がまだ反映されていません。Macの端末で ./install.sh を実行して反映してください。",
  llm_memory_unobservable: "メモリの状態を読み取れないため、モデルを切り替えません。時間を置いてやり直してください。",
  llm_entity_changed: "モデルのファイルか起動設定が、確認した時点から変わっています。元に戻すか、登録を確認してください。",
  llm_entity_unverified: "モデルのファイルか起動設定を確認できません。保存先の接続とファイルを確認してください。",
  llm_origin_changed: "元のモデルのファイルか起動設定が、開始時から変わっています。元に戻してから、もう一度復旧してください。",
  llm_service_unmanaged: "管理していないAIサーバーか、ポート8080を使う別のプログラムがあります。確認して終了してください。",
  llm_release_timeout: "前のモデルの終了かメモリの解放が、時間内に終わりませんでした。時間を置いて復旧してください。続くときは、Macを再起動してから復旧してください。",
  llm_release_unverified: "前のモデルが終わったことを確認できません。時間を置いて、もう一度復旧してください。",
  llm_start_failed: "モデルの起動を確認できません。時間を置いて、もう一度復旧してください。",
  llm_record_invalid: "復旧の記録を読み書きできません。Macの空き容量と ~/.mcs-llm-switch の内容を確認してください。",
};
// The comparison and the model panel, for both office screens that show them. The token is read when a request is sent.
function showModelPanels(host, current) {
  return mountLocalAI(host, current, {loadPanel: loadModelPanel, reasons: LOCAL_AI_REASONS, csrf: () => hc.csrf});
}
const modelPanelRuntimes = new WeakMap();
function modelPanelRuntime(panel) {
  let runtime = modelPanelRuntimes.get(panel);
  if (!runtime) {
    runtime = sectionRuntime({turn: 0}, "turn");
    modelPanelRuntimes.set(panel, runtime);
  }
  return runtime;
}

async function loadModelPanel(panel, current) {
  if (!current()) return;
  modelPolls.cancel(panel);
  const read = modelPanelRuntime(panel).begin(current);
  const latest = read.current;
  const merged = typeof combineSignals === "function"
    ? combineSignals(current.signal, read.signal)
    : {signal: read.signal || current.signal || null, release() {}};
  const fmt = (v, unit = "") => Number.isFinite(v) ? v.toFixed(2) + unit : "未計測";
  const gib = value => fmt(value / 1073741824, " GiB");
  const reload = () => loadModelPanel(panel, current);
  let data;
  try {data = await api("ops/model.status", {}, {signal: merged.signal});}
  catch {
    if (latest()) panel.replaceChildren(el("p", "ローカルAIの状態を取得できません。", "hc-quiet"));
    return;
  } finally {
    merged.release();
  }
  if (!latest()) return;
  const {active, job, metrics: m, results} = data;
  const modelName = id => typeof id === "string" ? id.replaceAll("-", " ").trim() : "";
  const otherPreset = data.preset && data.preset !== "inkling" ? data.preset : "";
  // While another profile is selected, the configured id is that profile's model.
  const inklingName = !otherPreset && modelName(data.models?.inkling) || "Inkling";
  const names = {qwen: modelName(data.models?.qwen) || "Qwen", inkling: otherPreset || inklingName, profile: "プロファイル"};
  // Another process is comparing or recovering: this server can neither follow nor stop it, and would refuse the rest.
  const running = job.state === "running", busy = !running && data.busy;
  if (panel.jobRunning && !running) panel.jobEnded?.();
  panel.jobRunning = running;
  const stages = {...names, compare: "集計中", restore: "開始時のモデルに復帰中"};
  const cohort = job.corpus === "extract_cases_safety_history.json" ? "安全履歴" : "通常";
  const progress = job.total ? "・" + cohort + " " + job.done + " / " + job.total + "件完了" : "";
  const reason = !running && LOCAL_AI_REASONS[job.reason] || "";
  const message = busy ? "ほかのモデル操作が進行中です。通常のAI処理は保留中です。" :
    !running && data.recovery ? "元のモデルへの復帰を確認できません。通常のAI処理は保留中です。" + reason :
    !running && data.pending ? "切替中断。Qwenへの復旧を確認してください。" + reason :
    reason ? reason :
    job.target === "check" ?
    (running ? "起動設定・容量・応答を確認中" : job.state === "ready" ? "事前確認に合格しました。" :
      "事前確認未完了。モデルファイル、空き容量、サーバーの応答を確認してください。") :
    running && job.target === "auto" ?
    (job.stopping ? "中止受付済み・復帰待ち" : "比較中　" + (stages[job.stage] || "事前確認") + progress) :
    running && job.target === "recover" ? "復旧中" :
    !running && job.state === "cancelled" ? "比較中止・復帰確認済み" :
    !running && job.target === "auto" && job.state === "failed" ? "比較未完了。以前の集計を維持しています。" :
    !running && job.target === "auto" && job.state === "ready" ? "比較完了・復帰確認済み" :
    running ? names[job.target] + " へ切替中" :
    job.state === "failed" ? "切替に失敗しました。起動状態と空き容量を確認してください。" :
    job.state === "stale" ? "切替先が変更されました。更新してモデルを確認し、もう一度操作してください。" :
    job.state === "busy" && job.reason ? "操作を始めませんでした。「更新」を押して、状態を確認してからやり直してください。" :
    job.state === "busy" ? "処理中のため切替を見送りました。" : names[active] || "未確認・処理中";
  const note = el("p", message);
  note.setAttribute("role", "status");
  const controls = el("div", null, "hc-actions");
  const refresh = el("button", "更新", "text-button");
  refresh.type = "button";
  refresh.onclick = reload;
  controls.append(refresh);
  if (running && job.target === "auto" && !job.stopping && job.stage !== "restore") {
    const stop = el("button", "比較を中止して元に戻す", "text-button");
    stop.type = "button";
    stop.onclick = async () => {
      stop.disabled = true;
      try {
        const reply = await csrfPost("api/ops/model.switch", {cancel: job.id}, hc.csrf);
        if (!reply.ok) throw new Error();
        note.textContent = "中止を受け付けました。処理中の症例が終了してから復帰します。";
      } catch {note.textContent = "中止を確認できません。更新してください。";}
    };
    controls.append(stop);
  }
  const actions = data.recovery ? {recover: "元のモデルに復旧"} :
    {qwen: names.qwen + " に切替", inkling: names.inkling + " に切替"};
  if (!data.recovery) actions.check = "事前確認";
  if (data.benchmark && !data.recovery) actions.auto = "両モデルを自動比較";
  // The way back stays open when switching from the screen is not permitted.
  if ((data.enabled || data.recovery) && !running && !busy) for (const target of Object.keys(actions)) {
    const button = el("button", actions[target], "text-button");
    button.type = "button";
    button.disabled = running || target === active || (target === "inkling" &&
      (data.pending || active !== "qwen" || m.disk < 5368709120 || !(m.models >= 5368709120)));
    if (target === "auto") button.disabled = !names[active] || data.pending ||
      !(m.disk >= 5368709120 && m.models >= 5368709120);
    button.onclick = () => {
      const yes = el("button", target === "auto" ? "比較を開始" : target === "check" ? "確認する" : "切替を実行", "text-button");
      const no = el("button", "キャンセル", "text-button");
      yes.type = no.type = "button";
      no.onclick = reload;
      yes.onclick = async () => {
        yes.disabled = no.disabled = true;
        try {
          const body = {target, confirm: true};
          if (target === "inkling" || target === "auto") body.preset = data.preset || "inkling";
          const response = await csrfPost("api/ops/model.switch", body, hc.csrf);
          if (!response.ok) throw new Error();
          await reload();
        } catch {
          note.textContent = "受付結果を確認できません。更新して状態を確認してください。";
          controls.replaceChildren(refresh);
        }
      };
      const prompt = target === "check" ? "モデルを切り替えずに、起動設定と空き容量、現在のサーバーの応答を確認します。" : target === "auto" ?
        "合成112件を各モデルで評価します。通常のAI処理を一時停止し、終了後は開始時のモデルへ戻します。数時間かかる場合があります。" :
        actions[target] + "を実行します。読み込み中はAI処理が一時停止します。";
      controls.replaceChildren(el("p", prompt), yes, no);
    };
    controls.append(button);
  }
  const rows = [["ホームの空き", gib(m.disk)], ["モデル保存先の空き", gib(m.models)],
    ["物理メモリ", gib(m.ram)], ["未使用メモリ（空きページ）", gib(m.free)], ["スワップ使用量", gib(m.swap)]];
  if (names[active]) rows.unshift(["現在のモデル", names[active]]);
  if (names[job.original]) rows.unshift(["復帰先", names[job.original]]);
  if (job.started) rows.push(["最終操作の開始", postTime(job.started)]);
  const blocks = [note];
  const mon = data.monitor;
  if (mon && !mon.unavailable) {
    const pressure = {1: "正常", 2: "警告", 4: "重大"};
    const flags = {pressure: "メモリ負荷が高い", swap: "スワップが512 MiB以上増加",
      errors: "直近の失敗・出力上限到達が10%以上", speed: "生成速度が基準より35%以上低下"};
    rows.push(["メモリプレッシャー", pressure[mon.pressure] || "未計測"],
      ["スワップ増減（最長1時間）", Number.isFinite(mon.swap_delta) ? gib(mon.swap_delta) : "未計測"],
      ["AI処理待ち（要約・品質確認）", observedCount(mon.pending)],
      ["解消までの目安", mon.eta === 0 ? "待ちなし" : mon.eta > 0 ? "約" + Math.ceil(mon.eta / 60) + "分" : "推定できません"]);
    if (mon.sampled) rows.push(["監視記録", postTime(mon.sampled)]);
    if (mon.flags.length) blocks.push(el("p", mon.flags.map(k => flags[k]).join(" ／ ")));
    if (mon.suggest) blocks.push(el("p", "通常業務への影響が続く場合はQwenへの復帰を検討してください。自動切替は行いません。"));
    const trend = el("details", null, "system-notes", el("summary", "モデル別の処理履歴"));
    for (const item of mon.series) trend.append(el("p", postTime(item.at) + "　" + item.model +
      "　" + item.n + "件　平均" + fmt(item.seconds, "秒") + "　" + fmt(item.tps, " tok/s") +
      "　失敗・上限 " + fmt(item.failure * 100, "%")));
    if (!mon.series.length) trend.append(el("p", "通常処理の記録はまだありません。"));
    const quality = el("details", null, "system-notes", el("summary", "モデル別の品質評価履歴"));
    for (const [at, model, n, errors, forbidden, recall, precision, p95] of mon.scores) {
      quality.append(el("p", postTime(at) + "　" + model + "　" + n + "件　エラー" + errors +
        "件　禁止違反" + forbidden + "件　薬剤再現率 " + fmt(recall == null ? null : recall * 100, "%") +
        "　適合率 " + fmt(precision == null ? null : precision * 100, "%") + "　P95 " + fmt(p95, "秒")));
    }
    if (!mon.scores.length) quality.append(el("p", "品質評価は未記録です。"));
    blocks.push(trend, quality);
  } else if (mon) blocks.push(el("p", "監視記録を確認できません。"));
  blocks.push(kv(rows), controls);
  if (data.enabled && !running && !busy && !data.recovery && data.profiles?.length > 1) {
    const picker = el("select");
    picker.setAttribute("aria-label", "比較・切替先のプロファイル");
    for (const id of data.profiles) {
      const option = el("option", id === "inkling" ? inklingName : id);
      option.value = id;
      picker.append(option);
    }
    picker.value = data.preset;
    const apply = el("button", "切替先に設定", "text-button");
    apply.type = "button";
    apply.disabled = picker.disabled = active !== "qwen";
    apply.onclick = async () => {
      apply.disabled = true;
      try {
        const reply = await csrfPost("api/ops/model.switch", {target: "profile", preset: picker.value, confirm: true}, hc.csrf);
        if (!reply.ok) throw new Error();
        await reload();
      } catch {note.textContent = "設定を確認できません。更新してください。";}
    };
    blocks.push(el("p", "Qwen使用中に比較・切替先を指定できます。起動は別操作です。", "hc-quiet"), picker, apply);
  }
  if (running && job.total) {
    const meter = el("progress");
    meter.max = job.total;
    meter.value = job.done;
    meter.setAttribute("aria-label", cohort + "の完了件数");
    blocks.push(meter);
  }
  if (m.disk < 5368709120 || m.models < 5368709120) blocks.push(el("p", "空き容量が5 GiB未満です。新しい比較を開始できません。"));
  if (job.audit_failed) blocks.push(el("p", "切替履歴を保存できませんでした。"));
  if (!data.enabled) blocks.push(el("p", "画面からの切替は無効です。", "hc-quiet"));
  const q = results.qwen, i = results.inkling;
  if (q && i) {
    if (results.recorded) blocks.push(el("p", "前回集計 " + postTime(results.recorded), "hc-quiet"));
    if (results.regressions) blocks.push(el("p", "要確認：" + names.inkling + "で悪化した項目 " + results.regressions + " 件"));
    const both = fn => [fn(q), fn(i)].join(" ／ ");
    blocks.push(el("h3", "合成データの比較"), el("p", "Qwen ／ " + names.inkling + " の順。時間は通常症例のみ。", "hc-quiet"),
      kv([["評価件数", both(x => observedCount(x.n))], ["抽出エラー", both(x => observedCount(x.errors))],
        ["禁止事項違反", both(x => observedCount(x.forbidden))], ["薬剤の適合率", both(x => fmt(x.precision * 100, "%"))],
        ["薬剤の再現率", both(x => fmt(x.recall * 100, "%"))], ["処理時間の中央値", both(x => fmt(x.p50, "秒"))],
        ["処理時間の95％点", both(x => fmt(x.p95, "秒"))], ["開始・終了時の最大RSS", both(x => gib(x.rss))]]));
  } else blocks.push(el("p", "比較結果はまだ登録されていません。", "hc-quiet"));
  if (data.recent?.length) {
    const history = el("details", null, "system-notes", el("summary", "最近の操作"));
    const labels = {...names, auto: "自動比較", recover: "復旧", check: "事前確認"};
    const states = {ready: "完了", failed: "失敗", cancelled: "中止", busy: "見送り", stale: "切替先変更で見送り", recovery: "要復旧"};
    for (const entry of data.recent) {
      const comparison = entry.preset === "inkling" ? inklingName : entry.preset;
      const label = entry.target === "inkling" ? comparison || "比較先モデル"
        : [labels[entry.target], comparison].filter(Boolean).join("・");
      history.append(el("p", postTime(entry.finished) + "　" + label + "　" + states[entry.state]));
    }
    blocks.push(history);
  }
  panel.replaceChildren(card("ローカルAI", blocks));
  if (running || busy || mon) {
    const poll = () => {
      if (!latest() || !panel.isConnected || !panel.contains(note)) return;
      if (!running && (panel.contains(document.activeElement) || panel.querySelector("details[open]") ||
          !controls.contains(refresh))) {
        modelPolls.after(panel, latest, 60000, poll);
        return;
      }
      reload();
    };
    modelPolls.after(panel, latest, running ? 3000 : busy ? 10000 : 60000, poll);
  }
}

function llmStatusPanel(current, onLoaded) {
  return buildLlmStatusPanel(current, {
    el, chip, postTime, acquisitionLabel, ageText, modelObservationPanel, onLoaded,
    LLM_CLOUD_STATES, LLM_PROVIDERS, llmKeyControls, llmPolicySummary,
  });
}

async function showLocalAI(options = {}) {
  const panel = typeof options?.panel === "string" && options.panel ? options.panel : null;
  if (!localAIAllowed()) return showOffice({section: "settings", deniedSection: "local-ai", panel});
  const current = hcScreen();
  closeDetail();
  markPatient(null);
  shell.heading("LLM稼働状況", "ローカルAI・クラウドLLMと患者の処理状況");
  const missingNotice = el("div", null, "local-ai-landing-notice", {hidden: true});
  const models = el("div"), progress = modelProgressPanel(current);
  const activity = llmStatusPanel(current, () => {
    if (panel === "cloud") {
      missingNotice.replaceChildren();
      missingNotice.hidden = true;
    }
  });
  const canOperateAudio = () => !hc.readOnly && (hc.resident ? hc.staffAdmin === true : staffCanManage());
  const audioOps = typeof buildAudioOpsPanel === "function" ? buildAudioOpsPanel({
    csrf: () => hc.csrf,
    canOperate: canOperateAudio,
    onOpenSettings: () => current() && setScreen("office", {section: "settings", focusSetting: "core.audio.recording_enabled"}),
    isVisible: () => current(),
    signal: current.signal,
  }) : null;
  const knownPanels = {
    "audio-ops": "訪問録音の稼働状況・比較・切替",
    models: "ローカルAI・モデルの比較と切替",
    cloud: "クラウドLLMの送信先と上限",
  };
  const showMissing = reason => {
    const focus = !cancelled;
    stopLanding();
    const back = el("button", "事業所の設定に戻る", "text-button", {
      type: "button",
      onclick: () => setScreen("office", {section: "settings"}),
    });
    const note = el("p", reason, "hc-caution", {role: "status", tabIndex: -1}, " ", back);
    missingNotice.replaceChildren(note);
    missingNotice.hidden = false;
    if (!focus) return;
    note.focus({preventScroll: true});
    note.scrollIntoView({block: "start", inline: "nearest"});
  };
  hcMain(officePage("local-ai", missingNotice, activity.box, progress.box, models, ...(audioOps ? [audioOps.node] : [])));

  let cancelled = false, applying = false, landed = null, ro = null;
  const cancelEvents = ["pointerdown", "touchstart", "wheel", "keydown", "visibilitychange"];
  const onUser = () => stopLanding();
  const onFocusIn = event => {
    if (!applying && event.target && event.target !== document.body && event.target !== landed) stopLanding();
  };
  function stopLanding() {
    if (cancelled) return;
    cancelled = true;
    ro?.disconnect();
    ro = null;
    for (const ev of cancelEvents) document.removeEventListener(ev, onUser, true);
    document.removeEventListener("focusin", onFocusIn, true);
  }
  const resolveTarget = () => {
    if (panel === "audio-ops") return audioOps?.node?.querySelector("h3") || null;
    if (panel === "models") return models.querySelector(".card")?.querySelector("h3") || models.querySelector("h3") || null;
    if (panel === "cloud") return activity.box.querySelector(".llm-provider-details")?.querySelector("summary") || null;
    return null;
  };
  const land = (isFinal = false) => {
    if (!panel || !current() || cancelled && (!isFinal || !missingNotice.hidden)) return;
    if (!Object.hasOwn(knownPanels, panel) || (panel === "audio-ops" && !audioOps)) {
      const label = knownPanels[panel] || "指定された項目";
      showMissing(`${label}を表示できません。現在の構成や利用条件を事業所の設定で確認してください。`);
      return;
    }
    const target = resolveTarget();
    if (target && target.isConnected) {
      // Once focused, the observer follows layout changes as the other panels arrive.
      if (cancelled || target === landed && ro) return;
      if (panel === "cloud") {
        const det = target.closest?.("details");
        if (det && !det.open) det.open = true;
      }
      if (!target.matches?.("summary, button, input, select, textarea, a")) target.tabIndex = -1;
      landed = target;
      applying = true;
      try {target.focus({preventScroll: true});}
      finally {applying = false;}
      target.scrollIntoView({block: "start", inline: "nearest"});
      if (!ro && typeof ResizeObserver === "function") {
        const host = hc.page?.querySelector(".office-content");
        if (host) {
          ro = new ResizeObserver(() => {
            if (cancelled || !current() || !landed?.isConnected) return stopLanding();
            if (document.activeElement === landed) landed.scrollIntoView({block: "start", inline: "nearest"});
          });
          ro.observe(host);
        }
      }
    } else if (isFinal) {
      showMissing(`${knownPanels[panel]}を表示できませんでした。状態を確認するか、事業所の設定に戻って確認してください。`);
    }
  };

  if (panel) {
    if (!Object.hasOwn(knownPanels, panel) || (panel === "audio-ops" && !audioOps)) {
      land(true);
    } else {
      for (const ev of cancelEvents) document.addEventListener(ev, onUser, {capture: true, passive: true});
      document.addEventListener("focusin", onFocusIn, {capture: true, passive: true});
      current.signal?.addEventListener("abort", stopLanding, {once: true});
      if (panel === "audio-ops") land(false);
    }
  }

  const follow = promise => promise.finally(() => {if (panel) land(false);});
  await Promise.all([
    follow(activity.load()),
    follow(progress.load()),
    follow(showModelPanels(models, current)),
    ...(audioOps ? [follow(audioOps.load())] : []),
  ]);
  if (panel) land(true);
}

officeScreens.register("closing", {label: "締めの履歴", order: 70, show: () => showClosingHistory()});
officeScreens.register("local-ai", {label: "LLM稼働状況", order: 90, show: options => showLocalAI(options), available: () => localAIAllowed(), fallback: "settings"});
officeScreens.register("system", {label: "システムの状態", order: 100, show: () => showOfficeSystem()});
