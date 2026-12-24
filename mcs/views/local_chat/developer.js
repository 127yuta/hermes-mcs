"use strict";
const PROBLEMS = {
  developer_not_registered: "このTailscaleアカウントは開発者として登録されていません。ケアボードを動かしているMacで登録してください。",
  developer_unverified: "開発者の登録を確認できません。設定や職員の台帳が読めるようになってから、もう一度操作してください。",
  enrollment_invalid: "この登録コードは使えません。Macの端末で新しいコードを発行してください。",
  enrollment_expired: "登録コードの期限（30分）が過ぎました。Macの端末で新しいコードを発行してください。",
  enrollment_login_mismatch: "別のTailscaleアカウント用の登録コードです。接続中のアカウントを確認してください。",
  device_not_approved: "この端末は共用か、承認を取り消した端末です。ご自分の端末で開いてください。",
  agreed_with_required: "了承した方の名前を60文字以内で入力してください。",
  agreed_on_required: "了承した日を、今日までの90日以内で入力してください。",
  offer_changed: "表示した後に、版の情報が変わりました。画面の内容をもう一度確かめてください。",
  reservation_window_passed: "確認している間に、更新できる時刻が過ぎました。もう一度時刻を選んでください。",
  reservation_not_found: "取り消せる予約がありません。画面の状態を確かめてください。",
  update_already_started: "更新がすでに始まっているため、取り消せません。",
  update_already_reserved: "ほかの更新がすでに受け付けられています。",
  reserved: "ほかの更新がすでに受け付けられています。",
  update_in_progress: "ほかの更新か復旧が進行中です。終わってからやり直してください。",
  llm_operation_busy: "ローカルAIの比較・切替、または更新・導入が進行中です。終わってからやり直してください。",
  llm_recovery_required: "ローカルAIの比較が途中で止まっています。先に「LLM稼働状況」の画面で元のモデルに復旧してください。",
  llm_switch_incomplete: "ローカルAIの切替が途中で止まっています。先に「LLM稼働状況」の画面でQwenに戻してください。",
  llm_operation_unverifiable: "ローカルAIの操作が重なっていないか確認できません。Macで ~/.mcs-llm-switch の所有者を確認してください。",
  enqueue_failed: "受付に登録できませんでした。もう一度押してください。",
  access_log_unavailable: "操作の記録を残せないため、中止しました。Macの空き容量を確認してください。",
  update_disabled: "更新機能が止められています。",
  undo_reason_required: "元に戻す理由を200文字以内で入力してください。",
  undo_not_understood: "取り消せないものがあることを確かめて、チェックを付けてください。",
  undo_loss_not_understood: "更新後の記録が失われることを確かめて、チェックを付けてください。",
  undo_not_available: "元に戻せる更新がありません。画面の状態を確かめてください。",
  undo_needs_terminal: "この更新は画面からは戻せません。Macの端末で mcs update rollback を実行し、表示される内容を確かめてください。",
};
// 更新のボタンを出さない理由と、代わりにすること。
const BLOCKED = {
  commands_unavailable: ["この画面からは更新できません", "ケアボードが操作を受け付ける設定になっていません。Macの端末で mcs update を実行してください。"],
  state_unreadable: ["更新の記録を読み取れません", "記録を消さずに、Macの端末で mcs update status を実行してください。"],
  in_progress: ["ほかの更新か復旧が進行中です", "終わると、この画面の表示が変わります。長く続くときは、Macの端末で mcs update status を実行してください。"],
  update_off: ["更新の確認が止められています", "Macの端末で update.mode を notify にすると、新しい版を確認します。"],
  offer_current: ["使用中の版は最新です", ""],
  offer_none: ["新しい版の確認はまだ行われていません", "毎朝5時10分ごろに確認します。"],
  offer_broken: ["新しい版の確認結果を読み取れません", "次の朝の確認で作り直します。"],
  offer_stale: ["新しい版の確認が3日以上行われていません", "定期処理が動いているか確認してください。"],
  offer_moved: ["前回の確認の後に版が変わりました", "次の朝の確認までお待ちください。"],
  reinstall: ["この版は、Macの端末で更新してください", "導入プログラムも変わるため、画面からは更新できません。端末で mcs update を実行し、表示される手順に従ってください。"],
  blockers: ["更新の前に、直すことがあります", "Macの端末で mcs update を実行し、表示される手順に従ってください。"],
  insufficient_disk: ["Macの空き容量が足りません", "不要なファイルを片付けてから、この画面を開き直してください。"],
};
const RESULTS = {
  applied: tag => [`${tag} に更新しました`, "画面を読み直すと、新しい版の画面になります。"],
  already_applied: tag => [`${tag} はすでに使用中です`, ""],
  cancelled: tag => [`${tag} への更新を取り消しました`, "更新は行っていません。"],
  expired: tag => [`${tag} への更新を行えませんでした`, "時間内に始められなかったため、更新していません。必要なら、もう一度選んでください。"],
  superseded: tag => [`${tag} への更新は、後から受け付けた更新に置き換わりました`, ""],
  vetoed: tag => [`${tag} への更新は、後から受け付けたロールバックにより取り消されました`, ""],
  developer_not_registered: tag => [`${tag} への更新は行いませんでした`, "承認した方の開発者登録が解除されています。"],
  failed: tag => [`${tag} への更新を行えませんでした`, "Macの端末で mcs update status を実行し、状況を確認してください。"],
};
const UNDO_RESULTS = {
  rolled_back: tag => [`${tag} から元の版へ戻しました`, "画面を読み直すと、元の版の画面になります。"],
  cancelled: tag => [`${tag} を元に戻す操作を取り消しました`, "いまの版をそのまま使えます。"],
  expired: tag => [`${tag} を元に戻せませんでした`, "時間内に始められなかったため、いまの版のままです。必要なら、もう一度選んでください。"],
  rollback_failed: tag => [`${tag} を元に戻せませんでした`, "Macの端末で mcs update status を実行し、状況を確認してください。"],
};
// 画面から戻せない理由。
const UNDO_BLOCKED = {
  none: "この更新は、プログラムだけでは元に戻せません。",
  unverified: "元に戻せるかどうかを確認できませんでした。",
  recovery_tool_outdated: "Macの復旧ツールが今の版と違うため、画面からは元に戻せません。",
  rollback_audio_retained: "訪問の録音が残っています。前の版で期限後に音声を削除できるか、管理者に確認してください。",
  rollback_audio_unverified: "訪問の録音の保管状況を確認できません。管理者に確認してください。",
};
const ROLLBACK = {
  program: "プログラムだけを戻せます。",
  homecare: "在宅台帳も更新前のコピーに戻します。更新後に入力した記録は失われます。",
  none: "この版では台帳の形式が変わります。画面からは戻せません。",
  unverified: "戻せるかどうかを確認できませんでした。戻せないものとして判断してください。",
};
const RESTARTS = {gateway: "チャットの窓口", lineworks_adapter: "LINE WORKS の接続", local_chat: "ケアボード"};
let csrf = "", situation = null, draft = null, pending = null, timer = null, lost = false, leaving = null;
// turn: only the newest read may change the page. reread: the session was asked again after a bare 403.
let turn = 0, reread = false, sessionTurn = 0, changing = false;

const canUndo = undo => ["program", "homecare"].includes(undo?.reach);
// 患者名と内容は出さず、件数と期間だけを示す。
function lossText({events, since, until}) {
  return `更新後の操作 ${events}件${events ? `（${clock(since)}〜${clock(until)}）` : ""}`;
}

function problem(text) {
  $("problem").textContent = text;
  $("problem").hidden = !text;
  if (text) $("problem").focus();
}

async function call(path, body, notesRevision = null) {
  const started = sessionTurn;
  const options = {method: body ? "POST" : "GET", mode: "cors", redirect: "error", credentials: "same-origin",
    cache: "no-store", referrerPolicy: "no-referrer", signal: AbortSignal.timeout(30000)};
  if (body) {
    options.headers = {"Content-Type": "application/json", ...(csrf ? {"X-MCS-CSRF": csrf} : {})};
    options.body = JSON.stringify(body);
  } else if (notesRevision) options.headers = {"X-MCS-Release-Notes": notesRevision};
  const response = await fetch(path, options);
  const text = await response.text().catch(() => "");
  if (started !== sessionTurn) throw Error("session ended");
  let data;
  try {
    data = JSON.parse(text);
  } catch { /* an empty answer or a plain sentence */ }
  if (!response.ok) throw Object.assign(Error("refused"), {code: data?.error, status: response.status,
    staffLogin: /^(職員認証が必要です。|このTailscaleのアカウントは職員として登録されていません。)/.test(text)});
  if (!data || typeof data !== "object") throw Error("incomplete response");
  return data;
}

const explain = error => BLOCKED[error.code]?.filter(Boolean).join("。") || PROBLEMS[error.code] || "確認できませんでした。Tailscaleの接続を確かめて、画面を開き直してください。";

function clearWork() {
  clearTimeout(timer);
  turn += 1;
  sessionTurn += 1;
  csrf = "";
  $("work").hidden = true;
  situation = draft = pending = leaving = null;
  changing = false;
  updateControls();
  for (const id of ["situation", "release", "confirm-rows"]) $(id).replaceChildren();
  for (const id of ["version", "who", "undo-lead", "undo-loss-count"]) $(id).textContent = "";
  for (const id of ["agreed-with", "agreed-on", "undo-reason"]) $(id).value = "";
  for (const id of ["undo-understood", "undo-loss-understood"]) $(id).checked = false;
  $("plan").elements.start.value = "morning";
  $("undo").open = false;
  for (const id of ["plan", "undo", "confirm"]) $(id).hidden = true;
  problem("");
}

function closeIfRemoved(error) {
  if (error.status === 403 && error.code === "developer_not_registered") clearWork();
}

function show(session) {
  if (!session.signed_in) clearWork();
  else {
    clearTimeout(timer);
    turn += 1;
  }
  csrf = session.csrf || "";
  lost = false;
  $("notice").hidden = true;
  $("enroll").hidden = session.signed_in || session.staff;
  $("work").hidden = !session.signed_in;
  if (session.signed_in) {
    $("version").textContent = session.version || "版の名前を確認できません";
    $("who").textContent = `ログイン中: ${session.login}`;
    $("signout").hidden = session.staff;
    refresh();
  } else if (session.staff) {
    problem("職員として登録済みです。先にケアボードへログインしてから、この画面を開き直してください。");
  } else {
    $("token").focus();
  }
}

const load = async () => show(await call("api/developer/session"));

async function act(button, work) {
  const started = sessionTurn;
  button.disabled = true;
  problem("");
  try {
    await work();
  } catch (error) {
    if (started !== sessionTurn) return;
    closeIfRemoved(error);
    $("notice").hidden = true;
    if (draft && error.status === 409) draft.stale = true;
    problem(explain(error));
    if (error.status === 409) await refresh();      // the page was showing an older state
  } finally {
    button.disabled = false;
  }
}

function updateControls() {
  const busy = changing || Boolean(pending);
  for (const id of ["review", "undo-review", "back"]) $(id).disabled = busy;
  $("accept").disabled = busy || !draft || Boolean(draft.stale);
  $("confirm-warning").hidden = !draft?.stale;
  $("confirm-warning").textContent = draft?.stale
    ? "確認した内容では実行できません。「戻って直す」で最新の内容を確認してください。" : "";
}

// A preview and its confirmation share a single form, including when an
// undo is possible. A second operation must not overwrite the first reply.
async function updateAction(button, work) {
  if (changing || pending || button.disabled) return;
  const started = sessionTurn;
  changing = true;
  updateControls();
  try {await act(button, work);}
  finally {
    if (started === sessionTurn) changing = false;
    updateControls();
  }
}

const updateTarget = offer => JSON.stringify([offer.state, offer.tag, offer.impact, offer.rolled_back]);
const undoTarget = undo => undo && JSON.stringify([undo.tag, undo.to_name, undo.reach, undo.gate,
  undo.lost?.events, undo.lost?.since, undo.lost?.until]);
function checkPreview(data) {
  if (!draft) return;
  const undoing = draft.payload.cmd === "ops.update_undo";
  const target = undoing ? undoTarget(data.undo) : updateTarget(data.offer);
  if (draft.target !== target || (undoing ? !canUndo(data.undo) : data.blocked)) draft.stale = true;
}

const clock = at => fmt(at, {month: "numeric", day: "numeric", weekday: "short", hour: "2-digit", minute: "2-digit"});
const size = bytes => `${(bytes / 1024 ** 3).toFixed(1)} GB`;
const by = actor => String(actor || "").replace(/^tailscale:/, "");

function stateBox(title, text, {warn = false, extra = []} = {}) {
  return el("div", null, warn ? "state state-warn" : "state", el("p", title, "state-title"), text ? el("p", text) : null, extra);
}

// 予約と実行の状態。終わった結果は、次の版が公開されるまで残す。
function reservationBox(row) {
  if (["waiting", "starting"].includes(row.status)) {
    const stop = el("button", row.undo ? "元に戻すのをやめる" : "この更新を取り消す", "secondary", {type: "button"});
    stop.addEventListener("click", () => updateAction(stop, async () => {
      await send("api/developer/update/cancel", {reservation_id: row.command_id});
    }));
    const extra = [el("p", `${row.reason}　受付: ${by(row.actor)}`, "hc-quiet")];
    if (!pending) extra.push(stop);
    if (row.undo) return stateBox(`${row.tag} を元の版へ戻します`, "準備をしています。ケアボードが数分間使えなくなります。", {extra});
    return stateBox(row.status === "waiting" ? `${row.tag} への更新を予定しています` : `${row.tag} への更新を始めます`,
      row.status === "waiting" ? `${clock(row.not_before)}以降、7時までに始めます。始まるまでは取り消せます。`
        : "更新の準備をしています。ケアボードが数分間使えなくなります。",
      {extra});
  }
  if (row.status === "running") {
    return stateBox(row.undo ? `${row.tag} を元の版へ戻しています` : `${row.tag} に更新しています`, "終わるまで数分かかります。この画面は開いたままでかまいません。");
  }
  const [title, text] = (row.undo ? UNDO_RESULTS[row.status] || UNDO_RESULTS.rollback_failed : RESULTS[row.status] || RESULTS.failed)(row.tag);
  const extra = [];
  if (["applied", "rolled_back"].includes(row.status)) {
    const reload = el("button", "画面を読み直す", null, {type: "button"});
    reload.addEventListener("click", () => location.reload());
    extra.push(reload);
  }
  if (["failed", "rollback_failed"].includes(row.status) && row.detail) extra.push(el("p", "記録された理由: ", "hc-quiet", el("code", row.detail)));
  return stateBox(title, text, {warn: ["failed", "rollback_failed", "expired"].includes(row.status), extra});
}

function rows(target, pairs) {
  target.replaceChildren(...pairs.flatMap(([name, value]) => [el("dt", name), el("dd", value)]));
}

const spaceLabel = storage => `${size(storage.free_bytes)}（更新に必要な目安は${size(storage.need_bytes)}）`;
function impactRows({offer}) {
  const restarts = (offer.impact.restarts || []).map(name => RESTARTS[name] || name);
  return [["更新中の停止", "ケアボードと収集が数分間止まります。"],
    ["再起動するもの", ["収集と通知", ...restarts].join("、")],
    ["戻すとき", ROLLBACK[offer.impact.rollback]]];
}

function releaseNodes(data) {
  const {summaries, before, changes} = newsRelease(data.offer, "h3");
  const impact = el("dl");
  rows(impact, impactRows(data));
  impact.append(el("dt", "Macの空き容量"), el("dd", spaceLabel(data.storage), null, {id: "update-storage"}));
  return [el("h2", `新しい版 ${data.offer.tag}`),
    ...summaries,
    data.offer.rolled_back ? stateBox("前回更新したあとに元へ戻した版です", "戻した原因が直っているか、変更点で確かめてください。", {warn: true}) : null,
    before,
    el("h2", "更新の影響"), impact,
    changes,
    el("p", null, null, el("a", "変更履歴の全文（GitHub）", null, {href: data.offer.url, target: "_blank", rel: "noopener noreferrer"})),
  ].filter(Boolean);
}

function render(data) {
  const row = data.reservation, held = data.blocked === "reserved";
  const known = data.offer.state === "available";
  const nodes = [];
  // An outcome belongs to its version: once another one is on offer it is history.
  if (row && (held || !known || row.undo || row.tag === data.offer.tag)) nodes.push(reservationBox(row));
  if (pending) nodes.push(stateBox("受付結果を確認しています", "もう一度押す必要はありません。結果が分かると表示が変わります。"));
  if (data.blocked && !held && !(row && data.blocked === "offer_moved" && ["applied", "rolled_back"].includes(row.status))) {
    const [title, text] = BLOCKED[data.blocked] || BLOCKED.blockers;
    nodes.push(stateBox(title, text, {warn: !["offer_current", "offer_none", "offer_moved"].includes(data.blocked),
      extra: data.blocked === "blockers" ? [el("p", "止めている検査: ", "hc-quiet", el("code", data.offer.impact.blockers.join(", ")))] : []}));
  }
  $("situation").replaceChildren(...nodes);
  const open = !data.blocked && !pending, undo = pending ? null : data.undo;
  const undoing = draft?.payload.cmd === "ops.update_undo";
  if (undoing ? !canUndo(undo) : !open) draft = null;
  $("plan").hidden = !open || Boolean(draft);
  $("confirm").hidden = !draft;
  $("undo").hidden = !undo || Boolean(draft);
  if (undo) {
    const possible = canUndo(undo);
    $("undo-lead").textContent = possible ? `使用中の ${undo.tag} を、更新前の ${undo.to_name} に戻します。`
      : `更新前の版は ${undo.to_name} です。${UNDO_BLOCKED[undo.reason] || UNDO_BLOCKED[undo.reach]}Macの端末で mcs update rollback を実行し、表示される内容を確かめてください。`;
    $("undo-form").hidden = !possible;
    $("undo-gate").hidden = undo.gate;
    const loses = undo.reach === "homecare";
    $("undo-loss").hidden = $("undo-loss-choice").hidden = !loses;
    $("undo-loss-understood").required = loses;
    $("undo-kept").hidden = loses;
    if (loses) $("undo-loss-count").textContent = lossText(undo.lost);
  }
  checkPreview(data);
  updateControls();
}

function present(data) {
  const offer = data.offer;
  // Neither a new check time nor available disk space should collapse the
  // release notes or change the section the operator is reading.
  const target = updateTarget(offer);
  const release = offer.state === "available" ? JSON.stringify([target, offer.notes_revision || offer.versions, offer.url]) : "";
  if (release !== situation?.release) $("release").replaceChildren(...(release ? releaseNodes(data) : []));
  else if (release && spaceLabel(data.storage) !== spaceLabel(situation.storage)) {
    $("update-storage").textContent = spaceLabel(data.storage);
  }
  const shown = JSON.stringify([target, data.reservation, data.blocked, data.undo, Boolean(pending)]);
  if (shown !== situation?.shown) render(data);
  situation = {...data, shown, release};
}

// While the board restarts, the relay in front of it answers 502 or 504, or nothing does.
const waiting = error => !error.status || [502, 503, 504].includes(error.status);

// How a version without this page answers its reads: it asks for a staff login in a sentence, or, to a signed-in
// staff member, does not know the route. This page's own server refuses with a code or with nothing at all.
const olderVersion = error => error.status === 404 || error.status === 400 && error.code === "bad_request"
  || error.status === 403 && error.staffLogin;

function reached() {
  if (lost) $("notice").hidden = true;
  lost = false;
}

// 定期確認の失敗。待てば戻るものは入力の邪魔をせずに確かめ続け、それ以外はここで止まる。
async function unread(error, asked) {
  const ending = leaving && !leaving.gate;      // the version it returns to has no update page
  if (ending && olderVersion(error)) {
    lost = false;
    $("notice").textContent = `元の版（${leaving.to_name}）に戻りました。この版には更新の画面がありません。ケアボードはこれまでどおり使えます。`;
    $("notice").hidden = false;
    for (const id of ["situation", "release", "undo", "signout"]) $(id).hidden = true;
  } else if (error.status === 403 && !error.code && !reread) {
    let session;
    try {
      session = await call("api/developer/session");
    } catch (failure) {
      reread = !waiting(failure);
      if (asked === turn) await unread(failure, asked);
      return;
    }
    reread = true;
    if (asked === turn) show(session);
  } else if (waiting(error) || ending) {
    // An undo under way ends whatever this version refuses meanwhile, so its end is still watched for.
    const text = !waiting(error) ? explain(error)
      : error.code === "developer_unverified" ? "開発者の登録を確認できません。自動で確かめ直しています。"
      : error.code ? "いまは更新の状態を確認できません。自動で確かめ直しています。"
        : "接続を待っています。更新中はケアボードが数分間止まります。";
    if ($("notice").textContent !== text) $("notice").textContent = text;     // said once, not every retry
    $("notice").hidden = false;
    lost = true;
    timer = setTimeout(refresh, 5000);
  } else {
    reached();
    closeIfRemoved(error);
    problem(explain(error));
  }
}

// 登録した操作の結果が出るまで、同じ操作の番号で確かめ続ける。
async function refresh() {
  clearTimeout(timer);
  const asked = turn += 1;
  const query = pending ? `?command_id=${pending.command_id}&payload_hash=${pending.payload_hash}` : "";
  const path = `api/developer/update${query}`, previous = situation?.offer;
  const revision = Array.isArray(previous?.versions) && /^[0-9a-f]{64}$/.test(previous.notes_revision)
    ? previous.notes_revision : null;
  let data;
  try {
    data = await call(path, null, revision);
    if (asked !== turn) return;
    if (data.offer?.notes_unchanged) {
      if (revision && data.offer.notes_revision === revision && previous.tag === data.offer.tag) {
        data.offer.versions = previous.versions;
      } else {
        // Retry this read without reuse if an answer refers to a different page.
        data = await call(path);
      }
    }
    if (!data.offer?.state || !data.storage || (pending && !data.receipt?.outcome) ||
        (data.offer.state === "available" && !Array.isArray(data.offer.versions))) throw Error("incomplete status");
  } catch (error) {
    if (asked === turn) await unread(error, asked);
    return;
  }
  if (asked !== turn) return;
  reread = false;
  reached();
  csrf = data.csrf;
  if (pending && data.receipt.outcome !== "not_processed" && data.receipt.outcome !== "result_unavailable") {
    if (data.receipt.outcome !== "applied") {
      leaving = null;
      problem(PROBLEMS[data.receipt.error] || "受け付けられませんでした。画面の状態を確かめてください。");
    }
    pending = null;
  }
  present(data);
  if (!pending && data.reservation?.undo && !["waiting", "starting", "running"].includes(data.reservation.status)) leaving = null;
  const active = pending || data.blocked === "in_progress" || ["starting", "running"].includes(data.reservation?.status);
  timer = setTimeout(refresh, active ? 4000 : 60000);
}

async function send(path, body) {
  const started = sessionTurn;
  const returning = draft?.payload.cmd === "ops.update_undo" ? situation.undo : null;
  const {receipt} = await call(path, body).catch(error => {
    if (started === sessionTurn) leaving = null;
    throw error;
  });
  if (!receipt?.command_id || !receipt.payload_hash) throw Error("incomplete receipt");
  pending = receipt;
  if (returning) leaving = returning;
  draft = null;
  // The acknowledgement can arrive just as the board restarts. Retire
  // the submit button now, even if the first receipt read fails.
  present(situation);
  await refresh();
  if (started === sessionTurn && $("problem").hidden) {
    (lost ? $("notice") : $("situation")).focus();
  }
}

function askConfirmation(title, pairs, accept) {
  $("confirm-title").textContent = title;
  rows($("confirm-rows"), pairs);
  $("accept").textContent = accept;
  for (const id of ["plan", "undo"]) $(id).hidden = true;
  $("confirm").hidden = false;
  checkPreview(situation);
  updateControls();
  $("confirm").focus();
}

$("plan").addEventListener("submit", event => {
  event.preventDefault();
  updateAction($("review"), async () => {
    const offer = situation.offer;      // a read during the preview can bring another one
    draft = await call("api/developer/update/preview", {tag: offer.tag,
      start: $("plan").elements.start.value, agreed_with: $("agreed-with").value, agreed_on: $("agreed-on").value});
    draft.target = updateTarget(offer);
    const now = draft.payload.start === "now";
    askConfirmation("この内容で更新しますか", [["更新する版", `${$("version").textContent} → ${draft.payload.tag}`],
      ["始める時刻", now ? `今すぐ（${clock(draft.payload.not_after)}までに始められなければ、更新しません）`
        : `${clock(draft.payload.not_before)}以降、7時まで`],
      ["了承", draft.payload.reason.replace(/^導入先の了承: /, "")], ["戻すとき", ROLLBACK[offer.impact.rollback]]],
    now ? "今すぐ更新する" : "この時刻に更新する");
  });
});
$("undo-form").addEventListener("submit", event => {
  event.preventDefault();
  updateAction($("undo-review"), async () => {
    const undo = situation.undo;
    draft = await call("api/developer/update/undo", {tag: undo.tag, reason: $("undo-reason").value,
      understood: $("undo-understood").checked, loss_understood: $("undo-loss-understood").checked});
    draft.target = undoTarget(undo);
    askConfirmation("この内容で元に戻しますか", [["戻す版", `${undo.tag} → ${undo.to_name}`],
      ["始める時刻", `今すぐ（${clock(draft.payload.not_after)}までに始められなければ、戻しません）`],
      ...(undo.reach === "homecare" ? [["失われる記録", lossText(draft.lost)]] : []),
      ["理由", draft.payload.reason]], "今すぐ元に戻す");
  });
});
$("accept").addEventListener("click", () => updateAction($("accept"), async () => {
  if (!draft || draft.stale) return;
  await send("api/developer/update/confirm", {payload: draft.payload, payload_hash: draft.payload_hash});
}));
$("back").addEventListener("click", () => {
  if (changing || pending || !draft) return;
  const from = draft?.payload.cmd === "ops.update_undo" ? "undo-review" : "review";
  draft = null;
  problem("");
  render(situation);
  $(from).focus();
});

$("form").addEventListener("submit", event => {
  event.preventDefault();
  act($("submit"), async () => {
    const value = $("token").value.trim();
    await call("api/developer/enroll", {token: /#t=([A-Za-z0-9_-]+)$/.exec(value)?.[1] || value});
    $("token").value = "";
    await load();
  });
});
$("signout").addEventListener("click", () => act($("signout"), async () => {
  await call("api/developer/signout", {});
  show({signed_in: false, staff: false});
}));

const linked = /^#t=([A-Za-z0-9_-]+)$/.exec(location.hash)?.[1];
if (location.hash) history.replaceState(null, "", location.pathname);
if (linked) $("token").value = linked;
act($("submit"), load);
