import assert from "node:assert/strict";
import {EventEmitter} from "node:events";
import {readFileSync} from "node:fs";
import test from "node:test";
import vm from "node:vm";
import {assetName, explain, observe, shows} from "./exercise.mjs";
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

test("pageshow with persisted true shows the stopped screen when the worker is gone", () => {
  const element = () => ({
    hidden: false, disabled: false, open: false, textContent: "", returnValue: "",
    dataset: {},
    classList: {toggle() {}},
    setAttribute() {},
    addEventListener() {},
    querySelector: () => ({textContent: ""}),
    querySelectorAll: () => [],
    showModal() { this.open = true; },
    close() { this.open = false; },
    getBoundingClientRect: () => ({bottom: 0}),
  });
  const ids = Object.fromEntries(["demo-welcome", "demo-status", "demo-start", "demo-confirm", "demo-help", "demo-reset",
    "demo-retry", "demo-open", "demo-close", "demo-notice", "demo-notice-action", "demo-notice-close", "demo-map"]
    .map(id => [id, element()]));
  const listeners = new Map();
  let reloads = 0, terminated = 0;
  class FakeWorker {
    postMessage() {}
    terminate() { terminated++; }
  }
  const sandbox = {
    URL, Headers, Response, Uint8Array, atob, setTimeout: () => 1, clearTimeout() {},
    Worker: FakeWorker,
    location: {href: "https://demo.invalid/hermes-mcs/", hash: "", search: "", reload() { reloads++; }},
    history: {replaceState() {}},
    addEventListener(type, fn) { (listeners.get(type) ?? listeners.set(type, []).get(type)).push(fn); },
    document: {
      currentScript: {src: "https://demo.invalid/hermes-mcs/assets/shell/demo.js", dataset: {worker: "worker.js", manifest: "manifest.json"}},
      getElementById: id => ids[id],
      querySelector: () => ({href: ""}),
      querySelectorAll: () => [],
      addEventListener() {},
    },
  };
  sandbox.globalThis = sandbox;
  vm.runInNewContext(readFileSync(new URL("./demo.js", import.meta.url), "utf8"), sandbox);
  const pageshow = event => { for (const fn of listeners.get("pageshow") ?? []) fn(event); };

  ids["demo-welcome"].close();
  ids["demo-retry"].hidden = true;
  ids["demo-open"].hidden = false;
  pageshow({persisted: true});
  assert.equal(ids["demo-welcome"].open, false);
  assert.equal(ids["demo-retry"].hidden, true);

  ids["demo-confirm"].returnValue = "reset";
  ids["demo-confirm"].onclose();
  assert.deepEqual([terminated, reloads], [1, 1]);

  pageshow({persisted: false});
  assert.equal(ids["demo-welcome"].open, false);

  pageshow({persisted: true});
  assert.equal(ids["demo-welcome"].open, true);
  assert.equal(ids["demo-status"].hidden, false);
  assert.match(ids["demo-status"].textContent, /体験版が止まりました/);
  assert.equal(ids["demo-retry"].hidden, false);
  assert.equal(ids["demo-open"].hidden, true);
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
