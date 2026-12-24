"use strict";

// The unmodified workspace bundle resolves fetch to this page-local binding. There is
// deliberately no network fallback. CSP disallows outgoing page connections, too.
const fetch = (() => {
  const byId = id => document.getElementById(id);
  const welcome = byId("demo-welcome");
  const status = byId("demo-status");
  const start = byId("demo-start");
  const reset = byId("demo-confirm");
  const help = byId("demo-help");
  const choices = start.querySelectorAll("button");
  const waiting = new Map();
  const base = new URL("./", location.href);
  // The workspace temporarily hides the path in print footers. Keep the icon in this distribution.
  document.querySelector('link[rel="icon"]').href = new URL("demo.svg", base).href;
  if (location.hash || location.search) history.replaceState(null, "", base.href);
  let worker, example, sequence = 0, loaded = false, complete;
  const ready = new Promise(resolve => { complete = resolve; });
  const timeout = setTimeout(failed, 90000);

  function failed() {
    clearTimeout(timeout);
    loaded = false;
    worker?.terminate();
    worker = null;
    complete(false);
    for (const entry of waiting.values()) entry.reject(new Error("demo_stopped"));
    waiting.clear();
    status.hidden = false;
    status.textContent = "体験版を起動できませんでした。新しいブラウザで再読み込みしてください。";
    byId("demo-retry").hidden = false;
    byId("demo-open").hidden = true;
    byId("demo-close").hidden = true;
    for (const button of choices) button.disabled = true;
    if (!welcome.open) welcome.showModal();
  }
  function enable() {
    clearTimeout(timeout);
    loaded = true;
    status.hidden = true;
    start.setAttribute("aria-busy", "false");
    help.disabled = false;
    for (const button of choices) button.disabled = false;
    byId("demo-close").hidden = false;
    byId("demo-open").hidden = false;
  }

  welcome.showModal();
  welcome.addEventListener("cancel", event => { if (!loaded) event.preventDefault(); });
  byId("demo-close").onclick = () => welcome.close();
  byId("demo-open").onclick = () => welcome.close();
  help.onclick = () => {
    byId("demo-open").textContent = "画面に戻る";
    welcome.showModal();
  };
  byId("demo-retry").onclick = () => location.replace(base.href);
  byId("demo-reset").onclick = () => { reset.returnValue = ""; reset.showModal(); };
  reset.onclose = () => {
    if (reset.returnValue === "reset") {
      history.replaceState(null, "", base.href);
      location.reload();
    }
  };
  for (const button of choices) {
    button.onclick = () => {
      welcome.close();
      if (button.dataset.path === "patient") openNewHcPatient();
      else if (button.dataset.path === "rx") pharmacyPatientOpen(example, "prescriptions")();
      else setScreen("visits", {date: siteToday()});
    };
  }

  // Links to real MCS rooms, external sites and phone actions do not belong in the public demo.
  function guard(event) {
    const link = event.target.closest?.("a[href]");
    if (!link || (welcome.contains(link) && link.getAttribute("href") === "NOTICE.txt")) return;
    if (link.matches(".brand")) {
      event.preventDefault();
      if (loaded) setScreen("chats");
    } else if (!link.hasAttribute("download") && !link.getAttribute("href").startsWith("#")) {
      event.preventDefault();
    }
  }
  document.addEventListener("click", guard, true);
  document.addEventListener("auxclick", guard, true);
  try {
    worker = new Worker(new URL("worker.js", base), {type: "module"});
    worker.onerror = failed;
    worker.onmessage = ({data}) => {
      if (data.stage === "failed") return failed();
      if (data.stage === "map") {
        const label = byId("demo-map");
        label.dataset.ready = String(data.loaded);
        label.textContent = data.loaded ? "「訪問マップ・ルート」で訪問先の位置を確認"
          : "道路地図を読み込めませんでした。予定とメモは使えます";
        return;
      }
      if (data.stage === "office") {
        status.querySelector("span").textContent = "患者の記録と今日の予定を準備しています…";
        return;
      }
      if (data.stage === "ready") {
        example = data.example;
        return complete(data.actor);
      }
      const item = waiting.get(data.id);
      if (item) {
        waiting.delete(data.id);
        item.resolve(data.result);
      }
    };
  } catch { failed(); }

  return async function localRequest(input, options = {}) {
    const url = new URL(input, base);
    const method = options.method || "GET";
    const target = url.pathname.slice(base.pathname.length) + url.search;
    if (url.origin !== base.origin || !url.pathname.startsWith(base.pathname) ||
        !target.startsWith("api/") || !["GET", "POST"].includes(method) ||
        (options.body != null && typeof options.body !== "string")) {
      return Response.json({error: "demo_unavailable"}, {status: 403});
    }
    const actor = await ready;
    if (!actor || !worker) throw new Error("demo_stopped");
    if (!loaded && target.split("?")[0] === "api/session") hc.actor = actor;
    const {signal} = options;
    signal?.throwIfAborted();
    const id = ++sequence;
    const abort = () => {
      waiting.get(id)?.reject(signal.reason);
      waiting.delete(id);
    };
    let reply;
    try {
      reply = await new Promise((resolve, reject) => {
        waiting.set(id, {resolve, reject});
        signal?.addEventListener("abort", abort, {once: true});
        worker.postMessage({id, method, target, headers: Object.fromEntries(new Headers(options.headers)),
          body: options.body || ""});
      });
    } finally {
      waiting.delete(id);
      signal?.removeEventListener("abort", abort);
    }
    if (!loaded && target.split("?")[0] === "api/chats") {
      if (reply.status === 200) enable();
      else failed();
    }
    const bytes = reply.binary ? Uint8Array.from(atob(reply.body), c => c.charCodeAt(0)) : reply.body;
    return new Response([204, 304].includes(reply.status) ? null : bytes, reply);
  };
})();
