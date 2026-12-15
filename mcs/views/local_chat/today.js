"use strict";
// Today combines the saved MCS queue, the resident-only round and independent ledger reminders.
// The home-care shell registers this screen and supplies the active actor and patient scope.
const roundStates = {confirmed: "confirmed", assigned: "assigned", deferred: "deferred_to_summary", external_done: "external_done"};

const RECEIPT_WAITING = "送信待ちです。まだ確認済みではありません。記録を確認しています。";
const receiptRejected = result => `拒否されました（${result.error || "理由不明"}）。操作は記録されていません。`;
const SEND_FAILED_UNKNOWN = "通信結果が不明です。記録されたか確認してください。";

async function submitRoundAction(item, action, button, status) {
  button.disabled = true;
  status.textContent = "";
  try {
    const run = await runOpsCommand("round", {project_id: item.project_id, message_id: item.message_id, state: roundStates[action]});
    button.textContent = `${button.textContent} — 送信待ち`;
    status.textContent = RECEIPT_WAITING;
    const result = await run.receipt;
    if (result.outcome === "applied") {
      button.textContent = button.textContent.replace(" — 送信待ち", "済み");
      status.textContent = "記録されました。";
      return {applied: true, commandId: run.answer.receipt.command_id};
    }
    button.disabled = false;
    status.textContent = result.outcome === "rejected" ? receiptRejected(result) : "結果不明です。操作が記録されたか確認してから再度実行してください。";
    return false;
  } catch (error) {
    button.disabled = false;
    status.textContent = error.unknown ? SEND_FAILED_UNKNOWN : `送信できませんでした（${error.message}）。`;
    return false;
  }
}

async function submitExternalDoneAction(item, button, status) {
  const channelNames = {"電話": "phone", "FAX": "fax", "対面": "in_person", "その他": "other"};
  const channelInput = globalThis.prompt("MCSの外での対応手段を入力してください（電話・FAX・対面・その他）");
  if (channelInput === null) return false;
  const channel = channelNames[channelInput.trim()];
  if (!channel) {globalThis.alert("手段は 電話・FAX・対面・その他 から選んでください。"); return false;}
  const reason = globalThis.prompt("対応内容と理由（必須・記録に残ります）");
  if (reason === null) return false;
  if (!reason.trim()) {globalThis.alert("理由は必須です。"); return false;}
  button.disabled = true;
  if (status) status.textContent = "";
  const approve = preview => {
    const target = {signal: "シグナル", task: "期限のある作業", loop: "Loop候補", message: "投稿"}[preview.payload.target_kind] || "対象";
    return globalThis.confirm(`${target}をMCSの外で対応済みとして記録します。\n手段: ${channelInput.trim()}\n理由: ${reason.trim()}\n\nこの内容で送信しますか？`);
  };
  try {
    const run = await runOpsCommand("external", {item: item.item_id, channel, reason: reason.trim(), ...item.external_target}, approve);
    if (!run) {button.disabled = false; return false;}
    button.textContent = `${button.textContent} — 送信待ち`;
    if (status) status.textContent = RECEIPT_WAITING;
    const result = await run.receipt;
    if (result.outcome === "applied") {
      button.textContent = button.textContent.replace(" — 送信待ち", "済み");
      if (status) status.textContent = "記録されました。";
      return {applied: true, commandId: run.answer.receipt.command_id};
    }
    button.disabled = false;
    if (status) status.textContent = result.outcome === "rejected" ? receiptRejected(result) : "結果不明です。操作が記録されたか確認してから再度実行してください。";
    return false;
  } catch (error) {
    button.disabled = false;
    const message = error.unknown ? SEND_FAILED_UNKNOWN : `送信できませんでした（${error.message}）。`;
    if (status) status.textContent = message;
    else fail(error);
    return false;
  }
}

async function submitRoundBatch(projectId, batchItems, status) {
  status.textContent = "";
  try {
    const run = await runOpsCommand("round", {project_id: projectId, item_ids: batchItems.map(item => item.item_id)});
    status.textContent = "まとめて確認は送信待ちです。まだ確認済みではありません。記録を確認しています。";
    const result = await run.receipt;
    if (result.outcome === "applied") {
      status.textContent = `${batchItems.length}件をまとめて確認しました。`;
      return {applied: true, entries: run.preview.payload.entries};
    }
    status.textContent = result.outcome === "rejected" ? receiptRejected(result) : "結果不明です。記録を確認してください。";
    return false;
  } catch (error) {
    status.textContent = error.unknown ? SEND_FAILED_UNKNOWN : `まとめて確認できませんでした（${error.message}）。`;
    return false;
  }
}

// Throws when the withdrawal could not be sent; otherwise resolves to whether the server applied it.
async function withdrawRoundAction(item, commandId, status) {
  const run = await runOpsCommand("round", {project_id: item.project_id, message_id: item.message_id, confirmation_command_id: commandId});
  status.textContent = "やり直しを受理しました。記録を確認しています。";
  const result = await run.receipt;
  if (result.outcome === "applied") {status.textContent = "やり直しました。"; return true;}
  status.textContent = result.outcome === "rejected" ? `やり直せませんでした（${result.error || "理由不明"}）。` : "結果不明です。記録を確認してください。";
  return false;
}

async function submitClosing(button, status) {
  button.disabled = true;
  status.textContent = "";
  const approve = preview => {
    const counts = preview.closing.counts || {};
    const lines = [`確認済み ${counts.confirmed || 0}件`, `担当あり ${counts.assigned || 0}件`,
      `まとめ済み ${counts.deferred || 0}件`, `MCSの外で対応済み ${counts.external_done || 0}件`,
      `未確認 ${counts.unconfirmed || 0}件`];
    if (preview.closing.uncounted_count) lines.push(`数えられなかった部屋 ${preview.closing.uncounted_count}件`);
    lines.push("締めの記録は、臨床的な対応が完了したことを意味しません。");
    return globalThis.confirm(`今日を締めますか？\n${lines.join("\n")}`);
  };
  try {
    const run = await runOpsCommand("closing", {}, approve);
    if (!run) {button.disabled = false; return;}
    status.textContent = "締めを受理しました。記録を確認しています。";
    const result = await run.receipt;
    if (result.outcome === "applied") {status.textContent = "今日を締めました。"; return;}
    button.disabled = false;
    status.textContent = result.outcome === "rejected" ? `締められませんでした（${result.error || "理由不明"}）。` : "結果不明です。締めの履歴で確認してください。";
  } catch (error) {
    button.disabled = false;
    status.textContent = error.unknown ? "通信結果が不明です。締めの履歴で確認してください。" : `締められませんでした（${error.message}）。`;
  }
}

// Generic full-screen one-at-a-time stepper: it owns progress, keyboard/back/close and the
// sticky action area; callers draw the current item and its write buttons.
function stepScreen(title, count, draw, closed) {
  const overlay = el("section", null, "round-screen");
  overlay.setAttribute("role", "dialog");
  overlay.setAttribute("aria-modal", "true");
  overlay.setAttribute("aria-label", title);
  document.body.append(overlay);
  const state = {index: 0, count, closed: false, turn: 0, locked: false};
  const close = () => {
    if (state.closed) return;
    state.closed = true;
    document.removeEventListener("keydown", keys);
    overlay.remove();
    closed?.();
  };
  // While a write is pending the person cannot move on, step back or leave; the write's own result moves the screen.
  const back = () => {if (!state.locked && state.index > 0) {state.index--; render();}};
  const forward = () => {if (!state.locked && state.index < state.count - 1) {state.index++; render();}};
  const go = index => {if (index >= 0 && index < state.count) {state.index = index; render();}};
  const keys = event => {
    if (event.key === "Escape" && !state.locked) close();
    if (event.key === "ArrowLeft") back();
    if (event.key === "ArrowRight") forward();
  };
  document.addEventListener("keydown", keys);
  async function render() {
    const turn = ++state.turn;
    overlay.replaceChildren();
    const head = el("header", null, "round-head");
    const exit = el("button", `${title}を終える`, "button");
    exit.onclick = () => {if (!state.locked) close();};
    head.append(exit, el("strong", `残り ${state.count - state.index} 件（${state.index + 1}/${state.count}）`));
    const body = el("div", null, "round-body");
    const status = el("p", null, "hc-quiet round-status");
    const actions = el("footer", null, "round-actions");
    const previous = el("button", "戻る", "button");
    previous.disabled = state.index === 0;
    previous.onclick = back;
    actions.append(previous);
    overlay.append(head, body, status, actions);
    const api = {body, status, actions, close, back, forward, go, render, guard,
                 current: () => turn === state.turn && overlay.isConnected && !state.closed,
                 syncCount: count => {state.count = count; state.index = Math.min(state.index, Math.max(0, count - 1));}};
    const drawing = draw(state.index, api);
    // The reader lands on the new item's heading (the draw's first, synchronous part has built it).
    const heading = body.querySelector("h2");
    if (heading) {heading.tabIndex = -1; heading.focus();}
    await drawing;
  }
  // Runs one write with every button of the screen off; a second tap while it is pending is ignored. The buttons return to
  // what they were unless the write moved the screen (which draws a fresh set), and one that must stay off keeps `data-hold`.
  async function guard(write) {
    if (state.locked) return undefined;
    state.locked = true;
    const buttons = overlay.querySelectorAll("button"), before = buttons.map(button => button.disabled);
    buttons.forEach(button => {button.disabled = true;});
    try {return await write();}
    finally {
      state.locked = false;
      buttons.forEach((button, index) => {button.disabled = before[index] || Boolean(button.dataset.hold);});
    }
  }
  render();
  return {close, forward, back};
}

async function showRoundScreen(items, labels, actionLabels) {
  const queue = items.filter(item => item.message_id);
  if (!queue.length) return;
  const undoStack = [];
  const batchableKinds = new Set(["mention"]);
  stepScreen("巡回", queue.length, async (index, frame) => {
    const item = queue[index];
    frame.body.append(el("h2", `${item.patient_name || `患者ID ${item.project_id}`} — ${labels[item.kind] || item.kind}`));
    frame.body.append(el("p", `${item.reason} — 検出 ${postTime(item.first_seen_at)}`, "hc-quiet"));
    const evidence = el("div", null, "round-evidence");
    evidence.append(el("p", "投稿を読込中…", "empty"));
    frame.body.append(evidence);
    const batchItems = queue.filter(candidate => candidate.project_id === item.project_id && candidate.item_id && candidate.message_id && batchableKinds.has(candidate.kind));
    if (batchItems.length) {
      const batch = el("button", `この患者の新着${batchItems.length}件をまとめて確認`, "button round-batch");
      batch.onclick = () => frame.guard(async () => {
        const result = await submitRoundBatch(item.project_id, batchItems, frame.status);
        if (result?.applied) {
          const position = queue.indexOf(item);
          const removedBefore = batchItems.filter(candidate => queue.indexOf(candidate) < position).length;
          for (const entry of result.entries || []) {
            const done = batchItems.find(candidate => candidate.message_id === entry.message_id);
            if (done) undoStack.push({item: done, commandId: entry.entry_command_id, position: queue.indexOf(done)});
          }
          for (const done of batchItems) queue.splice(queue.indexOf(done), 1);
          frame.syncCount(queue.length);
          if (!queue.length) frame.close();
          else frame.go(Math.min(position - removedBefore, queue.length - 1));
        }
      });
      frame.actions.append(batch);
    }
    for (const [action, label] of Object.entries(actionLabels)) {
      if (action === "external_done" && (!hc.resident || !hc.user || !item.external_target)) continue;
      const button = el("button", label, "button round-action");
      button.dataset.roundAction = action;
      button.onclick = () => frame.guard(async () => {
        const result = action === "external_done"
          ? await submitExternalDoneAction(item, button, frame.status)
          : await submitRoundAction(item, action, button, frame.status);
        if (result?.applied) {
          const position = queue.indexOf(item);
          // 外部対応の記録（handled_outside）には取消しの経路がないので、やり直しの積み残しは巡回確認だけ
          if (action !== "external_done") undoStack.push({item, commandId: result.commandId, position});
          queue.splice(position, 1);
          frame.syncCount(queue.length);
          if (!queue.length) frame.close();
          else frame.go(Math.min(position, queue.length - 1));
        }
      });
      frame.actions.append(button);
    }
    const undo = el("button", "やり直す", "button");
    undo.disabled = !undoStack.length;
    undo.onclick = () => frame.guard(async () => {
      // The entry leaves the stack only once the withdrawal is applied, so a failure can be tried again.
      const last = undoStack.at(-1);
      if (!last) return;
      let withdrawn;
      try {withdrawn = await withdrawRoundAction(last.item, last.commandId, frame.status);}
      catch (error) {
        frame.status.textContent = error.unknown ? "通信結果が不明です。やり直せたか記録を確認してください。" : `やり直せませんでした（${error.message}）。`;
        return;
      }
      if (!withdrawn) return;
      undoStack.pop();
      if (!queue.includes(last.item)) queue.splice(Math.min(last.position ?? queue.length, queue.length), 0, last.item);
      frame.syncCount(queue.length);
      frame.go(queue.indexOf(last.item));
    });
    frame.actions.append(undo);
    try {
      const [source, replies] = await Promise.all([
        api("evidence", {project: item.project_id, message: item.message_id}),
        api("thread", {project: item.project_id, message: item.message_id})
      ]);
      if (!frame.current() || queue[index] !== item) return;
      evidence.replaceChildren(section("本文と根拠"));
      evidence.append(post(source.message, true, item));
      const thread = section("前後の投稿・返信");
      if (replies.items?.length) for (const reply of chronological(replies.items).slice(-5)) thread.append(post(reply, true, item));
      else thread.append(el("p", "保存済みの返信はありません。"));
      if (source.message.reply_count > source.message.stored_replies) thread.append(el("p", "未取得の返信があります。", "state-note"));
      evidence.append(thread);
    } catch {
      if (frame.current() && queue[index] === item) {
        evidence.replaceChildren(el("p", "投稿を読み込めませんでした。", "empty"));
        // Without the post in view, 確認した would confirm what was not read.
        for (const button of frame.actions.querySelectorAll("button")) {
          if (button.dataset.roundAction === "confirmed" || button.className.includes("round-batch")) {button.dataset.hold = "1"; button.disabled = true;}
        }
      }
    }
  }, () => showToday());
}

function elapsedLabel(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return "経過未取得";
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}分`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return minutes % 60 ? `${hours}時間${minutes % 60}分` : `${hours}時間`;
  const days = Math.floor(hours / 24);
  return hours % 24 ? `${days}日${hours % 24}時間` : `${days}日`;
}
function workItemState(marks) {
  const latest = Object.values(marks || {}).sort((a, b) => (b.marked_at || 0) - (a.marked_at || 0))[0];
  if (!latest) return "記録なし";
  return {confirmed: "確認の記録あり", assigned: "担当あり", deferred: "まとめへ", external_done: "MCSの外で対応"}[latest.action] || "記録あり";
}
function workItemLine(item, state, onclick) {
  const kind = el("span", item.kindLabel, "chip"), patient = el("strong", item.patient);
  const head = el("button", null, "text-button work-item-head");
  head.type = "button";
  head.append(kind, " ", patient);
  head.onclick = onclick;
  const line = el("div", null, "work-item-line");
  line.append(head,
    el("p", `場所: ${item.place || "場所未登録"}`, "hc-quiet"),
    el("p", `理由: ${item.reason}`, "hc-quiet"),
    el("p", `経過: ${elapsedLabel(item.age_s)}`, "hc-quiet"),
    el("p", `状態: ${state}`, "hc-quiet"));
  return line;
}


// Ledger notices (#626): computed rows of the home-care ledger, acknowledged with an end date or a reason.
function renderNoticeRows(card, data, showAcked) {
  const rows = showAcked ? (data.acked_items || []) : data.items;
  const wrap = el("div", null, "hc-notice-list");
  for (const row of rows) {
    const line = el("div", null, "work-item-line");
    const head = el("button", null, "text-button work-item-head");
    head.type = "button";
    head.append(el("span", row.priority === "high" ? "要対応" : "要確認", "chip"), " ",
      el("strong", row.patient || `患者${row.patient_id}`));
    head.onclick = () => openPatient(row.patient_id);
    line.append(head,
      el("p", `${row.label}: ${row.detail}`, "hc-quiet"),
      row.due ? el("p", `予定日: ${row.due}`, "hc-quiet") : "");
    if (showAcked) {
      const ack = row.ack || {};
      line.append(el("p", `確認: ${ack.note || "期限つき"}${ack.until ? `（${ack.until}まで）` : ""}`, "hc-quiet"));
      const undo = el("button", "確認を取り消す", "button");
      undo.type = "button";
      undo.onclick = async () => {
        undo.disabled = true;
        try {
          await hcPost("notice.unack", {id: ack.ack_id});
          loadNotices(card);
        } catch (error) {undo.disabled = false; line.append(el("p", error.message || "取り消せませんでした。", "hc-quiet state-note"));}
      };
      line.append(undo);
    } else {
      const ackButton = el("button", "確認した", "button");
      ackButton.type = "button";
      ackButton.onclick = async () => {
        const until = prompt("いつまで隠しますか（例: 2026-12-31）。理由だけでも構いません。", "");
        if (until === null) return;
        const note = until && !/^\d{4}-\d{2}-\d{2}$/.test(until.trim()) ? until.trim() : prompt("理由（任意）", "") || "";
        const date = /^\d{4}-\d{2}-\d{2}$/.test(until.trim()) ? until.trim() : "";
        ackButton.disabled = true;
        try {
          await hcPost("notice.ack", {values: {notice_id: row.notice_id, until: date, note: typeof note === "string" ? note : ""}});
          loadNotices(card);
        } catch (error) {ackButton.disabled = false; line.append(el("p", error.message || "記録できませんでした。", "hc-quiet state-note"));}
      };
      line.append(ackButton);
    }
    wrap.append(line);
  }
  return wrap;
}

function loadNotices(card) {
  api("hc/notices", {acked: "1"}).then(data => {
    card.replaceChildren();
    if (!Array.isArray(data.items) || !Array.isArray(data.acked_items)) throw new Error("invalid_notices");
    const items = scopedRows(data.items, "patient"), acked = scopedRows(data.acked_items, "patient");
    const total = items.length;
    data = {...data, items, acked_items: acked};
    if (!total && !acked.length) {card.hidden = true; return;}
    card.hidden = false;
    card.append(el("h3", `台帳のお知らせ ${total}件`));
    if (!total) card.append(el("p", "いま出ているお知らせはありません。", "hc-quiet"));
    else card.append(renderNoticeRows(card, data, false));
    if (acked.length) {
      const toggle = el("button", null, "text-button hc-quiet");
      toggle.type = "button";
      let open = false;
      const render = () => {
        toggle.textContent = open ? "確認済みのお知らせを閉じる" : `確認済みのお知らせ ${acked.length}件`;
        for (const node of card.querySelectorAll(".hc-acked-notices")) node.remove();
        if (open) {
          const box = el("div", null, "hc-acked-notices");
          box.append(renderNoticeRows(card, data, true));
          card.append(box);
        }
      };
      toggle.onclick = render;
      render();
      card.append(toggle);
    }
  }).catch(() => {
    card.hidden = false;
    card.replaceChildren(el("h3", "台帳のお知らせ"),
      el("p", "お知らせを読み込めませんでした。通信か台帳を確認してください。", "hc-quiet state-note"));
  });
}

function noticesCard() {
  const card = el("article", null, "card hc-notices");
  card.hidden = true;
  loadNotices(card);
  return card;
}

async function showToday() {
  shell.heading("今日の対応");
  const host = el("div", null, "hc-page");
  hcMain(host);
  const labels = {mention: "宛先の確認", signal: "シグナル", urgent: "緊急", task: "期限のある作業", rx_period: "処方期間", own_unreacted: "自分の投稿の反応", loop: "Loop候補", notify_review: "通知レベルの見直し"};
  const actionLabels = {confirmed: "確認した", assigned: "自分が担当する", deferred: "まとめへ回す", external_done: "MCSの外で対応済み"};
  const filter = el("select");
  filter.append(new Option("すべて", ""));
  for (const [kind, label] of Object.entries(labels)) filter.append(new Option(label, kind));
  filter.value = hc.todayKind || "";
  filter.onchange = () => {hc.todayKind = filter.value; showToday();};
  host.append(el("label", "種類 ", "hc-quiet"), filter);
  const carry = el("section", null, "hc-card-list");
  host.append(carry);
  if (opsAvailable()) {
    api("ops/closing.carryover").then(data => {
      carry.replaceChildren();
      if (!data.count) return;
      const card = el("article", null, "card");
      card.append(el("h3", `前日からの残り ${data.count}件`));
      const list = el("div", null, "card-actions");
      for (const item of data.items || []) {
        const open = el("button", `投稿 #${item.message_id}`, "button");
        open.type = "button";
        open.onclick = () => openLinkedMessage(item.project_id, item.message_id);
        list.append(open);
      }
      card.append(list, el("p", "前日の締めで未確認のまま残った件です。臨床的な対応が残っているとは限りません。", "hc-quiet"));
      carry.append(card);
    }).catch(() => {
      carry.replaceChildren(el("p", "前日からの残りを読み込めませんでした。通信か締めの記録を確認してください。", "empty state-note"));
    });
  }
  const roundStart = el("button", "巡回をはじめる", "button");
  roundStart.hidden = !opsAvailable();
  host.append(" ", roundStart);
  const closeButton = el("button", "今日を締める", "button");
  closeButton.hidden = !opsAvailable();
  const closeStatus = el("span", null, "hc-quiet");
  closeButton.onclick = () => submitClosing(closeButton, closeStatus);
  host.append(" ", closeButton, closeStatus);
  const carryover = el("p", null, "hc-quiet state-note");
  host.append(carryover);
  if (opsAvailable()) {
    api("ops/closing.history").then(data => {
      const latest = (data.items || []).find(row => (row.unconfirmed || []).length);
      if (latest) carryover.textContent = `前日からの残り ${(latest.unconfirmed || []).length}件`;
    }).catch(() => {});
  }
  if (hc.enabled) host.append(noticesCard());
  const list = el("div", null, "hc-card-list");
  host.append(list);
  let marksFailed = false;  // said once per screen, however many pages are loaded

  async function appendItems(data) {
    const itemIds = data.items.map(item => item.item_id).filter(Boolean);
    const messageIds = data.items.map(item => item.message_id).filter(Boolean);
    // Marks that could not be read are said so: an unmarked button must not look like "nobody handled this".
    let marks = {items: []}, rounds = {items: []};
    if (hc.enabled && itemIds.length) {
      try {marks = await api("hc/followup-marks", {items: itemIds.join(",")});}
      catch {if (!marksFailed) list.append(el("p", "確認操作の記録を取得できませんでした。ボタンの表示は記録を反映していません。", "hc-quiet state-note")); marksFailed = true;}
    }
    if (opsAvailable() && messageIds.length) {
      try {rounds = await api("ops/round.marks", {message_ids: messageIds.join(","), since: data.snapshot?.generated_at ?? 0});}
      catch {if (!marksFailed) list.append(el("p", "巡回の記録を取得できませんでした。ボタンの表示は記録を反映していません。", "hc-quiet state-note")); marksFailed = true;}
    }
    const marksByItem = {};
    for (const mark of marks.items) (marksByItem[mark.item_id] ||= {})[mark.action] = mark;
    const roundsByMessage = {};
    const snapshotAt = data.snapshot?.generated_at ?? Number.POSITIVE_INFINITY;
    for (const row of rounds.items || []) {
      for (const confirmation of row.confirmations || []) {
        if (confirmation.at <= snapshotAt) continue;
        const action = confirmation.state === "deferred_to_summary" ? "deferred" : confirmation.state;
        const current = (roundsByMessage[row.message_id] ||= {})[action];
        if (!current || confirmation.at > current.marked_at) {
          (roundsByMessage[row.message_id] ||= {})[action] = {action, marked_at: confirmation.at, actor: confirmation.actor};
        }
      }
    }
    for (const item of data.items) {
      const card = el("article", null, "card");
      const mergedMarks = {...(marksByItem[item.item_id] || {}), ...(roundsByMessage[item.message_id] || {})};
      const title = workItemLine({
        kindLabel: labels[item.kind] || item.kind,
        patient: `${item.patient_name || `患者ID ${item.project_id}`}${item.is_archived ? "（アーカイブ済み）" : ""}`,
        place: [item.station_name, item.group_name].filter(Boolean).join(" / "),
        reason: item.reason,
        age_s: item.age_s,
      }, workItemState(mergedMarks), () => {if (item.message_id) openLinkedMessage(item.project_id, item.message_id); else openLinkedPatient(item.project_id);});
      card.append(title);
      if (opsAvailable() && item.item_id && item.message_id) {
        const actions = el("div", null, "card-actions");
        for (const [action, label] of Object.entries(actionLabels)) {
          if (action === "external_done" && (!hc.resident || !hc.user || !item.external_target)) continue;
          // The item id survives a close and reopen, so a mark made before the item's latest (re)open is
          // about the earlier occurrence: only a mark at or after ``opened_at`` counts as done now. A priority
          // change (a due date passing) moves last_seen_at but not opened_at, so it keeps the mark.
          const recorded = marksByItem[item.item_id]?.[action] || roundsByMessage[item.message_id]?.[action];
          const opened = item.opened_at ?? item.last_seen_at ?? item.first_seen_at ?? 0;
          const mark = recorded && typeof recorded.marked_at === "number" && !(recorded.marked_at < opened) ? recorded : null;
          if (mark && action === "confirmed") confirmedItems.add(item);
          const button = el("button", mark ? `${label}済み` : label, "button");
          button.disabled = Boolean(mark);
          button.dataset.followupAction = `${item.item_id}:${action}`;
          const status = el("span", null, "hc-quiet");
          button.onclick = async event => {
            event.stopPropagation();
            if (action === "external_done") {
              const nodes = document.querySelectorAll(`[data-followup-action="${button.dataset.followupAction}"]`);
              for (const node of nodes) node.disabled = true;
              const result = await submitExternalDoneAction(item, button, status);
              if (!result?.applied) for (const node of nodes) node.disabled = false;
              return;
            }
            await submitRoundAction(item, action, button, status);
          };
          actions.append(button, status);
        }
        card.append(actions);
      }
      list.append(card);
    }
  }

  // The round walks the open items; those whose 確認 is already on record are not offered again.
  let roundItems = [];
  const confirmedItems = new Set();
  roundStart.onclick = () => showRoundScreen(roundItems.filter(item => !confirmedItems.has(item)), labels, actionLabels);

  async function load(cursor=null) {
    const params = {};
    if (hc.todayKind) params.kinds = hc.todayKind;
    if (cursor) params.cursor = cursor;
    const data = await api("followups", scopeParams(params));
    if (!cursor && data.counts) {
      const total = Object.values(data.counts).reduce((sum, count) => sum + count, 0);
      filter.options[0].textContent = `すべて（${total}件）`;
      for (const option of filter.options) {
        if (option.value) option.textContent = `${labels[option.value]}（${data.counts[option.value] || 0}件）`;
      }
    }
    if (!cursor) {roundItems = data.items || []; confirmedItems.clear();}
    await appendItems(data);
    // A snapshot from before the follow-up table existed has not computed them yet: that is not "none found".
    if (!cursor && data.computed === false) list.append(el("p", "対応待ちはまだ集計されていません。次の更新の後に表示されます。", "empty"));
    else if (!cursor && !data.items.length) list.append(el("p", "対応待ちの記録は見つかりませんでした。", "empty"));
    if (data.next_cursor) {
      const more = el("button", "さらに表示", "button");
      more.onclick = async () => {
        more.remove();
        try {await load(data.next_cursor);}
        catch (error) {fail(error);}
      };
      list.append(more);
    }
    if (!cursor) showUncounted(data.not_counted || []);
  }

  // Patients whose fetch is not complete: their follow-ups may be missing, so they are listed apart, never as none.
  const uncounted = el("section", null, "hc-card-list");
  function showUncounted(rows) {
    uncounted.replaceChildren();
    if (!rows.length) return;
    uncounted.append(el("h3", `流入を数えられていない患者 ${rows.length}人`));
    for (const row of rows) {
      const card = el("article", null, "card");
      const title = el("button", row.patient_name || `患者ID ${row.project_id}`, "text-button");
      title.onclick = () => openLinkedPatient(row.project_id);
      const chips = el("div", null, "chips");
      chips.append(...fetchChips(row));
      card.append(title, chips);
      uncounted.append(card);
    }
  }
  host.append(uncounted);

  try {await load();}
  catch (error) {host.append(el("p", error.message || "対応待ちを読めませんでした。", "empty"));}
}
