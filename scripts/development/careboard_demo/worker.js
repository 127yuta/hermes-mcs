// This worker has a private, in-memory filesystem. It loads only the pinned, same-origin
// assets of one manifest, and closes the network before it answers the page.
import {AssetError, assetStore} from "./asset_store.js";
import {operations} from "./operations.js";
import {createGate} from "./request_gate.js";

const root = new URL("../../../", import.meta.url);
let assets;
const gate = createGate(operations);
// These exercise messages have their own destinations. Never make a clinical route available through them.
const conversationGate = createGate({...operations, allow: ["POST api/demo/conversation"]});
const qrPracticeGate = createGate({...operations, allow: ["POST api/demo/qr-practice"]});
const MANIFEST = /^assets\/manifest\/([0-9a-f]{64})\.json$/;
const ASSET = /^assets\/(?:(?:ui|shell|worker|runtime)\/[0-9a-f]{64}\/[A-Za-z0-9_][A-Za-z0-9._/-]*|(office|seed|map)\/([0-9a-f]{64})\.(?:zip|sqlite\.gz))$/;
const NETWORK = [
  "fetch", "XMLHttpRequest", "WebSocket", "WebSocketStream", "EventSource", "WebTransport", "importScripts", "Worker",
  "SharedWorker", "BroadcastChannel", "caches", "CacheStorage", "Cache", "indexedDB", "IDBFactory", "FontFace", "fonts",
  "RTCPeerConnection", "Notification", "webkitRequestFileSystem", "webkitRequestFileSystemSync",
  "webkitResolveLocalFileSystemURL", "webkitResolveLocalFileSystemSyncURL",
];

// The getter itself can throw, before the store gets a chance to try open() or request().
function optional(read) {
  try { return read(); } catch { return undefined; }
}

// A hint for the measurement report only. Never wait for it, skip a hit or discard an older asset on its account.
async function estimateRoom(bytes) {
  try {
    const {quota, usage} = await navigator.storage.estimate();
    if (Number.isFinite(quota) && quota >= 0 && Number.isFinite(usage) && usage >= 0) return quota - usage >= bytes;
  } catch { /* The browser need not provide an estimate. */ }
  return null;
}

async function readManifest(url) {
  const digest = MANIFEST.exec(url)?.[1];
  if (!digest) throw new AssetError("integrity");
  const manifest = JSON.parse(new TextDecoder().decode(await assets.download({url, sha256: digest})));
  if (manifest.format !== "site-v2") throw new AssetError("integrity");
  const found = {runtime: new Map(), map_region: manifest.map};
  for (const [name, {role, sha256, bytes, type}] of Object.entries(manifest.assets)) {
    const [, single, named] = ASSET.exec(name) || [];
    const asset = {url: name, sha256, bytes, type};
    if (!ASSET.test(name) || !name.startsWith(`assets/${role}/`) || single && (named !== sha256 || found[role]))
      throw new AssetError("integrity");
    if (single) found[role] = asset;
    else if (role === "runtime") found.runtime.set(new URL(name, root).href, asset);
  }
  if (!found.office || !found.seed || !found.map) throw new AssetError("integrity");
  return found;
}

// A Response would first copy the whole download. The stream reads the verified bytes in place.
const unpacked = packed => new ReadableStream({
  start(controller) {
    controller.enqueue(new Uint8Array(packed));
    controller.close();
  },
}).pipeThrough(new DecompressionStream("gzip"));

// Unpack into one buffer of the declared size, which the Pyodide filesystem adopts without a copy.
async function inflate(packed, size) {
  const reader = unpacked(packed).getReader(), bytes = new Uint8Array(size);
  // Mark the actual overlap of the download and output buffers, independently of network latency.
  if (self.crossOriginIsolated) postMessage({type: "map-inflate"});
  let at = 0;
  for (;;) {
    const {done, value} = await reader.read();
    if (done) break;
    bytes.set(value, at);
    at += value.length;
  }
  if (at !== size) throw new Error("asset_size");
  return bytes;
}

async function loadRuntime(files) {
  const entry = [...files.keys()].find(url => url.endsWith("/pyodide.mjs"));
  if (!entry) throw new AssetError("integrity");
  const wasm = new URL("pyodide.asm.wasm", entry).href;
  const packed = files.get(wasm + ".gz");
  if (packed && files.has(wasm)) throw new AssetError("integrity");
  // A failed download leaves loadPyodide pending forever, so it has to be reported from here.
  let stop;
  const stopped = new Promise((_, reject) => { stop = reject; });
  self.fetch = async input => {
    try {
      const url = new URL(input.url || input, entry).href;
      if (url === wasm && packed) {
        const stream = unpacked(await assets.download(packed));
        return new Response(stream, {headers: {"Content-Type": "application/wasm"}});
      }
      const asset = files.get(url);
      if (!asset) throw new Error("demo_offline");
      return await assets.open(asset);
    } catch (error) {
      stop(error);
      throw error;
    }
  };
  const indexURL = new URL("./", entry).href;
  const load = async () => (await import(entry)).loadPyodide(
    {indexURL, stdLibURL: indexURL + "python_stdlib.zip", lockFileURL: indexURL + "pyodide-lock.json"});
  try {
    return await Promise.race([load(), stopped]);
  } catch (error) {
    // import() does not say why it failed. Checking the same files tells a lost connection,
    // an updated site and a damaged download from a browser that cannot run them.
    if (!error.reason) await Promise.all([...files.values()].map(assets.download));
    throw error;
  }
}

// Python can reach every global of this worker. With the worker's CSP, nothing is left to send with.
function closeNetwork() {
  for (const name of NETWORK) {
    for (let owner = self; owner; owner = Object.getPrototypeOf(owner)) {
      if (Object.hasOwn(owner, name) && !Reflect.deleteProperty(owner, name)) throw new Error("network_open");
    }
    const value = name === "fetch" ? () => Promise.reject(new Error("demo_offline")) : undefined;
    Object.defineProperty(self, name, {value, writable: false, configurable: false});
  }
  for (const name of ["storage", "locks", "serviceWorker"]) {
    for (let owner = navigator; owner; owner = Object.getPrototypeOf(owner)) Reflect.deleteProperty(owner, name);
  }
}

// Load the road map once, when a screen first needs it. Only the visitor asks for another try.
function mapLoader(py, asset, region) {
  const install = py.runPython("browser.install_map");
  let state = "idle", loading;
  async function load() {
    postMessage({type: "map", state: "loading"});
    try {
      // Nothing keeps the download once it is unpacked, before Python opens the map.
      const bytes = await inflate(await assets.kept(asset), region.bytes);
      py.FS.writeFile("/demo/map.sqlite", bytes, {canOwn: true});
      install(JSON.stringify(region));
      state = "ready";
      postMessage({type: "map", state});
    } catch (error) {
      state = "failed";
      postMessage({type: "map", state, reason: error.reason || "storage"});
    }
  }
  return again => {
    if (state === "idle" || again && state === "failed") {
      state = "loading";
      loading = load();
    }
    return loading;
  };
}

const refusal = (status, error) =>
  ({status, headers: {"Content-Type": "application/json"}, binary: false, body: JSON.stringify({error})});

function serve(py, loadMap) {
  const request = py.runPython("browser.request");
  const conversation = py.runPython("browser.conversation");
  const qrPractice = py.runPython("browser.qr_practice");
  let waiting = 0;
  return async ({data}) => {
    if (data?.type === "ping") return void postMessage({type: "pong"});
    if (data?.type === "map") return void loadMap(true);
    const practice = data?.type === "conversation";
    const qr = data?.type === "qr_practice";
    if (!practice && !qr && data?.type !== "request") return;
    const checked = practice
      ? conversationGate.check({...data, method: "POST", target: "api/demo/conversation"}, waiting)
      : qr
        ? qrPracticeGate.check({...data, method: "POST", target: "api/demo/qr-practice"}, waiting)
        : gate.check(data, waiting);
    if (!checked) return;
    const {id, method, target, headers, body} = checked;
    if (!checked.ok) return postMessage({type: "response", id, result: refusal(checked.status, checked.error)});
    waiting += 1;
    let result;
    try {
      if (checked.needsMap) await loadMap(false);
      const encoded = JSON.stringify(headers);
      result = JSON.parse(
        practice ? conversation(encoded, body) : qr ? qrPractice(encoded, body) : request(method, target, encoded, body)
      );
    } catch {
      result = refusal(500, "demo_request_failed");
    }
    waiting -= 1;
    postMessage({type: "response", id, result});
  };
}

async function start(url, {preview}) {
  assets = assetStore(root, {
    fetch: self.fetch.bind(self), subtle: crypto.subtle, preview,
    caches: preview ? undefined : optional(() => self.caches),
    locks: preview ? undefined : optional(() => navigator.locks),
  });
  const {runtime, office, seed, map, map_region: region} = await readManifest(url);
  let estimatedRoom = null;
  if (!preview) estimateRoom(seed.bytes + map.bytes).then(room => { estimatedRoom = room; });
  const initialBytes = [...runtime.values(), office, seed].reduce((total, asset) => total + asset.bytes, 0);
  postMessage({type: "progress", stage: "download", initialBytes, mapBytes: map.bytes});
  const [py, code, ledger] = await Promise.all([loadRuntime(runtime), assets.download(office), assets.kept(seed)]);
  postMessage({type: "progress", stage: "office"});
  py.unpackArchive(code, "zip", {extractDir: "/app"});
  py.FS.writeFile("/app/fictional.db", new Uint8Array(await new Response(unpacked(ledger)).arrayBuffer()), {canOwn: true});
  closeNetwork();
  py.runPython("import sys; sys.path.insert(0, '/app'); import browser");
  self.onmessage = serve(py, mapLoader(py, map, region));
  postMessage({type: "ready", actor: py.runPython("browser.actor"), example: JSON.parse(py.runPython("browser.example")),
    mapBytes: map.bytes, estimatedRoom});
}

self.onmessage = ({data}) => {
  if (data?.type !== "start") return;
  self.onmessage = null;
  start(data.manifest, {preview: data.preview === true}).catch(error => postMessage({type: "failed", reason: error.reason || "runtime"}));
};
