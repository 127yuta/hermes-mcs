import assert from "node:assert/strict";
import {EventEmitter} from "node:events";
import {readFileSync} from "node:fs";
import test from "node:test";
import vm from "node:vm";
import {assetName, chatLabels, explain, observe, shows} from "./exercise.mjs";
import {fromFiles} from "./site.mjs";
import {release} from "./site_fixture.test.mjs";

const site = fromFiles(release()), home = "https://demo.invalid/hermes-mcs/";
const map = [...site.assets.keys()].find(name => site.role(name) === "map");

function watched(...sites) {
  const context = Object.assign(new EventEmitter(), {setDefaultTimeout() {}});
  const seen = observe(context, home, ...sites);
  const request = (url, method = "GET") => context.emit("request", {url: () => url, method: () => method});
  return {context, seen, request};
}

test("a screen is expected from the release that introduced it", () => {
  assert.deepEqual(["v1.5.1", "v1.5.2", "v1.10.0", "HEAD"].map(tag => shows("search", tag)), [false, true, true, true]);
  assert.deepEqual(["v1.5.1", "v1.5.2", "HEAD"].map(tag => shows("narrowLayout", tag)), [false, true, true]);
  assert.deepEqual(["v1.5.2", "v1.5.3", "v1.10.0", "HEAD"].map(tag => shows("mcsChat", tag)), [false, true, true, true]);
  assert.deepEqual(["v1.5.1", "v1.5.2", "HEAD"].map(tag => shows("conversation", tag)), [false, true, true]);
});

test("the compact chat button keeps its full accessible name and the heading follows the release", () => {
  const previous = chatLabels("v1.5.2");
  assert.match("チャット", previous.button);
  assert.doesNotMatch("MCS チャット", previous.button);
  assert.doesNotMatch("MCSチャット", previous.button);
  assert.equal(previous.heading, "チャット");

  for (const release of ["v1.5.3", "HEAD"]) {
    const chat = chatLabels(release);
    assert.match("MCS チャット", chat.button);
    assert.match("MCSチャット", chat.button);
    for (const other of ["チャット", "MCS", "MCSチャットで投稿を見る"]) assert.doesNotMatch(other, chat.button);
    assert.equal(chat.heading, "MCSチャット");
  }
});

test("only plain requests for published files have a name", () => {
  assert.equal(assetName(home, home, site), "index.html");
  assert.equal(assetName(home + map, home, site), map);
  for (const url of [home + map + "?q=1", home + "_headers", home + "api/session", home + "none.js", "https://demo.invalid/" + map,
    "https://other.invalid/hermes-mcs/" + map]) assert.equal(assetName(url, home, site), null, url);
});

test("other addresses and methods are counted as problems without keeping what was sent", () => {
  const {seen, request} = watched(site);
  request(home + map);
  request("blob:https://demo.invalid/1");
  assert.deepEqual([seen.errors, seen.requests("map"), seen.requests("seed")], [[], 1, 0]);
  request(home + "?name=synthetic-marker");
  request("https://other.invalid/synthetic-marker");
  request(home, "POST");
  assert.equal(seen.errors.length, 3);
  assert(!seen.errors.join().includes("synthetic-marker"));
});

test("a browser can use two releases during an update", () => {
  const next = fromFiles(release({contents: {map: "new roads"}})), {seen, request} = watched(site, next);
  request(home + map);
  request(home + [...next.assets.keys()].find(name => next.role(name) === "map"));
  assert.deepEqual([seen.errors, seen.requests("map")], [[], 2]);
});

test("refused answers and lost connections are noted, cancelled or blocked or third-party ones are not", () => {
  const failed = (url, errorText) => ({url: () => url, failure: () => ({errorText})});
  for (const [event, value, expected] of [
    ["response", {status: () => 200}, false],
    ["response", {status: () => 404}, false],
    ["response", {status: () => 403}, true],
    ["response", {status: () => 503}, true],
    ["requestfailed", failed(home + map, "net::ERR_ABORTED"), false],
    ["requestfailed", failed(home + map, "net::ERR_CONNECTION_RESET"), true],
    ["requestfailed", failed(home + map, "net::ERR_BLOCKED_BY_CSP"), false],
    ["requestfailed", failed(home + map, "net::ERR_BLOCKED_BY_CLIENT"), false],
    ["requestfailed", failed(home + map, "net::ERR_BLOCKED_BY_RESPONSE"), false],
    ["requestfailed", failed("https://other.invalid/leak.js", "net::ERR_CONNECTION_RESET"), false],
    ["requestfailed", failed(home + "api/session", "net::ERR_CONNECTION_RESET"), false],
  ]) {
    const {context, seen} = watched(site);
    context.emit(event, value);
    assert.equal(seen.interrupted, expected, `${event}:${value.failure?.().errorText ?? value.status?.()}`);
  }
});

function demoPage(paths = []) {
  const element = () => ({
    hidden: false, disabled: false, open: false, textContent: "", returnValue: "",
    dataset: {},
    classList: {toggle() {}},
    setAttribute() {},
    addEventListener() {},
    focus() {},
    querySelector: () => ({textContent: ""}),
    querySelectorAll: () => [],
    showModal() { this.open = true; },
    close() { this.open = false; },
    getBoundingClientRect: () => ({bottom: 0}),
  });
  const ids = Object.fromEntries(["demo-welcome", "demo-status", "demo-start", "demo-confirm", "demo-help", "demo-reset",
    "demo-retry", "demo-open", "demo-close", "demo-notice", "demo-notice-text", "demo-notice-action", "demo-notice-close", "demo-map",
    "demo-course", "demo-guide", "demo-hint", "demo-prev", "demo-next", "demo-pause", "demo-omitted", "demo-download"]
    .map(id => [id, element()]));
  const choices = Object.fromEntries(paths.map(path => [path,
    {...element(), dataset: {path}, querySelector: () => ({textContent: path})}]));
  ids["demo-start"].querySelectorAll = () => Object.values(choices);
  const listeners = new Map(), sent = [], counts = {reloads: 0, terminated: 0}, clock = {now: 0, tick: null};
  let worker;
  class FakeWorker {
    constructor() { worker = this; }
    postMessage(message) { sent.push(message); }
    terminate() { counts.terminated++; }
  }
  const sandbox = {
    URL, Headers, Response, Uint8Array, atob, setTimeout: () => 1, clearTimeout() {},
    setInterval: fn => { clock.tick = fn; return 1; }, clearInterval() { clock.tick = null; },
    performance: {now: () => clock.now}, requestAnimationFrame: fn => { fn(); return 1; }, cancelAnimationFrame() {},
    Worker: FakeWorker,
    location: {href: "https://demo.invalid/hermes-mcs/", hash: "", search: "", reload() { counts.reloads++; }},
    history: {replaceState() {}},
    addEventListener(type, fn) { (listeners.get(type) ?? listeners.set(type, []).get(type)).push(fn); },
    document: {
      currentScript: {src: "https://demo.invalid/hermes-mcs/assets/shell/demo.js", dataset: {worker: "worker.js", manifest: "manifest.json"}},
      getElementById: id => ids[id],
      querySelector: selector => selector === ".demo-bar" ? element() : {href: ""},
      querySelectorAll: () => [],
      addEventListener() {},
    },
  };
  sandbox.globalThis = sandbox;
  const context = vm.createContext(sandbox);
  vm.runInContext(readFileSync(new URL("./demo.js", import.meta.url), "utf8"), context);
  const at = ms => { clock.now = ms; clock.tick?.(); };
  return {ids, choices, listeners, sent, counts, clock, at, worker, fetch: vm.runInContext("fetch", context)};
}

test("a board without replay data keeps free use and prescription history, and retries maps only on demand", async () => {
  const {ids, choices, listeners, sent, worker, fetch} = demoPage(["conversation", "admission", "qr", "rx", "memo"]);
  const example = {qr_practice_unavailable: "qr_reader_unavailable", conversation_unavailable: "transcription"};
  worker.onmessage({data: {type: "ready", actor: 1, example, mapBytes: 16000000}});
  const chats = fetch("api/chats");
  await new Promise(setImmediate);
  worker.onmessage({data: {type: "response", id: sent.at(-1).id, result: {status: 200, body: "{}"}}});
  assert.equal((await chats).status, 200);
  for (const name of ["qr", "admission", "conversation"]) {
    assert(choices[name].hidden && choices[name].disabled);
    assert(ids["demo-omitted"].textContent.includes(name));
  }
  assert.match(ids["demo-omitted"].textContent, /処方箋とお薬手帳/);
  for (const name of ["rx", "memo"]) assert(!choices[name].hidden && !choices[name].disabled);
  assert(!ids["demo-open"].hidden);
  ids["demo-open"].onclick();
  assert(!ids["demo-welcome"].open);
  worker.onmessage({data: {type: "map", state: "failed", reason: "network"}});
  assert.match(ids["demo-notice-text"].textContent, /約16 MB.*予定とメモは使えます/);
  for (const show of listeners.get("pageshow")) show({persisted: true});
  ids["demo-help"].onclick();
  assert(!choices.memo.disabled);
  assert(!sent.some(message => message.type === "map"));
  ids["demo-open"].onclick();
  ids["demo-notice-action"].onclick();
  assert.equal(sent.filter(message => message.type === "map").length, 1);
});

test("pageshow with persisted true shows the stopped screen when the worker is gone", () => {
  const {ids, listeners, counts} = demoPage();
  const pageshow = event => { for (const fn of listeners.get("pageshow") ?? []) fn(event); };

  ids["demo-welcome"].close();
  ids["demo-retry"].hidden = true;
  ids["demo-open"].hidden = false;
  pageshow({persisted: true});
  assert.equal(ids["demo-welcome"].open, false);
  assert.equal(ids["demo-retry"].hidden, true);

  ids["demo-confirm"].returnValue = "reset";
  ids["demo-confirm"].onclose();
  assert.deepEqual([counts.terminated, counts.reloads], [1, 1]);

  pageshow({persisted: false});
  assert.equal(ids["demo-welcome"].open, false);

  pageshow({persisted: true});
  assert.equal(ids["demo-welcome"].open, true);
  assert.equal(ids["demo-status"].hidden, false);
  assert.match(ids["demo-status"].textContent, /体験版が止まりました/);
  assert.equal(ids["demo-retry"].hidden, false);
  assert.equal(ids["demo-open"].hidden, true);
});

test("a worker that stops answering ends the wait instead of hanging the page", async () => {
  const {ids, sent, clock, at, worker, fetch} = demoPage();
  ids["demo-welcome"].close();
  worker.onmessage({data: {type: "ready", actor: "synthetic"}});
  const settled = request => request.then(response => response.status, error => error.message);

  const first = settled(fetch("api/today"));
  await new Promise(setImmediate);
  assert.equal(sent.at(-1).type, "request");
  at(10000);
  assert.equal(sent.at(-1).type, "ping");
  worker.onmessage({data: {type: "pong"}});
  worker.onmessage({data: {type: "response", id: sent.at(-2).id, result: {status: 200, headers: {}, body: "{}"}}});
  assert.equal(await first, 200);
  at(20000);
  assert.equal(clock.tick, null);

  const second = settled(fetch("api/today"));
  await new Promise(setImmediate);
  at(30000);
  assert.equal(sent.at(-1).type, "ping");
  // A throttled background tab ticks late. The worker gets another chance once the page runs again.
  at(200000);
  assert.equal(ids["demo-welcome"].open, false);
  for (let ms = 210000; ms <= 260000; ms += 10000) at(ms);
  assert.equal(ids["demo-welcome"].open, false);
  at(270000);
  assert.equal(ids["demo-welcome"].open, true);
  assert.match(ids["demo-status"].textContent, /体験版が止まりました/);
  assert.equal(await second, "demo_stopped");
  assert.equal(clock.tick, null);
});

test("a failure names the action and numbers, but not addresses or typed text", () => {
  const error = new Error("page.goto: failed at https://demo.invalid/x\nCall log:\n  fill(\"synthetic-marker\")");
  error.step = "saveMemo";
  const text = explain(error);
  assert.match(text, /^saveMemo \/ page\.goto: failed at \(URL\) \/ exercise\.test\.mjs:\d+$/);
  try { assert.equal(3, 4, "wrong number of prescriptions"); } catch (failure) {
    assert.match(explain(failure), /^wrong number of prescriptions \(3、期待 4\)/);
  }
});
