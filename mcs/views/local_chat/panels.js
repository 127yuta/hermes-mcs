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
function clearPostSearch() {
  clearSearchError();
  state.query = ""; state.search = null;
  $("message-search").value = "";
  $("clear-search").hidden = true;
  setSearchOpen(false);
}
function showView(key) {
  clearSearchError();
  if (key === "" && state.query) clearPostSearch();
  else setSearchOpen(key === searchTab);
  state.panel = key === searchTab ? "" : key;
  state.panelPage = 0; closeDetail(); loadMain();
}
function viewTabs() {
  const sections = state.sections.slice();
  if (state.project && opsAvailable()) sections.splice(1, 0, [requestsTab, "依頼一覧"]);
  if (state.query) sections.splice(1, 0, [searchTab, "検索結果"]);
  const current = state.panel || (state.query ? searchTab : "");
  const strip = tabs(sections, current, showView, {label: "患者の記録", controls: "view-content"});
  const hadFocus = $("view-tabs").contains(document.activeElement);
  strip.addEventListener("focusin", event => revealTab(strip, event.target));
  if (state.project) {
    const section = sections.find(([key]) => key === current);
    $("view-content").setAttribute("role", "tabpanel");
    $("view-content").setAttribute("aria-label", section?.[1] || "患者の記録");
  }
  const picker = $("all-views");
  picker.replaceChildren(...sections.map(([key, name]) => new Option(name, key)));
  picker.value = current;
  picker.onchange = () => showView(picker.value);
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
  if (hadFocus) selected?.focus({preventScroll: true});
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
function loadMain() {
  // A chosen tab wins; without one, a post search shows its results instead of the timeline.
  const timeline = !state.panel && !state.query;
  viewTabs();
  if (!timeline) clearTimeline();
  $("panel-view").hidden = timeline;
  if (timeline) loadTimeline();
  else if (state.panel === requestsTab) openRequestsPanel(state.project);
  else if (state.panel) loadPanel();
  else loadSearch();
}
function panelNotes(notes) {
  const box = el("div", null, "panel-notes");
  for (const note of notes) box.append(el("p", note, "state-note"));
  return box;
}
function renderPanel(view, onPage) {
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
  let group;
  for (const item of view.items || []) {
    if (item.group && item.group !== group) {group = item.group; box.append(el("h3", group, "panel-group-head"));}
    box.append(panelItem(item));
  }
  if (!view.items?.length && view.body == null) box.append(el("p", view.empty || "表示できる記録はありません。", "empty"));
  if (view.more) box.append(el("p", `他${view.more}件`, "panel-head"));
  if (view.notes?.length) box.append(panelNotes(view.notes));
  if (onPage && view.pages > 1) {
    const pager = el("nav", null, "panel-pager");
    pager.setAttribute("aria-label", `${view.title || "記録"}のページ`);
    if (view.page > 0) {const back = el("button", "前のページ", "text-button"); back.onclick = () => onPage(view.page - 1); pager.append(back);}
    pager.append(el("span", `${view.page + 1} / ${view.pages}`));
    if (view.page + 1 < view.pages) {const next = el("button", "次のページ", "text-button"); next.onclick = () => onPage(view.page + 1); pager.append(next);}
    box.append(pager);
  }
  return box;
}
function panelItem(item) {
  const row = el("div", null, "panel-item");
  if (item.quotes?.length) for (const quote of item.quotes) row.append(el("blockquote", quote));
  else row.append(el("p", item.text || ""));
  if (!item.source && !item.message_id) return row;
  const meta = el("div", null, "panel-item-meta");
  if (item.source) meta.append(el("small", item.source));
  if (item.message_id) meta.append(openPostButton(item.message_id));
  row.append(meta);
  return row;
}
// A close, a different patient or a newer navigation drops a late answer.
async function openPost(project, message, hit = null) {
  if (!project || project !== state.project) return;
  const nav = ++state.navRequest, detail = state.detailRequest;
  const current = () => nav === state.navRequest && detail === state.detailRequest && project === state.project;
  try {
    const source = await readEvidence(project, message);
    if (current()) return openDetail(source, {fromEvidence: true, hit});
  } catch (error) {if (current()) fail(error);}
}
function openPostButton(message, hit = null) {
  const label = isOcrHit(hit) ? "添付を開く" : "投稿を開く";
  const open = el("button", label, "text-button"), project = state.project;
  const page = isOcrHit(hit) && hit.page ? `、${hit.page}ページ` : "";
  open.type = "button";
  open.setAttribute("aria-label", `${label}（投稿 ${message}${page}）`);
  open.setAttribute("aria-controls", "detail");
  open.onclick = () => {
    open.focus({preventScroll: true});
    return openPost(project, message, hit);
  };
  return open;
}
// いまの状況: open signals and reply checks beside the timeline, only while the wide right column shows.
const sideViews = [["signals", "未解消のシグナル"], ["replies", "連絡・返答の確認"]], sideLimit = 5;
const wideRail = globalThis.matchMedia?.("(min-width: 1200px)");
function loadSideStatus() {
  const request = ++state.sideRequest, project = state.project, rail = $("side-status");
  if (!project || (wideRail && !wideRail.matches)) {state.sideProject = null; rail.replaceChildren(); return Promise.resolve();}
  state.sideProject = project;
  const cards = sideViews.map(([key, title]) => sideCard(key, title, request, project));
  rail.replaceChildren(el("h2", "いまの状況"), ...cards.map(([box]) => box));
  return Promise.all(cards.map(([, loaded]) => loaded));
}
function sideCard(key, title, request, project) {
  const all = el("button", "すべて見る", "text-button"), body = el("div", null, "side-body");
  all.setAttribute("aria-label", `${title}をすべて見る`);
  all.onclick = () => showView(key);
  body.append(el("p", "読込中…", "side-note"));
  const current = () => request === state.sideRequest && project === state.project;
  const loaded = api("panel", {project, section: key}).then(data => {
    if (!current()) return;
    const view = data.panel, items = view.items || [];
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
  }, () => {if (current()) body.replaceChildren(el("p", "取得できませんでした。「すべて見る」か「更新」で読み直してください。", "state-note"));});
  return [card(title, [body], {actions: [all]}), loaded];
}
wideRail?.addEventListener?.("change", () => {if (wideRail.matches && state.project && state.sideProject !== state.project) loadSideStatus();});
// A page change replaces its own button. Follow the loading indicator to the
// next heading (or retry button) only if the reader has stayed with it.
function startRecordPage(target, label, follow) {
  const main = target === $("panel-view"), scroll = main ? scroller() : $("detail");
  const loading = el("p", label, "empty");
  loading.setAttribute("role", "status");
  target.replaceChildren(loading);
  if (main) showPanelStart();
  if (follow) {
    loading.tabIndex = -1;
    loading.focus({preventScroll: true});
    if (!main) loading.scrollIntoView({block: "nearest"});
  }
  const start = scroll.scrollTop;
  return view => {
    const waiting = follow && document.activeElement === loading && Math.abs(scroll.scrollTop - start) < 2;
    target.replaceChildren(view);
    if (!waiting) return;
    const heading = view.querySelector("h2"), entry = heading || view.querySelector("button");
    if (heading) heading.tabIndex = -1;
    entry.focus({preventScroll: true});
    entry.scrollIntoView({block: heading ? "start" : "nearest", inline: "nearest"});
  };
}
async function loadPanel(follow = false) {
  if (!state.project) return;
  const request = ++state.mainRequest, project = state.project, section = state.panel;
  const registered = section === "registered";
  const current = () => request === state.mainRequest && project === state.project;
  $("error").hidden = true;
  const show = startRecordPage($("panel-view"), "読込中…", follow);
  try {
    const data = registered ? await api("registered", {project})
      : await api("panel", {project, section, page: state.panelPage || null});
    if (!current()) return;
    show(registered ? renderRegistered(data) : renderPanel(data.panel, page => {
      state.panelPage = page;
      return loadPanel(true);
    }));
  } catch (error) {
    const label = registered ? "MCS登録データを取得できませんでした。" : "記録を表示できませんでした。";
    if (current()) show(readProblem(label, error, () => loadPanel(true)));
  }
}
function searchResults(query, data, senders) {
  const box = el("section", null, "panel search-results"), title = el("h2", `「${query}」の検索結果`);
  const total = el("p", null, "result-count"), list = el("div", null, "search-list"), empty = el("p", null, "empty");
  const scope = el("details", null, "search-range"), notes = el("div"), next = el("button", "続きを検索", "load-more");
  const heading = el("div", null, "results-heading");
  title.tabIndex = -1;
  total.setAttribute("role", "status");
  heading.append(title);
  if (data.query_note) heading.append(el("p", data.query_note, "panel-head"));
  heading.append(total);
  if (senders?.tagName.toLowerCase() === "section") {
    const jump = el("button", "投稿者名の一致へ", "text-button");
    jump.type = "button";
    jump.onclick = () => {
      senders.tabIndex = -1; senders.focus({preventScroll: true});
      senders.scrollIntoView({block: "start"});
    };
    heading.append(jump);
  }
  const scopeLabel = el("summary", "検索した範囲と取得状況");
  scope.append(scopeLabel, notes);
  const feedback = el("div");
  box.append(heading, empty, scope, list, feedback, next);
  if (senders) box.append(senders);
  $("panel-view").replaceChildren(box);
  return {list, empty, notes, scope, scopeLabel, total, feedback, more: next, ranges: [], senders};
}
// Additional pages in the same view have independent cursors. Follow the
// newly appended rows only while the reader is still waiting at this button.
function listContinuation({more, feedback}, read, append, failure, following = null) {
  const request = state.mainRequest, project = state.project;
  const current = () => request === state.mainRequest && project === state.project;
  more.type = "button";
  more.onclick = async () => {
    if (!current() || more.hidden || more.getAttribute("aria-disabled") === "true") return;
    more.setAttribute("aria-disabled", "true");
    more.setAttribute("aria-busy", "true");
    feedback.replaceChildren();
    more.focus({preventScroll: true});
    more.scrollIntoView({block: "nearest", inline: "nearest"});
    // A result above the sender list can move the scrollbar even when the
    // button hasn't moved on screen. Follow the button only while it stays put.
    const area = scroller(), position = () => more.getBoundingClientRect?.().top ?? area.scrollTop;
    const start = position();
    const update = render => {
      if (!current()) return;
      const waiting = area === scroller() && Math.abs(position() - start) < 2 && !readerMoved(more);
      // WebKit may leave a visible sender post below the viewport when a
      // slower source page inserts rows above it. Measure any remaining shift.
      const top = !waiting ? following?.getBoundingClientRect?.().top : null;
      const hold = top != null && (following.contains(document.activeElement) || top <= readingEdge(area));
      const target = render();
      if (hold) area.scrollTop += following.getBoundingClientRect().top - top;
      if (!waiting) return;
      if (target !== more) target.tabIndex = -1;
      target.focus({preventScroll: true});
      target.scrollIntoView({block: target === more ? "nearest" : "start", inline: "nearest"});
    };
    try {
      const data = await read();
      update(() => append(data));
    } catch (error) {
      update(() => {
        feedback.replaceChildren(readProblem(failure, error));
        return more;
      });
    } finally {
      more.removeAttribute("aria-disabled");
      more.removeAttribute("aria-busy");
    }
  };
}
// A hit count describes only the displayed results. The scope explains anything we could not search.
function addSourceResults(search, data) {
  const {list, empty, notes, scope, scopeLabel, total, more: next, ranges} = search;
  const offset = list.children.length;
  list.append(...data.items.map(searchItem));
  total.textContent = data.state === "unavailable" ? "原資料は検索対象外です"
    : `原資料の一致　${list.children.length}件表示${data.next_cursor ? "（続きあり）" : ""} · 新しい投稿順`;
  empty.textContent = list.children.length ? "" : data.next_cursor ? "ここまでに検索した範囲では見つかりませんでした。「続きを検索」で残りを検索できます。"
    : `${data.empty || "検索した範囲では見つかりませんでした。"}${data.state === "searched" ? "見つからないことは、記録がないことを意味しません。" : ""}`;
  empty.hidden = !empty.textContent;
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
  if (ranges.length === 1 || !list.children.length) scope.open = !list.children.length;
  search.cursor = data.next_cursor; next.hidden = !data.next_cursor;
  return list.children[offset] || (next.hidden ? total : next);
}
async function loadSearch() {
  if (!state.project) return;
  const request = ++state.mainRequest, project = state.project, query = state.query, view = $("panel-view");
  $("error").hidden = true;
  clearSearchError();
  state.search = null;
  view.replaceChildren(el("p", "検索中…", "empty"));
  const sources = cursor => api("sources", {project, q: query, cursor});
  try {
    const [data, senders] = await Promise.all([sources(null), senderMatches(project, query)]);
    if (request !== state.mainRequest) return;
    const search = searchResults(query, data, senders);
    addSourceResults(search, data);
    listContinuation(search, () => sources(search.cursor), page => addSourceResults(search, page), "続きを検索できませんでした。", senders);
    state.search = search;
    showPanelStart();
  } catch (error) {
    if (request !== state.mainRequest) return;
    const invalid = ["bad_search_filter", "search_query_empty"].includes(error.code);
    const problem = readProblem("検索できませんでした。", error, invalid ? null : () => loadSearch());
    problem.id = "search-problem";
    view.replaceChildren(problem);
    if (invalid) {
      $("message-search").setAttribute("aria-invalid", "true");
      $("message-search").setAttribute("aria-describedby", "search-problem");
      setSearchOpen(true);
      $("message-search").focus({preventScroll: true});
    }
    showPanelStart();
  }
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
async function senderMatches(project, query) {
  // Sources search covers text only: posts whose sender name contains every search word come from api/senders.
  const box = el("section", null, "sender-matches"), list = el("div"), more = el("button", "続きを表示", "load-more");
  const feedback = el("div");
  more.setAttribute("aria-label", "投稿者名が一致する投稿の続きを表示");
  let cursor = null;
  const read = () => api("senders", {project, q: query, cursor});
  const append = data => {
    const offset = list.children.length;
    list.append(...data.items.map(row => post(row, false, null, {expandOriginal: true})));
    cursor = data.next_cursor;
    more.hidden = !cursor;
    return list.children[offset] || (more.hidden ? box : more);
  };
  try {
    append(await read());
    if (!list.children.length) return null;
  } catch (error) {return error.code === "bad_request" ? null : el("p", "投稿者名での検索はできませんでした。", "state-note");}
  listContinuation({more, feedback}, read, append, "投稿者名の一致を追加で読み込めませんでした。");
  box.append(el("h3", "投稿者名が一致する投稿"), list, feedback, more);
  return box;
}
function isOcrHit(item) {
  return item?.source === "attachment_ocr" || item?.source === "ocr";
}
function searchItem(item) {
  const row = el("div", null, "panel-item search-item"), meta = el("div", null, "panel-item-meta");
  const ocr = isOcrHit(item);
  meta.append(chip(ocr ? `添付OCR${item.page != null ? ` ${item.page}ページ` : ""}` : "本文", ocr ? "info" : "muted"));
  if (item.message_id != null) meta.append(openPostButton(item.message_id, item));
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
function renderRegistered(data) {
  // MCS registered data is its own record, apart from chat: every dataset says whether it was obtained.
  const box = el("div", null, "panel registered");
  box.append(el("h2", "MCS登録データ"), el("p", "MCS の患者情報に登録されたデータです。チャットの投稿とは別の記録です。", "panel-head"));
  if (data.collection_enabled === false && data.collection_reason === "config_missing") box.append(el("p", "設定ファイルがないため、登録データは収集していません。表示は以前に取得した記録だけです。", "state-note"));
  else if (data.collection_enabled === false) box.append(el("p", "登録データの収集は設定で無効になっています。表示は以前に取得した記録だけです。", "state-note"));
  else if (data.collection_enabled !== true) box.append(el("p", "登録データの収集の設定を読み取れません。表示は取得済みの記録だけです。", "state-note"));
  if (data.state === "unavailable") {box.append(el("p", "このスナップショットは古い形式のため、登録データを読み取れません。", "state-note")); return box;}
  if (data.state === "not_linked" || !data.datasets?.length) {
    box.append(el("p", "この患者の登録データは取得していません（MCS の医療記録との対応付けを確認できないか、グループのルームです）。", "state-note"));
    return box;
  }
  const cards = el("div", null, "cards");
  // Observation items whose values were never fetched are one table of 未取得 rows, not a card each.
  const unfetched = data.datasets.filter(dataset => dataset.dataset === "observation_values" && dataset.state === "unknown" && !dataset.rows?.length && dataset.item);
  for (const dataset of data.datasets) if (!unfetched.includes(dataset)) cards.append(registeredCard(dataset));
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
  schema_error: "応答の形式を読み取れませんでした", http_error: "MCS がエラーを返しました", forbidden: "閲覧権限がありません",
  session_expired: "ログインの有効期限が切れていました", network_error: "通信エラー", deadline_exceeded: "時間内に終わりませんでした",
  capacity_limit: "取得件数の上限に達しました", scope_changed: "取得範囲が変わりました", fetch_error: "取得に失敗しました",
  snapshot_missing: "一部のデータを取得できませんでした", page_limit: "ページ数の上限で取得を止めました",
  association_unverified: "MCS の医療記録との対応付けを確認できません", cached_session_required: "ログイン情報がないため取得していません",
  definition_mapping_changed: "検査項目の定義が変わりました", run_lock_busy: "別の取得処理が実行中でした", restore_in_progress: "復元処理の実行中でした",
};
function registeredTable(label, headers, rows, type, dateHint = "") {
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
    const observer = new ResizeObserver(() => {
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
function registeredCard(dataset) {
  const actions = [chip(dataset.state_label || "未確認", registeredTones[dataset.state] || "warn"), ...(dataset.historical ? [chip("過去の記録", "muted")] : [])];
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
    else box.append(el("p", `行を表示できません（${dataset.state_label || "状態不明"}）。`, "state-note"));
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
  if (dataset.rows_total > rows.length) box.append(el("p", `他${dataset.rows_total - rows.length}件（先頭 ${rows.length} 件を表示）`, "panel-head"));
  return box;
}
async function showMeds(target, message, request, page = 0) {
  // Only the latest press for this panel may draw, whichever response arrives last.
  const token = target.medsToken = (target.medsToken || 0) + 1;
  const current = () => request === state.detailRequest && token === target.medsToken;
  const show = startRecordPage(target, "薬剤を読込中…", true);
  try {
    const data = await api("panel", {project: state.project, section: "meds", message, page});
    if (current()) show(renderPanel(data.panel, next => showMeds(target, message, request, next)));
  } catch (error) {if (current()) show(readProblem(`投稿 ${message} の薬剤を取得できませんでした。`, error, () => showMeds(target, message, request, page)));}
}
$("patient-form").onsubmit = event => {event.preventDefault(); (state.onSearch || loadPatients)();};
$("more-patients").onclick = () => loadPatients(true);
$("patients-toggle").onclick = () => shell.openList(!document.body.classList.contains("list-open"));
$("close-list").onclick = () => shell.openList(false);
