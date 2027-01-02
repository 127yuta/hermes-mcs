"use strict";
// Patient views: section tabs, panels, the side status rail, search and the registered-data views.
async function loadSections() {
  try {
    const data = await api("sections");
    state.sections = [["", "タイムライン"], ...data.items.map(item => [item.key, item.label]), ["registered", "MCS登録データ"]];
    viewTabs();
  } catch (error) {fail(error);}
}
const searchTab = "@search", requestsTab = "@requests";
function stopPostSearch() {
  stopPostLookup();
  livePostSearch.cancel();
  state.search?.controller?.abort();
  state.search = null;
  syncSearchSteps();
}
function setPostQuery(query) {
  state.query = query;
  $("clear-search").hidden = !query;
}
function clearPostSearch() {
  stopPostSearch();
  clearSearchError();
  setPostQuery("");
  $("message-search").value = "";
  setSearchOpen(false);
}
function showView(key, {registeredAt = null} = {}) {
  return leaveRequestPage(() => {
    clearSearchError();
    if (key === "" && (state.query || $("message-search").value)) clearPostSearch();
    else {
      // Switching tabs cancels the debounce. Keep the latest committed filter for the results tab.
      if (!livePostSearch.composing()) setPostQuery($("message-search").value.trim());
      setSearchOpen(key === searchTab);
    }
    state.panel = key === searchTab ? "" : key;
    state.panelPage = 0; closeDetail(); return loadMain(null, {registeredAt});
  });
}
function viewTabs() {
  const sections = state.sections.slice();
  if (state.project && opsAvailable()) sections.splice(1, 0, [requestsTab, "依頼一覧"]);
  if (state.query) sections.splice(1, 0, [searchTab, "検索結果"]);
  const current = state.panel || (state.query ? searchTab : "");
  const strip = tabs(sections, current, showView, {label: "患者の記録", controls: "view-content"});
  const restore = holdFocus($("view-tabs"));
  strip.addEventListener("focusin", event => revealTab(strip, event.target));
  if (state.project) {
    const section = sections.find(([key]) => key === current);
    $("view-content").setAttribute("role", "tabpanel");
    $("view-content").setAttribute("aria-label", section?.[1] || "患者の記録");
  }
  const picker = $("all-views");
  picker.replaceChildren(...sections.map(([key, name]) => new Option(name, key)));
  picker.value = current;
  picker.onchange = () => {
    const key = picker.value;
    picker.value = current;  // viewTabs commits the selection only after any draft check.
    return showView(key);
  };
  $("view-tabs").replaceChildren(strip, shiftTabs(strip, -1), shiftTabs(strip, 1));
  // The row scrolls sideways; a vertical wheel scrolls it too, and fades mark the sides with hidden tabs.
  strip.onscroll = tabFades;
  strip.onwheel = event => {
    if (event.ctrlKey || event.metaKey || Math.abs(event.deltaY) <= Math.abs(event.deltaX) || strip.scrollWidth <= strip.clientWidth) return;
    if (event.deltaY < 0 ? strip.scrollLeft <= 0 : strip.scrollLeft + strip.clientWidth >= strip.scrollWidth) return;
    strip.scrollLeft += event.deltaY; event.preventDefault();
  };
  // The chosen tab is scrolled into the row (never the page) and keeps keyboard focus across the rebuild.
  const selected = strip.children[sections.findIndex(([key]) => key === current)];
  if (selected) revealTab(strip, selected);
  tabFades();
  restore(selected);
}
const tabFadeWidth = 40;
function shiftTabs(strip, direction) {
  const back = direction < 0;
  const button = el("button", null, back ? "tab-shift tab-back" : "tab-shift tab-forward", icon("chevron"));
  button.type = "button";
  button.setAttribute("aria-label", back ? "左に隠れたタブを表示" : "右に隠れたタブを表示");
  button.onclick = () => {
    const edge = strip.scrollWidth - strip.clientWidth;
    const step = Math.max(tabFadeWidth, strip.clientWidth - 2 * tabFadeWidth);
    strip.scrollLeft = Math.min(edge, Math.max(0, strip.scrollLeft + direction * step));
    // At the end this button disappears. Keep keyboard focus on a visible tab,
    // leaving the patient and the current panel unchanged until activation.
    if (document.activeElement === button && (back ? strip.scrollLeft < 2 : edge - strip.scrollLeft < 2)) {
      (back ? strip.firstElementChild : strip.lastElementChild)?.focus({preventScroll: true});
    }
    tabFades();
  };
  return button;
}
function revealTab(strip, tab, margin = tabFadeWidth) {
  const start = tab.offsetLeft - margin, end = tab.offsetLeft + tab.offsetWidth + margin - strip.clientWidth;
  if (strip.scrollLeft > start) strip.scrollLeft = Math.max(0, start);
  else if (strip.scrollLeft < end) strip.scrollLeft = end;
}
function tabFades() {
  const box = $("view-tabs"), strip = box.firstElementChild;
  const hidden = strip ? strip.scrollWidth - strip.clientWidth : 0;
  box.classList.toggle("fade-start", hidden > 1 && strip.scrollLeft > 1);
  box.classList.toggle("fade-end", hidden > 1 && strip.scrollLeft < hidden - 1);
}
// Width changes (window, rail, returning to the MCS screens) change which tabs are hidden.
if (globalThis.ResizeObserver) new ResizeObserver(tabFades).observe($("view-tabs"));
// On a phone the page itself scrolls. Put the result just below the sticky patient heading.
function showPanelStart() {
  const panel = $("timeline-panel"), scroll = scroller();
  if (scroll === panel || !panel.getBoundingClientRect) {scroll.scrollTop = 0; return;}
  scroll.scrollTop += panel.getBoundingClientRect().top - patientHeadingHeight();
}
// True while the reader is where showPanelStart leaves them: at the newest post of a timeline.
// ``shortPage`` also accepts a page too short to bring the panel up to the heading, once it cannot scroll
// further. Only the snapshot check asks for it: a position must never be moved on that ground.
function atPanelStart(shortPage = false) {
  const panel = $("timeline-panel"), scroll = scroller();
  if (scroll === panel || !panel.getBoundingClientRect) return scroll.scrollTop < 2;
  const gap = panel.getBoundingClientRect().top - patientHeadingHeight();
  return Math.abs(gap) < 2 || (shortPage && gap > 0 && scroll.scrollHeight - scroll.clientHeight - scroll.scrollTop < 2);
}
function loadMain(firstPage = null, {live = false, registeredAt = null} = {}) {
  // A chosen tab wins; without one, a post search shows its results instead of the timeline.
  const timeline = !state.panel && !state.query;
  stopPostSearch();
  viewTabs();
  if (!timeline) clearTimeline();
  $("panel-view").hidden = timeline;
  if (timeline) {
    disconnectRegisteredObservers();
    $("panel-view").replaceChildren();
    return loadTimeline({firstPage});
  }
  else if (state.panel === requestsTab) openRequestsPanel(state.project);
  else if (state.panel) return loadPanel(Boolean(registeredAt), registeredAt);
  else return loadSearch(live);
}
function panelNotes(notes) {
  const box = el("div", null, "panel-notes");
  for (const note of notes) {
    // Only omit the standalone completion notice. A different status per
    // room, a later failure or a missing reply must remain visible.
    if (note === "履歴取得: 完了記録あり" || note === "両室とも　履歴取得: 完了記録あり") continue;
    box.append(el("p", note, "state-note"));
  }
  box.hidden = !box.children.length;
  return box;
}
function renderMeasurementsTable(title, rows) {
  const hasCondition = rows.some(row => row.condition);
  const headers = ["測定日", "項目", "測定値", ...(hasCondition ? ["条件"] : []), "出典"];
  const cells = rows.map(row => {
    const when = row.measured_on || "未確認";
    const name = row.name || row.label || row.key || "測定値";
    const value = row.value ?? row.raw_value;
    const reading = value == null || value === "" ? "" : el("span", null, "measurement-reading",
      el("strong", value), " ", el("span", row.unit || "単位未確認", row.unit ? "" : "hc-quiet"));
    const source = row.message_id ? openPostButton(row.message_id, row, roomSource(row)) : (row.source || "");
    return [when, name, reading, ...(hasCondition ? [row.condition] : []), source];
  });
  return registeredTable(title || "測定値", headers, cells, "measurements", headers[0]);
}
// Which rows of a card are on screen, in the same words for every heading of the visit check.
const shownCount = (total, shown, end = shown) => shown ? `${end - shown + 1}〜${end}件目 / ${total}件` : `${total}件`;
// ``openRow`` opens a row's post where no room is selected, as on the patient sheet; the chat opens it in its own room.
function renderPanel(view, onPage, openRow = null, onHistory = null) {
  // Panels are built detached and inserted by the caller; sweep only observers orphaned by an
  // earlier replacement, before construction begins.
  disconnectRegisteredObservers(true);
  const box = el("div", null, "panel");
  box.append(el("h2", view.title || ""));
  if (view.head?.length) {
    const context = el("div", null, "panel-intro");
    for (const line of view.head) context.append(el("p", line, "panel-head"));
    box.append(context);
  }
  if (view.body != null) for (const line of view.body.split("\n")) {
    if (line.startsWith("■")) box.append(el("h3", line.slice(1).trim(), "panel-group-head"));
    else if (line) box.append(el("p", line, "panel-line"));
  }
  const measurementRows = Array.isArray(view.measurements) && view.measurements.length ? view.measurements
    : (view.section === "measurements" || state.panel === "measurements") && Array.isArray(view.items) && view.items.some(item => item && item.value !== undefined)
      ? view.items : null;
  if (measurementRows) {
    box.append(renderMeasurementsTable(view.title || "測定値", measurementRows));
  } else {
    let group, comparison;
    for (const item of view.states?.length ? view.states : view.items || []) {
      if (item.group && item.group !== group) {
        group = item.group;
        box.append(el("h3", group, "panel-group-head"));
        if (onHistory && item.history_count > 1)
          box.append(el("button", `${group}の経過を見る`, "text-button", {type: "button", "data-history": item.item,
            onclick: () => onHistory(item.item)}));
      }
      if (view.states && item.state === "conflicting") {
        if (!comparison || comparison.dataset.group !== group) {
          comparison = el("div", null, "state-comparison", {"data-group": group});
          box.append(comparison);
        }
        comparison.append(panelItem(item, openRow));
      } else {
        comparison = null;
        box.append(panelItem(item, openRow));
      }
    }
  }
  if (!view.items?.length && !measurementRows?.length && view.body == null) box.append(el("p", view.empty || "表示できる記録はありません。", "empty"));
  if (view.more) box.append(el("p", `${view.key === "signals" ? "残り" : "他"}${view.more}件`, "panel-head"));
  if (view.notes?.length) box.append(panelNotes(view.notes));
  if (onPage && view.pages > 1) {
    const pager = el("nav", null, "panel-pager");
    pager.setAttribute("aria-label", `${view.title || "記録"}のページ`);
    const turn = (label, page) => el("button", label, "text-button", {type: "button", onclick: () => onPage(page)});
    if (view.page > 0) pager.append(turn("前のページ", view.page - 1));
    pager.append(el("span", `${view.page + 1} / ${view.pages}`));
    if (view.page + 1 < view.pages) pager.append(turn("次のページ", view.page + 1));
    box.append(pager);
  }
  return box;
}
// Tones of 患者の状態 (docs/specs/local-chat-vocabulary.md); the word itself always comes from the server.
const itemStateTones = {conflicting: "warn", unconfirmed: "warn", time_unknown: "muted", plan: "planned", history: "muted"};
function panelItem(item, openRow = null) {
  const row = el("div", null, "panel-item");
  if (item.state_label) row.append(chip(item.state_label, itemStateTones[item.state]));
  if (item.quotes?.length) for (const quote of item.quotes) row.append(el("blockquote", quote));
  else row.append(el("p", item.text || ""));
  if (item.attributes?.length) row.append(el("p", item.attributes.join(" · "), "hc-quiet"));
  if (!item.source && !item.message_id) return row;
  const meta = el("div", null, "panel-item-meta");
  if (item.source) meta.append(el("small", item.source));
  if (item.message_id) meta.append(openPostButton(item.message_id, item, "", openRow));
  else if (item.item) meta.append(el("small", "投稿との対応がないため、ここから原文は開けません。"));
  row.append(meta);
  return row;
}
// The current detail remains usable until a requested post is verified.
// Cancelling this lookup must not disable an already open thread.
const postLookupReads = panelReads();
function stopPostLookup(problem = "") {
  const pending = state.postLookup;
  if (!pending) return;
  state.postLookup = null;
  postLookupReads.cancel();
  const {opener, label} = pending;
  if (opener) {
    opener.textContent = label;
    opener.removeAttribute("aria-busy");
    opener.removeAttribute("aria-disabled");
  }
  if (pending.step) syncSearchSteps(problem);
}
async function openPost(project, message, hit = null, opener = null, step = false, expandOriginal = false) {
  const sourceId = hit?.project_id ?? project;
  if (!project || !inCurrentChannel(project) || !inCurrentChannel(sourceId)) return;
  if (opener && state.postLookup?.opener === opener) return;
  stopPostLookup();
  const lookup = postLookupReads.begin();
  state.postLookup = {opener, label: opener?.textContent, step};
  if (step) syncSearchSteps();
  const stateRow = hit && typeof hit === "object" &&
    ("source_revision" in hit || (hit.item && (state.panel === "states" || "observed_day" in hit)));
  const sameReader = patientReadGuard(state.project);
  const current = () => lookup.current() && inCurrentChannel(sourceId) && sameReader() &&
    (!opener || opener.isConnected);
  if (opener) {
    opener.setAttribute("aria-busy", "true");
    opener.setAttribute("aria-disabled", "true");
    opener.textContent = "読込中…";
  }
  try {
    const source = await readEvidence(sourceId, message, (kind, values) => patientApi(kind, values, lookup.signal));
    if (!current()) return;
    if (stateRow && (!Number.isSafeInteger(hit.source_revision) || hit.source_revision < 1 ||
        hit.source_revision !== source.source_revision || !hit.content_hash ||
        source.source_hash !== hit.content_hash || source.body_state !== "full")) {
      const message = "投稿が変わりました。画面を更新してください。";
      if (state.panel === "states") {
        $("panel-view").replaceChildren(readProblem(message, null, () => loadPanel(true)));
        return;
      }
      throw new Error(message);
    }
    if (step && !$("detail").getAttribute("aria-modal")) opener.scrollIntoView({block: "nearest", inline: "nearest"});
    return openDetail(source, {fromEvidence: true, hit, opener, expandOriginal});
  } catch (error) {
    if (!current()) return;
    if (step) stopPostLookup(error.code === "item_not_found" ? "患者・投稿を照合できません" : "読み込めませんでした");
    else fail(error);
  }
  finally {if (lookup.current()) stopPostLookup();}
}
// Only a row of a paired channel names its room.
const rowPost = row => [row.project_id, row.message_id].filter(Boolean).join("-");
function openPostButton(message, hit = null, room = "", openRow = null) {
  const label = isOcrHit(hit) ? "添付を開く" : "投稿を開く";
  const open = el("button", room || label, "text-button"), project = state.project;
  const page = isOcrHit(hit) && hit.page ? `、${hit.page}ページ` : "";
  open.type = "button";
  open.setAttribute("aria-label", `${room ? room + "の" : ""}${label}（投稿 ${message}${page}）`);
  if (openRow) {
    open.dataset.post = rowPost(hit);
    open.onclick = () => openRow(hit);
    return open;
  }
  open.setAttribute("aria-controls", "detail");
  open.setAttribute("aria-expanded", "false");
  open.onclick = () => {
    open.focus({preventScroll: true});
    return openPost(project, message, hit, open);
  };
  return open;
}
// いまの状況: open signals and reply checks beside the timeline, only while the wide right column shows.
const sideViews = [["signals", "未解消のシグナル"], ["replies", "連絡・返答の確認"]], sideLimit = 5;
const wideRail = globalThis.matchMedia?.("(min-width: 1200px)");
function loadSideStatus(previews = null) {
  const project = state.project, rail = $("side-status"), reading = sectionReads.side.begin(() => project === state.project);
  if (!project || (wideRail && !wideRail.matches)) {state.sideProject = null; rail.replaceChildren(); return Promise.resolve();}
  state.sideProject = project;
  const cards = sideViews.map(([key, title]) => sideCard(key, title, project, reading, previews));
  rail.replaceChildren(el("h2", "いまの状況"), ...cards.map(([box]) => box));
  return Promise.all(cards.map(([, loaded]) => loaded));
}
function sideCard(key, title, project, {signal, current}, previews = null) {
  const all = el("button", "すべて見る", "text-button"), body = el("div", null, "side-body");
  all.setAttribute("aria-label", `${title}をすべて見る`);
  all.onclick = () => showView(key);
  body.append(el("p", "読込中…", "side-note"));
  async function readCard() {
    if (previews) {
      const cards = await previews;
      if (!current()) return;
      if (cards !== undefined) return cards?.[key];
    }
    // A rail opened after a resize, or without a usable context, still has its own reader.
    const data = await patientApi("panel", {project, section: key}, signal);
    if (!current()) return;
    checkPatientRead(project, data);
    return data.panel;
  }
  const loaded = readCard().then(view => {
    if (!current()) return;
    if (!view) throw new Error("panel_unavailable");
    const items = view.items || [];
    // Each item keeps its kind (the signal type or reply group) as a small heading.
    let group;
    body.replaceChildren();
    for (const item of items.slice(0, sideLimit)) {
      if (item.group && item.group !== group) {group = item.group; body.append(el("h4", group, "side-group"));}
      body.append(panelItem(item));
    }
    if (!items.length) body.append(el("p", view.empty || "表示できる記録はありません。", "side-note"));
    if (items.length > sideLimit || view.more || view.pages > 1) body.append(el("p", "続きは「すべて見る」で表示します。", "side-note"));
    if (view.notes?.length) body.append(panelNotes(view.notes));
  }).catch(() => {if (current()) body.replaceChildren(el("p", "取得できませんでした。「すべて見る」か「更新」を押してください。", "state-note"));});
  return [card(title, [body], {actions: [all]}), loaded];
}
wideRail?.addEventListener?.("change", () => {if (wideRail.matches && state.project && state.sideProject !== state.project) loadSideStatus();});
// A page change replaces its own button. Follow the loading indicator to the
// next heading (or retry button) only if the reader has stayed with it.
function startRecordPage(target, label, follow) {
  const main = target === $("panel-view"), scroll = main ? scroller() : $("detail");
  if (main) disconnectRegisteredObservers();
  const loading = el("p", label, "empty");
  loading.setAttribute("role", "status");
  target.replaceChildren(loading);
  if (main) showPanelStart();
  if (follow) {
    loading.tabIndex = -1;
    loading.focus({preventScroll: true});
    if (!main) loading.scrollIntoView({block: "nearest"});
  }
  // A phone can adjust page scroll to keep this exact line in place as the header fills in.
  const start = scroll.scrollTop, top = follow && loading.getBoundingClientRect?.().top;
  return view => {
    const waiting = follow && document.activeElement === loading && (Math.abs(scroll.scrollTop - start) < 2 ||
      Number.isFinite(top) && Math.abs(loading.getBoundingClientRect().top - top) < 2);
    target.replaceChildren(view);
    if (!waiting) return;
    const match = view.querySelector(".registered-match");
    const heading = match || view.querySelector("h2"), entry = heading || view.querySelector("button");
    if (heading) heading.tabIndex = -1;
    entry.focus({preventScroll: true});
    entry.scrollIntoView({block: match ? "center" : heading ? "start" : "nearest", inline: "nearest"});
  };
}
async function loadPanel(follow = false, registeredAt = null, history = null, returnItem = null) {
  if (!state.project) return;
  const project = state.project, section = state.panel;
  const registered = section === "registered";
  state.observationReader = section === "states" ? patientReadGuard(project) : null;
  const {signal, current} = sectionReads.main.begin(state.observationReader || (() => project === state.project));
  clearPageError();
  const show = startRecordPage($("panel-view"), "読込中…", follow);
  try {
    const params = {project};
    if (registered && registeredAt) params.registered_at = registeredAt.index + "." + registeredAt.row;
    const stateItem = section === "states" ? history?.item || "overview" : null;
    const query = {project, section, page: state.panelPage || null};
    if (stateItem) query.state_item = stateItem;
    const data = registered ? await patientApi("registered", params, signal)
      : await patientApi("panel", query, signal, stateItem ? answer => {
        if (!current() || answer.state_item !== stateItem || answer.project_id !== project) throw new Error();
        checkPatientRead(project, answer);
      } : null);
    if (!current()) return;
    if (registered) {
      if (registeredAt && !sameRegisteredRow(registeredAt, data, project)) {
        show(readProblem("登録データが変わったため、指定した行を表示できません。", null, () => loadPanel(true)));
        return;
      }
      const turn = position => current() && loadPanel(true, position);
      show(renderRegistered(data, turn, registeredAt));
      return;
    }
    checkPatientRead(project, data);
    // What a partial count in the heading covers, for readers who cannot hover over the chip.
    const covers = state.countNotes?.project === project ? state.countNotes[section] : null;
    const view = covers ? {...data.panel, head: [covers, ...(data.panel.head || [])]} : data.panel;
    const openHistory = item => {
      if (!current()) return;
      const page = state.panelPage;
      state.panelPage = 0;
      return loadPanel(true, null, {item, page});
    };
    const panel = renderPanel(view, page => {
      if (!current()) return;
      state.panelPage = page;
      return loadPanel(true, null, history);
    }, null, stateItem === "overview" ? openHistory : null);
    if (history) panel.prepend(el("button", "患者の状態に戻る", "text-button", {type: "button", onclick: () => {
      if (!current()) return;
      state.panelPage = history.page;
      return loadPanel(true, null, null, history.item);
    }}));
    show(panel);
    if (returnItem && document.activeElement === panel.querySelector("h2"))
      panel.querySelector(`[data-history="${returnItem}"]`)?.focus();
  } catch (error) {
    const label = registered ? "MCS登録データを取得できませんでした。" : "記録を表示できませんでした。";
    if (current()) show(readProblem(label, error, () => loadPanel(true,
      error?.code === "cursor_scope_or_generation_changed" ? null : registeredAt, history, returnItem)));
  }
}
function searchResults(query) {
  const box = el("section", null, "panel search-results"), title = el("h2", `「${query}」の検索結果`);
  const total = el("p", "本文・添付を検索中…", "result-count", {role: "status"});
  const authors = el("span", "投稿者名を検索中…", "result-count", {role: "status"});
  const heading = el("div", null, "results-heading", title, total, authors);
  const list = el("div", null, "search-list"), empty = el("p", null, "empty");
  const scopeLabel = el("summary", "検索した範囲と取得状況"), notes = el("div");
  const scope = el("details", null, "search-range", scopeLabel, notes);
  const next = el("button", "続きを検索", "load-more"), feedback = el("div");
  const sourceError = el("div"), senderError = el("div");
  empty.hidden = scope.hidden = next.hidden = true;
  box.append(heading, senderError, sourceError, empty, scope, list, feedback, next);
  $("panel-view").replaceChildren(box);
  return {box, title, total, authors, sourceError, senderError, list, empty, notes, scope, scopeLabel,
    feedback, more: next, ranges: [], senders: null, hits: [], project: state.project};
}
// Step through the actual buttons on this page. Two matches in the same
// message can point to different places, including different pages of a file.
function syncSearchSteps(problem = "") {
  const bar = $("detail-hits"), prev = $("hit-previous"), next = $("hit-next"), status = $("hit-position");
  const search = state.search, origin = state.detailOpener;
  const index = origin && search?.project === state.project && search?.list.contains(origin)
    ? search.hits.findIndex(entry => entry.opener === origin) : -1;
  bar.hidden = index < 0 || search.hits.length < 2;
  if (bar.hidden) {
    prev.onclick = next.onclick = null;
    status.textContent = "";
    return;
  }
  const busy = Boolean(state.postLookup?.step);
  status.textContent = problem || (busy ? "読み込み中…" : `検索結果 ${index + 1} / ${search.hits.length}`);
  for (const [button, target] of [[prev, search.hits[index - 1]], [next, search.hits[index + 1]]]) {
    button.disabled = !target;
    button.setAttribute("aria-disabled", String(!target || busy));
    button.onclick = () => {
      if (!target || state.postLookup?.step || state.search !== search || state.detailOpener !== origin ||
          search.project !== state.project || !target.opener.isConnected || !search.list.contains(target.opener)) return;
      return openPost(search.project, target.item.message_id, target.item, target.opener, true);
    };
  }
}
function showSenderMatches(search, senders) {
  search.authors.textContent = "";
  search.authors.hidden = !senders;
  search.senders = senders;
  search.namesPending = false;
  syncSearchEmpty(search);
  if (!senders) return search.title;
  const jump = el("button", "投稿者名の一致へ", "text-button", {type: "button"});
  jump.onclick = () => {
    senders.tabIndex = -1; senders.focus({preventScroll: true});
    senders.scrollIntoView({block: "start"});
  };
  search.authors.append(jump);
  search.box.append(senders);
  return jump;
}
function syncSearchEmpty(search) {
  // The name hits are results too. Keep any gaps in the searched scope visible above them.
  search.empty.hidden = !search.empty.textContent ||
    Boolean(search.searched && (search.namesPending || search.senders));
}
// A hit count describes only the displayed results. The scope explains anything we could not search.
function addSourceResults(search, data) {
  const {list, empty, notes, scope, scopeLabel, total, more: next, ranges} = search;
  const offset = list.children.length;
  list.append(...data.items.map(item => searchItem(item, search.hits)));
  if (state.detailOpener) syncSearchSteps();
  total.textContent = data.state === "unavailable" ? "原資料は検索対象外です"
    : `本文・添付　${list.children.length}件表示${data.next_cursor ? "（続きあり）" : ""}`;
  empty.textContent = list.children.length ? "" : data.next_cursor ? "ここまでに検索した範囲では見つかりませんでした。「続きを検索」で残りを検索できます。"
    : `${data.empty || "検索した範囲では見つかりませんでした。"}${data.state === "searched" ? "見つからないことは、記録がないことを意味しません。" : ""}`;
  search.searched = data.state === "searched";
  syncSearchEmpty(search);
  ranges.push({notes: data.notes || [], skipped: data.skipped ?? null});
  notes.replaceChildren(...searchNotes(ranges));
  if (data.state === "searched" && data.range_complete === false && !data.next_cursor) notes.append(el("p", "検索した範囲は記録の一部です。", "state-note"));
  const excluded = ranges.some(range => Object.values(range.skipped || {}).some(value => value > 0));
  const gaps = [];
  if (ranges.some(range => range.skipped?.ocr_pending === null)) gaps.push("添付の文字は未検索");
  if (excluded || (!data.next_cursor && data.range_complete === false)) gaps.push("一部を検索できませんでした");
  const warning = gaps.join(" · ");
  scopeLabel.textContent = warning ? `検索範囲 · ${warning}` : "検索した範囲と取得状況";
  scopeLabel.classList.toggle("scope-warning", Boolean(warning));
  scope.hidden = !notes.children.length;
  if (ranges.length === 1) scope.open = false;
  search.cursor = data.next_cursor; next.hidden = !data.next_cursor;
  return list.children[offset] || (next.hidden ? total : next);
}
async function loadSearch(live = false) {
  if (!state.project) return;
  const project = state.project, query = state.query;
  const {signal, current} = sectionReads.main.begin(() => project === state.project &&
    state.search === search && search.box.isConnected && !closingSession);
  clearPageError();
  clearSearchError();
  const search = state.search = searchResults(query);
  search.namesPending = true;
  search.live = live;
  if (globalThis.AbortController) search.controller = new AbortController();
  const readSignal = combineSignals(signal, search.controller?.signal).signal;
  showPanelStart();
  async function read(kind, cursor) {
    const page = await patientApi(kind, {project, q: query, cursor}, readSignal);
    checkPatientRead(project, page);
    if (page.items.some(row => row.project_id != null && !inCurrentChannel(row.project_id))) {
      throw new Error("選んだ患者の投稿を照合できませんでした。");
    }
    return page;
  }
  function showSources(data) {
    if (data.query_note) search.total.before(el("p", data.query_note, "panel-head"));
    addSourceResults(search, data);
    listContinuation(search, () => read("sources", search.cursor), page => addSourceResults(search, page),
      "続きを検索できませんでした。");
    return search.total;
  }
  // Both reads start together. Each can finish, fail and retry without replacing the other list.
  async function firstPage(kind, validation = null) {
    if (!current()) return;
    const sources = kind === "sources";
    const errorBox = sources ? search.sourceError : search.senderError;
    const status = sources ? search.total : search.authors;
    let value, error;
    try {
      value = sources ? await read(kind, null) : await senderMatches(cursor => read(kind, cursor), current);
    } catch (failure) {error = failure;}
    if (validation) await validation;
    if (!current()) return;
    if (sources && ["bad_search_filter", "search_query_empty"].includes(error?.code)) {
      const problem = readProblem("検索できませんでした。", error);
      problem.id = "search-problem";
      state.search = null;
      $("panel-view").replaceChildren(problem);
      const input = $("message-search");
      if (input.value.trim() === query && !search.live) {
        input.setAttribute("aria-invalid", "true");
        input.setAttribute("aria-describedby", "search-problem");
        setSearchOpen(true);
        input.focus({preventScroll: true});
      }
      return;
    }
    if (error) search.live = false;
    const retrying = errorBox.contains(document.activeElement);
    const otherBox = sources ? search.senderError : search.sourceError;
    const target = preserveFollowing(scroller(), sources ? search.senders : search.list, () => {
      errorBox.replaceChildren();
      status.hidden = !!error;
      if (!error) return sources ? showSources(value) : showSenderMatches(search, value);
      if (!sources) {
        search.namesPending = false;
        syncSearchEmpty(search);
      }
      // One lost connection fails both reads. Say it once and let a single button repeat both.
      const shared = otherBox.firstElementChild;
      // A retry can fail before the other read replaces the previous shared notice.
      if (error.code === "connection_failed" && shared?.searchKinds && !shared.searchKinds.has(kind) &&
          shared.searchError === error.message) {
        shared.searchKinds.add(kind);
        shared.problemLabel.textContent = "検索できませんでした。";
        return null;
      }
      const kinds = new Set([kind]);
      const problem = readProblem(sources ? "本文・添付を検索できませんでした。" : "投稿者名での検索はできませんでした。",
        error, () => Promise.all([...kinds].map(name => firstPage(name))));
      Object.assign(problem, {searchKinds: kinds, searchError: error.message});
      errorBox.append(problem);
      return problem.querySelector("button");
    });
    if (retrying && target) {
      if (target.tabIndex < 0) target.tabIndex = -1;
      target.focus({preventScroll: true});
    }
  }
  const sources = firstPage("sources");
  // Only the original-source reader validates filter syntax. Do not display name matches for an invalid filter.
  await Promise.all([sources, firstPage("senders", query.includes(":") ? sources : null)]);
}
const skippedKinds = [["ocr_pending", "OCR未完了"], ["body_unavailable", "本文未取得"], ["unclassified", "未分類"]];
// The server's own note that a range is left; it is true only for the latest range.
const unsearchedNote = /まだ調べていない範囲/;
function searchNotes(ranges) {
  // What was not searched, over every range searched so far: a running total where the server reports it,
  // the latest range's notes, and earlier ranges' notes that the latest one does not repeat.
  // A count the server did not report (null: that source was not examined) is never read as 0: each kind sums the
  // ranges that reported it, says when some did not, and is left out when none did.
  const lines = [];
  const parts = skippedKinds.flatMap(([key, label]) => {
    const values = ranges.map(range => range.skipped?.[key]).filter(value => typeof value === "number");
    return values.length ? [`${label} ${values.reduce((sum, value) => sum + value, 0)}件${values.length < ranges.length ? "（件数の報告がない範囲を除く）" : ""}`] : [];
  });
  if (parts.length) lines.push(el("p", `ここまでの範囲で: ${parts.join(" / ")}`, "state-note"));
  const latest = ranges[ranges.length - 1].notes;
  lines.push(...latest.map(note => el("p", note, "state-note")));
  const earlier = [...new Set(ranges.slice(0, -1).flatMap(range => range.notes))].filter(note => !latest.includes(note) && !unsearchedNote.test(note));
  if (earlier.length) lines.push(el("p", "これまでに検索した範囲の注記:", "state-note"), ...earlier.map(note => el("p", note, "state-note search-earlier")));
  return lines;
}
async function senderMatches(load, current) {
  // Sources search covers text only: posts whose sender name contains every search word come from api/senders.
  const box = el("section", null, "sender-matches"), list = el("div"), more = el("button", "続きを表示", "load-more");
  const feedback = el("div");
  more.setAttribute("aria-label", "投稿者名が一致する投稿の続きを表示");
  let cursor = null;
  const read = () => load(cursor);
  const append = data => {
    const offset = list.children.length;
    list.append(...data.items.map(row => post(row, false, null, {searchResult: true})));
    cursor = data.next_cursor;
    more.hidden = !cursor;
    return list.children[offset] || (more.hidden ? box : more);
  };
  try {
    const data = await read();
    if (!current()) return null;
    append(data);
    if (!list.children.length) return null;
  } catch (error) {
    if (error.code === "bad_request") return null;
    throw error;
  }
  listContinuation({more, feedback}, read, append, "投稿者名の一致を追加で読み込めませんでした。");
  box.append(el("h3", "投稿者名が一致する投稿"), list, feedback, more);
  return box;
}
function isOcrHit(item) {
  return item?.source === "attachment_ocr" || item?.source === "ocr";
}
function searchItem(item, hits = null) {
  const row = el("div", null, "panel-item search-item"), meta = el("div", null, "panel-item-meta");
  const ocr = isOcrHit(item);
  if (roomSource(item)) meta.append(chip(roomSource(item), "muted"));
  meta.append(chip(ocr ? `添付OCR${item.page != null ? ` ${item.page}ページ` : ""}` : "本文", ocr ? "info" : "muted"));
  if (item.message_id != null) {
    const opener = openPostButton(item.message_id, item);
    hits?.push({item, opener});
    meta.append(opener);
  }
  if (Array.isArray(item.excerpt)) {
    const [before, match, after] = item.excerpt;
    const body = el("p", before);
    if (match) body.append(el("mark", match));
    if (after) body.append(after);
    row.append(el("small", item.byline, "result-byline"), body);
    if (item.original_available === false) meta.append(chip("原本ファイルはローカル未保存", "warn"));
  } else row.append(el("p", item.text));
  row.append(meta);
  return row;
}
const registeredTones = {complete: "muted", empty: "muted", unknown: "warn", failed: "warn", stale: "warn"};
function sameRegisteredRow(position, data, project) {
  const dataset = data.datasets?.[0], start = data.row_start;
  return position.generation && position.generation === data.snapshot?.generation_id &&
    position.project === (data.project_id ?? project) && position.index === data.dataset_index &&
    data.datasets?.length === 1 && position.dataset === dataset?.dataset &&
    Number.isSafeInteger(start) && start >= 0 && position.row >= start && position.row - start < dataset.rows?.length;
}
function renderRegistered(data, turn = null, position = null) {
  // MCS registered data is its own record, apart from chat: every dataset says whether it was obtained.
  // Sweep orphaned table observers before the batch: cards are built detached, so a sweep once
  // construction has begun would disconnect observers of siblings not yet inserted.
  disconnectRegisteredObservers(true);
  const box = el("div", null, "panel registered");
  box.append(el("h2", "MCS登録データ"), el("p", "MCS の患者情報に登録されたデータです。チャットの投稿とは別の記録です。", "panel-head"));
  if (data.collection_enabled === false && data.collection_reason === "config_missing") box.append(el("p", "設定ファイルがないため、登録データは収集していません。表示は以前に取得した記録だけです。", "state-note"));
  else if (data.collection_enabled === false) box.append(el("p", "登録データの収集は設定で無効になっています。表示は以前に取得した記録だけです。", "state-note"));
  else if (data.collection_enabled !== true) box.append(el("p", "登録データの収集の設定を読み取れません。表示は取得済みの記録だけです。", "state-note"));
  if (data.state === "unavailable") {box.append(el("p", "保存形式が古いため、登録データを読み取れません。", "state-note")); return box;}
  if (data.state === "not_linked" || !data.datasets?.length) {
    box.append(el("p", "この患者の登録データは取得していません（MCS の医療記録との対応付けを確認できないか、グループのルームです）。", "state-note"));
    return box;
  }
  const cards = el("div", null, "cards");
  // Observation items whose values were never fetched are one table of 未取得 rows, not a card each.
  const unfetched = [];
  if (position) box.append(el("button", "登録データの全項目に戻る", "text-button", {type: "button", onclick: () => turn(null)}));
  for (const [index, dataset] of data.datasets.entries()) {
    if (dataset.dataset === "observation_values" && dataset.state === "unknown" &&
        dataset.reason === "not_fetched" && !dataset.rows?.length && dataset.item) unfetched.push(dataset);
    else {
      const record = registeredCard(dataset, !turn);
      if (turn && dataset.rows?.length) bindRegisteredRows(record, dataset, data, index, position, turn);
      cards.append(record);
    }
  }
  if (unfetched.length) cards.append(unfetchedValues(unfetched));
  if (cards.children.length >= 3) {
    const nav = el("form", null, "dataset-picker"), label = el("label", "登録項目"), picker = el("select");
    const go = el("button", "移動", "button");
    go.type = "submit";
    go.disabled = true;
    picker.append(new Option("項目を選択", ""));
    for (const [index, section] of [...cards.children].entries()) {
      const title = section.querySelector("h3").textContent;
      const state = section.querySelector(".chip")?.textContent || "";
      picker.append(new Option(`${title}（${state}）`, String(index)));
    }
    picker.onchange = () => {go.disabled = picker.value === "";};
    nav.onsubmit = event => {
      event.preventDefault();
      if (!picker.value) return;
      const target = cards.children[Number(picker.value)];
      const heading = target.querySelector("h3");
      heading.tabIndex = -1;
      heading.focus({preventScroll: true});
      target.scrollIntoView({block: "start"});
    };
    label.append(picker); nav.append(label, go); box.append(nav);
  }
  box.append(cards);
  return box;
}
const referenceParts = {scalar: "", max: "最高", min: "最低", left: "左", right: "右"};
function referenceText(reference = {}) {
  const parts = [];
  for (const [component, label] of Object.entries(referenceParts)) {
    const upper = reference[`upper_reference_limit_${component}`], lower = reference[`lower_reference_limit_${component}`];
    if (upper == null && lower == null) continue;
    parts.push(`${label}${lower ?? ""}〜${upper ?? ""}`);
  }
  return parts.join(" ");
}
const registeredReasons = {
  not_fetched: "まだ取得していません", artifact_invalid: "保存された記録を読み取れませんでした",
  schema_error: "応答の形式を読み取れませんでした", http_error: "MCS がエラーを返しました", forbidden: "閲覧権限がありません",
  session_expired: "ログインの有効期限が切れていました", network_error: "通信エラー", deadline_exceeded: "時間内に終わりませんでした",
  capacity_limit: "取得件数の上限に達しました", scope_changed: "取得範囲が変わりました", fetch_error: "取得に失敗しました",
  snapshot_missing: "一部のデータを取得できませんでした", page_limit: "ページ数の上限で取得を止めました",
  association_unverified: "MCS の医療記録との対応付けを確認できません", cached_session_required: "ログイン情報がないため取得していません",
  definition_mapping_changed: "検査項目の定義が変わりました", run_lock_busy: "別の取得処理が実行中でした", restore_in_progress: "復元処理の実行中でした",
};
const registeredObservers = new Set();
function disconnectRegisteredObservers(onlyDetached = false) {
  for (const entry of registeredObservers) {
    if (!onlyDetached || !entry.wrap.isConnected) {
      entry.observer.disconnect();
      registeredObservers.delete(entry);
    }
  }
}
function registeredTable(label, headers, rows, type, dateHint = "") {
  // The detached-observer sweep belongs to the batch builders (renderRegistered/renderPanel):
  // sweeping here, mid-construction, would disconnect the observers of sibling tables that are
  // already built but not yet inserted.
  const {table, body} = rowTable(headers, {label, className: type});
  const wide = type === "measurements" && headers.length > 3;
  if (wide) {table.classList.add("split-values"); table.dataset.values = String(headers.length - 1);}
  for (const cells of rows) {
    const row = plainRow(cells, {rowHeader: true});
    // Visible labels on narrow screens supplement (never replace) the table's column headers.
    if (wide) for (const [index, cell] of [...row.children].entries()) {
      if (!index && !dateHint) continue;
      const hint = el("span", index ? headers[index] : dateHint, "measurement-label");
      hint.setAttribute("aria-hidden", "true");
      if (index) cell.prepend(hint); else cell.append(hint);
    }
    body.append(row);
  }
  const wrap = el("div", null, "table-wrap");
  wrap.append(table);
  if (type === "measurements") wrap.classList.add("table-scroll");
  const area = el("div", null, "registered-table"), hint = el("p", null, "scroll-help");
  hint.hidden = true;
  area.append(hint, wrap);
  if (body.querySelector(".value-absent")) area.append(el("p", "— は表示できる値がない欄です。", "panel-head"));
  if (globalThis.ResizeObserver) {
    const entry = {observer: null, wrap};
    const observer = new ResizeObserver(() => {
      if (!wrap.isConnected) {
        observer.disconnect();
        registeredObservers.delete(entry);
        return;
      }
      const across = wrap.scrollWidth > wrap.clientWidth + 1, down = wrap.scrollHeight > wrap.clientHeight + 1;
      if (across || down) {
        wrap.tabIndex = 0;
        wrap.setAttribute("role", "region");
        wrap.setAttribute("aria-label", `${label}の表をスクロール`);
      } else {
        wrap.removeAttribute("tabindex");
        wrap.removeAttribute("role");
        wrap.removeAttribute("aria-label");
      }
      hint.hidden = !across;
      hint.textContent = across ? "残りの列は表を左右に動かして確認できます。" : "";
    });
    entry.observer = observer;
    registeredObservers.add(entry);
    observer.observe(wrap); observer.observe(table);
  } else wrap.tabIndex = 0;
  return area;
}
function unfetchedValues(datasets) {
  const title = `観測値（${acquisitionLabel("not_fetched")}の項目）`;
  const box = card(title, [], {wide: true, actions: [chip(`${acquisitionLabel("not_fetched")} ${datasets.length}項目`, "warn")]});
  box.append(el("p", "観測項目の一覧にありますが、値をまだ取得していません。", "panel-head"));
  box.append(registeredTable(title, ["項目", "単位", "基準", "値"], datasets.map(({item}) =>
    [item.name || "項目名未記録", item.unit, referenceText(item.reference), acquisitionLabel("not_fetched")]), "unfetched"));
  return box;
}
function registeredPeriod(row) {
  const dates = el("dl", null, "medication-dates");
  for (const [label, date] of [["開始", row.begin_date], ["終了", row.end_date]]) {
    dates.append(el("dt", label), el("dd", date || "未記録"));
  }
  const names = (row.medicines || []).filter(Boolean);
  const medicines = el("ul", null, "medication-names");
  for (const name of names) medicines.append(el("li", name));
  return [dates, names.length ? medicines : "薬剤名未記録"];
}
function registeredDates(rows) {
  // Keep the recorded clock, precision and offset. Parsing through Date would
  // reinterpret an observation without a zone in the device's local time.
  const iso = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)(Z|[+-]\d{2}:\d{2})?$/;
  const stamps = rows.map(row => typeof row.issued_at === "string" && iso.exec(row.issued_at));
  const offset = stamps[0]?.[3];
  const common = offset && stamps.every(stamp => stamp?.[3] === offset);
  const zone = common ? (offset === "Z" ? "UTC" : offset) : "";
  const dates = rows.map(({issued_at: value}, i) => {
    if (typeof value === "number") return postTime(value);
    const stamp = stamps[i];
    if (!stamp) return value || "日付未記録";
    const text = stamp[1] + " " + stamp[2] + (!zone && stamp[3] ? " " + stamp[3] : "");
    return el("time", text, "measurement-time", {dateTime: value});
  });
  return {zone, dates};
}
function bindRegisteredRows(record, dataset, data, index, position, turn) {
  const start = data.row_start || 0, match = position?.match;
  const move = row => turn({dataset: dataset.dataset, index: position?.index ?? index,
    project: data.project_id ?? state.project, generation: data.snapshot?.generation_id, row, match});
  if (dataset.rows_total > dataset.rows.length) record.append(registeredPages(dataset, start, move));
  if (!Number.isSafeInteger(match)) return;
  const row = record.querySelector("tbody")?.children[match - start];
  if (row) {
    row.classList.add("registered-match");
    row.setAttribute("aria-current", "true");
    // The item heading and units can be above the viewport when a result opens mid-table.
    const note = [dataset.item?.name || dataset.label, dataset.item?.unit, dataset.historical && "過去の記録"];
    row.firstElementChild.append(el("span", note.filter(Boolean).join(" · "), "registered-row-title"));
  }
  const again = el("button", "一致した行へ · " + (match + 1) + "件目", "text-button", {type: "button"});
  again.onclick = () => {
    if (!row) return move(match);
    row.tabIndex = -1;
    row.focus({preventScroll: true});
    row.scrollIntoView({block: "center", inline: "nearest"});
  };
  record.querySelector(".card-actions").append(again);
}
function registeredPages(dataset, start, move) {
  const end = start + dataset.rows.length, total = dataset.rows_total;
  const pager = el("nav", null, "panel-pager", {"aria-label": (dataset.item?.name || dataset.label) + "のページ"});
  if (start) pager.append(el("button", "前のページ", "text-button", {type: "button", onclick: () => move(start - 1)}));
  pager.append(el("span", `${start + 1}〜${end}件 / 全${total}件`));
  if (end < total) pager.append(el("button", "次のページ", "text-button", {type: "button", onclick: () => move(end)}));
  return pager;
}
function registeredCard(dataset, showRemainder = true) {
  const stateLabel = dataset.reason === "artifact_invalid" ? "記録の読み取り失敗" : dataset.state_label;
  const actions = [chip(stateLabel || "未確認", registeredTones[dataset.state] || "warn"), ...(dataset.historical ? [chip("過去の記録", "muted")] : [])];
  const title = dataset.item ? `${dataset.label}　${dataset.item.name || "項目名未記録"}` : dataset.label;
  const box = card(title, [], {wide: true, actions});
  const meta = [dataset.last_complete_at != null && `最終取得 ${postTime(dataset.last_complete_at)}`,
    dataset.attempted_at != null && dataset.attempted_at !== dataset.last_complete_at && `最終試行 ${postTime(dataset.attempted_at)}`,
    dataset.reason && `理由: ${registeredReasons[dataset.reason] || "理由を判別できません"}`].filter(Boolean);
  if (meta.length) box.append(el("p", meta.join(" · "), "panel-head"));
  if (dataset.item) {
    const unit = dataset.item.unit ? `単位 ${dataset.item.unit}` : "単位未記録";
    const ref = referenceText(dataset.item.reference);
    box.append(el("p", ref ? `${unit} · 基準 ${ref}` : unit, "registered-unit"));
  }
  const rows = dataset.rows || [];
  if (!rows.length) {
    if (dataset.state === "empty") box.append(el("p", "取得した範囲に登録はありません。", "panel-head"));
    else box.append(el("p", `行を表示できません（${stateLabel || "状態不明"}）。`, "state-note"));
  } else if (dataset.dataset === "medication_periods") {
    box.append(registeredTable(title, ["期間", "薬剤"], rows.map(registeredPeriod), "medications"));
  } else if (dataset.dataset === "observation_items") {
    box.append(registeredTable(title, ["項目", "単位", "基準"], rows.map(row =>
      [row.name || "未記録", row.unit, referenceText(row.reference)]), "observations"));
  } else if (dataset.dataset === "observation_values") {
    const keys = Object.keys(referenceParts).filter(key => rows.some(row => row[key] != null));
    if (!keys.length) keys.push("scalar");
    const label = [title, dataset.item?.unit].filter(Boolean).join(" ");
    const {dates, zone} = registeredDates(rows);
    const headings = [zone ? `日時（${zone}）` : "日時", ...keys.map(key => referenceParts[key] || "値")];
    // In narrow rows the column headers aren't visible. Repeat the offset beside the unit.
    const hint = [zone, dataset.item?.unit].filter(Boolean).join(" · ");
    box.append(registeredTable(label, headings, rows.map((row, i) =>
      [dates[i], ...keys.map(key => row[key])]), "measurements", hint));
  }
  if (showRemainder && dataset.rows_total > rows.length) box.append(el("p", `他${dataset.rows_total - rows.length}件（先頭 ${rows.length} 件を表示）`, "panel-head"));
  return box;
}
async function showMeds(target, message, request, page = 0, access = null) {
  // Only the latest press for this panel may draw, whichever response arrives last.
  const linked = () => request === state.detailRequest && (!access || access.current());
  if (!linked()) return;
  const reads = target.medsReads ||= panelReads(access?.signal);
  const {current, signal} = reads.begin(linked);
  const show = startRecordPage(target, "薬剤を読込中…", true);
  try {
    const read = access?.read || api, project = access?.project ?? state.project;
    const data = await read("panel", {project, section: "meds", message, page}, {signal});
    if (current()) show(renderPanel(data.panel, next => showMeds(target, message, request, next, access)));
  } catch (error) {if (current()) show(readProblem(`投稿 ${message} の薬剤を取得できませんでした。`, error, () => showMeds(target, message, request, page, access)));}
}
$("more-patients").onclick = () => loadPatients(true);
$("patients-toggle").onclick = () => shell.openList(!document.body.classList.contains("list-open"), $("patients-toggle"));
$("close-list").onclick = () => shell.openList(false);
state.onStopPatientReads = () => clearPostSearch();
