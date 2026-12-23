"use strict";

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
  const prefix = preview.provider === "anthropic" ? "sk-ant-" : "sk-";
  const hint = prefix + " で始まるキーを入力してください。接続テストは行いません。";
  const field = reviewField(provider + "のAPIキー", key, hint);
  const feedback = field.querySelector("small");
  feedback.setAttribute("role", "status");
  function formatIssue(value) {
    if (!value) return "";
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
    const text = issue || (key.value ? "形式が一致しました。未保存・接続未確認です。" : hint);
    if (feedback.textContent !== text) feedback.textContent = text;
    feedback.classList.toggle("ai-progress-warning", Boolean(issue));
  };
  const state = preview.current === "saved" ? "登録済みのキーを差し替えます" :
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
    return await reviewAction({title: provider + "のAPIキーを" + action, fields: [["現在", state]],
      description: "保存後に患者情報が外部へ送られ、費用が発生する場合があります。在宅台帳はMCSの施設確認とは別に、キーの登録だけでクラウドを利用できます。",
      controls: [el("strong", "保存後のMCS送信設定"), llmPolicySummary(preview.policy), controls],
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

function llmKeyControls({selected, load, update}) {
  const rows = new Map();
  let busy = false;
  function forProvider(provider, key) {
    const label = LLM_PROVIDERS.get(provider);
    const known = ["saved", "missing", "invalid"].includes(key);
    if (!known && !rows.get(provider)?.status.textContent) return null;
    if (!rows.has(provider)) {
      const button = el("button", "", "button", {type: "button"});
      const status = el("div", "", "llm-key-status", {role: "status", tabIndex: -1});
      const row = el("div", null, "llm-key-actions", button, status);
      let ticket = null, blocked = false;
      const show = (text, warn = false) => {
        status.classList.toggle("ai-progress-warning", warn);
        status.textContent = text;
      };
      const caption = () => {
        // If only the receipt is available, the only safe action is to read its result.
        button.hidden = blocked || (!ticket && !row.dataset.key);
        const text = ticket ? "今回の保存結果を確認" : row.dataset.key === "missing" ? "APIキーを登録" : "APIキーを変更";
        button.textContent = text;
        button.setAttribute("aria-label", label + "の" + text);
      };
      rows.set(provider, {row, button, caption, status});
      button.onclick = async () => {
        if (busy || button.hidden || !selected() || update.getAttribute("aria-busy") === "true") return;
        const csrf = hc.csrf, current = () => selected() && csrf === hc.csrf;
        const post = (step, data) => csrfPost("api/ops/llm.key." + step, {provider, ...data}, csrf);
        const refused = reply => show(LLM_KEY_ERRORS.get(reply.data.error) ||
          (reply.status === 403 ? "権限かログイン状態が変わりました。画面を開き直してください。" :
            "手続きを進められませんでした。稼働状況を更新してください。"), true);
        busy = update.disabled = true;
        for (const controls of rows.values()) controls.button.setAttribute("aria-disabled", "true");
        let reply, finishFocus;
        try {
          if (ticket) {
            finishFocus = watchActionFocus(button);
            show("今回の保存結果を確認しています…");
            reply = await post("result", {ticket});
            if (current() && reply.status === 403) return refused(reply);
          } else {
            show("登録状況と送信先を確認しています…");
            const preview = await post("preview", {});
            if (!current()) return;
            const data = preview.data;
            if (!preview.ok || data.provider !== provider || !data.ticket || !LLM_CLOUD_STATES.has(data.policy?.state) ||
                !["register", "replace", "repair"].includes(data.reason)) return refused(preview);
            show("");
            let value = await reviewLLMKey(data, current);
            if (!value || !current()) return;
            ticket = data.ticket;
            finishFocus = watchActionFocus(button);
            show("キーを保存しています…");
            const saving = post("save", {ticket, api_key: value, reason: data.reason, confirm_human: true});
            value = null;
            reply = await saving;
            if (current() && !reply.ok && !reply.unknown) {ticket = null; return refused(reply);}
          }
          if (!current()) return;
          const state = reply.ok && reply.data.provider === provider ? reply.data.state : null;
          if (state === "saved" || state === "saved_audit_missing") {
            ticket = null;
            show("保存済み・接続未確認。" + (state === "saved" ? "次の通信後に応答を確認できます。" : "保存後の操作記録を確認できません。"),
              state !== "saved");
            await load();
          } else if (state === "rejected") {
            ticket = null;
            show("保存されませんでした。最新の設定を確認してください。", true);
          } else if (state === "unverified" || reply.data.error === "review_expired") {
            show("今回の保存を確認できません。再送せず、Macで登録状態を確認してください。", true);
            blocked = true;
          } else {
            show(state === "saving" ? "まだ保存中です。少し待ってから結果を確認してください。" :
              "保存結果が届いていません。キーを再送せず、今回の結果だけを確認できます。", true);
          }
        } finally {
          const follow = finishFocus ? finishFocus() : document.activeElement === button;
          busy = update.disabled = false;
          caption();
          for (const controls of rows.values()) controls.button.removeAttribute("aria-disabled");
          // A failed follow-up read shortens the page. Keep the receipt visible unless
          // the user has moved on to another control while the request was in flight.
          if (follow && current() && status.isConnected && status.textContent) {
            focusReadingStart(status, row.closest(".llm-provider") || row.closest(".card-llm-status") || row);
          }
        }
      };
    }
    const {row, caption} = rows.get(provider);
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
