// Fetch, verify and keep the fixed public assets of this build. Nothing a visitor enters
// passes through here. The worker captures every capability before it closes the network.
const STORE = "careboard-assets-1";  // the version of this storage format, not of the app
const RETRY_AFTER = [1000, 3000];
const LOCK_WAIT = 10000;  // another tab may be suspended while it holds the lock

export class AssetError extends Error {
  constructor(reason) {
    super("asset_" + reason);
    this.reason = reason;  // network | missing | integrity
  }
}

const hex = bytes => Array.from(new Uint8Array(bytes), n => n.toString(16).padStart(2, "0")).join("");
// Storage may be missing, blocked, full or broken. None of that may stop the demo.
const quietly = async work => {
  try {
    return await work();
  } catch {
    return undefined;
  }
};

// An asset is {url, sha256, bytes, type}. `url` is relative to `root`, `bytes` may be unknown.
export function assetStore(root, {fetch, caches, locks, subtle, preview = false,
    pause = ms => new Promise(resolve => setTimeout(resolve, ms)), expires = ms => AbortSignal.timeout(ms)}) {
  const origin = new URL(root).origin;
  const address = asset => {
    const resolved = new URL(asset.url, root);
    if (preview && resolved.origin !== origin) throw new AssetError("integrity");
    return resolved.href;
  };
  const valid = async (asset, bytes) => (asset.bytes === undefined || bytes.byteLength === asset.bytes) &&
    hex(await subtle.digest("SHA-256", bytes)) === asset.sha256;

  async function reply(asset, cache) {
    let response;
    const target = address(asset);
    try {
      response = await fetch(target, {
        cache: preview ? "no-store" : cache,
        credentials: preview ? "same-origin" : "omit",
        redirect: "error",
        referrerPolicy: "no-referrer",
      });
    } catch {
      throw new AssetError("network");
    }
    if (preview && (response.status === 401 || response.status === 403)) throw new AssetError("auth");
    if (response.status === 404) throw new AssetError("missing");
    if (response.status >= 400) throw new AssetError("network");
    if (preview) {
      if (response.redirected || response.type !== "basic") throw new AssetError("auth");
      const contentType = response.headers?.get?.("content-type")?.toLowerCase() || "";
      if (contentType.includes("text/html") && asset.type !== "text/html") throw new AssetError("auth");
    }
    if (response.status !== 200 || response.type !== "basic" || response.redirected) throw new AssetError("integrity");
    return response;
  }
  async function attempts(work) {
    let failures = 0, mismatched = false;
    for (let cache = "default"; ; cache = "reload") {  // retry past a damaged HTTP cache entry
      try {
        return await work(cache);
      } catch (error) {
        if (error.reason === "auth") throw error;
        if (error.reason === "integrity") {
          if (mismatched) throw error;
          mismatched = true;
        } else {
          if (failures === RETRY_AFTER.length) throw error;
          await pause(RETRY_AFTER[failures++]);
        }
      }
    }
  }
  // For the runtime only: its response is streamed into the compiler, not verified here.
  const open = asset => attempts(cache => reply(asset, cache));
  const download = asset => attempts(async cache => {
    const response = await reply(asset, cache);
    let bytes;
    try {
      bytes = await response.arrayBuffer();
    } catch {
      throw new AssetError("network");
    }
    if (!await valid(asset, bytes)) throw new AssetError("integrity");
    return bytes;
  });

  async function stored(store, asset) {
    const saved = await quietly(() => store.match(address(asset)));
    if (!saved) return null;
    const bytes = await quietly(() => saved.arrayBuffer());
    if (bytes && await valid(asset, bytes)) return bytes;
    await quietly(() => store.delete(address(asset)));
    return null;
  }
  async function save(store, asset, bytes) {
    const url = address(asset), folder = new URL("./", url).href;
    const put = () => store.put(url, new Response(bytes, {headers: {"Content-Type": asset.type}}));
    const older = async () => (await store.keys()).filter(entry => entry.url.startsWith(folder) && entry.url !== url);
    try {
      await put();
    } catch (error) {
      if (error?.name !== "QuotaExceededError") return;
      for (const entry of await older()) await store.delete(entry);
      await put();
    }
    // Keep the previous one as well, so that a rollback does not download it again.
    for (const entry of (await older()).slice(0, -1)) await store.delete(entry);
  }
  async function kept(asset) {
    if (preview) return download(asset);
    const store = await quietly(() => caches.open(STORE));
    if (!store) return download(asset);
    const load = async () => {
      const saved = await stored(store, asset);
      if (saved) return saved;
      const bytes = await download(asset);
      await quietly(() => save(store, asset, bytes));
      return bytes;
    };
    const saved = await stored(store, asset);
    if (saved) return saved;
    if (!locks) return load();
    let entered = false;
    try {
      return await locks.request(`${STORE}:${asset.sha256}`, {signal: expires(LOCK_WAIT)}, () => {
        entered = true;
        return load();
      });
    } catch (error) {
      if (entered) throw error;
      return load();
    }
  }
  return {open, download, kept};
}
