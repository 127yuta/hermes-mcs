import assert from "node:assert/strict";
import test from "node:test";
import {navigateAndObserve, observation, observeStartup} from "./measure_probe.mjs";

test("an interrupted reload cannot reuse timings from the previous document", async () => {
  for (const [name, expected] of [["TimeoutError", "navigation_timeout"], ["Error", "navigation_failed"]]) {
    const row = await navigateAndObserve(null, async () => {throw Object.assign(new Error(), {name});}, null);
    assert.equal(row.startup, expected);
    assert.equal(row.map, "unobserved");
    assert.equal(row.workerReadyMs, null);
    assert.equal(row.chatsMs, null);
    assert.equal(row.interactiveMs, null);
    assert.equal(row.mapMs, null);
    assert(row.failureMs >= 0);
  }
});

function probe(t) {
  let time = 0, notify;
  const button = {disabled: true};
  const elements = {
    "demo-start": {
      busy: "true",
      getAttribute(name) {return name === "aria-busy" ? this.busy : null;},
      querySelector(selector) {return selector === "button:enabled" && !button.disabled ? button : null;},
    },
    "demo-open": {hidden: true},
    "demo-retry": {hidden: true},
  };
  const stubs = {
    window: globalThis, location: {href: "https://demo.invalid/"}, crossOriginIsolated: false,
    document: {getElementById(id) {return elements[id] ??= {};}},
    performance: {timeOrigin: 0, now: () => time}, __boardSample: null,
    Worker: class extends EventTarget {
      postMessage() {}
      terminate() {}
      emit(data) {this.dispatchEvent(new MessageEvent("message", {data}));}
    },
    MutationObserver: class {
      constructor(callback) {this.callback = callback;}
      observe() {notify = this.callback;}
      disconnect() {notify = () => {};}
    },
  };
  for (const [key, value] of Object.entries(stubs)) {
    const previous = Object.getOwnPropertyDescriptor(globalThis, key);
    t.after(() => {
      if (previous) Object.defineProperty(globalThis, key, previous);
      else delete globalThis[key];
    });
    Object.defineProperty(globalThis, key, {configurable: true, writable: true, value});
  }
  const page = {
    evaluate: callback => callback(),
    async waitForFunction(predicate) {
      if (!predicate()) throw Object.assign(new Error(), {name: "TimeoutError"});
    },
  };
  observeStartup();
  const worker = new Worker(`assets/worker/${"a".repeat(64)}/worker.js`);
  return {
    worker, sample: window.__boardSample,
    // Opening the map is what makes the worker report it.
    result: (states = []) => observation(page, async () => {
      for (const [ms, data] of states) {
        time = ms;
        worker.emit({type: "map", ...data});
      }
    }),
    at(ms) {time = ms;},
    retry: elements["demo-retry"], notify: () => notify(),
    display(enabled = true) {
      elements["demo-start"].busy = "false";
      elements["demo-open"].hidden = false;
      button.disabled = !enabled;
      notify();
    },
  };
}

test("worker, matching chats reply, enabled UI and map are separate milestones", async t => {
  const p = probe(t);
  p.at(10);
  p.worker.emit({type: "ready"});
  p.worker.postMessage({type: "request", id: 1, target: "api/chats"});
  const other = new Worker("assets/worker/other.js");
  other.postMessage({type: "request", id: 1, target: "api/chats"});
  other.emit({type: "failed", reason: "network"});
  other.emit({type: "response", id: 1, result: {status: 500}});
  assert.equal(p.sample.startup, "pending");
  p.worker.postMessage({type: "request", id: 2, target: "api/chats/other"});
  p.worker.emit({type: "response", id: 2, result: {status: 200}});
  assert.equal(p.sample.chatsMs, null);
  p.at(20);
  p.worker.emit({type: "response", id: 1, result: {status: 200}});
  p.display(false);
  assert.equal(p.sample.startup, "pending");
  p.at(30);
  p.display();
  assert.equal(p.sample.map, "pending");
  assert.deepEqual(await p.result([[40, {state: "loading"}], [65, {state: "ready"}]]), {
    startedAt: "1970-01-01T00:00:00.000Z", startMs: 0, startup: "ready", map: "ready",
    workerReadyMs: 10, chatsMs: 20, interactiveMs: 30, mapMs: 25, failureMs: null, memoryBytes: null,
  });
});

test("offering a reload on a slow connection is not a failure while the worker continues", async t => {
  const p = probe(t);
  p.at(90000);
  p.retry.hidden = false;
  p.notify();
  assert.equal(p.sample.startup, "pending");
  p.at(100000);
  p.display();
  const row = await p.result();
  assert.equal(row.startup, "ready");
  assert.equal(row.interactiveMs, 100000);
});

test("a start that never finishes is reported by the observer, without opening the map", async t => {
  const p = probe(t);
  const row = await p.result([[10, {state: "loading"}]]);
  assert.deepEqual([row.startup, row.map, row.interactiveMs], ["observer_timeout", "unobserved", null]);
});

test("an early worker failure keeps its cause when the retry UI appears", async t => {
  const p = probe(t);
  p.at(11);
  p.worker.emit({type: "failed", reason: "network"});
  p.at(12);
  p.retry.hidden = false;
  p.notify();
  const row = await p.result();
  assert.equal(row.startup, "worker_failed");
  assert.equal(row.failureMs, 11);
  assert.equal(row.workerReadyMs, null);
});

test("an unsuccessful first chat read is distinct from worker startup", async t => {
  const p = probe(t);
  p.at(8);
  p.worker.emit({type: "ready"});
  p.worker.postMessage({type: "request", id: 3, target: "api/chats?offset=0"});
  p.at(18);
  p.worker.emit({type: "response", id: 3, result: {status: 500}});
  const row = await p.result();
  assert.equal(row.startup, "chats_failed");
  assert.equal(row.workerReadyMs, 8);
  assert.equal(row.failureMs, 18);
  assert.equal(row.chatsMs, null);
});

test("an independent map failure still allows a successful application start", async t => {
  const p = probe(t);
  p.at(15);
  p.worker.emit({type: "ready"});
  p.worker.postMessage({type: "request", id: 4, target: "api/chats"});
  p.at(25);
  p.worker.emit({type: "response", id: 4, result: {status: 200}});
  p.display();
  const row = await p.result([[30, {state: "loading"}], [40, {state: "failed", reason: "network"}]]);
  assert.equal(row.startup, "ready");
  assert.equal(row.interactiveMs, 25);
  assert.equal(row.map, "failed");
  assert.equal(row.mapMs, null);
  assert.equal(row.failureMs, null);
});
