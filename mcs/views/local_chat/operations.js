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
  cursor_scope_or_generation_changed: "一覧の基準が変わりました。最初から読み込み直してください。",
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
  offerRoomScopeReturn(back, {
    listName: "MCS依頼", className: "ops-scope-return", sameOperator: () => opsSameOperator(back),
    returnToList: allowFocus => setScreen("operations", {opsReturn: {...back, allowFocus}}),
  });
}
// A room has no hc.page until an editor opens. Its return must survive panel changes and cancelled edits.
function offerRoomScopeReturn(back, {listName, className, sameOperator, returnToList}) {
  const changedScope = hc.scope !== back.scope;
  if (changedScope && hc.scope !== "all") return;
  const sameScreen = hcViewReads.follow(() => sameOperator() && hc.mode === "patients" && hc.patientView === "mcs");
  const sameReader = postReadGuard();
  const sameRoom = () => sameScreen() && sameReader() && inCurrentChannel(back.projectId);
  // The timeline scrolls to the newest post. Keep the ordinary return beside the room actions.
  const host = changedScope ? $("view-content") : $("heading-actions");
  if (!host?.isConnected || !sameRoom()) return;
  opsClearScopeReturn();
  const restore = el("button", changedScope ? "範囲を元に戻す" : `${listName}の一覧に戻る`,
    changedScope ? "text-button" : "chip chip-link", {type: "button"});
  const banner = el("div", null, `hc-inline ${className}`, {role: "status"});
  if (changedScope) {
    restore.setAttribute("aria-label", `範囲を「${back.scopeName}」に戻して${listName}へ戻る`);
    banner.append(el("span", `範囲を「全体」に切り替えて開きました（元の範囲は「${back.scopeName}」）。`, "state-note"));
  }
  banner.append(restore);
  const stillValid = () => banner.isConnected && sameRoom();
  const scopeSelect = $("hc-scope");
  const dismiss = () => {if (opsScopeReturnCleanup === cleanup) opsClearScopeReturn();};
  const checkReturn = () => {if (!stillValid()) dismiss();};
  const observer = typeof MutationObserver === "function" ? new MutationObserver(checkReturn) : null;
  const cleanup = () => {
    observer?.disconnect();
    scopeSelect?.removeEventListener?.("change", checkReturn);
    document.removeEventListener?.("visibilitychange", checkReturn);
    banner.remove();
  };
  opsScopeReturnCleanup = cleanup;
  scopeSelect?.addEventListener?.("change", checkReturn);
  document.addEventListener?.("visibilitychange", checkReturn);
  observer?.observe(document.body, {attributes: true, attributeFilter: ["data-mode", "data-view"]});
  observer?.observe($("patient-name"), {childList: true});
  observer?.observe($("hc-account-name"), {childList: true});
  restore.onclick = async () => {
    if (restore.disabled) return;
    if (!stillValid()) {dismiss(); return;}
    restore.disabled = true;
    try {
      let allowFocus = true;
      if (changedScope) {
        const finish = watchActionFocus(document.activeElement, {reading: true});
        try {if (!await applyScope(back.scope, {current: stillValid})) return;}
        finally {allowFocus = finish();}
      }
      // Installing the old scope can clear the room and its reader on the patient states panel.
      if (sameScreen() && hc.scope === back.scope) await returnToList(allowFocus);
    } catch (error) {
      if (stillValid()) fail(error);
    } finally {
      if (stillValid()) restore.disabled = false;
      else dismiss();
    }
  };
  host.prepend(banner);
}
// Both links return to the applied filter, even when the room already belongs to the displayed scope.
function opsRequestAllRow(item, filter, fromList, place = () => ({})) {
  const allowed = scopeAllowsProject(item.project_id);
  const link = (label, open) => {
    const button = el("button", allowed ? label : "全体に切り替えて開く", allowed ? "hc-toggle" : "text-button", {type: "button"});
    button.onclick = async () => {
      if (!button.isConnected || !fromList() || !opsAvailable()) return;
      const {view, mode, scope, user, actor, readOnly, enabled} = hc;
      const back = {tab: "requests", scope, scopeName: scopeLabel(), user, actor, readOnly, enabled,
        filter, requestId: item.request_id, projectId: item.project_id, status: item.status, ...place()};
      if (!allowed && !await applyScope("all", {current: fromList})) return;
      if (hc.view !== view || hc.mode !== mode || !button.isConnected || !opsSameOperator(back) ||
          hc.scope !== (allowed ? scope : "all")) return;
      const reader = postReadGuard();
      // setScreen starts the destination turn synchronously, before the room or post read settles.
      const opening = open();
      const current = hcViewReads.follow(sectionReads.patient.follow(reader));
      try {await opening;}
      catch (error) {if (current()) fail(error); return;}
      if (current()) opsOfferScopeReturn(back);
    };
    return allowed ? [button] : [el("span", label), el("span", "（選んだ範囲の外）", "hc-quiet"), " ", button];
  };
  const patientBox = el("span", null, "request-patient");
  patientBox.append(...link(item.patient_name || `MCS ID ${item.project_id}`, () => openLinkedPatient(item.project_id)));
  const row = requestSummaryRow(item, patientBox);
  row.dataset.requestId = String(item.request_id);
  row.dataset.projectId = String(item.project_id);
  const tools = el("div", null, "item-actions");
  if (item.source_message_id && item.source_state !== "source_missing") {
    tools.append(...link("起点の投稿を開く", () => openLinkedMessage(item.project_id, item.source_message_id)));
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
  const box = el("div"), list = el("div"), tail = el("div");
  let turn = 0;
  let filterEdits = 0;
  let applied = null;
  let rows = [];
  let pagesLoaded = 0;
  let nextCursor = null;
  let legacyTruncated = false;
  let loadingMore = false;
  let moreError = null;
  let returnRestore = null;
  let listMounted = false;
  let initialReturn = returnTarget?.requestId != null ? {...returnTarget} : null;
  let pendingTarget = null;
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
  const requestKey = item => `${item.project_id}:${item.request_id}`;
  const routeFor = (filter, cursor = null) => {
    const params = new URLSearchParams();
    if (filter.status) params.set("status", filter.status);
    if (filter.mine) params.set("mine", "1");
    else if (filter.assignee) params.set("assignee", filter.assignee);
    params.set("limit", "100");
    if (cursor) params.set("cursor", cursor);
    return `api/ops/requests-all?${params}`;
  };
  function drawTail(currentList) {
    tail.replaceChildren();
    if (loadingMore) {
      tail.append(el("p", "続きの依頼を読み込んでいます…", "hc-quiet", {role: "status"}));
      return;
    }
    if (moreError) {
      const changed = moreError?.message === "cursor_scope_or_generation_changed";
      const problem = readProblem(changed ? "一覧の基準が変わりました。" : "続きの依頼を読み込めませんでした。",
        {message: operationErrorText(moreError)}, null, currentList);
      const retry = el("button", changed ? "最初から読み込む" : "もう一度読み込む", "text-button");
      bindReadButton(retry, async () => {
        if (changed) {
          if (returnRestore?.target) pendingTarget = returnRestore.target;
          await load({useApplied: true});
          return;
        }
        const automatic = Boolean(returnRestore);
        const ok = await loadMore(currentList, {automatic});
        if (ok && returnRestore) await continueReturn(currentList);
      }, currentList);
      problem.append(retry);
      tail.append(problem);
      return;
    }
    if (nextCursor) {
      const more = el("button", "続きを表示", "text-button output-more", {type: "button"});
      more.onclick = () => loadMore(currentList);
      tail.append(more);
      return;
    }
    if (legacyTruncated) {
      tail.append(el("p", "100件を超えたため一部だけ表示しています。状態や担当で絞り込んでください。", "state-note"));
    }
  }
  function appendPage(data, currentList) {
    const seen = new Set(rows.map(row => row.key));
    const added = [];
    for (const item of data.items || []) {
      if (!Number.isSafeInteger(item.project_id) || item.request_id == null) continue;
      const key = requestKey(item);
      if (seen.has(key)) continue;
      const index = rows.length;
      const node = opsRequestAllRow(item, applied, currentList, () => ({
        loadedCount: rows.length, pagesLoaded, requestIndex: index,
      }));
      const row = {key, item, node, index};
      rows.push(row);
      seen.add(key);
      added.push(row);
    }
    if (!listMounted) {
      const empty = rows.length ? [] : [el("p", "この条件の依頼はありません。", "hc-quiet")];
      list.replaceChildren(...rows.map(row => row.node), ...empty);
      box.replaceChildren(list, tail);
      listMounted = true;
    } else if (added.length) {
      list.append(...added.map(row => row.node));
    }
    pagesLoaded++;
    nextCursor = data.truncated && typeof data.next_cursor === "string" && data.next_cursor ? data.next_cursor : null;
    legacyTruncated = Boolean(data.truncated) && !nextCursor;
    moreError = null;
    drawTail(currentList);
    return added;
  }
  async function loadMore(currentList, {automatic = false} = {}) {
    if (!nextCursor || loadingMore || !currentList()) return false;
    const cursor = nextCursor, editTurn = filterEdits;
    loadingMore = true;
    moreError = null;
    drawTail(currentList);
    let data;
    try {
      data = await operationsGet(routeFor(applied, cursor));
    } catch (error) {
      if (!currentList()) return false;
      loadingMore = false;
      if (error?.message === "cursor_scope_or_generation_changed" && returnRestore && (returnRestore.restarts || 0) < 1) {
        await load({useApplied: true, restore: {...returnRestore, restarts: (returnRestore.restarts || 0) + 1}});
        return false;
      }
      moreError = error;
      drawTail(currentList);
      if (!automatic && filterEdits === editTurn && document.activeElement === document.body) {
        tail.querySelector("button")?.focus({preventScroll: true});
      }
      return false;
    }
    if (!currentList()) return false;
    loadingMore = false;
    const added = appendPage(data, currentList);
    if (!automatic && added.length && filterEdits === editTurn) {
      const first = added[0].node;
      first.tabIndex = -1;
      first.focus({preventScroll: true});
      first.scrollIntoView({block: "nearest", inline: "nearest"});
    }
    return true;
  }
  function finishReturn(currentList, settleFocus, editTurn) {
    const target = returnRestore?.target;
    if (!target) return;
    returnRestore = null;
    const matched = rows.find(row => row.item.request_id === target.requestId && row.item.project_id === target.projectId);
    const active = ["open", "in_progress"];
    const completed = Boolean(matched && active.includes(target.status) && !active.includes(matched.item.status));
    let focusTarget = null;
    if (matched && !completed) {
      matched.node.classList.add("register-search-hit");
      matched.node.querySelector(".request-head")?.append(el("span", "元の依頼", "hit-reason"));
      if (target.status && matched.item.status !== target.status) {
        matched.node.querySelector(".request-head")?.append(el("span", "状態が変わりました", "hit-reason"));
      }
      matched.node.tabIndex = -1;
      focusTarget = matched.node;
    } else {
      const missing = el("p", completed
        ? "元の依頼は完了または対象外の状態に変わっています。"
        : "元の依頼は現在の条件の取得済み範囲に見つかりませんでした。状態や期限が変わった可能性があります。",
        "state-note", {role: "status"});
      missing.tabIndex = -1;
      const at = Number.isSafeInteger(target.requestIndex) ? Math.max(0, Math.min(target.requestIndex, rows.length)) : rows.length;
      if (!rows.length) list.replaceChildren(missing);
      else if (rows[at]) rows[at].node.before(missing);
      else list.append(missing);
      focusTarget = missing;
    }
    const canFocus = settleFocus();
    if (focusTarget && box.isConnected && canFocus && filterEdits === editTurn) {
      focusTarget.focus({preventScroll: true});
      focusTarget.scrollIntoView({block: "center", inline: "nearest"});
    }
  }
  async function continueReturn(currentList, settleFocus = returnRestore?.settleFocus, editTurn = returnRestore?.editTurn) {
    while (returnRestore && nextCursor && pagesLoaded < returnRestore.wantedPages) {
      const ok = await loadMore(currentList, {automatic: true});
      if (!ok || !currentList()) return;
    }
    if (returnRestore && (pagesLoaded >= returnRestore.wantedPages || !nextCursor)) {
      finishReturn(currentList, settleFocus, editTurn);
    }
  }
  const load = async (options = null) => {
    if (!current()) return;
    const now = ++turn;
    const currentList = () => turn === now && current() && box.isConnected;
    const restart = options && typeof options === "object" ? options.restore || null : null;
    const useApplied = Boolean(options && typeof options === "object" && options.useApplied && applied);
    const requested = useApplied ? {...applied} : currentFilter();
    const targetReturn = restart?.target || initialReturn || pendingTarget;
    initialReturn = null;
    pendingTarget = null;
    const editTurn = restart?.editTurn ?? filterEdits;
    const origin = document.activeElement;
    const alreadyInFilter = Boolean(origin && origin !== document.body && form.contains(origin));
    const finishFocus = !restart && targetReturn && returnTarget.allowFocus !== false && !alreadyInFilter
      ? watchActionFocus(origin, {reading: true}) : null;
    let focusSettled = false;
    const settleFocus = restart?.settleFocus || (() => {
      if (!finishFocus || focusSettled) return false;
      focusSettled = true;
      return finishFocus();
    });
    rows = [];
    pagesLoaded = 0;
    nextCursor = null;
    legacyTruncated = false;
    loadingMore = false;
    moreError = null;
    returnRestore = null;
    listMounted = false;
    box.replaceChildren(el("p", "依頼を読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      let data;
      try {data = await operationsGet(routeFor(requested));}
      catch (error) {
        if (!currentList()) return;
        if (targetReturn) pendingTarget = targetReturn;
        // operationsGet errors carry internal codes as their message; show the reader-facing text.
        box.replaceChildren(readProblem("依頼の一覧を読み込めませんでした。", {message: operationErrorText(error)}, load));
        return;
      }
      if (!currentList()) return;
      applied = requested;
      updateFilterState();
      appendPage(data, currentList);
      if (targetReturn) {
        returnRestore = restart || {target: targetReturn, wantedPages: Math.max(1, targetReturn.pagesLoaded || 1),
          settleFocus, editTurn, restarts: 0};
        await continueReturn(currentList, settleFocus, editTurn);
      }
    } finally {
      settleFocus();
    }
  };
  form.onsubmit = event => {event.preventDefault(); initialReturn = null; pendingTarget = null; load();};
  return {node: card("MCS依頼の一覧", [
    el("p", "すべての患者の依頼を横断で確認します。依頼の作成と編集は、患者ごとの依頼一覧から行います。", "hc-note"),
    form, filterState, box], {wide: true}), load};
}

async function showOperations(options = {}) {
  opsClearScopeReturn();
  const turn = hcScreen(), reader = careScopeGuard();
  const current = () => turn() && reader();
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
