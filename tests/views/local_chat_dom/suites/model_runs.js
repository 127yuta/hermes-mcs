"use strict";
// ローカルAI: choosing, confirming, following, stopping and recovering a comparison, and its result.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, document, listeners, timers, sandbox, content, find, findAll, button, settle, runTimers, reply, lostAnswers} = require("../runtime");
const {residentSession} = require("../resident_support");
const {collected} = require("../registry");

const MARKUP = "<img src=x onerror=alert(1)>";
const TEXTS = {
  codes: {plan_changed: "モデルか設定が変わりました。選び直してください", llm_run_cancelled: "比較を中止しました",
    llm_run_publish_failed: "結果をまとめて保存できませんでした。空き容量を確かめてください。測定記録が壊れているときは、新しい計画で測り直してください",
    llm_run_scoring_changed: "判定できません。測り直してください", llm_run_history_failed: "履歴に追加できませんでした", candidate_changed: "候補が変わりました。"},
  decisions: {keep: "現行維持", recommend: "推薦", review: "要確認", none: "推薦なし", equal: "同等"},
  decision_reasons: {faster_with_quality: "基準を満たし、処理時間が短いためです", candidate_review_pending: "人が確認する項目が残っています"},
  model_reasons: {review_pending: "人が確認する項目が残っています"},
  standings: {measured: "測定済み", unmeasured: "未測定"}, outdated: {model_changed: "候補が変更されました"},
  tasks: {extraction: "抽出", summary: "要約"},
};
const model = (key, extra = {}) => ({candidate: `c-${key.repeat(20)}`, key, name: `架空 ${key}`, quantization: "SQ-6", revision: "r1",
  short: key.repeat(12), current: false, reason: null, standing: {state: "unmeasured", run: null, recorded: null}, ...extra});
const ORIGIN = model("a", {current: true}), B = model("b"), NEW = model("c", {name: MARKUP});
const run = (extra = {}) => ({run: "1-run", updated: 1800000000, phase: "measuring", outcome: null, code: null, restored: null, position: 1, candidates: 3,
  condition: "long", condition_done: 18, condition_planned: 40, done: 100, planned: 633, transition: null, published: null, history: null,
  interrupted: false, cancel_requested: false, models: [ORIGIN, B, NEW].map(({name, quantization, revision}) => ({name, quantization, revision})), ...extra});
const idle = (extra = {}) => ({state: "idle", run: null, recovery: null, blocked: null, enabled: true, result: null, older: [], texts: TEXTS, ...extra});
const running = (extra = {}) => ({state: "running", run: run(extra), recovery: null, blocked: null, enabled: true, texts: TEXTS});
const plan = {ok: true, run: "1-run", plan: "p-1", order: [ORIGIN, B, NEW].map(row => ({...row, config_only: false})), left_out: [],
  volumes: [{roles: ["home", "models"], existing: 1, required_free: 5368709120, free: 107374182400}],
  memory: {ram: 34359738368, pressure: 1, swap: 0}, cases: null, update: "morning"};
const MISSING = {missing: "not_reported"}, half = {median: 5, p95: MISSING}, times = {all: {median: 5, p95: 6}, short: {first: half, repeat: half}, long: {first: half, repeat: half}};
const measured = (row, position, state) => ({position, name: row.name, quantization: row.quantization, revision: row.revision, short: row.short, status: "measured",
  counts: {planned: 75, completed: 75, failed: 0, truncated: 0, unsupported: 0, not_run: 0}, times, speed: {prompt: MISSING, generation: 200},
  seconds: {start_to_ready: 5, first_response: 2, stop_to_release: MISSING}, process: {rss_peak_bytes: MISSING}, host: {pressure_max: 1, swap_growth_bytes: 0, disk_free_min_bytes: MISSING},
  critical: 0, tasks: Object.fromEntries(["extraction", "summary"].map(task => [task, {planned: 20, passed: 20, failed: 0, review: state === "review" ? 2 : 0, invalid: 0, state,
    reasons: state === "review" ? ["review_pending"] : [], difference: position ? {attempts: 60, seconds: -300, ratio: -0.5, worse: 0, better: 1} : null}]))});
const RESULT = {run: "1-run", recorded: 1800000000, models: [measured(ORIGIN, 0, "eligible"), measured(B, 1, "eligible"), measured(NEW, 2, "review")],
  decisions: {extraction: {decision: "recommend", reason: "faster_with_quality", positions: [1], pending: []},
    summary: {decision: "review", reason: "candidate_review_pending", positions: [], pending: [2]}}};
const DONE = {phase: "finished", outcome: "completed", restored: true, published: "result", history: "saved"};

// residentSession() signs in with the token "synthetic"; every screen starts with it.
const renewToken = () => vm.runInContext('hc.csrf = "renewed"', sandbox);

// One open screen. ``server`` is what the next requests are answered with; every sent body is kept.
async function screen(check, state = idle()) {
  const prior = {api: sandbox.api, fetch: sandbox.fetch, panel: sandbox.loadModelPanel}, active = document.activeElement;
  const server = {state, found: {candidates: [ORIGIN, B], baseline_reason: null, definitions_broken: false, outdated: [], unchecked: []},
    plan, answer: () => reply({ok: true}, true, 202), posted: [], tokens: [], panels: 0, reads: 0};
  residentSession();
  sandbox.api = async path => {
    assert.equal(path, "ops/model.runs");
    server.reads++;
    if (server.state instanceof Error) throw server.state;
    return server.state;
  };
  sandbox.fetch = async (url, options) => {
    const body = JSON.parse(options.body);
    server.posted.push([url, body]);
    server.tokens.push(options.headers["X-MCS-CSRF"]);
    if (server.wait) await server.wait;
    if (body.action === "inspect") {
      if (server.found instanceof Error) throw server.found;
      return reply({ok: true, result: server.state.result?.run ?? null, ...server.found});
    }
    return body.action === "plan" ? (server.plan.error ? reply(server.plan, false, 409) : reply(server.plan)) : server.answer(body);
  };
  sandbox.loadModelPanel = async () => {server.panels++;};
  const page = {host: new Element("div"), current: true};
  const dispose = () => page.host.children.forEach(vm.runInContext("modelPolls.cancel", sandbox));
  const open = async () => {
    dispose();
    page.host = new Element("div");
    document.activeElement = null;
    timers.splice(0);
    await vm.runInContext("showModelPanels", sandbox)(page.host, () => page.current);
    await settle();
  };
  try {
    await open();
    await check({server, page, open, text: () => content(page.host), press: async label => {button(page.host, label).click(); await settle();},
      sent: action => server.posted.filter(([, body]) => body.action === action).map(([, body]) => body),
      choose: id => {const box = find(page.host, node => node.dataset?.candidate === id); box.checked = true; box.onchange();},
      heading: () => page.host.querySelector("h3")});
  } finally {
    page.current = false;
    dispose();
    timers.splice(0);
    Object.assign(sandbox, {api: prior.api, fetch: prior.fetch, loadModelPanel: prior.panel});
    document.activeElement = active;
    vm.runInContext('hc.csrf = "synthetic"', sandbox);
  }
}

const checkChooseConfirmFollowRead = () => screen(async ({server, page, open, text, press, sent, choose, heading}) => {
  assert.equal(button(page.host, "内容を確認する").disabled, true, "nothing chosen, nothing to confirm");
  const boxes = findAll(page.host, node => node.type === "checkbox");
  assert.deepEqual(boxes.map(box => [box.checked, box.disabled]), [[true, true], [false, false]], "the current model is always measured");
  // A model registered while the screen is open, with a name no program knows.
  server.found = {...server.found, candidates: [ORIGIN, B, NEW]};
  choose(B.candidate);
  await press("登録モデルを再検査");
  assert.match(text(), /確認し直しました/);
  assert.equal(document.activeElement, page.host.querySelector(".model-run-again"), "the keyboard stays on the button");
  assert.ok(text().includes(MARKUP), "a name is text");
  assert.equal(page.host.querySelector("img"), null);
  assert.equal(find(page.host, node => node.dataset?.candidate === B.candidate).checked, true, "an unchanged choice is kept");
  choose(NEW.candidate);
  assert.equal(sent("start").length + sent("plan").length, 0, "choosing starts nothing");
  renewToken();
  await press("内容を確認する");
  assert.deepEqual([server.tokens[0], server.tokens.at(-1)], ["synthetic", "renewed"], "the token is read when a request is sent");
  assert.deepEqual(sent("plan"), [{action: "plan", candidates: [B.candidate, NEW.candidate]}]);
  assert.equal(document.activeElement.textContent, "内容を確認する");
  assert.equal(document.activeElement.tagName, "h4");
  const order = page.host.querySelector(".model-run-order");
  assert.equal(order.children.length, 3);
  for (const part of [/100\.00 GiB（必要 5\.00 GiB）/, /32\.00 GiB/, /添付の読み取りを保留/, /元のモデルに戻ります/, /開始後に表示/, /朝5時から7時/, /識別子 bbbbbbbbbbbb/]) assert.match(text(), part);
  await runTimers();
  assert.ok(button(page.host, "比較を開始"), "an update of the state leaves the confirmation open");
  assert.equal(sent("start").length, 0);
  // Two taps are one start.
  const go = button(page.host, "比較を開始");
  server.answer = () => {server.state = running(); return reply({ok: true, run: "1-run"}, true, 202);};
  go.click();
  if (!go.disabled) go.click();
  await settle();
  assert.deepEqual(sent("start"), [{action: "start", run: "1-run", plan: "p-1"}]);
  assert.equal(document.activeElement, heading());
  assert.equal(heading().textContent, "モデルを比較しています");
  for (const part of [/候補 1\/2・架空 b　SQ-6・長文 18\/40件/, /全体 100\/633件/, /通常のAI処理: 保留中/]) assert.match(text(), part);
  assert.equal(page.host.children[1].hidden, true, "no other model operation while it runs");
  // The same nodes are updated: the reader's place and focus stay.
  const stop = button(page.host, "中止して元のモデルに戻す");
  stop.focus();
  server.state = running({condition_done: 19, done: 101});
  await runTimers();
  assert.match(text(), /長文 19\/40件/);
  assert.equal(document.activeElement, stop);
  // Closing the screen or restarting the server changes nothing.
  await open();
  assert.match(text(), /全体 101\/633件/);
  server.state = new Error("synthetic");
  await runTimers();
  assert.match(text(), /処理は続いています/);
  server.state = idle({run: run(DONE), result: RESULT, older: [{run: "0-old", recorded: 1700000000, models: [{position: 0, name: "以前のモデル", short: "abc"}],
    decisions: {extraction: {decision: "keep", reason: "x", positions: []}}}]});
  await runTimers();
  for (const part of [/推薦: 抽出は 架空 b　SQ-6。要約は、人の確認が必要です。使うモデルは変わりません。/, /通常のAI処理は再開しています/, /−?-?50\.0%/, /60件の合計/,
    /人の確認が残る候補/, /未計測/, /以前の比較（1件）/, /以前のモデル/]) assert.match(text(), part);
  assert.equal(page.host.children[1].hidden, false);
  assert.equal(page.host.querySelector("img"), null);
  assert.ok(!findAll(page.host, node => node.tagName === "button").some(node => /採用|削除|ダウンロード/.test(node.textContent)));
  const cell = page.host.querySelector(".model-run-table").querySelectorAll("td")[0];
  assert.ok(cell.dataset.label, "a narrow screen names each value");
  assert.ok(server.posted.every(([, body]) => ["inspect", "plan", "start"].includes(body.action)));
});

const checkUnusableCandidates = () => screen(async ({server, page, text, press}) => {
  server.found = {...server.found, baseline_reason: "baseline_unverified", definitions_broken: true, outdated: ["model_changed"],
    candidates: [B, model("d", {reason: "登録したファイルが見つかりません。", standing: null})]};
  await press("登録モデルを再検査");
  assert.match(text(), /登録したファイルが見つかりません。/);
  assert.match(text(), /candidates\.json/);
  assert.match(page.host.querySelector(".stale-band").textContent, /いまの推薦としては使えません。候補が変更されました。もう一度比べて/);
  const [first, second] = findAll(page.host, node => node.type === "checkbox");
  assert.deepEqual([first.disabled, second.disabled], [false, true]);
  first.checked = true; first.onchange();
  assert.equal(button(page.host, "内容を確認する").disabled, true, "without the current model nothing can be compared");
}, idle({run: run(DONE), result: RESULT}));

const checkUncheckedResult = () => screen(async ({server, page, text, press}) => {
  const band = () => page.host.querySelector(".stale-band");
  assert.equal(band().hidden, true, "everything was compared and nothing had changed");
  server.found = {...server.found, unchecked: ["baseline_changed"]};
  await press("登録モデルを再検査");
  assert.equal(band().hidden, false, "what could not be checked is not shown as current");
  assert.match(band().textContent, /確認できませんでした/);
  server.found = {...server.found, outdated: ["model_changed"]};
  await press("登録モデルを再検査");
  assert.match(band().textContent, /候補が変更されました/);
}, idle({run: run(DONE), result: RESULT}));

const checkResultDuringInspection = () => screen(async ({server, page, press, text}) => {
  const band = () => page.host.querySelector(".stale-band");
  assert.equal(band().hidden, true);
  server.found = {...server.found, result: "2-run"};
  await press("登録モデルを再検査");
  assert.equal(band().hidden, false, "inspecting another report cannot validate the one on screen");
  server.state = idle({run: run({...DONE, run: "2-run"}), result: {...RESULT, run: "2-run"}});
  await runTimers();
  assert.equal(band().hidden, true, "a matching inspection can validate the replacement");
  server.found = new Error("synthetic");
  await press("登録モデルを再検査");
  assert.equal(band().hidden, false, "a failed inspection does not leave the old all-clear in effect");
  assert.match(text(), /登録したモデルを確認できません/);
}, idle({run: run(DONE), result: RESULT}));

const checkSwitchedModel = () => screen(async ({server, page, text, choose, press, sent}) => {
  const band = () => page.host.querySelector(".stale-band");
  assert.equal(band().hidden, true);
  choose(B.candidate);
  await press("内容を確認する");
  await runTimers();
  assert.ok(button(page.host, "比較を開始"), "the same model leaves the confirmation open");
  // The panel saw its switch end between two questions for the state, so both answers say idle.
  const asked = sent("inspect").length;
  let answer;
  server.wait = new Promise(resolve => {answer = resolve;});
  server.state = {...server.state, selected: "inkling"};
  server.found = {...server.found, outdated: ["model_changed"]};
  page.host.children[1].jobEnded();
  await settle();
  assert.equal(band().hidden, false, "unconfirmed until it is checked again");
  assert.match(band().textContent, /確認していません/);
  answer();
  server.wait = null;
  await settle();
  assert.equal(sent("inspect").length, asked + 1);
  assert.match(band().textContent, /いまの推薦としては使えません/);
  assert.equal(find(page.host, node => node.dataset?.candidate === B.candidate).checked, true, "the choice is kept");
  // A switch from the terminal or another tab is seen with the next question.
  server.state = {...server.state, selected: "qwen"};
  server.found = {...server.found, outdated: []};
  await runTimers();
  assert.equal(sent("inspect").length, asked + 2);
  assert.equal(band().hidden, true);
  await runTimers();
  assert.equal(sent("inspect").length, asked + 2, "once for each switch");
}, idle({run: run(DONE), result: RESULT, selected: "qwen"}));

// The harness clicks disabled buttons too, so the attribute is what is checked.
const checkOneRequestAtATime = () => screen(async ({server, page, choose}) => {
  const box = () => find(page.host, node => node.dataset?.candidate === B.candidate);
  const states = () => [button(page.host, "内容を確認する").disabled, button(page.host, "登録モデルを再検査").disabled, box().disabled];
  choose(B.candidate);
  assert.deepEqual(states(), [false, false, false]);
  for (const label of ["登録モデルを再検査", "内容を確認する"]) {
    let answer;
    server.wait = new Promise(resolve => {answer = resolve;});
    server.plan = {error: "candidate_changed"};
    button(page.host, label).click();
    await settle();
    assert.deepEqual(states(), [true, true, true], label);
    answer();
    server.wait = null;
    await settle();
    assert.deepEqual(states(), [false, false, false], `${label}: after the answer`);
    assert.equal(box().checked, true);
  }
});

const checkWhatADecisionSays = () => {
  const said = (extraction, summary) => vm.runInContext("modelRunRecommendation", sandbox)({texts: TEXTS},
    {...RESULT, decisions: {extraction: {positions: [], pending: [], ...extraction}, summary: {positions: [], pending: [], ...summary}}});
  const keep = {decision: "keep", reason: "current_fastest"}, equal = {decision: "equal", reason: "within_margin", positions: [1]};
  const unranked = {decision: "review", reason: "candidate_unranked"};
  assert.match(said(keep, keep), /現行のモデルより速い候補はありません。/);
  assert.match(said(keep, keep), /基準を満たした候補/);
  assert.match(said(equal, keep), /基準を満たした候補/);
  assert.match(said(equal, keep), /5%を超えて速い候補はありません。/);
  assert.doesNotMatch(said(equal, keep), /モデルより速い候補はありません/);
  assert.match(said(unranked, keep), /抽出は、まだ判定できていません。/);
  assert.doesNotMatch(said(unranked, keep), /人の確認/);
  assert.match(said({...unranked, pending: [2]}, keep), /抽出は、人の確認が必要です。/);
  assert.match(said(unranked, {decision: "review", reason: "baseline_review_pending"}), /要約は、人の確認が必要です。抽出は、まだ判定できていません。/);
};

const checkRefusedAndUnknownStart = () => screen(async ({server, page, text, press, sent, choose}) => {
  choose(B.candidate);
  server.plan = {error: "candidate_changed"};
  await press("内容を確認する");
  assert.match(text(), /候補が変わりました。/);
  server.plan = plan;
  await press("内容を確認する");
  for (const lost of lostAnswers()) {
    server.answer = lost;
    await press("比較を開始");
    assert.match(text(), /二重には始まりません/);
    assert.equal(button(page.host, "比較を開始").disabled, false);
  }
  assert.equal(new Set(sent("start").map(body => JSON.stringify(body))).size, 1, "always the same run");
  server.answer = () => reply({error: "plan_changed"}, false, 409);
  await press("比較を開始");
  assert.match(text(), /選び直してください。/);
  assert.equal(button(page.host, "比較を開始").disabled, true);
  await press("選び直す");
  assert.ok(button(page.host, "登録モデルを再検査"));
  assert.equal(document.activeElement, page.host.querySelector("h3"));
  // The answer was lost although the start had arrived: the state tells it.
  choose(B.candidate);
  await press("内容を確認する");
  server.answer = async () => {server.state = running(); throw new TypeError("Failed to fetch");};
  await press("比較を開始");
  assert.match(text(), /全体 100\/633件/);
});

const checkStopWhileReleasing = () => screen(async ({server, page, text, sent}) => {
  assert.match(text(), /メモリが空くのを待っています/);
  assert.equal(button(page.host, "元のモデルに復旧"), null, "a change of model is not a failed way back");
  server.answer = () => {server.state = running({phase: "switching", transition: "releasing", cancel_requested: true}); return reply({ok: true}, true, 202);};
  const stop = button(page.host, "中止して元のモデルに戻す");
  renewToken();
  stop.click(); stop.click();
  await settle();
  assert.deepEqual(server.tokens, ["renewed"]);
  stop.click();
  await settle();
  assert.deepEqual(sent("cancel"), [{action: "cancel", run: "1-run"}]);
  assert.match(text(), /中止を受け付けました/);
  server.state = idle({run: run({phase: "finished", outcome: "stopped", code: "llm_run_cancelled", restored: true})});
  await runTimers();
  assert.match(text(), /比較を中止しました。終わった測定 100件 \/ 予定 633件/);
  assert.match(text(), /通常のAI処理は再開しています/);
}, running({phase: "switching", transition: "releasing"}));

const checkRecoveryAgain = () => screen(async ({server, page, text, press, heading}) => {
  assert.equal(heading().textContent, "元のモデルへの復旧が必要です");
  assert.equal(button(page.host, "比較を開始"), null);
  renewToken();
  await press("元のモデルに復旧");
  assert.deepEqual(server.posted, [["api/ops/model.switch", {target: "recover", confirm: true}]]);
  assert.deepEqual(server.tokens, ["renewed"]);
  server.state = {...server.state, state: "recovering"};
  await runTimers();
  assert.equal(heading().textContent, "元のモデルに復旧しています");
  assert.equal(button(page.host, "元のモデルに復旧"), null);
  server.state = {...server.state, state: "recovery", recovery: {failed: true, reason: "llm_origin_changed"}};
  await runTimers();
  assert.match(text(), /元に戻してから、もう一度復旧してください/);
  assert.match(text(), /--use-qwen --confirm-human --reason/);
  await press("元のモデルに復旧");
  assert.equal(server.posted.length, 2);
  server.state = idle({run: run({phase: "finished", outcome: "unrestored", restored: false})});
  await runTimers();
  assert.match(text(), /その後に復旧しました/);
  assert.ok(button(page.host, "登録モデルを再検査"));
}, {...idle(), state: "recovery", enabled: false, run: run({phase: "switching", interrupted: true, recovery_required: true})});

const checkReasonOfAComparisonThatCouldNotReturn = () => screen(async ({server, page, text, open, press}) => {
  assert.match(text(), /元に戻してから、もう一度復旧してください/);
  assert.match(text(), /--use-qwen --confirm-human --reason/);
  assert.ok(button(page.host, "元のモデルに復旧"));
  // The latest attempt tells more than the comparison did.
  const left = server.state;
  server.state = {...left, recovery: {failed: true, reason: "llm_release_timeout"}};
  await runTimers();
  assert.match(text(), /時間を置いて復旧してください/);
  assert.doesNotMatch(text(), /--use-qwen/);
  await press("元のモデルに復旧");
  server.state = {...left, state: "recovering"};
  await runTimers();
  assert.doesNotMatch(text(), /llm_switch\.py/, "no command beside a recovery at work");
  // A code that is not about the way back is not given as its reason.
  server.state = {...left, run: {...left.run, code: "llm_run_cancelled"}};
  await open();
  assert.match(text(), /戻ったことを確認できませんでした/);
  assert.doesNotMatch(text(), /比較を中止しました/);
  // The record belongs to another run.
  server.state = {...left, run: {...left.run, recovery_required: false}};
  await open();
  assert.match(text(), /比較が途中で止まりました/);
  assert.doesNotMatch(text(), /llm_switch\.py/);
}, {...idle(), state: "recovery", run: run({phase: "finished", outcome: "unrestored", code: "llm_origin_changed", restored: false, recovery_required: true})});

const checkAnotherProcessBegins = () => screen(async ({server, page, text}) => {
  const before = server.panels;
  server.state = idle({state: "busy"});
  await runTimers();
  assert.match(text(), /ほかのモデル操作が進行中です/);
  assert.equal(server.panels, before + 1, "the panel takes back its operations");
  assert.equal(page.host.children[1].hidden, false);
  await runTimers();
  assert.equal(server.panels, before + 1, "once");
});

const checkResultKeptApartFromHistory = () => screen(async ({server, text, open}) => {
  assert.match(text(), /履歴に追加できませんでした。/);
  assert.doesNotMatch(text(), /測り直してください/);
  assert.match(text(), /series --publish 1-run/);
  assert.match(text(), /通常のAI処理は再開しています/);
  assert.match(text(), /推薦: 抽出は/);
  server.state = idle({run: run({...DONE, run: "2-run", published: null}), result: RESULT});
  await open();
  assert.match(text(), /結果をまとめて保存できませんでした/);
  assert.match(text(), /測定記録が壊れているときは、新しい計画で測り直してください。/);
  assert.match(text(), /空き容量/);
  assert.match(text(), /series --publish 2-run/);
  assert.match(text(), /それより前に最後まで測ったもの/);
  server.state = idle({run: run({...DONE, run: "3-run", published: null, publish_code: "llm_run_scoring_changed"}), result: RESULT});
  await open();
  assert.match(text(), /測り直してください。/);
  assert.doesNotMatch(text(), /--publish/, "saving again cannot help");
}, idle({run: run({...DONE, history: "failed"}), result: RESULT}));

const checkClosedToOthers = () => screen(async ({server, text}) => {
  assert.match(text(), /モデルの比較は無効です/);
  assert.equal(server.posted.length, 0, "without permission nothing is inspected");
  assert.match(text(), /当てはまるかは、確認していません/);
}, idle({enabled: false, result: RESULT}));

async function checkLLMStatus() {
  const savedAPI = sandbox.api, active = document.activeElement, hc = vm.runInContext("hc", sandbox), prior = {...hc};
  const at = 1800000000, counts = {responded: 9, failed: 2, not_sent: 3, unknown: 1,
    last_at: at - 10, last_response_at: at - 50};
  let report = {at, local: {at, counts}, endpoint: {last_success: at - 300, down_since: at - 100},
    cloud: {at: at - 7200, counts, providers: {anthropic: counts}}, keys: {anthropic: "saved", openai: "missing"},
    stops: {anthropic: "auth_error"}, policy: {state: "off", providers: [], daily_usd: 0, monthly_usd: 30}};
  let reads = 0;
  try {
    residentSession();
    Object.assign(hc, {enabled: true, readOnly: false, localAI: true, tenantAdmin: true});
    sandbox.api = async path => {
      assert.equal(path, "ops/llm.status");
      reads++;
      if (report instanceof Error) throw report;
      return report;
    };
    const {box, load} = vm.runInContext("llmStatusPanel", sandbox)(() => true);
    await load();
    const text = () => content(box), update = button(box, "稼働状況を更新");
    for (const label of ["応答 9件", "失敗 2件", "未送信 3件", "結果不明 1件", "古い集計", "接続障害の記録",
      "登録済み", "未登録", "認証で停止", "設定で停止", "日 0 USD", "月 30 USD"]) assert.ok(text().includes(label), label);
    assert.doesNotMatch(text(), /応答あり/);
    assert.match(content(box.querySelector(".llm-key-overview")), /Anthropic 登録済み.*OpenAI 未登録/s);
    const [first, second] = box.querySelectorAll(".llm-provider");
    assert.match(content(first), /未送信 3件.*結果不明 1件/s);
    assert.match(content(first), /古い集計（2時間前）/);
    assert.doesNotMatch(content(first), /最終応答/, "a response after publication cannot belong to this sample");
    assert.match(content(second), /通信記録は未取得/);
    assert.doesNotMatch(content(second), /応答 0件/);
    const display = vm.runInContext("llmPolicySummary", sandbox);
    const all = {state: "on", providers: ["anthropic"], routes: ["patient_context"], scope_count: null, excluded_count: 0};
    assert.match(content(display(all)), /MCSの送信範囲.*すべてのチャットルーム/s);
    assert.doesNotMatch(content(display(all)), /除外指定/);
    const except = {...all, excluded_count: 3};
    assert.match(content(display(except)), /除外設定のない全チャットルーム.*除外指定.*部屋ID 3件/s);
    assert.match(content(display({...except, scope_count: 2})), /除外後の2室.*部屋ID 3件/s);
    assert.match(content(display({...all, scope_count: 7})), /指定した7室/);
    assert.match(content(display({...all, scope_count: undefined})), /MCSの送信範囲.*未取得/s);
    const none = {state: "no_scope", providers: [], scope_count: 0, excluded_count: 1};
    assert.match(content(display(none)), /対象なし.*除外指定.*部屋ID 1件/s);
    assert.doesNotMatch(content(display(none)), /MCSの送信範囲|新規処理の用途/);
    assert.match(content(display({...except, scope_count: undefined})), /未取得.*除外指定.*部屋ID 3件/s);
    assert.doesNotMatch(content(display({...all, excluded_count: -1})), /全チャットルーム|すべてのチャットルーム/);
    const uncapped = {state: "cost_limit_required", providers: [], daily_usd: null, monthly_usd: null, window_usd: null};
    assert.match(content(display(uncapped)), /費用上限がなく自動送信を停止.*日 上限なし.*月 上限なし/s);
    assert.match(content(display({...uncapped, state: "on", providers: ["openai"]})), /送信対象あり.*OpenAI.*月 上限なし/s);
    assert.match(content(display({state: "no_key", providers: []})), /利用可能なキーなし/);
    assert.match(content(display({state: "on", providers: ["anthropic"], continuing: ["openai"]})),
      /Anthropic.*開始時の送信先を継続.*OpenAI/s);
    assert.match(content(display({state: "unavailable", providers: [], in_flight_only: ["openai"]})),
      /新規送信先なし.*再開は停止.*実行中の処理に限り.*OpenAI/s);
    report = {...report, policy: all, stops: null, endpoint: {down_since: at - 100, last_success: at + 60},
      cloud: {at, counts, providers: {anthropic: counts}}};
    const refreshing = update.onclick();
    box.querySelector("summary").focus();
    await refreshing;
    assert.equal(document.activeElement, box.querySelector("summary"), "送信設定の見出しで操作を続けられる");
    assert.match(content(box.querySelector("summary")), /停止状況は未取得/);
    assert.doesNotMatch(content(box.querySelector("summary")), /送信対象あり/);
    assert.match(content(box.querySelector(".ai-progress-metric")), /接続障害の記録/);
    assert.doesNotMatch(content(box.querySelector(".ai-progress-metric")), /最終成功|応答あり/);
    assert.match(content(box.querySelector(".llm-provider")), /最終応答/);
    assert.doesNotMatch(content(box.querySelector(".llm-provider")), /古い集計/);
    box.querySelector("details").open = true;
    report = {at, local: {at, counts, partial: true}, cloud: null, stops: null, keys: {}, policy: null};
    await update.onclick();
    assert.equal(box.querySelector("details").open, true);
    assert.equal(document.activeElement, update);
    assert.match(text(), /一部集計/);
    assert.match(text(), /未取得/);
    assert.match(content(box.querySelector(".llm-key-overview")), /Anthropic 未取得.*OpenAI 未取得/s);
    assert.doesNotMatch(text(), /応答 0件|認証で停止/);
    report = new Error(MARKUP);
    await update.onclick();
    assert.match(text(), /稼働状況を取得できません/);
    assert.doesNotMatch(text(), /onerror/);
    hc.tenantAdmin = false;
    await update.onclick();
    assert.equal(reads, 4);
  } finally {
    sandbox.api = savedAPI;
    Object.assign(hc, prior);
    document.activeElement = active;
  }
}

async function checkLLMRegistration() {
  const hc = vm.runInContext("hc", sandbox), prior = {...hc}, active = document.activeElement;
  const original = {reviewAction: sandbox.reviewAction, csrfPost: sandbox.csrfPost, api: sandbox.api};
  let accept = false, key, changed = false, request = 0;
  const calls = [], value = "sk-" + "synthetic";
  const policy = {state: "on", providers: ["openai"], routes: ["patient_context"], daily_usd: 2};
  try {
    residentSession();
    Object.assign(hc, {enabled: true, readOnly: false, localAI: true, tenantAdmin: true, csrf: "test-only"});
    sandbox.api = async () => ({keys: {openai: changed ? "saved" : "missing"}, policy});
    sandbox.reviewAction = async review => {
      assert.match(review.title, /OpenAIのAPIキーを登録/);
      assert.match(review.description, /患者情報が外部へ送られ、費用が発生する場合/);
      assert.match(review.description, /在宅台帳の送信にもMCSと同じ施設確認の条件/);
      assert.match(review.description, /キーの登録に加え、台帳の送信設定と用途ごとの有効化・評価の承認が必要/);
      assert.match(content(review.controls[1]), accept ? /日 上限なし.*月 上限なし/s : /日 2 USD/);
      const controls = review.controls.at(-1);
      key = find(controls, item => item.type === "password");
      assert.ok(key.required && !key.name && !key.value && key.autocomplete === "new-password");
      const feedback = controls.querySelector("small");
      const issues = [];
      key.setCustomValidity = text => issues.push(text);
      for (const [input, expected] of [
        ["sk-ant-" + "synthetic", /Anthropic用/], ["sk-", /先頭部分/],
        ["sk-wrong provider", /空白/], ["sk-" + "x".repeat(4094), /長すぎ/], ["", /接続テストは行いません/],
      ]) {
        key.value = input;
        key.oninput();
        assert.match(content(feedback), expected);
        assert.equal(Boolean(issues.at(-1)), Boolean(input));
      }
      key.value = value;
      key.oninput();
      assert.equal(issues.at(-1), "");
      assert.match(content(feedback), /形式が一致.*未保存・接続未確認/);
      assert.ok(!content(controls).includes(value));
      const confirm = find(controls, item => item.type === "checkbox");
      assert.ok(confirm.required);
      assert.equal(review.collect(), null);
      if (!accept) return null;
      confirm.checked = true;
      return review.collect();
    };
    sandbox.csrfPost = async (path, body, token) => {
      assert.equal(token, "test-only");
      const step = path.split(".").pop();
      calls.push(step);
      const provider = "openai", ticket = "one-review";
      assert.equal(body.provider, provider);
      if (step === "preview") {
        assert.deepEqual(Object.keys(body), ["provider"]);
        return {ok: true, data: {ticket, provider, reason: "register", current: "missing", policy}};
      }
      assert.equal(body.ticket, ticket);
      assert.equal(key.value, "");
      if (step === "save") {
        assert.ok(body.confirm_human === true && body.api_key === value && body.reason === "register");
        if (calls.filter(call => call === "save").length === 1) return {ok: true, data: {provider, state: "rejected"}};
        return {ok: false, unknown: true, data: {}};
      }
      assert.deepEqual(Object.keys(body).sort(), ["provider", "ticket"]);
      if (++request === 1) return {ok: false, status: 403, data: {}};
      changed = request === 3;
      if (changed) {
        // A different control took focus and was detached by the re-read.
        listeners.focusin.at(-1)({type: "focusin", target: new Element("button")});
        document.activeElement = document.body;
      }
      return {ok: true, data: {provider, state: changed ? "saved" : "saving"}};
    };
    const {box, load} = vm.runInContext("llmStatusPanel", sandbox)(() => true);
    await load();
    const register = button(box, "APIキーを登録");
    box.querySelector("details").open = true;
    await register.onclick();
    assert.equal(key.value, "");
    assert.deepEqual(calls, ["preview"]);
    Object.assign(policy, {daily_usd: null, monthly_usd: null, window_usd: null});
    accept = true;
    await Promise.all([register.onclick(), register.onclick()]);
    assert.match(content(box), /保存されませんでした/);
    assert.ok(!register.hidden && !key.value);
    await button(box, "APIキーを登録").onclick();
    assert.match(content(box), /再送せず/);
    const fetchReport = sandbox.api;
    sandbox.api = async () => {throw new Error(MARKUP);};
    await load();
    assert.match(content(box), /OpenAIのAPIキー.*再送せず.*稼働状況を取得できません/s);
    assert.doesNotMatch(content(box), /onerror|送信対象あり/);
    await button(box, "今回の保存結果を確認").onclick();
    assert.match(content(box), /権限かログイン状態が変わりました。画面を開き直してください/);
    await button(box, "今回の保存結果を確認").onclick();
    assert.match(content(box), /まだ保存中/);
    await button(box, "今回の保存結果を確認").onclick();
    assert.equal(document.activeElement, document.body, "a receipt must not take focus back from another action");
    assert.match(content(box), /保存済み・接続未確認/);
    assert.match(content(box), /稼働状況を取得できません/);
    assert.equal(register.hidden, true, "a missing status cannot offer a new write");
    await register.onclick();
    sandbox.api = fetchReport;
    await load();
    assert.equal(box.querySelector("details").open, true);
    assert.equal(register.hidden, false);
    assert.match(content(box), /保存済み・接続未確認/);
    assert.doesNotMatch(content(box), /稼働状況を取得できません/);
    assert.ok(!content(box).includes(value));
    hc.tenantAdmin = false;
    await button(box, "APIキーを変更").onclick();
    assert.deepEqual(calls, ["preview", "preview", "save", "preview", "save", "result", "result", "result"]);
  } finally {
    Object.assign(sandbox, original);
    Object.assign(hc, prior);
    document.activeElement = active;
  }
}

async function checkJevSettings() {
  const hc = vm.runInContext("hc", sandbox), prior = {...hc}, active = document.activeElement;
  const original = {reviewAction: sandbox.reviewAction, csrfPost: sandbox.csrfPost, api: sandbox.api};
  const calls = [], sample = "synthetic-local-only";
  const policy = {state: "no_key", providers: [], jev: {state: "local", daily_requests: 80}};
  let saved = false, enabled = false, accept = false, key;
  try {
    residentSession();
    Object.assign(hc, {enabled: true, readOnly: false, localAI: true, tenantAdmin: true, csrf: "test-only"});
    sandbox.api = async () => ({keys: {jev: saved ? "saved" : "missing"}, enabled: {jev: enabled}, stops: enabled ? {jev: "paused"} : {}, policy});
    sandbox.reviewAction = async review => {
      const controls = review.controls.at(-1), confirm = find(controls, input => input.type === "checkbox");
      assert.ok(confirm.required);
      assert.equal(review.collect(), null);
      if (!saved) {
        assert.match(review.title, /TypeSafe JevのAPIキーを登録/);
        assert.match(review.description, /保存だけでは送信を開始しません/);
        key = find(controls, input => input.type === "password");
        assert.ok(key.required && !key.name && !key.value);
        key.value = "sk-" + sample;
        key.oninput();
        assert.match(content(controls), /他の提供元/);
        key.value = sample;
        key.oninput();
        assert.doesNotMatch(content(controls), /他の提供元|synthetic-local-only/);
      } else {
        assert.match(review.title, /TypeSafe Jevの送信をオン/);
        assert.equal(findAll(controls, input => input.type === "password").length, 0);
        assert.match(content(review.controls[1]), /施設確認が必要.*1日最大80件/s);
        assert.doesNotMatch(review.description, /自動選択/);
      }
      if (!accept) return null;
      confirm.checked = true;
      return review.collect();
    };
    sandbox.csrfPost = async (path, body) => {
      const step = path.split(".").pop(), provider = "jev", ticket = "one-review";
      calls.push(step);
      assert.equal(body.provider, provider);
      if (step === "preview") {
        assert.deepEqual(Object.keys(body).sort(), saved ? ["enabled", "provider"] : ["provider"]);
        if (saved) assert.equal(body.enabled, true);
        return {ok: true, data: {ticket, provider, reason: saved ? "enable" : "register", enabled: saved,
          policy: saved ? {...policy, jev: {...policy.jev, state: "review"}} : policy}};
      }
      assert.equal(body.ticket, ticket);
      assert.equal(key.value, "");
      if (step === "result") {
        assert.deepEqual(Object.keys(body).sort(), ["provider", "ticket"]);
        return {ok: true, data: {provider, state: "saved"}};
      }
      assert.equal(body.confirm_human, true);
      if (!saved) {
        assert.equal(body.api_key, sample);
        saved = true;
        return {ok: true, data: {provider, state: "saved"}};
      }
      assert.deepEqual(Object.keys(body).sort(), ["confirm_human", "provider", "reason", "ticket"]);
      assert.equal(body.reason, "enable");
      enabled = true;
      policy.jev.state = "review";
      return {ok: false, unknown: true, data: {}};
    };
    const {box, load} = vm.runInContext("llmStatusPanel", sandbox)(() => true);
    await load();
    box.querySelector("details").open = true;
    const register = button(box, "APIキーを登録");
    await register.onclick();
    assert.equal(key.value, "");
    accept = true;
    await register.onclick();
    assert.match(content(box), /送信はオフです/);
    // A second administrator can change this provider after registration.
    enabled = true;
    await load();
    assert.ok(!button(box, "送信をオフにする").hidden);
    assert.match(content(box), /保存時の設定と一致しません/);
    assert.match(content(box), /個別設定はオン/);
    assert.match(content(box), /外部AIへの送信は一括停止中/);
    assert.doesNotMatch(content(box), /送信はオフです/);
    enabled = false;
    await load();
    const toggle = button(box, "送信をオンにする");
    await Promise.all([toggle.onclick(), toggle.onclick()]);
    assert.ok(toggle.hidden);
    const build = vm.runInContext("llmStatusPanel", sandbox);
    const again = build(() => true);
    await again.load();
    again.box.querySelector("details").open = true;
    assert.match(content(again.box), /キーを再送せず/);
    assert.ok(!findAll(again.box, child => child.tagName === "BUTTON" && !child.hidden &&
      /送信をオンにする|送信をオフにする|APIキーを変更/.test(child.textContent)).length);
    await button(again.box, "今回の保存結果を確認").onclick();
    assert.match(content(again.box), /送信をオンにしました/);
    assert.ok(!button(again.box, "送信をオフにする").hidden);
    enabled = false;
    await again.load();
    assert.match(content(again.box), /保存時の設定と一致しません/);
    assert.doesNotMatch(content(again.box), /送信をオンにしました/);
    const plan = vm.runInContext("llmPolicySummary", sandbox)({state: "on", providers: ["openai"], routes: ["homecare"]});
    assert.match(content(plan), /OpenAI.*在宅台帳.*用途ごとの有効化と評価の承認が必要/s);
    assert.ok(!content(box).includes(sample));
    assert.deepEqual(calls, ["preview", "preview", "save", "preview", "save", "result"]);
  } finally {
    Object.assign(sandbox, original);
    Object.assign(hc, prior);
    document.activeElement = active;
  }
}

async function checkUnspecifiedSending() {
  const hc = vm.runInContext("hc", sandbox), prior = {...hc}, active = document.activeElement;
  const original = {api: sandbox.api, csrfPost: sandbox.csrfPost, reviewAction: sandbox.reviewAction};
  try {
    residentSession();
    Object.assign(hc, {enabled: true, readOnly: false, localAI: true, tenantAdmin: true, csrf: "test-only"});
    const summary = vm.runInContext("llmPolicySummary", sandbox);
    const cloud = content(summary({state: "no_key"}, {openai: "unspecified"}));
    assert.match(cloud, /患者コンテキストと再解析の送信先なし.*意味解析や在宅台帳.*OpenAI/s);
    assert.doesNotMatch(cloud, /利用可能なキーなし/);
    for (const previous of ["unspecified", "invalid_key"]) {
      const current = previous === "unspecified" ? "saved" : "invalid", provider = "jev";
      let saves = 0;
      const policy = {state: "no_key", jev: {state: "local"}};
      sandbox.api = async () => ({keys: {jev: current}, enabled: {jev: false}, stops: {},
        other_uses: saves ? {} : {jev: previous}, policy: saves ? policy : {...policy, jev: {state: "eligible", scope_count: null}}});
      sandbox.reviewAction = async review => {
        assert.equal(review.fields[0][1], current === "saved" ? "未指定 → オフ" : "キー要確認 → オフ");
        assert.equal(review.collect(), null);
        find(review.controls.at(-1), input => input.type === "checkbox").checked = true;
        return review.collect();
      };
      sandbox.csrfPost = async (path, body) => {
        if (path.endsWith(".preview")) {
          assert.equal(body.enabled, false);
          return {ok: true, data: {provider, current, previous, reason: "disable", enabled: false, ticket: "test", policy}};
        }
        assert.equal(body.reason, "disable");
        assert.equal(body.confirm_human, true);
        saves++;
        return {ok: true, data: {provider, state: "saved"}};
      };
      const {box, load} = sandbox.llmStatusPanel(() => true);
      await load();
      box.querySelector("details").open = true;
      assert.match(content(box), /通常の意味チェックでは送信する場合があります/);
      assert.doesNotMatch(content(box), /送信オフ|このMacで判定/);
      if (current === "saved") assert.match(content(box), /送信設定は未指定.*送信をオンにする/s);
      else assert.doesNotMatch(content(box), /送信設定は未指定|送信をオンにする/);
      await button(box, "送信をオフにする").onclick();
      assert.equal(saves, 1);
      assert.match(content(box), /送信をオフにしました。.*このMacで判定/s);
      assert.doesNotMatch(content(box), /一致しません|未指定|一部で送信/);
    }
  } finally {
    Object.assign(sandbox, original);
    Object.assign(hc, prior);
    document.activeElement = active;
  }
}

async function checkCloudSaveRefreshFocus() {
  const hc = vm.runInContext("hc", sandbox), prior = {...hc}, active = document.activeElement;
  const saved = {api: sandbox.api, csrfPost: sandbox.csrfPost, reviewAction: sandbox.reviewAction};
  try {
    residentSession();
    Object.assign(hc, {enabled: true, readOnly: false, localAI: true, tenantAdmin: true});
    const policy = {state: "off"}, provider = "openai";
    sandbox.reviewAction = async review => {
      find(review.controls.at(-1), node => node.type === "checkbox").checked = true;
      return review.collect();
    };
    sandbox.csrfPost = async path => ({ok: true, data: path.endsWith(".preview")
      ? {provider, policy, ticket: "synthetic", reason: "disable", enabled: false} : {provider, state: "saved"}});
    for (const scenario of ["failed", "saved", "moved", "left"]) {
      let here = true, reply;
      const report = {keys: {openai: "saved"}, enabled: {openai: true}, stops: {}, policy};
      sandbox.api = async () => report;
      const {box, load, update} = sandbox.llmStatusPanel(() => here);
      await load();
      box.querySelector("details").open = true;
      // Native disabled buttons cannot take focus, unlike the default fake DOM.
      const focus = update.focus.bind(update);
      update.focus = () => {if (!update.disabled) focus();};
      sandbox.api = () => new Promise((resolve, reject) => {reply = {resolve, reject};});
      const saving = button(box, "送信をオフにする").onclick();
      await settle();
      assert.equal(update.disabled, true);
      const outside = new Element("button");
      box.querySelector("summary").focus();
      if (scenario === "left") here = false;
      if (!here || scenario === "moved") outside.focus();
      if (scenario === "saved") reply.resolve({...report, enabled: {openai: false}});
      else reply.reject(new Error("合成の通信断"));
      await saving;
      const expected = scenario === "saved" ? box.querySelector("summary") : scenario === "failed" ? update : outside;
      assert.equal(document.activeElement === expected, true, scenario);
      if (scenario === "failed") assert.match(content(box), /送信をオフにしました。.*稼働状況を取得できません/s);
    }
  } finally {
    Object.assign(sandbox, saved);
    Object.assign(hc, prior);
    document.activeElement = active;
  }
}

async function checkPatientProgress() {
  const savedAPI = sandbox.api, active = document.activeElement, hc = vm.runInContext("hc", sandbox);
  const prior = {...hc};
  const patients = {total: 7, paired: 2, unmatched_rooms: 1,
    posts: {complete: 2, pending: 1, held: 1, incomplete: 2, empty: 1},
    context: {published: 3, partial: 1, held: 1, failed: 0, dependency_gap: 1, invalid: 0, in_progress: 1, no_record: 0,
      producers: {local: 1, cloud: 0, mixed: 1, unknown: 1}}};
  const work = {state: "stale", rooms: 11, computed_at: 1799980000, counts: {initial_pending: 6, delta_pending: 3,
    history_pending: 4, audit_pending: 7, failed: 0, complete: 3, invalid: 0}};
  let data = {patients, work, snapshot_at: 1800000000, observed_at: 1800007200}, reads = 0, wait, done;
  const paths = [];
  sandbox.api = async path => {
    paths.push(path);
    reads++;
    if (wait) await wait;
    if (data instanceof Error) throw data;
    return data;
  };
  try {
    residentSession();
    Object.assign(hc, {enabled: true, readOnly: false, localAI: true, tenantAdmin: true});
    const make = vm.runInContext("modelProgressPanel", sandbox);
    let here = true;
    const {box, load} = make(() => here);
    const text = () => content(box);
    await load();
    const update = button(box, "進捗を更新");
    assert.match(text(), /人数は2時間前のデータ/);
    assert.deepEqual(findAll(box, node => node.tagName === "progress").map(node => node.getAttribute("aria-valuetext")),
      ["2 / 7人", "3 / 7人"]);
    for (const label of ["一部公開 1人", "再解析保留 1人", "取得未完了 2人", "ローカル 1人", "両方 1人", "作成元不明 1人",
      "1室は人数に含めていません", "前回の集計が古い", "11室", "根拠の照合待ち", "7室"]) assert.ok(text().includes(label), label);
    box.querySelector("details").open = true;
    wait = new Promise(resolve => {done = resolve;});
    data = {patients: {...patients, posts: null}, work: {state: "missing"}, snapshot_at: 1800000000, observed_at: 1800004800};
    const reloading = update.onclick();
    await update.onclick();
    assert.equal(reads, 2);
    assert.equal(update.getAttribute("aria-busy"), "true");
    done();
    await reloading;
    assert.equal(document.activeElement, update);
    assert.equal(box.querySelector("details").open, true);
    assert.match(text(), /作業集計の記録なし/);
    assert.doesNotMatch(text(), /人数は.*前のデータ/);
    assert.match(text(), /未取得/);
    assert.equal(findAll(box, node => node.tagName === "progress").length, 1);
    data = {patients, work: {...work, state: "fresh"}};
    const openDuringRead = update.onclick();
    box.querySelector("summary").focus();
    await openDuringRead;
    assert.equal(document.activeElement, box.querySelector("summary"));
    assert.equal(box.querySelector("details").open, true);
    assert.match(text(), /根拠の照合待ち/);
    assert.doesNotMatch(text(), /前回の集計が古い/);
    data = new Error(MARKUP);
    const failed = update.onclick();
    box.querySelector("summary").focus();
    await failed;
    assert.equal(document.activeElement, update, "内訳を取得できなければ更新操作に戻る");
    assert.match(text(), /処理状況を取得できません/);
    assert.doesNotMatch(text(), /onerror|解析待ち/);
    data = {patients: {total: 0}, work: null};
    await update.onclick();
    assert.match(text(), /集計対象の患者はいません/);
    assert.doesNotMatch(text(), /0 \/ 0/);
    data = {patients, work};
    const late = update.onclick();
    here = false;
    await late;
    assert.doesNotMatch(text(), /解析待ち 1人/);
    here = true;
    const revoked = update.onclick();
    hc.tenantAdmin = false;
    await revoked;
    assert.doesNotMatch(text(), /解析待ち 1人/);
    const before = reads;
    await make(() => true).load();
    assert.equal(reads, before);
    assert.deepEqual([...new Set(paths)], ["ops/model.progress"]);
  } finally {
    sandbox.api = savedAPI;
    Object.assign(hc, prior);
    document.activeElement = active;
  }
}

async function checkModelPollVisibility() {
  const before = new Set(listeners.visibilitychange), hidden = document.hidden;
  const changed = () => (listeners.visibilitychange || []).filter(f => !before.has(f));
  const hide = value => {document.hidden = value; for (const f of changed()) f();};
  try {
    await screen(async ({server, page}) => {
      assert.equal(server.reads, 1);
      hide(true);
      await runTimers();
      assert.equal(server.reads, 1, "a hidden comparison sends no polls");
      hide(false);
      await runTimers();
      assert.equal(server.reads, 2, "one new read on return");
      page.host.children[1].jobEnded();
      await settle();
      assert.equal(server.reads, 3, "manual refresh replaces the old timer");
      await runTimers();
      assert.equal(server.reads, 4);
      hide(true);
      page.current = false;
      hide(false);
      await runTimers();
      assert.equal(server.reads, 4, "a previous screen stays closed");
      assert.equal(changed().length, 0);
    });
  } finally {document.hidden = hidden;}
}

async function checkModelObservationOrder() {
  const hc = vm.runInContext("hc", sandbox), prior = {...hc};
  const {api, AbortController: controller} = sandbox, pending = [];
  const screen = new AbortController(), current = Object.assign(() => !screen.signal.aborted, {signal: screen.signal});
  try {
    residentSession();
    Object.assign(hc, {enabled: true, readOnly: false, localAI: true, tenantAdmin: true});
    sandbox.AbortController = AbortController;
    sandbox.api = (_path, _params, {signal}) => new Promise((resolve, reject) => pending.push({signal, resolve, reject}));
    const {box, load, update} = sandbox.modelProgressPanel(current);
    const body = box.querySelector(".ai-progress-content");
    const first = load(), second = load(), third = load();
    pending[1].reject(new Error(MARKUP)); await second;
    assert.equal(body.getAttribute("aria-busy"), "true");
    assert.equal(update.disabled, true);
    assert.doesNotMatch(content(body), /取得できません/);
    pending[2].resolve({patients: {total: 0}, work: null}); await third;
    assert.match(content(body), /集計対象の患者はいません/);
    const newest = content(body);
    pending[0].resolve({patients: null, work: null}); await first;
    assert.equal(content(body), newest);
    assert.deepEqual(pending.map(row => row.signal.aborted), [true, true, false]);
    const last = load();
    screen.abort();
    assert.equal(pending[3].signal.aborted, true);
    pending[3].reject(new Error(MARKUP)); await last;
    assert.equal(content(body), newest);
  } finally {
    screen.abort();
    Object.assign(sandbox, {api, AbortController: controller});
    Object.assign(hc, prior);
  }
}

async function checkModelScreenCancellation() {
  const hc = vm.runInContext("hc", sandbox), prior = {...hc}, original = sandbox.api;
  const controller = new AbortController(), current = Object.assign(() => !controller.signal.aborted, {signal: controller.signal});
  const reads = new Map();
  try {
    residentSession();
    Object.assign(hc, {enabled: true, readOnly: false, localAI: true, tenantAdmin: true});
    sandbox.api = (path, args, options) => {
      reads.set(path, options?.signal);
      return new Promise((resolve, reject) => options.signal.addEventListener("abort", () => reject(new Error(MARKUP)), {once: true}));
    };
    const activity = vm.runInContext("llmStatusPanel", sandbox)(current);
    const progress = vm.runInContext("modelProgressPanel", sandbox)(current);
    const models = new Element("div");
    const loading = Promise.all([activity.load(), progress.load(), vm.runInContext("showModelPanels", sandbox)(models, current)]);
    assert.deepEqual([...reads.keys()].sort(), ["ops/llm.status", "ops/model.progress", "ops/model.runs", "ops/model.status"]);
    for (const signal of reads.values()) assert.equal(signal, controller.signal);
    controller.abort();
    await loading;
    for (const host of [activity.box, progress.box, models]) assert.doesNotMatch(content(host), /取得できません|onerror/);
  } finally {
    controller.abort();
    sandbox.api = original;
    Object.assign(hc, prior);
  }
}

async function checkLocalAIEntryDistinctionAndFallbacks() {
  const hc = vm.runInContext("hc", sandbox), prior = {...hc};
  const saved = {api: sandbox.api, csrfPost: sandbox.csrfPost, setScreen: sandbox.setScreen,
    buildAudioOpsPanel: sandbox.buildAudioOpsPanel, ResizeObserver: sandbox.ResizeObserver};
  const screens = [], posts = [];
  const defer = () => {
    let resolve, reject;
    const promise = new Promise((res, rej) => {resolve = res; reject = rej;});
    return {promise, resolve, reject};
  };
  try {
    residentSession();
    Object.assign(hc, {enabled: true, readOnly: false, localAI: true, tenantAdmin: true, staffAdmin: true, officeWide: true, csrf: "tok"});
    sandbox.csrfPost = async (route, body) => {
      posts.push([route, body]);
      return {ok: true, status: 200, data: {candidates: [], registry: {candidates: []}}};
    };
    sandbox.setScreen = (key, options) => screens.push([key, options]);

    // 1) 専用リンクと汎用リンクの遷移先パラメータの区別（設定・録音管理・クラウド確認）
    sandbox.api = async route => {
      if (route === "hc/settings") return {visit_default: 30, settings: {"core.office.name": {module: "core", topic: "事業所情報", label: "事業所名", type: "str", value: "合成薬局", default: "", version: 1}}};
      if (route === "hc/settings-history") return {items: [], more: false};
      if (route === "hc/inference-purposes") return {purposes: []};
      if (route === "hc/office-calendar") return {items: [], weekdays: [], holidays: []};
      if (route === "hc/tags") return {tags: []};
      return {items: []};
    };
    await vm.runInContext("showOfficeSettings()", sandbox);
    button(hc.page, "LLM稼働状況を開く").onclick();
    button(hc.page, "訪問録音の稼働状況・比較・切替を開く").onclick();
    assert.equal(JSON.stringify(screens.slice(0, 2)), JSON.stringify([
      ["office", {section: "local-ai"}],
      ["office", {section: "local-ai", panel: "audio-ops"}],
    ]));
    const cloudCard = vm.runInContext("configSummaryCard", sandbox)({available: true, cloud_llm_budget: {mode: "auto", daily_cost_limit_usd: 40, monthly_cost_limit_usd: 360, default_caps: []}}, []);
    cloudCard.querySelector("button").onclick();
    assert.equal(JSON.stringify(screens.at(-1)), JSON.stringify(["office", {section: "local-ai", panel: "cloud"}]));
    const amPanel = vm.runInContext("buildAudioManagerPanel", sandbox)({});
    button(amPanel, "音声処理の稼働状況").onclick();
    assert.equal(JSON.stringify(screens.at(-1)), JSON.stringify(["office", {section: "local-ai", panel: "audio-ops"}]));
    amPanel.dispose();

    // 2) 読込み順逆転（audio.status 先行・上部パネル遅延）でも録音見出しに着地維持、自動比較/切替/DLは0件
    sandbox.ResizeObserver = class {observe() {} disconnect() {}};
    const dLlm = defer(), dProg = defer(), dStat = defer(), dRuns = defer(), dAudio = defer();
    sandbox.api = route => ({
      "ops/llm.status": dLlm.promise,
      "ops/model.progress": dProg.promise,
      "ops/model.status": dStat.promise,
      "ops/model.runs": dRuns.promise,
      "ops/audio.status": dAudio.promise,
    }[route] || Promise.resolve({}));
    const opening = vm.runInContext('showLocalAI({panel: "audio-ops"})', sandbox);
    dAudio.resolve({at: 1800000000, flags: {recording_enabled: true, transcription_enabled: true}, selected_config: {state: "configured", display_name: "合成A"}, loaded_entity: {state: "idle"}, current_stage: "idle", queue: {}, timestamps: {}, health: {installation_state: "installed", observation_state: "fresh", resources: {state: "measured"}}, switch: {status: "idle"}, aggregates: {}});
    await settle();
    const audioHeading = find(hc.page, n => typeof n.className === "string" && n.className.split(" ").includes("audio-ops"))?.querySelector("h3");
    assert.ok(audioHeading && document.activeElement === audioHeading, "録音パネル見出しへ直接着地");
    let repeatedFocus = 0;
    audioHeading.focus = () => {repeatedFocus++;};
    dLlm.resolve({at: 1800000000, local: {at: 1799999900, counts: {responded: 1, failed: 0, not_sent: 0, unknown: 0}}, cloud: {at: 1799999900, counts: {responded: 0, failed: 0, not_sent: 0, unknown: 0}, providers: {}}, keys: {}, enabled: {}, stops: {}, policy: {state: "auto"}});
    dProg.resolve({patients: {total: 0}, work: null});
    dStat.resolve({enabled: true, active: "qwen", models: {qwen: "合成Qwen"}, metrics: {disk: 1e10, models: 1e10}, job: {state: "idle"}, results: {}});
    dRuns.resolve({enabled: true, state: "idle", current: {name: "合成Qwen"}, models: [], texts: {}});
    await opening;
    assert.equal(document.activeElement, audioHeading, "上部パネル遅延完了後も着地維持");
    assert.equal(repeatedFocus, 0, "他パネルの読込み完了ごとに同じ見出しへ移動しない");
    sandbox.ResizeObserver = saved.ResizeObserver;
    assert.equal(posts.filter(([route, body]) => route === "api/ops/model.switch" || (route === "api/ops/model.runs" && body?.action !== "inspect")).length, 0, "自動比較・切替・DLを行わない");

    // 3) 汎用リンクは先頭のまま着地を奪わない
    document.activeElement = document.body;
    await vm.runInContext("showLocalAI()", sandbox);
    assert.equal(document.activeElement, document.body, "汎用入口は画面先頭のまま");

    // 4) 読込み中に利用者が別操作を始めたら移動を中止
    const d2Llm = defer(), d2Prog = defer(), d2Stat = defer(), d2Runs = defer(), d2Audio = defer();
    sandbox.api = route => ({
      "ops/llm.status": d2Llm.promise,
      "ops/model.progress": d2Prog.promise,
      "ops/model.status": d2Stat.promise,
      "ops/model.runs": d2Runs.promise,
      "ops/audio.status": d2Audio.promise,
    }[route] || Promise.resolve({}));
    const interrupted = vm.runInContext('showLocalAI({panel: "models"})', sandbox);
    const otherBtn = find(hc.page, n => typeof n.className === "string" && n.className.split(" ").includes("tab"));
    for (const fn of [...(listeners.pointerdown || [])]) fn({target: otherBtn});
    otherBtn.focus();
    d2Llm.resolve({at: 1800000000, keys: {}, enabled: {}, stops: {}, policy: {}});
    d2Prog.resolve({patients: {total: 0}, work: null});
    d2Stat.resolve({enabled: true, active: "qwen", models: {qwen: "合成Qwen"}, metrics: {disk: 1e10, models: 1e10}, job: {state: "idle"}, results: {}});
    d2Runs.resolve({enabled: true, state: "idle", current: {name: "合成Qwen"}, models: [], texts: {}});
    d2Audio.resolve({at: 1800000000, flags: {}, selected_config: {}, loaded_entity: {}, queue: {}, timestamps: {}, health: {}, switch: {}, aggregates: {}});
    await interrupted;
    assert.equal(document.activeElement, otherBtn, "利用者操作後は移動を中止してフォーカスを奪わない");

    const otherReads = sandbox.api, lateCloud = defer();
    sandbox.api = route => route === "ops/llm.status" ? lateCloud.promise : otherReads(route);
    const pendingCloud = vm.runInContext('showLocalAI({panel: "cloud"})', sandbox);
    await settle();
    const activity = find(hc.page, n => String(n.className).split(" ").includes("card-llm-status"));
    assert.equal(activity.querySelector("h3") === document.activeElement, false);
    lateCloud.resolve({at: 1800000000, keys: {}, enabled: {}, stops: {}, policy: {}});
    await pendingCloud;
    const providers = activity.querySelector(".llm-provider-details");
    assert.equal(providers.open, true);
    assert.equal(document.activeElement === providers.querySelector("summary"), true);
    sandbox.api = route => route === "ops/llm.status" ? Promise.reject(new Error("合成の通信断")) : otherReads(route);
    await vm.runInContext('showLocalAI({panel: "cloud"})', sandbox);
    assert.match(content(hc.page), /クラウドLLMの送信先と上限を表示できませんでした/);
    button(hc.page, "事業所の設定に戻る").onclick();
    assert.equal(JSON.stringify(screens.at(-1)), JSON.stringify(["office", {section: "settings"}]));
    const missed = vm.runInContext('showLocalAI({panel: "cloud"})', sandbox);
    const moved = find(hc.page, n => String(n.className).split(" ").includes("tab"));
    for (const fn of [...(listeners.wheel || [])]) fn({type: "wheel", target: moved});
    moved.focus();
    await missed;
    assert.equal(document.activeElement, moved);
    assert.ok(button(hc.page, "事業所の設定に戻る"), "移動を中止しても取得失敗の案内を残す");
    sandbox.api = otherReads;
    await button(hc.page, "稼働状況を更新").onclick();
    assert.ok(hc.page.querySelector(".llm-provider-details"));
    assert.doesNotMatch(content(hc.page), /クラウドLLMの送信先と上限を表示できませんでした/);
    assert.equal(button(hc.page, "事業所の設定に戻る"), null);
    assert.deepEqual(posts.filter(([route, body]) =>
      !["api/ops/audio.runs", "api/ops/model.runs"].includes(route) || body?.action !== "inspect"), []);
    sandbox.api = otherReads;

    // 5) 対象消失時は理由と設定への復帰を表示
    sandbox.buildAudioOpsPanel = undefined;
    await vm.runInContext('showLocalAI({panel: "audio-ops"})', sandbox);
    assert.match(content(hc.page), /訪問録音の稼働状況・比較・切替を表示できません/);
    assert.ok(button(hc.page, "事業所の設定に戻る"));

    // 6) 権限なし（事務・非管理者）は設定画面へフォールバックし理由を表示
    sandbox.buildAudioOpsPanel = saved.buildAudioOpsPanel;
    hc.tenantAdmin = false;
    hc.staffAdmin = false;
    sandbox.api = async route => {
      if (route === "hc/settings") return {visit_default: 30, settings: {"core.office.name": {module: "core", topic: "事業所情報", label: "事業所名", type: "str", value: "合成薬局", default: "", version: 1}}};
      if (route === "hc/inference-purposes") return {purposes: []};
      if (route === "hc/office-calendar") return {items: [], weekdays: [], holidays: []};
      if (route === "hc/tags") return {tags: []};
      return {items: []};
    };
    await vm.runInContext('showOffice({section: "local-ai", panel: "audio-ops"})', sandbox);
    assert.equal(hc.officeSection, "settings");
    assert.match(content(hc.page), /訪問録音の稼働状況・比較・切替を表示できません.*管理者の権限/);
  } finally {
    Object.assign(sandbox, saved);
    Object.assign(hc, prior);
  }
}

module.exports = [
  collected("LLM稼働状況: 専用入口の直接着地・逆順耐性・別操作中止・権限なしと対象消失の復帰", checkLocalAIEntryDistinctionAndFallbacks),
  collected("LLM稼働状況: 更新が重なっても最新の応答と読込状態だけを反映", checkModelObservationOrder),
  collected("LLM稼働状況: 画面を離れたら4つの読み込みを中止", checkModelScreenCancellation),
  collected("LLM稼働状況: 非表示・再表示・手動更新と画面離脱で定期通信を重ねない", checkModelPollVisibility),
  collected("LLM稼働状況: 通信と設定・集計失敗・停止を区別", checkLLMStatus),
  collected("LLM稼働状況: APIキーの登録確認と応答不明時の結果照会", checkLLMRegistration),
  collected("LLM稼働状況: Jevの初回登録・送信切替と結果確認", checkJevSettings),
  collected("LLM稼働状況: 送信未指定と要確認のキーを直接停止", checkUnspecifiedSending),
  collected("LLM稼働状況: 送信設定を保存した後の再取得とフォーカスの復帰", checkCloudSaveRefreshFocus),
  collected("ローカルAI: 患者単位の解析・公開と部屋単位の作業", checkPatientProgress),
  collected("ローカルAI: 選択から結果まで", checkChooseConfirmFollowRead),
  collected("ローカルAI: 使えない候補の理由", checkUnusableCandidates),
  collected("ローカルAI: 確認できなかった結果", checkUncheckedResult),
  collected("ローカルAI: 再検査中の結果の入れ替わりと通信失敗", checkResultDuringInspection),
  collected("ローカルAI: 切替後の結果の再照合", checkSwitchedModel),
  collected("ローカルAI: 再検査と計画を重ねない", checkOneRequestAtATime),
  collected("ローカルAI: 推薦の一文", checkWhatADecisionSays),
  collected("ローカルAI: 開始の拒否と通信不明", checkRefusedAndUnknownStart),
  collected("ローカルAI: 解放待ちの中止と連打", checkStopWhileReleasing),
  collected("ローカルAI: 復帰失敗からの再復旧", checkRecoveryAgain),
  collected("ローカルAI: 比較の終わりに戻せなかった理由", checkReasonOfAComparisonThatCouldNotReturn),
  collected("ローカルAI: 別のプロセスの操作が始まったとき", checkAnotherProcessBegins),
  collected("ローカルAI: 結果の保存と履歴の失敗", checkResultKeptApartFromHistory),
  collected("ローカルAI: 許可がないとき", checkClosedToOthers),
];
