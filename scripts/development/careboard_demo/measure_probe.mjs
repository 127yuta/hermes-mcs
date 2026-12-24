// Installed through Playwright only. Observe the existing message channel, never its payloads or headers.
export function observeStartup() {
  const sample = {
    startedAt: new Date(performance.timeOrigin).toISOString(), startMs: 0,
    workerReadyMs: null, chatsMs: null, interactiveMs: null, mapReadyMs: null,
    startup: "pending", map: "pending", failureMs: null,
  };
  const now = () => Math.round(performance.now());
  const fail = reason => {
    if (sample.startup !== "pending") return;
    sample.startup = reason;
    sample.failureMs = now();
  };
  window.__boardSample = sample;
  window.Worker = class extends Worker {
    #requests;

    constructor(...args) {
      super(...args);
      if (new URL(args[0], location.href).href !== new URL("worker.js", location.href).href) return;
      this.#requests = new Set();
      this.addEventListener("error", () => fail("worker_failed"));
      this.addEventListener("message", ({data}) => {
        if (data?.stage === "ready") sample.workerReadyMs ??= now();
        if (data?.stage === "failed") fail("worker_failed");
        if (data?.stage === "map") {
          sample.map = data.loaded ? "ready" : "failed";
          if (data.loaded) sample.mapReadyMs ??= now();
        }
        if (this.#requests.delete(data?.id) && sample.chatsMs === null) {
          if (data.result?.status === 200) sample.chatsMs = now();
          else fail("chats_failed");
        }
      });
    }

    postMessage(message, ...rest) {
      if (this.#requests && sample.chatsMs === null && typeof message?.target === "string" &&
          message.target.split("?", 1)[0] === "api/chats") this.#requests.add(message.id);
      return super.postMessage(message, ...rest);
    }
  };
  const watcher = new MutationObserver(() => {
    const start = document.getElementById("demo-start");
    const open = document.getElementById("demo-open");
    const retry = document.getElementById("demo-retry");
    if (retry && !retry.hidden) fail(performance.now() >= 90000 ? "startup_timeout" : "startup_failed");
    if (sample.startup === "pending" && open && !open.hidden && start?.getAttribute("aria-busy") === "false" &&
        start.querySelector("button:enabled")) {
      sample.interactiveMs = now();
      sample.startup = "ready";
    }
    if (sample.startup !== "pending") watcher.disconnect();
  });
  watcher.observe(document, {childList: true, subtree: true, attributes: true, attributeFilter: ["aria-busy", "hidden", "disabled"]});
}

export async function navigateAndObserve(page, navigate) {
  const start = Date.now();
  try {
    await navigate();
  } catch (error) {
    // There may not even be a document yet. Never reuse timings from the previous page.
    return {
      startedAt: new Date(start).toISOString(), startMs: 0, failureMs: Date.now() - start,
      startup: error.name === "TimeoutError" ? "navigation_timeout" : "navigation_failed",
      map: "unobserved", workerReadyMs: null, chatsMs: null, interactiveMs: null,
      mapReadyMs: null, memoryBytes: null,
    };
  }
  return observation(page);
}

export async function observation(page) {
  // The board itself has a 90 s boot timeout. A map can still be loading after interaction is available.
  await page.waitForFunction(() => window.__boardSample && window.__boardSample.startup !== "pending", undefined, {timeout: 100000})
    .catch(error => {if (error.name !== "TimeoutError") throw error;});
  if (await page.evaluate(() => window.__boardSample?.startup === "ready")) {
    await page.waitForFunction(() => window.__boardSample.map !== "pending", undefined, {timeout: 60000})
      .catch(error => {if (error.name !== "TimeoutError") throw error;});
  }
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
