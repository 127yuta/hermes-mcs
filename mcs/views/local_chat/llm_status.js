"use strict";

// Keep historical HTTP responses separate from today's key and routing decisions.
const LLM_PROVIDERS = new Map([["anthropic", "Anthropic"], ["openai", "OpenAI"]]);
const LLM_CLOUD_STATES = new Map([
  ["on", "送信対象あり"], ["shadow", "並行評価"], ["off", "設定で停止"], ["dry_run", "試算のみ"],
  ["no_key", "利用可能なキーなし"], ["no_scope", "対象なし"], ["review", "施設確認が必要"],
  ["zero_cap", "上限が0のため停止"],
  ["cost_limit_required", "費用上限がなく自動送信を停止"],
  ["expired", "対象期間終了"], ["not_started", "対象期間前"], ["window_history_unverified", "費用履歴の確認が必要"],
  ["unavailable", "新規送信先なし"],
]);
const LLM_CLOUD_STOPS = new Map([
  ["paused", "送信停止"], ["auth_error", "認証で停止"], ["payment_required", "支払いの確認が必要"],
  ["account_suspected", "アカウントの確認待ち"], ["pricing_unverified", "料金の確認が必要"], ["circuit_open", "一時停止"],
]);

function llmActivityMetric(label, sample, now, endpoint) {
  const heading = el("div", null, "ai-progress-heading", el("b", label));
  const panel = el("div", null, "ai-progress-metric", heading);
  const counts = sample?.counts, keys = ["responded", "failed", "not_sent", "unknown"];
  const valid = n => Number.isFinite(n) && n > 0 && n < 253402300800;
  const down = endpoint?.down_since, success = endpoint?.last_success;
  const outage = valid(down) && down <= now && (!valid(success) || success <= down);
  if (outage) {
    heading.append(chip("接続障害の記録", "warn"));
    panel.append(el("div", postTime(down) + "以降の復旧記録なし", "ai-progress-warning"));
  } else if (valid(success) && success <= now) {
    panel.append(el("div", "最終成功 " + postTime(success), "hc-note"));
  }
  if (!valid(sample?.at) || !valid(now) || sample.at > now ||
      !keys.every(key => Number.isSafeInteger(counts?.[key]) && counts[key] >= 0)) {
    panel.append(el("div", "24時間の集計は" + acquisitionLabel("not_fetched") + "です。", "hc-quiet"));
    return panel;
  }
  const total = keys.reduce((sum, key) => sum + counts[key], 0);
  const stale = now - sample.at > 3600;
  const verdict = stale ? "古い集計" : sample.partial ? "一部集計" :
    counts.responded ? "応答あり" : counts.failed ? "通信失敗" : total ? "応答記録なし" : "通信記録なし";
  if (!outage || stale || sample.partial) {
    heading.append(chip(verdict, stale || sample.partial || counts.failed && !counts.responded ? "warn" : counts.responded ? "done" : ""));
  }
  const lines = el("div", null, "ai-progress-reasons llm-activity-counts");
  for (const [key, text] of [["responded", "応答"], ["failed", "失敗"], ["not_sent", "未送信"], ["unknown", "結果不明"]]) {
    if (counts[key] || (key === "responded" || key === "failed") && !sample.partial) {
      lines.append(el("span", text + " " + counts[key] + "件", key !== "responded" && counts[key] ? "ai-progress-warning" : ""));
    }
  }
  if (lines.children.length) panel.append(lines);
  if ((!valid(success) || success > now || outage) && valid(counts.last_response_at)) {
    panel.append(el("div", "最終応答 " + postTime(counts.last_response_at), "hc-note"));
  }
  panel.append(el("div", postTime(sample.at) + " 集計" + (sample.partial ? "（一部のみ）" : ""), "hc-quiet"));
  return panel;
}

function llmPolicySummary(policy) {
  const rows = [];
  if (!LLM_CLOUD_STATES.has(policy?.state)) return readProblem("クラウドLLMの送信設定を取得できませんでした。");
  const names = keys => (keys || []).map(name => LLM_PROVIDERS.get(name)).filter(Boolean);
  const targets = names(policy.providers), continuing = names(policy.continuing), running = names(policy.in_flight_only);
  rows.push(["MCSの新規処理", [LLM_CLOUD_STATES.get(policy.state), ...targets].join(" ・ ")]);
  if (continuing.length) rows.push(["処理中の患者コンテキスト", "開始時の送信先を継続する場合あり ・ " + continuing.join(" ・ ")]);
  if (running.length) rows.push(["患者コンテキスト", "再開は停止。実行中の処理に限り送信の可能性あり ・ " + running.join(" ・ ")]);
  if (targets.length || continuing.length || running.length) {
    const scope = policy.scope_count == null ? "全部屋" + (policy.excluded_count ? "から" + policy.excluded_count + "室を除外" : "")
      : policy.scope_count + "室を指定";
    rows.push(["設定上の範囲", scope]);
    const routeLabels = new Map([["patient_context", "患者コンテキスト"], ["reextract", "過去の投稿の再解析"],
      ["semantic_backlog", "意味解析の未処理分"]]);
    if (targets.length) rows.push(["新規処理の用途", (policy.routes || []).map(key => routeLabels.get(key)).filter(Boolean).join("・")]);
    if (Number.isSafeInteger(policy.semantic_count) && policy.semantic_count !== policy.scope_count) {
      rows.push(["意味解析の範囲", "うち" + policy.semantic_count + "室"]);
    }
  }
  const caps = [];
  for (const [key, label] of [["daily_usd", "日"], ["monthly_usd", "月"]]) {
    if (Number.isFinite(policy[key])) caps.push(label + " " + policy[key] + " USD");
    else if (policy[key] === null) caps.push(label + " 上限なし");
  }
  if (Number.isFinite(policy.window_usd)) caps.push("期間 " + policy.window_usd + " USD");
  if (Number.isSafeInteger(policy.daily_requests)) caps.push("日 " + policy.daily_requests + "件");
  const unlimited = policy.daily_usd === null && policy.monthly_usd === null && policy.window_usd === null;
  if (caps.length) rows.push(["共通の上限", el("div", null, unlimited ? "llm-limits ai-progress-warning" : "llm-limits",
    ...caps.map(t => el("span", t)))]);
  for (const [name, label] of LLM_PROVIDERS) {
    const budget = policy.provider_budgets?.[name];
    if (budget) rows.push([label + "の上限", "日 " + budget.daily_cost_limit_usd + " USD・月 " + budget.monthly_cost_limit_usd + " USD"]);
  }
  return kv(rows);
}

function llmKeyLabel(key) {
  return key === "saved" ? "登録済み" : key === "missing" ? "未登録" : key === "invalid" ? "要確認" : acquisitionLabel("not_fetched");
}

function llmProviderLine(data, name, controls) {
  const key = data.keys?.[name], stop = data.stops?.[name], counts = data.cloud?.providers?.[name];
  const tags = el("div", null, "ai-progress-heading", el("b", LLM_PROVIDERS.get(name)),
    chip(llmKeyLabel(key),
      key === "saved" ? "done" : key === "missing" ? "" : "warn"));
  const line = el("div", null, "llm-provider", tags);
  if (!data.stops) line.append(chip("停止状況を確認できません", "warn"));
  else if (stop) line.append(chip(LLM_CLOUD_STOPS.get(stop) || "停止を確認", "warn"));
  if (counts) {
    const text = "応答 " + counts.responded + "件・失敗 " + counts.failed + "件";
    line.append(el("div", text + (counts.not_sent ? "・未送信 " + counts.not_sent + "件" : ""), "hc-note"));
    if (counts.last_response_at) line.append(el("div", "最終応答 " + postTime(counts.last_response_at), "hc-quiet"));
  }
  const actions = controls.forProvider(name, key);
  if (actions) line.append(actions);
  return line;
}

function llmStatusContents(data, open, controls) {
  const metrics = el("div", null, "ai-progress-metrics",
    llmActivityMetric("ローカルLLM", data.local, data.at, data.endpoint), llmActivityMetric("クラウドLLM", data.cloud, data.at));
  const summary = el("summary", "クラウドのAPIキー登録・送信設定");
  const state = LLM_CLOUD_STATES.get(data.policy?.state);
  const stopped = [...LLM_PROVIDERS.keys()].filter(name => data.stops?.[name]).length;
  if (stopped) summary.append(chip(stopped + "社で停止", "warn"));
  else summary.append(chip(state || acquisitionLabel("not_fetched"), state ? "" : "warn"));
  if (data.policy?.continuing?.length) summary.append(chip("継続先あり"));
  if (data.policy?.in_flight_only?.length) summary.append(chip("再開は停止"));
  summary.append(el("span", null, "llm-key-overview",
    ...[...LLM_PROVIDERS].map(([name, label]) => el("span", label + " " + llmKeyLabel(data.keys?.[name])))));
  const details = el("details", null, "ai-progress-detail llm-provider-details", summary,
    el("div", null, "ai-progress-metrics", ...[...LLM_PROVIDERS.keys()].map(name => llmProviderLine(data, name, controls))),
    llmPolicySummary(data.policy),
    el("p", "応答は各集計時点までの24時間の通信記録です。現在のキーの有効性は示しません。送信時には対象範囲や費用の残額なども確認します。", "hc-quiet"));
  details.open = open;
  return [metrics, details];
}

function llmStatusPanel(current) {
  const panel = modelObservationPanel(current, {path: "ops/llm.status", title: "24時間の通信", action: "稼働状況を更新",
    loading: "通信記録を読み込んでいます…", failed: "稼働状況を取得できませんでした。「稼働状況を更新」で読み直せます。",
    tone: "llm-status", contents: (data, open) => llmStatusContents(data, open, controls),
    onFailure: () => controls.results()});
  const controls = llmKeyControls(panel);
  return panel;
}
