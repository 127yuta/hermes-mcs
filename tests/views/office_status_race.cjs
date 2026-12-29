const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const requests = [], timers = [];
function el(tag, text, cls, ...children) {
  return {tag, text, children, isConnected: true, setAttribute() {},
    append(...nodes) { this.children.push(...nodes); },
    replaceChildren(...nodes) { this.children = nodes; },
    contains(node) { return this === node || this.children.some(c => c.contains(node)); }};
}
const context = {
  el, card: (_, blocks) => el("card", null, null, ...blocks), kv: () => el("dl"),
  api: (_kind, _params, opts = {}) => new Promise((resolve, reject) => requests.push({resolve, reject, signal: opts?.signal || null})),
  document: {hidden: false}, clearTimeout() {},
  setTimeout: callback => timers.push(callback),
  AbortController,
};
vm.createContext(context);
const kit = fs.readFileSync("mcs/views/local_chat/ui_kit.js", "utf8");
const srStart = kit.indexOf("function sectionRuntime(");
assert.ok(srStart >= 0, "sectionRuntime not found in ui_kit.js");
vm.runInContext(kit.slice(srStart, kit.indexOf("\n}", srStart) + 2), context);
for (const file of ["model_runs.js", "office_screens.js", "office_status.js"]) {
  vm.runInContext(fs.readFileSync("mcs/views/local_chat/" + file, "utf8"), context);
}
const load = panel => context.loadModelPanel(panel, () => true);
const status = active => ({active, job: {state: "running", target: active}, metrics: {}, results: {}});
async function check() {
  const panel = el("div"), other = el("div");
  const first = load(panel), second = load(panel), independent = load(other);
  assert.equal(requests[0].signal?.aborted, true, "overlapping loadModelPanel aborts superseded signal via sectionRuntime");
  assert.equal(requests[1].signal?.aborted, false, "latest loadModelPanel keeps its signal active");
  assert.equal(requests[2].signal?.aborted, false, "independent panel keeps its own signal active");
  requests[1].resolve(status("inkling"));
  requests[2].resolve(status("qwen"));
  await Promise.all([second, independent]);
  const card = panel.children[0];
  assert.ok(card && other.children[0]);
  requests[0].resolve(status("qwen"));
  await first;
  assert.equal(panel.children[0], card);
  assert.equal(timers.length, 2);
  const refresh = card.children.find(c => c.tag === "div").children[0];
  const slow = refresh.onclick(), fast = refresh.onclick();
  timers[0]();
  assert.equal(requests.length, 5);
  requests[4].resolve(status("qwen"));
  await fast;
  const updated = panel.children[0];
  assert.notEqual(updated, card);
  requests[3].reject(new Error());
  await slow;
  assert.equal(panel.children[0], updated);
  timers[2]();
  assert.equal(requests.length, 6);
  requests[5].reject(new Error());
  await new Promise(resolve => setImmediate(resolve));
  assert.match(panel.children[0].text, /取得できません/);
  const ready = load(panel);
  requests[6].resolve({...status("qwen"), job: {state: "idle"}, enabled: true,
    metrics: {disk: 6e9, models: 6e9}, preset: "strata"});
  await ready;
  const controls = panel.children[0].children.find(c => c.tag === "div");
  controls.children.find(c => c.text === "strata に切替").onclick();
  assert.match(controls.children[0].text, /strata/);
  context.hc = {csrf: "synthetic"};
  let posted;
  context.csrfPost = async (_, body) => { posted = body; return {ok: false}; };
  await controls.children[1].onclick();
  assert.deepEqual({...posted}, {target: "inkling", confirm: true, preset: "strata"});
  const labels = async extra => {
    const shown = el("div"), done = load(shown);
    requests.at(-1).resolve({...status("qwen"), job: {state: "idle"}, enabled: true, ...extra});
    await done;
    const [note, , buttons] = shown.children[0].children;
    return [note.text, ...buttons.children.slice(1, 3).map(c => c.text)];
  };
  assert.deepEqual(await labels({models: {qwen: "Qwen3.6-35B-A3B", inkling: "Inkling-2-Mini"}}),
    ["Qwen3.6 35B A3B", "Qwen3.6 35B A3B に切替", "Inkling 2 Mini に切替"]);
  assert.deepEqual(await labels({}), ["Qwen", "Qwen に切替", "Inkling に切替"]);
  const noted = async (reason, extra, target = "auto") =>
    (await labels({job: {state: "busy", target, reason}, ...extra}))[0];
  const reasons = {llm_operation_busy: /進行中.*終わってから/, llm_update_pending: /mcs update status/,
    llm_ocr_running: /添付ファイルの読み取り中/, llm_operation_unverifiable: /所有者と更新の状態/};
  for (const [reason, text] of Object.entries(reasons)) {
    for (const target of ["auto", "inkling", "check"]) assert.match(await noted(reason, {}, target), text);
    const recovery = await noted(reason, {recovery: true}, "recover");
    assert.match(recovery, /復帰を確認できません/);
    assert.match(recovery, text);
    assert.doesNotMatch(recovery, /llm_/);
  }
  const unknown = await noted("llm_not_known_here", {});
  assert.doesNotMatch(unknown, /処理中|llm_/);
  // Every reason the server can hand over. The two unfinished records are told by data.recovery and data.pending.
  const codes = JSON.parse(process.env.MCS_LLM_REASONS)
    .filter(code => !["llm_recovery_required", "llm_switch_incomplete"].includes(code));
  assert.ok(codes.length > Object.keys(reasons).length);
  const texts = await Promise.all(codes.map(code => noted(code, {})));
  assert.equal(new Set([...texts, unknown]).size, codes.length + 1);
  for (const [index, code] of codes.entries()) {
    assert.doesNotMatch(texts[index], /llm_/);
    assert.ok((await noted(code, {recovery: true}, "recover")).endsWith(texts[index]));
  }
  assert.match(await noted("llm_reload_pending", {}), /install\.sh/);
  assert.equal(await noted(undefined, {}, "inkling"), "処理中のため切替を見送りました。");
  // Without the permission to switch, the way back alone is offered.
  const offered = async extra => {
    const shown = el("div"), done = load(shown);
    requests.at(-1).resolve({...status("qwen"), job: {state: "idle"}, enabled: false, benchmark: false, ...extra});
    await done;
    return shown.children[0].children.find(c => c.tag === "div").children.filter(c => c.tag === "button").map(c => c.text);
  };
  assert.equal((await offered({recovery: false})).length, 1);
  const back = await offered({recovery: true});
  assert.equal(back.length, 2);
  assert.match(back[1], /復旧|復帰/);
  // Another process is at work: say so and offer nothing that would be refused, also with every permission.
  const every = {enabled: true, benchmark: true, profiles: ["inkling", "strata"], preset: "inkling",
    metrics: {disk: 6e9, models: 6e9}};
  const screen = async extra => {
    const shown = el("div"), waiting = timers.length, done = load(shown);
    requests.at(-1).resolve({...status("qwen"), job: {state: "idle"}, ...every, ...extra});
    await done;
    const nodes = shown.children[0].children, all = node => [node, ...node.children.filter(c => c?.tag).flatMap(all)];
    return {note: nodes[0].text, asksAgain: timers.length > waiting,
      controls: nodes.flatMap(all).filter(c => ["button", "select"].includes(c.tag)).map(c => c.text || c.tag)};
  };
  assert.ok((await screen({busy: false})).controls.length > 5);
  for (const extra of [{}, {pending: true}, {job: {state: "failed", target: "auto", reason: "llm_start_failed"}}]) {
    const other = await screen({busy: true, recovery: false, ...extra});
    assert.match(other.note, /ほかのモデル操作が進行中です。通常のAI処理は保留中/);
    assert.deepEqual(other.controls, ["更新"]);
    assert.ok(other.asksAgain, "the end of the other operation is noticed");
  }
  // This server's own comparison keeps its progress and the way to stop it.
  const own = await screen({busy: true, job: {state: "running", target: "auto", id: "1", stage: "qwen", done: 1, total: 2}});
  assert.match(own.note, /比較中.*1 \/ 2件完了/);
  assert.deepEqual(own.controls, ["更新", "比較を中止して元に戻す"]);
  // The end of an operation is told once, however often the panel is read afterwards.
  const followed = el("div");
  let ended = 0;
  followed.jobEnded = () => {ended++;};
  for (const [state, times] of [["idle", 0], ["running", 0], ["running", 0], ["ready", 1], ["ready", 1]]) {
    const done = load(followed);
    requests.at(-1).resolve({...status("inkling"), job: {state, target: "inkling"}});
    await done;
    assert.equal(ended, times, state);
  }
}
process.exitCode = 1;
check().then(() => { process.exitCode = 0; }, error => { console.error(error); });
