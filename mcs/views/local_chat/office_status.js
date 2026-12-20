"use strict";
// Actual daily snapshots are immutable. Unknown totals and incomplete room counts are distinct from zero.
function observedCount(value, unit = "件") {
  return Number.isSafeInteger(value) && value >= 0 ? `${value}${unit}` : acquisitionLabel("not_fetched");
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

function previousClosings(row) {
  const panel = el("div", null, "closing-versions"), tail = el("div");
  const load = async before => {
    tail.replaceChildren(el("p", "以前の版を読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const {items, next_before} = await api("ops/closing.history", {date: row.close_date, before});
      if (!panel.isConnected) return;
      if (!Array.isArray(items) || !items.length || items.some(r => r.close_date !== row.close_date || !(r.version < before))) throw new Error();
      const entries = items.map(closingEntry);
      tail.before(...entries);
      entries[0].querySelector("summary").focus();
      tail.replaceChildren();
      if (next_before) tail.append(button("さらに前の版を表示", next_before));
    } catch (error) {
      if (panel.isConnected) tail.replaceChildren(readProblem("以前の版を読み込めませんでした。", error, () => load(before)));
    }
  };
  const button = (text, before) => el("button", text, "text-button", {type: "button", onclick: () => load(before)});
  tail.append(button(`以前の版を表示（${row.revisions - 1}件）`, row.version));
  panel.append(tail);
  return panel;
}

function closingDayRow(day, row) {
  const label = el("b", dayLabel(day));
  if (!row) return el("div", null, "closing-day closing-blank", label, el("span", "記録なし", "hc-quiet"));
  const n = row.counts?.unconfirmed;
  const heading = el("summary", null, "", label, el("span", `第${row.version}版`, "hc-quiet"),
    chip(`未確認 ${observedCount(n)}`, n === 0 ? "muted" : "warn"), el("span", `未集計 ${uncountedRooms(row)}`, "hc-quiet"));
  const details = el("details", null, "closing-day", heading, closingNumbers(row));
  if (row.revisions > 1) details.append(previousClosings(row));
  return details;
}

async function showClosingHistory() {
  const current = hcScreen(); closeDetail(); markPatient(null);
  shell.heading("締めの履歴", "日ごとの集計と、締め直す前の記録を確認する");
  if (!opsAvailable()) {
    hcMain(officePage("closing", el("p", "締めの履歴は、記録操作が有効なケアボードで職員としてログインすると確認できます。", "state-note")));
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
  let turn = 0, through = today, recordedOnly = false;
  const load = async end => {
    if (!current()) return;
    const request = ++turn;
    through = end; day.value = end;
    latest.disabled = next.disabled = end === today;
    previous.disabled = end <= "0001-01-14";
    area.replaceChildren(el("p", "締めの履歴を読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const data = await api("ops/closing.history", {through: end});
      if (!current() || request !== turn) return;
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
          if (row || !recordedOnly) list.append(closingDayRow(date, row));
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
      if (current() && request === turn) area.replaceChildren(readProblem("締めの履歴を読み込めませんでした。", error, () => load(end)));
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
function fileRows(info) {
  if (info?.available !== true) return [["台帳と添付ファイルの照合", "未確認"]];
  const stamp = info.last_backup, date = /^\d{8}$/.test(stamp || "") ?
    `${stamp.slice(0, 4)}/${stamp.slice(4, 6)}/${stamp.slice(6)}` : "";
  const status = {verified: "検証記録と一致", unverified: "検証記録と照合できず"}[info.copy_state] || "検証状態は未確認";
  return [["在宅台帳の日次の写し", date ? `${date}（${status}）` : "日付未確認"],
    ["ファイル一覧のある日数", observedCount(info.days_with_content, "日")],
    ["実体がないファイル", observedCount(info.missing_content)], ["サイズが合わないファイル", observedCount(info.size_mismatch)],
    ["台帳に記載がないファイル", observedCount(info.orphan_content)]];
}

function configSummaryCard(summary, notes) {
  const NOTIFY_KIND = {slack: "Slack", discord: "Discord", lineworks: "LINE WORKS", off: "無効", configured: "設定済み"};
  const ESCALATION = {on: "有効", shadow: "比較のみ", off: "無効"};
  const CLOUD_MODE = {on: "有効", shadow: "比較のみ", dry_run: "送信せずに試すだけ"};
  const moduleNames = names => names.map(m => (hc.meta.modules || []).find(module => module.name === m)?.label || m).join("、");
  const cli = el("details", null, "system-cli",
    el("summary", "運用構成を確認・変更するコマンド"),
    el("p", "収集や通知・クラウド費用上限などの運用構成は、事業所のMacで次のコマンドから確認・変更できます。", "hc-quiet"),
    el("pre", [
      "python3 mcs/ops/mcs_setup.py settings",
      "python3 mcs/ops/mcs_setup.py check",
      "python3 mcs/ops/mcs_setup.py cloud-llm budget",
    ].join("\n")));
  if (!summary || summary.available !== true) {
    const fallbackRows = [];
    if (Number.isInteger(summary?.collection_interval_min)) fallbackRows.push(["収集間隔", `${summary.collection_interval_min}分ごと`]);
    if (Array.isArray(summary?.homecare_modules) && summary.homecare_modules.length) {
      fallbackRows.push(["有効なモジュール", moduleNames(summary.homecare_modules)]);
    }
    fallbackRows.push(["運用構成ファイル", "未取得（事業所のMacで確認してください）"]);
    return card("運用構成のサマリ", [kv(fallbackRows), cli]);
  }
  const budget = summary.cloud_llm_budget || {};
  let cloudText = "無効";
  if (budget.mode && budget.mode !== "off") {
    const parts = [];
    if (budget.daily_cost_limit_usd != null) parts.push(`日次 $${budget.daily_cost_limit_usd}`);
    if (budget.monthly_cost_limit_usd != null) parts.push(`月次 $${budget.monthly_cost_limit_usd}`);
    const mode = CLOUD_MODE[budget.mode] || "利用状態は未確認";
    cloudText = parts.length ? `${mode}（${parts.join(" / ")}）` : `${mode}（上限未設定）`;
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
    ["まとめ配信（構成）", summary.periodic_summary === true ? "有効" : summary.periodic_summary === false ? "無効" : "未確認"],
    ["クラウドLLMの費用上限", cloudText],
    ["有効なモジュール", mods],
  ];
  return card("運用構成のサマリ", [kv(rows), cli]);
}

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
  const external = {disabled: "無効", ok: "記録上は正常", degraded: "要確認", failed: "失敗"};
  const local = {missing: "記録なし", unreadable: "読み取り不可", unverified: "検証記録が一致せず", verified: "検証記録と一致"};
  const sections = el("div", null, "system-sections",
    card("データの取得", [kv([["閲覧用データの作成", snapshot], ["取得できていない患者", incomplete],
      ["未読収集の確認", Number.isFinite(operation.unread_observed_at) ? postTime(operation.unread_observed_at) : "未確認"],
      ["抽出済みの投稿", covered]])]),
    card("処理の待ち件数", [kv([["通知の待ち", queue("notify")], ["要約・意味チェックの待ち", queue("semantic_jobs")],
      ["抽出品質チェックの待ち", queue("extract_qc_jobs")], ["前回未完了の検出",
        interruptions == null ? "未確認" : `記録時点の24時間で${observedCount(interruptions)}`]])]),
    card("バックアップと添付ファイル", [kv([
      ["収集台帳の日次の写し", local[operation.backup?.local?.state] || "未確認"],
      ["外部バックアップ", external[operation.backup?.offsite_state] || "未確認"], ...fileRows(files)]),
      el("p", "日付と検証記録は台帳の写しに関する情報です。ファイル一覧だけでは添付ファイルの保存完了は確認できません。", "hc-quiet")]),
    card("この画面で使える機能", [kv([["ケアボードの常駐", hc.resident ? "有効" : "無効"],
      ["職員のログイン", hc.user ? "ログイン済み" : "なし"],
      ["スタンプ送信", hc.stamps === true ? "利用可" : "利用不可"], ["まとめ配信", hc.summary ? "有効" : "無効"],
      ["訪問ルートの計算", hc.routes ? "利用可" : "利用不可"]])]),
    configCard);
  const lines = Array.isArray(operation.lines) ? operation.lines : [];
  const details = el("details", null, "system-notes", el("summary", "運用記録の詳細"));
  if (lines.length) details.append(...lines.map(line => el("p", line)));
  else details.append(el("p", "運用記録の詳細は未取得です。", "hc-quiet"));
  return [head, sections, details];
}

async function showOfficeSystem() {
  const current = hcScreen(); closeDetail(); markPatient(null);
  shell.heading("システムの状態", "データの取得・処理待ち・バックアップを確認する");
  officeLoading("system");
  try {
    const data = await api("ops/system.status");
    if (current()) {
      const panel = el("div");
      hcMain(officePage("system", ...systemDetails(data), panel));
      if (!hc.resident || hc.user?.admin || hc.staffAdmin) loadModelPanel(panel, current);
    }
  } catch {if (current()) officeReadProblem("system");}
}

async function loadModelPanel(panel, current) {
  if (!current()) return;
  const names = {qwen: "Qwen3.5 9B", inkling: "Inkling 2 Mini SQ-10"};
  const fmt = (v, unit = "") => Number.isFinite(v) ? v.toFixed(2) + unit : "未計測";
  const gib = value => fmt(value / 1073741824, " GiB");
  const reload = () => loadModelPanel(panel, current);
  let data;
  try {data = await api("ops/model.status");}
  catch {
    if (current()) panel.replaceChildren(el("p", "ローカルAIの状態を取得できません。", "hc-quiet"));
    return;
  }
  if (!current()) return;
  const {active, job, metrics: m, results} = data;
  const running = job.state === "running";
  const message = running ? names[job.target] + " へ切替中" : data.pending ? "切替中断。Qwenへの復旧を確認してください。" :
    job.state === "failed" ? "切替に失敗しました。起動状態と空き容量を確認してください。" :
    job.state === "busy" ? "処理中のため切替を見送りました。" : names[active] || "未確認・処理中";
  const note = el("p", message);
  note.setAttribute("role", "status");
  const controls = el("div", null, "hc-actions");
  const refresh = el("button", "更新", "text-button");
  refresh.type = "button";
  refresh.onclick = reload;
  controls.append(refresh);
  if (data.enabled) for (const target of Object.keys(names)) {
    const button = el("button", names[target] + " に切替", "text-button");
    button.type = "button";
    button.disabled = running || target === active || (target === "inkling" &&
      (data.pending || active !== "qwen" || m.disk < 5368709120 || !(m.models >= 5368709120)));
    button.onclick = () => {
      const yes = el("button", "切替を実行", "text-button");
      const no = el("button", "キャンセル", "text-button");
      yes.type = no.type = "button";
      no.onclick = reload;
      yes.onclick = async () => {
        yes.disabled = no.disabled = true;
        try {
          const response = await csrfPost("api/ops/model.switch", {target, confirm: true}, hc.csrf);
          if (!response.ok) throw new Error();
          await reload();
        } catch {
          note.textContent = "受付結果を確認できません。更新して状態を確認してください。";
          controls.replaceChildren(refresh);
        }
      };
      controls.replaceChildren(el("p", names[target] + " に切替えます。読み込み中はAI処理が一時停止します。"), yes, no);
    };
    controls.append(button);
  }
  const rows = [["ホームの空き", gib(m.disk)], ["モデル保存先の空き", gib(m.models)],
    ["物理メモリ", gib(m.ram)], ["未使用メモリ（空きページ）", gib(m.free)], ["スワップ使用量", gib(m.swap)]];
  const blocks = [note, kv(rows), controls];
  if (job.audit_failed) blocks.push(el("p", "切替履歴を保存できませんでした。"));
  if (!data.enabled) blocks.push(el("p", "画面からの切替は無効です。", "hc-quiet"));
  const q = results.qwen, i = results.inkling;
  if (q && i) {
    const both = fn => [fn(q), fn(i)].join(" ／ ");
    blocks.push(el("h3", "合成データの比較"), el("p", "Qwen ／ Inkling の順。時間は通常症例のみ。", "hc-quiet"),
      kv([["評価件数", both(x => observedCount(x.n))], ["抽出エラー", both(x => observedCount(x.errors))],
        ["禁止事項違反", both(x => observedCount(x.forbidden))], ["薬剤の適合率", both(x => fmt(x.precision * 100, "%"))],
        ["薬剤の再現率", both(x => fmt(x.recall * 100, "%"))], ["処理時間の中央値", both(x => fmt(x.p50, "秒"))],
        ["処理時間の95％点", both(x => fmt(x.p95, "秒"))], ["開始・終了時の最大RSS", both(x => gib(x.rss))]]));
  } else blocks.push(el("p", "比較結果はまだ登録されていません。", "hc-quiet"));
  panel.replaceChildren(card("ローカルAI", blocks));
  if (running) setTimeout(() => {if (current() && panel.isConnected) reload();}, 3000);
}
