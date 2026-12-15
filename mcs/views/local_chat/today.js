"use strict";
// Today combines the saved MCS queue, the resident-only round and independent ledger reminders.
// The home-care shell registers this screen and supplies the active actor and patient scope.
const recordedLabels = {confirmed: "確認済み", assigned: "担当あり", deferred: "まとめへ移動済み", external_done: "MCSの外で対応済み"};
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
      button.textContent = recordedLabels[action];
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
      button.textContent = recordedLabels.external_done;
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
  overlay.setAttribute("aria-label", title);
  const previousFocus = document.activeElement;
  document.body.append(overlay);
  setModal(overlay, true);
  const state = {index: 0, count, closed: false, turn: 0, locked: false};
  const close = () => {
    if (state.closed) return;
    state.closed = true;
    overlay.removeEventListener("keydown", keys);
    setModal(overlay, false);
    overlay.remove();
    if (previousFocus?.isConnected) previousFocus.focus();
    closed?.();
  };
  // While a write is pending the person cannot move on, step back or leave; the write's own result moves the screen.
  const back = () => {if (!state.locked && state.index > 0) {state.index--; render();}};
  const forward = () => {if (!state.locked && state.index < state.count - 1) {state.index++; render();}};
  const go = index => {if (index >= 0 && index < state.count) {state.index = index; render();}};
  const keys = event => {
    if (event.defaultPrevented || event.isComposing || event.altKey || event.metaKey || event.ctrlKey) return;
    if (event.key === "Escape") {
      event.preventDefault(); event.stopPropagation();
      if (!state.locked) close();
      return;
    }
    if (event.target.closest("input, textarea, select, [contenteditable], [role=tablist]")) return;
    if (event.key === "ArrowLeft") {event.preventDefault(); back();}
    if (event.key === "ArrowRight") {event.preventDefault(); forward();}
  };
  overlay.addEventListener("keydown", keys);
  async function render() {
    const turn = ++state.turn;
    overlay.replaceChildren();
    const head = el("header", null, "round-head");
    const exit = el("button", `${title}を終える`, "button");
    exit.onclick = () => {if (!state.locked) close();};
    head.append(exit, el("strong", `残り ${state.count - state.index} 件（${state.index + 1}/${state.count}）`));
    const body = el("div", null, "round-body");
    const status = el("div", null, "hc-quiet round-status", {role: "status"});
    const actions = el("footer", null, "round-actions");
    const previous = el("button", "戻る", "button");
    previous.disabled = state.index === 0;
    previous.onclick = back;
    const next = el("button", "次へ", "button");
    next.disabled = state.index >= state.count - 1;
    next.onclick = forward;
    const navigation = el("div", null, "round-navigation", previous, next);
    head.append(navigation);
    overlay.append(head, body, status, actions);
    const api = {body, status, actions, close, back, forward, go, render, guard, locked: () => state.locked,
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
    const focus = document.activeElement;
    const buttons = [...overlay.querySelectorAll("button")], before = buttons.map(button => button.disabled);
    buttons.forEach(button => {button.disabled = true;});
    try {return await write();}
    finally {
      state.locked = false;
      buttons.forEach((button, index) => {
        button.disabled = button.dataset.evidence ? Boolean(button.dataset.hold) : before[index] || Boolean(button.dataset.hold);
      });
      if (focus?.isConnected && !focus.disabled && document.activeElement === document.body) focus.focus();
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
    const waitForEvidence = button => {
      button.disabled = true;
      button.dataset.hold = "loading";
      button.dataset.evidence = "1";
    };
    const batchItems = queue.filter(candidate => candidate.project_id === item.project_id && candidate.item_id
      && candidate.message_id && batchableKinds.has(candidate.kind)).slice(0, 100);
    let batch;
    if (batchItems.length > 1 && batchItems.includes(item)) {
      batch = el("button", `この患者の新着${batchItems.length}件をまとめて確認`, "button round-batch");
      waitForEvidence(batch);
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
    }
    for (const [action, label] of Object.entries(actionLabels)) {
      if (action === "external_done" && (!hc.resident || !hc.user || !item.external_target)) continue;
      const button = el("button", label, "button round-action");
      button.dataset.roundAction = action;
      if (action === "confirmed") {button.classList.add("button-primary"); waitForEvidence(button);}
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
    if (batch) frame.actions.append(batch);
    const undo = el("button", "やり直す", "button round-undo");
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
      const message = source.message;
      if (!message || message.message_id !== item.message_id || (message.project_id && message.project_id !== item.project_id)) {
        throw new Error("対象の投稿を確認できません。");
      }
      evidence.replaceChildren(el("h3", "本文と根拠"), post(message, true, item));
      const thread = section("前後の投稿・返信");
      if (replies.items?.length) for (const reply of chronological(replies.items).slice(-5)) thread.append(post(reply, true, item));
      else thread.append(el("p", "保存済みの返信はありません。"));
      if (source.message.reply_count > source.message.stored_replies) thread.append(el("p", "未取得の返信があります。", "state-note"));
      evidence.append(thread);
      if (message.body_state !== "full") {
        evidence.prepend(el("p", "本文をすべて取得できていないため、確認は記録できません。", "state-note"));
        return;
      }
      for (const button of frame.actions.querySelectorAll("button")) {
        if (button.dataset.hold === "loading") {
          delete button.dataset.hold;
          button.disabled = frame.locked();
        }
      }
    } catch (error) {
      if (!frame.current() || queue[index] !== item) return;
      evidence.replaceChildren(readProblem("投稿を読み込めませんでした。", error, () => frame.render()));
    }
  }, () => showToday({focusRound: true}));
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


// A reason alone applies as long as this exact notice exists. A date includes the chosen day.
function noticeReview(row, patient, undo) {
  const fields = [["患者", patient], ["お知らせ", row.detail || row.label], ["予定日", row.due && dayLabel(row.due)]];
  if (undo) return reviewAction({title: "確認を取り消す", fields: [...fields, ["期限", row.ack.until], ["理由", row.ack.note]],
    description: "このお知らせを未確認に戻します。", accept: "未確認に戻す"});
  const until = el("input"), note = el("textarea");
  until.type = "date"; until.min = siteToday();
  note.maxLength = 200; note.rows = 2; note.autocomplete = "off";
  until.oninput = note.oninput = () => until.setCustomValidity("");
  return reviewAction({title: "お知らせの確認を記録", fields, accept: "確認を記録",
    description: "期限か理由のどちらかを入力してください。訪問の予定や実績は変わりません。",
    controls: [reviewField("確認済みにする期限", until, "指定日の翌日から、条件に当てはまれば再び表示します。"),
      reviewField("理由（200字以内）", note, "期限を空欄にすると、このお知らせは確認済みに残ります。")],
    collect: () => {
      if (until.value || note.value.trim()) return {notice_id: row.notice_id, until: until.value, note: note.value.trim()};
      until.setCustomValidity("期限を選ぶか、理由を入力してください。");
      until.reportValidity();
      return null;
    }});
}

function noticeRow(card, row, undo) {
  const patient = row.patient || row.patient_name || `患者ID ${row.patient_id}`;
  const line = el("li", null, "notice-row");
  const head = el("button", patient, "text-button notice-patient");
  head.type = "button";
  head.onclick = () => openPatient(row.patient_id);
  const priority = row.priority === "high" ? chip("要対応", "warn") : chip("要確認");
  const info = el("div", null, "notice-info", el("div", null, "notice-title", priority, head));
  const description = row.detail || row.label;
  if (description) info.append(el("p", description));
  if (row.due) info.append(el("p", `予定日　${dayLabel(row.due)}`, "hc-quiet"));
  if (undo) {
    const ack = row.ack;
    info.append(el("p", [ack.until && `${dayLabel(ack.until)}まで`, ack.note].filter(Boolean).join("　"), "hc-quiet"));
  }
  const act = el("button", undo ? "確認を取り消す" : "確認した", "button notice-action");
  act.type = "button";
  act.setAttribute("aria-label", `${act.textContent}　${patient}　${description || ""}`);
  const outcome = el("div", null, "notice-outcome", {role: "status"});
  line.append(info, act, outcome);
  act.onclick = async () => {
    if (act.disabled || card.saving) return;
    const actor = hc.actor, scope = hc.scope;
    if (!actor) {
      outcome.textContent = "確認を記録する操作者を選んでください。";
      $("hc-actor").focus();
      return;
    }
    const choice = await noticeReview(row, patient, undo);
    if (!choice || !line.isConnected || actor !== hc.actor || scope !== hc.scope || card.saving) return;
    card.saving = true;
    act.disabled = true;
    outcome.textContent = "記録しています…";
    try {
      if (undo) await hcPost("notice.unack", {id: row.ack.ack_id});
      else await hcPost("notice.ack", {values: choice});
    } catch (error) {
      act.disabled = error.code === "outcome_unknown";
      outcome.textContent = error.message || "記録できませんでした。";
      if (act.disabled) {
        const reload = el("button", "お知らせを読み直す", "text-button");
        reload.onclick = () => loadNotices(card, {showAcked: undo});
        outcome.append(reload);
      }
      return;
    } finally {card.saving = false;}
    const message = undo ? `${patient}の確認を取り消しました。` : `${patient}の確認を記録しました。`;
    await loadNotices(card, {showAcked: undo, message});
  };
  return line;
}

function noticeList(card, rows, undo) {
  const list = el("ul", null, "hc-notice-list");
  for (const row of rows) list.append(noticeRow(card, row, undo));
  return list;
}

async function loadNotices(card, {showAcked = false, message = ""} = {}) {
  const request = Symbol();
  card.request = request;
  card.setAttribute("aria-busy", "true");
  try {
    const data = await api("hc/notices", {acked: "1"});
    if (card.request !== request) return;
    if (!Array.isArray(data.items) || !Array.isArray(data.acked_items)) throw new Error("invalid_notices");
    const items = scopedRows(data.items, "patient"), acked = scopedRows(data.acked_items, "patient");
    const total = items.length;
    const high = items.filter(row => row.priority === "high");
    const rows = [...high, ...items.filter(row => row.priority !== "high")];
    card.replaceChildren();
    const heading = el("h3", `台帳のお知らせ ${total}件`);
    const tools = el("div", null, "notice-toolbar", heading);
    if (message) card.append(el("p", message, "notice-result", {role: "status"}));
    card.append(tools);
    if (acked.length) {
      const toggle = el("button", null, "text-button");
      toggle.type = "button";
      const saved = el("div", null, "hc-acked-notices");
      const update = () => {
        toggle.textContent = showAcked ? "確認済みのお知らせを閉じる" : `確認済みのお知らせ ${acked.length}件`;
        toggle.setAttribute("aria-expanded", String(showAcked));
        saved.hidden = !showAcked;
        if (showAcked && !saved.firstChild) saved.append(noticeList(card, acked, true));
      };
      toggle.onclick = () => {showAcked = !showAcked; update();};
      update();
      tools.append(toggle);
      card.append(saved);
    }
    if (total) card.append(noticeList(card, rows, false));
    else card.append(el("p", "未確認のお知らせはありません。", "hc-quiet"));
    if (message) {heading.tabIndex = -1; heading.focus();}
    return total;
  } catch {
    if (card.request !== request) return;
    card.replaceChildren(el("h3", "台帳のお知らせ"), readProblem(
      message ? `${message} 一覧を更新できませんでした。` : "お知らせを読み込めませんでした。",
      null, () => loadNotices(card, {showAcked, message})));
  } finally {
    if (card.request === request) card.removeAttribute("aria-busy");
  }
}

function noticesCard() {
  const card = el("section", null, "card hc-notices", el("h3", "台帳のお知らせ"), el("p", "お知らせを読み込んでいます…", "hc-quiet"));
  loadNotices(card);
  return card;
}

async function showToday({focusRound = false} = {}) {
  shell.heading("今日の対応");
  const host = el("div", null, "hc-page hc-today");
  const queue = el("section", null, "today-queue");
  const heading = el("h3", "MCSの対応待ち");
  const toolbar = el("div", null, "today-toolbar", heading);
  const controls = el("div", null, "today-controls");
  host.append(queue);
  queue.append(toolbar, controls);
  hcMain(host);
  const labels = {mention: "宛先の確認", signal: "シグナル", urgent: "緊急", task: "期限のある作業", rx_period: "処方期間", own_unreacted: "自分の投稿の反応", loop: "Loop候補", notify_review: "通知レベルの見直し"};
  const actionLabels = {confirmed: "確認した", assigned: "自分が担当する", deferred: "まとめへ回す", external_done: "MCSの外で対応済み"};
  const filter = el("select");
  filter.append(new Option("すべて", ""));
  for (const [kind, label] of Object.entries(labels)) filter.append(new Option(label, kind));
  filter.value = hc.todayKind || "";
  filter.onchange = () => {hc.todayKind = filter.value; showToday();};
  filter.id = "followup-filter";
  filter.setAttribute("aria-label", "対応待ちの種類");
  toolbar.append(el("label", null, "today-filter", el("span", "種類"), filter));
  const carry = el("section", null, "hc-card-list");
  queue.append(carry);
  if (opsAvailable()) {
    api("ops/closing.carryover").then(data => {
      carry.replaceChildren();
      const items = scopedRows(data.items || [], "project");
      if (!items.length) return;
      const card = el("article", null, "card");
      card.append(el("h4", `前の締めで未確認の投稿 ${items.length}件`));
      const list = el("div", null, "card-actions");
      for (const item of items) {
        const open = el("button", `投稿 #${item.message_id}`, "button");
        open.type = "button";
        open.onclick = () => openLinkedMessage(item.project_id, item.message_id);
        list.append(open);
      }
      card.append(list, el("p", "前の締めに確認の記録がない投稿です。投稿を開いて対応状況を確かめてください。", "hc-quiet"));
      carry.append(card);
    }).catch(() => {
      carry.replaceChildren(el("p", "前日からの残りを読み込めませんでした。通信か締めの記録を確認してください。", "empty state-note"));
    });
  }
  const roundStart = el("button", "巡回をはじめる", "button");
  roundStart.hidden = !opsAvailable();
  roundStart.disabled = true;
  const closeButton = el("button", "今日を締める", "button");
  closeButton.hidden = !opsAvailable();
  const closeStatus = el("span", null, "hc-quiet", {role: "status"});
  closeButton.onclick = () => submitClosing(closeButton, closeStatus);
  const remaining = el("span", null, "today-count hc-quiet");
  if (opsAvailable()) controls.append(roundStart, remaining, closeButton, closeStatus);
  if (hc.enabled) {
    const notices = noticesCard();
    const jump = el("button", "お知らせへ", "text-button today-jump");
    jump.type = "button";
    jump.onclick = () => {
      const title = notices.querySelector("h3");
      title.tabIndex = -1; title.focus(); title.scrollIntoView({block: "start"});
    };
    controls.append(jump);
    host.append(notices);
  }
  const list = el("div", null, "hc-card-list today-items");
  const loading = el("p", "対応待ちを読み込んでいます…", "hc-quiet", {role: "status"});
  queue.append(loading, list);
  const missingRecords = new Set();
  function missing(key, text) {
    if (missingRecords.has(key)) return;
    missingRecords.add(key);
    list.append(el("p", text, "hc-quiet state-note", {role: "alert"}));
  }

  async function appendItems(data) {
    const itemIds = data.items.map(item => item.item_id).filter(Boolean);
    const messageIds = data.items.map(item => item.message_id).filter(Boolean);
    // Marks that could not be read are said so: an unmarked button must not look like "nobody handled this".
    let marks = {items: []}, rounds = {items: []}, incomplete = false;
    if (hc.enabled && itemIds.length) {
      try {marks = await api("hc/followup-marks", {items: itemIds.join(",")});}
      catch {incomplete = true; missing("staff", "確認操作の記録を取得できませんでした。更新して状態を確かめてください。");}
    }
    if (opsAvailable() && messageIds.length) {
      try {rounds = await api("ops/round.marks", {message_ids: messageIds.join(","), since: data.snapshot?.generated_at ?? 0});}
      catch {incomplete = true; missing("round", "巡回の記録を取得できませんでした。更新して状態を確かめてください。");}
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
      const opened = item.opened_at ?? item.last_seen_at ?? item.first_seen_at ?? 0;
      const mergedMarks = {};
      // Reopening keeps the item ID. Only the newest mark per action for the current occurrence applies.
      for (const source of [marksByItem[item.item_id], roundsByMessage[item.message_id]]) {
        for (const mark of Object.values(source || {})) {
          if (Number.isFinite(mark.marked_at) && mark.marked_at >= opened &&
              (!mergedMarks[mark.action] || mark.marked_at > mergedMarks[mark.action].marked_at)) mergedMarks[mark.action] = mark;
        }
      }
      const title = workItemLine({
        kindLabel: labels[item.kind] || item.kind,
        patient: `${item.patient_name || `患者ID ${item.project_id}`}${item.is_archived ? "（アーカイブ済み）" : ""}`,
        place: [item.station_name, item.group_name].filter(Boolean).join(" / "),
        reason: item.reason,
        age_s: item.age_s,
      }, incomplete ? "一部の記録を取得できません" : workItemState(mergedMarks), () => {if (item.message_id) openLinkedMessage(item.project_id, item.message_id); else openLinkedPatient(item.project_id);});
      card.append(title);
      if (opsAvailable() && item.item_id && item.message_id) {
        const actions = el("div", null, "card-actions");
        for (const [action, label] of Object.entries(actionLabels)) {
          if (action === "external_done" && (!hc.resident || !hc.user || !item.external_target)) continue;
          const mark = mergedMarks[action];
          if (mark && action === "confirmed") confirmedItems.add(item);
          const button = el("button", mark ? recordedLabels[action] : label, "button");
          button.disabled = Boolean(mark);
          button.dataset.followupAction = `${item.item_id}:${action}`;
          const status = el("span", null, "hc-quiet", {role: "status"});
          button.onclick = async event => {
            event.stopPropagation();
            if (action === "external_done") {
              const nodes = document.querySelectorAll(`[data-followup-action="${button.dataset.followupAction}"]`);
              for (const node of nodes) node.disabled = true;
              const result = await submitExternalDoneAction(item, button, status);
              if (!result?.applied) for (const node of nodes) node.disabled = false;
              return;
            }
            const result = await submitRoundAction(item, action, button, status);
            if (result?.applied) {
              title.lastElementChild.textContent = `状態: ${recordedLabels[action]}`;
              if (action === "confirmed") {confirmedItems.add(item); updateRound();}
            }
          };
          actions.append(button, status);
        }
        card.append(actions);
      }
      list.append(card);
    }
  }

  // The round walks the open items; those whose 確認 is already on record are not offered again.
  const roundItems = [], confirmedItems = new Set();
  const pendingRound = () => roundItems.filter(item => item.item_id && item.message_id && !confirmedItems.has(item));
  let paged = false;
  function updateRound() {
    const count = pendingRound().length;
    roundStart.disabled = !count;
    remaining.textContent = paged ? `表示中のうち ${count}件` : `巡回対象 ${count}件`;
  }
  roundStart.onclick = () => showRoundScreen(pendingRound(), labels, actionLabels);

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
    await appendItems(data);
    roundItems.push(...data.items);
    paged = Boolean(data.next_cursor);
    updateRound();
    // A snapshot from before the follow-up table existed has not computed them yet: that is not "none found".
    if (!cursor && data.computed === false) list.append(el("p", "対応待ちはまだ集計されていません。次の更新の後に表示されます。", "empty"));
    else if (!cursor && !data.items.length) list.append(el("p", "対応待ちの記録は見つかりませんでした。", "empty"));
    if (data.next_cursor) {
      const more = el("button", "さらに表示", "button");
      more.onclick = async () => {
        if (more.disabled) return;
        more.disabled = true;
        more.textContent = "読み込んでいます…";
        try {
          await load(data.next_cursor);
          const next = more.nextElementSibling?.querySelector("button");
          more.remove();
          next?.focus();
        } catch {
          more.disabled = false;
          more.textContent = "続きをもう一度読み込む";
        }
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
  queue.append(uncounted);

  try {await load();}
  catch (error) {list.replaceChildren(readProblem("対応待ちを読み込めませんでした。", error, showToday));}
  finally {loading.remove();}
  if (focusRound && host.isConnected && (!document.activeElement || document.activeElement === document.body)) {
    (roundStart.disabled || roundStart.hidden ? filter : roundStart).focus();
  }
}
