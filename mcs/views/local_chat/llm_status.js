"use strict";

// Keep historical HTTP responses separate from today's key and routing decisions.
const LLM_CLOUD_STOPS = new Map([
  ["paused", "送信停止"], ["auth_error", "認証で停止"], ["payment_required", "支払いの確認が必要"],
  ["account_suspected", "アカウントの確認待ち"], ["pricing_unverified", "料金の確認が必要"], ["circuit_open", "一時停止"],
]);

// The office screen supplies the shared reader and key controls. Keep rendering local to this panel.
function buildLlmStatusPanel(current, {
  el, chip, postTime, acquisitionLabel, ageText, modelObservationPanel, onLoaded,
  LLM_CLOUD_STATES, LLM_PROVIDERS, llmKeyControls, llmPolicySummary,
}) {
  function llmTimestamp(n) {
    return Number.isFinite(n) && n > 0 && n < 253402300800;
  }

  // Provider details and totals must show the same outcomes, including missing observations.
  function llmActivityBreakdown(sample, now, counts) {
    const outcomes = [["responded", "応答"], ["failed", "失敗"], ["not_sent", "未送信"], ["unknown", "結果不明"]];
    if (!llmTimestamp(sample?.at) || !llmTimestamp(now) || sample.at > now ||
        !outcomes.every(([key]) => Number.isSafeInteger(counts?.[key]) && counts[key] >= 0)) return null;
    const lines = el("div", null, "ai-progress-reasons llm-activity-counts");
    let total = 0;
    for (const [key, text] of outcomes) {
      total += counts[key];
      if (counts[key] || (key === "responded" || key === "failed") && !sample.partial) {
        lines.append(el("span", text + " " + counts[key] + "件", key !== "responded" && counts[key] ? "ai-progress-warning" : ""));
      }
    }
    const response = counts.last_response_at;
    const last = counts.responded && llmTimestamp(response) && response <= sample.at && response >= sample.at - 86400
      ? postTime(response) : null;
    return {lines, total, last, stale: now - sample.at > 3600};
  }

  function llmActivityMetric(label, sample, now, endpoint) {
    const heading = el("div", null, "ai-progress-heading", el("b", label));
    const panel = el("div", null, "ai-progress-metric", heading);
    const counts = sample?.counts, breakdown = llmActivityBreakdown(sample, now, counts);
    const down = endpoint?.down_since, success = endpoint?.last_success;
    const observedSuccess = llmTimestamp(success) && success <= now;
    const outage = llmTimestamp(down) && down <= now && (!observedSuccess || success <= down);
    if (outage) {
      heading.append(chip("接続障害の記録", "warn"));
      panel.append(el("div", postTime(down) + "以降の復旧記録なし", "ai-progress-warning"));
    } else if (observedSuccess) {
      panel.append(el("div", "最終成功 " + postTime(success), "hc-note"));
    }
    if (!breakdown) {
      panel.append(el("div", "24時間の集計は" + acquisitionLabel("not_fetched") + "です。", "hc-quiet"));
      return panel;
    }
    const {total, stale, last} = breakdown;
    const verdict = stale ? "古い集計" : sample.partial ? "一部集計" :
      counts.responded ? "応答あり" : counts.failed ? "通信失敗" : total ? "応答記録なし" : "通信記録なし";
    if (!outage || stale || sample.partial) {
      heading.append(chip(verdict, stale || sample.partial || counts.failed && !counts.responded ? "warn" : counts.responded ? "done" : ""));
    }
    if (breakdown.lines.children.length) panel.append(breakdown.lines);
    if ((!observedSuccess || outage) && last) panel.append(el("div", "最終応答 " + last, "hc-note"));
    panel.append(el("div", postTime(sample.at) + " 集計" + (sample.partial ? "（一部のみ）" : ""), "hc-quiet"));
    return panel;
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
    const enabled = data.enabled?.[name], otherUses = data.other_uses?.[name];
    if (otherUses) {
      tags.append(chip(otherUses === "unspecified" ? "送信設定は未指定" : "一部で送信の可能性あり", "warn"));
      line.append(el("div", name === "jev" ?
        "患者コンテキストと抽出の品質確認では送信しません。通常の意味チェックでは送信する場合があります。" :
        "患者コンテキストと再解析では送信しません。意味解析や在宅台帳では送信する場合があります。", "hc-note"));
    } else if (key === "saved") {
      const label = typeof enabled !== "boolean" ? "送信設定は未取得" :
        (stop === "paused" ? "個別設定は" : "送信") + (enabled ? "オン" : "オフ");
      tags.append(chip(label, typeof enabled === "boolean" ? "" : "warn"));
    }
    if (name === "jev") {
      line.append(el("div", (otherUses ? "" : "投稿や要約の意味チェックに使います。") + "上の通信集計には含まれません。", "hc-quiet"));
      if (stop === "paused") line.append(chip("外部AIへの送信は一括停止中", "warn"));
    } else {
      if (!data.stops) line.append(chip("停止状況を確認できません", "warn"));
      else if (stop) line.append(chip(LLM_CLOUD_STOPS.get(stop) || "停止を確認", "warn"));
      const breakdown = llmActivityBreakdown(data.cloud, data.at, counts);
      if (breakdown) {
        if (breakdown.stale || data.cloud.partial) {
          const age = breakdown.stale ? "古い集計（" + ageText(data.at - data.cloud.at) + "）" : "";
          line.append(el("div", [age, data.cloud.partial && "一部集計"].filter(Boolean).join("・"), "ai-progress-warning"));
        }
        if (breakdown.lines.children.length) line.append(breakdown.lines);
        if (breakdown.last) line.append(el("div", "最終応答 " + breakdown.last, "hc-quiet"));
      } else line.append(el("div", "通信記録は" + acquisitionLabel("not_fetched") + "です。", "hc-quiet"));
    }
    const actions = controls.forProvider(name, key, enabled, otherUses);
    if (actions) line.append(actions);
    return line;
  }

  function llmStatusContents(data, open, controls) {
    const metrics = el("div", null, "ai-progress-metrics",
      llmActivityMetric("ローカルLLM", data.local, data.at, data.endpoint), llmActivityMetric("クラウドLLM", data.cloud, data.at));
    const summary = el("summary", "クラウドのAPIキー登録・送信設定");
    const state = LLM_CLOUD_STATES.get(data.policy?.state);
    const stopped = [...LLM_PROVIDERS.keys()].filter(name => data.stops?.[name]).length;
    if (!data.stops) summary.append(chip("クラウドLLMの停止状況は未取得", "warn"));
    else if (data.stops.jev === "paused") summary.append(chip("外部AIへの送信は一括停止中", "warn"));
    else if (stopped) summary.append(chip("クラウドLLM " + stopped + "社で停止", "warn"));
    else if (Object.keys(data.other_uses || {}).length) summary.append(chip("一部で送信の可能性あり", "warn"));
    else summary.append(chip("クラウドLLM " + (state || acquisitionLabel("not_fetched")), state ? "" : "warn"));
    if (data.policy?.continuing?.length) summary.append(chip("継続先あり"));
    if (data.policy?.in_flight_only?.length) summary.append(chip("再開は停止"));
    summary.append(el("span", null, "llm-key-overview",
      ...[...LLM_PROVIDERS].map(([name, label]) => {
        const key = data.keys?.[name], enabled = data.enabled?.[name];
        const suffix = data.other_uses?.[name] === "unspecified" ? "・送信設定は未指定" :
          key !== "saved" ? "" : enabled === false ? "・送信オフ" :
          enabled === true ? "・送信オン" : "・送信設定は未取得";
        return el("span", label + " " + llmKeyLabel(key) + suffix);
      })));
    const details = el("details", null, "ai-progress-detail llm-provider-details", summary,
      el("div", null, "ai-progress-metrics", ...[...LLM_PROVIDERS.keys()].map(name => llmProviderLine(data, name, controls))),
      llmPolicySummary(data.policy, data.other_uses),
      el("p", "応答は各集計時点までの24時間の通信記録です。現在のキーの有効性は示しません。送信時には対象範囲や費用の残額なども確認します。", "hc-quiet"));
    details.open = open;
    return [metrics, details];
  }

  const panel = modelObservationPanel(current, {path: "ops/llm.status", title: "24時間の通信", action: "稼働状況を更新",
    loading: "通信記録を読み込んでいます…", failed: "稼働状況を取得できませんでした。「稼働状況を更新」を押してください。",
    tone: "llm-status", contents: (data, open) => {
      const nodes = llmStatusContents(data, open, controls);
      onLoaded?.();
      return nodes;
    },
    onFailure: () => controls.results()});
  const controls = llmKeyControls(panel);
  return panel;
}
