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
  admin_required: "この操作は管理者のみ実行できます。",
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
  if (!reason || !button.isConnected || !current()) return;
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
async function showOperations() {
  const current = hcScreen();
  shell.heading("運用", "システム通知の確認");
  const box = el("div");
  const redraw = () => showOperations().catch(fail);
  hcMain(box);
  box.replaceChildren(el("p", "読込中…", "empty"));
  let data;
  try {data = await operationsGet("api/ops/notification-holds");}
  catch (error) {
    if (!current()) return;
    box.replaceChildren(card("システム通知の保留", [el("p", operationErrorText(error), "empty state-note")], {wide: true}));
    return;
  }
  if (!current()) return;
  const intro = el("p", "外部へ送れたか確かめられず保留されている運用通知です。患者の投稿や通知本文は表示していません。取り下げは配達済み・未配達の断定ではなく、証跡を残したまま運用上の保留を終了する操作です。", "hc-quiet");
  const nodes = [intro];
  if (!data.items.length) nodes.push(el("p", "保留中の運用通知はありません。", "empty"));
  for (const item of data.items) nodes.push(operationHoldRow(item, redraw, current));
  if (data.more) nodes.push(el("p", "古い保留がさらにあります。先に表示されている20件から確認してください。", "state-note"));
  box.replaceChildren(card("システム通知の保留", nodes, {wide: true}));
}
hcScreens.register("operations", {label: "運用", order: 60, show: () => showOperations(), available: () => opsAvailable(), listKind: "none"});
