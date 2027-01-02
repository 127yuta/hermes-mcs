"use strict";
// Today combines the saved MCS queue, the resident-only round and independent ledger reminders.
// The home-care shell registers this screen and supplies the active actor and patient scope.
const roundStates = {confirmed: "confirmed", assigned: "assigned", deferred: "deferred_to_summary", external_done: "external_done"};

const recordError = code => requestErrors[code] || "対象と最新の記録を確認してください。";

// Patients are named by name. The room's MCS ID is a supplement only when two patients shown on
// this screen share a name, or when the name is missing. Two rooms of one patient are one patient: the room pair
// (project_ids) or the ledger patient (patient_id) tells so. A row with neither is one person per room.
const todayNames = new Map(), todayLabels = new Set();
function clearTodayNames() {
  todayNames.clear();
  todayLabels.clear();
}
const todayName = row => (row.heading || row.patient_name || "").trim();
const todayPerson = row => {
  if (Object.hasOwn(row, "project_ids")) {
    const ids = channelIds(row);
    if (ids.length) return `room:${Math.min(...ids)}`;
  }
  return row.patient_id != null ? `patient:${row.patient_id}` : `room:${row.project_id}`;
};
// Sections arrive in any order: when a later one brings a second patient of a shown name, the lines already drawn
// are named again so that every one of them carries its room.
function noteTodayNames(rows) {
  let split = false;
  for (const row of rows) {
    const name = todayName(row);
    if (!name) continue;
    if (!todayNames.has(name)) todayNames.set(name, new Set());
    const people = todayNames.get(name), before = people.size;
    people.add(todayPerson(row));
    split ||= people.size > 1 && people.size !== before;
  }
  if (split) {
    for (const label of todayLabels) if (label.node.isConnected) label.node.textContent = label.text();
    state.detailOpener?.refreshTodayHeading?.();
  }
}
function nameTodayLine(node, text) {
  node.textContent = text();
  todayLabels.add({node, text});
  return node;
}
function todayRoomIdentity(row) {
  const name = todayName(row);
  const number = !name || todayNames.get(name)?.size > 1 ? "MCS ID " + row.project_id : "";
  return {name: name || "患者名未取得", number};
}
function todayPatient(row) {
  const {name, number} = todayRoomIdentity(row);
  return number ? `${name}（${number}）` : name;
}

// The list's place (pages read and the item last opened) is kept per operator, patient scope and kind.
function todayPlace() {
  const key = [hc.actor ?? "", hc.scope ?? "", hc.todayKind || ""].join("|");
  hc.todayPlaces ||= new Map();
  if (!hc.todayPlaces.has(key)) hc.todayPlaces.set(key, {pages: 1, opened: null});
  return hc.todayPlaces.get(key);
}
const todayItemKey = item => item.item_id || `${item.project_id}:${item.message_id || ""}`;

// Keep the receipt control on the row. A cancelled preview has no result and leaves its previous mark intact.
function todayRecordLabel(record, status) {
  if (status?.dataset.keepSnapshot === "record" && status.querySelector("button")) {
    return "詳細を閉じて、一覧で記録の結果を確認してください。";
  }
  return status?.textContent || record.textContent;
}
function refreshTodayRecord(status) {
  const card = state.detailOpener?.closest(".card");
  if (!card?.contains(status) || !state.detailReader?.()) return;
  const record = card.querySelector(".work-item-state")?.firstElementChild;
  if (record) $("detail-content").querySelector(".today-detail-record").textContent = todayRecordLabel(record, status);
}

// A missing response may follow a successful write. Offer receipt reads, never a second confirm.
function checkTodayReceipt(run, status, leave) {
  const info = el("span", "記録の結果を確認できません。再送せずに処理結果を確認してください。");
  const check = el("button", "処理結果を確認", "button");
  status.replaceChildren(info, check);
  refreshTodayRecord(status);
  return new Promise(resolve => {
    if (leave) {
      const exit = el("button", "一覧に戻って確認", "text-button");
      exit.onclick = () => {leave(); resolve(null);};
      status.append(exit);
    }
    check.onclick = async () => {
      if (check.disabled || !status.isConnected) return;
      check.disabled = true;
      info.textContent = "記録を照会しています…";
      const result = await run.read();
      if (!status.isConnected) {resolve(null); return;}
      if (result.outcome === "applied" || result.outcome === "rejected") {
        if (result.outcome === "applied") navBadgesStale();
        resolve(result);
        return;
      }
      info.textContent = `${requestOutcomes[result.outcome] || requestOutcomes.unknown}。時間をおいてもう一度確認してください。`;
      check.disabled = false;
    };
    check.focus();
  });
}

async function recordToday({kind, body, button, status, approve, applied, failure, leave, lookup}) {
  const label = button.textContent;
  button.disabled = true;
  status.textContent = "対象を確認しています…";
  status.dataset.keepSnapshot = "record";
  refreshTodayRecord(status);
  let done = false;
  try {
    const run = await runOpsCommand(kind, body, async preview => {
      if (!button.isConnected || !status.isConnected) return false;
      const ok = !approve || await approve(preview);
      return ok && button.isConnected && status.isConnected;
    }, lookup);
    if (!run) {status.textContent = ""; return false;}
    const waiting = run.uncertain ? "通信が途切れたため記録を照会しています…" : "受理されました。記録の反映を確認しています…";
    const start = batchNow();
    let result;
    if (kind === "round" && body.item_ids) {
      result = await batchStep(status, waiting, () => run.receipt);
      if (!run.uncertain && result.outcome === "applied") batchTimes.roundReceipt = batchNow() - start;
    } else {
      status.textContent = waiting;
      refreshTodayRecord(status);
      result = await run.receipt;
    }
    if (!status.isConnected) return false;
    if (result.outcome !== "applied" && result.outcome !== "rejected") {
      result = await checkTodayReceipt(run, status, leave);
    }
    if (!result) return false;
    if (result.outcome === "rejected") {
      status.textContent = `${failure}。${recordError(result.error)}`;
      return false;
    }
    done = true;
    button.textContent = applied;
    if (document.activeElement === document.body || status.contains(document.activeElement)) {
      status.tabIndex = -1;
      status.focus();
    }
    status.textContent = `${applied}。記録に反映されました。`;
    return {applied: true, commandId: run.answer.receipt.command_id, entries: run.preview.payload.entries};
  } catch (error) {
    status.textContent = `${failure}。${recordError(error.code || error.message)}`;
    return false;
  } finally {
    delete status.dataset.keepSnapshot;
    refreshTodayRecord(status);
    status.closest(".hc-today")?.refreshRecordGuard?.();
    if (!done) {
      button.textContent = label;
      button.disabled = false;
      if (button.isConnected && document.activeElement === document.body) button.focus();
    }
  }
}

function itemFields(item) {
  return [["患者", todayPatient(item)], ["検出", Number.isFinite(item.first_seen_at) ? postTime(item.first_seen_at) : "日時未取得"],
    ["検出理由", item.reason]];
}

async function readablePost(item) {
  return reviewPost(await readEvidence(item.project_id, item.message_id));
}

function reviewPost(row) {
  if (row.body_state !== "full" || row.body_complete === false) throw new Error("message_not_found");
  return el("article", null, "review-post",
    el("h3", `投稿 #${row.message_id}　${postTime(row.posted_at_ts)}`),
    el("p", row.sender_name || "投稿者未取得"), postBody(row));
}

// A preview is built from the latest snapshot. Match it to the text the operator actually saw.
function checkRoundSource(row, payload) {
  if (row?.source_hash && row.source_hash !== payload.source_hash) throw new Error("source_changed");
}

async function submitRoundAction(item, action, button, status, frame = null) {
  const body = {project_id: item.project_id, message_id: item.message_id, state: roundStates[action]};
  const approve = async ({payload}) => {
    const row = frame?.message || (!frame && action === "confirmed" ? await readEvidence(item.project_id, item.message_id) : null);
    if (!button.isConnected) return false;
    checkRoundSource(row, payload);
    if (action !== "confirmed" || (frame && (!frame.original || frame.original.open))) return true;
    return reviewAction({title: "投稿の確認を記録", fields: itemFields(item), controls: [reviewPost(row)], accept: "確認を記録"});
  };
  return recordToday({kind: "round", body, button, status, approve, applied: recordedLabels[action],
    failure: "記録できませんでした", leave: frame?.close});
}

const outsideChannels = {phone: "電話", fax: "FAX", in_person: "対面", other: "その他"};
const outsideKind = kind => kind === "message" ? "投稿" : itemKindLabel(kind);

async function submitExternalDoneAction(item, button, status, frame = null) {
  const channel = el("select", null, "", {required: true});
  channel.append(new Option("手段を選んでください", ""));
  for (const [key, label] of Object.entries(outsideChannels)) channel.append(new Option(label, key));
  const fields = [...itemFields(item), ["対象", outsideKind(item.external_target.target_kind)]];
  let draft = "";
  while (button.isConnected) {
    const reason = await reviewAction({title: "MCSの外での対応を記録", fields, controls: [reviewField("対応手段（必須）", channel)],
      reason: {label: "対応内容と理由（必須・記録に残ります）", limit: 2000, value: draft}, accept: "記録内容を確認"});
    if (!reason || !button.isConnected) return false;
    const body = {item: item.item_id, channel: channel.value, reason, ...item.external_target};
    let revise = false;
    const approve = async ({payload}) => {
      if (payload.project_id !== item.project_id || payload.channel !== body.channel || payload.reason !== body.reason
          || Object.entries(item.external_target).some(([key, value]) => payload[key] !== value)) throw new Error("request_changed");
      const ok = await reviewAction({title: "対応済みとして記録しますか", fields: [...fields,
        ["対応手段", outsideChannels[payload.channel]], ["対応内容と理由", payload.reason]],
        description: "記録はこの画面から取り消せません。MCSのチャットには送信しません。", accept: "対応済みと記録"});
      revise = !ok;
      return ok;
    };
    const result = await recordToday({kind: "external", body, button, status, approve, applied: recordedLabels.external_done,
      failure: "外部対応を記録できませんでした", leave: frame?.close});
    if (!revise) return result;
    draft = reason;
  }
  return false;
}

function roundEstimate() {
  const read = batchTimes.roundLoad ?? (batchTimes.post == null ? null : 2 * batchTimes.post);
  const receipt = batchTimes.roundReceipt;
  const wait = receipt == null ? "数秒〜数分" : batchDuration(receipt);
  const steps = `本文の準備 ${read == null ? "計測中" : batchDuration(read)} ／ 記録の反映 ${wait}`;
  if (read == null || receipt == null) return `目安　${steps}`;
  return `目安　合計${batchDuration(read + receipt)}（読む時間を除く）　${steps}`;
}

async function submitRoundBatch(batchItems, button, frame) {
  const first = batchItems[0], count = batchItems.length;
  const started = batchNow();
  const body = {project_id: first.project_id, item_ids: batchItems.map(item => item.item_id)};
  const approve = async ({payload}) => {
    if (payload.project_id !== first.project_id || payload.entries?.length !== count
        || payload.entries.some((entry, i) => !entry.entry_command_id || entry.message_id !== batchItems[i].message_id)) throw new Error("item_not_found");
    if (!frame.current()) return false;
    if (batchItems.some(item => item.project_id !== first.project_id)) throw new Error("item_not_found");
    const messages = batchItems.map(item => item.message_id).join(",");
    const data = await batchStep(frame.status, `投稿${count}件の本文を読み込んでいます…`,
      () => api("evidence", {project: first.project_id, messages}));
    if (!frame.current()) return false;
    if (data?.project_id !== first.project_id || !Array.isArray(data.items) || data.items.length !== count ||
        data.items.some((row, i) => row?.project_id !== first.project_id || row.message_id !== batchItems[i].message_id ||
          row.body_complete !== true)) throw new Error("item_not_found");
    data.items.forEach((row, i) => checkRoundSource(row, payload.entries[i]));
    const posts = data.items.map(reviewPost);
    batchTimes.roundLoad = batchNow() - started;
    frame.status.textContent = `${count}件の本文を取得しました。`;
    const box = el("input", null, "", {type: "checkbox", required: true});
    const checked = el("label", null, "review-batch-check", box, el("span", `${count}件すべての本文を確認しました`));
    const wait = batchTimes.roundReceipt == null ? "数秒〜数分" : batchDuration(batchTimes.roundReceipt);
    const accepted = await reviewAction({title: "新着をまとめて確認",
      estimate: batchEstimate(`記録の反映の目安　${wait}`, "結果を約5分間、自動で確認します。"),
      fields: [["患者", todayPatient(first)],
      ["記録対象", `${itemKindLabel("mention")} ${count}件`]], description: "投稿をすべて読み、最後の確認欄にチェックを入れてください。",
      controls: [...posts, checked], accept: `${count}件の確認を記録`});
    if (!accepted || !frame.current()) return false;
    frame.status.textContent = `${count}件の確認を送信しています…`;
    return true;
  };
  return recordToday({kind: "round", body, button, status: frame.status, approve, applied: `${count}件を確認済み`,
    failure: "まとめて確認できませんでした", leave: frame.close});
}

async function withdrawRoundAction(item, commandId, button, frame) {
  return recordToday({kind: "round", button, status: frame.status, leave: frame.close, applied: "やり直しました",
    failure: "やり直せませんでした", body: {project_id: item.project_id, message_id: item.message_id, confirmation_command_id: commandId}});
}

// A daily close has no single project. Never query the patient-only receipt endpoint for it.
async function closingReceipt({command_id}, {payload}) {
  try {
    if (!command_id || !payload.close_date || !payload.input_hash) return {outcome: "unknown"};
    const history = await api("ops/closing.history", {date: payload.close_date});
    const applied = history.items.some(row => row.command_id === command_id && row.close_date === payload.close_date
      && row.input_hash === payload.input_hash && row.version > 0);
    return {outcome: applied ? "applied" : "unknown"};
  } catch {return {outcome: "result_unavailable"};}
}

// The care ledger's contacts without a reply, by who follows up. A ledger that could not be read is not zero.
function closingContacts({total, by_staff}) {
  const staff = by_staff.map(row => `${staffLabel(row.staff_id)} ${observedCount(row.count)}`);
  const rest = total - by_staff.reduce((sum, row) => sum + row.count, 0);
  if (rest > 0) staff.push(`ほか ${observedCount(rest)}`);
  return observedCount(total) + (staff.length ? `（${staff.join("、")}）` : "");
}

async function submitClosing(button, status) {
  const approve = ({payload, closing}) => {
    if (!payload.close_date || !payload.input_hash || closing?.input_hash !== payload.input_hash
        || !Number.isInteger(closing.uncounted_count)) throw new Error("bad_preview");
    const {contacts} = closing;
    const scope = Array.isArray(payload.project_ids) ? `閲覧を許可された${payload.project_ids.length}室` : "閲覧を許可された全ルーム";
    return reviewAction({title: "今日を締めますか", fields: [["対象日", payload.close_date], ["対象範囲", scope],
      ...closingFields(closing.counts), ["未集計", `${closing.uncounted_count}室`],
      ...(contacts ? [["返事の記録がない連絡", closingContacts(contacts)]] : [])],
      description: "表示範囲の絞り込みは適用されません。処理時点の確認状況を記録します。未確認の投稿は翌日に引き継ぎます。" +
        (contacts?.total > 0 ? `返事の記録がない連絡は、締めには記録せず「今日」に残ります${
          hc.scope === "all" ? "" : "（患者の範囲を「全体」にすると見られます）"}。` : "") +
        "対応の完了を示すものではありません。",
      accept: "今日の締めを記録"});
  };
  return recordToday({kind: "closing", lookup: closingReceipt, body: {}, button, status, approve, applied: "今日を締めました", failure: "締められませんでした"});
}

function closingHistory() {
  const panel = el("details", null, "today-history"), summary = el("summary", "締めの履歴");
  const rows = el("div", null, "closing-records");
  let turn = 0;
  async function read() {
    const current = ++turn;
    rows.replaceChildren(el("p", "履歴を読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const {items, restricted} = await api("ops/closing.history");
      if (turn !== current || !panel.isConnected || !panel.open) return;
      const refresh = el("button", "履歴を更新", "text-button", {onclick: read});
      rows.replaceChildren(refresh);
      if (!items.length) rows.append(el("p", "締めの記録はありません。", "hc-quiet"));
      else rows.append(el("p", "直近100件まで。各回の締めで集計した範囲の件数です。画面の絞り込みは反映されません。" +
        (restricted ? "未集計の部屋数は、この画面で閲覧できる範囲の件数です。" : ""), "hc-quiet"));
      for (const row of items) rows.append(closingEntry(row));
    } catch (error) {
      if (current !== turn) return;
      if (error?.initialSnapshotPending) {
        rows.replaceChildren(el("p", INITIAL_SNAPSHOT_NOTE, "hc-quiet", {role: "status"}));
      } else {
        rows.replaceChildren(readProblem("締めの履歴を読み込めませんでした。", error, read));
      }
    }
  }
  panel.ontoggle = () => {
    if (panel.open) read();
    else {turn++; rows.replaceChildren();}
  };
  panel.append(summary, rows);
  return {panel, read};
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
  // On short phones the entire round scrolls. Its navigation can wrap as
  // text grows. Leave room for the focused reply below it or let it scroll.
  const layout = globalThis.ResizeObserver && new ResizeObserver(() => {
    const height = overlay.firstElementChild.offsetHeight;
    overlay.classList.toggle("pin-heading", overlay.clientHeight - height >= 144);
    overlay.style.setProperty("--round-heading", height + "px");
  });
  const close = () => {
    if (state.closed) return;
    state.closed = true;
    layout?.disconnect();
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
    head.append(exit, el("strong", state.count ? `残り ${state.count - state.index} 件（${state.index + 1}/${state.count}）` : "残り 0 件"));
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
    if (state.count) head.append(navigation);
    overlay.append(head, body, status, actions);
    layout?.disconnect();
    layout?.observe(overlay);
    layout?.observe(head);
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

async function roundEvidence(item, frame, evidence) {
  const project = item.project_id, current = frame.current;
  const started = batchNow();
  const message = await readEvidence(project, item.message_id);
  if (!current()) return;
  batchTimes.post = batchNow() - started;
  const reply = Boolean(message.parent_id);
  const target = post(message, true, item);
  frame.message = message;
  frame.original = target.querySelector(".post-original");
  evidence.replaceChildren(el("h3", `${reply ? "確認する返信" : "本文と根拠"} · #${message.message_id}`), target);
  const complete = message.body_state === "full" && message.body_complete !== false;
  if (!complete) evidence.prepend(el("p", "本文をすべて取得できていないため、確認は記録できません。", "state-note"));
  const ready = loaded => {
    for (const button of frame.actions.querySelectorAll("button")) {
      if (!button.dataset.evidence) continue;
      if (loaded && complete) delete button.dataset.hold;
      else button.dataset.hold = "loading";
      button.disabled = Boolean(button.dataset.hold) || frame.locked();
    }
  };
  if (reply && message.parent_available === false) {
    evidence.append(el("p", "元の投稿は未取得です。保存済みの返信だけを表示しています。", "state-note"));
    ready(true);
    return;
  }
  let root = message;
  if (reply) {
    root = await readEvidence(project, message.parent_id);
    if (!current()) return;
    evidence.append(el("h3", `元の投稿 · #${root.message_id}`), post(root, true, item));
  }
  const {thread, readReplies} = replySection({source: root, project, current, ready,
    scrollPanel: () => scroller(frame.body, frame.body.parentElement),
    selectedId: reply ? message.message_id : null, render: row => post(row, true, item)});
  evidence.append(thread);
  await readReplies();
}

// Keep the final item reversible until the user explicitly leaves this round.
// Restore the original order even when several nonadjacent items were recorded in one batch.
function roundProgress(items, queue) {
  const recorded = [];
  const advance = (frame, current, entries) => {
    const position = queue.indexOf(current);
    const removedBefore = queue.slice(0, position).filter(item => entries.some(entry => entry.item === item)).length;
    for (const entry of entries) {
      recorded.push(entry);
      queue.splice(queue.indexOf(entry.item), 1);
    }
    frame.syncCount(queue.length);
    if (!queue.length) frame.render();
    else frame.go(Math.min(position - removedBefore, queue.length - 1));
  };
  const controls = frame => {
    const last = recorded.findLast(entry => entry.action !== "external_done");
    if (!queue.length) {
      const summary = el("ul", null, "round-summary");
      for (const {item, action} of recorded) {
        summary.append(el("li", null, "", el("span", `${todayPatient(item)}　投稿 #${item.message_id}`),
          el("strong", recordedLabels[action])));
      }
      frame.body.append(el("h2", `今回の巡回で${recorded.length}件を記録しました`),
        el("p", "この巡回で開いた分の結果です。一覧に戻ると最新の状態を読み込みます。", "hc-quiet"), summary);
      if (recorded.some(entry => entry.action === "external_done")) {
        frame.body.append(el("p", "MCSの外での対応記録は、ここから取り消せません。", "state-note"));
      }
      frame.actions.append(el("button", "一覧に戻る", "button button-primary round-finish", {onclick: frame.close}));
    }
    const undo = el("button", "やり直す", "button round-undo");
    undo.disabled = !last;
    if (!last) {
      if (queue.length) frame.actions.append(undo);
      return;
    }
    const {item, action, commandId} = last;
    // The post number matches the evidence headings of this screen, which tell two posts of one patient apart.
    const target = el("span", `${recordedLabels[action]}　${todayPatient(item)}　投稿 #${item.message_id}`);
    target.id = "round-undo-target";
    undo.setAttribute("aria-describedby", target.id);
    undo.onclick = () => frame.guard(async () => {
      const withdrawn = await withdrawRoundAction(item, commandId, undo, frame);
      if (!withdrawn?.applied) return;
      recorded.splice(recorded.indexOf(last), 1);
      const position = items.indexOf(item), next = queue.findIndex(candidate => items.indexOf(candidate) > position);
      queue.splice(next < 0 ? queue.length : next, 0, item);
      frame.syncCount(queue.length);
      frame.go(queue.indexOf(item));
    });
    frame.actions.append(el("div", null, "round-last", target, undo));
  };
  return {advance, controls};
}

function roundBatch(queue, item, limits) {
  // The server rechecks the actual command before preview and on submit. Never submit a second group automatically.
  const eligible = queue.filter(row => row.project_id === item.project_id && row.item_id && row.message_id && row.kind === "mention");
  const groups = [];
  let group, left;
  for (const row of eligible) {
    const size = (limits?.entry_bytes ?? 0) + String(row.message_id).length;
    if (!group || group.length >= (limits?.max_items ?? 100) || size > left) {
      group = [];
      groups.push(group);
      left = (limits?.budget ?? Infinity) - String(item.project_id).length;
    }
    group.push(row);
    left -= size;
  }
  const rows = groups.find(part => part.includes(item)) || [];
  return {rows, remaining: eligible.length - rows.length};
}

// Several reasons can name the same external target. A different task revision is a new target.
function outsideTargetKey(item) {
  return item.external_target && JSON.stringify([item.project_id, Object.entries(item.external_target).sort()]);
}

async function showRoundScreen(items, labels, actionLabels, outside = new Set()) {
  const queue = items.filter(item => item.message_id);
  if (!queue.length) return;
  const progress = roundProgress(items, queue);
  stepScreen("巡回", queue.length, async (index, frame) => {
    if (!queue.length) {progress.controls(frame); return;}
    const item = queue[index];
    frame.body.append(el("h2", `${todayPatient(item)} — ${labels[item.kind] || itemKindLabel(item.kind)}`));
    frame.body.append(el("p", `${item.reason} — 検出 ${postTime(item.first_seen_at)}`, "hc-quiet"));
    const evidence = el("div", null, "round-evidence");
    evidence.append(el("p", "投稿を読込中…", "empty"));
    frame.body.append(evidence);
    const waitForEvidence = button => {
      button.disabled = true;
      button.dataset.hold = "loading";
      button.dataset.evidence = "1";
    };
    const {rows: batchItems, remaining} = roundBatch(queue, item, hc.roundBatch);
    let batch;
    if (batchItems.length > 1) {
      const rest = remaining ? `（残り${remaining}件は別に確認）` : "";
      batch = el("button", `この患者の新着${batchItems.length}件をまとめて確認${rest}`, "button round-batch");
      waitForEvidence(batch);
      batch.onclick = () => frame.guard(async () => {
        const result = await submitRoundBatch(batchItems, batch, frame);
        if (result?.applied) {
          progress.advance(frame, item, result.entries.map((entry, i) =>
            ({item: batchItems[i], commandId: entry.entry_command_id, action: "confirmed"})));
        }
      });
    }
    for (const [action, label] of Object.entries(actionLabels)) {
      if (action === "external_done" && (!hc.resident || !hc.user || !item.external_target || outside.has(outsideTargetKey(item)))) continue;
      const button = el("button", label, "button round-action");
      button.dataset.roundAction = action;
      if (action === "confirmed") {button.classList.add("button-primary"); waitForEvidence(button);}
      button.onclick = () => frame.guard(async () => {
        const result = action === "external_done"
          ? await submitExternalDoneAction(item, button, frame.status, frame)
          : await submitRoundAction(item, action, button, frame.status, frame);
        if (result?.applied) {
          if (action === "external_done") outside.add(outsideTargetKey(item));
          progress.advance(frame, item, [{item, action, commandId: result.commandId}]);
        }
      });
      frame.actions.append(button);
    }
    const estimate = batch && el("p", roundEstimate(), "batch-estimate", {id: "round-estimate"});
    if (batch) {
      batch.setAttribute("aria-describedby", estimate.id);
      frame.actions.append(batch, estimate);
    }
    progress.controls(frame);
    try {
      await roundEvidence(item, frame, evidence);
      if (estimate && frame.current() && queue[index] === item) estimate.textContent = roundEstimate();
    } catch (error) {
      if (!frame.current() || queue[index] !== item) return;
      evidence.replaceChildren(readProblem("投稿を読み込めませんでした。", error, () => frame.render()));
    }
  }, () => showToday({focusRound: true}));
}

function elapsedLabel(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return acquisitionLabel("not_fetched");
  if (seconds < 60) return "1分未満";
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
  return recordedLabels[latest.action] || "記録あり";
}
// Rows keep their original one-step destination. Only the separate detail control opens a reader.
// Its lifetime is the intersection of the screen, the row, the staff member and the shared panel.
function closeTodayDetail(container) {
  if (state.detailOpener && container.contains(state.detailOpener)) closeDetail();
}
let todayLineNumber = 0;
function workItemLine({patient, identity, subject, time, body, action, open, allowed, fields, evidence}) {
  const view = hcViewReads.follow(careRangeGuard()), id = "today-target-" + ++todayLineNumber;
  patient.id = id;
  subject.id = id + "-subject";
  const head = el("button", null, "text-button today-item-open" + (evidence ? " work-item-head" : ""),
    {type: "button", title: action}, patient, subject, time, el("span", action, evidence ? "sr-only" : "chip chip-link"));
  const detail = el("button", "詳細", "text-button today-item-detail", {type: "button",
    "aria-controls": "detail", "aria-expanded": "false", "aria-describedby": patient.id + " " + subject.id});
  const line = el("div", null, "today-item-line " + (evidence ? "work-item-line" : "today-board-name"),
    head, body, detail);
  const live = () => view() && detail.isConnected && hc.page?.contains(detail) && allowed();
  const select = () => {
    if (!live()) return null;
    const host = line.closest(".hc-today");
    host.cancelAdoption();
    return host;
  };
  const follow = messageId => {
    const host = select();
    if (host && !host.holdForRecord()) return open(messageId);
  };
  head.onclick = () => follow();
  // The shared heading can fold a long name. Keep the identifier in its visible number field.
  detail.refreshTodayHeading = () => {
    const {name, number} = identity();
    $("detail-title").textContent = name;
    $("detail-position").replaceChildren(el("span", (number ? "　" : "") + subject.textContent, "post-reference"));
    if (number) $("detail-position").prepend(el("span", number, "record-number"));
  };
  detail.onclick = () => {
    if (!select()) return;
    if (state.detailOpener === detail) return closeDetailByReader();
    if (line.nextElementSibling?.matches(".today-detail-denied")) line.nextElementSibling.remove();
    const anchor = visibleListAnchor(scroller(), [detail], node => node);
    const reader = postReadGuard(), same = () => reader() && live();
    const more = el("div", null, "today-item-evidence");
    const go = el("button", action, "button", {type: "button", hidden: Boolean(evidence)});
    const panel = el("div", null, "today-item-panel", kv(fields()), more, go);
    detail.refreshTodayHeading();
    openItemPanel(panel, detail);
    const run = detailRun;
    state.detailReader = same;
    const followFromDetail = messageId => {
      if (!run.current() || !same()) return;
      closeDetailByReader();
      return follow(messageId);
    };
    go.onclick = () => {if (!go.hidden) return followFromDetail();};
    const restore = () => {
      if (!same()) return;
      anchor?.restore(detail, scroller());
      detail.scrollIntoView?.({block: "nearest", inline: "nearest"});
    };
    state.detailReturn = restore;
    if (!detailSheet?.matches) restore();
    if (evidence) return evidence({box: more, run, same, go, line, followFromDetail});
  };
  return line;
}

// An item ID survives reopening. Match the occurrence too, and never display another post's excerpt.
function todayEvidenceMatches(row, item) {
  const target = row.external_target;
  return item?.state === "open" && item.closed_at == null && item.item_id === row.item_id && visibleChannel(item) &&
    item.project_id === row.project_id && item.kind === row.kind && item.message_id === row.message_id &&
    item.signal_key === row.signal_key && item.first_seen_at === row.first_seen_at && item.last_seen_at === row.last_seen_at &&
    (!target?.request_id || item.facts?.request_id === target.request_id) &&
    (!target?.loop_artifact_id || item.loop_candidate?.artifact_id === target.loop_artifact_id) &&
    Array.isArray(item.missing) && item.missing.every(text => typeof text === "string") &&
    Array.isArray(item.evidence) && item.evidence.every(entry => typeof entry?.text === "string" &&
      (entry.project_id == null || entry.project_id === row.project_id) &&
      (entry.kind === "loop_evidence" ? row.kind === "loop" : entry.kind === "post" &&
        Number.isSafeInteger(entry.message_id) && entry.message_id > 0 && (!row.message_id || entry.message_id === row.message_id)));
}
async function todayEvidence(row, reader) {
  const {box, run, same, go, line, followFromDetail} = reader;
  const current = () => {
    if (!run.current()) return false;
    if (same()) return true;
    closeDetail();
    return false;
  };
  if (!current()) return;
  const mismatch = () => box.replaceChildren(el("p", "一覧の項目と照合できません。閉じて「今日」を更新してください。",
    "state-note", {role: "alert"}));
  if (!/^[0-9a-f]{32}$/.test(row.item_id)) return mismatch();
  box.replaceChildren(el("p", "根拠を読み込んでいます…", "hc-quiet", {role: "status"}));
  try {
    const data = await api("item", {id: row.item_id}, {signal: run.signal});
    if (!current()) return;
    const item = data.item;
    if (!todayEvidenceMatches(row, item) || (state.generation && data.snapshot?.generation_id !== state.generation)) return mismatch();
    const facts = item.facts || {}, entries = [];
    if (item.kind === "task" && facts.request_id) entries.push(["依頼", facts.request_title], ["担当", facts.assignee],
      ["期限", facts.due_date ? longDay(facts.due_date) : ""], ["依頼の状態", requestStatusLabel(facts.request_status)]);
    if (item.kind === "loop" && facts.loop_description) entries.push(["候補", facts.loop_description]);
    // A request or signal can name its posts only in the verified detail, sometimes more than one.
    const posts = row.message_id == null ? item.evidence.filter(entry => entry.kind === "post") : [];
    for (const entry of item.evidence) {
      const source = entry.kind === "post" ? [postTime(entry.posted_at), entry.sender_name].filter(Boolean).join("　") : "";
      const excerpt = el("div", null, "", source ? el("small", source, "hc-quiet") : null, el("p", entry.text || "本文未取得"));
      if (posts.includes(entry)) {
        const id = entry.message_id, label = posts.length === 1 ? "元の投稿を開く" : `投稿 #${id} を開く`;
        excerpt.append(el("button", label, "button", {type: "button", onclick: () => followFromDetail(id)}));
      }
      entries.push([entry.kind === "post" ? "投稿の抜粋" : "候補の引用", excerpt]);
    }
    for (const text of item.missing) entries.push(["見つかっていないこと", text]);
    box.replaceChildren(entries.length ? kv(entries) : el("p", "表示できる根拠がありません。", "hc-quiet"));
    go.hidden = posts.length > 0;
  } catch (error) {
    if (!current()) return;
    if (patientReadDenied(error)) {
      const opener = state.detailOpener;
      closeDetail();
      const note = el("p", "この項目を表示できません。職員と患者の範囲を確認してください。",
        "state-note today-detail-denied", {role: "alert"});
      line.after(note);
      // Dismissing the full heading can move focus to its button inside the now hidden detail.
      if (document.activeElement === document.body || $("detail").contains(document.activeElement)) restoreFocus(opener);
      if (line.contains(document.activeElement)) note.scrollIntoView({block: "nearest", inline: "nearest"});
    } else if (["cursor_scope_or_generation_changed", "item_not_found"].includes(error?.code)) mismatch();
    else box.replaceChildren(readProblem("根拠を読み込めませんでした。", null, () => todayEvidence(row, reader), current));
  }
}


// A visit's own notice carries its planned day; any other date is a forecast.
const noticeDateLabel = row => row.visit_id ? "予定日" : "見込み日";

// A reason alone applies as long as this exact notice exists. A date includes the chosen day.
function noticeReview(row, patient, undo) {
  const fields = [["患者", patient], ["お知らせ", row.detail || row.label], [noticeDateLabel(row), row.due && dayLabel(row.due)]];
  if (undo) return reviewAction({title: "確認を取り消す", fields: [...fields, ["期限", row.ack.until], ["理由", row.ack.note]],
    description: "このお知らせを未確認に戻します。", accept: "未確認に戻す"});
  const until = el("input"), note = el("textarea");
  until.type = "date"; until.min = siteToday();
  note.maxLength = 200; note.rows = 2; note.autocomplete = "off";
  return reviewAction({title: "お知らせの確認を記録", fields, accept: "確認を記録",
    description: "期限か理由のどちらかを入力してください。訪問の予定や実績は変わりません。",
    controls: [reviewField("確認済みにする期限", until, "指定日の翌日から、条件に当てはまれば再び表示します。"),
      reviewField("理由（200字以内）", note, "期限を空欄にすると、このお知らせは確認済みに残ります。")],
    collect: problems => {
      if (until.value || note.value.trim()) return {notice_id: row.notice_id, until: until.value, note: note.value.trim()};
      problems.show([{input: note, text: "期限を選ぶか、理由を入力してください。"}]);
      until.oninput = () => {if (until.value) problems.unmark(note);};
      return null;
    }});
}

const NO_NEXT_VISIT = "core.no_next_visit";

// A new operator can rebuild Today while another card is still recording the same notice.
// Keep only the notice key and a completion signal. A stale row must be read again, even after completion.
const noticeWrites = new Map();
let noticeWriteTurn = 0;

function noticeRow(card, row, undo) {
  const patient = ledgerIdentity(row.patient || row.patient_name, row.patient_id);
  const line = el("li", null, "notice-row");
  line.noticeId = row.notice_id;
  line.patientId = row.patient_id;
  const open = tab => {
    if (!line.isConnected || !scopeAllowsPatient(row.patient_id)) return;
    const back = row.notice_id && {screen: "today", noticeId: row.notice_id};
    return openPatient(row.patient_id, {back, tab});
  };
  const head = el("button", patient, "text-button notice-patient");
  head.type = "button";
  head.onclick = () => open();
  const priority = row.priority === "high" ? chip("要対応", "warn") : chip("要確認");
  const info = el("div", null, "notice-info", el("div", null, "notice-title", priority, head));
  const description = row.detail || row.label;
  if (description) info.append(el("p", description));
  if (row.due) info.append(el("p", `${noticeDateLabel(row)}　${dayLabel(row.due)}`, "hc-quiet"));
  if (undo) {
    const ack = row.ack;
    info.append(el("p", [ack.until && `${dayLabel(ack.until)}まで`, ack.note].filter(Boolean).join("　"), "hc-quiet"));
  }
  const actions = el("div", null, "notice-actions");
  // An acknowledgement does not settle this one, nor a module's notice in its place: the row leads to where the visit is planned.
  if (!undo && [row.rule, row.supersedes].includes(NO_NEXT_VISIT) && row.patient_id && !hc.readOnly) {
    actions.append(el("button", "訪問を予定する", "text-button notice-plan", {type: "button",
      "aria-label": `訪問を予定する　${patient}`,
      onclick: () => open("visits")}));
  }
  const act = el("button", undo ? "確認を取り消す…" : "確認を記録…", "button notice-action");
  act.type = "button";
  act.setAttribute("aria-label", `${undo ? "確認を取り消す" : "確認を記録"}　${patient}　${description || ""}`);
  const outcome = el("div", null, "notice-outcome", {role: "status"});
  actions.append(act);
  line.append(info, actions, outcome);
  if (!undo) noticeContact(line, info, actions, row, patient);
  const needsRefresh = () => {
    const pending = noticeWrites.get(row.notice_id) || card.noticeOverlap?.get(row.notice_id);
    if (!pending) return false;
    act.disabled = true;
    const reload = el("button", "お知らせを更新する", "text-button", {type: "button", disabled: true});
    reload.onclick = () => !reload.disabled && loadNotices(card, {showAcked: undo, from: line});
    outcome.append(reload);
    pending.then(() => {reload.disabled = false;});
    return true;
  };
  if (needsRefresh()) return line;
  act.onclick = async () => {
    if (act.disabled || card.saving || needsRefresh()) return;
    if (!hc.actor) {
      outcome.textContent = "確認を記録する操作者を選んでください。";
      focusOperator();
      return;
    }
    const sameReader = careScopeGuard();
    const choice = await (card.review = noticeReview(row, patient, undo));
    if (!choice || !line.isConnected || !sameReader() || card.saving || needsRefresh()) return;
    // A read started before this decision must not reopen the same action.
    card.noticeReads?.cancel();
    card.removeAttribute("aria-busy");
    card.saving = true;
    let finish;
    noticeWrites.set(row.notice_id, new Promise(done => {finish = done;}));
    noticeWriteTurn++;
    syncContactRefresh(card);
    act.recordOwner = sameReader;
    act.disabled = true;
    outcome.classList.add("actor-restricted");
    outcome.refreshActor = () => {
      outcome.hidden = !sameReader();
      // Only the current operator's receipt should keep the screen from refreshing automatically.
      if (!outcome.hidden && act.recordOwner) act.dataset.keepSnapshot = "notice";
      else delete act.dataset.keepSnapshot;
      card.closest(".hc-today")?.refreshRecordGuard?.();
    };
    outcome.refreshActor();
    outcome.textContent = "記録しています…";
    // Keep a neutral place to resume from while the submit button is disabled.
    outcome.tabIndex = -1;
    if (document.activeElement === act || document.activeElement === document.body) outcome.focus({preventScroll: true});
    try {
      const verify = data => {
        const record = data?.record;
        return record?.notice_key === row.notice_id && Number.isSafeInteger(record?.ack_id) && record.ack_id > 0
          && (undo ? record.ack_id === row.ack.ack_id : record.until === choice.until);
      };
      if (undo) await hcPost("notice.unack", {id: row.ack.ack_id}, {verify});
      else await hcPost("notice.ack", {values: choice}, {verify});
    } catch (error) {
      act.disabled = error.code === "outcome_unknown";
      outcome.textContent = act.disabled ? "保存結果を確認できませんでした。お知らせを更新して記録を確かめてください。" :
        error.message || "記録できませんでした。";
      if (act.disabled) {
        const reload = el("button", "お知らせを更新する", "text-button");
        reload.onclick = () => sameReader() && loadNotices(card, {showAcked: undo, from: line});
        outcome.append(reload);
        if (sameReader() && document.activeElement === outcome) reload.focus();
      }
      return;
    } finally {
      noticeWrites.delete(row.notice_id);
      noticeWriteTurn++;
      finish();
      card.saving = false;
      syncContactRefresh(card);
      if (!act.disabled || !line.isConnected) delete act.recordOwner;
      outcome.refreshActor();
    }
    const message = undo ? `${patient}の確認を取り消しました。` : `${patient}の確認を記録しました。`;
    if (line.isConnected && sameReader()) await loadNotices(card, {showAcked: undo, message, from: line});
    // A draft in a different row can keep this confirmed row on screen.
    if (card.contains(line)) outcome.textContent = undo ? "確認を取り消しました。" : "確認を記録しました。";
    delete act.recordOwner;
    outcome.refreshActor();
  };
  return line;
}

function noticeList(card, rows, undo) {
  const list = el("ul", null, "hc-notice-list");
  for (const row of rows) list.append(noticeRow(card, row, undo));
  return list;
}

function noticeToolbar(card, title = "台帳のお知らせ") {
  const bar = el("div", null, "notice-toolbar", el("h3", title));
  if (card.toQueue) bar.append(el("button", null, "text-button today-return", icon("list"), el("span", "確認項目へ"), {
    type: "button", "aria-label": "MCSの確認項目へ戻る", onclick: card.toQueue,
  }));
  return bar;
}

function focusNoticeTitle(card, reveal) {
  const heading = card.querySelector("h3");
  heading.tabIndex = -1;
  if (reveal) focusReadingStart(heading, card);
  else heading.focus({preventScroll: true});
}
// The target may have moved between lists, become a single notice, or left this scope altogether.
function focusReturnedNotice(card, target) {
  card.querySelector(".hc-acked-notices")?.revealNotice(target);
  // A line under a count has no notice of its own: the count's label tells it apart.
  const matches = [...card.querySelectorAll(".notice-row, .notice-tally")].filter(line =>
    line.noticeId === target.noticeId && line.tally === target.tally && line.patientId === target.patientId);
  if (matches.length !== 1) {
    const note = el("p", "元のお知らせを今回の一覧で確認できませんでした。", "state-note", {role: "status", tabIndex: -1});
    card.querySelector(".notice-toolbar").after(note);
    return focusReadingStart(note, card);
  }
  const [line] = matches, group = line.closest(".notice-group");
  if (group) group.open = true;
  focusReadingStart(line.querySelector(".notice-patient"), line);
}
// Stay in the same list, even though a confirmed notice can also be present in the other list.
// Prefer the next surviving patient to a new row inserted at the same index.
function noticePlace(card, active) {
  const line = active?.closest?.(".notice-row");
  if (!line || !card.contains(line)) return null;
  const acked = Boolean(line.closest(".hc-acked-notices"));
  const rows = [...line.parentNode.querySelectorAll(".notice-row")];
  // Replace an adjacent receipt in place rather than walking down the screen on every confirmation.
  const receipt = line.previousElementSibling?.querySelector(".notice-result");
  const area = scroller(), top = postStart(area, line), receiptTop = postStart(area, receipt);
  return (from, result) => {
    const current = [...card.querySelectorAll(".notice-row")]
      .filter(row => Boolean(row.closest(".hc-acked-notices")) === acked);
    const next = survivingListRow(rows, line, current, row => row.noticeId);
    if (!next) return false;
    let target = next.querySelector(".notice-patient");
    if (line === from && result) {
      // Keep the receipt separate from the next patient's information. Tab moves to the name, never a write.
      next.before(el("li", null, "", {role: "presentation"}, result));
      target = result;
    }
    target.focus({preventScroll: true});
    const start = target === result && receiptTop != null && receiptTop >= 0 ? receiptTop : top;
    if (start != null) area.scrollTop += postStart(area, target === result ? result : next) - start;
    return true;
  };
}
// Notices of one kind and priority share a closed heading with their count; each keeps its own row and record.
// What was opened stays open when a record redraws the card.
function noticeGroups(card, rows) {
  const groups = new Map(), opened = card.openNoticeGroups ||= new Set();
  for (const row of rows) {
    const key = row.rule && row.label ? `${row.priority}:${row.rule}:${row.label}` : row;
    if (groups.has(key)) groups.get(key).push(row); else groups.set(key, [row]);
  }
  const nodes = [];
  let singles = [];
  const flush = () => {if (singles.length) nodes.push(noticeList(card, singles, false)); singles = [];};
  for (const [key, members] of groups) {
    if (members.length === 1) {singles.push(members[0]); continue;}
    flush();
    const summary = el("summary", null, "", members[0].priority === "high" ? chip("要対応", "warn") : chip("要確認"),
      el("span", `${members[0].label} ${members.length}件`));
    const group = el("details", null, "hc-details notice-group", {open: opened.has(key)}, summary, noticeList(card, members, false));
    let reveal = false;
    summary.onclick = () => {reveal = !group.open;};
    group.ontoggle = () => {
      if (group.open) opened.add(key); else opened.delete(key);
      // Opening a group at the bottom should reveal its rows. A redraw must not move the reader.
      if (reveal && group.open && group.isConnected) group.scrollIntoView?.({block: "nearest"});
      reveal = false;
    };
    nodes.push(group);
  }
  flush();
  return nodes;
}

// Patients a module counts beside its notices, by reason: a count that opens to their names, never one more notice.
function noticeTallies(card, tallies) {
  const opened = card.openNoticeGroups ||= new Set();
  return (tallies || []).flatMap(({label, patients}) => {
    const rows = scopedRows(patients, "patient"), left = rows.filter(row => !row.recorded);
    if (!rows.length) return [];
    const people = [...new Map(left.map(row => [row.patient_id, row])).values()];
    const text = "recorded" in rows[0] ? `${label} ${rows.length}件中${rows.length - left.length}件` : `${label} ${people.length}人`;
    if (!people.length) return [el("p", text, "hc-quiet")];
    const list = el("ul", null, "hc-notice-list");
    for (const row of people) {
      const line = el("li", null, "notice-tally", el("button", ledgerIdentity(row.patient, row.patient_id), "text-button notice-patient", {
        type: "button", onclick: () => list.isConnected && scopeAllowsPatient(row.patient_id) &&
          openPatient(row.patient_id, {back: {screen: "today", tally: label}}),
      }));
      line.tally = label;
      line.patientId = row.patient_id;
      list.append(line);
    }
    const group = el("details", null, "hc-details notice-group", {open: opened.has(label)}, el("summary", null, "", el("span", text)), list);
    group.ontoggle = () => {if (group.open) opened.add(label); else opened.delete(label);};
    return [group];
  });
}

// The notices do not wait for the first answer of the open contacts above: drawn before it, they are drawn once more without
// the visits it names. Never under a dialog, a form or a record in progress; a visit is then named twice until the next read.
async function leaveOutListed(card, data, {showAcked, message, listed, current}) {
  await card.visitContacts?.loaded;
  await card.review;
  if (!current() || !card.isConnected || card.saving || card.querySelector("form") || !data.items.some(listed)) return;
  await loadNotices(card, {showAcked, message, from: card, read: async () => data, overlap: card.noticeOverlap});
}

async function loadNotices(card, {showAcked = false, message = "", from = null, read = api, screenSignal, overlap = new Map(noticeWrites)} = {}) {
  if (card.saving) return;
  const reads = card.noticeReads ||= panelReads(screenSignal);
  const {current, signal} = reads.begin();
  const sameReader = careScopeGuard();
  const preserve = (failed = false) => {
    const reload = () => card.reread(showAcked);
    const state = failed ? "最新のお知らせを取得できませんでした。" : "お知らせの更新を保留しました。";
    const note = state + "入力中の連絡を保存するか、破棄して更新してください。";
    if (!preserveEditors(card, reload, card.readName, failed, note)) return false;
    const keep = card.querySelector(".draft-refresh");
    const active = document.activeElement;
    if (message && sameReader()) {
      const receipt = el("span", message + " ");
      keep.problemLabel.prepend(restrictToActor(receipt, sameReader));
    }
    if (from && from !== card && from.contains(active) && !active.closest("form")) {
      focusReadingStart(keep.querySelector("button"), keep);
    }
    return true;
  };
  card.setAttribute("aria-busy", "true");
  let keepFocus = false, resume = null;
  const replace = (...nodes) => {
    // A jump during loading (or a retry) must not strand keyboard focus on the document.
    const active = document.activeElement;
    keepFocus = card.contains(active) || (!from && message && (!active || active === document.body));
    if (from) {
      resume = noticePlace(card, active);
      const saved = card.querySelector(".hc-acked-notices");
      if (saved) showAcked = !saved.hidden;
    }
    card.replaceChildren(...nodes);
  };
  try {
    // Keep a contact in another row, even if editing begins during this read.
    if (preserve()) return;
    // A list being read again is waited for: the visits it named before may have moved.
    const contacts = card.visitContacts;
    const [data] = await Promise.all([read("hc/notices", {acked: "1"}, {signal}), contacts?.listed && contacts.loaded]);
    if (!current()) return;
    if (!Array.isArray(data.items) || !Array.isArray(data.acked_items)) throw new Error("invalid_notices");
    // A visit in the list of open contacts above is not named twice. Without that list its notice stays.
    const listed = row => row.rule === "core.visit_contact" && Boolean(contacts?.listed?.has(row.visit_id));
    const items = scopedRows(data.items, "patient").filter(row => !listed(row));
    const acked = scopedRows(data.acked_items, "patient");
    const total = items.length;
    const high = items.filter(row => row.priority === "high");
    const rows = [...high, ...items.filter(row => row.priority !== "high")];
    const partial = Boolean(Array.isArray(data.unavailable) && data.unavailable.length);
    if (preserve(partial)) return;
    if (!sameReader()) message = "";
    card.noticeOverlap = overlap;
    card.highCount?.(high.length, partial);
    const tools = noticeToolbar(card, partial ? `台帳のお知らせ（取得分 ${total}件）` : `台帳のお知らせ ${total}件`);
    const result = message && el("p", message, "notice-result", {role: "status", tabIndex: -1});
    if (result) replace(result, tools);
    else replace(tools);
    if (partial) {
      const labels = [...new Set(data.unavailable.map(row => row.label))].join("・");
      card.append(readProblem(`${labels}のお知らせをすべて取得できませんでした。件数は取得できた分だけです。`,
        null, () => !card.saving && loadNotices(card, {showAcked, message})));
    }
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
      saved.revealNotice = target => {
        if (!showAcked && acked.some(row => row.notice_id === target.noticeId && row.patient_id === target.patientId)) {
          showAcked = true;
          update();
        }
      };
      update();
      tools.append(toggle);
      card.append(saved);
    }
    card.append(...noticeTallies(card, data.tallies));
    if (total) card.append(...noticeGroups(card, rows));
    else if (!partial) card.append(el("p", "未確認のお知らせはありません。", "hc-quiet"));
    if (!partial && card.isConnected && resume?.(from, result)) keepFocus = false;
    if (contacts && !contacts.listed) void leaveOutListed(card, data, {showAcked, message, listed, current});
    return total;
  } catch {
    if (!current() || preserve(true)) return;
    if (!sameReader()) message = "";
    // An unread count is unknown, not zero: the band goes away and the card says what failed.
    card.highCount?.(0, false, true);
    replace(noticeToolbar(card), readProblem(
      message ? `${message} 一覧を更新できませんでした。` : "お知らせを読み込めませんでした。",
      null, () => loadNotices(card, {showAcked, message})));
  } finally {
    if (current()) {
      card.removeAttribute("aria-busy");
      card.closest(".hc-today")?.refreshRecordGuard?.();
      if (keepFocus && card.isConnected) focusNoticeTitle(card, Boolean(message));
    }
  }
}

function noticesCard({highCount, toQueue, signal, read, visitContacts = null}) {
  const card = el("section", null, "card hc-notices");
  card.highCount = highCount;
  card.toQueue = toQueue;
  card.visitContacts = visitContacts;
  card.append(noticeToolbar(card), el("p", "お知らせを読み込んでいます…", "hc-quiet"));
  function reread(showAcked = false) {
    closeDiscardedContacts(card);
    return loadNotices(card, {showAcked, from: card});
  }
  Object.assign(card, {readName: "台帳のお知らせ", reread});
  card.loaded = loadNotices(card, {read, screenSignal: signal});
  return card;
}

// A current Loop candidate becomes a request only through the room's request form, after a person confirms the match.
async function adoptLoopCandidate(item, button, status, selected) {
  const page = hc.page, user = hc.user, actor = hc.actor, scope = hc.scope, generation = state.generation;
  let request = state.patientRequest, openingRoom = false;
  const current = () => selected() && !closingSession && opsAvailable() && user === hc.user && actor === hc.actor
    && scope === hc.scope && request === state.patientRequest && generation === state.generation
    && (openingRoom || page === hc.page && button.isConnected);
  button.disabled = true;
  status.textContent = "";
  try {
    const data = await api("item", {id: item.item_id});
    if (!current()) return;
    const detail = data.item || {}, candidate = detail.loop_candidate;
    if (!candidate?.adoption_eligible || detail.project_id !== item.project_id || detail.message_id !== item.message_id) {
      throw new Error("採用できる現行の未完了のやり取り候補は見つかっていません。");
    }
    const project = item.project_id;
    // The request form belongs to the patient's room: open it first, as opening a linked post does.
    const opening = openLinkedPatient(project);
    openingRoom = true;
    request = state.patientRequest;
    await opening;
    if (!current()) return;
    if (hc.mode !== "patients" || !channelIds(currentChannel()).includes(project)) {
      throw new Error("患者の部屋を開けなかったため、依頼の作成画面を開けませんでした。");
    }
    return leaveRequestPage(() => requestFormPanel({mode: "create", project, sourceMessageId: item.message_id, loop: candidate,
      evidence: detail.evidence}));
  } catch (error) {
    if (!current()) return;
    if (button.isConnected) status.textContent = error.message || "未完了のやり取り候補を読み込めませんでした。";
    else fail(error);
  }
}

// The day at a glance, from the visits screen's own read. Errands (集金 and the like) are not visits, and a failed
// read says so: it must not look like a day without visits.
function visitsLeft(visits, now) {
  const today = visits.filter(visit => visit.status !== "cancelled" && !visit.kind?.includes(".task."));
  const left = today.filter(visit => visit.status !== "done");
  if (!today.length) return {text: "今日の訪問予定はありません"};
  if (!left.length) return {text: `今日の訪問 残り 0件（実施 ${today.length}件）`};
  const text = `今日の訪問 残り ${left.length}件`;
  let next = null, together = 0, past = 0;
  for (const visit of left) {
    if (!visit.start_time) continue;
    if (visit.start_time < now) {
      if (!(visit.progress && visit.progress.phase && visit.progress.phase !== "planned")) past++;
      continue;
    }
    if (!next || visit.start_time < next.start_time) {
      next = visit;
      together = 1;
    } else if (visit.start_time === next.start_time) together++;
  }
  const pastText = past ? `予定時刻を過ぎた記録未確認 ${past}件` : "";
  if (!next) return {text: [text, pastText].filter(Boolean).join("・"), total: text, past, pastText};
  const patient = sameNameLabels(left, visit => visit.patient_name ? visit.patient_name + "さん" : "")(next);
  const others = together > 1 ? `同時刻にほか${together - 1}件` : "";
  const nextPrefix = past ? "この先の予定" : "次は";
  const nextText = `${nextPrefix} ${next.start_time} ${patient}` + (others ? "・" + others : "");
  return {text: [text, pastText, nextText].filter(Boolean).join("・"),
    total: text, past, pastText, nextPrefix, patient, next: dayVisitRef(next), together, others};
}
// The board and recording review share one schedule: undefined while reading, null on failure.
function todayVisitLine(screenSignal, readHeader, show = () => {}) {
  const line = el("section", null, "today-collab-banner today-visit-line actor-restricted", {"aria-label": "今日の訪問", role: "status"});
  const reads = panelReads(screenSignal);
  const label = el("span", null, "today-visit-summary");
  const button = el("button", null, "today-metric", {type: "button"}, label,
    el("span", null, "today-visit-action", el("span", "予定を見る"), icon("chevron")));
  let date, visits, current, target;
  function problem(message) {
    reads.cancel();
    visits = target = null;
    show(null, date, {problem: message});
    label.textContent = "";
    line.replaceChildren(el("span", message, "state-note"),
      el("button", "訪問予定を更新する", "text-button", {type: "button", onclick: () => read()}));
  }
  // The existing minute and foreground ticks move the clock without polling for patient data.
  line.updateVisit = () => {
    if (!visits || !line.isConnected) return;
    if (!current()) return problem("表示範囲が変わりました。");
    if (document.hidden) return;
    if (date !== siteToday()) return read();
    const summary = visitsLeft(visits, siteDateTime().slice(11));
    const next = summary.next;
    target = {date, next, current, allStaff: summary.together > 1};
    const title = summary.text + "。訪問予定を開く";
    if (button.getAttribute("aria-label") !== title) {
      button.setAttribute("aria-label", title);
      label.replaceChildren(el("b", summary.total || summary.text));
      if (summary.pastText) label.append(el("span", summary.pastText, "today-visit-past"));
      if (next) label.append(el("span", null, "today-visit-next",
        el("time", `${summary.nextPrefix} ${next.start_time}`, "", {dateTime: date + "T" + next.start_time}),
        el("span", summary.patient), summary.others ? el("span", summary.others, "today-visit-others") : null));
    }
    if (line.firstElementChild !== button) line.replaceChildren(button);
  };
  button.onclick = () => {
    if (!button.isConnected || !target || !current() || date !== siteToday()) return line.updateVisit();
    const origin = {visitLine: true, screen: "today", current};
    return setScreen("visits", {date, todayTarget: target,
      checkReturn: {current, label: "今日に戻る", open: () => setScreen("today", {noticeTarget: origin})}});
  };
  // ``keep`` leaves the board's rows up while the same reader's list is read again after a record.
  async function read(load = api, keep = false) {
    if (screenSignal?.aborted || !line.isConnected) return;
    const {signal, current: active} = reads.begin(() => line.isConnected);
    visits = target = null;
    show(undefined, date, {keep});
    button.removeAttribute("aria-label");
    label.textContent = "";
    line.replaceChildren(el("span", "今日の訪問予定を読み込んでいます…", "hc-quiet"));
    date = siteToday();
    // The destination rechecks this scope after the Today screen itself is gone.
    current = careScopeGuard();
    try {
      const data = await load("hc/schedule", scopeParams({date, view: "board"}), {signal});
      if (!active()) return;
      if (!current()) return problem("表示範囲が変わりました。");
      const rows = scheduleDayRows(data?.visits, "visit", date);
      if (!rows || rows.some(v => typeof v.kind !== "string" || !v.kind ||
          !Number.isSafeInteger(v.version) || v.version < 1 || !Number.isFinite(v.created_at)) ||
          (hc.scope !== "all" && !Array.isArray(hc.scopeResolved?.patients))) throw new Error("invalid_schedule");
      // Keep only the fields the minute tick needs, never the address, notes or clinical details.
      const inside = scopedRows(rows, "patient");
      visits = inside.map(({visit_id, patient_id, patient_name, start_time, kind, status, version, created_at, progress}) =>
        ({visit_id, patient_id, patient_name, start_time, kind, status, version, created_at,
          progress: progress ? {phase: progress.phase} : null}));
      line.updateVisit();
      if (visits) show(inside, date, {signal});
    } catch {
      if (active()) problem("今日の訪問予定を読み込めませんでした。");
    }
  }
  // Switching back to a previous operator still needs a fresh request.
  line.refreshActor = () => read();
  line.reread = () => read(api, true);
  return {line, read: () => read(readHeader), reread: line.reread};
}

// A schedule can arrive before or after the disclosure opens. Only a settled
// schedule supplies ids, and its signal expires the card on the next read.
function todayAudioResume(retry) {
  const heading = el("summary", "録音の確認再開");
  const body = el("div");
  const panel = el("details", null, "hc-details today-audio-resume", heading,
    el("div", null, "schedule-buttons", el("button", "録音管理を開く", "button", {
      type: "button", onclick: () => setScreen("office", {section: "recordings"}),
    })), body);
  let schedule, allStaffScope;
  function mount() {
    if (!panel.open || !panel.isConnected || body.firstChild || !schedule?.current() || schedule.signal?.aborted) return;
    body.append(visitAudioReviewResumeCard({
      visitIds: schedule.ids, visitMeta: schedule.meta, staffId: hc.actor, screenSignal: schedule.signal,
      refreshSchedule: retry, includeAllStaff: Boolean(allStaffScope),
      onStaffChange: all => {allStaffScope = all ? careScopeGuard() : null;},
      // 録音は済んだ訪問にも付くので、カルテの訪問を開く。
      onOpenVisit: (item, target) => openPatient(item.patient_id, {back: {screen: "today"}, tab: "visits",
        section: {visit: item.visit_id, date: item.visit_date, ...(target ? {audioResume: {
          audio_id: target.audio_id, version: target.transcript_version, segment: target.last_segment_n}} : {})}}),
    }));
  }
  panel.ontoggle = mount;
  panel.show = (rows, {signal, problem}) => {
    if (body.contains(document.activeElement)) heading.focus({preventScroll: true});
    if (!allStaffScope?.()) allStaffScope = null;
    schedule = null;
    if (rows === undefined) {
      body.replaceChildren(el("p", "今日の訪問予定を読み込んでいます…", "hc-quiet", {role: "status"}));
    } else if (rows === null) {
      const notice = readProblem(problem, null, retry, () => panel.open && body.firstChild === notice && panel.isConnected);
      body.replaceChildren(notice);
    } else {
      schedule = {signal, current: careScopeGuard(), ids: rows.map(v => v.visit_id),
        meta: Object.fromEntries(rows.map(v => [v.visit_id, {patient_id: v.patient_id, name: v.patient_name || ""}]))};
      body.replaceChildren();
      mount();
    }
  };
  return panel;
}

// ---------- The board under that line: today's visits, the work left, and what is finished ----------
const BOARD_ROWS = 5;
// What each operator left on the board in each patient range, whatever kind the queue below shows.
function todayBoardPlace() {
  const key = ["board", hc.actor ?? "", hc.scope ?? ""].join("|");
  hc.todayPlaces ||= new Map();
  if (!hc.todayPlaces.has(key)) hc.todayPlaces.set(key, {unfolded: new Set(), filter: "", shown: 0, finished: false});
  return hc.todayPlaces.get(key);
}
// One line of the board. Its name opens the record, and only the way back from that record knows which line it was.
function todayBoardRow({key, person, subject, time, facts, chips = [], note = "", fields, action, open,
                        controls = [], current = careScopeGuard()}) {
  const line = workItemLine({
    patient: el("strong", visitIdentity(person)), subject: el("span", subject), time,
    identity: () => ({name: ledgerIdentity(person.patient_name), number: "患者ID " + person.patient_id}),
    body: el("div", null, "today-item-meta", facts ? el("small", facts) : null, chips),
    action, fields, allowed: () => current() && scopeAllowsPatient(person.patient_id),
    open: () => {
      todayPlace().opened = null;
      return open({screen: "today", row: key});
    },
  });
  const row = el("li", null, "today-board-row", line, note ? el("p", note, "state-note") : null,
    controls.length ? el("div", null, "card-actions", controls) : null);
  row.dataset.boardRow = key;
  return row;
}
// A long list starts folded, so the lists below stay in reach. The number is the whole list's, not the loaded page's.
function todayBoardFold(list, key, total, rest = null) {
  const place = todayBoardPlace(), extra = [...list.children].slice(BOARD_ROWS);
  if (!extra.length || place.unfolded.has(key)) return [list, rest];
  const parts = rest ? [...extra, rest] : extra;
  for (const part of parts) part.hidden = true;
  const more = el("button", `ほか ${total - BOARD_ROWS}件を表示`, "button today-board-more", {type: "button"});
  more.onclick = () => {
    place.unfolded.add(key);
    for (const part of parts) part.hidden = false;
    more.remove();
    extra[0].querySelector("button").focus();
  };
  return [list, more, rest];
}
// The next record a visit takes from this list. Everything else is done on the visit itself.
const BOARD_STEPS = {planned: ["departed", "出発を記録"], departed: ["onsite", "到着を記録"]};
// The list no longer shows what the server holds: read it again, and never send the same record a second time.
const BOARD_STALE = ["version_conflict", "outcome_unknown", "not_found", "visit_not_planned", "bad_transition", "episode_closed"];

// ``origin`` is the way back from a line opened here. Any other way to this screen has none, and no line takes focus.
function todayBoard(screenSignal, reread, origin, contacts = null) {
  const changes = hc.enabledModules().map(mod =>
    mod.todayChangeWork?.(screenSignal, contacts, origin, todayBoardPlace)).filter(Boolean);
  let pending = origin?.changeWork ? null : origin?.row, waiting = new Set(["visits", "work", "finished"]), shownDate = siteToday(), saving = false;
  let doneVisits, doneWork;
  const rows = el("div"), message = el("p", null, "record-result", {role: "status"});
  const visitTitle = el("h3", "今日の訪問", "", {tabIndex: -1});
  const visits = el("section", null, "today-board-part", {"aria-label": "今日の訪問の一覧", hidden: true}, visitTitle, message, rows);
  const finishedTitle = el("summary"), finishedBody = el("div");
  const finished = el("details", null, "today-board-finished", {hidden: true}, finishedTitle, finishedBody);
  const box = el("div", null, "today-board actor-restricted");
  const openVisit = (visit, back) => openPatient(visit.patient_id, {back, tab: "visits",
    section: {visit: visit.visit_id, date: visit.visit_date}});

  // Back from an opened line: that line takes focus once. One that has left the list hands focus to the board's heading.
  function landed(part) {
    waiting.delete(part);
    if (!pending) return;
    const row = [...box.querySelectorAll(".today-board-row")].find(node => node.dataset.boardRow === pending);
    // A list still being read above that line would push it out of view.
    const above = !row ? waiting.size : !visits.contains(row) && (waiting.has("visits") || waiting.has("work"));
    if (above) return;
    pending = null;
    if (!awaitingChartReturn(origin)) return;
    if (finished.contains(row)) finished.open = true;
    else if (row?.hidden) row.closest(".today-board-part")?.querySelector(".today-board-more")?.onclick?.();
    const target = row?.querySelector("button") || (visits.hidden ? works[0]?.box.querySelector("h3") : visitTitle);
    target?.focus({preventScroll: true});
    target?.scrollIntoView?.({block: "center"});
  }

  async function record(visit, to, label) {
    if (saving) return;
    if (!hc.actor) {
      message.textContent = "操作者を選んでください。";
      return focusOperator();
    }
    const current = careScopeGuard();
    let text = `${visitIdentity(visit)}の${label}しました。`, stale = true;
    saving = rows.inert = true;
    message.textContent = "記録しています…";
    try {await visitWork(visit.kind).advance(visit, to);}
    catch (error) {
      stale = BOARD_STALE.includes(error.code);
      text = error.code === "version_conflict" ? "記録していません。患者情報か訪問の内容が変わったため、一覧を更新しました。"
        : error.code === "outcome_unknown" ? "記録できたか確認できません。更新後の一覧で確かめてください。"
          : "記録できていません。" + error.message;
    } finally {saving = rows.inert = false;}
    if (!current() || !box.isConnected) return;
    if (stale) await reread();
    if (!current() || !box.isConnected) return;
    // A failed read hides the list, but what became of the record still has to be said.
    if (visits.hidden) showNotice(text);
    else message.textContent = text;
    if (!stale) return;
    readWork(shownDate);
    const row = [...rows.querySelectorAll(".today-board-row")].find(node => node.dataset.boardRow === "visit:" + visit.visit_id);
    const active = document.activeElement;
    if (!active || active === document.body || !active.isConnected || rows.contains(active)) {
      row?.querySelector("button").focus({preventScroll: true});
    }
  }
  function visitRow(visit) {
    const chips = [], controls = [];
    const pastUnconfirmed = visit.status === "planned" && visit.visit_date === siteToday() &&
      Boolean(visit.start_time) && visit.start_time < siteDateTime().slice(11) &&
      !(visit.progress && visit.progress.phase && visit.progress.phase !== "planned");
    if (visit.status === "done") chips.push(visitChip(visit));
    appendVisitProgress({append: node => chips.push(node)}, visit, true);
    if (pastUnconfirmed) chips.push(chip("予定時刻経過", "warn"));
    appendConfirmedTime({append: node => chips.push(node)}, visit);
    if (!chips.length) chips.push(visitChip(visit));
    const step = visit.status === "planned" && visit.progress && BOARD_STEPS[visit.progress.phase];
    if (visit.status === "planned" && visit.progress === null) {
      // Starting creates the record of the visit's progress, with the cautions the schedule shows beside it.
      const current = careScopeGuard();
      const origin = {row: "visit:" + visit.visit_id, screen: "today", current};
      controls.push(restrictToActor(el("button", "訪問を始める", "button", {type: "button", onclick: () =>
        setScreen("visits", {date: visit.visit_date,
          todayTarget: {date: visit.visit_date, next: dayVisitRef(visit), current, allStaff: false},
          checkReturn: {current, label: "今日に戻る", open: () => setScreen("today", {noticeTarget: origin})}})}), canWriteNonclinical));
    } else if (step && visitWork(visit.kind)?.advance) {
      controls.push(restrictToActor(el("button", step[1], "button", {type: "button",
        "aria-label": visitActionLabel(step[1], visit), onclick: () => record(visit, ...step)}), canWriteNonclinical));
    }
    const time = visit.start_time || "時刻未定", staff = scheduledStaffName(visit);
    const li = todayBoardRow({key: "visit:" + visit.visit_id, person: visit,
      subject: kindLabel(visit.kind), time: el("time", time), facts: "担当 " + staff, chips, controls,
      fields: () => [["訪問予定", longDay(visit.visit_date) + " " + time], ["状態", VISIT_STATUS[visit.status]],
        ["進行", visitProgress(visit, true)?.[0]],
        ["予定時刻", pastUnconfirmed ? "予定時刻を過ぎています（進行の記録なし）" : ""],
        ["時刻の連絡", confirmedTimeLabel(visit)],
        ["担当", [staff, companionText(visit)].filter(Boolean).join("　")],
        ["予定の所要時間", visit.planned_minutes ? visit.planned_minutes + "分" : ""],
        ["実績", visitActualText(visit)], ["訪問先", visit.manual_destination ? "個別に確認" : visit.current_residency?.label]],
      action: "訪問を開く", open: back => openVisit(visit, back)});
    if (visit.status === "planned") changes.forEach(part => part.visit(li, visit));
    return li;
  }
  function drawFinished() {
    // Wait for both answers: a half-read list would look like the whole day.
    if (doneVisits === undefined || doneWork === undefined) return;
    const list = el("ol", null, "care-records", (doneVisits || []).map(visitRow), doneWork.rows.map(todayBoardRow));
    const count = list.children.length;
    finished.hidden = !count && !doneWork.problem;
    finishedTitle.textContent = `完了 ${count}件` + (doneWork.more ? "以上" : "") +
      (doneVisits ? "" : "（訪問は未確認）") + (doneWork.problem ? "（訪問業務は未確認）" : "");
    closeTodayDetail(finishedBody);
    finishedBody.replaceChildren(list, ...(doneWork.problem ? [doneWork.problem] : []),
      ...(doneWork.more ? [el("p", works.length > 1 ? "職種ごとに最近の訪問業務を表示しています。" :
        `訪問業務は新しい順に${doneWork.rows.length}件まで表示しています。`, "hc-quiet")] : []));
    landed("finished");
  }
  finished.open = todayBoardPlace().finished;
  finished.ontoggle = () => {
    todayBoardPlace().finished = finished.open;
    if (!finished.open) closeTodayDetail(finishedBody);
  };

  const pendingWork = new Set();
  const works = visitWorkModules().map(mod => {
    const part = mod.visitWork.today?.({place: todayBoardPlace, row: todayBoardRow, fold: todayBoardFold, close: closeTodayDetail, signal: screenSignal,
      landed: () => {
        pendingWork.delete(mod);
        if (!pendingWork.size) landed("work");
      }});
    if (part) pendingWork.add(mod);
    return part;
  }).filter(Boolean);
  if (!works.length) waiting.delete("work");
  box.append(visits, ...changes.map(part => part.box), ...works.map(work => work.box), finished);

  const finishedReads = panelReads(screenSignal);
  async function readFinished(date) {
    const {signal, current} = finishedReads.begin(careScopeGuard());
    doneWork = undefined;
    closeTodayDetail(finishedBody);
    finished.hidden = true;
    const replies = await Promise.allSettled(works.map(work => work.finished(date, signal)));
    if (!current() || !box.isConnected) return;
    const results = replies.filter(reply => reply.status === "fulfilled").map(reply => reply.value);
    const failure = replies.find(reply => reply.status === "rejected");
    doneWork = {rows: results.flatMap(result => result.rows), more: results.some(result => result.more),
      problem: failure && readProblem("完了した訪問業務を取得できませんでした。", failure.reason, () => readFinished(date))};
    drawFinished();
  }
  function readWork(date) {
    shownDate = date;
    for (const part of changes) void part.load(date);
    return Promise.all([...works.map(work => work.read(date)), readFinished(date)]);
  }
  box.refreshActor = () => readWork(siteToday());
  return {
    box, start: () => readWork(shownDate),
    show(list, date) {
      closeTodayDetail(rows);
      closeTodayDetail(finishedBody);
      doneVisits = undefined;
      if (!list) {
        rows.replaceChildren();
        message.textContent = "";
        visits.hidden = true;
        if (list === undefined) {finished.hidden = true; return;}
        doneVisits = null;
      } else {
        const care = list.filter(visit => !visit.kind.includes(".task."));
        const left = care.filter(visit => visit.status === "planned");
        doneVisits = care.filter(visit => visit.status === "done");
        visits.hidden = !care.length;
        const items = el("ol", null, "care-records", left.map(visitRow));
        rows.replaceChildren(...(left.length ? todayBoardFold(items, "visits", left.length).filter(Boolean)
          : [el("p", "予定の訪問は残っていません。", "hc-quiet")]));
        if (date !== shownDate) readWork(date);
      }
      landed("visits");
      drawFinished();
    },
  };
}

// Only a kind change reuses the in-flight reads above the queue. Never cache
// the records, a completed count, or a read across a write or scope change.
function todayHeaderReads() {
  const pending = new Map(), current = boardReadScope();
  const read = (kind, params, {signal}) => {
    if (!current()) return api(kind, params, {signal});
    const key = JSON.stringify([kind, params, kind === "hc/notices" ? noticeWriteTurn : 0]);
    if (!pending.has(key)) {
      pending.set(key, sharedBoardRead(async signal => {
        try {return await api(kind, params, {signal});}
        finally {pending.delete(key);}
      }));
    }
    return pending.get(key)(signal);
  };
  return {read, current};
}

async function showToday({focusRound = false, focusFilter = false, focusNotices = false, noticeTarget = null,
                          focusQueue = false, focusUncounted = false, focusHeading = false, retry = null} = {}, header = todayHeaderReads()) {
  const current = hcTurn(), {signal} = current;
  // A patient opened from the board comes back to the board's own line, not to a notice.
  const boardTarget = noticeTarget?.row ? noticeTarget : null;
  const contactTarget = noticeTarget?.contact || noticeTarget?.visitContact ? noticeTarget : null;
  const visitLineTarget = noticeTarget?.visitLine ? noticeTarget : null;
  if (boardTarget || contactTarget || visitLineTarget) noticeTarget = null;
  shell.heading("今日の対応");
  // Keep one live region for scope changes, including late counts and failed reads.
  if (signal?.addEventListener && hc.scope !== "all") {
    const outside = $("scope-outside");
    $("board-scope").before(outside);
    signal.addEventListener("abort", () => $("site-header").append(outside), {once: true});
  }
  clearTodayNames();
  // The label callbacks refer to the rows and their DOM. Do not keep them after leaving Today.
  signal?.addEventListener?.("abort", clearTodayNames, {once: true});
  const place = todayPlace(), sameReader = () => place === todayPlace();
  // An operator can be selected while the list is open. A later selection
  // belongs to the current operator, even when the row came from an earlier page.
  let pages = 1;
  function rememberItem(item, post = null) {
    const reader = todayPlace();
    reader.opened = post || todayItemKey(item);
    reader.pages = Math.max(reader.pages, pages);
  }
  // A later choice on this screen supersedes the lookup, even before navigation starts.
  let adoption = null;
  function cancelAdoption() {
    if (adoption) adoption.button.disabled = false;
    adoption = null;
  }
  const host = el("div", null, "hc-page hc-today");
  signal?.addEventListener?.("abort", () => closeTodayDetail(host), {once: true});
  host.cancelAdoption = cancelAdoption;
  // A retry (including reconnect) can replace this queue. The next screen never inherits its receipts.
  const scope = careScopeGuard();
  const {recent, outside} = $("panel-view").querySelector(".hc-today")?.recentRecords?.() ||
    {recent: new Map(), outside: new Set()};
  host.recentRecords = () => scope() && host.isConnected ? {recent, outside} : null;
  const outsideButtons = new Map();
  const queue = el("section", null, "today-queue");
  const heading = el("h3", "MCSの確認項目");
  const toolbar = el("div", null, "today-toolbar",
    el("div", null, "with-help", heading, actionHelp("MCSの確認項目",
      "確認項目を選ぶと元の投稿や患者の記録が開きます。未取得の記録は件数に含まれません。")));
  const controls = el("div", null, "today-controls");
  host.append(queue);
  queue.append(toolbar, controls);
  if (contactTarget) place.opened = null;
  const contacts = contactsEnabled() ? contactFollowups(signal, header.read) : null;
  if (contacts) queue.before(contacts);
  if (hc.enabled && typeof dutyNowCard === "function") queue.before(dutyNowCard(signal));
  if (hc.enabled && typeof officeBoardCard === "function") queue.before(officeBoardCard(signal));
  if (typeof attachTodayCollabStrip === "function") attachTodayCollabStrip(host, signal, header.read);
  let board = null, sectionLinks = null;
  const visits = hc.enabled ? todayVisitLine(signal, header.read, (rows, date, read) => {
    audioResume?.show(rows, read);
    if (!read.keep) board?.show(rows, date);
  }) : null;
  const visitContacts = visits && contactsEnabled() ? visitContactPanel(signal, header.read, contactTarget?.visitContact) : null;
  const audioResume = visits && typeof visitAudioReviewResumeCard === "function" ? todayAudioResume(visits.read) : null;
  if (visits) {
    board = todayBoard(signal, visits.reread, boardTarget, contacts);
    sectionLinks = (() => {
      // One-click in-page jumps at the top of Today for sections below the visit/work board.
      // Never writes, marks read, or hides loading/failure states as zero.
      const nav = el("nav", null, "today-collab-banner today-section-links actor-restricted",
        {"aria-label": "今日の確認区分", hidden: true});
      const items = el("div", null, "today-metrics");
      nav.append(items);
      let visitContactsSettled = !visitContacts, contactsSettled = !contacts;
      let noticeState = {count: 0, partial: false, failed: false, jump: null};
      let urgentState = {count: 0, jump: null};
      const metric = (label, badge, tone, ariaLabel, onclick) => el("button", null, `today-metric today-${tone}`,
        {type: "button", "aria-label": ariaLabel, onclick}, el("span", label), el("strong", badge));
      const reveal = section => {
        if (!section?.isConnected || section.hidden) return;
        const problem = section.querySelector(".read-problem");
        const target = (problem && problem.querySelector("button")) || section.querySelector("h3") || section;
        if (target.tabIndex == null || target.tabIndex < 0) target.tabIndex = -1;
        focusReadingStart(target, section);
      };
      function sync() {
        if (signal?.aborted || !nav.isConnected) return;
        const buttons = [];
        const pending = [];
        const failed = acquisitionLabel("fetch_failed");
        if (visitContacts) {
          const problem = visitContacts.querySelector(".read-problem");
          if (problem) {
            buttons.push(metric("未確定の連絡", failed, "warn", `今日・明日の連絡が未確定の訪問（${failed}）へ移動`, () => reveal(visitContacts)));
          } else if (!visitContactsSettled && visitContacts.listed === null) {
            pending.push("未確定の連絡");
          } else if (!visitContacts.hidden && (visitContacts.listed?.size || 0) > 0) {
            const count = visitContacts.listed.size;
            buttons.push(metric("未確定の連絡", `${count}件`, "warn", `今日・明日の連絡が未確定の訪問 ${count}件へ移動`, () => reveal(visitContacts)));
          }
        }
        if (contacts) {
          const problem = contacts.querySelector(".read-problem");
          if (problem) {
            buttons.push(metric("連絡の返事待ち", failed, "warn", `連絡の返事待ち（${failed}）へ移動`, () => reveal(contacts)));
          } else if (!contactsSettled && contacts.hidden) {
            pending.push("連絡の返事待ち");
          } else if (!contacts.hidden) {
            const rows = contacts.querySelectorAll(".notice-row").length;
            const omitted = Boolean([...contacts.querySelectorAll(".hc-quiet")].some(node => /ほかに\d+件/.test(node.textContent || "")));
            const badge = rows ? `${rows}件${omitted ? "以上" : ""}` : "確認";
            const tone = contacts.querySelector(".chip-warn") ? "warn" : "info";
            buttons.push(metric("連絡の返事待ち", badge, tone, `連絡の返事待ち ${badge}へ移動`, () => reveal(contacts)));
          }
        }
        if (noticeState.jump) {
          if (noticeState.failed) {
            buttons.push(metric("台帳のお知らせ", failed, "warn", `台帳のお知らせ（${failed}）へ移動`, noticeState.jump));
          } else if (noticeState.count > 0) {
            const badge = `${noticeState.count}件${noticeState.partial ? "（一部未取得）" : ""}`;
            buttons.push(metric("要対応のお知らせ", badge, "warn", `要対応のお知らせ ${badge}へ移動`, noticeState.jump));
          } else if (noticeState.partial) {
            buttons.push(metric("台帳のお知らせ", "一部未取得", "warn", "台帳のお知らせ（一部未取得）へ移動", noticeState.jump));
          }
        }
        if (urgentState.jump && urgentState.count > 0) {
          buttons.push(metric("MCS緊急", `${urgentState.count}件`, "warn", `MCSの確認項目（緊急 ${urgentState.count}件）へ移動`, urgentState.jump));
        }
        if (!buttons.length && !pending.length) {
          items.replaceChildren();
          nav.hidden = true;
          return;
        }
        items.replaceChildren(...buttons, ...(pending.length ? [el("span", `${pending.join("・")}を確認中…`, "hc-quiet", {role: "status"})] : []));
        nav.hidden = false;
      }
      // A confirmed handover rebuilds Today. Only taking ownership of the first draft
      // keeps the existing lists, so keep the links in sync with those same lists.
      nav.refreshActor = sync;
      nav.refreshActorRead = () => {
        visitContactsSettled = !visitContacts;
        contactsSettled = !contacts;
        noticeState = {count: 0, partial: false, failed: false, jump: null};
        urgentState = {count: 0, jump: null};
        items.replaceChildren();
        nav.hidden = true;
      };
      const watchPanel = (panel, markSettled) => {
        if (!panel) return;
        const track = promise => Promise.resolve(promise).finally(() => {markSettled(); sync();});
        if (panel.loaded) track(panel.loaded);
        if (typeof panel.reread === "function") {
          const orig = panel.reread;
          panel.reread = (...args) => {
            const result = orig.apply(panel, args);
            track(result);
            return result;
          };
        }
        if (globalThis.MutationObserver) {
          const observer = new MutationObserver(() => sync());
          observer.observe(panel, {childList: true, subtree: true, attributes: true, attributeFilter: ["hidden"]});
          signal?.addEventListener?.("abort", () => observer.disconnect(), {once: true});
        }
      };
      watchPanel(visitContacts, () => {visitContactsSettled = true;});
      watchPanel(contacts, () => {contactsSettled = true;});
      return {
        node: nav,
        sync,
        setNotices(count, partial, failed, jump) {
          noticeState = {count: Number(count) || 0, partial: Boolean(partial), failed: Boolean(failed), jump};
          sync();
        },
        setUrgent(count, jump) {
          urgentState = {count: Number(count) || 0, jump};
          sync();
        },
      };
    })();
    host.prepend(visits.line, sectionLinks.node, board.box, ...(audioResume ? [audioResume] : []), ...(visitContacts ? [visitContacts] : []));
  }
  host.prepend(staleBand());
  hcMain(host);
  sectionLinks?.sync();
  // The first operator can take over unowned input. A later change must clear the previous operator's form.
  hc.page.reloadForActor = () => showToday({focusHeading: true});
  // Each part of the board reads on its own; none of them holds the queue back.
  const above = [visits?.read(), board?.start()];
  if (visitLineTarget && visits) Promise.all(above).then(() => {
    if (current() && awaitingChartReturn(visitLineTarget)) visits.line.querySelector("button")?.focus({preventScroll: true});
  });
  // Back from a waiting contact: its line takes focus once, after the lists above it can no longer push it out of view.
  const returned = contactTarget?.visitContact ? visitContacts : contacts;
  if (returned && contactTarget) Promise.all([returned.loaded, visitContacts?.loaded, ...above]).then(() => {
    if (current() && awaitingChartReturn(contactTarget)) returned.returnTo(contactTarget.visitContact || contactTarget.contact);
  });
  // Main navigation puts focus on the page heading just after the screen starts loading.
  const initialFocus = focusHeading ? $("patient-name") : document.activeElement;
  // Focus a person moved while the screen was loading is left where they put it.
  const focusUntouched = () => host.isConnected && (document.activeElement === initialFocus ||
    !document.activeElement || document.activeElement === document.body);
  snapshotNote();
  const labels = Object.fromEntries(["mention", "signal", "urgent", "task", "rx_period", "own_unreacted", "loop", "notify_review"]
    .map(kind => [kind, itemKindLabel(kind)]));
  // 「…」 marks a button that opens a confirmation first. The round shows the post itself, so there it records at once.
  const actionLabels = {confirmed: "確認を記録…", assigned: "自分が担当する", deferred: "まとめへ回す", external_done: "MCSの外で対応済み"};
  const filter = el("select");
  filter.append(new Option("すべて", ""));
  for (const [kind, label] of Object.entries(labels)) filter.append(new Option(label, kind));
  filter.value = hc.todayKind || "";
  // A retry must keep both a pending write and the control for checking an uncertain outcome.
  function pendingRecord() {
    // A local operator can be chosen after Today has already been displayed.
    const pending = [...(notices?.querySelectorAll(".notice-action") || [])].filter(act => act.recordOwner);
    if (pending.length ? pending.some(act => act.recordOwner()) : notices?.saving && scope()) {
      return "「台帳のお知らせ」で記録の結果を確認してください。";
    }
    if (scope() && host.querySelector('[data-keep-snapshot="record"]')) return "記録の結果を確認してください。";
    return "";
  }
  const holdNote = el("p", null, "state-note", {role: "status"});
  function holdForRecord(container) {
    const message = pendingRecord();
    if (!message) return false;
    holdNote.textContent = message + "その後、もう一度操作してください。";
    container.append(holdNote);
    return true;
  }
  host.refreshRecordGuard = () => {
    if (holdNote.isConnected && !holdForRecord(holdNote.parentElement)) holdNote.remove();
  };
  host.holdForRecord = () => {
    if (!holdForRecord(controls)) return false;
    holdNote.tabIndex = -1;
    focusReadingStart(holdNote);
    return true;
  };
  // These actions also rebuild the notices and contacts, even when only the queue changes.
  function changeQueue(container, proceed) {
    if (!current() || !host.isConnected || holdForRecord(container)) return false;
    if (!hasEditors(hc.page)) return proceed();
    return leaveEditors(hc.page, proceed, {current: todayReloadGuard("today")});
  }
  const chooseKind = (kind, focus) => {
    filter.value = hc.todayKind || "";
    delete filter.dataset.snapshotDirty;
    return changeQueue(controls, () => {
      cancelAdoption();
      hc.todayKind = kind;
      return showToday(focus, header.current() ? header : undefined);
    });
  };
  filter.onchange = () => chooseKind(filter.value, {focusFilter: true});
  filter.id = "followup-filter";
  filter.setAttribute("aria-label", "確認項目の種類");
  const kindFilter = el("label", null, "today-filter", el("span", "種類"), filter);
  let notices = null;
  const carry = el("section", null, "hc-card-list");
  const priorPost = place.opened?.post;
  queue.append(carry);
  // Also keep the focused notice in place if the page was too short for native scroll anchoring.
  function updateQueue(render) {
    const active = document.activeElement;
    const anchor = notices?.contains(active) ? visibleListAnchor(notices, [active], node => node) : null;
    const result = render();
    anchor?.restore(active, scroller());
    return result;
  }
  // Each post is named by patient and post time; the room's ID only tells two same-named patients apart.
  function showCarry(data) {
    carry.replaceChildren();
    const items = scopedRows(data.items || [], "project");
    if (!items.length) return;
    noteTodayNames(items);
    const card = el("article", null, "card");
    card.append(el("h4", `前の締めで未確認の投稿 ${items.length}件`));
    const list = el("div", null, "card-actions"), reviewed = new Set();
    let previous = null;
    for (const item of items) {
      const when = Number.isFinite(item.posted_at_ts) ? `${postTime(item.posted_at_ts)}の投稿` : "投稿日時未取得の投稿";
      const source = [item.organization, item.profession].filter(Boolean).join(" · ");
      const open = nameTodayLine(el("button", null, "button"), () =>
        [todayPatient(item), when, source && "投稿元　" + source].filter(Boolean).join("　"));
      open.type = "button";
      const {project_id: project, message_id: message, patient_id: patient} = item;
      if (priorPost && priorPost.date === data.close_date && priorPost.project === project &&
          priorPost.message === message && priorPost.patient === patient) previous = open;
      open.onclick = () => {
        if (!current() || !open.isConnected || !scope() || !opsAvailable() || host.holdForRecord()) return;
        cancelAdoption();
        if (data.close_date) rememberItem(item, {post: {date: data.close_date, project, message, patient,
          current: postReadGuard(), top: open.getBoundingClientRect?.().top}});
        return openLinkedMessage(project, message);
      };
      list.append(open);
      if (reviewed.has(item.patient_id)) continue;
      const review = memberReviewLink(item.patient_id, item.member_review, current);
      if (review) {
        reviewed.add(item.patient_id);
        const label = review.textContent;
        list.append(nameTodayLine(review, () => `${todayPatient(item)}　${label}`));
      }
    }
    card.append(list, el("p", "前の締めに確認の記録がない投稿です。投稿を開いて対応状況を確かめてください。", "hc-quiet"));
    carry.append(card);
    return previous;
  }
  async function readCarry() {
    const sameReader = careScopeGuard();
    try {
      const data = await header.read("ops/closing.carryover", {}, {signal});
      if (current() && sameReader() && carry.isConnected) return updateQueue(() => showCarry(data));
    } catch (error) {
      if (!current() || !carry.isConnected) return;
      updateQueue(() => {
        if (error?.initialSnapshotPending) carry.replaceChildren();
        else carry.replaceChildren(readProblem("前の締めで未確認の投稿を読み込めませんでした。", error, readCarry));
      });
    }
  }
  const carryRead = opsAvailable() && readCarry();
  const roundStart = el("button", "巡回をはじめる", "button");
  roundStart.hidden = !opsAvailable();
  roundStart.disabled = true;
  const stampBatchStart = el("button", "了解スタンプをまとめて送る…", "button");
  stampBatchStart.hidden = !opsAvailable() || hc.stamps !== true;
  stampBatchStart.disabled = true;
  const stampBatchStatus = el("div", null, "stamp-batch-status");
  const closeButton = el("button", "今日を締める", "button");
  closeButton.hidden = !opsAvailable();
  const closeStatus = el("span", null, "hc-quiet", {role: "status"});
  const history = closingHistory();
  closeButton.onclick = async () => {
    if (closeButton.disabled) return;
    cancelAdoption();
    const result = await submitClosing(closeButton, closeStatus);
    if (result?.applied && history.panel.isConnected && history.panel.open) history.read();
  };
  const remaining = el("span", null, "today-count hc-quiet");
  const tools = opsAvailable()
    ? boardTools("絞込み・締め", kindFilter, closeButton, history.panel)
    : boardTools("絞込み", kindFilter);
  // Hidden history must release the snapshot hold and invalidate any pending history read.
  tools.ontoggle = () => {if (!tools.open) history.panel.open = false;};
  setBoardToolsActive(tools, Boolean(hc.todayKind));
  toolbar.append(tools);
  // Use the same kind filter and per-kind reading position as the full menu.
  const quick = el("button", null, "text-button today-quick", {type: "button", hidden: true});
  quick.onclick = () => chooseKind(hc.todayKind ? "" : "urgent", {focusQueue: true});
  if (hc.todayKind) {
    quick.hidden = false;
    quick.textContent = `${labels[hc.todayKind] || itemKindLabel(hc.todayKind)}の絞り込みを解除`;
  }
  controls.append(quick);
  if (focusQueue) {
    heading.tabIndex = -1;
    heading.focus({preventScroll: true});
  }
  if (focusFilter) {
    tools.open = true;
    filter.focus({preventScroll: true});
  }
  if (hc.enabled) {
    // The narrow layout needs a way past the queue even before the notice count arrives.
    const jump = el("button", "お知らせへ", "text-button today-jump", {type: "button"});
    jump.onclick = () => focusNoticeTitle(notices, true);
    const band = el("span", null, "today-notice-band", {hidden: true});
    const priority = el("button", null, "text-button", {type: "button", onclick: jump.onclick});
    const partialNote = chip("一部未取得", "warn");
    band.append(partialNote, priority);
    const highCount = (count, partial, failed = false) => {
      const focused = document.activeElement === jump || document.activeElement === priority;
      band.hidden = !count && !partial;
      jump.hidden = !band.hidden;
      partialNote.hidden = !partial;
      priority.textContent = count ? `要対応のお知らせ ${count}件` : "お知らせを確認";
      if (focused) (band.hidden ? jump : priority).focus({preventScroll: true});
      sectionLinks?.setNotices(count, partial, failed, () => focusNoticeTitle(notices, true));
    };
    const toQueue = () => {
      heading.tabIndex = -1;
      focusReadingStart(heading, queue);
    };
    notices = noticesCard({highCount, toQueue, signal, read: header.read, visitContacts});
    controls.append(jump, band);
    host.append(notices);
  }
  if (opsAvailable()) controls.append(el("div", null, "today-round", roundStart, stampBatchStart, remaining), stampBatchStatus, closeStatus);
  const list = el("div", null, "hc-card-list today-items");
  const loading = el("p", "確認項目を読み込んでいます…", "hc-quiet is-loading", {role: "status"});
  const paging = el("div", null, "hc-more");
  const readWarnings = el("div", null, "today-read-warnings");
  queue.append(readWarnings, loading, list, paging);
  const missingRecords = new Map();
  function missing(key, text) {
    if (missingRecords.has(key)) return;
    missingRecords.set(key, text);
    readWarnings.replaceChildren(readProblem([...missingRecords.values()].join(" "), null,
      () => changeQueue(readWarnings, () => showToday({focusQueue: true}))));
  }

  let cursor = null;
  async function readItems() {
    const reader = todayPlace(), range = careRangeGuard();
    const params = {};
    if (hc.todayKind) params.kinds = hc.todayKind;
    if (cursor) params.cursor = cursor;
    const nav = hc.navRequest;
    const initial = !cursor && pendingBadges?.todayPage && pendingBadges.todayKind === (hc.todayKind || "") &&
      pendingBadges.canShare() && pendingBadges.today;
    const data = await (initial ? initial(signal) : api("followups", scopeParams(params), {signal}));
    if (!current() || !range()) return;
    if (!Array.isArray(data.items) || !data.items.every(visibleChannel)) throw new Error("表示範囲を確認できませんでした。");
    // The nav bar's 今日 count comes from this answer too when the list did not join a badge read,
    // unless the scope changed or a write re-read the count meanwhile.
    if (!initial && nav === hc.navRequest && !closingSession) showFollowupCount(data);
    if (!host.isConnected) return;
    let preview;
    if (!cursor) updateQueue(() => {
      showOverview(data);
      preview = drawRows(data);
      if (preview.length) loading.textContent = "確認と巡回の記録を照合しています…";
    });
    const warnings = [];
    const itemIds = data.items.map(item => item.item_id).filter(Boolean);
    const messageIds = data.items.map(item => item.message_id).filter(Boolean);
    // Marks that could not be read are said so: an unmarked button must not look like "nobody handled this".
    const [marks, rounds] = await Promise.all([
      hc.enabled && itemIds.length ? api("hc/followup-marks", {items: itemIds.join(",")}, {signal}).catch(() => null) : {items: []},
      opsAvailable() && messageIds.length ? api("ops/round.marks", {
        message_ids: messageIds.join(","), since: data.snapshot?.generated_at ?? 0}, {signal}).catch(() => null) : {items: []},
    ]);
    if (!current() || !range() || !host.isConnected) return;
    if (!Array.isArray(marks?.items)) warnings.push(["staff", "確認操作の記録を取得できませんでした。"]);
    if (!Array.isArray(rounds?.items)) warnings.push(["round", "巡回の記録を取得できませんでした。"]);
    const marksByItem = {};
    for (const mark of marks?.items || []) (marksByItem[mark.item_id] ||= {})[mark.action] = mark;
    const roundsByMessage = {};
    const snapshotAt = data.snapshot?.generated_at ?? Number.POSITIVE_INFINITY;
    for (const row of rounds?.items || []) {
      for (const confirmation of row.confirmations || []) {
        if (confirmation.at <= snapshotAt) continue;
        const action = confirmation.state === "deferred_to_summary" ? "deferred" : confirmation.state;
        const current = (roundsByMessage[row.message_id] ||= {})[action];
        if (!current || confirmation.at > current.marked_at) {
          (roundsByMessage[row.message_id] ||= {})[action] = {action, marked_at: confirmation.at,
            actor: confirmation.actor, commandId: confirmation.command_id};
        }
      }
    }
    return {data, marksByItem, roundsByMessage, warnings, preview, reader};
  }

  // An item can have several reasons on different pages. They all refer to the same MCS post.
  const posts = new Map();
  function postFor(item) {
    const key = item.message_id ? `${item.project_id}:${item.message_id}` : `item:${item.item_id}`;
    if (!posts.has(key)) posts.set(key, {key, rows: [], uncertain: false, saving: false});
    return posts.get(key);
  }
  function unverified(post, saved = null) {
    post.uncertain = true;
    for (const row of post.rows) {
      if (row.item === saved) continue;
      row.showRecord("一部の記録を取得できません", "state-note");
      row.card.querySelector(".card-actions")?.remove();
    }
    if (recent.has(post.key)) missing("recent", "直前の記録を照合できません。該当する項目は巡回の対象外です。");
  }
  let lineNumber = 0;
  function drawRows(data) {
    const rows = [];
    noteTodayNames(data.items);
    for (const item of data.items) {
      const card = el("article", null, "card");
      card.dataset.todayItem = todayItemKey(item);
      const archived = item.is_archived ? "（アーカイブ済み）" : "";
      const name = nameTodayLine(el("strong"), () => todayPatient(item) + archived);
      const place = [item.station_name, item.group_name].filter(Boolean).join(" / ") || "場所未登録";
      const elapsed = elapsedLabel(item.age_s), record = el("span", "記録を照合中…");
      const generation = data.snapshot?.generation_id || state.generation;
      const title = workItemLine({
        patient: name, subject: chip(labels[item.kind] || itemKindLabel(item.kind), item.kind === "urgent" ? "urgent" : ""),
        identity: () => {
          const {name, number} = todayRoomIdentity(item);
          return {name: name + archived, number};
        },
        body: [el("p", null, "hc-quiet work-item-place", el("span", "場所: ", "sr-only"), place),
          el("p", null, "work-item-reason", el("span", "理由: ", "sr-only"), item.reason),
          el("p", "経過: " + elapsed, "hc-quiet work-item-age"), el("p", "状態: ", "hc-quiet work-item-state", record)],
        allowed: () => current() && visibleChannel(item) && generation === state.generation,
        action: item.message_id ? "元の投稿を開く" : "MCSの部屋を開く",
        open: (messageId = item.message_id) => {
          rememberItem(item);
          if (messageId) openLinkedMessage(item.project_id, messageId); else openLinkedPatient(item.project_id);
        },
        fields: () => [["場所", place], ["理由", item.reason], ["経過", elapsed],
          ["状態", el("span", todayRecordLabel(record, card.querySelector('[data-keep-snapshot="record"]')),
            "today-detail-record", {role: "status"})]],
        evidence: reader => todayEvidence(item, reader),
      });
      title.id = "today-item-" + (++lineNumber);
      card.append(title);
      list.append(card);
      rows.push({item, card, title});
    }
    return rows;
  }

  function appendPage({data, marksByItem, roundsByMessage, warnings, preview}) {
    const incomplete = warnings.length > 0;
    for (const [key, text] of warnings) missing(key, text);
    const rows = preview || drawRows(data);
    for (const {item, card, title} of rows) {
      const record = title.querySelector(".work-item-state");
      const showRecord = (text, tone = "") => {
        record.firstElementChild.textContent = text;
        record.className = ("hc-quiet work-item-state " + tone).trim();
        if (state.detailOpener && title.contains(state.detailOpener)) {
          $("detail-content").querySelector(".today-detail-record").textContent = text;
        }
      };
      const post = postFor(item);
      post.rows.push({item, card, showRecord});
      if (post.uncertain || incomplete) {
        unverified(post);
        continue;
      }
      const opened = item.opened_at ?? item.last_seen_at ?? item.first_seen_at ?? 0;
      const mergedMarks = {};
      // Reopening keeps the item ID. Only the newest mark per action for the current occurrence applies.
      for (const source of [marksByItem[item.item_id], roundsByMessage[item.message_id]]) {
        for (const mark of Object.values(source || {})) {
          if (Number.isFinite(mark.marked_at) && mark.marked_at >= opened &&
              (!mergedMarks[mark.action] || mark.marked_at > mergedMarks[mark.action].marked_at)) mergedMarks[mark.action] = mark;
        }
      }
      // Only a fresh mark can verify the last action. An older mark of the same kind cannot.
      if ([...recent.get(post.key) || []].some(([action, id]) => !id || mergedMarks[action]?.commandId !== id)) {
        unverified(post);
        continue;
      }
      const target = outsideTargetKey(item);
      if (outside.has(target) && !Object.keys(mergedMarks).length) showRecord(recordedLabels.external_done, "has-record");
      else showRecord(workItemState(mergedMarks), Object.keys(mergedMarks).length ? "has-record" : "");
      if (opsAvailable() && item.item_id && (item.message_id || item.external_target)) {
        const actions = el("div", null, "card-actions");
        const status = el("div", null, "hc-quiet today-result", {role: "status"});
        if (item.kind === "loop" && item.message_id) {
          const adopt = el("button", "このやり取りを依頼にする", "text-button", {type: "button"});
          adopt.setAttribute("aria-describedby", title.id);
          adopt.onclick = async event => {
            event.stopPropagation();
            if (adopt.disabled || actions.inert) return;
            cancelAdoption();
            const choice = {button: adopt};
            adoption = choice;
            rememberItem(item);
            try {await adoptLoopCandidate(item, adopt, status, () => adoption === choice);}
            finally {if (adoption === choice) cancelAdoption();}
          };
          actions.append(adopt);
        }
        for (const [action, label] of Object.entries(actionLabels)) {
          if (!item.message_id && action !== "external_done") continue;
          if (action === "external_done" && (!hc.resident || !hc.user || !item.external_target)) continue;
          const mark = mergedMarks[action];
          if (mark && action === "confirmed") confirmedItems.add(item);
          const button = el("button", mark ? recordedLabels[action] : label, "button");
          button.setAttribute("aria-describedby", title.id);
          button.disabled = Boolean(mark);
          if (action === "external_done") {
            if (!outsideButtons.has(target)) outsideButtons.set(target, []);
            outsideButtons.get(target).push({button, showRecord});
            if (outside.has(target)) button.disabled = true;
          }
          button.dataset.followupAction = `${item.item_id}:${action}`;
          button.onclick = async event => {
            event.stopPropagation();
            if (button.disabled || actions.inert || !button.isConnected || !current()) return;
            if (post.saving) {holdForRecord(card); return;}
            post.saving = true;
            cancelAdoption();
            const controls = [...actions.querySelectorAll("button")].filter(control => !control.disabled);
            for (const control of controls) control.disabled = true;
            let result;
            try {
              result = action === "external_done" ? await submitExternalDoneAction(item, button, status)
                : await submitRoundAction(item, action, button, status);
            } finally {
              post.saving = false;
              for (const control of controls) control.disabled = control === button && Boolean(result?.applied);
            }
            if (!card.isConnected) return;
            if (result?.applied) {
              if (action === "external_done") {
                outside.add(target);
                for (const peer of outsideButtons.get(target)) {
                  if (!peer.button.isConnected || peer.button === button) continue;
                  peer.button.disabled = true;
                  peer.showRecord(recordedLabels.external_done, "has-record");
                }
              } else {
                if (!recent.has(post.key)) recent.set(post.key, new Map());
                recent.get(post.key).set(action, result.commandId);
                if (post.rows.length > 1) unverified(post, item);
              }
              showRecord(recordedLabels[action], "has-record");
              if (action === "confirmed") confirmedItems.add(item);
              updateRound();
              if (document.activeElement === document.body) {status.tabIndex = -1; status.focus();}
            } else if (document.activeElement === document.body) button.focus();
          };
          actions.append(button);
        }
        card.append(actions, status);
      }
    }
    if (!incomplete) roundItems.push(...data.items);
    cursor = data.next_cursor;
    updateRound();
    return rows[0]?.title.firstElementChild;
  }

  // The round walks the open items; those whose 確認 is already on record are not offered again.
  const roundItems = [], confirmedItems = new Set();
  let readingMore = false;
  const readingQueue = () => readingMore || loading.isConnected;
  const pendingRound = () => roundItems.filter(item => item.item_id && item.message_id &&
    !confirmedItems.has(item) && !postFor(item).uncertain);
  const stampAttentionKinds = new Set(["urgent", "signal", "task", "rx_period"]);
  function stampBatchCandidates() {
    const blocked = new Set(), chosen = [], seen = new Set();
    for (const item of roundItems) {
      if (item.message_id && stampAttentionKinds.has(item.kind)) blocked.add(`${item.project_id}:${item.message_id}`);
    }
    for (const item of pendingRound()) {
      const key = `${item.project_id}:${item.message_id}`;
      if (item.kind !== "mention" || blocked.has(key) || seen.has(key)) continue;
      seen.add(key);
      chosen.push(item);
      if (chosen.length === 20) break;
    }
    return chosen;
  }
  function updateRound() {
    const count = pendingRound().length;
    roundStart.disabled = readingQueue() || !count;
    stampBatchStart.disabled = readingQueue() || !stampBatchCandidates().length;
    if (missingRecords.size) {
      remaining.textContent = count ? `照合できた項目のうち巡回対象 ${count}件` : "巡回対象の件数を確定できません";
      return;
    }
    remaining.textContent = cursor ? `表示中のうち ${count}件` : `巡回対象 ${count}件`;
  }
  roundStart.onclick = () => {
    if (readingQueue() || roundStart.disabled) return;
    return changeQueue(controls, () => {
      cancelAdoption();
      return showRoundScreen(pendingRound(), labels, {...actionLabels, confirmed: "確認を記録"}, outside);
    });
  };
  stampBatchStart.onclick = () => {
    if (readingQueue() || stampBatchStart.disabled) return;
    cancelAdoption();
    return submitStampBatch(stampBatchCandidates(), stampBatchStart, stampBatchStatus);
  };

  function showOverview(data) {
    if (data.counts && data.computed !== false) {
      const urgent = data.counts.urgent;
      if (!hc.todayKind && Number.isSafeInteger(urgent) && urgent > 0) {
        const label = `${labels.urgent} ${urgent}件`;
        quick.append(icon("filter"), label);
        quick.setAttribute("aria-label", `${label}に絞り込む`);
        quick.classList.add("today-urgent");
        quick.hidden = false;
      }
      sectionLinks?.setUrgent(Number.isSafeInteger(urgent) && urgent > 0 ? urgent : 0, () => {
        heading.tabIndex = -1;
        focusReadingStart(heading, queue);
      });
      const total = Object.values(data.counts).reduce((sum, count) => sum + count, 0);
      filter.options[0].textContent = `すべて（${total}件）`;
      for (const option of filter.options) {
        if (option.value) option.textContent = `${labels[option.value]}（${data.counts[option.value] || 0}件）`;
      }
    }
    showUncounted(data.not_counted || []);
  }

  async function load() {
    const page = await readItems();
    if (!page || !host.isConnected) return;
    const {data} = page;
    updateQueue(() => {
      appendPage(page);
      if (cursor && sameReader() && place.pages > 1) loading.textContent = "続きの確認項目を読み込んでいます…";
    });
    // Coming back reads again the pages that were shown (fresh records, not a stored copy), up to ten.
    let reread = null;
    while (cursor && sameReader() && pages < Math.min(place.pages, 10)) {
      let next;
      try {next = await readItems();} catch (error) {reread = error; break;}
      if (!next) return;
      updateQueue(() => appendPage(next));
      pages++;
    }
    updateQueue(() => finishList(data, reread));
  }

  // A failed return belongs to the retry on this screen, never to a later visit to Today.
  let retryButton, resumeItem;
  const invalidCursor = error => error?.code === "cursor_scope_or_generation_changed";
  function itemReadProblem(label, error) {
    const stale = invalidCursor(error);
    const generation = state.generation, range = careScopeGuard();
    const active = () => current() && host.isConnected && problem.isConnected && list.contains(problem);
    const ready = () => active() && !pendingRecord() && range() && sameReader() && state.generation === generation &&
      !connection.newer && !hasEditors(hc.page) && !snapshotEditing();
    const problem = readProblem(stale ? "一覧が変わりました。「もう一度読み込む」で先頭から更新します。" : label, stale ? null : error, async () => {
      const retry = {item: resumeItem && sameReader() && sameScope() ? resumeItem : null};
      if (!stale) return changeQueue(problem, () => showToday({retry}));
      if (holdForRecord(problem)) return;
      // A cursor from the older publication cannot be appended to a new one.
      // A manual retry must not start a notification check or redraw the status band on another screen.
      if (!ready()) {
        problem.problemLabel.textContent = "このままでは一覧を更新できません。入力内容を確かめ、画面上部の「更新」を押してください。";
        return;
      }
      let latest = pendingSnapshotGeneration;
      if (!latest) {
        const waiting = watchActionFocus(retryButton, {reading: true, owner: problem});
        let failed = false;
        try {latest = await generationProbe({readOnly: true});}
        catch {failed = true;}
        if (!waiting() || !ready() || readerMoved(retryButton)) return;
        if (pendingSnapshotGeneration) {
          problem.problemLabel.textContent = "新しい内容があります。もう一度読み込んでください。";
          return;
        }
        if (failed) {
          problem.problemLabel.textContent = "更新の有無を確認できませんでした。もう一度読み込んでください。";
          return;
        }
      }
      if (!latest || latest.generation_id === generation) return showToday({retry});
      pendingSnapshot(latest);
      return setScreen("today", {retry, focusHeading: true});
    }, active);
    retryButton = problem.querySelector("button");
    return problem;
  }

  function finishList(data, reread) {
    // A failed re-read is said so, and the pages to read stay as they were for the next try.
    if (reread) list.append(itemReadProblem("続きを更新できませんでした。", reread));
    else if (sameReader()) place.pages = pages;
    // A snapshot from before the follow-up table existed has not computed them yet: that is not "none found".
    if (data.computed === false) list.append(el("p", "確認項目はまだ集計されていません。次の更新の後に表示されます。", "empty"));
    else if (!data.items.length && !data.next_cursor) list.append(el("p", "この条件に合う確認項目は見つかりませんでした。", "empty"));

    if (!cursor || invalidCursor(reread)) return;
    const more = el("button", "さらに表示", "load-more"), feedback = el("div");
    more.setAttribute("aria-label", "確認項目をさらに表示");
    paging.append(feedback, more);
    function replacePaging(next, error = null) {
      const fromRetry = retryButton && document.activeElement === retryButton && !readerMoved(retryButton);
      retryButton?.closest(".read-problem").remove();
      retryButton = null;
      if (!cursor || error) more.remove();
      if (error) list.append(itemReadProblem("続きを読み込めませんでした。", error));
      const target = retryButton || next || (cursor ? more : listEnd(feedback, "表示できる確認項目はここまでです。"));
      if (fromRetry) focusReadingStart(target);
      return target;
    }
    function onError(error) {
      if (invalidCursor(error)) return replacePaging(null, error);
      // A second failure at the same cursor does not need another error and retry button.
      if (!retryButton) return null;
      retryButton.closest(".read-problem").problemLabel.textContent = "続きを更新できませんでした。";
      return more;
    }
    // After a scroll, avoid putting an unseen patient's button under the Enter key.
    function resumeReading() {
      const area = list.getBoundingClientRect?.();
      const middle = area && (Math.max(0, area.top) + Math.min(globalThis.innerHeight, area.bottom)) / 2;
      const card = [...list.querySelectorAll(".card")].find(node => node.getBoundingClientRect?.().bottom > middle);
      const anchor = card || queue;
      anchor.tabIndex = -1;
      anchor.focus({preventScroll: true});
    }
    listContinuation({more, feedback, valid: current, onError, resumeReading}, async () => {
      // A later page can change the records of a post already in this list.
      readingMore = true;
      updateRound();
      try {return await readItems();}
      finally {
        readingMore = false;
        if (current()) updateRound();
      }
    }, next => {
      const first = updateQueue(() => appendPage(next));
      pages++;
      next.reader.pages = pages;
      resumeItem = null;
      return replacePaging(first);
    }, "続きの確認項目を読み込めませんでした。");
  }

  // Each source has its own fetch state. Two rooms belonging to one patient are not two patients.
  // The rooms stay folded under their count and are drawn when it is first opened.
  const uncounted = el("section", null, "hc-card-list today-uncounted");
  let openUncounted = null;
  function showUncounted(rows) {
    uncounted.replaceChildren();
    openUncounted = null;
    if (!rows.length) return;
    noteTodayNames(rows);
    const title = el("summary", null, "", el("strong", `MCSの投稿に未取得がある部屋 ${rows.length}件`));
    const rooms = el("details", null, "", title,
      el("p", "確認項目の集計に含まれていない投稿がある可能性があります。", "hc-quiet"));
    uncounted.append(rooms);
    let drawn = 0, started = false;
    function draw() {
      if (started) return;
      started = true;
      uncounted.setAttribute("aria-busy", "true");
      next();
    }
    rooms.ontoggle = () => {if (rooms.open) draw();};
    openUncounted = () => {
      rooms.open = true;
      draw();
      title.focus({preventScroll: true});
      title.scrollIntoView?.({block: "start"});
    };
    function next() {
      if (!current() || !host.isConnected) return;
      const fragment = document.createDocumentFragment();
      for (const row of rows.slice(drawn, drawn + 48)) {
        const patient = nameTodayLine(el("button", null, "text-button"), () => todayPatient(row));
        patient.onclick = () => openLinkedPatient(row.project_id);
        fragment.append(el("article", null, "uncounted-patient", patient, el("div", null, "chips", ...fetchChips(row))));
        drawn++;
      }
      rooms.append(fragment);
      if (drawn < rows.length) continuePatientRows(next);
      else uncounted.removeAttribute("aria-busy");
    }
  }
  queue.append(uncounted);

  // The statistics shortcut can reveal the notices before the follow-ups or their marks arrive.
  const returning = noticeTarget && !focusRound && !focusFilter && !focusQueue && !focusUncounted && !focusNotices;
  const noticeJump = (focusNotices || returning) && notices && notices.loaded.then(total => {
    if (!current() || !notices.isConnected || !focusUntouched()) return;
    if (returning && !awaitingChartReturn(noticeTarget)) return;
    if (returning && total != null) focusReturnedNotice(notices, noticeTarget);
    else focusNoticeTitle(notices, true);
  });
  const opened = place.opened || retry?.item;
  const resuming = !noticeJump && !focusRound && !focusFilter && !focusQueue && !focusUncounted &&
    !(priorPost && (boardTarget || visitLineTarget)) && (opened || retry);
  const sameScope = resuming && careScopeGuard();
  // Rows above the queue arrive independently. Keep the return visible only until the reader moves.
  function focusReturn(target, top) {
    target.focus({preventScroll: true});
    const reveal = () => {
      if (Number.isFinite(top)) scroller().scrollTop += target.getBoundingClientRect().top - top;
      target.scrollIntoView?.({block: Number.isFinite(top) ? "nearest" : "center", inline: "nearest"});
    };
    reveal();
    if (!globalThis.ResizeObserver) return;
    const layout = new ResizeObserver(() => {
      if (!current() || !sameReader() || !sameScope() || document.activeElement !== target || readerMoved(target)) {
        layout.disconnect();
        stop();
      } else reveal();
    });
    const stop = watchActionFocus(target, {reading: true, owner: target, onCancel: () => layout.disconnect()});
    layout.observe(host);
  }
  let finishFocus, canReturn = false;
  const backHere = () => current() && sameReader() && sameScope() && !place.opened;
  if (resuming || priorPost) place.opened = null;
  if (resuming) {
    // Start just after navigation itself focuses the page heading.
    Promise.resolve().then(() => {
      const active = document.activeElement;
      if (current() && focusUntouched() && !active?.matches?.("input, textarea, select")) {
        const untouched = watchActionFocus(active, {reading: true, owner: host});
        // The two lists load independently. A slow queue must not hold up the previous closing.
        if (priorPost) Promise.resolve(carryRead).then(button => {
          if (untouched() && button?.isConnected && backHere() && priorPost.current()) focusReturn(button, priorPost.top);
        });
        else finishFocus = untouched;
      }
    });
  }
  let loaded = false;
  try {await load(); loaded = true;}
  catch (error) {
    if (!current()) return;
    const pending = error?.initialSnapshotPending || (initialSnapshotPending() && error?.code === "snapshot_unavailable");
    updateQueue(() => list.replaceChildren(pending ? el("p", INITIAL_SNAPSHOT_NOTE, "empty", {role: "status"})
      : itemReadProblem("確認項目を読み込めませんでした。", error)));
  }
  finally {
    canReturn = finishFocus?.();
    updateQueue(() => loading.remove());
    if (loaded && current()) updateRound();
  }
  if (!current()) return;
  if (noticeJump) return noticeJump;
  // Opened from a count of rooms with posts not yet collected. A failed read already says so in the list.
  if (focusUncounted) {
    if (!loaded || !focusUntouched()) return;
    if (openUncounted) {openUncounted(); return;}
    const none = el("p", "MCSの投稿に未取得がある部屋は、いまの一覧には見つかりませんでした。", "hc-quiet", {role: "status", tabIndex: -1});
    uncounted.append(none);
    none.focus();
    return;
  }
  if (focusRound && host.isConnected && (!document.activeElement || document.activeElement === document.body)) {
    if (roundStart.disabled || roundStart.hidden) {
      tools.open = true;
      filter.focus();
    } else roundStart.focus();
  } else if (canReturn && backHere()) {
    const cards = [...list.querySelectorAll(".card")].filter(row => row.dataset.todayItem);
    const match = cards.find(row => row.dataset.todayItem === opened);
    if (!match && retryButton) {
      resumeItem = opened;
      focusReturn(retryButton);
      return;
    }
    // Priorities can change between pages. Never return to an unrelated first item.
    if (!match) {
      if (!cursor || retry || focusHeading) {
        heading.tabIndex = -1;
        focusReturn(heading);
      }
      return;
    }
    const head = match.querySelector(".work-item-head");
    if (head) focusReturn(head);
  }
}
hcScreens.register("today", {label: "今日", order: 20, show: options => showToday(options), available: () => true, listKind: "none"});
