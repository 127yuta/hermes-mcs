import assert from "node:assert/strict";
import {registerHooks} from "node:module";
import test from "node:test";
import {gzipSync} from "node:zlib";
import {fromFiles} from "./site.mjs";
import {release} from "./site_fixture.test.mjs";

const site = fromFiles(release({contents: {seed: gzipSync("ledger"), map: gzipSync("roads")}}));
const root = new URL("../../../", import.meta.url);
let nextWorker = 0;

// Use the actual module, manifest, asset store and inflater. Only the generated table and Pyodide need substitutes.
async function boot(t, {cache, locks, storage, preview = false} = {}) {
  const calls = [], files = new Map(), ready = Promise.withResolvers(), map = Promise.withResolvers();
  const self = {
    crossOriginIsolated: true,
    get caches() { return cache?.(); },
    async fetch(url, options) {
      assert(url.startsWith(root.href));
      const name = url.slice(root.href.length);
      calls.push({role: site.role(name), ...options});
      return {status: 200, type: "basic", arrayBuffer: async () => Uint8Array.from(site.files.get(name)).buffer};
    },
    py: {
      unpackArchive() {},
      FS: {writeFile(path, bytes) { files.set(path, new TextDecoder().decode(bytes)); }},
      runPython(command) {
        if (command === "browser.example") return "{}";
        if (command === "browser.install_map") return () => assert.equal(files.get("/demo/map.sqlite"), "roads");
      },
    },
  };
  const navigator = {get locks() { return locks?.(); }, get storage() { return storage?.(); }};
  let inflations = 0;
  const postMessage = message => {
    if (message.type === "map-inflate") inflations++;
    if (["ready", "failed"].includes(message.type)) ready.resolve(message);
    if (message.type === "map" && message.state !== "loading") map.resolve(message);
  };
  for (const [name, value] of Object.entries({self, navigator, postMessage})) {
    const previous = Object.getOwnPropertyDescriptor(globalThis, name);
    Object.defineProperty(globalThis, name, {configurable: true, value});
    t.after(() => {
      if (previous) Object.defineProperty(globalThis, name, previous);
      else delete globalThis[name];
    });
  }
  const hooks = registerHooks({resolve(specifier, context, next) {
    if (specifier === "./operations.js") return {shortCircuit: true, url: "data:text/javascript,export const operations = {}"};
    if (specifier.endsWith("/pyodide.mjs")) return {shortCircuit: true,
      url: "data:text/javascript,export const loadPyodide = async () => self.py"};
    return next(specifier, context);
  }});
  t.after(() => hooks.deregister());
  await import(`./worker.js?test=${++nextWorker}`);
  self.onmessage({data: {type: "start", manifest: site.version.manifest, preview}});
  const message = await ready.promise;
  assert.equal(message.type, "ready");
  assert.equal(files.get("/app/fictional.db"), "ledger");
  assert.equal(self.caches, undefined);
  assert.equal(navigator.locks, undefined);
  assert.equal(navigator.storage, undefined);
  assert.equal(files.has("/demo/map.sqlite"), false);
  assert(!calls.some(call => call.role === "map"));
  self.onmessage({data: {type: "map"}});
  self.onmessage({data: {type: "map"}});
  assert.equal((await map.promise).state, "ready");
  assert.equal(inflations, 1);
  return {calls, message};
}

const denied = () => { throw new DOMException("blocked", "SecurityError"); };
function memory() {
  const saved = new Map();
  return {saved, cache: () => ({open: async () => ({
    match: async name => saved.get(name)?.clone(),
    put: async (name, response) => saved.set(name, response),
    keys: async () => [...saved.keys()].map(url => ({url})),
  })})};
}

test("a blocked Cache Storage getter cannot prevent startup or lazy map access", async t => {
  const {calls} = await boot(t, {cache: denied});
  assert.deepEqual(calls.map(call => call.role), ["manifest", "office", "seed", "map"]);
});

test("blocked locks and a low estimate cannot prevent saving either verified asset", async t => {
  const {cache, saved} = memory();
  const {message} = await boot(t, {cache, locks: denied, storage: () => ({estimate: async () => ({usage: 9, quota: 10})})});
  assert.equal(message.estimatedRoom, false);
  assert.equal(saved.size, 2);
});

for (const method of ["open", "match", "put"]) {
  test(`a denied cache ${method} still uses each download once`, async t => {
    const {cache, saved} = memory();
    const storage = cache(), entries = await storage.open();
    storage.open = async () => entries;
    Object.defineProperty(method === "open" ? storage : entries, method, {get: denied});
    const {calls, message} = await boot(t, {
      cache: () => storage, storage: () => ({estimate: async () => ({usage: 0, quota: 1000})}),
    });
    assert.equal(message.estimatedRoom, true);
    assert.equal(saved.size, method === "match" ? 2 : 0);
    assert.deepEqual(calls.map(call => call.role), ["manifest", "office", "seed", "map"]);
  });
}

for (const [name, storage] of [
  ["getter denied", denied], ["estimate getter denied", () => ({get estimate() { return denied(); }})],
  ["call denied", () => ({estimate: denied})],
  ["rejected", () => ({estimate: async () => denied()})], ["pending", () => ({estimate: () => new Promise(() => {})})],
  ["incomplete", () => ({estimate: async () => ({quota: 1000})})],
]) {
  test(`an unavailable estimate (${name}) leaves the cache and locks usable`, {timeout: 3000}, async t => {
    const {cache, saved} = memory();
    let locked = 0;
    const locks = () => ({request: async (_name, _options, work) => { locked++; return work(); }});
    const {message} = await boot(t, {cache, storage, locks});
    assert.equal(message.estimatedRoom, null);
    assert.equal(locked, 2);
    assert.equal(saved.size, 2);
  });
}

test("preview never asks about the visitor's storage", async t => {
  let reads = 0;
  const read = () => { reads++; };
  const {calls, message} = await boot(t, {cache: read, locks: read, storage: read, preview: true});
  assert.equal(reads, 0);
  assert.equal(message.estimatedRoom, null);
  assert(calls.every(call => call.cache === "no-store" && call.credentials === "same-origin"));
});
