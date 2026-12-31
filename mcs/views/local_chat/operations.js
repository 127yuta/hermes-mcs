"use strict";
// Resident operations screen: held operational notifications are retired here, never through chat commands.
const operationKindLabels = {
  session_recovered: "収集セッションの復旧",
  session_expired: "収集セッションの期限切れ",
  update_notice: "更新のお知らせ",
  run_failed: "収集処理の失敗",
  backup_failed: "バックアップの失敗",
  restore_text_unverified: "復元後の確認",
};
const operationErrors = {
  bad_request: "対象を確かめてください。",
  unsupported_event: "この通知はこの画面では取り下げられません。",
  notification_already_issued: "通知はすでに配送処理へ入っています。",
  stale_plan: "状態が変わっています。一覧を開き直してください。",
  operation_lock_held: "収集または更新の処理中です。少し待ってからやり直してください。",
  lifecycle_operation_pending: "更新または復元の処理中です。完了後にやり直してください。",
  restore_delivery_held: "復元後の通知確認が残っているため実行できません。",
  command_id_conflict: "同じ操作番号が別の内容で使われています。",
  worker_not_stopped: "通知の送信処理を停止できていないため実行できません。",
  backup_disk_low: "バックアップに必要な空き容量が足りません。",
  result_unavailable: "台帳を読み取れません。",
  operation_failed: "操作を完了できませんでした。",
  access_log_unavailable: "操作を記録できないため実行できません。",
  admin_required: "この操作は管理者だけができます。",
  connection_lost: "サーバーに接続できませんでした。結果は一覧の再読込で確認してください。",
  error_403: "この操作は今は使えません。職員としてログインしているか確かめてください。",
};
function operationErrorText(error) {
  return operationErrors[error.message] || "操作できませんでした。状態を確かめてください。";
}
async function operationsGet(route) {
  let reply, data;
  try {reply = await workspaceFetch(route);}
  catch {throw new Error("connection_lost");}
  try {data = await reply.json();}
  catch {throw new Error("result_unavailable");}
  if (!reply.ok) throw new Error(data.error || `error_${reply.status}`);
  return data;
}
function operationKindLabel(kind) {
  return operationKindLabels[kind] || kind;
}
function operationHoldRow(item, redraw, current = () => true) {
  const row = el("article", null, "item-row operation-hold");
  const head = el("div", null, "item-row-head");
  head.append(el("b", operationKindLabel(item.kind), "item-patient"), chip("送信結果不明", "warn"));
  head.append(el("time", postTime(item.created_at), "item-time"));
  row.append(head);
  const meta = [`通知 ${item.event_id}`, `試行 ${item.attempts}回`];
  if (item.updated_at) meta.push(`保留 ${postTime(item.updated_at)}`);
  row.append(el("p", meta.join(" · "), "item-meta"));
  const note = item.retirable
    ? "実際に届いたかどうかは断定せず、運用上の保留だけを終了します。取り下げても証跡は残り、自動再送はされません。"
    : operationErrors[item.error] || "この状態はこの画面の取り下げ条件に合いません。通知の復旧手順で確認してください。";
  row.append(el("p", note, "item-reason"));
  const tools = el("div", null, "item-actions");
  if (item.retirable) {
    const button = el("button", "確認して取り下げる", "button");
    button.type = "button";
    button.onclick = () => retireOperationHold(item, button, redraw, current);
    tools.append(button);
  } else {
    tools.append(el("span", "取り下げ不可", "stamp-unavailable"));
  }
  row.append(tools);
  return row;
}
async function retireOperationHold(item, button, redraw, current = () => true) {
  const fields = [
    ["種別", operationKindLabel(item.kind)],
    ["通知", String(item.event_id)],
    ["試行", `${item.attempts}回`],
  ];
  const reason = await reviewAction({
    title: "運用通知の保留を取り下げる",
    fields,
    description: "送信済みか未送信かを断定する記録ではなく、運用上の確認理由を書いてください。",
    reason: {label: "取り下げる理由（必須）", limit: 2000},
    accept: "内容を確認",
  });
  // A cancelled review drops focus with the dialog; give it back to the row's button.
  if (!reason) {
    if (button.isConnected && current() && document.activeElement === document.body) button.focus({preventScroll: true});
    return;
  }
  if (!button.isConnected || !current()) return;
  button.disabled = true;
  const row = button.closest(".operation-hold");
  let status = row.querySelector(".operation-status");
  if (!status) {
    status = el("p", null, "state-note operation-status");
    row.append(status);
  }
  try {
    status.textContent = "状態を固定しています…";
    const preview = await opsPost("api/ops/notification-retire.preview", {event_id: item.event_id});
    if (!current()) return;
    const ok = await reviewAction({
      title: "運用上の保留を終了しますか",
      fields: [...fields, ["理由", reason]],
      description: "送信済みか未送信かは断定せず、この通知の運用上の保留だけを終了します。通知が届いていた可能性は残ります。",
      accept: "取り下げる",
    });
    if (!ok) {
      if (current()) {status.textContent = ""; button.disabled = false;}
      return;
    }
    if (!current()) return;
    status.textContent = "バックアップを作成して取り下げています…";
    const answer = await opsPost("api/ops/notification-retire.confirm", {
      command_id: preview.command_id, plan: preview.plan, reason});
    if (!current()) return;
    status.textContent = answer.receipt?.outcome === "applied"
      ? "取り下げました。配送結果は不明のまま証跡に残ります。" : "結果を確認できませんでした。";
    setTimeout(() => {if (current()) redraw();}, 1200);
  } catch (error) {
    if (!current()) return;
    status.textContent = operationErrorText(error);
    button.disabled = false;
    if (error.unknown) setTimeout(() => {if (current()) redraw();}, 2500);
  }
}
let opsScopeReturnCleanup = null;
function opsClearScopeReturn() {
  const cleanup = opsScopeReturnCleanup;
  opsScopeReturnCleanup = null;
  cleanup?.();
}
function opsSameOperator(back) {
  return Boolean(back) && !closingSession && opsAvailable() &&
    hc.user === back.user && hc.actor === back.actor &&
    hc.readOnly === back.readOnly && hc.enabled === back.enabled;
}
function opsOfferScopeReturn(back) {
  opsClearScopeReturn();
  if (!opsSameOperator(back) || hc.scope !== "all" || hc.mode !== "patients" || !back.scope || back.scope === "all") return;
  const host = hc.page?.isConnected ? hc.page : $("view-content");
  if (!host?.isConnected) return;
  const name = back.scopeName || [...($("hc-scope")?.options || [])].find(option => option.value === back.scope)?.textContent || "元の範囲";
  const restore = el("button", "範囲を元に戻す", "text-button", {type: "button"});
  restore.setAttribute("aria-label", `範囲を「${name}」に戻してMCS依頼へ戻る`);
  const banner = el("div", null, "hc-inline state-note ops-scope-return", {role: "status"},
    el("span", `範囲を「全体」に切り替えて開きました（元の範囲は「${name}」）。`), restore);
  const view = hc.view;
  const sameScreen = () => hc.view === view && hc.mode === "patients" && opsSameOperator(back);
  const stillValid = () => banner.isConnected && sameScreen() && hc.scope === "all";
  const scopeSelect = $("hc-scope");
  const dismiss = () => {if (opsScopeReturnCleanup === cleanup) opsClearScopeReturn();};
  const onScopeChange = () => {if (!stillValid()) dismiss();};
  const onVisibility = () => {if (!stillValid()) dismiss();};
  const observer = typeof MutationObserver === "function" && document.body
    ? new MutationObserver(() => {if (!stillValid()) dismiss();})
    : null;
  const cleanup = () => {
    observer?.disconnect();
    scopeSelect?.removeEventListener?.("change", onScopeChange);
    document.removeEventListener?.("visibilitychange", onVisibility);
    banner.remove();
  };
  opsScopeReturnCleanup = cleanup;
  scopeSelect?.addEventListener?.("change", onScopeChange);
  document.addEventListener?.("visibilitychange", onVisibility);
  observer?.observe(document.body, {attributes: true, attributeFilter: ["data-mode", "data-view"]});
  restore.onclick = async () => {
    if (restore.disabled) return;
    if (!stillValid()) {dismiss(); return;}
    restore.disabled = true;
    let switched = false;
    try {switched = Boolean(await applyScope(back.scope, {current: stillValid}));}
    catch (error) {
      if (stillValid()) restore.disabled = false;
      else dismiss();
      fail(error);
      return;
    }
    if (!switched) {
      if (stillValid()) restore.disabled = false;
      else dismiss();
      return;
    }
    if (!sameScreen() || hc.scope !== back.scope) {
      dismiss();
      return;
    }
    dismiss();
    await setScreen("operations", {
      opsReturn: {
        tab: "requests",
        scope: back.scope,
        user: back.user,
        actor: back.actor,
        readOnly: back.readOnly,
        enabled: back.enabled,
        filter: back.filter,
        requestId: back.requestId,
        projectId: back.projectId,
      },
    });
  };
  host.prepend(banner);
}
// Rows outside the chosen scope say so and offer switching to 全体 before opening — the same rule
// as the pharmacy cooperation screen's coopScopedOpen, kept local so this screen never depends on a module.
function opsScopedOpen(label, allowed, open, returnContext = null) {
  if (allowed) {
    const button = el("button", label, "hc-toggle", {type: "button"});
    button.onclick = open;
    return [button];
  }
  const all = el("button", "全体に切り替えて開く", "text-button", {type: "button"});
  all.onclick = async () => {
    const back = returnContext ? {
      scope: hc.scope,
      scopeName: scopeLabel(),
      user: hc.user,
      actor: hc.actor,
      readOnly: hc.readOnly,
      enabled: hc.enabled,
      ...returnContext(),
    } : null;
    if (!await applyScope("all")) return;
    await open();
    if (back) opsOfferScopeReturn(back);
  };
  return [el("span", label), el("span", "（選んだ範囲の外）", "hc-quiet"), " ", all];
}
// Cross-patient MCS requests (#467 read model). Rows keep the links a person already uses elsewhere:
// the patient opens her room, the source opens the original post. Editing stays in the patient's own panel.
function opsRequestAllRow(item, returnContext = null) {
  const rowReturn = returnContext ? () => ({...returnContext(), requestId: item.request_id, projectId: item.project_id}) : null;
  const patientBox = el("span", null, "request-patient");
  patientBox.append(...opsScopedOpen(item.patient_name || `MCS ID ${item.project_id}`,
    scopeAllowsProject(item.project_id), () => openLinkedPatient(item.project_id).catch(fail), rowReturn));
  const row = requestSummaryRow(item, patientBox);
  row.dataset.requestId = String(item.request_id);
  row.dataset.projectId = String(item.project_id);
  const tools = el("div", null, "item-actions");
  if (item.source_message_id && item.source_state !== "source_missing") {
    tools.append(...opsScopedOpen("起点の投稿を開く", scopeAllowsProject(item.project_id),
      () => openLinkedMessage(item.project_id, item.source_message_id).catch(fail), rowReturn));
  }
  if (tools.childElementCount) row.append(tools);
  return row;
}
// Filters never silently discard input: they are search conditions, not a draft. The list itself re-reads.
function opsRequestsAllCard(current, returnTarget = null) {
  const statusChoices = [["active", "未完了（受け入れ待ち・対応中）"], ["", "すべての状態"],
    ...Object.entries(requestStatuses())];
  const statusLabels = new Map(statusChoices);
  const status = pickList(statusChoices);
  const initialFilter = returnTarget?.filter || {status: "active", mine: false, assignee: ""};
  status.value = statusLabels.has(initialFilter.status) ? initialFilter.status : "active";
  const mine = el("input");
  mine.type = "checkbox";
  mine.checked = Boolean(initialFilter.mine);
  const mineLabel = el("label", null, "hc-check", mine, el("span", "自分宛てのみ"));
  const assignee = el("input");
  assignee.maxLength = 120;
  assignee.setAttribute("aria-label", "担当で絞り込み");
  assignee.placeholder = "担当で絞り込み";
  let savedAssignee = typeof initialFilter.assignee === "string" ? initialFilter.assignee : "";
  assignee.disabled = mine.checked;
  assignee.value = mine.checked ? "" : savedAssignee;
  const show = el("button", "絞り込んで表示", "button", {type: "submit"});
  const form = el("form", null, "hc-inline ops-requests-filter");
  form.append(el("span", "状態", "hc-quiet"), status, mineLabel, assignee, show);
  const filterState = el("p", "", "hc-quiet ops-filter-state", {role: "status"});
  const box = el("div");
  const inScope = careScopeGuard();
  let turn = 0;
  let filterEdits = 0;
  let applied = null;
  let pendingReturn = returnTarget?.requestId != null
    ? {requestId: returnTarget.requestId, projectId: returnTarget.projectId}
    : null;
  const currentFilter = () => ({
    status: status.value,
    mine: mine.checked,
    assignee: mine.checked ? "" : assignee.value.trim(),
  });
  const sameFilter = (a, b) => Boolean(a && b) &&
    a.status === b.status && a.mine === b.mine && a.assignee === b.assignee;
  const describeFilter = filter => {
    const parts = [statusLabels.get(filter.status) || "すべての状態"];
    if (filter.mine) parts.push("自分宛てのみ");
    else if (filter.assignee) parts.push(`担当「${filter.assignee}」`);
    return parts.join("・");
  };
  const updateFilterState = () => {
    if (!applied) {
      filterState.className = "hc-quiet ops-filter-state";
      filterState.textContent = "";
      return;
    }
    const shown = describeFilter(applied);
    if (sameFilter(applied, currentFilter())) {
      filterState.className = "hc-quiet ops-filter-state";
      filterState.textContent = `表示中の条件: ${shown}`;
    } else {
      filterState.className = "state-note ops-filter-state";
      filterState.textContent = `条件を変更しています。「絞り込んで表示」を押すと更新します（表示中: ${shown}）。`;
    }
  };
  status.onchange = () => {
    filterEdits++;
    updateFilterState();
  };
  assignee.oninput = () => {
    filterEdits++;
    if (!mine.checked) savedAssignee = assignee.value;
    updateFilterState();
  };
  mine.onchange = () => {
    filterEdits++;
    if (mine.checked) {
      savedAssignee = assignee.value;
      assignee.disabled = true;
      assignee.value = "";
    } else {
      assignee.disabled = false;
      if (!assignee.value && savedAssignee) assignee.value = savedAssignee;
    }
    updateFilterState();
  };
  const returnContext = () => ({filter: applied ? {...applied} : currentFilter()});
  const load = async () => {
    if (!current() || !inScope()) return;
    const now = ++turn;
    const requested = currentFilter();
    const targetReturn = pendingReturn;
    pendingReturn = null;
    const editTurn = filterEdits;
    const origin = document.activeElement;
    const alreadyInFilter = Boolean(origin && origin !== document.body && form.contains(origin));
    const finishFocus = targetReturn && !alreadyInFilter ? watchActionFocus(origin, {reading: true}) : null;
    let focusSettled = false;
    const settleFocus = () => {
      if (!finishFocus || focusSettled) return false;
      focusSettled = true;
      return finishFocus();
    };
    box.replaceChildren(el("p", "依頼を読み込んでいます…", "hc-quiet", {role: "status"}));
    const params = new URLSearchParams();
    if (requested.status) params.set("status", requested.status);
    if (requested.mine) params.set("mine", "1");
    else if (requested.assignee) params.set("assignee", requested.assignee);
    params.set("limit", "100");
    try {
      let data;
      try {data = await operationsGet(`api/ops/requests-all?${params}`);}
      catch (error) {
        if (turn !== now || !current() || !inScope() || !box.isConnected) return;
        if (targetReturn) pendingReturn = targetReturn;
        // operationsGet errors carry internal codes as their message; show the reader-facing text.
        box.replaceChildren(readProblem("依頼の一覧を読み込めませんでした。", {message: operationErrorText(error)}, load));
        return;
      }
      if (turn !== now || !current() || !inScope() || !box.isConnected) return;
      applied = requested;
      updateFilterState();
      const items = (data.items || []).filter(item => Number.isSafeInteger(item.project_id) && item.request_id != null);
      const nodes = [];
      let matchedRow = null;
      if (!items.length) nodes.push(el("p", "この条件の依頼はありません。", "hc-quiet"));
      for (const item of items) {
        const row = opsRequestAllRow(item, returnContext);
        if (targetReturn && item.request_id === targetReturn.requestId && item.project_id === targetReturn.projectId) {
          matchedRow = row;
        }
        nodes.push(row);
      }
      if (data.truncated) nodes.push(el("p", "100件を超えたため一部だけ表示しています。状態や担当で絞り込んでください。", "state-note"));
      let focusTarget = null;
      if (targetReturn) {
        if (matchedRow) {
          matchedRow.classList.add("register-search-hit");
          matchedRow.querySelector(".request-head")?.append(el("span", "元の依頼", "hit-reason"));
          matchedRow.tabIndex = -1;
          focusTarget = matchedRow;
        } else {
          const missing = el("p", data.truncated
            ? "元の依頼は先頭100件の範囲に見つかりませんでした。状態や担当で絞り込んで確認してください。"
            : "元の依頼は現在の条件の一覧に見つかりませんでした。状態が変わった可能性があります。",
          "state-note", {role: "status"});
          missing.tabIndex = -1;
          nodes.unshift(missing);
          focusTarget = missing;
        }
      }
      box.replaceChildren(...nodes);
      const canFocus = settleFocus();
      if (focusTarget && box.isConnected && canFocus && filterEdits === editTurn) {
        focusTarget.focus({preventScroll: true});
        focusTarget.scrollIntoView({block: "center", inline: "nearest"});
      }
    } finally {
      settleFocus();
    }
  };
  form.onsubmit = event => {event.preventDefault(); pendingReturn = null; load();};
  return {node: card("MCS依頼の一覧", [
    el("p", "すべての患者の依頼を横断で確認します。依頼の作成と編集は、患者ごとの依頼一覧から行います。", "hc-note"),
    form, filterState, box], {wide: true}), load};
}

async function showOperations(options = {}) {
  opsClearScopeReturn();
  const current = hcScreen();
  shell.heading("運用", "システム通知とMCS依頼の確認");
  const box = el("div");
  const redraw = () => showOperations().catch(fail);
  hcMain(box);
  box.replaceChildren(el("p", "読込中…", "empty"));
  const candidateReturn = options?.opsReturn;
  const validReturn = candidateReturn && opsSameOperator(candidateReturn) && candidateReturn.scope === hc.scope
    ? candidateReturn : null;
  let data = null, holdsError = null;
  if (hc.staffAdmin) {
    try {data = await operationsGet("api/ops/notification-holds");}
    catch (error) {holdsError = error;}
  }
  if (!current()) return;
  let nodes;
  if (!hc.staffAdmin) {
    nodes = [el("p", "システム通知の保留は管理者のみ確認できます。MCS依頼は「MCS依頼」タブで確認できます。", "empty")];
  } else if (holdsError) {
    nodes = [el("p", operationErrorText(holdsError), "empty state-note")];
  } else {
    const intro = el("p", "外部へ送れたか確かめられず保留されている運用通知です。患者の投稿や通知本文は表示していません。取り下げは配達済み・未配達の断定ではなく、証跡を残したまま運用上の保留を終了する操作です。", "hc-quiet");
    nodes = [intro];
    if (!data.items.length) nodes.push(el("p", "保留中の運用通知はありません。", "empty"));
    for (const item of data.items) nodes.push(operationHoldRow(item, redraw, current));
    if (data.more) nodes.push(el("p", "古い保留がさらにあります。先に表示されている20件から確認してください。", "state-note"));
  }
  const requests = opsRequestsAllCard(current, validReturn);
  // The cross-patient list reads once when its tab is first shown (on open for non-admin or a return to requests).
  let requestsStarted = false;
  const startRequests = () => {
    if (requestsStarted || !current()) return;
    requestsStarted = true;
    requests.load();
  };
  const initialTab = validReturn?.tab === "requests" || !hc.staffAdmin ? "requests" : "holds";
  const panels = tabbedPanels([
    ["holds", "システム通知の保留", [card("システム通知の保留", nodes, {wide: true})]],
    ["requests", "MCS依頼", [requests.node]],
  ], initialTab, {label: "運用の対象", onSelect: key => {if (key === "requests") startRequests();}});
  box.replaceChildren(panels.node);
  if (initialTab === "requests") startRequests();
}
hcScreens.register("operations", {label: "運用", order: 90, navGroup: "office", show: options => showOperations(options), available: () => opsAvailable(), listKind: "none"});
