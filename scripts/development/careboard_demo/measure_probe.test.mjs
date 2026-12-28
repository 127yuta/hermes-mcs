import assert from "node:assert/strict";
import test from "node:test";
import {setImmediate} from "node:timers/promises";
import {navigateAndObserve, observation, observeStartup, verifyIsolation} from "./measure_probe.mjs";

const workerPath = `assets/worker/${"a".repeat(64)}/worker.js`;
const workerURL = "https://demo.invalid/" + workerPath;

test("an interrupted reload cannot reuse timings from the previous document", async () => {
  for (const [name, expected] of [["TimeoutError", "navigation_timeout"], ["Error", "navigation_failed"]]) {
    const row = await navigateAndObserve(null, async () => {throw Object.assign(new Error(), {name});}, null);
    assert.equal(row.startup, expected);
    assert.equal(row.map, "unobserved");
    assert.equal(row.workerReadyMs, null);
    assert.equal(row.chatsMs, null);
    assert.equal(row.interactiveMs, null);
    assert.equal(row.mapMs, null);
    assert.equal(row.mapInflateObserved, false);
    assert.equal(row.mapPeakMemoryBytes, null);
    assert.equal(row.mapMemorySamples, 0);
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
    performance: {timeOrigin: 0, now: () => time}, __boardSample: null, __boardMemory: null,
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
  observeStartup(workerURL);
  const worker = new Worker(workerPath);
  return {
    page, worker, sample: window.__boardSample,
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
  const other = new Worker(`assets/worker/${"b".repeat(64)}/worker.js`);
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
    estimatedRoom: null, mapInflateObserved: false, mapPeakMemoryBytes: null, mapMemorySamples: 0,
  });
});

test("measurement requires an isolated page, the exact isolated worker and its inflation signal", async t => {
  const p = probe(t);
  const other = {url: () => "https://other.invalid/" + workerPath, evaluate: () => true};
  const worker = {url: () => workerURL, evaluate: () => false};
  p.page.workers = () => [other];
  crossOriginIsolated = true;
  p.display();
  const row = await p.result([[10, {state: "loading"}], [11, {type: "map-inflate"}], [12, {state: "ready"}]]);
  const check = () => verifyIsolation(p.page, workerURL, row);
  crossOriginIsolated = false;
  await assert.rejects(check, /measurement page/);
  crossOriginIsolated = true;
  await assert.rejects(check, /measurement worker/);
  p.page.workers = () => [other, worker];
  await assert.rejects(check, /measurement worker/);
  worker.evaluate = p.page.evaluate;
  await check();
  assert.equal(row.mapInflateObserved, true);
  assert.equal(row.mapPeakMemoryBytes, null, "missing API is independent of isolation");
  assert.equal(row.mapMemorySamples, 0);
  const retry = await p.result([[20, {state: "loading"}], [21, {state: "ready"}], [22, {type: "map-inflate"}]]);
  await assert.rejects(verifyIsolation(p.page, workerURL, retry), /did not report map inflation/);
});

test("the in-flight peak is distinct from memory after the map opens", async t => {
  const p = probe(t);
  t.mock.timers.enable({apis: ["setTimeout"]});
  crossOriginIsolated = true;
  const readings = [100, 500, 200, 90];
  performance.measureUserAgentSpecificMemory = async () => ({bytes: readings.shift()});
  p.worker.emit({type: "ready", estimatedRoom: false});
  p.display();
  const row = await observation(p.page, async () => {
    p.worker.emit({type: "map", state: "loading"});
    await setImmediate();
    assert.equal(readings.length, 4, "time spent fetching is not time spent inflating the file");
    p.worker.emit({type: "map-inflate"});
    await setImmediate();
    for (let i = 0; i < 2; i++) {
      t.mock.timers.tick(50);
      await setImmediate();
    }
    p.worker.emit({type: "map", state: "ready"});
    t.mock.timers.tick(500);
    await setImmediate();
    assert.deepEqual(readings, [90], "polling stopped when the worker was ready");
  });
  assert.equal(row.estimatedRoom, false);
  assert.equal(row.mapInflateObserved, true);
  assert.equal(row.mapMemorySamples, 3);
  assert.equal(row.mapPeakMemoryBytes, 500);
  assert.equal(row.memoryBytes, 90);
});

test("a late reading cannot supply a missing peak or leak into a retry", async t => {
  const p = probe(t);
  crossOriginIsolated = true;
  const first = Promise.withResolvers();
  let calls = 0;
  performance.measureUserAgentSpecificMemory = async () => ++calls === 1 ? first.promise : {bytes: 40};
  p.display();
  const row = await observation(p.page, async () => {
    p.worker.emit({type: "map", state: "loading"});
    p.worker.emit({type: "map-inflate"});
    p.worker.emit({type: "map", state: "failed"});
    p.worker.emit({type: "map", state: "loading"});
    p.worker.emit({type: "map-inflate"});
    p.worker.emit({type: "map", state: "ready"});
    first.resolve({bytes: 500});
    await setImmediate();
  });
  assert.equal(row.mapPeakMemoryBytes, null);
  assert.equal(row.mapMemorySamples, 0);
  assert.equal(row.memoryBytes, 40);
});

test("denied measurements and a map timeout keep the peak unmeasured", async t => {
  const p = probe(t);
  crossOriginIsolated = true;
  performance.measureUserAgentSpecificMemory = async () => { throw new DOMException("blocked", "SecurityError"); };
  p.display();
  const row = await p.result([[30, {state: "loading"}], [32, {type: "map-inflate"}]]);
  assert.equal(row.map, "map_timeout");
  assert.equal(row.mapPeakMemoryBytes, null);
  assert.equal(row.mapMemorySamples, 0);
  assert.equal(row.memoryBytes, null);
});

test("a stalled measurement cannot keep a finished observation pending", async t => {
  const p = probe(t);
  t.mock.timers.enable({apis: ["setTimeout"]});
  crossOriginIsolated = true;
  performance.measureUserAgentSpecificMemory = () => new Promise(() => {});
  p.display();
  const result = p.result([[30, {state: "loading"}], [31, {type: "map-inflate"}], [32, {state: "ready"}]]);
  await setImmediate();
  t.mock.timers.tick(2000);
  const row = await result;
  assert.equal(row.map, "ready");
  assert.equal(row.mapPeakMemoryBytes, null);
  assert.equal(row.memoryBytes, null);
});

test("an interrupted map action stops polling even without a final worker message", async t => {
  const p = probe(t);
  t.mock.timers.enable({apis: ["setTimeout"]});
  crossOriginIsolated = true;
  let readings = 0;
  performance.measureUserAgentSpecificMemory = async () => ({bytes: ++readings});
  p.display();
  await assert.rejects(observation(p.page, async () => {
    p.worker.emit({type: "map", state: "loading"});
    p.worker.emit({type: "map-inflate"});
    await setImmediate();
    throw new Error("interrupted");
  }), /interrupted/);
  t.mock.timers.tick(1000);
  await setImmediate();
  assert.equal(readings, 1);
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
