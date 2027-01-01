"use strict";
// One search surface for the top bar and まとめ配信. The server remains authoritative for
// available groups, visibility, counts and ranking. Never persist a search or reuse old rows on return.
// An occupation's module declares the kinds of its own records in hc.modules.<name>.search.
// A module can register after this script. Read the declarations when opening a search.
function moduleSearchKinds() {
  return Object.fromEntries(hc.enabledModules({allowUnloadedMeta: true}).flatMap(({name: module, search}) =>
    Object.entries(search || {}).map(([source, kind]) => [source, {...kind, module}])));
}
function careSearchLabels() {
  return {
    patients: "患者台帳", rooms: "MCSルーム", chat: "MCS投稿", attachments: "添付ファイル",
    attachment_ocr: "添付の文字起こし", messages: "連絡", tasks: "タスク", notifications: "通知",
    visits: "訪問・予定", meetings: "会議", profiles: "患者情報", contacts: "患者の関係先", files: "写真・書類",
    ...Object.fromEntries(Object.entries(moduleSearchKinds()).map(([source, {label}]) => [source, label])),
    requests: "MCSの依頼", followups: "確認事項",
    summaries: "まとめ配信", handoffs: "連携サマリー", background: "患者の背景", measurements: "MCSの測定値",
    signals: "未解消のシグナル", registered: "MCS登録データ",
    facilities: "施設", organizations: "関係機関",
    staff: "職員", events: "職員の予定", drugs: "薬剤辞書", screens: "画面・設定"
  };
}
function careSearchGroups() {
  const groups = ["chat", "rooms", "attachments", "attachment_ocr", "followups", "registered", "drugs",
    "handoffs", "signals", "background", "measurements", "screens"];
  if (hc.summary) groups.push("summaries");
  if (opsAvailable()) groups.push("requests");
  if (!hc.enabled || hc.readOnly) return groups;
  groups.push("patients", "profiles", "contacts", "visits", "meetings");
  if (hc.actor) {
    groups.push("messages", "tasks", "notifications");
    if (hc.resident) groups.push("files");
  }
  if (hc.scope === "all") {
    groups.push("staff", "organizations", "facilities");
    if (hc.officeWide) groups.push("events");
  }
  // A kind that opens an office-wide screen is not a patient's record: only the whole scope lists it.
  for (const [source, {module, screen}] of Object.entries(moduleSearchKinds())) {
    if (hc.meta?.modules?.some(({name}) => name === module) && (!screen || hc.scope === "all")) groups.push(source);
  }
  return groups;
}

const CARE_SEARCH_MEMORY_MS = 120000;
function careSearchRetentionGuard({sameGeneration = true} = {}) {
  const inScope = careScopeGuard();
  const generation = sameGeneration && typeof state !== "undefined" ? state.generation : undefined;
  const {staffAdmin, officeWide, summary, personalViewer} = hc;
  const writeLevel = hc.meta?.write_level;
  const groupsKey = careSearchGroups().join(",");
  return () => inScope() &&
    (!sameGeneration || typeof state === "undefined" || state.generation === generation) &&
    hc.staffAdmin === staffAdmin &&
    hc.officeWide === officeWide &&
    hc.summary === summary &&
    hc.personalViewer === personalViewer &&
    hc.meta?.write_level === writeLevel &&
    careSearchGroups().join(",") === groupsKey;
}
function checkCareSearchScope() {
  $("open-search-all")?.checkSearchScope?.();
  for (const box of document.querySelectorAll?.(".care-search") || []) box.checkScope?.();
}
function installCareSearch() {
  const button = $("open-search-all");
  if (button.dataset.bound) return;
  button.hidden = false;
  button.dataset.bound = "1";
  // Only a deliberate navigation to a result offers a return. The closed dialog, excerpts
  // and original response must be collectible immediately, even during the return window.
  const label = button.querySelector("span"), title = button.title;
  let recent = null, expiry;
  function forget() {
    if (!recent) return;
    clearTimeout(expiry);
    recent = null;
    for (const back of document.querySelectorAll(".care-search-back")) back.remove();
    delete button.dataset.resume;
    button.setAttribute("aria-label", "全体検索");
    button.title = title;
    if (label) label.textContent = "検索";
  }
  button.rememberSearch = (q, group, order, key) => {
    forget();
    if (closingSession || document.hidden || !q || group === "screens") return;
    recent = {q, group, order, key, current: careSearchRetentionGuard({sameGeneration: false}), until: Date.now() + CARE_SEARCH_MEMORY_MS};
    expiry = setTimeout(forget, CARE_SEARCH_MEMORY_MS);
    button.dataset.resume = "1";
    button.title = "直前の条件で再検索（⌘K / Ctrl+K）";
    button.setAttribute("aria-label", "全体検索・直前の条件で再検索");
    if (label) label.textContent = "再検索";
  };
  button.checkSearchScope = () => {
    if (recent && (!recent.current() || document.hidden || Date.now() >= recent.until)) forget();
  };
  button.takeSearch = () => {
    button.checkSearchScope();
    const conditions = recent;
    forget();
    return conditions;
  };
  globalThis.addEventListener?.("pagehide", forget);
  document.addEventListener("visibilitychange", button.checkSearchScope);
  button.onclick = () => openCareSearch(button);
  document.addEventListener("keydown", event => {
    if (event.defaultPrevented || event.isComposing || event.keyCode === 229 || event.altKey || event.shiftKey ||
        !(event.ctrlKey || event.metaKey) || event.key?.toLowerCase() !== "k" || button.hidden || closingSession) return;
    const inside = event.target?.closest?.(".care-search");
    const modal = document.querySelector('dialog[open], [aria-modal="true"]');
    if (modal && !modal.contains(inside)) return;
    if (!inside && event.target?.closest?.('textarea, input, select, [contenteditable="true"]')) return;
    event.preventDefault();
    if (inside) inside.querySelector("input").focus();
    else openCareSearch(document.activeElement);
  });
}
function openCareSearch(opener) {
  if (closingSession || $("open-search-all").hidden || document.querySelector("dialog[open]")) return;
  const dialog = el("dialog", null, "care-search-dialog", {"aria-label": "全体検索"});
  dialog.dataset.keepSnapshot = "1";
  let viewport, openedResult = false;
  const close = (follow = false) => {
    if (!dialog.open) return;
    openedResult = follow;
    tool.cancel();
    dialog.close();
  };
  const tool = careSearchSection(() => dialog.open, close);
  dialog.onclose = () => {
    viewport?.abort();
    tool.cancel();
    dialog.remove();
    if (!openedResult && !closingSession && opener?.isConnected) opener.focus({preventScroll: true});
  };
  dialog.append(tool.box);
  document.body.append(dialog);
  dialog.showModal();
  viewport = fitReviewViewport(dialog);
  const previous = $("open-search-all").takeSearch?.();
  if (previous) tool.resume(previous);
  else tool.input.focus({preventScroll: true});
}

// Match against already visible navigation titles, never a configuration value or a hidden screen.
function searchScreenLinks(terms) {
  const visible = hcScreens.visible();
  const choices = visible.map(({key, label}) => [key, label]);
  if (hcScreens.definition("office")) {
    for (const [key, name] of officeChoices()) choices.push(["office", name, key]);
  }
  return choices.filter(([, label]) => terms.every(term => searchLabelKey(label).includes(term)))
    .map(([screen, title, section]) => ({source: "screens", screen, title, section}));
}
function searchLabelKey(value) {
  return String(value).normalize("NFKC").toLowerCase().replace(/\s+/gu, "");
}
// Only text nodes are inserted. Keep the original spelling and offsets through NFKC expansions,
// half-width voiced kana and supplementary characters. Never interpret a search term as a regexp.
function searchResultText(value, terms, className, name = false) {
  const text = String(value || "");
  const key = raw => {
    const s = searchLabelKey(raw);
    return name ? s.replace(/[ぁ-ゖ]/gu, c => String.fromCodePoint(c.codePointAt(0) + 96)) : s;
  };
  let folded = "";
  const offsets = [];
  for (const {0: chunk, index} of text.matchAll(/.[\p{M}ﾞﾟ]*/gsu)) {
    const part = key(chunk);
    folded += part;
    for (let i = 0; i < part.length; ++i) offsets.push([index, index + chunk.length]);
  }
  const spans = [];
  for (const term of terms) {
    const word = key(term);
    if (!word) continue;
    for (let at = folded.indexOf(word); at >= 0; at = folded.indexOf(word, at + word.length)) {
      spans.push([offsets[at][0], offsets[at + word.length - 1][1]]);
    }
  }
  const merged = [];
  for (const span of spans.sort((a, b) => a[0] - b[0])) {
    const last = merged.at(-1);
    if (last && last[1] >= span[0]) last[1] = Math.max(last[1], span[1]);
    else merged.push(span);
  }
  return searchMarkedText(text, merged, className);
}
function searchMarkedText(text, spans, className) {
  const node = el("span", text, className);
  if (spans.length) markBody(node, text, spans);
  return node;
}
// A source that compares whole amounts, as 5mg against 15mg, says which part it hit. Its offsets count code points.
function searchAmountText(text, spans, className) {
  const letters = Array.from(text), offset = at => letters.slice(0, at).join("").length;
  const node = searchMarkedText(text, spans.map(([start, end]) => [offset(start), offset(end)]), className);
  for (const mark of node.querySelectorAll("mark")) {
    if (/\d/u.test(searchLabelKey(mark.textContent))) mark.className += " hit-amount";
  }
  return node;
}

function searchBackButton(opener) {
  const top = $("open-search-all");
  top.checkSearchScope?.();
  if (!top.dataset.resume) return null;
  return el("button", null, "text-button care-search-back", {type: "button",
    onclick: () => openCareSearch(opener)}, icon("search"), "検索結果に戻る");
}
function openCollabSearchHit(section, id, reply) {
  if (!Number.isSafeInteger(reply) || reply <= 0) return setScreen("collab", {section, id});
  const current = careScopeGuard(), focus = document.activeElement;
  const task = section === "tasks", name = task ? "コメント" : "返信";
  return setScreen("collab", {section, id, onOpened: opened => {
    if (opened !== id || !current() || hc.mode !== "collab" || !hc.page?.isConnected) return;
    const detail = hc.page.querySelector(".feed-detail");
    const card = detail?.querySelector(".feed-card")?.firstElementChild;
    if (card?.dataset[task ? "taskId" : "messageId"] !== String(id)) return;
    const thread = card.querySelector(".collab-thread");
    const list = thread?.querySelector(".collab-reply-list");
    if (!list) return;
    const entries = [...list.querySelectorAll(".collab-reply-item")].filter(node => node.dataset.replyId === String(reply));
    let target;
    if (entries.length === 1) {
      target = entries[0];
      target.classList.add("thread-search-hit");
      target.prepend(el("div", null, "thread-search-head", el("strong", "検索した" + name, "hit-reason"),
        searchBackButton(target)));
    } else {
      target = el("p", "検索した" + name + "を現在の内容で確認できませんでした。", "state-note", {role: "status"});
      const back = searchBackButton(target);
      if (back) target.append(back);
      list.prepend(target);
    }
    // A slow read must not interrupt typing or pull the reader back after another action.
    if (document.activeElement !== focus && document.activeElement !== document.body) return;
    thread.open = true;
    focusSearchTarget(target);
    const bar = detail.querySelector(".feed-paging");
    if (bar?.getBoundingClientRect) {
      const gap = target.getBoundingClientRect().top - bar.getBoundingClientRect().bottom - 8;
      if (gap < 0) scroller(detail, scroller()).scrollTop += gap;
    }
  }});
}
function searchRegisterField(item) {
  if (item.source === "meetings") return "meeting_id";
  if (item.source === "files") return "file_id";
  // One kind may cover several record types, each with its own number. A row names exactly one.
  const fields = Object.keys(moduleSearchKinds()[item.source]?.records || {}).filter(field => item[field] != null);
  return fields.length === 1 ? fields[0] : null;
}
function searchHitHeading(target, text, found) {
  const bar = el("div", null, "register-search-head", el("strong", text, found ? "hit-reason" : "state-note"));
  const back = searchBackButton(target);
  if (back) bar.append(back);
  if (!found) bar.setAttribute("role", "status");
  return bar;
}
// A day and a module's office-wide table each load on their own. Pass only a numeric identity,
// never the result text, and never move focus after the reader has started using the page.
function searchListTarget(source, id, created) {
  if (!Number.isSafeInteger(id) || id <= 0) return null;
  // Staff events may be deleted. SQLite can give their row number to a later event.
  if (source === "events" && !Number.isFinite(created)) return null;
  const current = careScopeGuard();
  const active = () => current() && canFocusCareTarget();
  return {id, created, module: moduleSearchKinds()[source]?.module, active, current, show(list, row, heading, missing = "") {
    if (!active() || !list?.isConnected) return;
    const label = "検索した" + careSearchLabels()[source];
    if (!row || !heading) {
      const note = searchHitHeading(list, missing || label + "を現在の一覧で確認できませんでした。", false);
      list.prepend(note);
      note.tabIndex = -1;
      focusReadingStart(note);
      return;
    }
    row.classList.add("register-search-hit");
    heading.prepend(searchHitHeading(row, label, true));
    row.tabIndex = -1;
    focusReadingStart(row);
  }};
}
async function focusRegisterHit(section, record, current) {
  const heading = section?.querySelector("h3");
  if (!heading) return;
  const {key, field, label} = record;
  const signal = heading.registerFocus;
  const active = () => current() && section.isConnected && !document.hidden && !signal?.aborted &&
    signal === heading.registerFocus && document.activeElement === heading;
  await section.registerReady;
  if (!current() || !section.isConnected) return;
  // A failed history read gives no evidence that the selected record is missing.
  if (section.querySelector('[data-retry-history="' + field + '"]') ||
      field === "file_id" && section.querySelector(".read-problem")) return;
  if (!active()) return;
  const selector = field === "file_id" ? '[data-file-id="' + record.id + '"]' : '[data-register-record="' + key + '"]';
  const ownedRows = rows => record.module && record.target ?
    [...rows].filter(node => node.dataset.registerModule === record.module) : rows;
  let matches = ownedRows(section.querySelectorAll(selector));
  let older = false, unavailable = false;
  const history = !matches.length && section.querySelector('[data-history-field="' + field + '"]');
  if (history) {
    const pending = el("p", "以前の記録を確認しています…", "state-note", {role: "status"});
    heading.parentNode.after(pending);
    try {older = await history.showOlderRecord(record, active);}
    catch {unavailable = true;}
    finally {pending.remove();}
    if (!active()) return;
    matches = ownedRows(section.querySelectorAll(selector));
  }
  // Mark the description of a photo or paper, beside its buttons. Search never opens the file.
  const found = matches.length === 1 ? matches[0] : null, candidate = field === "file_id" ? found?.firstElementChild : found;
  // A dated instruction may refer to a superseded edition. Check the row
  // actually rendered, including one just retrieved from older history.
  if (record.field !== "document_id" && record.expectedVersion != null && (!Number.isSafeInteger(record.expectedVersion) ||
      record.expectedVersion < 1 || candidate?.registerVersion !== record.expectedVersion)) {
    heading.parentNode.after(searchHitHeading(heading,
      `選んだ${record.targetName}の版を確認できません。移動元に戻り、表示を更新してください。`, false));
    return;
  }
  const work = record.workTarget;
  const needsMatch = work?.documentKind || (work?.visit && candidate?.matchesWorkTarget);
  const hit = needsMatch && !candidate?.matchesWorkTarget?.(work) ? null : candidate;
  // A row number is valid for this navigation only. Do not keep it in the chart's shared work target.
  const line = record.line != null && hit?.openRegisterLine?.(work, record.line);
  if (record.line != null && !line) {
    heading.parentNode.after(searchHitHeading(heading,
      `選んだ${record.targetName}の行を確認できません。移動元に戻り、表示を更新してください。`, false));
    return;
  }
  const missing = unavailable ? "以前の記録を読み込めませんでした。" : record.caption ?
    record.caption + "を現在の一覧で確認できませんでした。" : record.target ?
    `この一覧で検索した${record.targetName}を特定できませんでした。` : "この一覧で検索した記録を特定できませんでした。";
  const target = hit?.matches("details") ? hit.querySelector("summary") :
    hit?.matches("tr") ? hit.querySelector(".hc-toggle") : hit || heading;
  const caption = record.caption || "検索した" + label;
  const bar = searchHitHeading(target, hit ? caption + (older ? "（履歴）" : "") : missing, Boolean(hit));
  if (!hit) {
    heading.parentNode.after(bar);
    return;
  }
  hit.classList.add("register-search-hit");
  // Search only highlights a document. Only an explicit request to open it enters the detail view.
  if (record.openDocument && hit.openDocument) return hit.openDocument(record.workTarget);
  // A table toggle opens an editor, so leave that up to the reader.
  const outer = hit.parentNode.closest("details");
  if (outer) outer.open = true;
  if (hit.matches("details")) {
    hit.open = true;
    target.after(bar);
  } else if (hit.matches("tr")) {
    bar.onclick = event => event.stopPropagation();
    target.parentNode.prepend(bar);
  } else hit.prepend(bar);
  focusRegisterSection(section, line || target);
}
function openRegisterSearchHit(item, section, {caption, openDocument, workTarget, expectedVersion, line, navigate} = {}) {
  const patient = item.patient_id, field = searchRegisterField(item);
  const key = field && registerRecordKey(item, field);
  // A profession can have both register entries and shared documents with the same number.
  const kind = moduleSearchKinds()[item.source];
  const workspace = kind?.workspace && kind.section === section;
  const sheet = !workspace && {document_id: "documents", file_id: "files"}[field];
  const options = {patient, tab: sheet ? "sheet" : "edit", section: sheet || section};
  const back = workTarget?.back;
  if (back?.changeWork && back.screen === hc.mode && workTarget.patient === patient) {
    options.chartOrigin = {...back, patientId: patient, current: careScopeGuard()};
  }
  // The return route of a particular document belongs to that row, not the whole chart.
  if (workspace) {
    if (!key || (workTarget?.patient != null && workTarget.patient !== patient)) return;
    options.workTarget = {patient, section, current: careRangeGuard()};
  } else if (workTarget && !sheet) options.workTarget = workTarget;
  if (key) {
    const declaredTarget = kind?.target || null;
    const target = declaredTarget || {};
    if ((expectedVersion != null && !target.version) || (line != null && !target.lines)) return;
    const current = careScopeGuard(), intent = scopeRequest, generation = state.generation;
    const reload = Boolean(target.reload);
    const active = () => current() && (!(sheet || workspace || line != null || reload) || intent === scopeRequest) &&
      (!reload || generation === state.generation && scopeAllowsPatient(patient)) &&
      hc.mode === "patients" && hc.patient === patient &&
      hc.patientIdentity?.patient_id === patient;
    const label = kind?.records[field] || careSearchLabels()[item.source];
    const record = {key, field, label, patient, id: item[field], version: expectedVersion, caption, openDocument,
      workTarget, expectedVersion, line, module: kind?.module, source: item.source, target: declaredTarget,
      targetName: target.name || label};
    options.onShown = tab => {
      if (tab !== options.tab || !active()) return;
      const card = hc.page?.querySelector('[data-register-section="' + options.section + '"]');
      if (sheet) {
        if (!canFocusCareTarget()) return;
        const loading = !card && hc.page?.querySelector(".sheet-loading");
        if (loading) {
          // The part that lists it could not be read. Say so, and look for the same record after a retry.
          loading.afterRetry = () => options.onShown(tab);
          loading.prepend(searchHitHeading(loading, (caption || "検索した" + label) + "はまだ確認できていません。", false));
          return;
        }
        focusRegisterSection(card);
      }
      return focusRegisterHit(card, record, active).catch(error => {if (active()) fail(error);});
    };
    if (reload) options.onShown.retryRegisterHit = card => {
      if (!active() || !card.isConnected) return;
      focusRegisterSection(card);
      return focusRegisterHit(card, record, active);
    };
  }
  return navigate ? navigate(options) : setScreen("patients", options);
}
function searchHitAction(item) {
  const {source, patient_id: patient, project_id: project, message_id: message} = item;
  const kind = moduleSearchKinds()[source];
  if (source === "screens") return () => setScreen(item.screen, {section: item.section});
  if (source === "messages" || source === "tasks" || source === "notifications") {
    if (item.root_id) return () => openCollabSearchHit("messages", item.root_id,
      source === "messages" && message !== item.root_id ? message : null);
    if (item.task_id) return () => openCollabSearchHit("tasks", item.task_id, item.comment_id);
    if (message && project) return () => openLinkedMessage(project, message);
    if (patient) return () => openPatient(patient);
    return () => setScreen("collab", {section: "notifications"});
  }
  if (source === "facilities" && item.facility_id) return () => setScreen("facilities", {facility: item.facility_id});
  if (source === "staff" || source === "organizations") {
    return () => setScreen("office", {section: "staff", staff: item.staff_id, organization: item.organization_id});
  }
  if (source === "events" && item.date) return () => setScreen("visits",
    {date: item.date, searchTarget: searchListTarget(source, item.event_id, item.event_created_at)});
  if (kind?.screen) return () => setScreen(kind.screen, {searchTarget: searchListTarget(source, item[kind.id])});
  if (patient) {
    if ((source === "visits" || kind?.visitWork) && item.visit_id && item.date) {
      return () => {
        const section = {visit: item.visit_id, date: item.date};
        if (kind) {
          section.searchWork = searchListTarget(source, item[kind.id]);
          if (!section.searchWork) return setScreen("patients", {patient, tab: "visits"});
        }
        return setScreen("patients", {patient, tab: "visits", section});
      };
    }
    if (source === "files") return () => openRegisterSearchHit(item, "files", {caption: "検索した写真・書類"});
    if (source === "profiles" && item.section === "profile") return () => setScreen("patients", {patient, tab: "profile"});
    const section = kind ? kind.section :
      {profiles: item.section, contacts: item.section, visits: item.kind, meetings: "meetings"}[source];
    if (section && /^[a-z_]+$/.test(section)) return () => openRegisterSearchHit(item, section);
    return () => openPatient(patient);
  }
  if (!project) return null;
  if (source === "requests" && (!Number.isSafeInteger(item.request_id) || item.request_id <= 0)) return null;
  if (["registered", "requests", "handoffs"].includes(source) ||
      !message && ["signals", "background", "measurements"].includes(source)) return async () => {
    const current = careScopeGuard();
    const opening = openLinkedPatient(project);
    const request = state.patientRequest;
    await opening;
    if (!current() || request !== state.patientRequest || !channelIds(currentChannel()).includes(project) ||
        !scopeAllowsProject(project)) return;
    if (source === "registered") {
      const {dataset, dataset_index: index, row_index: row, generation} = item;
      const located = generation && Number.isSafeInteger(index) && index >= 0 && Number.isSafeInteger(row) && row >= 0;
      return showView("registered", {registeredAt: located ? {dataset, index, row, project, generation, match: row} : null});
    }
    if (source === "signals" || source === "measurements") return showView(source);
    if (source === "handoffs" || source === "background") return togglePatientContext({expand: true});
    return openRequestsPanel(state.project, item.status, false, {id: item.request_id, project, current, back: searchBackButton});
  };
  if (message) return async () => {
    // A patient or sender name alone has no match in the post body to verify.
    const inText = source === "attachment_ocr" || source === "chat" && item.reason !== "name";
    const opened = await openLinkedMessage(project, message, null, inText ? item : null);
    if (!opened || state.detailProject !== project || !$("detail").classList.contains("open")) return;
    const back = searchBackButton($("close-detail"));
    if (back) $("detail").append(back);
  };
  return () => openLinkedPatient(project);
}
function searchHitDate(item) {
  const date = item.at ?? item.posted_at_ts;
  if (Number.isFinite(date) && date > 0) return postTime(date);
  if (typeof date !== "string" || !date) return "";
  if (/^\d{4}-\d{2}-\d{2}$/.test(date)) return date.replaceAll("-", "/");
  const instant = Date.parse(date);
  return Number.isFinite(instant) ? postTime(instant / 1000) : "";
}
function searchHitState(item) {
  if (item.source === "background" && item.subject) {
    return Object.hasOwn(subjectLabels, item.subject) ? subjectLabels[item.subject] : "対象未確認";
  }
  if (item.last_obtained) return "最新の取得に失敗・前回取得分";
  if (item.voided) return "取消済み";
  if (item.historical) return "過去の記録";
  if (item.source_state === "stale") return "元の投稿に変更あり";
  if (item.source_state === "source_missing") return "元の投稿を確認できません";
  if (item.ended_on) return "終了日 " + item.ended_on;
  if (item.kind === "comment") return "コメント";
  if (item.source === "messages" && item.message_id && item.root_id && item.message_id !== item.root_id) return "返信";
  if (item.source === "requests" && item.status) return requestStatusLabel(item.status);
  const labels = {patients: PATIENT_STATUS, visits: VISIT_STATUS, tasks: TASK_STATUSES};
  // An occupation's module words the statuses of its own records. It is absent on MCS-only boards.
  for (const module of hc.enabledModules({allowUnloadedMeta: true})) Object.assign(labels, module.searchStatus);
  const states = labels[item.source] || {draft: "下書き", confirmed: "確定", cancelled: "取消", done: "完了"};
  return Object.hasOwn(states, item.status) ? states[item.status] : undefined;
}
// Use only numeric record identifiers, never titles or text. Positions can change on a fresh read.
function searchHitKey(item) {
  const field = searchRegisterField(item);
  if (field) {
    const key = registerRecordKey(item, field), kind = moduleSearchKinds()[item.source];
    // The short-lived return key names the declaring occupation and kind, not only the numeric compatibility key.
    return key && kind?.module ? JSON.stringify(["module-record", kind.module, item.source, key]) : key;
  }
  const id = {patients: "patient", rooms: "project", chat: "message", attachments: "attachment",
    attachment_ocr: "artifact", messages: "message", tasks: "task", notifications: "notification",
    requests: "request", visits: "visit", files: "file", facilities: "facility",
    staff: "staff", organizations: "organization", events: "event"}[item.source];
  const number = item[id ? id + "_id" : moduleSearchKinds()[item.source]?.id];
  if (!Number.isSafeInteger(number)) return null;
  if (item.source === "events") return Number.isFinite(item.event_created_at) ?
    JSON.stringify(["events", number, item.event_created_at]) : null;
  if (item.kind === "comment" && !Number.isSafeInteger(item.comment_id)) return null;
  return JSON.stringify([item.source, item.patient_id, item.project_id, number, item.message_id, item.page, item.comment_id]);
}
function searchHitRow(item, terms, follow) {
  const {source, patient_id: patient, project_id: project, title, patient_name: name} = item;
  const date = searchHitDate(item);
  const heading = title || name || item.author || careSearchLabels()[source];
  const kind = moduleSearchKinds()[source];
  // The amounts a source located are already marked. A digit of the query must not also mark a patient's number.
  const {highlight} = item, words = highlight ? terms.filter(term => !/\d/u.test(term)) : terms;
  const headingText = highlight && title ? searchAmountText(title, highlight.title, "hit-title") :
    searchResultText(heading, words, "hit-title", true);
  const excerpt = item.excerpt && item.excerpt !== heading && (highlight ?
    searchAmountText(item.excerpt, highlight.excerpt, "hit-excerpt") : searchResultText(item.excerpt, words, "hit-excerpt"));
  // A long heading, such as a list of medicines, may end before the actual match.
  // Keep the identity and date together, then show the evidence before unrelated names.
  const lead = kind?.titleLabel && name && title && name !== title && excerpt &&
    (excerpt.querySelector(".hit-amount") ? !headingText.querySelector(".hit-amount") :
      excerpt.querySelector("mark") && !headingText.querySelector("mark"));
  const subject = name && name !== heading && !lead ? name : "";
  const who = [item.sender_name, item.author, item.assignee, item.kana].filter(value => value && value !== heading);
  const numbers = [patient && "患者ID " + patient, project && "MCS ID " + project, item.staff_id && "職員ID " + item.staff_id];
  const label = [subject, ...who, ...numbers, item.page && "添付 " + item.page + "ページ"].filter(Boolean).join(" · ");
  const stateLabel = searchHitState(item);
  const action = searchHitAction(item);
  const row = el(action ? "button" : "div", null, "search-hit");
  if (action) {
    row.type = "button";
    row.searchKey = searchHitKey(item);
    row.onclick = () => follow(action, row.searchKey);
    if (source === "attachment_ocr") {
      row.setAttribute("aria-label", [heading, label, date, item.excerpt, "添付の" + item.page + "ページを開く"].join("　"));
    }
  }
  const headline = el("span", null, "hit-top", lead ? searchResultText(name, words, "hit-title", true) : headingText);
  // A unit or contact opens its parent. The parent's ID distinguishes namesakes but isn't searched.
  const parent = source === "facilities" && item.facility_id ? `施設ID ${item.facility_id}` :
    source === "organizations" && item.organization_id ? `事業所ID ${item.organization_id}` : "";
  if (parent) {
    if (excerpt) excerpt.prepend(el("span", parent + "　", "hit-who"));
    else headline.append(el("span", parent, "hit-who"));
  }
  if (stateLabel) headline.append(el("span", stateLabel, "hit-state"));
  const reason = {exact: "完全一致", id: "ID一致", alias: "別名・コード", name: "名前で一致"}[item.reason];
  if (reason) headline.append(el("span", reason, "hit-reason"));
  if (date) headline.append(el("time", date, "hit-date"));
  const content = el("span", null, "hit-content", headline);
  if (label) content.append(searchResultText(label, words, "hit-who", true));
  if (excerpt) content.append(excerpt);
  if (lead) {
    headingText.className = "";
    content.append(el("span", kind.titleLabel + "　", "hit-who", headingText));
  }
  row.append(content);
  if (action) row.append(icon("chevron"));
  return el("li", null, "", row);
}

function searchCoverageText(coverage, picked) {
  if (!coverage || coverage.range_complete) return "";
  const parts = [];
  if (coverage.scan_interrupted) parts.push("時間内に終わらなかった範囲");
  if (coverage.rooms_incomplete) parts.push(`取得が完了していない部屋${coverage.rooms_incomplete}件`);
  if (coverage.body_unavailable && picked !== "attachment_ocr") {
    parts.push(`本文を取得できていない投稿${coverage.body_unavailable}件`);
  }
  if (picked !== "chat") {
    if (coverage.ocr_skipped === "disabled") parts.push("添付OCRは設定で無効");
    else if (coverage.ocr_skipped === "settings") parts.push("添付OCRの設定を確認できません");
    else if (coverage.ocr_skipped) parts.push("添付OCRの記録を参照できません");
    else if (coverage.ocr_pending) parts.push(`OCRで検索できない添付${coverage.ocr_pending}件`);
  }
  return parts.length ? `検索できていない部分があります（${parts.join("、")}）。` : "";
}

function searchReadingNotes(data, picked, retryTypes) {
  const notes = [];
  if (data.missing?.includes("ledger")) notes.push("患者台帳や連絡・タスクを読み込めませんでした。");
  if (data.missing?.includes("snapshot")) notes.push("MCSの公開データを読み込めませんでした。");
  if (data.operator_required) notes.push("操作者を選ぶと、連絡・タスクや自分宛ての通知も探せます。");
  const coverage = searchCoverageText(data.coverage, picked);
  if (coverage) notes.push(coverage);
  for (const [key, description] of Object.entries({
    unavailable: "利用できません", interrupted: "時間内に検索を完了できませんでした",
    incomplete: "未取得または確認できない情報があります", limited: "候補の一部を表示しています"
  })) {
    const labels = data.groups.filter(g => g.problem === key && !retryTypes.has(g.source)).map(g => careSearchLabels()[g.source]);
    if (labels.length) notes.push(labels.join("・") + "は" + description + "。");
  }
  return notes;
}
function searchResultSummary(data, count, {picked, groups, retry, filter}) {
  const retryTypes = new Set(data.groups.filter(g => picked === "all" && g.problem === "interrupted" &&
    groups.has(g.source)).map(g => g.source));
  const notes = searchReadingNotes(data, picked, retryTypes);
  const partial = notes.length || retryTypes.size;
  const interrupted = data.coverage?.scan_interrupted || data.groups.some(g => g.problem === "interrupted");
  const unavailable = data.groups.every(g => g.source === "screens" || g.problem === "unavailable") && notes.length;
  const total = count.toLocaleString("ja-JP") + "件";
  const message = count ? (partial ? "検索できた分で" : "") + total + "一致" :
    interrupted ? "時間内に検索を完了できませんでした。" :
    unavailable ? "対象の記録を検索できませんでした。" :
    notes.length ? "検索できた範囲では一致する記録がありません。" : "一致する記録はありません。";
  const limit = picked !== "all" && data.groups.some(g => g.more) ? "（上位" + data.items.length + "件を表示）" : "";
  // For one selected type the total is also the group count, including any limit.
  const heading = count && picked !== "all" ? el("h3", careSearchLabels()[picked], "search-group-label") : null;
  const info = el("div", null, "search-summary", heading, el("span", message + limit, "search-count", {role: "status"}));
  if (partial) {
    const pending = retryTypes.size ? `（未完了${retryTypes.size}種類）` : "";
    const details = el("details", null, "search-coverage", el("summary", "検索範囲", "",
      {"aria-label": "検索範囲の詳細" + pending}, el("span", "の詳細"), pending));
    details.open = !count;
    if (retryTypes.size) {
      const choices = el("div", null, "search-shortcuts", {role: "group", "aria-label": "未完了の種類を選んで再検索"});
      for (const source of retryTypes) {
        const name = careSearchLabels()[source];
        const button = el("button", name, "search-filter search-retry-kind", {type: "button",
          "aria-label": name + "だけを検索し直す", onclick: () => filter(source, "retry")});
        button.dataset.source = source;
        choices.append(button);
      }
      details.append(el("p", "選んだ種類だけを検索し直せます。患者の範囲を絞る方法もあります。"), choices);
    } else if (interrupted) details.append(el("p", "患者の範囲を絞ると、検索する記録を減らせます。"));
    details.append(...notes.map(note => el("p", note)));
    if (interrupted || data.missing?.length || data.groups.some(g => g.problem === "unavailable" && g.source !== "drugs")) {
      details.append(el("button", retryTypes.size ? "全体を検索し直す" : "検索し直す", "text-button", {type: "button", onclick: retry}));
    }
    info.append(details);
  }
  return {info, interrupted};
}
function searchResultGroup(group, rows, {terms, follow, filter, all}) {
  const {source, count, more} = group;
  const label = careSearchLabels()[source];
  const shown = all ? rows.slice(0, 3) : rows;
  const box = el("section", null, "search-group", {"aria-label": label});
  if (all) {
    const heading = el("h3", label, "", el("span", count.toLocaleString("ja-JP"), "hit-count"));
    const bar = el("div", null, "search-group-head", heading);
    if (more || rows.length > shown.length) {
      const action = count > 100 ? "上位100件を見る" : "一覧表示";
      bar.append(el("button", action, "text-button search-more", {type: "button",
        "aria-label": label + "の検索結果を" + action, onclick: () => filter(source)}));
    }
    box.append(bar);
  }
  box.append(el("ul", null, "search-hits", shown.map(row => searchHitRow(row, terms, follow))));
  if (!all && more) box.append(el("p", "上位" + rows.length + "件を表示しています。検索語を足すと絞り込めます。", "hc-quiet"));
  return box;
}

// Only the page can create navigation entries. Check the server's counts against its rows
// so an incomplete or stale reply cannot look like a successful search with no matches.
function validSearchPage(data, picked, groups) {
  if (!Array.isArray(data?.items) || !Array.isArray(data.groups) ||
      data.missing != null && (!Array.isArray(data.missing) || data.missing.some(key => !["snapshot", "ledger"].includes(key))) ||
      !data.groups.length && !data.missing?.length) return false;
  const counts = new Map();
  for (const group of data.groups) {
    if (!group || group.source === "screens" || !Object.hasOwn(careSearchLabels(), group.source) ||
        counts.has(group.source) || picked !== "all" && picked !== group.source ||
        !Number.isSafeInteger(group.count) || group.count < 0 ||
        group.problem && !["unavailable", "incomplete", "interrupted", "limited"].includes(group.problem)) return false;
    counts.set(group.source, 0);
  }
  for (const item of data.items) {
    if (!item || !counts.has(item.source) || !groups.has(item.source) ||
        item.project_id && !scopeAllowsProject(item.project_id) || item.patient_id && !scopeAllowsPatient(item.patient_id)) return false;
    counts.set(item.source, counts.get(item.source) + 1);
  }
  return data.groups.every(({source, count, more}) => {
    const received = counts.get(source);
    return more ? received > 0 && received < count : received === count;
  });
}

// Keep the best match in view by default. Only offer a second layout when
// the row overflows, without measuring every chip or fetching the page again.
function searchFilterLayout(chips, summary, expanded) {
  const text = el("span");
  const count = chips.children.length + "種類";
  const toggle = el("button", null, "text-button search-types", {type: "button"}, text,
    el("span", count, "search-type-count", {"aria-hidden": "true"}), icon("chevron"));
  summary.append(toggle);
  const observer = globalThis.ResizeObserver && new ResizeObserver(fit);
  function fit() {
    if (!chips.isConnected) {observer?.disconnect(); return;}
    // A short window (e.g. the on-screen keyboard) starts with no row at all.
    const fits = chips.clientWidth > 0 && chips.scrollWidth <= chips.clientWidth + 1;
    if (!expanded && fits && document.activeElement === toggle) chips.children[0].focus({preventScroll: true});
    toggle.hidden = !expanded && fits;
  }
  function show(open) {
    expanded = open;
    chips.classList.toggle("is-expanded", open);
    toggle.setAttribute("aria-expanded", String(open));
    text.textContent = open ? "折りたたむ" : count + "を展開";
    toggle.setAttribute("aria-label", text.textContent);
    fit();
  }
  toggle.onclick = () => show(!expanded);
  show(Boolean(expanded));
  observer?.observe(chips);
  return observer;
}

function careSearchSection(current, close = null) {
  const box = el("section", null, "care-search", {"aria-label": "全体検索"});
  const input = el("input", null, "search-input", {type: "search", "aria-label": "全体検索のキーワード",
    placeholder: "検索語を入力", autocomplete: "off", spellcheck: false, enterKeyHint: "search"});
  const clear = el("button", null, "search-clear", {type: "button", "aria-label": "検索語を消す"}, icon("close"));
  const field = el("div", null, "search-entry", icon("search"), input, clear);
  const submit = el("button", "検索", "button button-primary", {type: "submit"});
  const form = el("form", null, "search-line", {role: "search", autocomplete: "off"}, field, submit);
  const scope = el("span", null, "search-scope");
  const head = el("div", null, "search-top", el("h2", "全体検索"), scope);
  if (close) head.append(el("button", null, "search-exit", {type: "button", "aria-label": "全体検索を閉じる",
    onclick: () => close()}, icon("close")));
  const group = el("select", null, "", {"aria-label": "検索する種類"});
  const order = pickList([["relevance", "一致度順"], ["latest", "新しい順"]]);
  order.setAttribute("aria-label", "検索結果の並び順");
  // Keep the way out of a filter within reach even on the last hit or during a slow read.
  const clearGroup = el("button", null, "text-button search-reset", {type: "button",
    "aria-label": "種類の絞り込みを解除してすべての種類に戻る", title: "すべての種類に戻る"},
    el("span", "すべての種類に戻る"), el("span", "解除"));
  const controls = el("div", null, "search-controls", el("div", null, "search-kind", group, clearGroup), order);
  const body = el("div", null, "search-output");
  box.append(el("div", null, "search-toolbar", head, form), controls, body);

  let inScope, groups, requested, filterLayout, broad = null;
  let suspended = null, suspendExpiry = null;
  const reads = sectionRuntime({index: 0}, "index");
  const active = () => box.isConnected && !box.hidden && current() && inScope();
  const lookup = bindDebouncedSearch(input, () => requested, () => search(), {delay: 300, enabled: active});
  function forgetSuspended() {
    if (!suspended) return;
    clearTimeout(suspendExpiry);
    suspendExpiry = null;
    suspended = null;
  }
  function checkSuspended() {
    if (suspended && (!suspended.current() || document.hidden || closingSession || Date.now() >= suspended.until)) {
      forgetSuspended();
    }
  }
  function stopRead() {
    reads.cancel();
    filterLayout?.disconnect();
    filterLayout = null;
    body.removeAttribute("aria-busy");
  }
  function cancel() {
    lookup.cancel();
    stopRead();
    broad = null;
    requested = "";
  }
  const onVisibility = () => {
    if (document.hidden) {
      forgetSuspended();
      if (!box.hidden) start();
    } else checkSuspended();
  };
  const onPageHide = () => {
    forgetSuspended();
    cancel();
    start();
  };
  if (!close) {
    document.addEventListener?.("visibilitychange", onVisibility);
    globalThis.addEventListener?.("pagehide", onPageHide);
  }
  current.signal?.addEventListener?.("abort", () => {
    forgetSuspended();
    if (!close) {
      document.removeEventListener?.("visibilitychange", onVisibility);
      globalThis.removeEventListener?.("pagehide", onPageHide);
    }
    cancel();
  }, {once: true});
  function start() {
    cancel();
    inScope = careScopeGuard();
    scope.textContent = "対象　" + scopeLabel();
    scope.title = scope.textContent;
    groups = new Set(careSearchGroups());
    group.replaceChildren(new Option("すべての種類", "all"),
      ...Object.entries(careSearchLabels()).filter(([source]) => groups.has(source))
        .map(([source, label]) => new Option(label, source)));
    group.value = "all"; order.value = "relevance"; input.value = "";
    syncGroup();
    prompt();
  }
  function reset() {
    forgetSuspended();
    start();
  }
  // Temporarily hold only the search conditions across sibling tabs of まとめ配信
  // under the same retention window and guards as the top bar; discard all results immediately.
  function suspend() {
    forgetSuspended();
    const q = input.value.trim(), picked = group.value, sort = order.value;
    const remember = !closingSession && !document.hidden && active() && Boolean(q) && picked !== "screens";
    const searched = remember && requested === q;
    start();
    if (!remember) return;
    suspended = {
      q, group: picked, order: sort, searched,
      current: careSearchRetentionGuard(),
      until: Date.now() + CARE_SEARCH_MEMORY_MS,
    };
    suspendExpiry = setTimeout(forgetSuspended, CARE_SEARCH_MEMORY_MS);
  }
  function restore() {
    checkSuspended();
    const saved = suspended;
    forgetSuspended();
    if (!saved || !active() || saved.group !== "all" && !groups.has(saved.group)) return;
    input.value = saved.q;
    group.value = saved.group;
    order.value = saved.order;
    syncGroup();
    clear.hidden = !input.value;
    submit.disabled = !input.value.trim();
    if (saved.searched) return search(false);
    prompt();
  }
  function prompt() {
    clear.hidden = !input.value;
    submit.disabled = !input.value.trim();
    const links = el("div", null, "search-shortcuts");
    if (group.value === "all") {
      const kinds = moduleSearchKinds();
      const common = Object.keys(kinds).filter(source => kinds[source].shortcut);
      for (const source of ["patients", "chat", "messages", "tasks", "visits", ...common, "attachment_ocr", "screens"]) {
        if (groups.has(source)) links.append(el("button", careSearchLabels()[source], "search-filter",
          {type: "button", onclick: () => filter(source)}));
      }
    }
    const help = el("div", null, "search-guide");
    if (group.value === "all") help.append(el("p", "患者名、薬名、投稿の言葉などを探せます。"));
    help.append(el("p", "「訪問 午前」のように空白で区切ると、すべての語を含む記録に絞れます。"));
    if (links.childElementCount) help.append(el("h3", "種類を選んで探す"), links);
    if (!close) help.append(el("p", "画面上部の虫眼鏡からも開けます。", "hc-quiet"));
    body.replaceChildren(help);
  }
  box.checkScope = () => {
    checkSuspended();
    if (inScope()) return;
    forgetSuspended();
    cancel();
    if (close) close(); else start();
  };
  function changed() {
    const value = input.value.trim();
    clear.hidden = !input.value;
    submit.disabled = !value;
    if (value && value === requested) return;
    stopRead(); broad = null; requested = "";
    if (!value) prompt();
    else body.replaceChildren();
  }
  input.oninput = changed;
  clear.onclick = () => {
    forgetSuspended(); cancel(); input.value = ""; prompt(); input.focus();
  };
  function filter(source) {
    group.value = source;
    return chooseGroup();
  }
  clearGroup.onclick = () => {
    if (!active() || group.value === "all" || lookup.composing()) return;
    group.focus({preventScroll: true});
    return filter("all");
  };
  function syncGroup() {
    clearGroup.hidden = group.value === "all";
    order.disabled = group.value === "screens";
  }
  function chooseGroup() {
    if (!active()) return;
    syncGroup();
    if (!input.value.trim()) {
      prompt();
      input.focus();
      return;
    }
    return search(true);
  }
  group.onchange = () => {
    if (broad && group.value !== "all") delete broad.position;
    return chooseGroup();
  };
  order.onchange = () => {
    broad = null;
    if (input.value.trim()) return search();
  };
  form.onsubmit = event => {
    event.preventDefault();
    // Enter often follows the incremental read. Let it finish instead of restarting it.
    if (body.getAttribute("aria-busy") === "true" && requested === input.value.trim()) return;
    if (!lookup.composing()) return search();
  };
  async function follow(action, key) {
    if (!active()) return;
    const permitted = inScope;
    const q = input.value.trim(), picked = group.value, sort = order.value;
    if (close) close(true);
    try {
      const open = () => {
        if (!permitted()) return;
        // Leave the opener only on confirmed navigation. A more specific target (post,
        // record heading or visit) can then take focus once its content is ready.
        $("open-search-all")?.rememberSearch?.(q, picked, sort, key);
        if (close) $("patient-name").focus({preventScroll: true});
        return action();
      };
      return await (hasEditors(hc.page) ? leaveEditors(hc.page, open, {current: permitted}) : open());
    } catch (error) {if (permitted()) fail(error);}
  }
  function draw(data, terms, picked) {
    const shown = reads.follow(active);
    const open = (action, key) => shown() && follow(action, key);
    const all = picked === "all";
    const dialog = box.closest(".care-search-dialog");
    const restore = all && broad?.data === data ? broad.position : null;
    if (restore) delete broad.position;
    let chips, opener;
    const select = (source, origin = "more") => {
      if (!shown()) return;
      // Keep just the coordinates and control identity on this response. A new
      // query, order, operator or patient scope discards them with the response.
      if (all && broad?.data === data) {
        broad.position = {source, origin, top: body.scrollTop, dialogTop: dialog?.scrollTop, left: chips?.scrollLeft,
          typesOpen: chips?.classList.contains("is-expanded"),
          expanded: body.querySelector(".search-coverage")?.open};
      }
      group.focus({preventScroll: true});
      if (!close && all) group.scrollIntoView({block: "nearest"});
      return filter(source);
    };
    const bySource = new Map();
    for (const item of data.items) {
      if (!bySource.has(item.source)) bySource.set(item.source, []);
      bySource.get(item.source).push(item.source === "registered" ? {...item, generation: data.snapshot?.generation_id} : item);
    }
    const count = data.groups.reduce((n, g) => n + g.count, 0);
    const {info, interrupted} = searchResultSummary(data, count, {picked, groups, filter: select,
      retry: () => shown() && search()});
    const pages = [info];
    if (all && bySource.size > 1) {
      chips = el("div", null, "search-filters", {role: "group", "aria-label": "結果の種類で絞り込む"});
      for (const source of bySource.keys()) {
        const {count} = data.groups.find(g => g.source === source);
        const chip = el("button", careSearchLabels()[source], "search-filter", {type: "button", onclick: () => select(source, "chip")},
          el("span", count.toLocaleString("ja-JP")));
        chip.setAttribute("aria-label", careSearchLabels()[source] + " " + count.toLocaleString("ja-JP") + "件に絞り込む");
        chips.append(chip);
        if (restore?.origin === "chip" && restore.source === source) opener = chip;
      }
      pages.push(chips);
    }
    for (const [source, rows] of bySource) {
      const group = data.groups.find(g => g.source === source);
      const section = searchResultGroup(group, rows, {terms, follow: open, filter: select, all});
      pages.push(section);
      if (restore?.origin === "more" && restore.source === source) opener = section.querySelector(".search-more");
    }
    if (!count && !interrupted && data.groups.some(g => !g.problem)) {
      pages.push(el("p", "検索語を短くするか、別の表記を試してください。", "hc-quiet search-zero"));
    }
    body.replaceChildren(...pages);
    const coverage = body.querySelector(".search-coverage");
    if (coverage && restore?.expanded) coverage.open = true;
    if (restore?.origin === "retry") opener = coverage?.querySelector(`.search-retry-kind[data-source="${restore.source}"]`);
    if (chips) {
      filterLayout = searchFilterLayout(chips, info, restore?.typesOpen);
      if (restore) chips.scrollLeft = restore.left;
    }
    body.scrollTop = restore?.top || 0;
    if (dialog) dialog.scrollTop = restore?.dialogTop || 0;
    if (opener) {
      opener.focus({preventScroll: true});
      opener.scrollIntoView({block: "nearest", inline: "nearest"});
    }
  }
  function cached(q, picked) {
    if (broad?.q !== q || broad.order !== order.value) return null;
    const data = broad.data;
    if (picked === "all") return data;
    const group = data.groups.find(g => g.source === picked);
    if (!group || group.more || group.problem || data.missing?.length) return null;
    let coverage = null;
    if (picked === "chat" || picked === "attachment_ocr") coverage = data.coverage;
    if (picked === "attachments") {
      // File names depend on fetched history, not on body visibility or OCR settings.
      const rooms = data.coverage?.rooms_incomplete;
      if (data.coverage?.scan_interrupted || !Number.isSafeInteger(rooms) || rooms < 0) return null;
      coverage = {rooms_incomplete: rooms, range_complete: rooms === 0};
    }
    return {items: data.items.filter(item => item.source === picked), groups: [group], coverage, snapshot: data.snapshot};
  }
  // A longer list can reveal a withdrawal or edit since the first search. A related
  // message or notification may be in another group, so discard the whole earlier page.
  function reconcile(picked, fresh) {
    if (!broad || picked === "screens") return;
    const page = broad.data, group = fresh.groups[0];
    const previous = page.items.filter(item => item.source === picked);
    if (fresh.missing?.length || !group || group.problem || fresh.coverage?.scan_interrupted ||
        fresh.snapshot && fresh.snapshot.generation_id !== page.snapshot?.generation_id ||
        previous.some((item, i) => JSON.stringify(item) !== JSON.stringify(fresh.items[i]))) {
      broad = null;
      return;
    }
    // The same prefix still has its original rank. Reuse only that short prefix, with
    // the current count. A retry of an empty, interrupted group keeps its return point.
    if (!previous.length) return;
    broad.data = {...page, groups: page.groups.map(old => old.source === picked ?
      {...old, count: group.count, more: previous.length < group.count} : old)};
  }
  async function resume({q, group: picked, order: sort, key}) {
    if (!active() || picked !== "all" && !groups.has(picked)) {
      input.focus({preventScroll: true});
      return;
    }
    input.value = q;
    group.value = picked;
    order.value = sort;
    syncGroup();
    const focus = document.activeElement;
    await search(false, key, focus);
  }
  function focusResult(target, block) {
    target.focus({preventScroll: true});
    // On enlarged text a result can be taller than the list. Scrolling upward
    // with "nearest" would reveal only its tail and hide the name and date.
    const dialog = box.closest(".care-search-dialog");
    if (target !== input && dialog &&
        target.offsetHeight > Math.min(body.clientHeight, dialog.clientHeight - controls.offsetHeight)) block = "start";
    target.scrollIntoView({block, inline: "nearest"});
  }
  async function search(reuse = false, returnKey = null, priorFocus = null) {
    if (!active() || lookup.composing()) return;
    lookup.cancel();
    const q = input.value.trim(), picked = group.value, sort = order.value;
    stopRead();
    if (!reuse) broad = null;
    requested = q;
    clear.hidden = !input.value;
    submit.disabled = !q;
    if (!q) {prompt(); return;}
    if (Array.from(q).length > 500) {
      body.replaceChildren(el("p", "検索語は500文字以内で入力してください。", "state-note", {role: "status"}));
      return;
    }
    const terms = [...new Set(q.split(/\s+/u).map(searchLabelKey).filter(Boolean))];
    const held = reuse && cached(q, picked);
    if (held) return draw(held, terms, picked);
    const {signal, current: valid} = reads.begin(() => active() && input.value.trim() === q &&
      group.value === picked && order.value === sort);
    body.setAttribute("aria-busy", "true");
    body.replaceChildren(el("p", "検索しています…", "search-wait is-loading", {role: "status"}));
    try {
      const params = scopeParams({q, group: picked, order: sort, actor: hc.enabled ? hc.actor : null,
        limit: picked === "all" ? null : 100});
      let data = picked === "screens" ? {items: [], groups: []} : await api("search-all", params, {signal});
      if (!valid()) return;
      if (picked !== "screens" && !validSearchPage(data, picked, groups)) {
        throw new Error("検索結果を確認できませんでした。画面を更新してください。");
      }
      if (picked === "all" || picked === "screens") {
        const screens = searchScreenLinks(terms);
        if (screens.length) {
          const links = {source: "screens", count: screens.length};
          data = {...data, groups: [...data.groups, links], items: [...data.items, ...screens]};
        }
      }
      if (picked === "all") broad = {q, order: sort, data};
      else reconcile(picked, data);
      draw(data, terms, picked);
      if (returnKey && document.activeElement === priorFocus) {
        const matches = [...body.querySelectorAll(".search-hit")].filter(row => row.searchKey === returnKey);
        if (matches.length !== 1) return;
        matches[0].classList.add("last-opened");
        matches[0].setAttribute("aria-current", "true");
        matches[0].querySelector(".hit-top").append(el("span", "前回開いた結果", "hit-reason"));
        focusResult(matches[0], "center");
      }
    } catch (error) {
      if (!valid()) return;
      // If a scoped refresh failed, returning must recheck access before showing the earlier matches.
      broad = null;
      body.replaceChildren(readProblem("全体検索に失敗しました。", error, () => valid() && search()));
    } finally {if (valid()) body.removeAttribute("aria-busy");}
  }
  box.addEventListener("keydown", event => {
    if (!active() || event.isComposing || event.keyCode === 229 || event.defaultPrevented ||
        event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || !["ArrowDown", "ArrowUp"].includes(event.key)) return;
    const choices = [...body.querySelectorAll("button.search-hit")];
    const index = choices.indexOf(event.target);
    if (index < 0 && event.target !== input || !choices.length) return;
    const next = index + (event.key === "ArrowDown" ? 1 : -1);
    if (next < -1 || next >= choices.length) return;
    event.preventDefault();
    focusResult(choices[next] || input, "nearest");
  });
  start();
  return {box, input, cancel, reset, suspend, restore, resume};
}
hcNav.checkCareSearchScope = (...args) => checkCareSearchScope(...args);
hcNav.installCareSearch = (...args) => installCareSearch(...args);
