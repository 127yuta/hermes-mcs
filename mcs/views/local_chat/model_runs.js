"use strict";
// ローカルAI: choose registered models, confirm the plan, follow the comparison and read its result.
// The server decides the state from files and locks, so another tab, a closed browser or a restarted server
// makes no difference. Nothing here adopts, downloads or removes a model.
// office_status.js opens it with the model panel, the reason sentences and the session token.
const MODEL_RUN_POLL = {running: 3000, recovering: 3000, busy: 10000, recovery: 60000, idle: 60000};
const MODEL_RUN_CONDITIONS = {short: "短文", long: "長文"};
const MODEL_RUN_DECISION_TONES = {recommend: "done", review: "warn"};
// The shared sentences for these codes ask for a recovery. After the way back they only tell what had happened.
const MODEL_RUN_PAST = {
  llm_release_timeout: "前のモデルの終了かメモリの解放が、時間内に終わりませんでした。",
  llm_release_unverified: "前のモデルが終わったことを確認できませんでした。",
  llm_requests_active: "AIサーバーがほかの要求を処理していました。",
  llm_start_failed: "候補のモデルの起動を確認できませんでした。",
};
const MODEL_RUN_RECOVER = "python3 mcs/llm/transport/llm_switch.py recover";
const MODEL_RUN_USE_QWEN = MODEL_RUN_RECOVER + ' --use-qwen --confirm-human --reason "理由を書く"';

function modelRunName(model) {
  return [model?.name || "名前のないモデル", model?.quantization].filter(Boolean).join("　");
}
function modelRunLabel(model) {
  const detail = [model.quantization, model.revision && `版 ${model.revision}`, model.short ? `識別子 ${model.short}` : "識別子なし"];
  return el("span", null, "model-run-name", el("b", model.name || "名前のないモデル"), el("small", detail.filter(Boolean).join("・")));
}
// A value that was not measured says so; it is never shown as 0.
function modelRunValue(value, format) {
  if (Number.isFinite(value)) return format(value);
  return value?.missing === "few_samples" ? "件数不足" : "未計測";
}
const modelRunSeconds = value => modelRunValue(value, number => `${number.toFixed(number < 10 ? 2 : 1)}秒`);
const modelRunSize = value => modelRunValue(value, number => `${(number / 1073741824).toFixed(2)} GiB`);
const modelRunSigned = (value, digits, unit) => `${value > 0 ? "+" : value < 0 ? "−" : "±"}${Math.abs(value).toFixed(digits)}${unit}`;

// Both model panels own one pending read each. Do not retain the previous screen
// until a long idle timeout, or spend requests on a background tab.
const modelPolls = (() => {
  const pending = new WeakMap();
  function cancel(host) {pending.get(host)?.();}
  function after(host, current, delay, read) {
    cancel(host);
    const shown = () => current() && host.isConnected && !host.hidden;
    if (!shown()) return;
    const due = Date.now() + delay;
    let timer;
    const observer = typeof MutationObserver === "function" ? new MutationObserver(() => {
      if (!shown()) stop();
    }) : null;
    function stop() {
      clearTimeout(timer);
      observer?.disconnect();
      document.removeEventListener?.("visibilitychange", schedule);
      pending.delete(host);
    }
    function schedule() {
      clearTimeout(timer);
      if (!shown()) return stop();
      if (!document.hidden) timer = setTimeout(() => {
        if (pending.get(host) !== stop || document.hidden) return;
        stop();
        if (shown()) read();
      }, Math.max(0, due - Date.now()));
    }
    pending.set(host, stop);
    observer?.observe(document.getElementById("panel-view"), {childList: true});
    document.addEventListener?.("visibilitychange", schedule);
    schedule();
  }
  return {after, cancel};
})();

// One view per mounted screen. A chooser or a confirmation stays as it is while the state is asked again.
async function mountLocalAI(host, current, {loadPanel, reasons, csrf}) {
  const view = {runs: el("div", null, "model-runs"), panel: el("div"), current, loadPanel, reasons, csrf, mode: "", turn: 0, texts: {}, picked: new Set()};
  view.runs.append(el("p", "モデルの比較の状態を読み込んでいます…", "state-note", {role: "status"}));
  view.panel.append(el("p", "稼働状況を読み込んでいます…", "state-note"));
  host.append(view.runs, view.panel);
  // A switch made in the panel may have changed the model that the result was measured against.
  view.panel.jobEnded = () => refreshModelRuns(view);
  await Promise.all([view.loadPanel(view.panel, current), refreshModelRuns(view)]);
}

function modelRunReason(view, code) {
  if (!code) return "";
  const text = view.reasons[code] || view.texts.codes?.[code] || "操作を受け付けられませんでした。更新して状態を確認してください";
  return text.endsWith("。") ? text : `${text}。`;
}
// Replace the screen. The reader's place is kept only when the reader was in the part that goes away.
function showModelRuns(view, mode, title, nodes, focus = false) {
  const held = focus || view.runs.contains(document.activeElement);
  const box = card(title, nodes, {wide: true}), heading = box.querySelector("h3");
  heading.setAttribute("tabindex", "-1");
  view.mode = mode;
  view.runs.replaceChildren(box);
  if (held) heading.focus();
}
function modelRunButton(text, run, cls = "button") {
  return el("button", text, cls, {type: "button", onclick: run});
}
function modelRunCommand(text) {return el("pre", text, "model-run-command", {tabindex: "0", "aria-label": "Macの端末で実行するコマンド"});}

async function refreshModelRuns(view, {focus = false} = {}) {
  if (!view.current()) return;
  modelPolls.cancel(view.runs);
  const turn = ++view.turn;
  let data;
  try {data = await api("ops/model.runs", {}, {signal: view.current.signal});}
  catch (error) {
    if (!view.current() || turn !== view.turn) return;
    // A running comparison goes on without this screen; keep what is shown and ask again.
    if (["running", "recovering"].includes(view.mode)) view.live.note.textContent = "状態を取得できません。処理は続いています。自動で取り直します。";
    else showModelRuns(view, "problem", "モデルを比べる", [readProblem("モデルの比較の状態を取得できません。", error, () => refreshModelRuns(view))], focus);
    pollModelRuns(view, turn, 10000);
    return;
  }
  if (!view.current() || turn !== view.turn) return;
  view.texts = data.texts || {};
  const before = view.mode, was = view.state, open = ["running", "recovering", "recovery"].includes(data.state);
  // While a comparison or the way back has the model, no other operation is offered.
  // One that another process began takes back what the panel still offers.
  if (!open && (view.panel.hidden || was && was !== "busy" && data.state === "busy")) view.loadPanel(view.panel, view.current);
  view.state = data.state;
  view.panel.hidden = open;
  if (open) {
    modelPolls.cancel(view.panel);
    const mode = data.state;
    if (before !== mode) (mode === "running" ? buildModelRunProgress : buildModelRunRecovery)(view, data, focus);
    (mode === "running" ? updateModelRunProgress : updateModelRunRecovery)(view, data);
  } else {
    const mark = JSON.stringify([data.state, data.blocked, data.enabled, data.run, data.result?.run, data.selected]);
    if (view.mode !== "idle" && view.mode !== "choosing" || mark !== view.mark) {
      view.mark = mark;
      showModelRunIdle(view, data, focus);
    }
  }
  pollModelRuns(view, turn, MODEL_RUN_POLL[data.state] || MODEL_RUN_POLL.idle);
}
function pollModelRuns(view, turn, delay) {
  modelPolls.after(view.runs, () => turn === view.turn && view.current(), delay, () => refreshModelRuns(view));
}

// ---- 実行中 ----
function buildModelRunProgress(view, data, focus) {
  const live = view.live = {
    hold: el("p", "通常のAI処理: 保留中", "model-run-hold"), stage: el("p", null, "model-run-stage", {role: "status"}),
    step: el("p"), meter: el("progress", null, null, {"aria-label": "測定が終わった件数"}), count: el("p", null, "hc-quiet"),
    note: el("p", null, "hc-quiet", {role: "status"}),
  };
  live.stop = modelRunButton("中止して元のモデルに戻す", () => stopModelRun(view));
  showModelRuns(view, "running", "モデルを比較しています", [live.hold, live.stage, live.step, live.meter, live.count,
    el("p", "添付の読み取りも保留しています。終わると元のモデルに戻り、続きから処理します。この画面を閉じても比較は続きます。"),
    el("div", null, "hc-actions", live.stop), live.note], focus);
}
function modelRunStage(run) {
  if (run.cancel_requested) return run.transition === "restoring" || run.phase === "restoring" ?
    "中止を受け付けました。元のモデルに戻しています" : "中止を受け付けました。処理中の1件か切替が終わるのを待っています";
  if (run.phase === "finished") return "元のモデルに戻りました。結果をまとめています";
  if (run.phase === "restoring" || run.transition === "restoring") return "元のモデルに戻しています";
  if (run.phase === "switching") return {
    stopping: "前のモデルを停止しています", releasing: "メモリが空くのを待っています",
    starting: "次の候補を起動しています", verifying: "起動した候補を確認しています",
  }[run.transition] || "次の候補に切り替えています";
  return run.phase === "measuring" ? "測定しています" : "測定の準備をしています";
}
function updateModelRunProgress(view, {run}) {
  const live = view.live, set = (node, text) => {if (node.textContent !== text) node.textContent = text;};
  set(live.stage, modelRunStage(run));
  const model = Number.isInteger(run.position) ? run.models[run.position] : null;
  const place = model ? run.position ? `候補 ${run.position}/${run.candidates - 1}` : "現行のモデル" : "";
  const condition = MODEL_RUN_CONDITIONS[run.condition];
  set(live.step, [place, model && modelRunName(model), run.phase === "measuring" && condition &&
    `${condition} ${run.condition_done}/${run.condition_planned}件`].filter(Boolean).join("・"));
  live.meter.hidden = !run.planned;
  if (run.planned) {live.meter.max = run.planned; live.meter.value = run.done;}
  set(live.count, run.planned ? `全体 ${run.done}/${run.planned}件` : "件数を確認しています");
  live.id = run.run;
  live.stop.disabled = Boolean(run.cancel_requested) || ["restoring", "finished"].includes(run.phase);
  if (live.note.textContent.startsWith("状態を取得できません")) live.note.textContent = "";
}
async function stopModelRun(view) {
  const live = view.live;
  if (live.stop.disabled) return;
  live.stop.disabled = true;
  const reply = await csrfPost("api/ops/model.runs", {action: "cancel", run: live.id}, view.csrf());
  if (!view.current() || view.live !== live) return;
  live.note.textContent = reply.ok ? "" : reply.data.error === "stale" ? "この比較はすでに終わっています。状態を取り直します。" :
    "中止を受け付けたか確認できません。状態を取り直します。";
  await refreshModelRuns(view);
}

// ---- 復旧 ----
function buildModelRunRecovery(view, data, focus) {
  const live = view.live = {reason: el("p", null, null, {role: "status"}), help: el("div"), note: el("p", null, "hc-quiet", {role: "status"})};
  const working = data.state === "recovering";
  live.button = modelRunButton("元のモデルに復旧", () => recoverModelRun(view), "button button-primary");
  showModelRuns(view, data.state, working ? "元のモデルに復旧しています" : "元のモデルへの復旧が必要です", [
    el("p", "通常のAI処理: 保留中", "model-run-hold"), live.reason, ...(working ? [] : [el("div", null, "hc-actions", live.button)]),
    live.help, live.note], focus);
}
function updateModelRunRecovery(view, {state, recovery, run}) {
  // Before anybody tried the way back again, the comparison itself tells why it could not return.
  const unrestored = state === "recovery" && run?.recovery_required && run.outcome === "unrestored";
  const failure = recovery?.failed ? recovery : unrestored ? {reason: view.reasons[run.code] ? run.code : null} : null;
  const live = view.live, reason = modelRunReason(view, failure?.reason);
  const text = state === "recovering" ? "動いているモデルを止め、メモリが空いてから元のモデルを起動します。数分かかります。" :
    failure ? reason || "元のモデルに戻ったことを確認できませんでした。「元のモデルに復旧」を押してください。" :
    "比較が途中で止まりました。元のモデルに戻るまで、通常のAI処理・比較・更新は始まりません。";
  if (live.reason.textContent !== text) live.reason.textContent = text;
  const command = !failure ? "" :
    ["llm_origin_changed", "llm_entity_changed", "llm_entity_unverified", "llm_start_failed", "llm_record_invalid"].includes(failure.reason) ?
      MODEL_RUN_USE_QWEN : MODEL_RUN_RECOVER;
  if (command === live.command) return;
  live.command = command;
  live.help.replaceChildren(...(command ? [
    el("p", command === MODEL_RUN_USE_QWEN ? "原因を直しても戻せないときだけ、元のモデルに戻すのをやめてQwenで再開できます。Macの端末で、理由を書いて実行します。" :
      "画面から復旧できないときは、Macの端末で次を実行します。"), modelRunCommand(command)] : []));
}
async function recoverModelRun(view) {
  const live = view.live;
  live.button.disabled = true;
  const reply = await csrfPost("api/ops/model.switch", {target: "recover", confirm: true}, view.csrf());
  if (!view.current() || view.live !== live) return;
  live.note.textContent = reply.ok ? "" : "復旧を受け付けたか確認できません。状態を取り直します。";
  live.button.disabled = false;
  await refreshModelRuns(view);
}

// ---- 待機中: 前回の終わり方・結果・選択 ----
function modelRunEnding(view, data) {
  const run = data.run;
  if (!run) return [];
  const names = run.models.slice(1).map(modelRunName).join("、"), at = `${postTime(run.updated)}　${names}`;
  const reason = run.outcome === "unrestored" ? "元のモデルに戻せずに止まり、その後に復旧しました。" :
    run.phase !== "planned" && MODEL_RUN_PAST[run.code] || modelRunReason(view, run.code);
  const kept = data.result ? "下の結果は、それより前に最後まで測ったものです。" : "";
  const lines = [];
  if (run.phase === "planned") lines.push(`比較を始めませんでした。${reason}`, kept);
  else if (data.state === "idle" && !data.blocked) lines.push("通常のAI処理は再開しています。");
  if (run.phase !== "planned") {
    if (run.published === "result") {if (run.history === "failed") lines.push(modelRunReason(view, "llm_run_history_failed"));}
    else if (run.publish_code === "llm_run_scoring_changed") lines.push(modelRunReason(view, run.publish_code));
    else if (run.outcome === "completed") lines.push(modelRunReason(view, "llm_run_publish_failed"), kept,
      "保存し直すには、Macの端末で次を実行してください。");
    else lines.push(`前回の比較は最後まで測れませんでした。${reason || (run.interrupted ? "処理が途中で終わりました。" : "")}`,
      `終わった測定 ${run.done}件${run.planned ? ` / 予定 ${run.planned}件` : ""}。`, kept);
  }
  const retry = run.phase !== "planned" && run.outcome === "completed" && run.publish_code !== "llm_run_scoring_changed" &&
    (run.published !== "result" || run.history === "failed");
  return [el("div", null, "model-run-ending", el("p", lines.filter(Boolean).join(""), null, {role: "status"}), el("p", at, "hc-quiet"),
    retry ? modelRunCommand(`python3 scripts/evaluation/compare_local_backends.py series --publish ${run.run}`) : null)];
}
function showModelRunIdle(view, data, focus) {
  const nodes = modelRunEnding(view, data);
  // Until the registrations are read, nothing tells whether the result still holds.
  view.resultRun = data.result?.run ?? null;
  view.outdated = el("p", "この結果がいまのモデルに当てはまるかは、確認していません。", "stale-band", {role: "status"});
  if (data.result) nodes.push(...modelRunResult(view, data.result));
  if (data.older?.length) nodes.push(modelRunHistory(view, data.older));
  view.chooser = el("div", null, "model-run-chooser");
  if (data.state === "busy") view.chooser.append(el("p", "ほかのモデル操作が進行中です。終わると、比べるモデルを選べます。", "hc-quiet"));
  else if (!data.enabled) view.chooser.append(el("p", "モデルの比較は無効です。使うときは、Macの profile.json で web_switch と web_benchmark を有効にします。", "hc-quiet"));
  else if (data.blocked) view.chooser.append(el("p", "モデルの切替が途中で止まっています。下の「ローカルAI」でQwenに戻してから比べてください。", "state-note"));
  showModelRuns(view, "idle", "モデルを比べる", [...nodes, view.chooser], focus);
  if (data.enabled && data.state === "idle" && !data.blocked) inspectModelRuns(view);
}

async function modelRunPost(view, body) {
  const chooser = view.chooser, reply = await csrfPost("api/ops/model.runs", body, view.csrf());
  return view.current() && view.chooser === chooser && view.runs.contains(chooser) ? reply : null;
}
async function inspectModelRuns(view, again = false) {
  const chooser = view.chooser;
  chooser.setAttribute("aria-busy", "true");
  view.outdated.hidden = false;
  if (!again) chooser.replaceChildren(el("p", "登録したモデルを確認しています…", "state-note", {role: "status"}));
  const reply = await modelRunPost(view, {action: "inspect"});
  if (!reply) return;
  chooser.removeAttribute("aria-busy");
  if (!reply.ok) {
    chooser.replaceChildren(readProblem("登録したモデルを確認できません。", {message: modelRunReason(view, reply.data.error)}, () => inspectModelRuns(view)));
    return;
  }
  // A comparison in another tab may have replaced the latest report since the last status read.
  const matches = reply.data.result === view.resultRun;
  const stale = matches ? reply.data.outdated.map(code => view.texts.outdated?.[code]).filter(Boolean) : [];
  view.outdated.hidden = matches && !reply.data.outdated.length && !reply.data.unchecked.length;
  view.outdated.textContent = stale.length ? `測定したときの結果です。いまの推薦としては使えません。${stale.join("。")}。もう一度比べてください。` :
    "この結果がいまのモデルに当てはまるかを確認できませんでした。時間を置いて「登録モデルを再検査」を押してください。";
  view.found = reply.data;
  showModelRunChooser(view, again ? "登録したモデルを確認し直しました。" : "");
}

// ---- 1. 選ぶ ----
function showModelRunChooser(view, message = "") {
  const {candidates, baseline_reason, definitions_broken} = view.found, current = candidates.find(row => row.current);
  const usable = row => !row.current && !row.reason;
  // A model that changed has a new id, so an earlier choice never carries over to other contents.
  view.picked = new Set(candidates.filter(row => usable(row) && view.picked.has(row.candidate)).map(row => row.candidate));
  const note = el("p", message, "hc-quiet", {role: "status"});
  const next = modelRunButton("内容を確認する", () => planModelRun(view, hold, note), "button button-primary");
  const again = modelRunButton("登録モデルを再検査", async () => {
    hold(true);
    note.textContent = "登録したモデルを確認しています…";
    await inspectModelRuns(view, true);
    if (view.current()) view.chooser.querySelector(".model-run-again")?.focus();
  }, "button model-run-again");
  const boxes = [];
  // One request at a time: an answer that came late would replace the screen of the other one.
  const hold = held => {
    again.disabled = held;
    next.disabled = held || !current || !view.picked.size;
    for (const {box, row} of boxes) box.disabled = held || !usable(row);
  };
  const standing = row => !row.standing ? null : chip((view.texts.standings?.[row.standing.state] || "") +
    (row.standing.recorded ? ` ${postTime(row.standing.recorded)}` : ""), row.standing.state === "measured" ? "info" : "muted");
  const choice = row => {
    const box = el("input", null, null, {type: "checkbox", checked: row.current || view.picked.has(row.candidate), disabled: !usable(row)});
    box.dataset.candidate = row.candidate;
    boxes.push({box, row});
    box.onchange = () => {if (box.checked) view.picked.add(row.candidate); else view.picked.delete(row.candidate); hold(false);};
    return el("li", null, "model-run-choice", el("label", null, null, box, modelRunLabel(row)),
      el("span", null, "chips", row.current ? chip("現行・最初に測る", "planned") : null, standing(row)),
      !row.current && row.reason ? el("p", row.reason, "model-run-why") : null);
  };
  const rows = [...(current ? [current] : []), ...candidates.filter(row => row !== current)];
  hold(false);
  view.chooser.replaceChildren(el("h4", "比べるモデルを選ぶ"),
    el("p", "いま動いているモデルと、選んだ候補を1つずつ測ります。", "hc-quiet"),
    ...(current ? [] : [el("p", modelRunReason(view, baseline_reason), "state-note")]),
    ...(definitions_broken ? [el("p", "追加した候補の登録（candidates.json）を読み取れません。Macで内容を直してから再検査してください。", "state-note")] : []),
    el("ul", null, "model-run-choices", {"aria-label": "登録したモデル"}, ...rows.map(choice)),
    ...(rows.some(usable) ? [] : [el("p", "選べる候補がありません。Macでモデルを登録してから再検査してください。登録と削除は画面からはできません。", "hc-quiet")]),
    el("div", null, "hc-actions", next, again), note);
  view.mode = "idle";
}

// ---- 2. 確認 ----
async function planModelRun(view, hold, note) {
  hold(true);
  note.textContent = "計画を作っています…";
  // In the order of the list, which is the order shown before the start.
  const chosen = view.found.candidates.map(row => row.candidate).filter(id => view.picked.has(id));
  const reply = await modelRunPost(view, {action: "plan", candidates: chosen});
  if (!reply) return;
  if (!reply.ok) {
    hold(false);
    note.textContent = reply.unknown ? "計画を作れたか確認できません。もう一度押してください。何も始まっていません。" : modelRunReason(view, reply.data.error);
    if (["llm_operation_busy", "llm_recovery_required"].includes(reply.data.error)) await refreshModelRuns(view);
    return;
  }
  showModelRunPlan(view, reply.data);
}
function showModelRunPlan(view, plan) {
  const roles = {home: "ホーム", temporary: "一時ファイル", models: "モデルの保存先"};
  const pressure = {1: "正常", 2: "警告", 4: "重大"}[plan.memory.pressure] || "未計測";
  const note = el("p", null, "hc-quiet", {role: "status"}), heading = el("h4", "内容を確認する", null, {tabindex: "-1"});
  const go = modelRunButton("比較を開始", async () => {
    go.disabled = back.disabled = true;
    note.textContent = "開始しています…";
    const reply = await modelRunPost(view, {action: "start", run: plan.run, plan: plan.plan});
    if (!reply) return;
    if (reply.ok) {await refreshModelRuns(view, {focus: true}); return;}
    // Whether it arrived is told by the state. The same run is never begun twice.
    back.disabled = false;
    go.disabled = !reply.unknown;
    note.textContent = reply.unknown ? "開始を受け付けたか確認できません。もう一度押しても、二重には始まりません。" : modelRunReason(view, reply.data.error);
    if (reply.unknown || ["llm_operation_busy", "llm_recovery_required"].includes(reply.data.error)) await refreshModelRuns(view);
  }, "button button-primary");
  const back = modelRunButton("選び直す", () => {inspectModelRuns(view); view.runs.querySelector("h3").focus();});
  const order = el("ol", null, "model-run-order", {"aria-label": "測る順番"}, ...plan.order.map((row, index) =>
    el("li", null, null, modelRunLabel(row), index ? row.config_only ? chip("設定だけが違う", "muted") : null : chip("現行", "planned"))));
  const update = plan.update && `プログラムの更新が予約されています${plan.update === "morning" ? "（朝5時から7時の間）" : ""}。比較と重なると、その更新は見送られます。`;
  view.mode = "choosing";
  view.chooser.replaceChildren(heading, order,
    ...(plan.left_out.length ? [el("p", `中身が同じため測らない候補: ${plan.left_out.map(modelRunName).join("、")}`, "hc-quiet")] : []),
    el("ul", null, "model-run-terms", el("li", "1つずつ測定します。同時に読み込むモデルは1つだけです。"),
      el("li", "測定中は、通常のAI処理と添付の読み取りを保留します。最長で6時間かかります。"),
      el("li", "終わると元のモデルに戻ります。結果によって、使うモデルが変わることはありません。")),
    ...(update ? [el("p", update, "stale-band")] : []),
    kv([["測るモデル", `${plan.order.length}件（現行を含む）`],
      ["1モデルの測定件数", Number.isInteger(plan.cases) ? `${plan.cases}件` : "開始後に表示します"],
      ...plan.volumes.map(row => [`空き容量（${row.roles.map(role => roles[role] || role).join("・")}）`,
        `${modelRunSize(row.free)}（必要 ${modelRunSize(row.required_free)}）`]),
      ["物理メモリ", modelRunSize(plan.memory.ram)], ["未使用メモリ（空きページ）", modelRunSize(plan.memory.free)],
      ["メモリの負荷", pressure], ["スワップ使用量", modelRunSize(plan.memory.swap)]]),
    el("div", null, "hc-actions", go, back), note);
  heading.focus();
}

// ---- 4. 結果 ----
function modelRunRecommendation(view, result) {
  const tasks = Object.entries(result.decisions), label = task => view.texts.tasks?.[task] || task;
  const of = decision => tasks.filter(([, row]) => row.decision === decision);
  const named = rows => rows.map(([task, row]) =>
    `${label(task)}は ${row.positions.map(at => modelRunName(result.models.find(model => model.position === at))).join("、")}`).join("。");
  const parts = [];
  if (of("recommend").length) parts.push(`推薦: ${named(of("recommend"))}。`);
  else if (of("review").length) parts.push("推薦できる候補はまだありません。");
  else if (of("equal").length) parts.push("基準を満たした候補のうち、現行のモデルより5%を超えて速い候補はありません。");
  else if (of("keep").length) parts.push("基準を満たした候補のうち、現行のモデルより速い候補はありません。");
  else parts.push("推薦できる候補はありません。");
  // Not every open decision waits for a person: some only lack a measurement that can be compared.
  const waits = ([, row]) => row.pending?.length || ["baseline_review_pending", "candidate_review_pending"].includes(row.reason);
  const tell = (rows, text) => {if (rows.length) parts.push(`${rows.map(([task]) => label(task)).join("・")}は、${text}`);};
  tell(of("review").filter(waits), "人の確認が必要です。");
  tell(of("review").filter(row => !waits(row)), "まだ判定できていません。理由は業務ごとの欄にあります。");
  return `${parts.join("")}使うモデルは変わりません。`;
}
// The cells carry their column's name: a narrow screen shows each model as a card of its own.
function modelRunTable(label, headers, rows) {
  const {table, body} = rowTable(headers, {label, className: "model-run-table"});
  for (const cells of rows) {
    const row = plainRow(cells, {rowHeader: true});
    [...row.children].forEach((cell, index) => {if (index) cell.dataset.label = headers[index];});
    body.append(row);
  }
  return table;
}
function modelRunTask(view, result, task, decision) {
  const texts = view.texts, reasons = model => [...new Set(model.tasks[task].reasons)].map(code => texts.model_reasons?.[code]).filter(Boolean);
  const quality = row => Number.isInteger(row.planned) ? `合格 ${row.passed}/${row.planned}件` +
    (row.failed ? `・不合格 ${row.failed}件` : "") + (row.review ? `・要確認 ${row.review}件` : "") + (row.invalid ? `・無効 ${row.invalid}件` : "") : "採点できません";
  const time = (model, row) => !model.position ? "基準" : !row.difference ? "比べられません" : modelRunValue(row.difference.ratio,
    ratio => `${modelRunSigned(ratio * 100, 1, "%")}（${modelRunSigned(row.difference.seconds, 1, "秒")}・${row.difference.attempts}件の合計）`);
  const change = (model, row) => !model.position ? "基準" : row.difference ? `良くなった ${row.difference.better}件・悪くなった ${row.difference.worse}件` : "比べられません";
  const state = {eligible: "基準を満たす", review: "要確認", ineligible: "対象外", unranked: "順位なし"};
  const pending = (decision.pending || []).map(at => modelRunName(result.models.find(model => model.position === at)));
  return el("section", null, "model-run-task",
    el("h4", texts.tasks?.[task] || task), chip(texts.decisions?.[decision.decision] || "要確認", MODEL_RUN_DECISION_TONES[decision.decision] || "muted"),
    el("p", (texts.decision_reasons?.[decision.reason] || "理由を確認できません") + "。" + (pending.length ? `人の確認が残る候補: ${pending.join("、")}。` : "")),
    modelRunTable(`${texts.tasks?.[task] || task}の比較`, ["モデル", "判定", "品質", "品質の変化", "処理時間の差"], result.models.map(model => {
      const row = model.tasks[task], why = reasons(model);
      return [modelRunLabel(model), (state[row.state] || "要確認") + (why.length ? `（${why.join("。")}）` : ""), quality(row), change(model, row), time(model, row)];
    })));
}
function modelRunResult(view, result) {
  const statuses = {measured: "測定済み", failed: "登録した能力に届かず中断", stopped: "途中で終了", not_started: "起動していません"};
  const counts = row => `完了 ${row.completed}/${row.planned}件` + (row.failed ? `・失敗 ${row.failed}件` : "") + (row.truncated ? `・切り詰め ${row.truncated}件` : "") +
    (row.unsupported ? `・文脈不足 ${row.unsupported}件` : "") + (row.not_run ? `・未実施 ${row.not_run}件` : "");
  const measured = modelRunTable("モデルごとの測定", ["モデル", "状態", "件数", "処理時間の中央値", "95％点"], result.models.map(model =>
    [modelRunLabel(model), (statuses[model.status] || "記録なし") + (Number.isInteger(model.critical) && model.critical ? `・重大な誤り ${model.critical}件` : ""),
      counts(model.counts), modelRunSeconds(model.times.all.median), modelRunSeconds(model.times.all.p95)]));
  const tps = value => modelRunValue(value, number => `${number.toFixed(1)} tok/s`);
  const details = el("details", null, "system-notes", el("summary", "速度・メモリの詳しい値"),
    el("p", "最初の出力までの時間（TTFT）は、応答をまとめて受け取るため未計測です。圧迫とスワップはMac全体の値です。", "hc-quiet"),
    ...result.models.map(model => el("section", null, "model-run-detail", el("h4", modelRunName(model)), kv([
      ["最初の出力まで（TTFT）", "未計測"],
      ...Object.entries(MODEL_RUN_CONDITIONS).flatMap(([key, label]) => [[`${label}・初回`, modelRunSeconds(model.times[key]?.first?.median)],
        [`${label}・2回目以降`, modelRunSeconds(model.times[key]?.repeat?.median)]]),
      ["起動から準備完了まで", model.position ? modelRunSeconds(model.seconds.start_to_ready) : "未計測（すでに起動）"],
      ["起動後の初回応答", model.position ? modelRunSeconds(model.seconds.first_response) : "未計測（すでに起動）"],
      ["停止からメモリ解放まで", modelRunSeconds(model.seconds.stop_to_release)],
      ["入力の処理速度", tps(model.speed.prompt)], ["生成の速度", tps(model.speed.generation)],
      ["最大メモリ（RSS）", modelRunSize(model.process.rss_peak_bytes)], ["スワップの増加", modelRunSize(model.host.swap_growth_bytes)],
      ["メモリの負荷の最大", {1: "正常", 2: "警告", 4: "重大"}[model.host.pressure_max] || "未計測"],
      ["ディスクの最小の空き", modelRunSize(model.host.disk_free_min_bytes)]]))));
  return [view.outdated, el("p", modelRunRecommendation(view, result), "model-run-summary"),
    el("p", `測定日時 ${postTime(result.recorded)}・合成データ`, "hc-quiet"), ...Object.entries(result.decisions).map(([task, decision]) => modelRunTask(view, result, task, decision)),
    el("section", null, "model-run-task", el("h4", "モデルごとの測定"), measured), details];
}
function modelRunHistory(view, older) {
  const box = el("details", null, "system-notes", el("summary", `以前の比較（${older.length}件）`));
  for (const entry of older) {
    const line = ([task, row]) => {
      const names = row.positions.map(at => modelRunName(entry.models.find(model => model.position === at))).join("、");
      return `${view.texts.tasks?.[task] || task}: ${view.texts.decisions?.[row.decision] || "要確認"}${names ? ` ${names}` : ""}`;
    };
    box.append(el("section", null, "model-run-detail", el("h4", postTime(entry.recorded)),
      el("p", entry.models.map(model => `${modelRunName(model)}（${model.short || "識別子なし"}）`).join(" → ")),
      el("p", Object.entries(entry.decisions).map(line).join("　"), "hc-quiet")));
  }
  return box;
}
