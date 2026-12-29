import assert from "node:assert/strict";

// Check the actual execution contexts, including a worker served from the browser cache.
// A short inflation or an unavailable memory API may still leave the peak unmeasured.
export async function verifyIsolation(page, workerURL, sample) {
  const isolated = () => globalThis.crossOriginIsolated === true;
  assert(await page.evaluate(isolated), "measurement page is not cross-origin isolated");
  const worker = page.workers().find(item => item.url() === workerURL);
  assert(worker && await worker.evaluate(isolated), "measurement worker is missing or not cross-origin isolated");
  assert(sample.mapInflateObserved, "isolated worker did not report map inflation");
}

// Installed through Playwright only. Observe the existing message channel, never its payloads or headers.
export function observeStartup(workerURL) {
  const sample = {
    startedAt: new Date(performance.timeOrigin).toISOString(), startMs: 0,
    workerReadyMs: null, chatsMs: null, interactiveMs: null, mapMs: null,
    startup: "pending", map: "pending", failureMs: null,
    estimatedRoom: null, mapInflateObserved: false, mapPeakMemoryBytes: null, mapMemorySamples: 0,
  };
  const now = () => Math.round(performance.now());
  const fail = reason => {
    if (sample.startup !== "pending") return;
    sample.startup = reason;
    sample.failureMs = now();
  };
  // Use worker-inclusive readings. A slow or unsupported measurement must not stall an observation.
  const memory = async () => {
    let timeout;
    try {
      if (!crossOriginIsolated || !performance.measureUserAgentSpecificMemory) return null;
      const result = await Promise.race([
        performance.measureUserAgentSpecificMemory(),
        new Promise(resolve => { timeout = setTimeout(resolve, 2000); }),
      ]);
      return Number.isSafeInteger(result?.bytes) && result.bytes >= 0 ? result.bytes : null;
    } catch { return null; }
    finally { clearTimeout(timeout); }
  };
  let mapStart, sampling, timer;
  const stop = () => {
    sampling = null;
    clearTimeout(timer);
  };
  const sampleInflation = () => {
    stop();
    // No overlapping polls. Results arriving after ready, failure or a retry cannot describe this load.
    const poll = async () => {
      const bytes = await memory();
      if (sampling !== poll || bytes === null) return;
      sample.mapPeakMemoryBytes = Math.max(sample.mapPeakMemoryBytes ?? 0, bytes);
      sample.mapMemorySamples++;
      timer = setTimeout(poll, 50);
    };
    sampling = poll;
    void poll();
  };
  window.__boardMemory = {stop, memory};
  window.__boardSample = sample;
  window.Worker = class extends Worker {
    #requests;

    constructor(...args) {
      super(...args);
      if (new URL(args[0], location.href).href !== workerURL) return;
      this.#requests = new Set();
      this.addEventListener("error", () => { stop(); fail("worker_failed"); });
      this.addEventListener("message", ({data}) => {
        if (data?.type === "ready") {
          sample.workerReadyMs ??= now();
          if (typeof data.estimatedRoom === "boolean") sample.estimatedRoom = data.estimatedRoom;
        }
        if (data?.type === "failed") fail("worker_failed");
        if (data?.type === "map-inflate" && mapStart !== undefined && sample.map === "pending") {
          sample.mapInflateObserved = true;
          sampleInflation();
        }
        if (data?.type === "map") {
          // The map is fetched when a visitor first needs it, so time the fetch and not the page.
          if (data.state === "loading") {
            stop();
            mapStart = performance.now();
            sample.map = "pending";
            sample.mapInflateObserved = false;
            sample.mapMs = sample.mapPeakMemoryBytes = null;
            sample.mapMemorySamples = 0;
          } else {
            stop();
            sample.map = data.state;
            if (data.state === "ready") sample.mapMs = Math.round(performance.now() - mapStart);
          }
        }
        if (data?.type === "response" && this.#requests.delete(data.id) && sample.chatsMs === null) {
          if (data.result?.status === 200) sample.chatsMs = now();
          else fail("chats_failed");
        }
      });
    }

    postMessage(message, ...rest) {
      if (this.#requests && sample.chatsMs === null && message?.type === "request" &&
          message.target.split("?", 1)[0] === "api/chats") this.#requests.add(message.id);
      return super.postMessage(message, ...rest);
    }
  };
  const watcher = new MutationObserver(() => {
    const start = document.getElementById("demo-start");
    const open = document.getElementById("demo-open");
    if (sample.startup === "pending" && open && !open.hidden && start?.getAttribute("aria-busy") === "false" &&
        start.querySelector("button:enabled")) {
      sample.interactiveMs = now();
      sample.startup = "ready";
    }
    if (sample.startup !== "pending") watcher.disconnect();
  });
  watcher.observe(document, {childList: true, subtree: true, attributes: true, attributeFilter: ["aria-busy", "hidden", "disabled"]});
}

/** `useMap` opens the map on the screen, because the demo does not fetch it before that. */
export async function navigateAndObserve(page, navigate, useMap) {
  const start = Date.now();
  try {
    await navigate();
  } catch (error) {
    // There may not even be a document yet. Never reuse timings from the previous page.
    return {
      startedAt: new Date(start).toISOString(), startMs: 0, failureMs: Date.now() - start,
      startup: error.name === "TimeoutError" ? "navigation_timeout" : "navigation_failed",
      map: "unobserved", workerReadyMs: null, chatsMs: null, interactiveMs: null,
      mapMs: null, memoryBytes: null, estimatedRoom: null, mapInflateObserved: false, mapPeakMemoryBytes: null, mapMemorySamples: 0,
    };
  }
  return observation(page, useMap);
}

export async function observation(page, useMap) {
  // A slow connection may take longer than the 90 s after which the demo offers a reload.
  await page.waitForFunction(() => window.__boardSample && window.__boardSample.startup !== "pending", undefined, {timeout: 120000})
    .catch(error => {if (error.name !== "TimeoutError") throw error;});
  if (await page.evaluate(() => window.__boardSample?.startup === "ready")) {
    try { await useMap(); }
    finally { await page.evaluate(() => window.__boardMemory?.stop()); }
  }
  return page.evaluate(async () => {
    const sample = {...window.__boardSample};
    if (!sample.startup || sample.startup === "pending") sample.startup = "observer_timeout";
    if (sample.map === "pending") sample.map = sample.startup === "ready" ? "map_timeout" : "unobserved";
    // Retain the original post-open measurement separately, even when the map loaded too fast to sample.
    sample.memoryBytes = await window.__boardMemory?.memory() ?? null;
    return sample;
  });
}
