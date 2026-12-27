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

  const size = bytes => `約${Math.ceil(bytes / 1e6)} MB`;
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
    byId("demo-course").disabled = true;
    for (const button of choices) button.disabled = true;
    if (!welcome.open) welcome.showModal();
  }
  function enable() {
    clearTimeout(slow);
    loaded = true;
    status.hidden = true;
    start.setAttribute("aria-busy", "false");
    help.disabled = false;
    // A new demo shell can also host a previous release of the board.
    const supported = {
      professionals: typeof officeSection === "function" && officeSection("professionals") === "professionals",
      admission: Number.isSafeInteger(example.admission) && typeof STAY_CHANGES === "object" &&
        STAY_CHANGES["core.absence_start_from_post"]?.op === "absence.start",
      team: typeof professionalContacts === "function",
      receipt: typeof pharmacyReceipts === "function",
      medicine: typeof drugTimeline === "function",
      residual: typeof pharmacyResiduals === "function",
      inquiry: typeof pharmacyInquiries === "function",
    };
    for (const button of choices) {
      button.hidden = supported[button.dataset.path] === false;
      button.disabled = button.hidden;
    }
    const omitted = [...choices].filter(button => button.hidden).map(button => button.querySelector("strong").textContent);
    // A board without dated visit targets cannot confirm which memo is open.
    course.hidden = course.disabled = typeof matchDayVisit !== "function" || typeof patientVisitTarget !== "function";
    if (course.disabled) omitted.push("訪問の流れの案内");
    const versionNote = byId("demo-omitted");
    versionNote.hidden = omitted.length === 0;
    versionNote.textContent = omitted.length ? "この版では次の操作を試せません。「" + omitted.join("」「") + "」" : "";
    byId("demo-map").textContent = `「訪問マップ・ルート」で地図を表示（${size(mapBytes)}）`;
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
        `道路の地図を読み込んでいます（${size(mapBytes)}）。ほかの画面は使えます。`);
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
        announce("map", "map-failed", `道路の地図（${size(mapBytes)}）を読み込めませんでした。予定とメモは使えます。`, "もう一度", () => {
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
    course.hidden = course.disabled || step >= 0;
    byId("demo-open").textContent = step >= 0 ? "案内に戻る" : "画面に戻る";
    welcome.showModal();
    welcome.scrollTop = 0;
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
  // Use the same destinations and unsaved-input checks as the board. Shortcuts
  // never submit a form. A new appointment must not change the memo we open.
  function prescriptionPart(title) {
    return setScreen("patients", {patient: example.patient, tab: "edit", section: "prescriptions", onShown() {
      const section = hc.page?.querySelector('[data-register-section="prescriptions"]');
      // Older releases have no section IDs for these disclosures.
      const heading = [...(section?.querySelectorAll(":scope > details.rx-estimate-source > summary") || [])]
        .find(node => node.textContent.trim() === title);
      if (!heading) return unavailable();
      heading.parentElement.open = true;
      focusRegisterSection(section, heading);
    }});
  }
  async function feed(path) {
    const turn = state.patientRequest, {actor, scope, view} = hc;
    const {patient, mcs, clinical_restricted} = await api("hc/patient", scopeParams({patient: example.patient}));
    if (!loaded || turn !== state.patientRequest || view !== hc.view || actor !== hc.actor || scope !== hc.scope) return false;
    if (patient?.patient_id !== example.patient || !scopeAllowsPatient(example.patient) || clinical_restricted ||
        mcs?.kind !== "patient_room" || mcs.on_hold || !visibleChannel(mcs) || !channelIds(mcs).includes(example.project)) {
      announce("unavailable", "unavailable", "見本の患者と元のMCS投稿の対応を確認できません。「患者の範囲」と患者情報の紐付けをご確認ください。");
      return false;
    }
    return openBriefFeed(path, patient, path === "tasks" ? example.task : example.handover);
  }
  async function openMemo(landing) {
    const {patient, visit, date} = example;
    const onFound = row => {
      if (row.visit_id !== visit || row.patient_id !== patient || row.visit_date !== date) return;
      // The visit view focuses the matching row only after it has expanded.
      // Move to its memo without opening a phone keyboard or stealing later input.
      queueMicrotask(() => {
        const toggle = document.activeElement;
        if (hc.patient !== patient || !toggle?.matches(".hc-toggle[aria-expanded=true]")) return;
        const title = toggle.closest("tr")?.nextElementSibling?.querySelector(".hc-memo .memo-heading");
        if (!title || !hc.page?.contains(title)) return;
        if (landing) {
          landing.memo = title.closest(".hc-memo").querySelector(".hc-memo-text");
          landing.toggle = toggle;
        }
        title.tabIndex = -1;
        title.focus({preventScroll: true});
        title.scrollIntoView({block: "center"});
      });
    };
    const opened = await setScreen("patients", {patient, tab: "visits", section: {visit, date, onFound}});
    if (opened !== false && landing) await hc.page?.querySelector(".card")?.registerReady;
    return opened;
  }
  function navigate(path, landing) {
    const {patient, project, message, date} = example;
    const subject = path === "admission" ? example.admission : patient;
    if ((landing || !["patient", "visit", "today", "facilities", "professionals"].includes(path)) &&
        (!scopeAllowsPatient(subject) || path === "request" && !scopeAllowsProject(project))) {
      announce("unavailable", "unavailable", "見本の患者が表示範囲にいません。「患者の範囲」を「全体」に戻してからお試しください。");
      return false;
    }
    switch (path) {
      case "patient": return openNewHcPatient();
      case "rx": return pharmacyPatientOpen(patient, "prescriptions")();
      case "medicine": return pharmacyPatientOpen(patient, "drug-timeline")();
      case "receipt": return prescriptionPart("処方箋の受取");
      case "team": return setScreen("patients", {patient, tab: "edit", section: "organizations"});
      case "inquiry": return prescriptionPart("提案・照会");
      case "residual": return prescriptionPart("残薬");
      case "summary": return setScreen("patients", {patient, tab: "sheet"});
      case "visit": return setScreen("visits", landing ?
        {date, focusHeading: true, todayTarget: {date, current: careScopeGuard(), allStaff: true}} : {date: siteToday()});
      case "memo": return openMemo(landing);
      case "request": return openLinkedMessage(project, message,
        {patient, room: {project_id: project, kind: "patient_room"}});
      case "messages": case "tasks": return feed(path);
      case "today": case "facilities": return setScreen(path);
      case "professionals": return setScreen("office", {section: "professionals"});
      case "admission": return setScreen("office", {section: "suggestions"});
      default: throw new Error("unknown_demo_path");
    }
  }

  // The visitor controls the pace. These hints never infer that a record was saved.
  const course = byId("demo-course"), guide = byId("demo-guide");
  const prev = byId("demo-prev"), next = byId("demo-next"), pause = byId("demo-pause");
  const intro = course.textContent;
  const steps = ["request", "summary", "rx", "visit", "memo"];
  let step = -1, resume = 0, moving = false;
  // Keep the hint only while the board still shows the exact item it opened.
  // A paused guide may resume in place, even with a partially entered memo.
  function destination(path, landing) {
    const {patient, project, message, visit, date} = example;
    if (!scopeAllowsPatient(patient)) return;
    if (path === "request") {
      const info = byId("message-info"), row = info?.initialRow;
      if (hc.patient === patient && state.detailProject === project && row?.project_id === project &&
          row.message_id === message && scopeAllowsProject(project)) return info.closest(".detail-section");
    } else if (path === "visit") {
      if (hc.mode !== "visits" || hc.day !== date) return;
      const row = hc.page?.querySelector(`.day-entries .day-planned-target[data-visit-id="${visit}"]`);
      if (row?.dayRecord?.patientId === patient && row.dayRecord.visitId === visit) return row;
    } else if (hc.mode === "patients" && hc.patient === patient && hc.page) {
      if (path === "summary") return hc.page.querySelector(".hc-sheet");
      if (path === "rx") return hc.page.querySelector('[data-register-section="prescriptions"]');
      if (path === "memo" && landing.memo && hc.page.contains(landing.memo)) return landing.memo;
    }
  }
  let destinationView = null, guideWatch;
  function sameTarget() {
    return destinationView?.current() && destinationView.node.isConnected;
  }
  function onTarget() {
    return sameTarget() && !destinationView.node.closest("[hidden]");
  }
  function resumeTarget() {
    if (!sameTarget()) return false;
    // The visit list only hides its form. Reopen the same row, keeping the editor and its draft.
    const {node, toggle} = destinationView;
    if (toggle?.matches('[aria-expanded="false"]') && toggle.closest("tr")?.nextElementSibling?.contains(node)) {
      toggle.click();
    }
    return onTarget();
  }
  function checkDestination() {
    if (!destinationView || onTarget()) return;
    const closedPost = !moving && destinationView.post && destinationView.current() && !detail.classList.contains("open");
    if (!sameTarget() || !destinationView.toggle) forgetTarget();
    if (step >= 0) stopGuide(step, false);
    if (closedPost && document.activeElement === document.body) help.focus({preventScroll: true});
  }
  function forgetTarget() {
    guideWatch?.disconnect();
    destinationView = null;
  }
  function follow(target, active, toggle) {
    forgetTarget();
    const area = target?.closest("#detail-content, #panel-view");
    if (!area) return false;
    destinationView = {current: hcViewReads.follow(active), node: target, post: area.id === "detail-content", toggle};
    if (!onTarget()) { forgetTarget(); return false; }
    guideWatch ??= new MutationObserver(checkDestination);
    guideWatch.observe(area, {childList: true, subtree: true, attributes: true, attributeFilter: ["hidden"]});
    return true;
  }
  // A narrow post opens as a modal. Its siblings are inert until it closes,
  // so the same controls must travel with it, including on rotation.
  const detail = byId("detail");
  function placeGuide() {
    const inside = step === 0 && detail?.getAttribute("aria-modal") === "true";
    const parent = inside ? detail : bar;
    if (parent === guide.parentElement) return;
    const focus = guide.contains(document.activeElement) && document.activeElement;
    if (inside) detail.querySelector(".detail-heading").after(guide);
    else bar.append(guide);
    if (focus && !guide.hidden) focus.focus({preventScroll: true});
  }
  if (detail) new MutationObserver(placeGuide).observe(detail, {attributes: true, attributeFilter: ["aria-modal"]});
  function showStep(index) {
    step = index;
    guide.hidden = step < 0;
    placeGuide();
    if (guide.hidden) {
      byId("demo-hint").textContent = "";
      return;
    }
    const item = start.querySelector(`[data-path="${steps[step]}"]`);
    byId("demo-hint").textContent = `${step + 1} / ${steps.length}　${item.dataset.hint}`;
    prev.disabled = step === 0;
    next.textContent = step + 1 === steps.length ? "案内を終える" : "次へ";
  }
  function stopGuide(at = null, restore = true) {
    if (at === null) forgetTarget();
    resume = at ?? 0;
    course.textContent = at === null ? intro : `訪問の流れを再開する（${at + 1} / ${steps.length}）`;
    showStep(-1);
    if (!restore) return;
    if (detail?.getAttribute("aria-modal") === "true") byId("close-detail").focus({preventScroll: true});
    else help.focus({preventScroll: true});
  }
  async function go(path, index = -1) {
    if (moving || !loaded) return;
    moving = help.disabled = true;
    guide.setAttribute("aria-busy", "true");
    const previous = step;
    const keyboard = document.activeElement?.matches(":focus-visible");
    welcome.close();
    try {
      if (index >= 0 && previous < 0 && index === resume && resumeTarget()) {
        showStep(index);
        next.focus({preventScroll: true});
        return;
      }
      const landing = index < 0 ? null : {};
      const active = landing && careScopeGuard();
      if (await navigate(path, landing) === false || !loaded) return;
      if (!landing) {
        if (previous >= 0) stopGuide(previous, false);
        return;
      }
      if (!follow(active() ? destination(path, landing) : null, active, landing.toggle)) {
        stopGuide(index, false);
        const text = path === "visit" || path === "memo" ?
          "見本の訪問を確認できません。予定の日付と担当を確かめてから、「試し方」で再開してください。" :
          "見本を確認できないため案内を中断しました。「試し方」で再開できます。";
        announce("unavailable", "unavailable", text);
        return;
      }
      announce("unavailable", null);
      showStep(index);
      if (keyboard && (canFocusCareTarget({allowPanel: true}) || document.activeElement === byId("close-detail") ||
          guide.contains(document.activeElement) || document.activeElement?.matches(".memo-heading, h3"))) {
        next.focus({preventScroll: true});
      }
    } catch {
      if (loaded) announce("unavailable", "unavailable", "画面を開けませんでした。「試し方」からもう一度お試しください。");
    } finally {
      moving = false;
      help.disabled = !loaded;
      guide.setAttribute("aria-busy", "false");
    }
  }
  for (const button of choices) button.onclick = () => go(button.dataset.path);
  course.onclick = () => go(steps[resume], resume);
  prev.onclick = () => go(steps[step - 1], step - 1);
  next.onclick = () => {
    if (moving) return;
    if (step + 1 === steps.length) stopGuide();
    else return go(steps[step + 1], step + 1);
  };
  pause.onclick = () => { if (!moving) stopGuide(step); };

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
      if (data.stage === "download") {
        const initial = size(data.initialBytes);
        status.querySelector("span").textContent = `体験版と見本データ（${initial}）を読み込んでいます。地図は後から開けます。`;
        byId("demo-download").textContent = `体験版と見本データは${initial}、道路の地図は${size(data.mapBytes)}です。ブラウザが保存したファイルを消した場合や版が変わったときは、必要な分を再取得します。`;
      } else {
        status.querySelector("span").textContent = "患者の記録と今日の予定を準備しています…";
      }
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
