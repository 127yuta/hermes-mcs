import assert from "node:assert/strict";
import test from "node:test";
import {navigateAndObserve, observation, observeStartup} from "./measure_probe.mjs";

test("an interrupted reload cannot reuse timings from the previous document", async () => {
  for (const [name, expected] of [["TimeoutError", "navigation_timeout"], ["Error", "navigation_failed"]]) {
    const row = await navigateAndObserve(null, async () => {throw Object.assign(new Error(), {name});});
    assert.equal(row.startup, expected);
    assert.equal(row.map, "unobserved");
    assert.equal(row.workerReadyMs, null);
    assert.equal(row.chatsMs, null);
    assert.equal(row.interactiveMs, null);
    assert.equal(row.mapReadyMs, null);
    assert(row.failureMs >= 0);
  }
});

function probe(t) {
  let time = 0, notify;
  const button = {disabled: true};
  const elements = {
    icon: {href: "demo.svg"},
    "demo-start": {
      busy: "true",
      getAttribute(name) {return name === "aria-busy" ? this.busy : null;},
      querySelector(selector) {return selector === "button:enabled" && !button.disabled ? button : null;},
      querySelectorAll() {return [button];},
    },
    "demo-open": {hidden: true},
    "demo-retry": {hidden: true},
    "demo-welcome": {showModal() {this.open = true;}, addEventListener() {}},
  };
  const stubs = {
    window: globalThis, location: {href: "https://demo.invalid/hermes-mcs/"}, crossOriginIsolated: false,
    document: {
      getElementById(id) {return elements[id] ??= {};},
      querySelector(selector) {return selector === 'link[rel="icon"]' ? elements.icon : null;},
      addEventListener() {},
    },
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
  return {
    worker: new Worker("worker.js"), result: () => observation(page), sample: window.__boardSample,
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
  p.worker.emit({stage: "ready"});
  p.worker.postMessage({id: 1, target: "api/chats"});
  const other = new Worker("other.js");
  other.postMessage({id: 1, target: "api/chats"});
  other.emit({stage: "failed"});
  other.emit({id: 1, result: {status: 500}});
  assert.equal(p.sample.startup, "pending");
  p.worker.postMessage({id: 2, target: "api/chats/other"});
  p.worker.emit({id: 2, result: {status: 200}});
  assert.equal(p.sample.chatsMs, null);
  p.at(20);
  p.worker.emit({id: 1, result: {status: 200}});
  p.display(false);
  assert.equal(p.sample.startup, "pending");
  p.at(30);
  p.display();
  assert.equal(p.sample.map, "pending");
  p.at(40);
  p.worker.emit({stage: "map", loaded: true});
  assert.deepEqual(await p.result(), {
    startedAt: "1970-01-01T00:00:00.000Z", startMs: 0, startup: "ready", map: "ready",
    workerReadyMs: 10, chatsMs: 20, interactiveMs: 30, mapReadyMs: 40, failureMs: null, memoryBytes: null,
  });
});

test("the existing UI reveals retry only after the 90 second boot deadline", async t => {
  const p = probe(t);
  t.mock.timers.enable({apis: ["setTimeout"]});
  await import("./demo.js");
  assert.equal(document.querySelector('link[rel="icon"]').href, "https://demo.invalid/hermes-mcs/demo.svg");
  p.at(89999);
  t.mock.timers.tick(89999);
  p.notify();
  assert.equal(p.retry.hidden, true);
  assert.equal(p.sample.startup, "pending");
  p.at(90000);
  t.mock.timers.tick(1);
  p.notify();
  assert.equal(p.retry.hidden, false);
  const row = await p.result();
  assert.equal(row.startup, "startup_timeout");
  assert.equal(row.failureMs, 90000);
  assert.equal(row.interactiveMs, null);
  assert.equal(row.map, "unobserved");
});

test("an early worker failure keeps its cause when the retry UI appears", async t => {
  const p = probe(t);
  p.at(11);
  p.worker.emit({stage: "failed"});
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
  p.worker.emit({stage: "ready"});
  p.worker.postMessage({id: 3, target: "api/chats?offset=0"});
  p.at(18);
  p.worker.emit({id: 3, result: {status: 500}});
  const row = await p.result();
  assert.equal(row.startup, "chats_failed");
  assert.equal(row.workerReadyMs, 8);
  assert.equal(row.failureMs, 18);
  assert.equal(row.chatsMs, null);
});

test("an independent map failure still allows a successful application start", async t => {
  const p = probe(t);
  p.at(15);
  p.worker.emit({stage: "ready"});
  p.worker.emit({stage: "map", loaded: false});
  p.worker.postMessage({id: 4, target: "api/chats"});
  p.at(25);
  p.worker.emit({id: 4, result: {status: 200}});
  p.display();
  const row = await p.result();
  assert.equal(row.startup, "ready");
  assert.equal(row.interactiveMs, 25);
  assert.equal(row.map, "failed");
  assert.equal(row.mapReadyMs, null);
  assert.equal(row.failureMs, null);
});
