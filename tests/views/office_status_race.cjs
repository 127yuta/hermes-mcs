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
  api: () => new Promise((resolve, reject) => requests.push({resolve, reject})),
  setTimeout: callback => timers.push(callback)
};
vm.runInNewContext(fs.readFileSync("mcs/views/local_chat/office_status.js", "utf8"), context);
const load = panel => context.loadModelPanel(panel, () => true);
const status = active => ({active, job: {state: "running", target: active}, metrics: {}, results: {}});
async function check() {
  const panel = el("div"), other = el("div");
  const first = load(panel), second = load(panel), independent = load(other);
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
}
check().catch(error => { console.error(error); process.exitCode = 1; });
