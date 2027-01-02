"use strict";
// Resident-screen operations: sending stamps (#463) and creating or updating MCS requests (#467). Needs ui_kit.js and homecare.js's hc at call time.
// Resident-screen stamp sending (#463): the browser names only the displayed generation, the target, the operation and
// the automatic reason for that press; the server derives the actor from the staff session and the evidence from the
// snapshot.  The answer is the queued state — the outcome arrives later through stamp-status.
// Kind → [label, emoji], as mcs/core/stamp_contract.py STAMP_TYPES; the snapshot names one's own stamps by emoji.
const stampKinds = {viewed: ["見ました", "👀"], accepted: ["承知", "🙆"], thanked: ["感謝", "🙏"], good: ["いいね", "👍"], completed: ["完了", "✅"]};
const stampOutcomes = {rejected: "拒否", queued: "受理（送信待ち）"};
const stampErrors = {screen_changed: screenChanged, stamp_not_allowed: "スタンプの送信が許可されていません（操作者またはアカウントの設定を確認）",
  config_unreadable: "送信設定を読み取れません。管理者に設定の確認を依頼してください",
  stamp_snapshot_changed: "表示後にデータが更新されました",
  stamp_account_mismatch: "MCSのログイン先と設定を照合できませんでした",
  stamp_intent_expired: "操作の有効期限が切れました。必要なら最新の投稿から操作してください",
  stamp_target_invalid: "この投稿には送信できません", stamp_observation_required: "スタンプの取得後に操作してください",
  stamp_target_changed: "投稿の状態が変わりました",
  source_missing: "元の投稿が見つかりません",
  stamp_result_unknown: "前の操作の結果を確認中です。再送しないでください",
  stamp_restore_hold: "データの復元を確認中です。管理者に確認してください",
  stamp_witness_capacity: "この投稿の操作記録が上限に達しました。管理者に連絡してください",
  stamp_witness_invalid: "操作記録を読み取れません。管理者に連絡してください",
  stamp_receipt_invalid: "承認記録を確認できません。管理者に連絡してください",
  stamp_server_rejected: "MCSが操作を受け付けませんでした。元の投稿を確認してください",
  stamp_reconcile_expired: "1時間以上経っても操作どおりの状態を確認できませんでした。再送していません",
  stamp_own_changed: "自分のスタンプが変わりました",
  stamp_unavailable: "スタンプ送信は現在使えません", bad_request: "送信内容を確認できませんでした",
  batch_forbidden_kind: "情報共有だけの投稿ではないため、まとめて送信できません",
  stamp_batch_invalid: "まとめて送信する投稿を確認できませんでした",
  stamp_batch_entry_invalid: "まとめて送信する投稿の内容を確認できませんでした",
  stamp_batch_stopped: "送信を止めました",
  duplicate_entry: "同じ投稿が重なっています"};

const stampProblem = code => Object.hasOwn(stampErrors, code) ? stampErrors[code] : null;

// A timeline copy and its open detail can both show the same post. Keep only the
// outcome for this page in memory. No reason, name or command ID is kept here.
const stampAttempts = new Map();
// Keep a receipt check available to replacement cards only for the lifetime of the same attempt.
const stampRechecks = new WeakMap();
let stampGeneration = null;
function renderStampAttempt(box, attempt) {
  const recheck = stampRechecks.get(attempt);
  const choices = box.querySelector(".stamp-controls");
  for (const button of choices.querySelectorAll("button")) button.disabled = attempt.locked;
  // The previous selection is no longer a usable action once the operator has pressed.
  choices.hidden = attempt.locked;
  const status = box.querySelector(".stamp-status");
  status.replaceChildren();
  status.textContent = attempt.message;
  if (recheck) {
    const check = el("button", "送信結果を再確認", "text-button stamp-recheck", {type: "button"});
    check.onclick = () => {
      if (!check.disabled && stampAttempts.get(box.dataset.stampKey) === attempt) return recheck(box);
    };
    status.append(check);
  }
  const heading = box.querySelector(".stamp-heading");
  heading.hidden = !attempt.locked || attempt.state === "confirmed";
  heading.replaceChildren();
  if (!heading.hidden) heading.append(el("span", attempt.label));
  if (attempt.state === "confirmed" || attempt.refresh || (attempt.state === "unknown" && !recheck)) {
    const refresh = el("button", "更新", "text-button stamp-refresh", {type: "button", title: "投稿とスタンプの表示を更新する"});
    refresh.onclick = () => $("refresh").click();
    status.append(refresh);
  }
  status.dataset.state = attempt.state;
  status.hidden = false;
}

function canManageStampOperators() {
  return officeAdminOpsAvailable();
}

function officeAdminOpsAvailable() {
  return opsAvailable() && hc.officeWide === true && hc.staffAdmin === true && !closingSession;
}

function stampHelp(restriction) {
  const note = el("p", restriction.message, "state-note");
  if (["not_operator", "sending_disabled"].includes(hc.stamps) && canManageStampOperators()) {
    const user = hc.user;
    note.append(el("button", "スタンプ送信者の設定を開く", "text-button", {type: "button", onclick: async () => {
      if (user !== hc.user || !canManageStampOperators()) return;
      await setScreen("office", {section: "settings"});
      const panel = document.querySelector(".stamp-operators");
      if (!panel || user !== hc.user || !canManageStampOperators()) return;
      panel.open = true;
      panel.querySelector("summary").focus();
      panel.scrollIntoView({block: "start"});
    }}));
  }
  return note;
}

function stampRestriction() {
  if (!hc.resident) return {cause: "端末用画面", message: "端末用の画面では送信できません。書き込みが有効なまちそいに職員としてログインしてください。"};
  if (hc.readOnly) return {cause: "閲覧専用", message: "閲覧専用のため、スタンプは書き込み可能なまちそいで送信してください。"};
  if (!hc.user) return {cause: "ログインが必要", message: "スタンプ送信には職員のログインが必要です。"};
  if (hc.stamps === true) return null;
  if (hc.stamps === "config_unreadable") return {cause: "設定を読めません", message: canManageStampOperators() ?
    "事業所のMacで送信設定を読み取れるか確認してください。" : stampErrors.config_unreadable + "。"};
  if (hc.stamps === "intake_unavailable") return {cause: "取込設定を確認", message: "スタンプの送信準備ができていません。管理者に取込設定の確認を依頼してください。"};
  if (hc.stamps === "not_operator") return {cause: "操作者未登録", message: canManageStampOperators() ?
    "事業所の設定でスタンプ送信者に登録できます。" :
    `管理者に自分の職員ID（${hc.user.staff_id}）を伝えて、登録を依頼してください。`};
  if (hc.stamps === "sending_disabled") return {cause: "送信設定を確認", message: canManageStampOperators() ?
    "事業所の設定で送信者とMCSアカウントの設定状況を確認してください。" :
    "スタンプを送信できません。管理者に送信設定とMCSアカウントの確認を依頼してください。"};
  return {cause: "送信可否が不明", message: "スタンプの送信可否を確認できません。画面を更新してください。"};
}

// A permission change replaces just the stamp controls, including on a cached reply when it returns.
const stampSources = new WeakMap();
function localStampControls(row, room = null) {
  if (typeof hc === "undefined" || row.body_state === "deleted") return null;
  let controls = buildStampControls(row, room);
  // Revoking write access must not discard an outstanding receipt. Keep the
  // restriction visible and never construct a send button on a read-only panel.
  if (!controls.dataset.stampKey && hc.resident && hc.user && !closingSession &&
      stampAttempts.get(`${row.project_id}/${row.message_id}`)?.sameSession()) {
    const panel = stampPanel(row);
    if (controls.dataset.stampReadProblem) panel.dataset.stampReadProblem = "1";
    controls.classList.remove("stamp-unavailable");
    controls.classList.add("stamp-restriction");
    panel.append(controls);
    controls = panel;
  }
  stampSources.set(controls, {row, room, permission: hc.stamps});
  if (controls.dataset.stampKey) syncStampAttempt(controls);
  return controls;
}
function syncStampControls(root) {
  for (const controls of root.querySelectorAll(".stamp-picker, .stamp-unavailable")) {
    const source = stampSources.get(controls);
    if (!source) continue;
    if (source.permission === hc.stamps) {
      if (controls.dataset.stampKey) syncStampAttempt(controls);
      continue;
    }
    const replacement = localStampControls(source.row, source.room);
    const focused = controls.contains(document.activeElement);
    if (replacement) controls.before(replacement);
    controls.remove();
    if (focused && replacement) {
      // Holding Enter on an explanation must never activate a newly available action.
      const toggle = replacement.querySelector("summary");
      if (!toggle) replacement.tabIndex = -1;
      (toggle || replacement).focus({preventScroll: true});
    }
  }
}
// The five original images share one local sprite. Text remains usable without images.
function stampIcon(kind) {
  const img = el("img", null, "stamp-image stamp-" + kind, {alt: "", "aria-hidden": "true"});
  img.onerror = () => {
    // Restore the text fallback on both the picker and the bare counts.
    img.parentElement?.classList.add("stamp-image-missing");
    img.hidden = true;
  };
  img.src = "mcs-reactions.png";
  return img;
}
const stampByEmoji = new Map(Object.entries(stampKinds).map(([kind, [label, emoji]]) => [emoji, {kind, label}]));
function stampValue(emoji, count) {
  const known = stampByEmoji.get(emoji);
  if (!known) return el("span", [emoji, count].join(""));
  const text = count == null ? known.label : String(count);
  return el("span", null, "stamp-value", {title: known.label}, stampIcon(known.kind),
    count == null ? null : el("span", known.label, "stamp-count-name sr-only"), el("span", text));
}
function stampReadProblem(row) {
  const stamps = row.stamps;
  if (!stamps || row.body_state !== "full" || stamps.archived) return null;
  if (stamps.refresh_failed) {
    const missing = stamps.state === "not_fetched" ? acquisitionLabel("not_fetched") + "・" : "";
    return {cause: missing + "再" + acquisitionLabel("fetch_failed"),
      message: "スタンプの再取得に失敗しました。「更新」で確認してください。"};
  }
  if (stamps.state === "invalid") return {cause: "記録不明",
    message: "スタンプの記録を読み取れませんでした。「更新」で確認してください。"};
  if (stamps.state !== "observed") return {cause: acquisitionLabel("not_fetched"), missing: true,
    message: "スタンプの取得後に送信できます。"};
  return null;
}
function stampPanel(row) {
  const box = el("div", null, "stamp-picker", {role: "group", tabIndex: -1});
  const choices = el("div", null, "stamp-controls"), status = el("div", null, "stamp-status");
  const key = `${row.project_id}/${row.message_id}`;
  box.dataset.stampKey = key;
  box.dataset.focusKey = "stamp:" + key;
  box.dataset.subject = `${row.parent_id ? "返信" : "投稿"} ${row.message_id}`;
  status.hidden = true; status.setAttribute("role", "status");
  box.setAttribute("aria-label", `MCSスタンプ（MCS ID ${row.project_id}、${box.dataset.subject}）`);
  box.append(el("div", null, "stamp-heading", {hidden: true}), choices, status);
  return box;
}
function buildStampControls(row, room) {
  // The receipt and the operator's permissions are independent. Keep failed
  // reads distinct from missing data even when the reader cannot send.
  const restriction = stampRestriction(), issue = stampReadProblem(row);
  if (issue) {
    const summary = el("summary", `スタンプ ${issue.cause}・送信不可`);
    if (restriction) summary.title = restriction.cause;
    const details = el("details", null, "stamp-unavailable stamp-read-problem", summary,
      !issue.missing || !restriction ? el("p", issue.message, "state-note") : null,
      restriction ? stampHelp(restriction) : null);
    if (issue.missing) details.dataset.unfetched = "1";
    details.dataset.stampReadProblem = "1";
    return bindPostDisclosure(details);
  }
  if (restriction) {
    return bindPostDisclosure(el("details", null, "stamp-unavailable", el("summary", `スタンプ送信不可（${restriction.cause}）`),
      stampHelp(restriction)));
  }
  let problem = "";
  if (row.stamps?.archived) problem = "アーカイブ済みの部屋にはスタンプを送信できません。";
  else if (row.body_state !== "full") problem = "投稿の本文を取得できていないためスタンプを送信できません。";
  else if (!row.stamps) problem = "スタンプの取得後に送信できます。";
  else if (row.stamps.own_state === "unknown") problem = "自分のスタンプを特定できません。MCSの元の投稿で確認してください。";
  else if (!row.generation_id) problem = "投稿の取得時点が不明です。画面を更新してからスタンプを選んでください。";
  if (problem) return el("span", problem, "stamp-unavailable");
  const box = stampPanel(row), choices = box.querySelector(".stamp-controls");
  const self = row.stamps.self || "";
  box.classList.toggle("stamp-selected", stampByEmoji.has(self));
  function add(kind, name, cancel) {
    const label = cancel ? "取り消し" : name;
    const button = el("button", label, cancel ? "button stamp-button stamp-cancel" : "button stamp-button");
    button.type = "button";
    if (kind) {
      button.dataset.stampKind = kind;
      button.prepend(stampIcon(kind));
    }
    button.setAttribute("aria-pressed", String(cancel));
    if (cancel) {
      button.setAttribute("aria-label", name ? `押した「${name}」を取り消し` : "自分のスタンプを取り消し");
    } else {
      button.setAttribute("aria-label", self ? `MCSスタンプを「${name}」に変更` : `MCSに「${name}」を送信`);
    }
    button.title = button.getAttribute("aria-label");
    button.onclick = () => sendLocalStamp(row, cancel ? null : kind, label, box, room);
    choices.append(button);
  }
  for (const [kind, [name, emoji]] of Object.entries(stampKinds)) add(kind, name, self === emoji);
  if (self && !stampByEmoji.has(self)) add(null, null, true);
  if (stampGeneration !== state.generation) {
    stampGeneration = state.generation;
    for (const [id, sent] of stampAttempts) {
      if (!sent.pending && !sent.observation && sent.generation !== stampGeneration) stampAttempts.delete(id);
    }
  }
  return box;
}

function keepStampRejections(generation) {
  // A different post's success can redraw the deck as soon as a refusal arrives.
  // Carry that result into the new cards once, without locking the new observation.
  for (const attempt of stampAttempts.values()) {
    if (attempt.state !== "rejected" || !attempt.locked) continue;
    attempt.generation = generation;
    attempt.locked = false;
    attempt.refresh = false;
  }
}

function syncStampAttempt(box) {
  const key = box.dataset.stampKey;
  const attempt = stampAttempts.get(key);
  // An unrelated publication does not establish anything about this post. Keep
  // the receipt available until the current snapshot has actually observed it again.
  if (attempt?.sameSession()) {
    const shown = stampSources.get(box)?.row, before = attempt.observation;
    const current = shown && shown.generation_id === state.generation;
    // A publication seen while waiting for the receipt is not a later observation.
    const at = shown?.stamps?.observed_at;
    if (attempt.pending && current && Number.isFinite(at)) {
      before.at = Math.max(before.at ?? at, at);
    }
    const fresh = current && before && shown.generation_id !== before.generation &&
      shown.stamps?.state === "observed" && !shown.stamps.refresh_failed && shown.stamps.own_state !== "unknown" &&
      ((shown.stamps.self || "") === before.expected || (shown.generation_id !== attempt.generation &&
        Number.isFinite(at) && (before.at == null || at > before.at)));
    if (attempt.pending || (before ? !fresh : attempt.generation === state.generation)) {
      return renderStampAttempt(box, attempt);
    }
  }
  stampAttempts.delete(key);
  // A closed reply can still show a pending operation that the server has since refused.
  const status = box.querySelector(".stamp-status");
  if (status.hidden || status.dataset.state === "refused") return;
  status.replaceChildren();
  status.hidden = true;
  delete status.dataset.state;
  box.querySelector(".stamp-heading").hidden = true;
  box.querySelector(".stamp-controls").hidden = false;
  for (const button of box.querySelectorAll(".stamp-button")) button.disabled = false;
  box.querySelector(".stamp-heading").replaceChildren();
}

async function sendLocalStamp(row, kind, label, box, room) {
  const key = box.dataset.stampKey, user = hc.user;
  let source = box, top = box.closest(".chat-col-posts")?.scrollTop;
  const current = () => box.isConnected &&
    (room ? channelIds(room).includes(row.project_id) : inCurrentChannel(row.project_id)) &&
    !stampRestriction();
  if (!current() || stampAttempts.get(key)?.locked) return;
  const op = kind ? "add" : "cancel", previous = row.stamps.self;
  // The direct press is the staff member's approval. Record only the operation and
  // the selected kinds. No post, patient name or free text belongs in the reason.
  const prior = stampByEmoji.get(previous)?.label || "スタンプ";
  const action = !kind ? `「${prior}」を取り消し` :
    previous ? `「${prior}」から「${label}」に変更` : `「${label}」を送信`;
  const reason = `まちそいのスタンプ操作：${action}`;
  const sameSession = () => hc.user === user && hc.resident && !closingSession;
  const observation = {generation: row.generation_id, expected: kind ? stampKinds[kind][1] : "", at: row.stamps.observed_at};
  const update = (status, message, pending = false, recheck = null, error = null) => {
    if (!sameSession()) return;
    if (status === "confirmed") message = !kind ? `${prior}を取り消しました` :
      previous ? `${label}に変更しました` : `${label}を送信しました`;
    const attempt = {message, sameSession, state: status, label: action, pending, locked: status !== "refused", generation: state.generation};
    attempt.refresh = ["stamp_snapshot_changed", "stamp_own_changed", "stamp_target_changed"].includes(error);
    if (pending || status === "confirmed" || status === "unknown") {
      attempt.observation = observation;
    }
    if (recheck) stampRechecks.set(attempt, picker => {
      // The receipt button disappears while checking. Follow the copy that was
      // pressed, even when the original card has already been replaced.
      source = picker;
      top = picker.closest(".chat-col-posts")?.scrollTop;
      picker.focus({preventScroll: true});
      return recheck();
    });
    if (attempt.locked) stampAttempts.set(key, attempt);
    else stampAttempts.delete(key);
    const copies = new Set([box, source, ...document.querySelectorAll(".stamp-picker")]);
    for (const copy of copies) {
      if (copy.dataset.stampKey !== key) continue;
      if (attempt.observation) syncStampAttempt(copy);
      else renderStampAttempt(copy, attempt);
    }
    if (!pending && hc.mode === "chats" && top != null) {
      settleChatStamp(source, {attempt, user, top});
    }
  };
  box.focus({preventScroll: true});
  update("pending", "送信を受け付けたか確認しています…", true);
  const body = {project_id: row.project_id, message_id: row.message_id, generation_id: row.generation_id, op, reason};
  if (kind) body.reaction_type = kind;
  const answer = await csrfPost("api/hc/stamp", body, hc.csrf);
  const {command_id: id, outcome} = answer.data;
  const checkable = typeof id === "string" && /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(id);
  // A sync failure may follow publication. Only read the original receipt, without claiming admission.
  if (answer.unknown && answer.status === 503 && outcome === "unknown" && checkable) {
    update("checking", "受付結果を確認中。再送しないでください。", true);
    pollStampStatus(id, update, user);
    return;
  }
  if (answer.unknown || (answer.ok && (!checkable || (outcome !== undefined && outcome !== "queued")))) {
    update("unknown", "結果不明。再送しないでください。");
    return;
  }
  if (!answer.ok) {
    const message = stampProblem(answer.data.error) || "送信できませんでした。操作者と投稿を確認してください。";
    update("refused", message, false, null, answer.data.error);
    return;
  }
  update("queued", stampOutcomes.queued, true);
  pollStampStatus(id, update, user);
}

function pollStampStatus(commandId, update, user) {
  // A manual check reads one receipt only. Keep the command id out of page state and markup.
  const expired = message => update("unknown", message, false, recheck);
  const recheck = async () => {
    if (hc.user !== user || !hc.resident || closingSession) return;
    update("checking", "送信結果を確認しています…", true);
    const state = await read();
    if (state === "queued") expired("結果待ち。再送しないでください。");
    else if (state === "failed") expired("送信結果を取得できません。再送せず「更新」で投稿を確認してください。");
  };
  const read = async () => {
    if (hc.user !== user || !hc.resident || closingSession) return "done";
    try {
      const data = await api("hc/stamp-status", {id: commandId});
      if (data.state === "confirmed") {update(data.state); return "done";}
      if (data.state === "rejected") {
        let reason = stampProblem(data.error);
        if (data.error === "stamp_account_mismatch") {
          if (data.stamp_account_check === "unverified") reason = "本人IDを取得できません。MCSの元の投稿で操作してください";
          if (data.stamp_account_check === "mismatch") reason = "ログイン中のMCSアカウントが設定と異なります";
        }
        update(data.state, `${stampOutcomes.rejected}（${reason || "理由を判別できません"}）`, false, null, data.error);
        return "done";
      }
      if (data.state === "unknown") {
        expired("結果不明。再送しないでください。");
        return "done";
      }
      return data.state === "queued" ? "queued" : "failed";
    } catch {return "failed";}
  };
  pollUntil(async attempt => {
    if (attempt > 5) {
      expired("結果不明。自動確認を終了しました。再送しないでください。");
      return true;
    }
    return await read() === "done";
  });
}


const stampBatchStates = {confirmed: "送信確認済み", rejected: "拒否", unknown: "結果不明", queued: "未送信"};
function stampBatchTargetLine(entry) {
  const item = entry.item || entry, post = entry.post;
  if (post) {
    const text = (post.body_text || "").split(/\s+/).filter(Boolean).join(" ").slice(0, 120) || "本文を取得できません";
    return `${todayPatient(item)}　${postTime(post.posted_at_ts)}　投稿 #${item.message_id}　${text}`;
  }
  return `${todayPatient(item)}　検出 ${postTime(item.first_seen_at)}　投稿 #${item.message_id}`;
}

async function readStampBatchPosts(targets) {
  const groups = new Map();
  for (const item of targets) {
    const key = item.project_id;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(item);
  }
  const pages = await Promise.all([...groups.entries()].map(async ([project, items]) => {
    const data = await api("evidence", {project, messages: items.map(item => item.message_id).join(",")});
    if (data?.project_id !== project || !Array.isArray(data?.items)) throw new Error("item_not_found");
    return data.items;
  }));
  const posts = new Map();
  for (const row of pages.flat()) {
    if (row && row.message_id) posts.set(`${row.project_id}:${row.message_id}`, row);
  }
  return targets.map(item => {
    const post = posts.get(`${item.project_id}:${item.message_id}`);
    if (!post || post.project_id !== item.project_id || post.body_state !== "full" || post.body_complete === false
        || typeof post.body_text !== "string" || !Number.isFinite(post.posted_at_ts)) throw new Error("item_not_found");
    return {...item, post};
  });
}

async function reviewStampBatch(targets) {
  const list = el("ol", null, "stamp-batch-targets", targets.map(entry => {
    const item = entry.item || entry;
    return el("li", null, "", el("span", stampBatchTargetLine(entry)),
      el("span", item.reason, "hc-quiet stamp-batch-reason"));
  }));
  return reviewAction({title: "了解スタンプをまとめて送りますか",
    fields: [["対象", `${targets.length}件（1回20件まで）`]],
    description: "患者確認の記録の代わりにはなりません。一覧の投稿にMCSの「了解」スタンプを、1分に10件までの間隔で送ります。送れなかった投稿は自動で送り直しません。",
    controls: [list], reason: {label: "理由（必須・記録に残ります）", limit: 200},
    accept: `${targets.length}件に了解を送る`});
}

function stampBatchCounts(entries) {
  const counts = {confirmed: 0, rejected: 0, unknown: 0, queued: 0};
  for (const entry of entries) if (Object.hasOwn(counts, entry.state)) counts[entry.state] += 1;
  return counts;
}

function stampBatchSummary(entries) {
  const counts = stampBatchCounts(entries);
  return [`送信確認済み ${counts.confirmed}件`, `未送信 ${counts.queued}件`,
    `結果不明 ${counts.unknown}件`, `拒否 ${counts.rejected}件`].join("　");
}

async function stopStampBatch(commandId, button, note) {
  if (button.disabled) return;
  const reason = await reviewAction({title: "了解スタンプの送信を止めますか",
    fields: [["対象", "まだ送信されていない投稿"]],
    description: "送信済み・結果不明の投稿は元に戻せません。結果不明の投稿は自動で送り直されません。",
    reason: {label: "停止の理由（必須・記録に残ります）", limit: 200}, accept: "送信を止める"});
  if (!reason || !button.isConnected) return;
  button.disabled = true;
  note.textContent = "停止を受理しています…";
  const answer = await csrfPost("api/hc/stamp-batch-cancel", {batch_command_id: commandId, reason}, hc.csrf);
  if (!button.isConnected) return;
  if (answer.ok) {
    note.textContent = "停止を受理しました。未送信の投稿を止めています。";
    return;
  }
  if (answer.unknown) {
    note.textContent = "停止の受付結果が不明です。停止操作は自動で送り直しません。";
    return;
  }
  note.textContent = `停止を受理できませんでした。${stampProblem(answer.data.error) || "画面を更新して確認してください。"}`;
  button.disabled = false;
}

function renderStampBatchResult(box, entries, targets, activeStop) {
  const byMessage = new Map(targets.map(entry => [entry.message_id, entry]));
  const summary = el("p", entries.length ? stampBatchSummary(entries) : "送信の受理を確認しています…",
    "hc-quiet stamp-batch-summary", {role: "status"});
  const note = el("span", null, "stamp-batch-stop-note");
  const controls = el("div", null, "stamp-batch-controls");
  if (activeStop) {
    const stop = el("button", "送信を止める", "button stamp-batch-stop", {type: "button"});
    stop.onclick = () => stopStampBatch(activeStop.commandId, stop, note);
    controls.append(stop, note);
  }
  const rows = entries.map(entry => {
    const target = byMessage.get(entry.message_id);
    const label = target ? stampBatchTargetLine(target) : `投稿 #${entry.message_id}`;
    const problem = entry.state === "rejected" && stampProblem(entry.error) ? `（${stampProblem(entry.error)}）` : "";
    return el("li", `${label}　${stampBatchStates[entry.state] || "結果不明"}${problem}`);
  });
  const detail = el("details", null, "stamp-batch-results",
    el("summary", "投稿ごとの送信結果"), el("ol", null, "", rows));
  box.replaceChildren(summary, controls, detail);
}

function pollStampBatchStatus(commandId, box, targets, user) {
  const read = async () => {
    if (hc.user !== user || !hc.resident || closingSession || !box.isConnected) return "done";
    try {
      const data = await api("hc/stamp-batch-status", {id: commandId});
      const entries = Array.isArray(data.entries) ? data.entries : [];
      const terminal = entries.length > 0 && entries.every(entry => ["confirmed", "rejected", "unknown"].includes(entry.state));
      const batchRefused = !entries.length && data.state === "rejected";
      renderStampBatchResult(box, entries, targets, terminal || batchRefused ? null : {commandId});
      if (batchRefused) {
        box.prepend(el("p", `まとめて送信は拒否されました。${stampProblem(data.error) || "対象を確認してください。"}`, "state-note"));
        return "done";
      }
      return terminal ? "done" : "queued";
    } catch {
      return "failed";
    }
  };
  pollUntil(async attempt => {
    if (attempt > 120) {
      if (box.isConnected) box.prepend(el("p", "送信結果の自動確認を終了しました。再送せず、画面を更新して結果を確認してください。", "state-note"));
      return true;
    }
    const state = await read();
    if (state === "failed" && box.isConnected) {
      renderStampBatchResult(box, [], targets, {commandId});
      box.prepend(el("p", "送信結果を取得できません。再送せず、しばらくしてから確認してください。", "state-note"));
      return true;
    }
    return state === "done";
  });
}

async function submitStampBatch(targets, button, box) {
  if (button.disabled || !targets.length) return false;
  const user = hc.user;
  let queued = false;
  button.disabled = true;
  try {
    if (hc.stamps !== true) {
      box.textContent = stampRestriction()?.message || "スタンプを送信できません。";
      return false;
    }
    if (!state.generation) {
      box.textContent = "最新の表示を読み込んでから操作してください。";
      return false;
    }
    box.textContent = "対象の投稿を確認しています…";
    const posts = await readStampBatchPosts(targets);
    if (!box.isConnected || hc.user !== user) return false;
    const reason = await reviewStampBatch(posts);
    if (!reason || hc.user !== user || !button.isConnected) {
      if (!reason && box.isConnected) box.textContent = "";
      return false;
    }
    box.textContent = "まとめて送信を受理しています…";
    const body = {items: targets.map(item => ({project_id: item.project_id, message_id: item.message_id})),
      reason, generation_id: state.generation};
    const answer = await csrfPost("api/hc/stamp-batch", body, hc.csrf);
    if (!box.isConnected || hc.user !== user) return false;
    const commandId = answer.data.command_id;
    const checkable = typeof commandId === "string" && /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(commandId);
    if (answer.unknown && checkable) {
      box.textContent = "受付結果を確認しています。再送しないでください。";
      queued = true;
      pollStampBatchStatus(commandId, box, posts, user);
      return true;
    }
    if (!answer.ok || !checkable) {
      box.textContent = `まとめて送信できませんでした。${stampProblem(answer.data.error) || "対象と送信設定を確認してください。"}`;
      return false;
    }
    queued = true;
    renderStampBatchResult(box, [], posts, {commandId});
    pollStampBatchStatus(commandId, box, posts, user);
    return true;
  } catch (error) {
    box.textContent = `まとめて送信できませんでした。${error?.message || "通信状態を確認してください。"}`;
    return false;
  } finally {
    button.disabled = queued;
  }
}

// Servers started before api/session carried the vocabulary use this copy; the source is
// mcs/views/local_chat_vocabulary.py REQUEST_STATUSES.
const requestStatusFallback = {open: "受け入れ待ち", in_progress: "対応中", done: "完了", cancelled: "取り消し"};
function requestStatuses() {
  return hc.vocabulary?.request_statuses || requestStatusFallback;
}
function requestStatusLabel(status) {
  return requestStatuses()[status] || "状態不明";
}
const requestOutcomes = {
  applied: "適用されました",
  rejected: "拒否されました",
  not_processed: "受理（処理待ち）",
  result_unavailable: "結果を確認できません",
  unknown: "結果不明",
  queued: "受理（送信待ち）",
};
const requestErrors = {
  screen_changed: screenChanged,
  no_changes: "変更がありません。", loop_match_required: "Loop候補と元の投稿の一致を確認してください。",
  bad_title: "件名を1,000文字以内で入力してください。",
  bad_assignee: "担当を120文字以内で入力してください。",
  bad_due_date: "期限の日付を確かめてください。",
  request_changed: "他の人が先に更新しています。一覧を開き直してください。",
  reason_required: "理由は必須です。", bad_reason: "理由を正しく入力してください。",
  revision_conflict: "他の人が先に更新しています。一覧を開き直してください。",
  source_changed: "起点の投稿が変わっています。内容を確かめてからやり直してください。",
  snapshot_changed: "状態が変わっています。一覧を開き直してください。",
  source_incomplete: "起点の投稿の本文がそろっていないため作成できません。",
  loop_candidate_stale: "確認した候補が変わっています。やり直してください。",
  access_log_unavailable: "操作を記録できないため送信できません。",
  batch_forbidden_kind: "個別に確認が必要な投稿が含まれています。1件ずつ投稿を開いてください。",
  item_not_batchable: "一括で確認できない項目があります。今日の一覧を更新してください。",
  command_too_large: "一度に記録できる量を超えました。画面を更新して、少ない件数に分けて確認してください。",
  item_not_found: "対象の項目が変わった可能性があります。今日の一覧を更新してください。",
  message_not_found: "対象の投稿を読み取れません。投稿を開き直してください。",
  signal_changed: "対象のシグナルが更新されました。内容を確認し直してください。",
  notification_mismatch: "通知の内容が変わっています。通知を開き直してください。",
  loop_not_current: "候補が変わりました。一覧を更新してください。",
  bad_channel: "対応手段を選んでください。",
  bad_preview: "確認内容を取得できませんでした。画面を更新してやり直してください。",
  closing_unavailable: "締めの記録を取得できません。時間をおいて履歴を確認してください。",
  closing_input_changed: "対象の記録が更新されました。もう一度集計内容を確認してください。",
  enqueue_failed: "コマンドを登録できませんでした。",
  bad_request: "入力を確かめてください。",
  command_id_conflict: "同じ操作番号が別の内容で使われています。",
  connection_lost: "サーバーに接続できませんでした。",
  error_403: "依頼の操作は今は使えません。職員としてログインしているか、依頼の受付の準備ができているかを確かめてください。",
};
const requestErrorText = error => requestErrors[error.message] || "送信できませんでした。入力と状態を確かめてください。";
Object.assign(requestErrors, {
  nothing_to_release: "現在、再確認できる解析保留はありません。",
  patient_paused: "解析を一時停止しています。運用設定を確認してください。",
  input_unverified: "原文や部屋の対応を確認できません。画面を更新してから、もう一度確認してください。",
  patient_context_disabled: "背景情報の作成は無効です。運用設定を確認してください。",
  patient_out_of_scope: "この部屋の解析は再確認できません。患者と閲覧範囲を確認してください。",
  generation_active: "背景情報を作成中です。完了を待ってください。",
  quality_claim_active: "解析結果を照合中です。完了を待ってください。",
  preview_changed: "対象が変わりました。画面を更新して、保留を確認してください。",
  bad_notify_level: "通知レベルを選び直してください。",
  bad_review_after_days: "再確認までの日数を1から365の間で入力してください。",
  project_not_found: "患者を確認できませんでした。一覧を開き直してください。",
  notify_level_changed: "一覧に表示した通知レベルが最新ではない部屋があるため、今回は変更していません。すでに変更済みの場合もあります。次にMCSの情報を取得したあとで、一覧を更新してください。",
  bad_project_ids: "対象の部屋を選び直してください。",
});

// Per-patient MCS notification level. The setting itself is decided by a person through preview and confirm;
// the browser never learns the current level (no read model exposes it) and says so instead of guessing.
const notifyImmediateNotice = "緊急または未判定の投稿、自事業所宛ての依頼、宛先が不明な依頼は、どのレベルでもすぐに通知します。";
const notifyLevelChoices = {all: "すべてすぐに通知", reduced: "控えめにする", digest_only: "まとめのみにする"};
function notifyLevelLabel(level) {
  return notifyLevelChoices[level] || "指定なし";
}
async function checkNotifyLevelReceipt(run, outcome, live) {
  const check = el("button", "処理結果を確認", "button", {type: "button"});
  const status = el("span", outcome.textContent);
  outcome.replaceChildren(status, " ", check);
  return new Promise(resolve => {
    check.onclick = async () => {
      if (check.disabled || !live()) return;
      check.disabled = true;
      const result = await run.read();
      if (!live()) {resolve(null); return;}
      if (result.outcome === "applied" || result.outcome === "rejected") {check.remove(); resolve(result); return;}
      status.textContent = `${requestOutcomes[result.outcome] || requestOutcomes.unknown}。時間をおいてもう一度確認してください。`;
      check.disabled = false;
    };
    check.focus();
  });
}
function notifyLevelForm(project, current) {
  const form = el("form", null, "notify-level-form");
  form.autocomplete = "off";
  const level = el("select");
  for (const [key, label] of Object.entries(notifyLevelChoices)) level.append(new Option(label, key));
  level.setAttribute("aria-label", "通知レベル");
  const days = el("input");
  days.type = "number"; days.min = "1"; days.max = "365"; days.step = "1"; days.value = "30";
  days.inputMode = "numeric";
  days.setAttribute("aria-label", "再確認までの日数");
  const daysField = reviewField("再確認までの日数（1〜365）", days);
  const syncDays = () => {daysField.hidden = level.value === "all";};
  level.addEventListener("change", syncDays);
  level.dataset.draftChange = "true";
  syncDays();
  const reason = el("textarea");
  reason.required = true; reason.rows = 2; reason.maxLength = 2000;
  reason.oninput = () => reason.setCustomValidity(reason.value.trim() ? "" : "空白以外の文字を入力してください。");
  const note = el("p", notifyImmediateNotice + "まとめ通知が有効な場合、「控えめにする」「まとめのみにする」では、それ以外の投稿をまとめます。再確認までの日数を過ぎると、見直しの確認が今日の一覧に出ます。現在のレベルはこの画面では確認できません。変更は理由と操作者が記録に残ります。", "hc-note");
  const submit = el("button", "内容を確認", "button button-primary", {type: "submit"});
  const outcome = el("p", null, "request-outcome", {role: "status"});
  form.append(reviewField("通知レベル", level), daysField, reviewField("理由（必須・記録に残ります）", reason), note, submit, outcome);
  const resetDraft = guardForm(form, "通知レベルの設定");
  bindEditorDraft(form, ["notifyLevelEdit", project]);
  const live = () => current() && form.isConnected && inCurrentChannel(project);
  const inputs = [level, days, reason];
  const lock = locked => {for (const input of inputs) input.disabled = locked;};
  form.onsubmit = async event => {
    event.preventDefault();
    if (submit.disabled || !live()) return;
    const daysValue = level.value === "all" ? null : Number(days.value);
    if (daysValue !== null && (!Number.isInteger(daysValue) || daysValue < 1 || daysValue > 365)) {
      days.focus();
      outcome.textContent = requestErrors.bad_review_after_days;
      return;
    }
    const body = {project_id: project, level: level.value, reason: reason.value.trim()};
    if (daysValue !== null) body.review_after_days = daysValue;
    submit.disabled = true;
    lock(true);
    outcome.textContent = "確認内容を作っています…";
    let run;
    try {
      run = await runOpsCommand("notify-level", body, async preview => {
        if (!live()) return false;
        const fields = [["患者", patientIdentity(project)], ["通知レベル", notifyLevelLabel(preview.payload?.level)]];
        if (preview.payload?.level !== "all") fields.push(["再確認", `約${preview.payload?.review_after_days ?? 30}日後`]);
        fields.push(["理由", preview.payload?.reason || body.reason]);
        const ok = await reviewAction({
          title: "通知レベルを変更しますか", fields,
          description: notifyImmediateNotice + "理由と操作者が記録に残り、外部への送信やMCSへの直接投稿はありません。",
          accept: "通知レベルを変更",
        });
        if (live()) submit.focus({preventScroll: true});
        return ok && live();
      });
    } catch (error) {
      if (!live()) return;
      lock(false);
      submit.disabled = false;
      outcome.textContent = requestErrorText(error);
      submit.focus({preventScroll: true});
      return;
    }
    if (!run) {
      if (!live()) return;
      lock(false);
      submit.disabled = false;
      outcome.textContent = "送信していません。内容を修正できます。";
      return;
    }
    outcome.textContent = run.uncertain ? "通信が途切れたため記録を照会しています…" : "受理されました。記録の反映を確認しています…";
    let result = await run.receipt;
    if (!live()) return;
    if (!result || (result.outcome !== "applied" && result.outcome !== "rejected")) {
      outcome.textContent = "記録の結果を確認できません。再送せずに処理結果を確認してください。";
      result = await checkNotifyLevelReceipt(run, outcome, live);
    }
    if (!result || !live()) return;
    if (result.outcome === "rejected") {
      lock(false);
      submit.disabled = false;
      outcome.textContent = `拒否されました（${requestErrors[result.error] || "理由を判別できません"}）。`;
      return;
    }
    resetDraft();
    lock(false);
    submit.disabled = false;
    outcome.textContent = "変更しました。通知への反映は収集処理のタイミングに従います。";
    outcome.dataset.state = "applied";
    navBadgesStale();
  };
  return form;
}
function notifyLevelControl(project, current) {
  const box = el("div", null, "notify-level");
  const toggle = el("button", "通知レベルの設定", "text-button", {type: "button"});
  toggle.setAttribute("aria-expanded", "false");
  const holder = el("div");
  holder.hidden = true;
  toggle.onclick = () => {
    holder.hidden = !holder.hidden;
    toggle.setAttribute("aria-expanded", String(!holder.hidden));
    if (!holder.hidden && !holder.firstChild) holder.append(notifyLevelForm(project, current));
  };
  box.append(toggle, holder);
  return box;
}

// A recheck targets one room, even when the chart shows two. Reading the chart never requests one.
function contextRecheckControls(channel, current) {
  if (!officeAdminOpsAvailable() || !visibleChannel(channel) || state.openPatient?.is_group) return [];
  const scope = careScopeGuard(), generation = state.generation, ids = channelIds(channel);
  return ids.map(project => {
    const label = "背景情報の解析保留を確認" + (ids.length > 1 ? "（MCS ID " + project + "）" : "");
    const button = el("button", label, "text-button", {type: "button"});
    const outcome = el("p", null, "request-outcome", {role: "status"});
    const live = () => button.isConnected && current() && scope() && officeAdminOpsAvailable() &&
      sameChannel(channel, currentChannel()) && visibleChannel(channel);
    const fresh = () => generation && generation === state.generation && !pendingSnapshotGeneration;
    button.onclick = async () => {
      if (button.disabled || !live()) return;
      if (!fresh()) {outcome.textContent = "画面を更新してから、確認してください。"; return;}
      button.disabled = true;
      outcome.textContent = "保留の対象を確認しています…";
      let run;
      try {
        run = await runOpsCommand("context-recheck", {project_id: project, generation_id: generation}, async preview => {
          if (!live() || !fresh()) return false;
          const {payload, released, rows, other_patients, unreadable_rows} = preview;
          if (payload.cmd !== "ops.patient_context_recheck" || payload.project_id !== project ||
              preview.generation_id !== generation || other_patients !== 0 || !Number.isSafeInteger(rows) || rows < 1 ||
              !Number.isSafeInteger(unreadable_rows) || unreadable_rows < 0) throw new Error("bad_preview");
          const counts = ["scan", "progress"].map(part => ["held", "failed", "quality_held"].map(key => released?.[part]?.[key]));
          if (!counts.flat().every(n => Number.isSafeInteger(n) && n >= 0) ||
              counts.flat().reduce((a, b) => a + b, 0) !== rows) throw new Error("bad_preview");
          const [scan, summary] = counts.map(list => list.reduce((a, b) => a + b, 0));
          const fields = [["患者", patientIdentity(project)], ["対象", "原資料 " + scan + "件、まとめ " + summary + "件"]];
          if (unreadable_rows) fields.push(["読み取れず対象外", unreadable_rows + "件"]);
          const ok = await reviewAction({
            title: "解析の再確認を依頼しますか", fields, owner: button,
            description: "この部屋だけ保留を解除します。作成済みの記録は残ります。次の解析は現在の設定と利用上限に従います。",
            accept: "再確認を依頼",
          });
          return ok && live() && fresh();
        });
      } catch (error) {
        if (!live()) return;
        outcome.textContent = requestErrors[error.message] || "保留を確認できません。画面を更新してください。";
        button.disabled = false;
        button.focus({preventScroll: true});
        return;
      }
      if (!live()) return;
      if (!run) {
        outcome.textContent = fresh() ? "依頼していません。" : requestErrors.snapshot_changed;
        button.disabled = false;
        button.focus({preventScroll: true});
        return;
      }
      outcome.textContent = "受付結果を確認しています…";
      let result = await run.receipt;
      if (!live()) return;
      if (!["applied", "rejected"].includes(result?.outcome)) {
        outcome.textContent = "結果が分かりません。再送せず、処理結果を確認してください。";
        result = await checkNotifyLevelReceipt(run, outcome, live);
      }
      if (!live() || !result) return;
      outcome.textContent = result.outcome === "applied" ? "保留を解除しました。解析の完了は「患者の状態」で確認してください。" :
        (requestErrors[result.error] || "保留を解除できませんでした。画面を更新してください。");
      outcome.tabIndex = -1;
      outcome.focus({preventScroll: true});
    };
    return el("div", null, "context-recheck", button, outcome);
  });
}

function opsAvailable() {
  return typeof hc !== "undefined" && hc.resident && !hc.readOnly && hc.user;
}

// csrfPost decides what is definite; an `unknown` answer is thrown with `unknown` set.
async function opsPost(route, body) {
  const {ok, unknown, status, data} = await csrfPost(route, body, hc.csrf);
  if (unknown) throw Object.assign(new Error("connection_lost"), {unknown: true});
  if (!ok) throw new Error(data.error || `error_${status}`);
  return data;
}

function requestCreateButton(row) {
  if (!opsAvailable() || row.body_state !== "full" || !inCurrentChannel(row.project_id)) return null;
  const button = el("button", "依頼を作成", "text-button request-create");
  button.type = "button";
  button.setAttribute("aria-label", `依頼を作成（${row.parent_id ? "返信" : "投稿"} ${row.message_id}）`);
  button.onclick = async () => {
    if (!inCurrentChannel(row.project_id) || !opsAvailable() || button.disabled) return;
    closeDetail();
    // The deck has no active patient. The request form and its return link need the owning channel.
    if (hc.mode === "chats") {
      const user = hc.user;
      button.disabled = true;
      try {
        const opening = openLinkedPatient(row.project_id), turn = state.patientRequest;
        await opening;
        if (turn !== state.patientRequest || user !== hc.user) return;
        if (hc.mode !== "patients" || !channelIds(currentChannel()).includes(row.project_id)) {
          fail(new Error("元の投稿の部屋を確認できなかったため、依頼の作成を中止しました。"));
          return;
        }
      } catch (error) {fail(error); return;}
      finally {button.disabled = false;}
    }
    return leaveRequestPage(() => requestFormPanel({mode: "create", project: row.project_id, sourceMessageId: row.message_id,
      sourceHash: row.source_hash}));
  };
  return button;
}

function requestSummaryRow(item, identity) {
  const row = el("article", null, "request-row");
  const head = el("div", null, "request-head");
  head.append(el("strong", item.title), chip(requestStatusLabel(item.status), item.status === "open" ? "warn" : "muted"));
  row.append(head);
  const meta = [];
  if (item.assignee) meta.push(`担当 ${item.assignee}`);
  if (item.due_date) meta.push(`期限 ${item.due_date}`);
  meta.push(`更新 ${postTime(item.updated_at)}`);
  row.append(el("div", null, "request-meta", identity, meta.map(value => el("span", value))));
  if (item.source_state === "stale") row.append(chip("起点の投稿は変更されています", "warn"));
  if (item.source_state === "source_missing") row.append(chip("元の投稿を確認できないため編集できません", "warn"));
  return row;
}

function requestRow(project, item) {
  const row = requestSummaryRow(item, channelIds(currentChannel()).length === 2 ? patientIdentity(project) : null);
  if (item.source_state === "source_missing") return row;
  const edit = el("button", "編集", "button request-edit");
  edit.setAttribute("aria-label", `編集（${item.title}）`);
  edit.type = "button";
  // The form replaces the list: a draft in the notify-level control must not vanish silently.
  edit.onclick = () => leaveRequestPage(() => requestFormPanel({mode: "edit", project, item}));
  row.append(edit);
  return row;
}

// In-room actions replace this section without changing the patient or the screen.
// Never open a discard dialog just because the reader typed a search term.
function leaveRequestPage(proceed, {live = false} = {}) {
  const page = $("panel-view").querySelector(".request-page");
  if (!hasEditors(page)) return proceed();
  if (live) return;
  livePostSearch.cancel();
  return leaveEditors(page, proceed).catch(fail);
}

function requestPage(title, ...nodes) {
  livePostSearch.cancel();
  state.panel = requestsTab;
  viewTabs();
  const heading = el("h2", title);
  heading.tabIndex = -1;
  hc.page = el("section", null, "request-page", heading, ...nodes);
  shell.main(hc.page);
  if (!document.body.classList.contains("list-open")) {
    heading.focus({preventScroll: true});
    heading.scrollIntoView({block: "start"});
  }
}

async function openRequestsPanel(project, status = "open", focusTab = false, target = null) {
  if (!opsAvailable() || project !== state.project) return;
  const channel = currentChannel();
  const visible = () => !target || (target.current() && sameChannel(channel, currentChannel()) &&
    channelIds(channel).includes(target.project) && scopeAllowsProject(target.project));
  if (!visible()) return;
  const loading = el("p", "依頼を読み込んでいます…", "context-empty");
  loading.setAttribute("role", "status");
  shell.main(loading);
  const user = hc.user;
  let turn = state.mainRequest;
  const current = () => turn === state.mainRequest && state.project === project &&
    !closingSession && opsAvailable() && hc.user === user && visible();
  const page = async cursor => {
    // A selected request can be older than the first page or have changed status since search.
    const result = await api("requests", target ? {project, request_id: target.id} : {project, status, cursor});
    if ((result.project_id != null && !sameChannel(channel, result)) ||
        result.items?.some(row => row.project_id != null && !channelIds(channel).includes(row.project_id))) {
      throw new Error("患者と依頼の対応を確認できませんでした。");
    }
    return result;
  };
  let data;
  try {data = await page(null);} catch (error) {
    if (current()) requestPage(target ? "検索したMCSの依頼" : "依頼一覧",
      readProblem("依頼を読み込めませんでした。", error, () => openRequestsPanel(project, status, focusTab, target)));
    return;
  }
  if (!current()) return;
  if (target) {
    const item = data.items?.length === 1 && !data.next_cursor ? data.items[0] : null;
    const found = sameChannel(channel, data) && item?.project_id === target.project &&
      item.request_id === target.id && Object.hasOwn(requestStatuses(), item.status);
    const detail = found ? requestRow(target.project, item) :
      el("p", "選んだ依頼をこの患者の記録で確認できませんでした。", "state-note", {role: "status"});
    detail.tabIndex = -1;
    if (found && item.status !== status) detail.prepend(el("span", "検索後に状態が変わりました", "state-note"));
    const filter = found ? item.status : Object.hasOwn(requestStatuses(), status) ? status : "open";
    const actions = el("div", null, "hc-inline");
    const back = target.back(detail);
    if (back) actions.append(back);
    actions.append(el("button", "「" + requestStatusLabel(filter) + "」の依頼一覧", "text-button",
      {type: "button", onclick: () => openRequestsPanel(project, filter, true)}));
    requestPage("検索したMCSの依頼", detail, actions);
    return;
  }
  // The status tabs redraw the whole panel: an unsent notify-level or filter input must not vanish silently.
  const strip = tabs(Object.entries(requestStatuses()), status,
    key => leaveRequestPage(() => openRequestsPanel(project, key, true)), {label: "依頼の状態"});
  const list = el("div", null, "requests-list"), feedback = el("div");
  const items = data.items || [];
  if (!items.length) list.append(el("p", "この状態の依頼はありません。", "context-empty"));
  list.append(...items.map(item => requestRow(item.project_id ?? project, item)));
  const more = el("button", "さらに表示", "load-more");
  more.setAttribute("aria-label", "依頼をさらに表示");
  let cursor = data.next_cursor;
  requestPage("依頼一覧", strip, notifyLevelControl(project, current), ...contextRecheckControls(channel, current), list, feedback, ...(cursor ? [more] : []));
  // The list replaces the loading screen. Bind its notification form to the newly displayed page.
  turn = state.mainRequest;
  if (focusTab) strip.querySelector('[aria-selected="true"]')?.focus({preventScroll: true});
  if (!cursor) return;
  listContinuation({more, feedback}, () => page(cursor), next => {
    const added = (next.items || []).map(item => requestRow(item.project_id ?? project, item));
    list.append(...added);
    cursor = next.next_cursor;
    if (!cursor) more.remove();
    if (added.length) return added[0];
    if (cursor) return more;
    return listEnd(feedback, "表示できる依頼はここまでです。");
  }, "続きの依頼を読み込めませんでした。");
}

// What the extraction quoted for a Loop candidate, shown beside the request it would become.
function loopEvidenceSection(evidence) {
  const entries = (evidence || []).filter(item => item && typeof item.text === "string" && item.text.trim());
  if (!entries.length) return null;
  const box = el("section", null, "request-loop-evidence");
  box.append(el("h3", "Loop候補の根拠"));
  for (const item of entries) {
    if (item.source) box.append(el("p", item.source, "panel-head"));
    box.append(el("blockquote", item.text.trim()));
  }
  return box;
}
function requestSourcePost(row) {
  const article = el("article", null, "post request-source-post");
  const content = el("div", null, "post-content"), heading = el("div", null, "post-heading");
  const name = row.sender_name || `投稿者${acquisitionLabel("not_fetched")}`;
  heading.append(el("span", row.sender_self ? `${name}（自分）` : name, "sender"));
  if (row.profession || row.organization) heading.append(el("span", [row.profession, row.organization].filter(Boolean).join(" · "), "post-role"));
  heading.append(el("time", postTime(row.posted_at_ts), "timestamp"));
  content.append(heading, postBody(row));
  article.append(content);
  return article;
}
// The source post inside the form, so the match can be confirmed without leaving an unsent request.
function requestSourceDetails(project, messageId) {
  if (!messageId) return null;
  const box = el("details", null, "request-source"), body = el("div");
  box.append(el("summary", "元の投稿を確認"), body);
  let loading = false, loaded = false;
  box.addEventListener("toggle", async () => {
    if (!box.open || loading || loaded) return;
    loading = true;
    body.replaceChildren(el("p", "投稿を読込中…", "empty"));
    try {
      const source = await readEvidence(project, messageId);
      if (!box.isConnected) return;
      body.replaceChildren(requestSourcePost(source));
      loaded = true;
    } catch {
      if (box.isConnected) body.replaceChildren(el("p", "元の投稿を読み込めませんでした。閉じて開き直すと再読込できます。", "state-note"));
    } finally {loading = false;}
  });
  return box;
}
function requestFormPanel({mode, project, sourceMessageId = null, sourceHash = null, item = null, loop = null, evidence = null}) {
  if (!opsAvailable() || !inCurrentChannel(project)) return;
  const form = el("form", null, "request-form");
  form.autocomplete = "off";
  const title = el("textarea");
  title.required = true; title.maxLength = 1000; title.rows = 2;
  title.defaultValue = title.value = item ? item.title : (loop?.description || "");
  const assignee = el("input");
  assignee.maxLength = 120;
  assignee.defaultValue = assignee.value = item?.assignee || "";
  const due = el("input");
  due.type = "date";
  due.defaultValue = due.value = item?.due_date || "";
  const reason = el("textarea");
  reason.required = true; reason.rows = 3; reason.maxLength = 2000;
  const status = el("select");
  for (const [key, label] of Object.entries(requestStatuses())) status.append(new Option(label, key));
  if (item) {
    status.value = item.status;
    for (const option of status.options) option.defaultSelected = option.value === item.status;
  }
  const labeled = (label, input) => {
    const box = el("label", null, "request-field");
    box.append(el("span", label), input);
    return box;
  };
  const fields = el("div", null, "request-options", labeled("担当", assignee), labeled("期限", due));
  if (mode === "edit") fields.append(labeled("状態", status));
  const source = sourceMessageId || item?.source_message_id;
  const target = el("div", null, "request-target");
  target.append(el("strong", patientIdentity(project)));
  if (source) {
    const show = openPostButton(source, {project_id: project});
    show.textContent = `起点の投稿 ${source} を開く`;
    target.append(show);
  }
  form.append(labeled("件名（必須）", title), fields, labeled("理由（必須・記録に残ります）", reason));
  let loopConfirmed = null;
  if (loop) {
    const evidenceSection = loopEvidenceSection(evidence), sourceDetails = requestSourceDetails(project, sourceMessageId);
    if (evidenceSection) form.append(evidenceSection);
    if (sourceDetails) form.append(sourceDetails);
    loopConfirmed = el("input");
    loopConfirmed.type = "checkbox"; loopConfirmed.required = true;
    const confirmation = el("label", null, "request-field request-loop-confirm");
    confirmation.append(loopConfirmed, el("span", "候補と元の投稿が同じ依頼であることを確認しました"));
    form.append(confirmation);
  }
  const submit = el("button", "内容を確認", "button button-primary");
  submit.type = "submit";
  const outcome = el("p", null, "request-outcome");
  outcome.setAttribute("role", "status");
  for (const field of [title, reason]) {
    field.oninput = () => field.setCustomValidity(field.value.trim() ? "" : "空白以外の文字を入力してください。");
  }
  const check = el("button", "処理結果を確認", "button");
  check.hidden = true; check.type = "button";
  form.append(submit, outcome, check);
  const resetDraft = guardForm(form, mode === "create" ? "依頼の作成" : "依頼の編集");
  bindEditorDraft(form, [mode === "create" ? "requestNew" : "requestEdit", project, source, sourceHash || item?.current_source_hash,
    item?.request_id, item?.revision, loop?.artifact_id]);
  // `unconfirmed` holds a confirmed payload whose answer was lost; only it may be sent again.
  const request = {mode, project, sourceMessageId, sourceHash, item, loop, loopConfirmed, title, assignee, due, reason, status, submit, check, outcome, unconfirmed: null, resetDraft};
  form.onsubmit = event => {
    event.preventDefault();
    return submitRequest(request);
  };
  const back = el("button", "依頼一覧へ戻る", "text-button");
  back.type = "button";
  const owner = state.project;
  back.onclick = () => leaveEditors(form, () => openRequestsPanel(owner, outcome.dataset.state === "applied" && item ? status.value : item?.status || "open"), {closing: true});
  requestPage(mode === "create" ? "依頼の作成" : "依頼の編集", target, form, back);
  const turn = state.mainRequest, user = hc.user;
  request.current = () => turn === state.mainRequest && owner === state.project && inCurrentChannel(project) &&
    hc.user === user && form.isConnected;
}

function requestBody({mode, project, sourceMessageId, item, loop, loopConfirmed, title, assignee, due, reason, status}) {
  if (mode === "create") {
    const body = {action: "create", project_id: project, source_message_id: sourceMessageId,
                  title: title.value.trim(), reason: reason.value};
    if (assignee.value) body.assignee = assignee.value;
    if (due.value) body.due_date = due.value;
    if (loop) {
      if (!loopConfirmed?.checked) throw new Error("loop_match_required");
      body.loop_artifact_id = loop.artifact_id;
      body.loop_match_confirmed = true;
    }
    return body;
  }
  const patch = {};
  if (title.value.trim() !== item.title) patch.title = title.value.trim();
  if ((assignee.value || "") !== (item.assignee || "")) patch.assignee = assignee.value || null;
  if ((due.value || "") !== (item.due_date || "")) patch.due_date = due.value || null;
  if (status.value !== item.status) patch.status = status.value;
  if (!Object.keys(patch).length) throw new Error("no_changes");
  return {action: "update", project_id: project, request_id: item.request_id, patch,
          expected_revision: item.revision, expected_source_hash: item.current_source_hash,
          reason: reason.value};
}

// Show all optional fields as they will be sent, including any removal of a due date or assignee.
function reviewRequest({mode, project, item}, payload) {
  const create = mode === "create";
  const fields = [["患者", patientIdentity(project)], ["起点の投稿", payload.source_message_id || item?.source_message_id],
    ["件名", create ? payload.title : item.title]];
  if (create) fields.push(["担当", payload.assignee || "未定"], ["期限", payload.due_date || "未設定"]);
  else {
    const patch = payload.patch || {};
    for (const [key, label] of [["title", "件名の変更"], ["assignee", "担当"], ["due_date", "期限"], ["status", "状態"]]) {
      if (!(key in patch)) continue;
      const show = value => key === "status" ? requestStatusLabel(value) : value || "なし";
      fields.push([label, `${show(item[key])} → ${show(patch[key])}`]);
    }
  }
  if (payload.loop_ref?.artifact_id) fields.push(["Loop候補", `#${payload.loop_ref.artifact_id}をこの依頼に採用`]);
  fields.push(["理由", payload.reason]);
  return reviewAction({title: create ? "依頼の作成内容" : "依頼の変更内容", fields,
    description: "理由と操作者が記録に残ります。", accept: create ? "依頼を作成" : "依頼を更新"});
}

function lockRequestForm(request, locked = true) {
  for (const input of [request.title, request.assignee, request.due, request.reason, request.status, request.loopConfirmed]) {
    if (input) input.disabled = locked;
  }
}

async function submitRequest(request) {
  const {submit, outcome, current, check} = request;
  if (submit.disabled || !current()) return;
  submit.disabled = true; check.hidden = true;
  outcome.textContent = "";
  const edit = message => {
    outcome.textContent = message;
    lockRequestForm(request, false);
    submit.disabled = false;
    submit.focus({preventScroll: true});
  };
  let sent = request.unconfirmed;
  if (!sent) {
    lockRequestForm(request);
    outcome.textContent = "送信内容を確認しています…";
    try {
      const body = requestBody(request);
      const {payload, payload_hash} = await opsPost("api/ops/request.preview", body);
      if (!current()) return;
      if (payload?.project_id !== body.project_id || payload.cmd !== `request.${body.action}` ||
          (body.action === "create" ? payload.source_message_id !== body.source_message_id : payload.request_id !== body.request_id)) {
        edit("確認対象が一致しません。一覧を開き直してください。");
        return;
      }
      // Compare with the post the reader started from. Only the server builds the command.
      if (request.sourceHash && request.sourceHash !== payload.source_hash) {
        edit(requestErrors.source_changed);
        return;
      }
      const approved = await reviewRequest(request, payload);
      if (!current()) return;
      if (!approved) {edit("送信していません。内容を修正できます。"); return;}
      sent = {payload, payload_hash};
    } catch (error) {
      // A preview changes nothing. Cancellation or failure leaves every field editable.
      if (current()) edit(requestErrorText(error));
      return;
    }
  }
  outcome.textContent = "送信結果を確認しています…";
  outcome.tabIndex = -1;
  outcome.focus();
  let receipt;
  try {
    receipt = (await opsPost("api/ops/request.confirm", sent)).receipt;
  } catch (error) {
    if (!error.unknown && !request.unconfirmed) {
      if (current()) edit(requestErrorText(error));
      return;
    }
    receipt = null;
    if (!error.unknown) {
      // The earlier send may already have created it: a refusal of the resend does not settle that, and the same
      // command id stays safe to send again.
      outcome.textContent = `${requestOutcomes.unknown}。再送は受け付けられませんでした（${requestErrorText(error)}）依頼一覧で確かめてください。`;
      submit.disabled = false; check.hidden = false;
      return;
    }
  }
  if (!receipt?.command_id) {
    // The command may be queued.  Its command id makes a resend of the same payload a replay, never a second request.
    request.unconfirmed = sent;
    lockRequestForm(request);
    submit.textContent = "同じ内容で再送";
    submit.disabled = false;
    outcome.textContent = "結果不明。すでに登録されている可能性があります。「処理結果を確認」で照合できます。再送する場合は同じ操作番号を使います。";
    offerReceiptCheck(request, {command_id: sent.payload.command_id, payload_hash: sent.payload_hash}, false);
    return;
  }
  lockRequestForm(request);
  request.unconfirmed = null;
  submit.textContent = "処理結果を確認中";
  const accepted = receipt.outcome === "queued";
  outcome.textContent = accepted ? `受理されました。${requestOutcomes.queued}` : `${requestOutcomes.unknown}。登録できたか確認しています。`;
  awaitOpsReceipt(receipt).then(result => showRequestReceipt(request, receipt, result, accepted));
}

async function readOpsReceipt({command_id, payload_hash}, onDenied = null) {
  try {return (await api("ops/receipt", {command_id, payload_hash})).receipt || {};}
  catch (error) {
    if (typeof onDenied === "function" && [401, 403].includes(error?.status)) onDenied();
    return {};
  }
}
// After an uncertain response, a receipt read is safe and leaves any replay bound to the same approval.
function offerReceiptCheck(request, receipt, accepted) {
  const {submit, check, outcome} = request;
  check.hidden = false;
  check.onclick = async () => {
    if (check.disabled || !request.current()) return;
    check.disabled = submit.disabled = true;
    outcome.textContent = "記録を照合しています…";
    const result = await readOpsReceipt(receipt);
    check.disabled = false;
    if (!request.current()) return;
    showRequestReceipt(request, receipt, result, accepted);
    if (!check.hidden && request.unconfirmed) submit.disabled = false;
  };
}
function showRequestReceipt(request, receipt, result, accepted) {
  if (!request.current()) return;
  const {submit, check, outcome} = request;
  if (result.outcome === "applied" || result.outcome === "rejected") {
    const applied = result.outcome === "applied";
    if (applied) request.resetDraft?.();
    outcome.textContent = applied ? "適用されました。一覧に反映されます。" :
      `拒否されました（${requestErrors[result.error] || "理由を判別できません"}）。`;
    outcome.dataset.state = result.outcome;
    if (applied) navBadgesStale();
    if (document.activeElement === check) {outcome.tabIndex = -1; outcome.focus();}
    submit.disabled = true; submit.hidden = true;
    check.hidden = true;
    return;
  }
  const last = accepted ? requestOutcomes[result.last || result.outcome] || requestOutcomes.unknown : requestOutcomes.unknown;
  if (!request.unconfirmed) submit.hidden = true;
  outcome.textContent = `${last}。再送せず、あとでもう一度処理結果を確認してください。`;
  offerReceiptCheck(request, receipt, accepted);
}

// Waits for an accepted command's receipt, for five minutes (see changes/archive/1.3.3/v133-local-request-ops.json).
// Resolves to {outcome: "applied" | "rejected" | "unknown", error, last}: `last` is the newest outcome the server reported.
function awaitOpsReceipt(receipt, read = readOpsReceipt) {
  return new Promise(resolve => pollUntil(async attempt => {
    const found = await read(receipt);
    if (found.outcome === "applied" || found.outcome === "rejected") {resolve({outcome: found.outcome, error: found.error, last: found.outcome}); return true;}
    if (attempt < 75) return false;
    resolve({outcome: "unknown", last: found.outcome});
    return true;
  }));
}

// A preview is safe to abandon. Once confirm starts, only the receipt can settle an ambiguous response.
async function runOpsCommand(kind, body, approve = null, lookup = readOpsReceipt) {
  const preview = await opsPost(`api/ops/${kind}.preview`, body);
  const {payload, payload_hash} = preview;
  if (!payload?.command_id || !payload_hash) throw new Error("bad_preview");
  if (kind === "round" && Object.keys(body).some(key => key !== "item_ids" && body[key] !== payload[key])) {
    throw new Error("snapshot_changed");
  }
  if (approve && !(await approve(preview))) return null;
  let answer;
  try {
    // A notification's dismissal or error report is confirmed against the notification it was built from.
    const bound = kind === "notification-retire" ? {notification_id: body.notification_id} :
      kind === "context-recheck" ? {generation_id: body.generation_id} : {};
    answer = await opsPost(`api/ops/${kind}.confirm`, {...bound, payload, payload_hash});
  } catch (error) {
    if (!error.unknown) throw error;
  }
  const uncertain = !answer?.receipt?.command_id || answer.receipt.payload_hash !== payload_hash
    || answer.receipt.command_id !== payload.command_id;
  if (uncertain) answer = {receipt: {command_id: payload.command_id, payload_hash}};
  const read = () => lookup(answer.receipt, preview);
  const receipt = uncertain ? read() : awaitOpsReceipt(answer.receipt, read);
  receipt.then(result => {if (result.outcome === "applied") navBadgesStale();});
  return {preview, answer, receipt, uncertain, read};
}
