import assert from "node:assert/strict";
import {createHash, webcrypto} from "node:crypto";
import test from "node:test";
import {assetStore} from "./asset_store.js";

const root = "https://demo.invalid/hermes-mcs/", NAME = "careboard-assets-1";
const content = text => new TextEncoder().encode(text);
const text = bytes => new TextDecoder().decode(bytes);
function asset(value, role = "map") {
  const sha256 = createHash("sha256").update(value).digest("hex");
  return {url: `assets/${role}/${sha256}.sqlite.gz`, sha256, bytes: content(value).length, type: "application/gzip"};
}
const url = item => root + item.url;
const reply = (body, {status = 200, type = "basic", redirected = false} = {}) =>
  ({status, type, redirected, arrayBuffer: async () => content(body).buffer});
const reason = name => error => error.reason === name;

// A Cache Storage in memory. Like the real one it lists its entries in the order of insertion.
function memoryCaches(fault = {}) {
  const stores = new Map();
  const open = async name => {
    if (fault.open) throw new DOMException("blocked", "SecurityError");
    if (!stores.has(name)) stores.set(name, new Map());
    const items = stores.get(name);
    return {
      match: async key => items.has(key) ? new Response(items.get(key)) : undefined,
      put: async (key, response) => {
        const bytes = await response.arrayBuffer();
        if (fault.put) throw new DOMException("refused", fault.put);
        if (fault.room !== undefined && items.size >= fault.room) throw new DOMException("full", "QuotaExceededError");
        items.delete(key);
        items.set(key, bytes);
      },
      delete: async key => items.delete(key.url || key),
      keys: async () => [...items.keys()].map(key => ({url: key})),
    };
  };
  return {open, stores, urls: () => [...stores.get(NAME)?.keys() || []]};
}
// Grants one holder at a time, or none before the wait expires.
function memoryLocks({stuck = false} = {}) {
  const queue = new Map();
  return {request(name, {signal}, work) {
    if (stuck) return new Promise((_, reject) => signal.addEventListener("abort", () => reject(signal.reason)));
    const turn = (queue.get(name) || Promise.resolve()).then(work);
    queue.set(name, turn.catch(() => {}));
    return turn;
  }};
}
function setup(answers, options = {}) {
  const calls = [], pauses = [], waits = [];
  const caches = "caches" in options ? options.caches : memoryCaches();
  const store = assetStore(root, {
    fetch: async (address, request) => {
      calls.push({address, ...request});
      const answer = typeof answers === "function" ? answers(calls.length, address) : answers;
      if (answer instanceof Error) throw answer;
      return answer;
    },
    caches, locks: options.locks, subtle: webcrypto.subtle, pause: async ms => { pauses.push(ms); },
    expires: ms => {
      waits.push(ms);
      const controller = new AbortController();
      setTimeout(() => controller.abort(new DOMException("timeout", "TimeoutError")), 1);
      return controller.signal;
    },
  });
  return {store, caches, calls, pauses, waits};
}

test("the first use downloads and keeps the asset, the next use sends no request", async () => {
  const map = asset("roads"), {store, caches, calls} = setup(reply("roads"), {locks: memoryLocks()});
  assert.equal(text(await store.kept(map)), "roads");
  assert.deepEqual(calls, [{address: url(map), cache: "default", credentials: "omit", redirect: "error",
    referrerPolicy: "no-referrer"}]);
  assert.deepEqual([...caches.stores.keys()], [NAME]);
  assert.deepEqual(caches.urls(), [url(map)]);
  assert.equal(text(await store.kept(map)), "roads");
  assert.equal(calls.length, 1);
});

test("download alone keeps nothing", async () => {
  const {store, caches} = setup(reply("code"));
  await store.download(asset("code", "office"));
  assert.equal(caches.stores.size, 0);
});

test("only the damaged entry is replaced", async () => {
  const map = asset("roads"), seed = asset("ledger", "seed");
  const {store, caches, calls} = setup((_, address) => reply(address === url(map) ? "roads" : "ledger"));
  await store.kept(map);
  await store.kept(seed);
  caches.stores.get(NAME).set(url(map), content("rOads").buffer);
  assert.equal(text(await store.kept(map)), "roads");
  assert.equal(text(await store.kept(seed)), "ledger");
  assert.deepEqual(calls.map(call => call.address), [url(map), url(seed), url(map)]);
  assert.equal(text(caches.stores.get(NAME).get(url(map))), "roads");
});

test("the demo works when nothing can be kept", async () => {
  const map = asset("roads");
  for (const caches of [undefined, memoryCaches({open: true}), memoryCaches({put: "SecurityError"}),
    memoryCaches({put: "QuotaExceededError"})]) {
    const {store, calls} = setup(reply("roads"), {caches});
    assert.equal(text(await store.kept(map)), "roads");
    assert.equal(calls.length, 1);
  }
});

test("a full cache keeps another tab's old map and serves the new map from memory", async () => {
  const caches = memoryCaches({room: 2}), old = asset("old"), seed = asset("ledger", "seed"), map = asset("roads");
  const locks = memoryLocks();
  const first = setup((_, address) => reply(address === url(old) ? "old" : "ledger"), {caches, locks});
  const next = setup(reply("roads"), {caches, locks});
  await first.store.kept(old);
  await first.store.kept(seed);
  assert.equal(text(await next.store.kept(map)), "roads");
  assert.equal(next.calls.length, 1);
  assert.deepEqual(caches.urls(), [url(old), url(seed)]);
  assert.equal(text(await first.store.kept(old)), "old");
  assert.equal(first.calls.length, 2, "the first tab can still use its map without downloading it again");
});

test("the current and the previous entry of a role stay, other names are never touched", async () => {
  const caches = memoryCaches(), maps = ["one", "two", "three"].map(value => asset(value)), seed = asset("ledger", "seed");
  await (await caches.open("someone-else")).put("https://demo.invalid/x", new Response("x"));
  const bodies = new Map([[url(seed), "ledger"], ...maps.map((map, at) => [url(map), ["one", "two", "three"][at]])]);
  const {store, calls} = setup((_, address) => reply(bodies.get(address)), {caches});
  for (const item of [seed, ...maps]) await store.kept(item);
  assert.deepEqual(caches.urls(), [url(seed), url(maps[1]), url(maps[2])]);
  assert.equal(caches.stores.get("someone-else").size, 1);
  await store.kept(maps[1]);
  assert.equal(calls.length, 4, "a rollback uses the previous entry");
});

test("tabs that start together share one download through the lock", async () => {
  const map = asset("roads"), {store, calls} = setup(reply("roads"), {locks: memoryLocks()});
  await Promise.all([store.kept(map), store.kept(map), store.kept(map)]);
  assert.equal(calls.length, 1);
});

test("without a lock, or without its turn in time, a tab loads for itself", async () => {
  const map = asset("roads");
  for (const locks of [undefined, memoryLocks({stuck: true})]) {
    const {store, calls, waits} = setup(reply("roads"), {locks});
    assert.equal(text(await store.kept(map)), "roads");
    assert.equal(calls.length, 1);
    assert.deepEqual(waits, locks ? [10000] : []);
  }
});

test("a failure inside the lock is reported once, not repeated outside", async () => {
  const {store, calls} = setup(reply("", {status: 404}), {locks: memoryLocks()});
  await assert.rejects(store.kept(asset("roads")), reason("missing"));
  assert.equal(calls.length, 3);
});

test("a lost connection and a 404 are tried three times", async () => {
  const map = asset("roads");
  for (const [bad, name] of [[new TypeError("offline"), "network"], [reply("", {status: 404}), "missing"],
    [reply("", {status: 503}), "network"], [{...reply(""), arrayBuffer: async () => { throw new TypeError("cut"); }}, "network"]]) {
    const recovered = setup(call => call < 3 ? bad : reply("roads"));
    assert.equal(text(await recovered.store.download(map)), "roads");
    assert.deepEqual(recovered.pauses, [1000, 3000]);
    const lost = setup(bad);
    await assert.rejects(lost.store.kept(map), reason(name));
    assert.equal(lost.calls.length, 3);
    assert.deepEqual(lost.caches.urls(), []);
  }
});

test("a mismatch is fetched again once, past the HTTP cache", async () => {
  const map = asset("roads"), recovered = setup(call => reply(call === 1 ? "rOads" : "roads"));
  assert.equal(text(await recovered.store.kept(map)), "roads");
  assert.deepEqual(recovered.calls.map(call => call.cache), ["default", "reload"]);
  for (const bad of [reply("rOads"), reply("roads and more"), reply("roads", {redirected: true}),
    reply("roads", {status: 206}), reply("roads", {type: "opaque", status: 0}), reply("roads", {type: "cors"})]) {
    const lost = setup(bad);
    await assert.rejects(lost.store.kept(map), reason("integrity"));
    assert.equal(lost.calls.length, 2);
    assert.deepEqual(lost.pauses, []);
    assert.deepEqual(lost.caches.urls(), []);
  }
});

test("the runtime response is passed on unread, with the same retries", async () => {
  const good = reply("wasm"), {store, calls} = setup(call => call === 1 ? new TypeError("offline") : good);
  assert.equal(await store.open(asset("wasm", "runtime")), good);
  assert.equal(calls.length, 2);
  await assert.rejects(setup(reply("", {status: 404})).store.open(asset("wasm", "runtime")), reason("missing"));
});
