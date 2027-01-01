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
  let conversation = null;
  const slow = setTimeout(() => {
    status.querySelector("span").textContent = "時間がかかっています。このまま待つか、再読み込みしてください。";
    byId("demo-retry").hidden = false;
  }, 90000);
  const FAILURES = {
    network: "体験版を読み込めませんでした。通信を確かめて、再読み込みしてください。",
    missing: "体験版が更新されました。再読み込みしてください。",
    integrity: "体験版を正しく読み込めませんでした。再読み込みしてください。",
    auth: "認証の有効期限が切れたか、プレビューが失効しました。再ログインして開き直してください。",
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
    conversation?.close();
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
      conversation: example.conversation?.sample === "visit-conversation" && example.conversation.version === 1 &&
        typeof visitRecordDraft === "function" && typeof visitTranscript === "function" &&
        typeof patientVisitTarget === "function" && typeof PHARMACY_RECORD_FIELDS !== "undefined",
      qr: example.qr_practice?.sample === "rx-qr-review" && example.qr_practice.version === 1,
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
    if (!supported.conversation) {
      versionNote.textContent += example.conversation_unavailable === "transcription" || typeof visitTranscript !== "function"
        ? "　訪問の会話を文字で読む機能がありません。" : "　会話から訪問記録の下書きを作る機能が見本に対応していません。";
    }
    if (!supported.qr) {
      versionNote.textContent += example.qr_practice_unavailable === "qr_reader_unavailable"
        ? "　処方せんQRと電子お薬手帳QRの両方を読み取れる版で試せます。"
        : "　合成QR解析と文書ドラフトの見本に対応していません。";
    }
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
    if (parent && (notice.parentElement !== parent || (!floating && notice.previousElementSibling !== bar))) {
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
      // Dispensing shares the title row with its controls and reserves the top
      // corner for refresh. Keep both rows intact, including on a patient list.
      const dispensing = document.body.dataset.mode === "pharmacy.dispensing";
      const after = compact.matches && dispensing ? site.querySelector(".app-bar") : null;
      const parent = compact.matches && !dispensing && heading.offsetHeight ? heading : site;
      if (bar.parentElement === parent && bar.previousElementSibling === after) return;
      const active = bar.contains(document.activeElement) ? document.activeElement : null;
      if (after) after.after(bar);
      else parent.prepend(bar);
      syncFloating();
      active?.focus({preventScroll: true});
    };
    // Moving the bar changes the measured heading itself. Read the current
    // state on the next frame, outside WebKit's resize notification cycle.
    let pending = false;
    const scheduleBar = () => {
      if (pending) return;
      pending = true;
      requestAnimationFrame(() => {
        pending = false;
        placeBar();
      });
    };
    compact.addEventListener("change", scheduleBar);
    new ResizeObserver(scheduleBar).observe(heading);
    new MutationObserver(scheduleBar).observe(document.body, {attributes: true, attributeFilter: ["data-mode"]});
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
          landing.visit = row;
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
  // The ordinary visit must never receive a sample response. Only the components in the
  // practice dialog use this non-ledger visit/run handle. No inference or audio job is started.
  function sampleReader(token, base, data, current) {
    const refused = () => Response.json({error: "stale"}, {status: 409});
    const recording = data.transcript.recordings[0];
    return (path, params, method, headers, body) => {
      if (method === "POST" && (path === "api/hc/inference.start" || path === "api/hc/inference.cancel")) {
        let input;
        try { input = JSON.parse(body); } catch { return; }
        if (input?.id !== token && input?.run !== token) return;
        if (!current() || !data.consent || !data.result || input.patient !== base.patient || params.size ||
            input.actor !== base.actor || headers["x-mcs-csrf"] !== hc.csrf) return refused();
        if (path === "api/hc/inference.cancel") {
          return input.run === token && Object.keys(input).length === 3 ? Response.json({ok: true}) : refused();
        }
        if (input.purpose !== "pharmacy.visit_conversation" || input.id !== token || Object.keys(input).length !== 4) return refused();
        return Response.json({state: "running", run: token, request: data.request});
      }
      if (method !== "GET" || (params.get("visit") !== token && params.get("run") !== token)) return;
      if (!current() || params.get("patient") !== String(base.patient)) return refused();
      if (path === "api/hc/inference-run" && params.size === 3 && params.get("run") === token && data.consent && data.result &&
          params.get("actor") === String(base.actor)) return Response.json({state: "done", run: token, ...data.result});
      if (params.get("visit") !== token) return refused();
      if (path === "api/hc/transcript" && params.size === 2) return Response.json(data.transcript);
      if (params.size !== 4 || params.get("audio") !== String(recording.audio_id) ||
          params.get("version") !== String(recording.version)) return refused();
      if (path === "api/hc/transcript-segments") return Response.json(data.segments);
      if (path === "api/hc/pharmacy/conversation-marks") return Response.json({marks: data.marks});
      return refused();
    };
  }

  const decisionNames = {accepted: "採用", edited: "訂正して採用", rejected: "見送り"};
  function reviewConversation(area, visit, data, save, counter) {
    const fields = new Map(), labels = new Map(), originals = new Map();
    for (const [name, label] of PHARMACY_RECORD_FIELDS) {
      const part = data.result.value.fields.find(item => item.field === name);
      if (!part) continue;
      originals.set(name, part.text);
      labels.set(name, label);
      fields.set(name, el("textarea", null, "", {name, rows: 2, maxLength: data.limits[name], autocomplete: "off", spellcheck: false}));
    }
    const draft = visitRecordDraft(visit, visit.patient_id, fields, {checked: false}, data.limits, true, true);
    const list = draft.box.querySelector(".note-memo-options");
    const editors = new Map();
    function selection() {
      const decision = draft.decision();
      if (decision?.request !== data.request) return null;
      const outcomes = {...decision.fields}, values = {};
      for (const [name, state] of Object.entries(outcomes)) {
        if (state === "rejected") continue;
        const value = fields.get(name).value;
        // The real editor can append to an existing line. Here a single candidate owns the whole field.
        outcomes[name] = value === originals.get(name) ? "accepted" : "edited";
        values[name] = value;
      }
      return {fields: outcomes, values};
    }
    function refresh() {
      const picked = selection()?.fields || {};
      for (const [name, note] of editors) {
        const label = decisionNames[picked[name]] || "未選択";
        if (note.textContent !== label) note.textContent = label;
      }
      const count = Object.keys(picked).length;
      counter.textContent = `選択済み ${count} / ${fields.size} 欄`;
      save.disabled = !count;
    }
    // Keep the original statement and the proposed text next to the field it actually inserts into.
    const added = new MutationObserver(() => {
      if (!list.childElementCount) return;
      added.disconnect();
      draft.box.querySelector(":scope > [role=status]").textContent =
        "「元の発言」で前後を確認できます。「この欄に入れる」で採用し、文を直せます。";
      for (const [name, input] of fields) {
        const label = labels.get(name);
        const item = [...list.children].find(node => node.querySelector("strong")?.textContent === label);
        if (!item) continue;
        item.dataset.field = name;
        item.setAttribute("role", "group");
        item.setAttribute("aria-label", label);
        const note = item.querySelector('[role="status"]');
        note.tabIndex = -1;
        editors.set(name, note);
        const editor = reviewField(label + "の採用内容", input, "直すときはここに入力します。空欄にすると見送ります。");
        editor.hidden = true;
        editor.classList.add("hc-field");
        item.append(editor);
        input.addEventListener("input", () => { editor.hidden = false; queueMicrotask(refresh); });
        item.addEventListener("click", event => {
          // Some touch browsers leave focus on the last field. Return to this candidate's source button.
          if (editor.hidden && event.target.matches("button")) event.target.focus({preventScroll: true});
        }, true);
        item.addEventListener("click", event => {
          refresh();
          if (editor.hidden && event.target.disabled) note.focus({preventScroll: true});
        });
      }
      refresh();
    });
    added.observe(list, {childList: true});
    area.append(draft.box);
    const start = draft.box.querySelector("button");
    start.textContent = "要約の見本を開く";
    draft.box.setAttribute("aria-label", "会話の要約の見本");
    start.click();
    return selection;
  }

  async function openConversation() {
    const actor = await ready, scope = careScopeGuard(), landing = {};
    if (hc.actor !== actor || hc.readOnly) {
      announce("unavailable", "unavailable", "この見本は最初の担当薬剤師で開いてください。");
      return false;
    }
    if (await openMemo(landing) === false) return false;
    const {patient, visit, date} = example, row = landing.visit, visitVersion = row?.version;
    const base = {actor, patient, visit, ...example.conversation};
    const sameVisit = hcViewReads.follow(() => loaded && !resetting && scope() && scopeAllowsPatient(patient) &&
      hc.mode === "patients" && hc.patient === patient && row?.visit_id === visit && row.patient_id === patient &&
      row.visit_date === date && row.version === visitVersion && row.staff_id === actor && landing.toggle?.matches('[aria-expanded="true"]') &&
      hc.page?.contains(landing.memo) && !landing.memo.closest("[hidden]"));
    if (!sameVisit()) {
      announce("unavailable", "unavailable", "見本の訪問日と担当を確認できません。初期化すると最初の予定に戻ります。");
      return false;
    }
    announce("unavailable", null);
    const title = el("h2", "会話と要約の見本", "", {id: "demo-conversation-title", tabIndex: -1, autofocus: true});
    const close = el("button", "閉じる", "text-button", {type: "button"});
    const area = el("div", null, "demo-conversation-content");
    const save = el("button", "選んだ内容を確認済みにする", "button button-primary", {type: "button", hidden: true});
    const counter = el("span", "会話の見本を開いています…", "hc-quiet", {role: "status"});
    const panel = el("dialog", null, "demo-panel", {id: "demo-conversation", "aria-labelledby": title.id},
      el("header", null, "", el("div", null, "demo-top", title, close), rxPatientHeading(patient)),
      area, el("footer", null, "", counter, save));
    const current = () => conversation?.panel === panel && panel.open && sameVisit();
    const request = async payload => {
      const reply = await workerReply({type: "conversation", headers: {"content-type": "application/json", "x-mcs-csrf": hc.csrf},
        body: JSON.stringify({...base, ...payload})});
      if (reply.status !== 200) throw Object.assign(new Error("practice"), {status: reply.status});
      return JSON.parse(reply.body);
    };
    let active = null, saving = false;
    const guard = new MutationObserver(() => {
      if (!current()) return panel.close();
      // The shared transcript reports unavailable recordings. This example never had any audio.
      const recording = area.querySelector(".transcript-recording");
      if (recording && !recording.dataset.sample) {
        recording.dataset.sample = "true";
        recording.setAttribute("aria-label", "訪問の会話の見本");
        recording.querySelector(".transcript-recording-head").textContent = "文字起こしの見本（音声なし）";
        recording.querySelector(".state-note")?.remove();
      }
    });
    const discard = key => {
      if (key && worker && loaded) request({action: "discard", request: key}).catch(() => {});
    };
    const review = {panel, close: () => panel.close(), read: () => null};
    conversation = review;
    panel.onclose = () => {
      guard.disconnect();
      if (conversation === review) conversation = null;
      discard(active);
      panel.remove();
    };
    close.onclick = () => panel.close();
    panel.oncancel = event => { if (saving) event.preventDefault(); };
    const check = event => {
      if (current()) return;
      event.stopImmediatePropagation();
      event.preventDefault();
      panel.close();
    };
    panel.addEventListener("click", check, true);
    panel.addEventListener("input", check, true);
    document.body.append(panel);
    panel.showModal();
    guard.observe(document.body, {childList: true, subtree: true, attributes: true, attributeFilter: ["hidden", "aria-expanded"]});
    async function apply(action, changes) {
      if (!current() || saving) return;
      saving = action !== "open";
      area.inert = close.disabled = saving;
      save.disabled = true;
      if (saving) counter.textContent = "見本を更新しています…";
      try {
        const data = await request({action, ...(active && {request: active}), ...changes});
        if (!current()) return discard(data.request);
        const [recording] = data.transcript.recordings;
        if (data.transcript.patient_id !== patient || data.transcript.visit_id !== visit ||
            !Number.isSafeInteger(data.request) || data.request <= 0 || recording.version !== base.version ||
            recording.playable !== false || recording.retryable !== false || data.transcript.recordings.length !== 1 ||
            (data.result && (data.result.request !== data.request || !data.consent || data.saved))) throw new Error("practice");
        active = data.request;
        const token = "demo-conversation-" + ++sequence;
        review.read = sampleReader(token, base, data, current);
        const local = {visit_id: token, patient_id: patient};
        area.replaceChildren(el("p", recordVisitLabel(row), "visit-context"),
          el("p", "体験版の見本です。録音やAI処理は行いません。確認結果はこのタブだけに残り、訪問記録や文書には反映されません。"));
        if (data.consent) {
          area.append(el("details", null, "demo-consent",
            el("summary", "会話の利用に同意済み（見本）"),
            el("p", "取り消すと初期化か再読み込みまで要約を使えません。会話の文字と確認済みの内容は残ります。"),
            el("button", "見本の同意を取り消す", "button", {type: "button", onclick: () => apply("revoke")})));
        } else area.append(el("p", "同意を取り消しました。会話からの要約と採用はできません。", "state-note"));
        save.hidden = !data.result;
        if (data.result) {
          area.append(el("p", "個人情報は入力しないでください。確認前に閉じると選択と入力は消えます。"));
          counter.textContent = "採用または見送りを選んでください。";
          const selection = reviewConversation(area, local, data, save, counter);
          save.onclick = () => {
            const chosen = selection();
            if (chosen && active === data.request) apply("save", chosen);
          };
        } else {
          save.onclick = null;
          counter.textContent = data.saved ? "このタブで確認済みです。" : "会話の文字を確認できます。";
          if (data.saved) {
            area.append(el("h3", "確認済みの内容"));
            for (const [name, label] of PHARMACY_RECORD_FIELDS) {
              const state = data.saved.fields[name];
              if (state) area.append(el("div", null, "note-memo-item", {"data-saved": name},
                el("strong", label + "　" + decisionNames[state]),
                state !== "rejected" ? el("p", data.saved.values[name], "hc-memo-old") : null));
            }
          }
          area.append(visitTranscript(local, {patient_id: patient}).box);
        }
        area.scrollTop = 0;
        title.focus({preventScroll: true});
      } catch (error) {
        if (!current()) return;
        review.read = () => null;
        save.hidden = true;
        area.replaceChildren(el("p", error.status === 409 ?
          "訪問や処方などが見本と変わりました。初期化すると最初の見本を試せます。" :
          "見本を確認できませんでした。閉じて「試し方」から開き直してください。", "state-note", {role: "alert"}));
        counter.textContent = "";
      } finally {
        saving = area.inert = close.disabled = false;
      }
    }
    await apply("open");
  }

  async function openQrPractice() {
    const actor = await ready, scope = careScopeGuard();
    if (hc.actor !== actor || hc.readOnly) {
      announce("unavailable", "unavailable", "この見本は最初の担当薬剤師で開いてください。");
      return false;
    }
    if (!example.qr_practice) {
      unavailable();
      return false;
    }
    const {patient} = example;
    const base = {actor, patient, ...example.qr_practice};
    const samePatient = hcViewReads.follow(() => loaded && !resetting && scope() && scopeAllowsPatient(patient));
    if (!samePatient()) {
      announce("unavailable", "unavailable", "見本の患者が表示範囲にいません。「患者の範囲」を「全体」に戻してからお試しください。");
      return false;
    }
    announce("unavailable", null);
    const title = el("h2", "合成QR解析と文書ドラフトの見本", "", {id: "demo-qr-title", tabIndex: -1, autofocus: true});
    const close = el("button", "閉じる", "text-button", {type: "button"});
    const area = el("div", null, "demo-qr-content");
    const save = el("button", "選んだ内容を確認済みにする", "button button-primary", {type: "button", disabled: true});
    const counter = el("span", "合成QR解析の見本を開いています…", "hc-quiet", {role: "status"});
    const panel = el("dialog", null, "demo-panel", {id: "demo-qr", "aria-labelledby": title.id},
      el("header", null, "", el("div", null, "demo-top", title, close),
        typeof rxPatientHeading === "function" ? rxPatientHeading(patient) : el("p", `患者ID ${patient}`)),
      area, el("footer", null, "", counter, save));
    const current = () => panel.open && samePatient();
    const request = async payload => {
      const reply = await workerReply({
        type: "qr_practice",
        headers: {"content-type": "application/json", "x-mcs-csrf": hc.csrf},
        body: JSON.stringify({...base, ...payload}),
      });
      return {status: reply.status, body: JSON.parse(reply.body)};
    };
    let active = null, busy = false, refusalNote = "";
    const discard = key => {
      if (key && worker && loaded) request({action: "discard", request: key}).catch(() => {});
    };
    panel.onclose = () => {
      discard(active);
      panel.remove();
    };
    close.onclick = () => panel.close();
    panel.oncancel = event => { if (busy) event.preventDefault(); };
    document.body.append(panel);
    panel.showModal();

    function renderReview(data) {
      active = data.request;
      const selections = new Map(), editors = new Map();
      const nodes = [
        el("p", data.synthetic_notice),
        el("p", "実際に処理していない範囲: " + data.not_executed.join("・"), "hc-quiet"),
      ];
      const refresh = (changed = false) => {
        const count = selections.size;
        const editing = [...selections.values()].includes("editing");
        const confirmed = data.saved && !changed;
        save.disabled = !count || editing || busy || !!confirmed;
        counter.textContent = editing ? "内容を訂正するか、「採用」または「見送り」を選んでください。" :
          changed && data.saved ? "採否や内容を変更しました。下書きを作る前に、選んだ内容をもう一度確認してください。" :
          `${confirmed ? "確認済み" : "選択済み"} ${count} / ${data.candidates.length} 件`;
        if (changed && data.saved) handoff.remove();
      };
      for (const item of data.candidates) {
        const existingState = data.saved?.fields?.[item.id];
        const existingText = data.saved?.values?.[item.id] ?? item.proposed_text;
        if (existingState) selections.set(item.id, existingState);
        const badge = el("span", existingState ? decisionNames[existingState] : "未確認", "hc-quiet", {role: "status"});
        const input = el("textarea", null, "", {
          rows: 2, maxLength: data.text_limit, autocomplete: "off", spellcheck: false,
          "aria-label": item.label + "の採用内容",
        });
        input.value = existingText;
        input.hidden = existingState !== "edited";
        editors.set(item.id, input);
        const setChoice = choice => {
          input.hidden = choice !== "edited";
          if (choice === "accepted") input.value = item.proposed_text;
          const pending = choice === "edited" && (!input.value.trim() || input.value === item.proposed_text);
          selections.set(item.id, pending ? "editing" : choice);
          badge.textContent = pending ? "訂正中" : decisionNames[choice];
          refresh(true);
        };
        input.addEventListener("input", () => setChoice("edited"));
        const card = el("div", null, "demo-qr-card", {"data-qr-id": item.id},
          el("strong", `${item.kind_label} — ${item.label}`),
          el("p", `出典（見本QR文字列）: ${item.source_quote}`, "hc-quiet"),
          el("p", `候補内容: ${item.proposed_text}`),
          el("div", null, "demo-qr-actions",
            el("button", "採用", "button", {type: "button", onclick: () => setChoice("accepted")}),
            el("button", "訂正", "button", {type: "button", onclick: () => { setChoice("edited"); input.focus(); }}),
            el("button", "見送り", "button", {type: "button", onclick: () => setChoice("rejected")}),
            badge),
          input);
        nodes.push(card);
      }

      const adopted = data.saved?.adopted_facts || [];
      const handoff = el("section", null, "demo-qr-draft", {"aria-labelledby": "demo-qr-draft-title"},
        el("h3", "体験版の下書き", "", {id: "demo-qr-draft-title"}),
        el("p", "確認済みの候補のうち、採用した内容だけをこのタブで下書きにします。本体の記録には反映されず、確定や送信もできません。"));
      if (adopted.length) {
        const docSelect = el("select", null, "", {"aria-label": "体験版ドラフトの種類"},
          el("option", "報告書", "", {value: "pharmacy.report"}),
          el("option", "計画書", "", {value: "pharmacy.plan"}));
        if (data.draft?.doc_kind) docSelect.value = data.draft.doc_kind;
        const makeDraft = el("button", "採用した事実で体験版ドラフトを作成", "button button-primary", {
          type: "button",
          onclick: () => {
            if (handoff.isConnected && !handoff.hidden) apply("draft", {doc_kind: docSelect.value});
          },
        });
        handoff.append(el("div", null, "demo-qr-actions", docSelect, makeDraft));
        if (data.draft) {
          const output = el("div", null, "demo-qr-output",
            el("div", data.draft.watermark, "demo-watermark", {"data-watermark": "demo"}),
            el("p", data.draft.disclaimer, "hc-quiet"),
            el("pre", data.draft.preview_text, "demo-qr-preview-text"),
            el("div", null, "demo-qr-actions",
              el("button", "実配送・実送信を試す（拒否を確認）", "button", {
                type: "button", onclick: () => apply("deliver", {}),
              })));
          if (refusalNote) output.append(el("p", refusalNote, "demo-refusal", {role: "alert"}));
          docSelect.onchange = () => { output.hidden = docSelect.value !== data.draft.doc_kind; };
          handoff.append(output);
        }
      } else {
        handoff.append(el("p", "1件以上「採用」または「訂正」して確認済みにすると、体験版ドラフトを作成できます。", "hc-quiet"));
      }
      nodes.push(handoff);
      area.replaceChildren(...nodes);
      refresh();

      save.onclick = () => {
        if (save.disabled) return;
        const fields = Object.fromEntries(selections), values = {};
        for (const [id, state] of selections) {
          if (state !== "rejected") values[id] = editors.get(id).value;
        }
        apply("save", {fields, values});
      };
    }

    async function apply(action, changes) {
      if (!current() || busy) return;
      busy = action !== "open";
      area.inert = close.disabled = busy;
      save.disabled = true;
      try {
        const reply = await request({action, ...(active && {request: active}), ...changes});
        if (!current()) return;
        if (action === "deliver" && reply.status === 403 && reply.body?.error === "demo_delivery_refused") {
          refusalNote = reply.body.message || "体験版では実配送・実送信・正式確定はできません。";
          const refreshed = await request({action: "open"});
          if (!current()) return;
          if (refreshed.status !== 200) throw Object.assign(new Error("qr_practice"), {status: refreshed.status});
          busy = false;
          renderReview(refreshed.body);
          return;
        }
        if (reply.status !== 200) {
          throw Object.assign(new Error("qr_practice"), {status: reply.status});
        }
        if (action === "save" || action === "draft") refusalNote = "";
        busy = false;
        renderReview(reply.body);
      } catch (error) {
        if (!current()) return;
        save.disabled = true;
        area.replaceChildren(el("p", error.status === 409 ?
          "患者や処方が見本と変わりました。初期化すると最初の見本を試せます。" :
          "合成QR解析の見本を確認できませんでした。閉じて「試し方」から開き直してください。", "state-note", {role: "alert"}));
        counter.textContent = "";
      } finally {
        busy = area.inert = close.disabled = false;
      }
    }
    await apply("open", {});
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
      case "conversation": return openConversation();
      case "qr": return openQrPractice();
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
    // The hidden close button or a guide control moved back to the bar can still have focus.
    const focus = document.activeElement;
    if (closedPost && (focus === document.body || detail.contains(focus) || guide.contains(focus))) {
      help.focus({preventScroll: true});
    }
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
    // Closing the launcher disabled its button. Give the detail its real return target
    // before it closes, even in WebKit where blur can follow the mutation observer.
    if (destinationView.post) state.detailOpener = help;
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
    const previewMode = assets.preview === "true";
    worker = new Worker(new URL(assets.worker, base), {type: "module", credentials: previewMode ? "same-origin" : "omit"});
    worker.onerror = () => failed(loaded ? "stopped" : "network");
    worker.onmessage = receive;
    worker.postMessage(previewMode ? {type: "start", manifest: assets.manifest, preview: true} : {type: "start", manifest: assets.manifest});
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

  async function workerReply(message, signal) {
    const id = ++sequence;
    const abort = () => {
      waiting.get(id)?.reject(signal.reason);
      waiting.delete(id);
    };
    try {
      return await new Promise((resolve, reject) => {
        waiting.set(id, {resolve, reject});
        signal?.addEventListener("abort", abort, {once: true});
        worker.postMessage({...message, id});
        if (!watch) {
          ticked = performance.now();
          watch = setInterval(watchdog, PROBE);
        }
      });
    } finally {
      waiting.delete(id);
      signal?.removeEventListener("abort", abort);
    }
  }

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
    const headers = Object.fromEntries(new Headers(options.headers));
    const sample = conversation?.read(target.split("?")[0], url.searchParams, method, headers, options.body);
    if (sample) return sample;
    const reply = await workerReply({type: "request", method, target, headers, body: options.body || ""}, signal);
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
