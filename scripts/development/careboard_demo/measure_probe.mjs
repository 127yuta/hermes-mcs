// Installed through Playwright only. Observe the existing message channel, never its payloads or headers.
export function observeStartup() {
  const sample = {
    startedAt: new Date(performance.timeOrigin).toISOString(), startMs: 0,
    workerReadyMs: null, chatsMs: null, interactiveMs: null, mapMs: null,
    startup: "pending", map: "pending", failureMs: null,
  };
  const now = () => Math.round(performance.now());
  const fail = reason => {
    if (sample.startup !== "pending") return;
    sample.startup = reason;
    sample.failureMs = now();
  };
  let mapStart;
  window.__boardSample = sample;
  window.Worker = class extends Worker {
    #requests;

    constructor(...args) {
      super(...args);
      if (!/\/assets\/worker\/[0-9a-f]{64}\/worker\.js$/.test(new URL(args[0], location.href).pathname)) return;
      this.#requests = new Set();
      this.addEventListener("error", () => fail("worker_failed"));
      this.addEventListener("message", ({data}) => {
        if (data?.type === "ready") sample.workerReadyMs ??= now();
        if (data?.type === "failed") fail("worker_failed");
        if (data?.type === "map") {
          // The map is fetched when a visitor first needs it, so time the fetch and not the page.
          if (data.state === "loading") mapStart = performance.now();
          else {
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
      mapMs: null, memoryBytes: null,
    };
  }
  return observation(page, useMap);
}

export async function observation(page, useMap) {
  // A slow connection may take longer than the 90 s after which the demo offers a reload.
  await page.waitForFunction(() => window.__boardSample && window.__boardSample.startup !== "pending", undefined, {timeout: 120000})
    .catch(error => {if (error.name !== "TimeoutError") throw error;});
  if (await page.evaluate(() => window.__boardSample?.startup === "ready")) await useMap();
  return page.evaluate(async () => {
    const sample = {...window.__boardSample};
    if (!sample.startup || sample.startup === "pending") sample.startup = "observer_timeout";
    if (sample.map === "pending") sample.map = sample.startup === "ready" ? "map_timeout" : "unobserved";
    sample.memoryBytes = null;
    if (crossOriginIsolated && performance.measureUserAgentSpecificMemory) {
      try {
        sample.memoryBytes = (await performance.measureUserAgentSpecificMemory()).bytes;
      } catch { /* No comparable worker-inclusive measurement here. */ }
    }
    return sample;
  });
}
