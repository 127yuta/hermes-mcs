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
  const assets = document.currentScript.dataset;
  // The workspace temporarily hides the path in print footers. Keep the icon in this distribution.
  document.querySelector('link[rel="icon"]').href = new URL("demo.svg", document.currentScript.src).href;
  if (location.hash || location.search) history.replaceState(null, "", base.href);
  // Each tab has its own data, so the board must not announce unread counts to other tabs.
  // Without these two the board neither synchronizes tabs nor asks for a permission.
  for (const name of ["BroadcastChannel", "Notification"])
    Object.defineProperty(globalThis, name, {value: undefined, configurable: true});

  let worker, example, mapBytes, sequence = 0, loaded = false, resetting = false, complete;
  const ready = new Promise(resolve => { complete = resolve; });
  const slow = setTimeout(() => {
    status.querySelector("span").textContent = "時間がかかっています。このまま待つか、再読み込みしてください。";
    byId("demo-retry").hidden = false;
  }, 90000);
  const FAILURES = {
    network: "体験版を読み込めませんでした。通信を確かめて、再読み込みしてください。",
    missing: "体験版が更新されました。再読み込みしてください。",
    integrity: "体験版を正しく読み込めませんでした。再読み込みしてください。",
    runtime: "体験版を起動できませんでした。新しいブラウザで再読み込みしてください。",
    stopped: "体験版が止まりました。再読み込みすると、初期のデータで始められます。",
  };

  // Python answers one request at a time, so a worker that leaves a probe unanswered this long is stuck.
  const PROBE = 10000, STUCK = 60000;
  let watch = 0, asked = 0, ticked = 0;
  function watchdog() {
    const now = performance.now(), late = now - ticked > PROBE * 2;
    ticked = now;
    if (!worker || !waiting.size) {
      clearInterval(watch);
      watch = asked = 0;
    } else if (!asked || late) {
      // A hidden or frozen page has not given the worker a fair chance to answer.
      asked = now;
      worker.postMessage({type: "ping"});
    } else if (now - asked > STUCK) {
      failed("stopped");
    }
  }

  function failed(reason) {
    if (resetting) return;
    clearTimeout(slow);
    clearInterval(watch);
    watch = asked = 0;
    loaded = false;
    worker?.terminate();
    worker = null;
    complete(false);
    for (const entry of waiting.values()) entry.reject(new Error("demo_stopped"));
    waiting.clear();
    start.setAttribute("aria-busy", "false");
    status.hidden = false;
    status.textContent = FAILURES[reason];
    byId("demo-retry").hidden = false;
    byId("demo-open").hidden = true;
    byId("demo-close").hidden = true;
    for (const button of choices) button.disabled = true;
    if (!welcome.open) welcome.showModal();
  }
  function enable() {
    clearTimeout(slow);
    loaded = true;
    status.hidden = true;
    start.setAttribute("aria-busy", "false");
    help.disabled = false;
    for (const button of choices) button.disabled = false;
    byId("demo-retry").hidden = true;
    byId("demo-close").hidden = false;
    byId("demo-open").hidden = false;
  }

  // One line under the demo bar. A refused operation covers the state of the map until it is closed.
  const bar = document.querySelector(".demo-bar");
  const notice = byId("demo-notice"), noticeText = byId("demo-notice-text"), action = byId("demo-notice-action");
  const notices = {unavailable: null, map: null};
  let announceFrame = 0;
  function syncFloating(barOut = bar.getBoundingClientRect().bottom <= 0) {
    // The bar scrolls away with the page. Move the floating notice out of #site-header's stacking context.
    const floating = !notice.hidden && barOut;
    notice.classList.toggle("demo-floating", floating);
    const parent = floating ? document.body : bar.parentElement;
    if (parent && notice.parentElement !== parent) {
      const active = notice.contains(document.activeElement) ? document.activeElement : null;
      if (floating) document.body.append(notice);
      else bar.after(notice);
      active?.focus({preventScroll: true});
    }
  }
  // On phones the document itself scrolls to a prescription several screens down.
  // Use the board's measured sticky heading so neither the patient's name nor the
  // selected section ends up under a second, fixed layer. Reading mode can hide it.
  const heading = byId("page-head");
  if (heading && globalThis.ResizeObserver && globalThis.matchMedia) {
    const site = bar.parentElement;
    const compact = matchMedia("(max-width: 699px), (max-height: 600px)");
    const placeBar = () => {
      const parent = compact.matches && heading.offsetHeight ? heading : site;
      if (bar.parentElement === parent) return;
      const active = bar.contains(document.activeElement) ? document.activeElement : null;
      parent.prepend(bar);
      syncFloating();
      active?.focus({preventScroll: true});
    };
    compact.addEventListener("change", placeBar);
    new ResizeObserver(placeBar).observe(heading);
    placeBar();
  }
  if (bar && typeof IntersectionObserver === "function") {
    new IntersectionObserver(entries => {
      const entry = entries[entries.length - 1];
      syncFloating(!entry.isIntersecting && entry.boundingClientRect.bottom <= 0);
    }).observe(bar);
  } else if (bar) {
    addEventListener("scroll", () => syncFloating(), {passive: true});
  }
  function announce(source, kind, text = "", label = "", run = null) {
    notices[source] = kind && {source, kind, text, label, run};
    const shown = notices.unavailable || notices.map;
    cancelAnimationFrame(announceFrame);
    notice.hidden = !shown;
    syncFloating();
    if (!shown) {
      noticeText.textContent = "";
      return;
    }
    notice.dataset.kind = shown.kind;
    noticeText.textContent = "";
    announceFrame = requestAnimationFrame(() => {
      noticeText.textContent = shown.text;
    });
    action.hidden = !shown.label;
    action.textContent = shown.label;
    action.onclick = shown.run;
    byId("demo-notice-close").onclick = () => {
      announce(shown.source, null);
      if (notice.hidden) help.focus();
    };
  }
  const unavailable = () => announce("unavailable", "unavailable", "体験版では、この操作は使えません。");

  let mapDelay, mapFailed = false;
  function showMap({state, reason}) {
    const label = byId("demo-map");
    label.dataset.state = state;
    clearTimeout(mapDelay);
    if (state === "loading") {
      label.textContent = "道路の地図を読み込んでいます…";
      const show = () => announce("map", "map-loading",
        `道路の地図を読み込んでいます（約${Math.ceil(mapBytes / 1e6)} MB、初回だけ）。ほかの画面は使えます。`);
      // A map kept on this device is ready before anyone could read this.
      if (mapFailed) show();
      else mapDelay = setTimeout(show, 400);
    } else if (state === "ready") {
      label.textContent = "「訪問マップ・ルート」で訪問先の位置を確認";
      if (mapFailed) announce("map", "map-ready", "道路の地図を読み込みました。地図の「更新」を押すと表示されます。");
      else announce("map", null);
      mapFailed = false;
    } else {
      mapFailed = true;
      label.textContent = "道路の地図を読み込めませんでした。予定とメモは使えます";
      if (reason === "missing") {
        announce("map", "map-missing", "体験版が更新されたため、地図を読み込めません。再読み込みすると使えます（入力は消えます）。",
          "再読み込み", () => location.reload());
      } else {
        announce("map", "map-failed", "道路の地図を読み込めませんでした。予定とメモは使えます。", "もう一度", () => {
          byId("demo-notice-close").focus();
          worker?.postMessage({type: "map"});
        });
      }
    }
  }

  welcome.showModal();
  welcome.addEventListener("cancel", event => { if (!loaded) event.preventDefault(); });
  byId("demo-close").onclick = () => welcome.close();
  byId("demo-open").onclick = () => welcome.close();
  help.onclick = () => {
    byId("demo-open").textContent = "画面に戻る";
    welcome.showModal();
  };
  byId("demo-retry").onclick = () => location.reload();
  byId("demo-reset").onclick = () => { reset.returnValue = ""; reset.showModal(); };
  // Registered before the board's own guard, which would ask the same question again.
  addEventListener("beforeunload", event => { if (resetting) event.stopImmediatePropagation(); });
  reset.onclose = () => {
    if (reset.returnValue !== "reset") return;
    resetting = true;
    clearTimeout(slow);
    worker?.terminate();
    worker = null;
    waiting.clear();
    location.reload();
  };
  // A page restored from the back/forward cache is only usable while its worker still runs.
  addEventListener("pageshow", event => {
    if (!event.persisted || worker) return;
    resetting = false;
    failed("stopped");
  });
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

  function receive({data}) {
    if (!worker) return;
    if (data.type === "failed") return failed(data.reason);
    if (data.type === "pong") {
      asked = 0;
      return;
    }
    if (data.type === "map") return showMap(data);
    if (data.type === "progress") {
      status.querySelector("span").textContent = "患者の記録と今日の予定を準備しています…";
      return;
    }
    if (data.type === "ready") {
      ({example, mapBytes} = data);
      return complete(data.actor);
    }
    const item = waiting.get(data.id);
    if (item) {
      waiting.delete(data.id);
      item.resolve(data.result);
    }
  }
  try {
    worker = new Worker(new URL(assets.worker, base), {type: "module", credentials: "omit"});
    worker.onerror = () => failed(loaded ? "stopped" : "network");
    worker.onmessage = receive;
    worker.postMessage({type: "start", manifest: assets.manifest});
  } catch { failed("runtime"); }
  // The page cannot work without its scripts and styles. A style sheet may have failed before this ran.
  const required = 'script[src], link[rel="stylesheet"]';
  addEventListener("error", event => {
    if (!loaded && event.target.matches?.(required)) failed("network");
  }, true);
  const checkStyles = () => {
    if (!loaded && [...document.querySelectorAll('link[rel="stylesheet"]')].some(link => !link.sheet)) failed("network");
  };
  if (document.readyState === "complete") checkStyles();
  else addEventListener("load", checkStyles, {once: true});

  return async function localRequest(input, options = {}) {
    const url = new URL(input, base);
    const method = options.method || "GET";
    const target = url.pathname.slice(base.pathname.length) + url.search;
    if (url.origin !== base.origin || !url.pathname.startsWith(base.pathname) ||
        !target.startsWith("api/") || !["GET", "POST"].includes(method) ||
        (options.body != null && typeof options.body !== "string")) {
      unavailable();
      return Response.json({error: "demo_unavailable"}, {status: 403});
    }
    const actor = await ready;
    if (resetting) return new Promise(() => {});  // The page is about to reload. Show no error meanwhile.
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
        worker.postMessage({type: "request", id, method, target,
          headers: Object.fromEntries(new Headers(options.headers)), body: options.body || ""});
        if (!watch) {
          ticked = performance.now();
          watch = setInterval(watchdog, PROBE);
        }
      });
    } finally {
      waiting.delete(id);
      signal?.removeEventListener("abort", abort);
    }
    if (reply.status === 403 && !reply.binary && typeof reply.body === "string") {
      let body;
      try { body = JSON.parse(reply.body); } catch {}
      if (body?.error === "demo_unavailable") unavailable();
    }
    if (!loaded && target.split("?")[0] === "api/chats") {
      if (reply.status === 200) enable();
      else failed("runtime");
    }
    const bytes = reply.binary ? Uint8Array.from(atob(reply.body), c => c.charCodeAt(0)) : reply.body;
    return new Response([204, 304].includes(reply.status) ? null : bytes, reply);
  };
})();
