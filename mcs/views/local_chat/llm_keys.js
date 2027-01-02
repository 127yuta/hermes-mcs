"use strict";

// The providers and the sending settings, shown both before a key is saved and in the LLM status panel.
const LLM_PROVIDERS = new Map([["anthropic", "Anthropic"], ["openai", "OpenAI"], ["jev", "TypeSafe Jev"]]);
const LLM_JEV_STATES = new Map([
  ["eligible", "送信対象あり"], ["local", "このMacで判定"], ["inactive", "外部送信なし"],
  ["off", "意味解析の設定で停止"], ["invalid", "設定の確認が必要"], ["review", "施設確認が必要"],
  ["limit", "上限が0のため停止"], ["no_scope", "対象なし"], ["expired", "利用期限終了"],
]);
const LLM_CLOUD_STATES = new Map([
  ["on", "送信対象あり"], ["shadow", "並行評価"], ["off", "設定で停止"], ["dry_run", "試算のみ"],
  ["no_key", "利用可能なキーなし"], ["no_scope", "対象なし"], ["review", "施設確認が必要"],
  ["zero_cap", "上限が0のため停止"],
  ["cost_limit_required", "費用上限がなく自動送信を停止"],
  ["expired", "対象期間終了"], ["not_started", "対象期間前"], ["window_history_unverified", "費用履歴の確認が必要"],
  ["unavailable", "新規送信先なし"],
]);

function llmPolicySummary(policy, otherUses = {}) {
  const rows = [];
  if (!LLM_CLOUD_STATES.has(policy?.state)) return readProblem("クラウドLLMの送信設定を取得できませんでした。");
  const names = keys => (keys || []).map(name => LLM_PROVIDERS.get(name)).filter(Boolean);
  const targets = names(policy.providers), continuing = names(policy.continuing), running = names(policy.in_flight_only);
  const legacyCloud = names(Object.keys(otherUses).filter(name => name !== "jev"));
  const state = legacyCloud.length && policy.state === "no_key" ? "患者コンテキストと再解析の送信先なし" : LLM_CLOUD_STATES.get(policy.state);
  rows.push(["MCSの新規処理", ["クラウドLLM", state, ...targets].join(" ・ ")]);
  if (legacyCloud.length) rows.push(["その他の送信先", "意味解析や在宅台帳の設定により送信する場合あり ・ " + legacyCloud.join(" ・ ")]);
  if (continuing.length) rows.push(["処理中の患者コンテキスト", "開始時の送信先を継続する場合あり ・ " + continuing.join(" ・ ")]);
  if (running.length) rows.push(["患者コンテキスト", "再開は停止。実行中の処理に限り送信の可能性あり ・ " + running.join(" ・ ")]);
  const {scope_count: included, excluded_count: excluded} = policy;
  const count = n => Number.isSafeInteger(n) && n >= 0;
  const scopeKnown = count(excluded) && (included === null || count(included));
  const hasDestination = targets.length || continuing.length || running.length;
  if (hasDestination) {
    if (scopeKnown) {
      const scope = included === null ? (excluded ? "除外設定のない全チャットルーム" : "すべてのチャットルーム")
        : (excluded ? "除外後の" : "指定した") + included + "室";
      rows.push(["MCSの送信範囲", scope]);
    } else rows.push(["MCSの送信範囲", acquisitionLabel("not_fetched")]);
  }
  // A configured exclusion remains meaningful even if it removed the last destination.
  if (count(excluded) && excluded) rows.push(["除外指定", "部屋ID " + excluded + "件"]);
  if (hasDestination) {
    const routeLabels = new Map([["patient_context", "患者コンテキスト"], ["reextract", "過去の投稿の再解析"],
      ["semantic_backlog", "意味解析の未処理分"], ["homecare", "在宅台帳"]]);
    if (targets.length) rows.push(["新規処理の用途", (policy.routes || []).map(key => routeLabels.get(key)).filter(Boolean).join("・")]);
    if (policy.routes?.includes("homecare")) {
      rows.push(["在宅台帳の送信条件", "用途ごとの有効化と評価の承認が必要です。"]);
    }
    if (scopeKnown && count(policy.semantic_count) && (included === null || policy.semantic_count < included)) {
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
  const jev = policy.jev;
  if (jev) {
    const details = [LLM_JEV_STATES.get(jev.state) || "設定を確認できません"];
    if (jev.state === "eligible") {
      details.push(jev.scope_count === null ? "全チャットルーム" : `指定した${jev.scope_count}室`);
      if (jev.until) details.push("期限 " + jev.until);
    }
    if (count(jev.daily_requests) && jev.daily_requests > 0 && !["local", "off"].includes(jev.state)) {
      details.push("1日最大" + jev.daily_requests + "件");
    }
    rows.push(["Jevの意味チェック", details.join(" ・ ")]);
    if (otherUses.jev) rows.push(["Jevの品質確認", "患者コンテキストと抽出の品質確認では送信しません。"]);
  }
  return kv(rows);
}

// Only the one-time confirmation and its result stay with a panel. The value lives in an
// unnamed password field until explicit confirmation, and is sent once in a same-origin POST.
const LLM_KEY_ERRORS = new Map([
  ["key_storage_unavailable", "保存先を安全に読み取れません。Macで保存先の権限と形式を確認してください。"],
  ["key_config_unavailable", "送信先や施設の確認状況を読み取れません。設定を確認してください。"],
  ["audit_unavailable", "操作記録を残せないため、登録を中止しました。"],
  ["review_changed", "確認後に設定か登録内容が変わりました。稼働状況を更新してから確認し直してください。"],
  ["review_busy", "確認待ちの操作が多いため、しばらくしてから開いてください。"],
  ["review_expired", "確認の期限が切れたか、既に使用された確認です。稼働状況を更新してください。"],
  ["key_format", "キーの形式が合いません。提供元と、余分な空白がないかを確認してください。"],
]);

async function reviewLLMKey(preview, selected) {
  const provider = LLM_PROVIDERS.get(preview.provider);
  const replace = preview.reason !== "register", action = replace ? "変更" : "登録";
  const key = el("input", null, "", {type: "password", required: true, autocomplete: "new-password",
    spellcheck: false, autocapitalize: "none", autocorrect: "off"});
  const confirm = el("input", null, "", {type: "checkbox", required: true});
  const jev = preview.provider === "jev";
  const prefix = jev ? "" : preview.provider === "anthropic" ? "sk-ant-" : "sk-";
  const hint = (jev ? "TypeSafe Jev のキーを入力してください。" : prefix + " で始まるキーを入力してください。") +
    "接続テストは行いません。";
  const field = reviewField(provider + "のAPIキー", key, hint);
  const feedback = field.querySelector("small");
  feedback.setAttribute("role", "status");
  function formatIssue(value) {
    if (!value) return "";
    if (jev && value.startsWith("sk-")) return "他の提供元の形式です。Jevのキーを確認してください。";
    if (preview.provider === "openai" && value.startsWith("sk-ant-")) {
      return "Anthropic用の形式です。OpenAIのキーを入力してください。";
    }
    if (prefix.startsWith(value)) return "キーの先頭部分だけです。全体を入力してください。";
    if (!value.startsWith(prefix)) return provider + "のキーは " + prefix + " で始まります。";
    if (value.length > 4096) return "キーが長すぎます。キーだけをコピーしたか確認してください。";
    return /^[A-Za-z0-9._~+/-]+=*$/.test(value) ? "" : "空白や使えない文字が含まれています。";
  }
  key.oninput = () => {
    const issue = formatIssue(key.value);
    key.setCustomValidity?.(issue);
    // Never echo a fragment of the value. Do not repeat a live announcement on every keystroke.
    const accepted = jev ? "入力できる文字です。" : "形式が一致しました。";
    const text = issue || (key.value ? accepted + "未保存・接続未確認です。" : hint);
    if (feedback.textContent !== text) feedback.textContent = text;
    feedback.classList.toggle("ai-progress-warning", Boolean(issue));
  };
  const state = preview.current === "saved" ? "登録済みのキーを差し替えます" :
    preview.previous === "invalid_key" ? "一部の処理で使われる可能性があるキーを差し替えます" :
    preview.current === "invalid" ? "読み込めないキーを差し替えます" : "未登録";
  const controls = el("div", null, "llm-key-review",
    field,
    el("label", null, "hc-check", el("span", "送信先・範囲と費用を確認し、キーの" + action + "を承認します"), confirm));
  const clear = () => {key.value = ""; confirm.checked = false;};
  const dismiss = () => {clear(); key.closest?.("dialog")?.close();};
  const changed = () => {if (!selected()) dismiss();};
  const observer = typeof MutationObserver === "function" ? new MutationObserver(changed) : null;
  globalThis.addEventListener?.("pagehide", dismiss);
  globalThis.addEventListener?.("hashchange", dismiss);
  observer?.observe(document.body, {childList: true, subtree: true});
  try {
    const fields = [["現在", state]];
    const unspecified = preview.other_uses?.[preview.provider] === "unspecified";
    if (unspecified) fields.push(["保存後", "送信設定は未指定のままです。一部の処理では新しいキーで送信する場合があります。"]);
    else if (preview.previous === "invalid_key") fields.push(["保存後", "この提供元への送信をオフにします。"]);
    else if (preview.enabled === false) fields.push(["保存後", "送信はオフのままです。利用を始めるには送信をオンにします。"]);
    return await reviewAction({title: provider + "のAPIキーを" + action, fields,
      description: (preview.enabled === false && !unspecified ? "保存だけでは送信を開始しません。送信をオンにすると、" : "保存後に") +
        "患者情報が外部へ送られ、費用が発生する場合があります。" +
        (jev ? "意味チェックの設定、施設の許可と利用上限が適用されます。" :
          "在宅台帳の送信にもMCSと同じ施設確認の条件が適用されます。" +
          "キーの登録に加え、台帳の送信設定と用途ごとの有効化・評価の承認が必要です。"),
      controls: [el("strong", "保存後のMCS送信設定"), llmPolicySummary(preview.policy, preview.other_uses), controls],
      accept: action + "して保存", collect: () => {
        if (!selected() || !confirm.checked || !key.value) return null;
        const value = key.value;
        clear();
        return value;
      }});
  } finally {
    clear();
    observer?.disconnect();
    globalThis.removeEventListener?.("pagehide", dismiss);
    globalThis.removeEventListener?.("hashchange", dismiss);
  }
}

async function reviewLLMSwitch(preview, selected) {
  const label = LLM_PROVIDERS.get(preview.provider);
  const action = preview.enabled ? "送信をオンにする" : "送信をオフにする";
  const confirm = el("input", null, "", {type: "checkbox", required: true});
  const detail = preview.enabled ?
    "利用条件を満たすと、患者情報や過去の投稿が外部に送られ、費用が発生する場合があります。施設の許可や利用上限は変わりません。" :
    "この提供元への新しい送信を止めます。登録したキーは残り、すでに送った依頼の結果や費用は引き続き記録します。";
  const from = preview.previous === "unspecified" ? "未指定" : preview.previous === "invalid_key" ? "キー要確認" :
    preview.enabled ? "オフ" : "オン";
  return reviewAction({title: label + "の" + action, fields: [["送信設定", from + (preview.enabled ? " → オン" : " → オフ")]],
    description: detail + (preview.provider === "jev" ? "接続テストは行いません。支払い状況や復旧の確認は別途必要です。" :
      "自動選択では別の提供元に送る場合があります。変更後の送信先を確認してください。"),
    controls: [el("strong", "変更後のMCS送信設定"), llmPolicySummary(preview.policy, preview.other_uses),
      el("div", null, "llm-key-review", el("label", null, "hc-check",
        el("span", "送信先・範囲と費用を確認しました"), confirm))],
    accept: action, collect: () => selected() && confirm.checked || null});
}

// A return to the status panel must not offer a second write while the
// first receipt is outstanding. Keep only the ticket and fixed labels in memory.
let llmKeySession;
function llmKeyControls({selected, load, update}) {
  if (!llmKeySession?.current()) {
    const {actor, user, csrf} = hc;
    llmKeySession = {pending: new Map(), current: () => !closingSession &&
      actor === hc.actor && user === hc.user && csrf === hc.csrf};
  }
  const session = llmKeySession;
  const pending = session.pending;
  const uncertain = "今回の保存を確認できません。再送せず、Macで登録状態を確認してください。";
  const lookup = "保存結果が届いていません。キーを再送せず、今回の結果だけを確認できます。";
  const rows = new Map();
  let busy = false;
  function forProvider(provider, key, enabled, otherUses) {
    const label = LLM_PROVIDERS.get(provider);
    const known = ["saved", "missing", "invalid"].includes(key);
    if (!session.current() || !known && !pending.has(provider) && !rows.get(provider)?.status.textContent) return null;
    if (!rows.has(provider)) {
      const button = el("button", "", "button", {type: "button"});
      const turnOff = el("button", "", "button", {type: "button", hidden: true});
      const turnOn = el("button", "", "button", {type: "button", hidden: true});
      const status = el("div", "", "llm-key-status", {role: "status", tabIndex: -1});
      const row = el("div", null, "llm-key-actions", turnOff, turnOn, button, status);
      let lastSave = null;
      const show = (text, warn = false) => {
        lastSave = null;
        status.classList.toggle("ai-progress-warning", warn);
        status.textContent = text;
      };
      if (pending.has(provider)) show(pending.get(provider).blocked ? uncertain : lookup, true);
      const caption = () => {
        const {ticket, blocked} = pending.get(provider) || {};
        // If only the receipt is available, the only safe action is to read its result.
        button.hidden = blocked || (!ticket && !row.dataset.key);
        const text = ticket ? "今回の保存結果を確認" : row.dataset.key === "missing" ? "APIキーを登録" : "APIキーを変更";
        button.textContent = text;
        button.setAttribute("aria-label", label + "の" + text);
        const active = !blocked && !ticket && row.dataset.enabled;
        turnOff.hidden = !active || !(row.dataset.enabled === "true" || row.dataset.otherUses);
        turnOn.hidden = !active || row.dataset.key !== "saved" || row.dataset.enabled !== "false";
        for (const toggle of [turnOff, turnOn]) {
          toggle.textContent = toggle.hidden ? "" : toggle === turnOn ? "送信をオンにする" : "送信をオフにする";
          toggle.setAttribute("aria-label", label + "の" + toggle.textContent);
        }
      };
      const refresh = (key, enabled, otherUses) => {
        if (!lastSave) return;
        if (key !== lastSave.key || otherUses !== lastSave.otherUses ||
            (typeof lastSave.enabled === "boolean" && enabled !== lastSave.enabled)) {
          show("保存時の設定と一致しません。現在の登録状態と送信設定を確認してください。" + lastSave.audit, true);
        }
      };
      rows.set(provider, {row, actions: [button, turnOff, turnOn], caption, status, refresh});
      const run = async trigger => {
        const current = () => session === llmKeySession && session.current() && selected();
        if (busy || trigger.hidden || !current() || update.getAttribute("aria-busy") === "true") return;
        let {ticket, receipt, blocked} = pending.get(provider) || {};
        if (blocked || ticket && trigger !== button) return;
        const csrf = hc.csrf;
        const post = (step, data) => csrfPost("api/ops/llm.key." + step, {provider, ...data}, csrf);
        const refused = reply => show(LLM_KEY_ERRORS.get(reply?.data?.error) ||
          (reply.status === 403 ? "権限かログイン状態が変わりました。画面を開き直してください。" :
            "手続きを進められませんでした。稼働状況を更新してください。"), true);
        busy = update.disabled = true;
        for (const controls of rows.values()) for (const action of controls.actions) action.setAttribute("aria-disabled", "true");
        let reply, finishFocus;
        try {
          if (ticket) {
            finishFocus = watchActionFocus(button);
            show("今回の保存結果を確認しています…");
            reply = await post("result", {ticket});
            if (current() && reply.status === 403) return refused(reply);
          } else {
            show("登録状況と送信先を確認しています…");
            const switching = trigger !== button;
            const target = trigger === turnOn;
            const preview = await post("preview", switching ? {enabled: target} : {});
            if (!current()) return;
            const data = preview.data || {};
            const expected = switching ? data.reason === (target ? "enable" : "disable") && data.enabled === target :
              ["register", "replace", "repair"].includes(data.reason);
            if (!preview.ok || !expected || data.provider !== provider || !data.ticket ||
                (provider === "jev" && (typeof data.enabled !== "boolean" || !LLM_JEV_STATES.has(data.policy?.jev?.state))) ||
                !LLM_CLOUD_STATES.has(data.policy?.state)) return refused(preview);
            show("");
            let value = switching ? await reviewLLMSwitch(data, current) : await reviewLLMKey(data, current);
            if (!value || !current() || pending.has(provider)) return;
            ticket = data.ticket;
            const remaining = data.other_uses?.[provider];
            const text = switching ? (target ? "送信をオンにしました。" : "送信をオフにしました。") :
              remaining ? "キーを保存しました。送信設定は未指定です。" :
              data.enabled === false ? "キーを保存しました。送信はオフです。" : "保存済み・接続未確認。";
            receipt = {text, enabled: data.enabled, otherUses: remaining, key: switching && data.current === "invalid" ? "invalid" : "saved"};
            pending.set(provider, {ticket, receipt});
            finishFocus = watchActionFocus(trigger);
            show(switching ? "送信設定を保存しています…" : "キーを保存しています…");
            const saving = post("save", {ticket, reason: data.reason, confirm_human: true,
              ...(switching ? {} : {api_key: value})});
            value = null;
            reply = await saving;
            if (current() && !reply.ok && !reply.unknown && pending.get(provider)?.ticket === ticket) {
              pending.delete(provider);
              return refused(reply);
            }
          }
          if (!current() || pending.get(provider)?.ticket !== ticket) return;
          const state = reply.ok && reply.data.provider === provider ? reply.data.state : null;
          if (state === "saved" || state === "saved_audit_missing") {
            pending.delete(provider);
            const audit = state === "saved" ? "" : "保存後の操作記録を確認できません。";
            show(receipt.text + audit, Boolean(audit));
            lastSave = {...receipt, audit};
            await load();
          } else if (state === "rejected") {
            pending.delete(provider);
            show("保存されませんでした。最新の設定を確認してください。", true);
          } else if (state === "unverified" || reply.data.error === "review_expired") {
            pending.set(provider, {blocked: true});
            show(uncertain, true);
          } else {
            show(state === "saving" ? "まだ保存中です。少し待ってから結果を確認してください。" : lookup, true);
          }
        } finally {
          const follow = finishFocus ? finishFocus() : document.activeElement === trigger;
          busy = update.disabled = false;
          caption();
          for (const controls of rows.values()) for (const action of controls.actions) action.removeAttribute("aria-disabled");
          // A failed follow-up read shortens the page. Keep the receipt visible unless
          // the user has moved on to another control while the request was in flight.
          if (follow && current() && status.isConnected && status.textContent) {
            focusReadingStart(status, row.closest(".llm-provider") || row.closest(".card-llm-status") || row);
          }
        }
      };
      button.onclick = () => run(button);
      turnOff.onclick = () => run(turnOff);
      turnOn.onclick = () => run(turnOn);
    }
    const {row, caption, refresh} = rows.get(provider);
    if (known) refresh(key, enabled, otherUses);
    row.dataset.enabled = typeof enabled === "boolean" ? String(enabled) : "";
    row.dataset.otherUses = otherUses || "";
    row.dataset.key = known ? key : "";
    caption();
    return row;
  }
  function results() {
    const entries = [];
    for (const [provider, label] of LLM_PROVIDERS) {
      const row = forProvider(provider);
      if (row) entries.push(el("div", null, "llm-key-result", el("b", label + "のAPIキー"), row));
    }
    return entries;
  }
  return {forProvider, results};
}
