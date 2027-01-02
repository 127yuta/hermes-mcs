"use strict";
// Tenant collaboration screen & embedded patient/today widgets:
// - In-place single-card DOM patching (zero full-list redraws on reactions, acks, pins, edits, replies, checklists)
// - Separated toolbar/composer & list host so live debounced search and background sync never drop focus or drafts
// - Structured rich message rendering (@mention pills & clean quote blocks without innerHTML), quote-reply, reply editing
// - Skeleton loading on first fetch, top progress bar on revalidation, and keyset cursor pagination.
const COLLAB_TABS = [
  ["notifications", "通知"],
  ["messages", "事業所内連絡"],
  ["tasks", "タスク"],
  ["handover", "シフト申し送り"],
];

const MSG_CHANNELS = {general: "全体連絡", patient: "患者連絡", direct: "個別連絡"};
const MSG_PRIORITIES = {normal: "通常", important: "重要", urgent: "緊急"};
const REACTION_CATALOG = [
  ["understood", "承知"],
  ["checked", "確認"],
  ["thanks", "感謝"],
  ["working", "対応中"],
  ["consult", "要相談"],
];

function freshMessageDraft() {
  return {
    open: false,
    channel: "general",
    priority: "normal",
    patientId: null,
    title: "",
    body: "",
    needsResolution: false,
    pinned: false,
    mentions: [],
  };
}

const COLLAB_NOTIF_DEFAULTS = Object.freeze({
  notifShowPrefs: false,
  notifFilter: "all", // "all" | "unread" | "snoozed" | "bookmarked" | "dismissed"
  notifCategory: "",
  notifSeverity: "",
  notifQuery: "",
  notifSort: "newest", // "newest" | "oldest" | "severity"
});

const collabState = {
  tab: "notifications",
  focusId: null,
  ...COLLAB_NOTIF_DEFAULTS,
  notifNextBefore: null,
  notifItems: [],
  msgChannel: "",
  msgMentionsOnly: false,
  msgUnackedOnly: false,
  msgUnresolvedOnly: false,
  msgBookmarkedOnly: false,
  msgQuery: "",
  entryDrafts: new Map(),
  pendingReplies: new Map(),
  msgDraft: freshMessageDraft(),
  msgDraftsByActor: new Map(),
  taskView: "mine",
  taskStatus: "active",
  taskAssignee: "",
  taskPriority: "",
  taskDueBucket: "",
  taskSort: "default",
  taskScopeOnly: false,
  taskBookmarkedOnly: false,
  taskQuery: "",
  handoverHours: 24,
  taskDraftsByActor: new Map(),
  request: 0,
  reloadList: null,
};
// Every tab of this screen draws into one list, so they share one generation.
const collabListReads = sectionRuntime(collabState, "request");
const pendingCollabListRefreshes = new WeakSet();

// The reload callback owns the rendered rows and any patient filter. Keep only the
// operator's filters, drafts and pending writes when leaving this tab.
function clearCollabTab() {
  collabListReads.cancel();
  collabState.focusId = null;
  collabState.reloadList = null;
  collabState.notifItems = [];
  collabState.notifNextBefore = null;
}

// Searches, filters and selected records must not follow an operator change.
// Drafts remain keyed by operator so the original author can resume editing.
function resetCollabActor() {
  clearCollabTab();
  Object.assign(collabState, COLLAB_NOTIF_DEFAULTS);
  resetMessageFilters();
  resetTaskFilters();
  getActorMessageDraft();
}

function updateCollabNavBadge() {
  renderNavBadges("collab");
  hc.page?.querySelector(".today-collab-slot")?.syncUnread?.();
}

function getActorMessageDraft(actor = hc.actor) {
  const key = actor || 0;
  let draft = collabState.msgDraftsByActor.get(key);
  if (!draft) {
    draft = freshMessageDraft();
    collabState.msgDraftsByActor.set(key, draft);
  }
  collabState.msgDraft = draft;
  return draft;
}

function shouldDeferCollabBackgroundRefresh(container) {
  const listHost = container?.querySelector?.(".collab-list");
  if (!listHost) return false;
  const selection = container.querySelector(".collab-bulk-bar");
  const reading = [...listHost.querySelectorAll(".collab-reaction-people[open]")].some(people => {
    const thread = people.closest(".collab-thread");
    return (!thread || thread.open) && people.getClientRects?.().length !== 0;
  });
  if (reading || (selection && !selection.hidden)) {
    pendingCollabListRefreshes.add(listHost);
    return true;
  }
  if (listHost.querySelector(".collab-edit-form")) return true;
  for (const box of listHost.querySelectorAll?.("textarea") || []) {
    if (box.value?.trim()) return true;
  }
  for (const inp of listHost.querySelectorAll?.("input") || []) {
    if (inp.type === "text" && inp.value?.trim()) return true;
  }
  const active = document.activeElement;
  if (active && listHost.contains(active) && (active.tagName === "TEXTAREA" || active.tagName === "INPUT")) {
    if (active.type !== "checkbox" && active.value?.trim()) return true;
  }
  pendingCollabListRefreshes.delete(listHost);
  return false;
}

function resumeCollabListRefresh(node) {
  const list = hc.page?.querySelector(".collab-body")?.querySelector(".collab-list");
  if (pendingCollabListRefreshes.has(list) && list.contains(node)) {
    refreshActiveCollabTab({background: true});
  }
}

function refreshActiveCollabTab({background = false} = {}) {
  if (hc.mode !== "collab" || !hc.page?.isConnected) return;
  const container = hc.page.querySelector(".collab-body");
  if (!container) return;
  if (background && shouldDeferCollabBackgroundRefresh(container)) return;
  if (typeof collabState.reloadList === "function") {
    collabState.reloadList({preserveComposer: true, background});
    return;
  }
  showCollab({section: collabState.tab, id: collabState.focusId});
}

// ---------- Rich Message Rendering & Author Avatar Helpers (Zero innerHTML) ----------

function staffInitial(name) {
  const clean = String(name || "").trim();
  if (!clean) return "職";
  const firstPart = clean.split(/\s+/)[0];
  return Array.from(firstPart).slice(0, 1).join("") || "職";
}

function buildStaffAvatar(staffId, name, {small = false} = {}) {
  const hue = Math.abs(Number(staffId || 0)) % 6;
  const av = el("span", staffInitial(name), `collab-avatar${small ? " collab-avatar-sm" : ""}`, {
    "aria-hidden": "true",
  });
  av.dataset.hue = String(hue);
  return av;
}

function escapeRegExp(str) {
  return String(str).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

// Keep token boundaries in sync with homecare_notifications. Quoted text never expands the audience.
function buildMentionMatcher(staff = collabStaff()) {
  const named = new Map();
  for (const row of staff) {
    for (const alias of new Set([row.name, row.compact])) {
      if (!alias) continue;
      if (!named.has(alias)) named.set(alias, new Set());
      named.get(alias).add(row.id);
    }
  }
  const tokens = [...named.keys()].sort((a, b) => b.length - a.length).map(escapeRegExp);
  tokens.push("全員", "当番", "[aA][lL][lL]", "[oO][nN][dD][uU][tT][yY]");
  const boundary = "\\s、。,.!?！？:：;；/／()（）\\[\\]「」『』<>";
  const pattern = new RegExp("(^|[" + boundary + "])([@＠](" + tokens.join("|")
    + ")(?:（職員ID ([1-9][0-9]{0,18})）)?)(?!（職員ID)(?=(?:さん|様|先生|氏|君)?(?:$|[" + boundary + "@＠]))", "g");
  return {pattern, named};
}

function textMentions(line, matcher) {
  if (/^\s*[>＞]/.test(line) || !/[@＠]/.test(line)) return [];
  const found = [];
  for (const match of line.matchAll(matcher.pattern)) {
    const [, prefix, token, name, key] = match;
    const ids = matcher.named.get(name);
    const all = !key && /^(?:全員|all)$/i.test(name), duty = !key && /^(?:当番|onduty)$/i.test(name);
    // An obsolete full name must not look like a shorter valid recipient or group.
    const qualified = !key && /^([^@＠\n]{1,60}?)（職員ID(?: ([1-9][0-9]{0,18})）)?/u.exec(
      line.slice(match.index + prefix.length + 1));
    const parts = qualified && qualified[1].split(/[。！？!?]/);
    const stale = qualified && (parts.length === 1 || !matcher.named.get(parts.at(-1).trim())?.has(Number(qualified[2])));
    const ambiguous = stale || (!all && !duty && (key ? !ids?.has(Number(key)) : ids?.size !== 1));
    const me = !ambiguous && (all || (duty ? notifState.onDuty : key ? Number(key) === hc.actor : ids?.has(hc.actor)));
    found.push({start: match.index + prefix.length, token, all, duty, ambiguous, me});
  }
  return found;
}

function appendRichTextWithMentions(target, lineText, matcher) {
  let from = 0;
  for (const {start, token, me} of textMentions(lineText, matcher)) {
    if (start > from) target.append(lineText.slice(from, start));
    target.append(el("span", token, "collab-mention-pill" + (me ? " is-me" : "")));
    from = start + token.length;
  }
  if (from < lineText.length) target.append(lineText.slice(from));
}

function renderRichMessageBody(text, {compact = false} = {}) {
  const wrap = el("div", null, `collab-rich-text${compact ? " is-compact" : ""}`);
  const lines = String(text || "").split(/\r?\n/);
  const matcher = buildMentionMatcher();
  let mode = null; // "quote" | "para"
  let buf = [];

  const flush = () => {
    if (!buf.length) return;
    if (mode === "quote") {
      const qBox = el("blockquote", null, "collab-quote-block");
      buf.forEach((line, idx) => {
        if (idx > 0) qBox.append("\n");
        qBox.append(line);
      });
      wrap.append(qBox);
    } else {
      const p = el("p", null, "collab-msg-body");
      buf.forEach((line, idx) => {
        if (idx > 0) p.append("\n");
        appendRichTextWithMentions(p, line, matcher);
      });
      wrap.append(p);
    }
    buf = [];
    mode = null;
  };

  for (const rawLine of lines) {
    const qMatch = rawLine.match(/^\s*[>＞]\s?(.*)$/);
    if (qMatch) {
      if (mode !== "quote") flush();
      mode = "quote";
      buf.push(qMatch[1]);
    } else {
      if (mode === "quote") flush();
      mode = "para";
      buf.push(rawLine);
    }
  }
  flush();
  return wrap;
}

// ---------- Screen Shell ----------

function showCollab(options = {}) {
  // Local tab switches bypass setScreen. Give each tab a turn just like a screen.
  const current = hcTurn();
  if (current.signal) current.signal.addEventListener("abort", clearCollabTab, {once: true});
  else clearCollabTab();
  const validTab = COLLAB_TABS.some(([k]) => k === options.section) ? options.section : collabState.tab;
  collabState.tab = validTab;
  collabState.focusId = options.id || null;
  getActorMessageDraft();
  shell.setMode("collab");
  const strip = tabs(COLLAB_TABS, validTab, key => {
    if (key !== collabState.tab) leaveEditors(hc.page, () => showCollab({section: key, focusTab: true}));
  }, {label: "連絡・タスクの表示", controls: "panel-view"});
  strip.classList.add("collab-tabs");
  const symbols = {notifications: "bell", messages: "chat", tasks: "task", handover: "handover"};
  COLLAB_TABS.forEach(([key], i) => strip.children[i].prepend(icon(symbols[key])));
  shell.heading("連絡・タスク", "", [], [strip]);
  if (typeof writeScreenHash === "function") writeScreenHash();
  if (options.focusTab) [...strip.children].find(button => button.tabIndex === 0)?.focus({preventScroll: true});

  if (!hc.actor) {
    const actor = $("hc-actor");
    hcMain(el("section", null, "card", actor.disabled || actor.closest("label")?.hidden
      ? el("p", "連絡・タスクを利用できる職員を確認できませんでした。", "state-note") : operatorPrompt()));
    return;
  }

  const body = el("div", null, "collab-body");
  hcMain(body);
  if (!body.isConnected) return;
  let initial;
  if (validTab === "notifications") {
    if (options.openPreferences === true) collabState.notifShowPrefs = true;
    mountNotificationsTab(body, current.signal);
  }
  else if (validTab === "handover") mountHandoverTab(body, current.signal);
  else initial = mountCollabFeed(body, validTab, options.patientFilter, current.signal);
  if (options.onOpened) return Promise.resolve(initial).then(id => current() && options.onOpened(id));
}

// ---------- Tab 1: Notifications ----------

function mountNotificationsTab(container, screenSignal) {
  const filterBar = el("div", null, "collab-toolbar inbox-toolbar");
  const modeWrap = el("div", null, "chips");
  const modeBtns = new Map();

  const hasFilter = () => collabState.notifFilter !== "all" || Boolean(collabState.notifCategory)
    || Boolean(collabState.notifSeverity) || Boolean(collabState.notifQuery.trim())
    || collabState.notifSort !== "newest";
  const syncToolbarState = () => {
    setBoardToolsActive(tools, hasFilter());
    filters.hint.hidden = !["all", "unread"].includes(collabState.notifFilter) || !filters.labels(collabState.notifQuery).length;
    for (const [mode, btn] of modeBtns.entries()) {
      const active = collabState.notifFilter === mode;
      btn.className = active ? "chip chip-info" : "chip chip-muted";
      btn.setAttribute("aria-pressed", String(active));
    }
    if (notifState.unreadTotal <= 0) readAllBtn.disabled = true;
  };

  for (const [mode, label] of [
    ["all", "すべて"],
    ["unread", "未読のみ"],
    ["snoozed", "後で再通知"],
    ["bookmarked", "しおり"],
    ["dismissed", "非表示"],
  ]) {
    const btn = el("button", label, collabState.notifFilter === mode ? "chip chip-info" : "chip chip-muted", {
      type: "button", "aria-pressed": String(collabState.notifFilter === mode),
      onclick: () => {
        if (collabState.notifFilter === mode) return;
        collabState.notifFilter = mode;
        changeFilter();
      },
    });
    modeBtns.set(mode, btn);
    modeWrap.append(btn);
  }

  const catSelect = el("select", null, "",
    new Option("全種別", ""),
    ...Object.entries(NOTIF_CATEGORIES).map(([k, v]) => new Option(v.label, k)),
  );
  catSelect.value = collabState.notifCategory;
  catSelect.onchange = () => {
    collabState.notifCategory = catSelect.value;
    changeFilter();
  };

  const filters = notificationFilters(collabState.notifSeverity, collabState.notifSort, (severity, sort) => {
    collabState.notifSeverity = severity;
    collabState.notifSort = sort;
    changeFilter();
  });
  const {sevSelect, sortSelect} = filters;

  const search = feedSearch("通知を検索", "件名・内容・患者名", "notifQuery", changeFilter, () => true);

  const readAllBtn = notificationReadAllButton(() => loadList());

  const prefsSlot = el("div", null, "collab-prefs-slot");
  const prefsReads = panelReads(screenSignal);
  function showPrefs() {
    if (collabState.notifShowPrefs) {
      prefsSlot.replaceChildren(buildNotificationPrefsForm({signal: prefsReads.begin().signal}));
    } else {
      prefsReads.cancel();
      prefsSlot.replaceChildren();
    }
  }
  if (collabState.notifShowPrefs) showPrefs();
  const prefsLabel = el("span", collabState.notifShowPrefs ? "通知設定を閉じる" : "通知設定", "sr-only");
  const prefsToggle = el("button", null, "button", icon("sliders"), prefsLabel, {
    type: "button",
    onclick: () => leaveNotificationPrefs(prefsSlot, () => {
      collabState.notifShowPrefs = !collabState.notifShowPrefs;
      prefsToggle.setAttribute("aria-expanded", String(collabState.notifShowPrefs));
      prefsLabel.textContent = collabState.notifShowPrefs ? "通知設定を閉じる" : "通知設定";
      showPrefs();
    }),
  });

  prefsToggle.classList.add("inbox-prefs");
  prefsToggle.title = "通知設定";
  prefsToggle.setAttribute("aria-expanded", String(collabState.notifShowPrefs));
  if (notifState.onDuty) filterBar.append(chip("現在当番中", "info"));
  const tools = boardTools("絞込み", modeWrap,
    el("label", null, "collab-inline-select", el("span", "種別", "sr-only"), catSelect),
    el("label", null, "collab-inline-select", el("span", "重要度", "sr-only"), sevSelect),
    el("label", null, "collab-inline-select", sortSelect), filters.hint,
    el("div", null, "hc-quiet", el("span", "設定に応じてMCSの新着が届きます。"),
      el("button", "MCSチャットで投稿を見る", "text-button", {
        type: "button", onclick: () => openMenuScreen("chats", {showFeed: true}),
      })));
  filterBar.append(search.form, tools, readAllBtn, prefsToggle);
  syncToolbarState();

  const condition = el("span", "", "hc-quiet", {role: "status"});
  const clearFilters = el("button", "絞り込みを解除", "text-button", {type: "button", onclick: () => {
    const searched = Boolean(search.input.value);
    collabState.notifFilter = "all";
    collabState.notifCategory = catSelect.value = "";
    collabState.notifQuery = search.input.value = "";
    collabState.notifSeverity = sevSelect.value = "";
    collabState.notifSort = sortSelect.value = "newest";
    changeFilter();
    (searched ? search.input : tools.querySelector("summary")).focus();
  }});
  const filterMeta = el("div", null, "collab-active-filters", {hidden: true}, condition, clearFilters);
  function showFilters(fetched) {
    filterMeta.hidden = !hasFilter();
    const mode = collabState.notifFilter;
    const labels = [mode !== "all" && modeBtns.get(mode)?.textContent,
      NOTIF_CATEGORIES[collabState.notifCategory]?.label, ...filters.labels(collabState.notifQuery)];
    if (fetched) labels.push(collabState.notifItems.length + "件" + (collabState.notifNextBefore ? "以上" : ""));
    condition.textContent = labels.filter(Boolean).join(" ・ ");
  }
  filterBar.append(actionHelp("通知の操作", "MCSの投稿一覧は「絞込み」から開けます。件名を押すと詳細が開きます。「確認を伝える」は送信者に確認済みと伝えます。「既読」は自分の通知だけに反映されます。「後で」は再通知、しおりは保存、×は一覧から非表示です。「非表示」から一覧に戻せます。"));
  const listBox = el("div", null, "inbox-list");
  const urgent = urgentPin(() => {
    sortSelect.value = "severity";
    sortSelect.onchange();
    tools.open = true;
    sortSelect.focus({preventScroll: true});
  });
  container.replaceChildren(filterBar, prefsSlot, filterMeta, urgent, listBox);

  const emptyMessage = () => emptyNotificationMessage(collabState.notifFilter,
    collabState.notifCategory || collabState.notifSeverity || collabState.notifQuery.trim(),
    "MCSの新着や事業所内の連絡・タスク割り当てがあるとここに届きます。");

  // While the search is being composed or debounced, retire the old page and prevent
  // a background refresh from re-enabling its read-all button. Undoing the edit reloads it.
  let waitingForQuery = false;
  function changeFilter() {
    collabState.notifItems = [];
    collabState.notifNextBefore = null;
    listBox.notificationExpanded = false;
    listBox.replaceChildren();
    urgent.hidden = true;
    showFilters(false);
    syncToolbarState();
    waitingForQuery = search.input.value.trim() !== collabState.notifQuery;
    if (!waitingForQuery) return loadList();
    collabListReads.cancel();
    readAllBtn.bindPage(collabState.notifFilter, collabState.notifCategory);
  }
  search.input.addEventListener("input", () => {
    if (waitingForQuery || search.input.value.trim() !== collabState.notifQuery) changeFilter();
  });

  async function loadList({append = false, moreBtn = null} = {}) {
    if (screenSignal?.aborted || !listBox.isConnected || waitingForQuery) return;
    if (append && (!collabState.notifNextBefore || !listBox.contains(moreBtn))) return;
    const revision = listBox.notificationRevision;
    if (deferNotificationRefresh(listBox, loadList, revision)) return;
    const actor = hc.actor;
    const {signal, current} = collabListReads.begin(() => actor === hc.actor && listBox.isConnected);
    let progressBar = null;
    if (!append) {
      readAllBtn.bindPage(collabState.notifFilter, collabState.notifCategory);
      showFilters(false);
      collabState.notifNextBefore = null;
      progressBar = beginNotificationRefresh(listBox, false);
    }
    try {
      const result = await notificationPage(listBox, {actor, mode: collabState.notifFilter, limit: 50, current, signal,
        category: collabState.notifCategory, severity: collabState.notifSeverity, query: collabState.notifQuery,
        sort: collabState.notifSort, before: append && collabState.notifNextBefore, previous: collabState.notifItems});
      progressBar?.remove();
      if (!result || !current()) return;
      if (deferNotificationRefresh(listBox, loadList, revision)) return;
      const {data, items, newlyAdded, cursor} = result;
      notifState.unreadTotal = Number(data.unread_total || 0);
      notifState.unreadUrgent = Number(data.unread_urgent || 0);
      notifState.snoozedTotal = Number(data.snoozed_total || 0);
      notifState.bookmarkedTotal = Number(data.bookmarked_total || 0);
      syncUrgentPin(urgent, {unread: collabState.notifFilter === "unread", urgent: notifState.unreadUrgent,
        newest: collabState.notifSort === "newest",
        narrowed: Boolean(collabState.notifCategory || collabState.notifSeverity || collabState.notifQuery.trim())});
      if (!append) {
        notifState.listLatestId = Number(data.latest_id || 0);
        readAllBtn.bindPage(collabState.notifFilter, collabState.notifCategory, data);
      }
      notifState.pollEtag = "";
      updateBellBadge();
      syncToolbarState();

      collabState.notifItems = items;
      collabState.notifNextBefore = cursor;

      showFilters(true);

      if (!collabState.notifItems.length) {
        replaceNotifications(listBox, [el("p", emptyMessage(), "empty")]);
        return;
      }
      const leavesFilter = collabState.notifFilter === "unread" || collabState.notifFilter === "snoozed";
      const handleRemoved = removedItem => {
        if (!listBox.isConnected || actor !== hc.actor || !collabState.notifItems.includes(removedItem)) return;
        collabState.notifItems = collabState.notifItems.filter(i => i !== removedItem);
        readAllBtn.restrictTo(collabState.notifItems[0]);
        showFilters(true);
        syncToolbarState();
        settleNotificationGroups(listBox);
        if (!listBox.querySelectorAll(".notif-item").length) {
          if (collabState.notifNextBefore) {
            collabState.notifNextBefore = null;
            loadList();
          } else {
            listBox.replaceChildren(el("p", emptyMessage(), "empty"));
          }
        }
      };
      const makeNotifNode = item => buildNotificationCard(item, {
        onRemovedFromFilter: leavesFilter ? handleRemoved : null,
        onChanged: info => {
          if (info?.removed) {
            handleRemoved(item);
            return;
          }
          if (info?.inPlaceBookmark) {
            if (collabState.notifFilter === "bookmarked" && !info.item.bookmarked) loadList();
            return;
          }
          loadList();
        },
      });
      const nextBtn = collabState.notifNextBefore ? notificationMoreButton(collabState.notifSort, loadList) : null;
      if (append && listBox.querySelector(".notif-item")) {
        return appendNotifications(listBox, moreBtn, newlyAdded, makeNotifNode, collabState.notifSort, nextBtn);
      }
      const nodes = [notificationNodes(listBox, collabState.notifItems, makeNotifNode, {sort: collabState.notifSort})];
      if (nextBtn) nodes.push(nextBtn);
      replaceNotifications(listBox, nodes);
    } catch (err) {
      progressBar?.remove();
      if (err?.name === "AbortError") return;
      if (!current()) return;
      if (deferNotificationRefresh(listBox, loadList, revision)) return;
      if (append) {
        if (typeof showNotice === "function") showNotice("通知の続きを読み込めませんでした。もう一度お試しください。", "warn");
      } else {
        listBox.replaceChildren(notificationReadProblem(() => loadList()));
      }
    }
  }

  collabState.reloadList = () => loadList();
  loadList();
}

// ---------- Tab 2: Internal Tenant Messages ----------

function reactionMatches(data, request, actor) {
  if (data?.message_id !== request.message_id || data.staff_id !== actor || data.version !== request.version
      || data.reaction !== request.reaction || data.added !== request.active || !Array.isArray(data.reactions)) return false;
  const seen = new Set();
  let mine = false;
  for (const entry of data.reactions) {
    if (!entry || seen.has(entry.kind) || !REACTION_CATALOG.some(([kind]) => kind === entry.kind)
        || typeof entry.mine !== "boolean" || !Number.isSafeInteger(entry.count) || entry.count < 1
        || !Array.isArray(entry.actors) || entry.actors.length !== entry.count
        || !entry.actors.every(name => typeof name === "string")) return false;
    seen.add(entry.kind);
    if (entry.kind === request.reaction) mine = entry.mine;
  }
  return mine === request.active;
}

function collabReactionPeople(groups, open) {
  const summary = el("summary", null, null, el("span", "押した人", "stamp-people-label"));
  const complete = groups.every(entry => entry.people);
  if (complete) {
    const count = groups.reduce((sum, entry) => sum + entry.count, 0);
    summary.append(stampPeoplePreview(groups[0].people[0], count));
  } else summary.append(chip("一部の名前は" + acquisitionLabel("not_fetched"), "warn"));
  const lines = groups.map(({label, count, people}) =>
    [label + " " + count, people ? people.join("、") : "名前は" + acquisitionLabel("not_fetched")]);
  const people = el("details", null, "stamp-actors collab-reaction-people", {open}, summary, kv(lines));
  people.addEventListener("toggle", () => {
    if (!people.open) resumeCollabListRefresh(people);
  });
  return people;
}

function buildReactionBar(message, reload, peopleOpen = false) {
  const actor = hc.actor;
  const byKind = new Map((message.reactions || []).map(r => [r?.kind, r]));
  const bar = el("div", null, "collab-reactions", {role: "group", "aria-label": "リアクションスタンプ"});
  const feedback = el("span", "", "reaction-feedback", {role: "status"});
  const live = () => bar.isConnected && actor === hc.actor;
  const summary = [], groups = [];
  const buttons = [];
  for (const [kind, label] of REACTION_CATALOG) {
    const entry = byKind.get(kind);
    const count = Number.isSafeInteger(entry?.count) && entry.count > 0 ? entry.count : 0;
    const mine = Boolean(entry?.mine);
    const people = count && Array.isArray(entry.actors) && entry.actors.length === count &&
      entry.actors.every(name => typeof name === "string" && name.trim()) ? entry.actors : null;
    if (count) groups.push({label, count, people});
    const names = people ? label + "　" + people.join("、") : "";
    if (names) summary.push(names);
    const btn = el("button", null, "collab-reaction-btn" + (mine ? " is-mine" : "") + (count ? " has-count" : ""),
      mine ? icon("check") : null, el("span", count ? label + " " + count : label), {
        type: "button", "aria-pressed": String(mine),
        title: names ? names + (mine ? "（もう一度押すと取消）" : "") : "「" + label + "」を押す",
        onclick: async () => {
          if (!live() || btn.disabled || bar.getAttribute("aria-busy") === "true") return;
          bar.setAttribute("aria-busy", "true");
          for (const other of buttons) other.setAttribute("aria-disabled", "true");
          feedback.replaceChildren();
          const request = {message_id: message.message_id, version: message.version, reaction: kind, active: !mine};
          try {
            const res = await hcPost("message.react", request, {quiet: true,
              verify: data => reactionMatches(data, request, actor)});
            if (!live()) {
              if (actor === hc.actor) await reload();
              return;
            }
            message.reactions = res.reactions;
            const next = buildReactionBar(message, reload, Boolean(bar.querySelector(".collab-reaction-people")?.open));
            const focus = buttons.indexOf(document.activeElement);
            replaceNodeInPlace(bar, next);
            if (focus >= 0) next.children[focus]?.focus({preventScroll: true});
            resumeCollabListRefresh(next);
          } catch (err) {
            if (!live()) return;
            if (!["outcome_unknown", "version_conflict", "not_found"].includes(err.code)) {
              feedback.textContent = err.message || "スタンプを更新できませんでした。";
              return;
            }
            for (const other of buttons) other.disabled = true;
            const old = bar.querySelector(".collab-reaction-people");
            if (old) {
              old.querySelector(".stamp-people-label").textContent = "押した人（更新前）";
              old.querySelector(".stamp-people-preview")?.remove();
            }
            const retry = el("button", null, "text-button", icon("refresh"), el("span", "再読み込み"), {
              type: "button", onclick: async () => {
                if (!live() || retry.disabled) return;
                const edit = bar.closest(".collab-msg-card")?.querySelector(".collab-edit-form");
                if (edit) {
                  feedback.firstElementChild.textContent = "編集中の内容を保存するか、キャンセルしてから再読み込みしてください。";
                  edit.querySelector("textarea")?.focus();
                  return;
                }
                retry.disabled = true;
                try { await reload(); } finally { retry.disabled = false; }
              },
            });
            feedback.replaceChildren(el("span", err.code === "outcome_unknown"
              ? "スタンプの保存結果を確認できません。" : "この投稿が変更されました。"), retry);
          } finally {
            bar.removeAttribute("aria-busy");
            for (const other of buttons) other.removeAttribute("aria-disabled");
          }
        },
      });
    buttons.push(btn);
    bar.append(btn);
  }
  summary.push("もう一度押すと取り消せます。");
  if (!message.parent_id && message.author_staff_id !== actor && !message.acked_by_me) {
    summary.push("確認の記録は「確認しました」から。");
  }
  bar.append(actionHelp("リアクションと確認", summary.join("\n")));
  if (groups.length) {
    const people = collabReactionPeople(groups, peopleOpen);
    people.dataset.forMessage = String(message.message_id);
    bar.append(people);
  }
  bar.append(feedback);
  return bar;
}

function collabSearchMatches(query, fields) {
  // Match the API's literal SQLite LIKE per field, including its ASCII-only case folding.
  const fold = text => text.replace(/[A-Z]/g, letter => letter.toLowerCase());
  const needle = fold(query.trim());
  return fields.some(value => typeof value === "string" && fold(value).includes(needle));
}

function messageMatchesActiveFilters(msg) {
  if (collabState.msgChannel && msg.channel !== collabState.msgChannel) return false;
  if (collabState.msgMentionsOnly && !msg.mentioned_me) return false;
  if (collabState.msgUnackedOnly && (msg.author_staff_id === hc.actor || msg.acked_by_me)) return false;
  if (collabState.msgUnresolvedOnly && !(msg.needs_resolution && !msg.resolved)) return false;
  if (collabState.msgBookmarkedOnly && !msg.bookmarked) return false;
  if (collabState.msgQuery && !collabSearchMatches(collabState.msgQuery, [
    msg.title, msg.body, msg.patient_name, ...(msg.replies || []).map(reply => reply.body),
  ])) return false;
  return true;
}

function collabRecordLinks(item) {
  const controls = [];
  const add = (text, symbol, tone, allowed, open) => {
    if (allowed) {
      controls.push(el("button", null, "chip chip-" + tone, icon(symbol), el("span", text), {type: "button", onclick: open}));
    } else {
      controls.push(chip(text + "・範囲外", "muted"),
        actionHelp(text + "を開く方法", "「患者の範囲」を切り替えると、選んだ範囲の台帳やMCSを開けます。スマホでは右上の名前から選べます。"));
    }
  };
  if (item.patient_name && item.patient_id) {
    add(ledgerIdentity(item.patient_name, item.patient_id), "patients", "info",
      scopeAllowsPatient(item.patient_id), () => openPatient(item.patient_id));
  }
  if (item.project_id) {
    const source = item.patient_id == null ? null : {patient: item.patient_id, sourceProject: item.project_id};
    add(item.mcs_message_id ? "元のMCS投稿 #" + item.mcs_message_id : "MCSの部屋", "link", "planned",
      scopeAllowsProject(item.project_id) && (!source || scopeAllowsPatient(source.patient)), () => item.mcs_message_id
        ? openLinkedMessage(item.project_id, item.mcs_message_id, source) : openLinkedPatient(item.project_id, source));
  }
  return controls;
}

// The server resolves @names against active staff. A replacement with the same name is a different audience.
// The directory is part of the local key digest only. It never travels with the draft or the post.
// An old bare name is not authority to redirect a message. Let the author
// select the exact replacement without discarding the text or changing other forms.
function offerMentionDirectory(error, form, input) {
  if (!error.fields?.includes("mention_target") || !form.isConnected || form.querySelector(".mention-recheck")) return;
  const allowed = careScopeGuard(), patient = hc.patient;
  const current = () => allowed() && hc.patient === patient && form.isConnected && form.contains(input);
  const box = el("div", null, "mention-recheck", {"data-no-draft": "true"});
  const load = el("button", "最新の職員を確認", "text-button", {type: "button"});
  const result = el("div", null, "state-note", {role: "status"});
  box.append(load, result);
  input.closest(".mention-autocomplete-wrap")?.after(box);
  if (!box.isConnected) form.append(box);
  load.onclick = async () => {
    if (!current() || load.disabled) return;
    load.disabled = true;
    result.textContent = "職員を確認しています…";
    try {
      const {items} = await api("hc/staff");
      if (!current()) return;
      const people = items.filter(row => row.active && Number.isSafeInteger(row.staff_id) && row.staff_id > 0 && row.name?.trim());
      if (!people.length) {result.textContent = "在籍中の職員を確認できません。"; return;}
      const select = el("select", null, "", {"aria-label": "職員IDを確認して選択"});
      select.append(new Option("職員を選択", ""));
      for (const row of people) {
        const name = row.name.trim() + "（職員ID " + row.staff_id + "）";
        select.append(new Option(name, "@" + name));
      }
      const insert = el("button", "選択した宛先に置き換える", "button", {type: "button", disabled: true});
      select.onchange = () => {insert.disabled = !select.value;};
      const info = el("span", "本文の @氏名 を範囲選択してから、職員を選んでください。");
      insert.onclick = () => {
        if (!current() || !select.value || input.disabled || input.readOnly) return;
        const part = input.value.slice(input.selectionStart, input.selectionEnd);
        if (!/^[@＠][^@＠\r\n]+$/.test(part) || input.value.length - part.length + select.value.length > input.maxLength) {
          info.textContent = "置き換える @氏名 だけを選び、本文の長さを確認してください。";
          return;
        }
        input.setRangeText(select.value, input.selectionStart, input.selectionEnd, "end");
        input.dispatchEvent(new Event("input", {bubbles: true}));
        input.focus();
        box.remove();
      };
      result.replaceChildren(info, select, insert);
    } catch {
      if (current()) result.textContent = "職員の確認に失敗しました。入力を残しています。";
    } finally {load.disabled = false;}
  };
}

function collabDraftAudience() {
  const directory = new Map(activeStaffOptions().map(row => [row.staff_id, row.name.trim()]));
  const seen = [...directory].sort(([a], [b]) => a - b);
  function current() {
    let count = 0;
    for (const row of hc.staff || []) {
      if (!row.active) continue;
      if (directory.get(row.staff_id) !== row.name.trim()) return false;
      count++;
    }
    return count === directory.size;
  }
  function bind(form, identity) {
    bindEditorDraft(form, [...identity, seen], current);
  }
  function checkTarget(unchanged, action = "送信") {
    const allowed = careScopeGuard(), patient = hc.patient;
    return retired => {
      if (!retired) {
        return "一時保存の終了を確認できないため、" + action + "していません。入力を残したまま、下書きの状態を確認してください。";
      }
      if (!allowed() || patient !== hc.patient || !current() || !unchanged()) {
        return "入力内容または宛先が変わったため、" + action + "していません。内容と宛先を確認してください。";
      }
      return "";
    };
  }
  const stamp = () => draftDigest(JSON.stringify(seen)).catch(() => null);
  return {bind, checkTarget, stamp};
}

function collabDraftTarget(row) {
  return [row.patient_id, row.project_id, row.mcs_message_id, row.visit_id, row.source_message_id];
}

// Replies and task notes can outlive their card. Only retry the original request,
// with its original key and deadline, even when the operator edits the next draft.
function bindCollabReply({form, input, submit, retry, kind, parent, onSaved}) {
  const id = kind === "task" ? parent.task_id : parent.message_id;
  const task = kind === "task", op = task ? "task.comment" : "message.create";
  const reset = guardForm(form, task ? "タスクの経過メモ" : "メッセージの返信");
  const audience = collabDraftAudience();
  let bound = false;
  const actor = hc.actor, pending = collabState.pendingReplies, slot = actor + "/" + kind + "/" + id;
  const current = () => hc.actor === actor && !closingSession && form.isConnected;
  const review = el("button", "記録を再読み込み", "button", {type: "button", onclick: () => {
    if (current() && !review.hidden) return collabState.reloadList?.({reviewSlot: slot});
  }});
  const status = el("span", "", "state-note", {role: "status"});
  const actions = retry.parentNode;
  actions.prepend(status);
  actions.append(review);
  function sync() {
    const sent = pending.get(slot);
    submit.disabled = Boolean(sent);
    submit.hidden = Boolean(sent?.notice);
    retry.hidden = !sent?.key || Boolean(sent.busy);
    retry.disabled = Boolean(sent?.busy);
    review.hidden = !sent || Boolean(sent.busy || sent.key);
  }
  function finish(sent, notice) {
    if (sent && input.value.trim() === sent) {
      input.value = "";
      reset();
    }
    if (!bound && !pending.has(slot)) {
      audience.bind(form, [task ? "taskCommentNew" : "messageReplyNew", id, parent.version, ...collabDraftTarget(parent)]);
      bound = true;
    }
    status.textContent = notice || "";
    sync();
    if (notice && current() && (document.activeElement === document.body || form.contains(document.activeElement))) {
      actions.scrollIntoView?.({block: "nearest", inline: "nearest"});
    }
  }
  const existing = pending.get(slot);
  if (existing?.busy) existing.finish = finish;
  finish(null, existing?.notice);
  input.addEventListener("input", sync);
  async function send(text, retrying = null) {
    const previous = pending.get(slot);
    if (!current() || previous?.busy || (previous && previous !== retrying)) return;
    const at = retrying?.at ?? Date.now();
    const key = retrying?.key || (hc.meta?.request_key_ops?.includes?.(op) ? newRequestKey() : null);
    const body = task ? {task_id: id, body: text} : {values: {parent_id: id, body: text}};
    if (key) body.request_key = key;
    const attempt = {busy: true, finish};
    pending.set(slot, attempt);
    status.textContent = "";
    setButtonBusy(submit, true, task ? "追加中…" : "送信中…");
    sync();
    if (retrying?.directory) body.draft_directory = retrying.directory;
    if (!retrying && form.dataset.draftBound) {
      const check = audience.checkTarget(() => current() && input.value.trim() === text);
      const [retired, stamp] = await Promise.all([retireEditorDraft(form).catch(() => false), audience.stamp()]);
      body.draft_directory = stamp;
      if (retired) bound = false;
      if (pending.get(slot) !== attempt) return;
      const problem = check(retired && stamp);
      if (problem) {
        pending.delete(slot);
        setButtonBusy(submit, false);
        attempt.finish(null, problem);
        return;
      }
    }
    try {
      await hcPost(op, body, {quiet: true});
    } catch (err) {
      if (pending.get(slot) !== attempt) return;
      pending.delete(slot);
      offerMentionDirectory(err, form, input);
      let notice = err.message || (task ? "追記できませんでした。" : "返信できませんでした。");
      if (err.code === "outcome_unknown" || (retrying && !err.requestKeyUnused)) {
        const retryKey = key && !err.requestKeyUnused ? key : null;
        notice = (task ? "メモの保存結果" : "返信の送信結果") + "が不明です。" +
          (retryKey ? "最初の内容で再送できます。" : "");
        pending.set(slot, retryKey ? {text, key: retryKey, at, notice, directory: body.draft_directory} : {notice});
      }
      setButtonBusy(submit, false);
      attempt.finish(null, notice);
      return;
    }
    if (pending.get(slot) !== attempt) return;
    pending.delete(slot);
    setButtonBusy(submit, false);
    const drafts = collabState.entryDrafts;
    if (drafts.get(slot)?.trim() === text) drafts.delete(slot);
    attempt.finish(text);
    if (closingSession || hc.actor !== actor) return;
    notifState.pollEtag = "";
    broadcastNotifSync();
    pollNotifications({force: true});
    await onSaved(text);
  }
  retry.onclick = () => {
    const sent = pending.get(slot);
    if (!current() || !sent?.key || retry.disabled || sent.busy) return;
    const elapsed = Date.now() - sent.at;
    if (elapsed < 0 || elapsed > RESEND_WINDOW_MS) {
      const notice = "再送の期限が切れました。";
      pending.set(slot, {notice});
      finish(null, notice);
      return;
    }
    return send(sent.text, sent);
  };
  bindCtrlEnterSubmit(input, form);
  form.onsubmit = event => {
    event.preventDefault();
    const text = input.value.trim();
    if (!submit.disabled && text) return send(text);
  };
}

// Filters, card actions and opening another reply all replace the current editor.
function canChangeCollabCard(host) {
  const editor = host.querySelector(".collab-edit-form");
  if (!editor) return true;
  const thread = editor.closest("details");
  if (thread) thread.open = true;
  let hint = editor.querySelector(".feed-edit-hint");
  if (!hint) {
    hint = el("div", "先に編集内容を保存するかキャンセルしてください。", "feed-edit-hint", {role: "alert"});
    editor.prepend(hint);
  }
  (editor.querySelector('input:not([type="hidden"]), textarea') || editor.querySelector("textarea"))?.focus();
  hint.scrollIntoView({block: "nearest"});
  return false;
}

function cancelCollabEdit(form, restore) {
  return leaveEditors(form, () => {
    restore();
    return form.refreshAfterCancel?.();
  }, {closing: true});
}

function lockCollabEdit(form, button) {
  const controls = setFormControlsLocked(form, true);
  form.setAttribute("aria-busy", "true");
  setButtonBusy(button, true, "保存中…");
  return () => {
    setButtonBusy(button, false);
    setFormControlsLocked(form, false, controls);
    form.removeAttribute("aria-busy");
  };
}

function buildMessageCard(msg, handlers) {
  const {staffName, onRefreshSingle = null, onRecordPatched = null, onReloadAll = null, onArchived = null,
    preserveThreadOpen = null, preserveReplyDraft = ""} = handlers;
  const reloadCard = (opts = {}) => (onRefreshSingle ? onRefreshSingle(msg.message_id, opts) : onReloadAll?.());

  const focused = collabState.focusId && collabState.focusId === msg.message_id;
  const unresolved = msg.needs_resolution && !msg.resolved;
  const toneCls = msg.priority === "urgent" || unresolved ? " card-warn" : msg.pinned ? " card-info" : "";
  const card = el("article", null, `card collab-msg-card${toneCls}${focused ? " is-focused" : ""}`);
  card.dataset.messageId = String(msg.message_id);

  const chips = el("div", null, "chips",
    chip(MSG_CHANNELS[msg.channel] || msg.channel, msg.channel === "direct" ? "planned" : "muted"),
    msg.priority !== "normal" ? chip(MSG_PRIORITIES[msg.priority], "warn") : null,
    msg.pinned ? chip("ピン留め", "info") : null,
    unresolved ? chip("要返答・未解決", "warn") : msg.resolved ? chip(`解決済み${msg.resolved_by_name ? `（${staffName(msg.resolved_by, msg.resolved_by_name)}）` : ""}`, "done") : null,
    msg.mentioned_me ? chip("自分宛て", "warn") : null,
    msg.bookmarked ? chip("しおり", "info") : null,
  );

  const timeSpan = el("span", `${notifTime(msg.created_at)}${msg.edited_at ? "（編集済み）" : ""}`, "hc-quiet");
  if (msg.created_at) timeSpan.title = postTime(msg.created_at);
  const authorMeta = el("div", null, "collab-author-meta",
    buildStaffAvatar(msg.author_staff_id, msg.author_name),
    el("div", null, "collab-author-lines",
      el("strong", staffName(msg.author_staff_id, msg.author_name), "collab-author-name"),
      timeSpan,
    ),
  );

  const head = el("div", null, "card-head",
    el("div", null, "collab-card-title-wrap",
      chips,
      msg.title ? el("h3", msg.title) : null,
    ),
    authorMeta,
  );
  const bodyBox = el("div", null, "collab-msg-body-wrap", renderRichMessageBody(msg.body));

  const mentionRow = msg.mentions?.length
    ? el("p", `宛先: ${msg.mentions.map(m => "@" + staffName(m.staff_id, m.name)).join("、")}`, "hc-quiet")
    : null;

  // Linked tasks created from this message
  const linkedTasksRow = msg.linked_tasks?.length
    ? el("div", null, "collab-linked-tasks",
      el("span", "関連タスク:", "hc-quiet"),
      ...msg.linked_tasks.map(t => el("button", `${t.title}（${TASK_STATUSES[t.status] || t.status}）`,
        t.status === "done" ? "chip chip-done" : "chip chip-planned", {
          type: "button",
          onclick: () => setScreen("collab", {section: "tasks", id: t.task_id}),
        })),
    )
    : null;

  const status = el("span", "", "hc-quiet", {role: "status"});
  const reactionBar = buildReactionBar(msg, () => reloadCard());

  const ackNames = (msg.acks || []).map(a => staffName(a.staff_id, a.name)).join("、");
  const ackSummary = msg.ack_count === 0 ? null : el("p", msg.ack_count
    ? `確認済み ${msg.ack_count}名${ackNames ? "（" + ackNames + "）" : ""}`
    : "確認状況は未取得です", "hc-quiet");

  // Thread replies section (declared before actionRow so "引用返信" can target replyInput directly)
  const replies = msg.replies || [];
  const participants = msg.channel === "direct"
    ? new Set([msg.author_staff_id, ...(msg.mentions || []).map(m => m.staff_id)])
    : null;
  const defaultOpen = Boolean(focused || (replies.length > 0 && replies.length <= 4));
  const thread = el("details", null, "collab-thread", {
    open: preserveThreadOpen != null ? Boolean(preserveThreadOpen) : defaultOpen,
  });
  thread.addEventListener("toggle", () => {
    if (!thread.open) resumeCollabListRefresh(thread);
  });
  thread.append(el("summary", replies.length ? `返信 ${replies.length}件` : "返信する"));
  const replyList = el("div", null, "collab-reply-list");
  const replyForm = el("form", null, "collab-reply-form");
  const replyInput = el("textarea", null, "collab-reply-textarea", {
    rows: "2",
    maxlength: "2000",
    required: true,
    value: preserveReplyDraft || "",
    placeholder: "返信を入力（@で候補表示、@氏名・@当番 対応、Ctrl/Cmd+Enterで送信）",
  });

  const insertQuoteReply = (authorName, sourceBody) => {
    const firstLine = String(sourceBody || "").replace(/\r?\n/g, " ").trim().slice(0, 72);
    const quoteLine = `> ${authorName}: ${firstLine}${String(sourceBody || "").length > 72 ? "…" : ""}\n`;
    thread.open = true;
    const cur = replyInput.value || "";
    replyInput.value = (cur && !cur.endsWith("\n") ? `${cur}\n` : cur) + quoteLine;
    replyInput.focus();
    const end = replyInput.value.length;
    try {replyInput.setSelectionRange(end, end);} catch {}
    replyInput.dispatchEvent?.(new Event("input", {bubbles: true}));
  };

  const actionRow = el("div", null, "card-actions");
  const ackBtn = el("button", null, msg.acked_by_me ? "button" : "button button-primary", icon("check"),
    el("span", msg.acked_by_me ? "確認済み" : "確認しました"), {
      type: "button", disabled: msg.acked_by_me,
      onclick: async () => {
        if (!canChangeCollabCard(card)) return;
        setButtonBusy(ackBtn, true);
        try {
          const actor = hc.actor;
          await acknowledgeCollab(msg.message_id);
          if (actor !== hc.actor) return;
          collabChanged();
          await reloadCard();
        } catch (err) {
          status.textContent = err.message || "記録できませんでした";
          setButtonBusy(ackBtn, false);
          if (err.code === "outcome_unknown") ackBtn.disabled = true;
        }
      },
    });
  if (msg.author_staff_id !== hc.actor) actionRow.append(ackBtn);

  if (msg.needs_resolution || msg.resolved) {
    const resBtn = el("button", null, msg.resolved ? "text-button" : "button",
      el("span", msg.resolved ? "未解決に戻す" : "解決済みにする"), {
        type: "button",
        onclick: async () => {
          if (!canChangeCollabCard(card)) return;
          setButtonBusy(resBtn, true);
          try {
            await hcPost("message.resolve", {message_id: msg.message_id, resolved: !msg.resolved, version: msg.version}, {quiet: true});
            await reloadCard();
          } catch (err) {
            status.textContent = err.message || "更新できませんでした";
            setButtonBusy(resBtn, false);
          }
        },
      });
    actionRow.append(resBtn);
  }

  const quoteBtn = el("button", null, "text-button", icon("chat"), el("span", "引用返信"), {
    type: "button",
    onclick: () => insertQuoteReply(staffName(msg.author_staff_id, msg.author_name), msg.body),
  });

  const pinBtn = el("button", null, "text-button", icon("pin"), el("span", msg.pinned ? "ピン解除" : "ピン留め"), {
    type: "button",
    onclick: async () => {
      if (!canChangeCollabCard(card)) return;
      setButtonBusy(pinBtn, true);
      try {
        await hcPost("message.pin", {message_id: msg.message_id, pinned: !msg.pinned, version: msg.version}, {quiet: true});
        // Pinning reorders the top of the feed, so revalidate list order smoothly.
        if (onReloadAll) await onReloadAll();
        else await reloadCard();
      } catch (err) {
        status.textContent = err.message || "更新できませんでした";
      } finally {
        setButtonBusy(pinBtn, false);
      }
    },
  });
  const bmBtn = el("button", null, "text-button", icon("bookmark"), el("span", msg.bookmarked ? "しおり解除" : "しおり"), {
    type: "button",
    "aria-pressed": String(Boolean(msg.bookmarked)),
    onclick: async () => {
      if (!canChangeCollabCard(card)) return;
      setButtonBusy(bmBtn, true);
      try {
        await toggleItemBookmark("message", msg.message_id);
        await reloadCard();
      } catch {
        setButtonBusy(bmBtn, false);
      }
    },
  });
  const taskFromMsgBtn = el("button", null, "text-button", icon("task"), el("span", "タスク化"), {
    type: "button",
    onclick: () => openQuickTaskDialog({
      patientId: msg.patient_id,
      patientName: msg.patient_name,
      projectId: msg.project_id,
      mcsMessageId: msg.mcs_message_id,
      sourceMessageId: msg.message_id,
      fromDirect: msg.channel === "direct",
      // Never pre-fill private direct-message content into a workspace-visible task form.
      defaultTitle: msg.channel === "direct" ? "" : (msg.title || msg.body.slice(0, 50)),
      defaultDetail: msg.channel === "direct" ? "" : msg.body.slice(0, 400),
      onCreated: () => reloadCard(),
    }),
  });
  const extraId = "collab-message-actions-" + msg.message_id;
  const extras = el("div", null, "card-actions collab-message-extras", {id: extraId, hidden: true}, pinBtn, bmBtn);
  const more = el("button", null, "text-button", icon("more"), el("span", "その他"), {
    type: "button", "aria-controls": extraId, "aria-expanded": "false", "aria-label": "その他の操作",
    onclick: () => {
      extras.hidden = !extras.hidden;
      more.setAttribute("aria-expanded", String(!extras.hidden));
    },
  });
  actionRow.append(quoteBtn, taskFromMsgBtn, more);

  function bindEdit(item, form, button, box, input, read) {
    const reply = item !== msg, audience = collabDraftAudience();
    const identity = reply ? ["messageReplyEdit", msg.message_id, msg.version, item.message_id, item.version]
      : ["messageEdit", msg.message_id, msg.version];
    const bind = () => audience.bind(form, [...identity, ...collabDraftTarget(msg)]);
    const reset = guardForm(form, reply ? "返信の編集" : "メッセージの編集");
    bind();
    bindCtrlEnterSubmit(input, form);
    const actor = hc.actor, version = item.version, parentVersion = msg.version;
    form.onsubmit = async event => {
      event.preventDefault();
      if (button.disabled || actor !== hc.actor) return;
      const values = read();
      const check = audience.checkTarget(() => form.isConnected && item.version === version &&
        msg.version === parentVersion && JSON.stringify(read()) === JSON.stringify(values), "保存");
      const unlock = lockCollabEdit(form, button);
      let saved, stamp, retired = false;
      try {
        if (form.dataset.draftBound) {
          [retired, stamp] = await Promise.all([retireEditorDraft(form).catch(() => false), audience.stamp()]);
          const problem = check(retired && stamp);
          if (problem) throw new Error(problem);
        }
        const res = await hcPost("message.update", {
          ...(stamp && {draft_directory: stamp}), message_id: item.message_id, values: {...values, version: item.version},
        }, {quiet: true, verify: data => {
          const record = data?.record;
          return record?.message_id === item.message_id && Number.isSafeInteger(record.version) &&
            record.version > item.version && typeof record.body === "string" &&
            (reply ? record.parent_id === msg.message_id : Array.isArray(record.replies));
        }});
        saved = res.record;
      } catch (err) {
        offerMentionDirectory(err, form, input);
        status.textContent = err.message || (reply ? "返信を保存できませんでした" : "保存できませんでした");
        unlock();
        if (retired && form.isConnected) bind();
        return;
      }
      reset();
      box.replaceChildren(renderRichMessageBody(saved.body, {compact: reply}));
      collabChanged();
      if (onRecordPatched) return onRecordPatched(msg.message_id, saved, {editedReply: reply, forceThreadOpen: reply});
      return reloadCard({forceThreadOpen: reply});
    };
  }

  if (msg.author_staff_id === hc.actor) {
    const editBtn = el("button", null, "text-button", icon("edit"), el("span", "編集"), {
      type: "button",
      onclick: () => {
        if (!canChangeCollabCard(card)) return;
        const editForm = el("form", null, "collab-edit-form");
        const tIn = el("input", null, "", {type: "text", maxlength: "120", value: msg.title || "", placeholder: "件名（任意）"});
        const bIn = el("textarea", null, "", {rows: "3", maxlength: "2000", required: true, value: msg.body});
        const saveBtn = el("button", null, "button button-primary", el("span", "保存"), {type: "submit"});
        const cancelBtn = el("button", "キャンセル", "button", {
          type: "button",
          onclick: () => cancelCollabEdit(editForm, () => bodyBox.replaceChildren(renderRichMessageBody(msg.body))),
        });
        editForm.append(tIn, attachMentionAutocomplete(bIn), el("div", null, "card-actions", saveBtn, cancelBtn));
        bindEdit(msg, editForm, saveBtn, bodyBox, bIn, () => ({title: tIn.value.trim(), body: bIn.value.trim()}));
        bodyBox.replaceChildren(editForm);
        bIn.focus();
      },
    });
    extras.append(editBtn);
  }

  if (msg.author_staff_id === hc.actor || hc.staffAdmin) {
    const archiveBtn = el("button", "アーカイブ", "text-button", {
      type: "button",
      onclick: async () => {
        if (!canChangeCollabCard(card)) return;
        setButtonBusy(archiveBtn, true);
        card.inert = true;
        try {
          await hcPost("message.archive", {message_id: msg.message_id, version: msg.version}, {quiet: true});
          animateRemoveNode(card, () => onArchived?.(msg.message_id));
        } catch (err) {
          status.textContent = err.message || "アーカイブできませんでした";
          card.inert = false;
          setButtonBusy(archiveBtn, false);
        }
      },
    });
    extras.append(archiveBtn);
  }

  // The newest reply is read first, beside the field that adds the next one.
  for (const rep of [...replies].reverse()) {
    const repTime = el("span", `${notifTime(rep.created_at)}${rep.edited_at ? "（編集済み）" : ""}`, "hc-quiet");
    if (rep.created_at) repTime.title = postTime(rep.created_at);
    const repBodyWrap = el("div", null, "collab-reply-body-wrap", renderRichMessageBody(rep.body, {compact: true}));
    const repActions = el("div", null, "collab-reply-actions");
    repActions.append(el("button", "引用", "text-button", {
      type: "button",
      onclick: () => insertQuoteReply(staffName(rep.author_staff_id, rep.author_name), rep.body),
    }));
    if (rep.author_staff_id === hc.actor) {
      repActions.append(el("button", "編集", "text-button", {
        type: "button",
        onclick: () => {
          if (!canChangeCollabCard(card)) return;
          const rf = el("form", null, "collab-edit-form");
          const rb = el("textarea", null, "", {rows: "2", maxlength: "2000", required: true, value: rep.body});
          const rs = el("button", null, "button button-primary", el("span", "保存"), {type: "submit"});
          const rc = el("button", "キャンセル", "button", {
            type: "button",
            onclick: () => cancelCollabEdit(rf, () => repBodyWrap.replaceChildren(renderRichMessageBody(rep.body, {compact: true}))),
          });
          rf.append(attachMentionAutocomplete(rb, participants), el("div", null, "card-actions", rs, rc));
          bindEdit(rep, rf, rs, repBodyWrap, rb, () => ({body: rb.value.trim()}));
          repBodyWrap.replaceChildren(rf);
          rb.focus();
        },
      }));
    }
    const repBox = el("div", null, "collab-reply-item",
      el("div", null, "collab-reply-meta",
        el("div", null, "collab-reply-author",
          buildStaffAvatar(rep.author_staff_id, rep.author_name, {small: true}),
          el("strong", staffName(rep.author_staff_id, rep.author_name)),
          repTime,
        ),
        repActions,
      ),
      repBodyWrap,
      buildReactionBar(rep, () => reloadCard({forceThreadOpen: true})),
    );
    repBox.dataset.replyId = String(rep.message_id);
    replyList.append(repBox);
  }

  const replySubmit = el("button", null, "button", el("span", "返信を送信"), {type: "submit"});
  const replyResend = el("button", "同じ内容で再送", "button", {type: "button", hidden: true});
  replyForm.append(attachMentionAutocomplete(replyInput, participants), mentionQuickBar(replyInput, participants),
    el("div", null, "card-actions", replySubmit, replyResend));
  bindCollabReply({form: replyForm, input: replyInput, submit: replySubmit, retry: replyResend,
    kind: "message", parent: msg, onSaved: text => reloadCard({forceThreadOpen: true, sentReplyText: text})});
  thread.append(replyForm, replyList);

  card.append(...[head, bodyBox, mentionRow, linkedTasksRow, reactionBar, ackSummary, actionRow, extras, status, thread].filter(Boolean));
  return card;
}


// ---------- Tab 3: Task Assignment ----------

function buildChecklistSection(task, statusLine, onRecordPatched) {
  const items = task.checklist || [];
  const box = el("div", null, "collab-checklist");
  const actor = hc.actor;
  let currentTask = task;
  let queue = Promise.resolve();
  let pendingCount = 0;
  let changed = false, sentStepText = null;
  // A clear rejection proves the write never happened, so only the toggles queued before it
  // are cancelled (their epoch no longer matches) and later ones may run. An uncertain or
  // conflicted outcome leaves the version unknowable locally: the section stays blocked until
  // the drain re-fetches the record, and the card is never rebuilt from a pre-unknown one.
  let failEpoch = 0;
  let blocked = false;
  let interactiveLocked = false;
  const idleWaiters = [];
  const inputs = [];
  const saved = record => {
    // The version and checklist are one snapshot. Never apply a fresh version to old steps.
    if (record?.task_id !== currentTask.task_id || !Number.isSafeInteger(record.version) ||
        record.version <= currentTask.version || !Array.isArray(record.checklist) || record.checklist_total === null) {
      throw Object.assign(new Error("手順の保存結果を確認できません。"), {code: "outcome_unknown"});
    }
    currentTask = record;
    changed = true;
    if (counterEl) counterEl.textContent = `手順 ${record.checklist_done}/${record.checklist_total} 完了`;
  };
  const drain = () => {
    const waiters = idleWaiters.splice(0);
    if (blocked || changed) onRecordPatched(blocked ? null : currentTask, {savedChecklist: !blocked, sentStepText});
    changed = false;
    sentStepText = null;
    for (const wake of waiters) wake();
  };
  // Add and toggle both use optimistic versions. Register before the first await so
  // neither the edit form nor a completion can get ahead of a pending addition.
  const enqueue = write => {
    pendingCount++;
    queue = queue.then(async () => {
      try {
        if (hc.actor === actor && !closingSession) await write();
      } finally {
        if (--pendingCount === 0) drain();
      }
    });
    return queue;
  };
  const ctl = {
    pending: () => pendingCount > 0,
    blocked: () => blocked,
    record: () => currentTask,
    unchecked: () => (currentTask.checklist || []).filter(i => !i.done),
    whenIdle: () => (pendingCount === 0 ? Promise.resolve() : new Promise(wake => idleWaiters.push(wake))),
    setEnabled: on => {
      interactiveLocked = !on;
      for (const input of inputs) input.disabled = !on;
    },
  };
  const counterEl = items.length
    ? el("span", `手順 ${task.checklist_done}/${task.checklist_total} 完了`, "hc-quiet")
    : null;
  if (items.length) {
    box.append(el("div", null, "collab-checklist-head", counterEl));
    for (const entry of items) {
      const cb = el("input", null, "", {type: "checkbox", checked: Boolean(entry.done)});
      inputs.push(cb);
      const row = el("label", null, `collab-check-item${entry.done ? " is-done" : ""}`, cb, el("span", entry.text));
      cb.onchange = () => {
        if (interactiveLocked) {
          cb.checked = !cb.checked;
          return;
        }
        const nextDone = cb.checked;
        cb.disabled = true;
        row.classList.toggle("is-done", nextDone);
        const epoch = failEpoch;
        return enqueue(async () => {
          if (blocked || epoch !== failEpoch) {
            cb.checked = !nextDone;
            row.classList.toggle("is-done", cb.checked);
            cb.disabled = interactiveLocked || blocked;
            return;
          }
          try {
            const res = await hcPost("task.toggle-check", {
              task_id: task.task_id, item_id: entry.id, done: nextDone, version: currentTask.version,
            }, {quiet: true});
            saved(res?.record);
            cb.disabled = interactiveLocked;
          } catch (err) {
            statusLine.textContent = err.message || "チェックを更新できませんでした";
            cb.checked = !nextDone;
            row.classList.toggle("is-done", cb.checked);
            if (err.code === "outcome_unknown" || err.code === "version_conflict") {
              blocked = true;
            } else {
              failEpoch++;
              cb.disabled = interactiveLocked;
            }
          }
        });
      };
      box.append(row);
    }
  }
  if (task.checklist_total !== null && (task.status === "open" || task.status === "in_progress") && items.length < 30) {
    const addForm = el("form", null, "collab-check-add");
    const addInput = el("input", null, "", {type: "text", maxlength: "160", placeholder: "＋ 手順項目を追加…", "aria-label": "手順項目を追加"});
    const addBtn = el("button", null, "text-button", el("span", "追加"), {type: "submit"});
    inputs.push(addInput, addBtn);
    addForm.append(addInput, addBtn);
    const resetAdd = guardForm(addForm, "手順の追加");
    bindEditorDraft(addForm, ["taskStepNew", task.task_id, task.version, ...collabDraftTarget(task)]);
    addForm.onsubmit = ev => {
      ev.preventDefault();
      if (addBtn.disabled || interactiveLocked) return;
      const text = addInput.value.trim();
      if (!text) return;
      setButtonBusy(addBtn, true);
      return enqueue(async () => {
        try {
          if (blocked) throw new Error("チェックの保存結果を確認できません。最新の状態に更新されてから追加してください。");
          const checklist = (currentTask.checklist || []).map(i => ({id: i.id, text: i.text, done: Boolean(i.done)}));
          checklist.push({text, done: false});
          const res = await updateCollabTask(currentTask, {checklist});
          saved(res?.record);
          sentStepText = text;
          if (addInput.value.trim() === text) {
            addInput.value = "";
            resetAdd();
          }
        } catch (err) {
          statusLine.textContent = err.message || "項目を追加できませんでした";
          if (err.code === "outcome_unknown" || err.code === "version_conflict") blocked = true;
          setButtonBusy(addBtn, false);
          if (blocked) addBtn.disabled = true;
        }
      });
    };
    box.append(addForm);
  }
  return {node: box, ctl};
}

function taskMatchesActiveFilters(task) {
  if (collabState.taskStatus === "active" && task.status !== "open" && task.status !== "in_progress") return false;
  if (collabState.taskStatus === "open" && task.status !== "open") return false;
  if (collabState.taskStatus === "in_progress" && task.status !== "in_progress") return false;
  if (collabState.taskStatus === "done" && task.status !== "done") return false;
  if (collabState.taskStatus === "cancelled" && task.status !== "cancelled") return false;
  if (collabState.taskView === "mine" && task.assignee_staff_id !== hc.actor) return false;
  if (collabState.taskView === "created" && task.created_by !== hc.actor) return false;
  if (collabState.taskView === "unassigned" && task.assignee_staff_id != null) return false;
  if (collabState.taskView === "overdue" && !task.overdue) return false;
  if (collabState.taskView === "due_today" && !task.due_today) return false;
  if (collabState.taskAssignee === "unassigned" && task.assignee_staff_id != null) return false;
  if (collabState.taskAssignee && collabState.taskAssignee !== "unassigned"
      && String(task.assignee_staff_id) !== String(collabState.taskAssignee)) return false;
  if (collabState.taskPriority && task.priority !== collabState.taskPriority) return false;
  if (collabState.taskDueBucket === "overdue" && !task.overdue) return false;
  if (collabState.taskDueBucket === "today" && !task.due_today) return false;
  if (collabState.taskDueBucket === "none" && task.due_date) return false;
  if (collabState.taskDueBucket === "this_week") {
    const today = siteToday();
    const weekEnd = shiftDay(today, 6);
    if (!task.due_date || task.due_date < today || task.due_date > weekEnd
        || (task.status !== "open" && task.status !== "in_progress")) return false;
  }
  if (collabState.taskScopeOnly && hc.scope && hc.scope !== "all") {
    const allowed = task.patient_id ? scopeAllowsPatient(task.patient_id)
      : task.project_id ? scopeAllowsProject(task.project_id) : false;
    if (!allowed) return false;
  }
  if (collabState.taskBookmarkedOnly && !task.bookmarked) return false;
  if (collabState.taskQuery && !collabSearchMatches(collabState.taskQuery, [
    task.title, task.detail, task.patient_name, task.assignee_name, ...(task.checklist || []).map(item => item.text),
  ])) return false;
  return true;
}

function confirmIncompleteTaskComplete(task, initialNote = "", uncheckedCount = null) {
  const unchecked = uncheckedCount ?? (task.checklist || []).filter(i => !i.done).length;
  const dialogNote = el("textarea", null, "", {
    rows: "3", maxLength: 500, value: initialNote,
    placeholder: "申し送りや対応結果があれば入力（任意）",
    "aria-label": "完了メモ（任意）",
  });
  return reviewAction({
    title: "未完了の手順が残っています",
    fields: [["タスク", task.title], ["未完了の手順", `${unchecked}件`]],
    description: "未完了の手順が残ったまま完了にしますか？必要があれば完了メモを記入できます。",
    controls: [reviewField("完了メモ（任意）", dialogNote)],
    accept: "完了にする",
    collect: () => ({note: dialogNote.value.trim()}),
  });
}

function buildTaskEditForm(task, statusLine, onSaved, onCancel) {
  const editForm = el("form", null, "collab-edit-form", {autocomplete: "off", "aria-label": "タスクを編集"});
  const titleIn = el("input", null, "", {
    type: "text", name: "title", maxLength: 160, required: true, value: task.title || "",
    placeholder: "タスク名（必須）", "aria-label": "タスク名",
  });
  const detailIn = el("textarea", null, "", {
    name: "detail", rows: "3", maxLength: 2000, value: task.detail || "",
    placeholder: "詳細・背景（@で職員にメンション）", "aria-label": "詳細",
  });
  const prioIn = el("select", null, "", {name: "priority", "aria-label": "優先度"},
    ...Object.entries(TASK_PRIORITIES).map(([k, v]) => new Option(v, k)));
  prioIn.value = task.priority || "normal";
  const dueDateIn = el("input", null, "", {type: "date", name: "due_date", value: task.due_date || "", "aria-label": "期限日"});
  const dueTimeIn = el("input", null, "", {type: "time", name: "due_time", value: task.due_time || "", "aria-label": "期限時刻"});

  const itemsState = (task.checklist || []).map(i => ({id: i.id, text: i.text, done: Boolean(i.done)}));
  const checkListBox = el("div", null, "collab-edit-checklist", {role: "group", "aria-label": "チェックリスト項目の編集", "data-no-draft": "true"});
  const checkRevision = el("input", null, "", {type: "hidden", name: "checklist_rev", value: "0"});
  let revCounter = 0;
  let resetEdit = null;
  const markChecklistChanged = (index = null, added = false) => {
    checkRevision.value = String(++revCounter);
    if (index !== null) {
      renderChecklistEditor();
      const rows = checkListBox.querySelectorAll(".collab-edit-check-row");
      const row = rows[Math.min(index, rows.length - 1)];
      if (row) (added ? row.querySelector("input") : row).focus();
      else checkListBox.querySelector("button")?.focus();
    }
    resetEdit?.compare();
  };
  const renderChecklistEditor = () => {
    checkListBox.replaceChildren();
    itemsState.forEach((entry, idx) => {
      const textIn = el("input", null, "", {
        type: "text", maxLength: 160, value: entry.text, "aria-label": `手順 ${idx + 1}`,
      });
      textIn.addEventListener("input", () => {
        entry.text = textIn.value;
        markChecklistChanged();
      });
      const upBtn = el("button", "↑", "text-button", {
        type: "button", disabled: idx === 0, "aria-label": `手順 ${idx + 1} を上へ移動`,
        onclick: () => {
          if (idx <= 0) return;
          [itemsState[idx - 1], itemsState[idx]] = [itemsState[idx], itemsState[idx - 1]];
          markChecklistChanged(idx - 1);
        },
      });
      const downBtn = el("button", "↓", "text-button", {
        type: "button", disabled: idx === itemsState.length - 1, "aria-label": `手順 ${idx + 1} を下へ移動`,
        onclick: () => {
          if (idx >= itemsState.length - 1) return;
          [itemsState[idx], itemsState[idx + 1]] = [itemsState[idx + 1], itemsState[idx]];
          markChecklistChanged(idx + 1);
        },
      });
      const delBtn = el("button", "削除", "text-button", {
        type: "button", "aria-label": `手順 ${idx + 1} を削除`,
        onclick: () => {
          itemsState.splice(idx, 1);
          markChecklistChanged(idx);
        },
      });
      checkListBox.append(el("div", null, "collab-edit-check-row",
        {role: "group", tabIndex: -1, "aria-label": `手順 ${idx + 1} / ${itemsState.length}`},
        textIn, upBtn, downBtn, delBtn));
    });
    if (itemsState.length < 30) {
      const addItemBtn = el("button", "＋ 手順を追加", "text-button", {
        type: "button",
        onclick: () => {
          if (itemsState.length >= 30) return;
          itemsState.push({text: "", done: false});
          markChecklistChanged(itemsState.length - 1, true);
        },
      });
      checkListBox.append(addItemBtn);
    }
  };
  const stepsReadable = task.checklist_total !== null;
  if (stepsReadable) renderChecklistEditor();
  else checkListBox.append(el("span", "手順を読み込めないため、手順以外の項目だけを保存します。", "hc-caution"));

  const errNote = el("p", "", "state-note", {role: "alert"});
  const saveBtn = el("button", null, "button button-primary", el("span", "保存"), {type: "submit"});
  const cancelBtn = el("button", "キャンセル", "button", {
    type: "button",
    onclick: () => cancelCollabEdit(editForm, onCancel),
  });
  editForm.append(
    checkRevision,
    reviewField("タスク名（必須）", titleIn),
    el("div", null, "collab-due-row",
      reviewField("優先度", prioIn),
      reviewField("期限日", dueDateIn),
      reviewField("期限時刻", dueTimeIn)),
    reviewField("詳細", attachMentionAutocomplete(detailIn)),
    el("div", null, "review-reason", el("span", "チェックリスト"), checkListBox),
    errNote,
    el("div", null, "card-actions", saveBtn, cancelBtn),
  );
  resetEdit = guardForm(editForm, "タスクの編集");
  const audience = collabDraftAudience();
  audience.bind(editForm, ["taskEdit", task.task_id, task.version, ...collabDraftTarget(task)]);
  bindCtrlEnterSubmit(detailIn, editForm);

  editForm.onsubmit = async ev => {
    ev.preventDefault();
    if (saveBtn.disabled) return;
    const nextTitle = titleIn.value.trim();
    if (!nextTitle) {errNote.textContent = "タスク名を入力してください。"; titleIn.focus(); return;}
    if (dueTimeIn.value && !dueDateIn.value) {
      errNote.textContent = "時刻を指定する場合は期限日も入力してください。"; dueDateIn.focus(); return;
    }
    const cleanedChecklist = itemsState
      .map(i => (i.id ? {id: i.id, text: String(i.text || "").trim(), done: Boolean(i.done)}
        : {text: String(i.text || "").trim(), done: Boolean(i.done)}))
      .filter(i => i.text);
    if (cleanedChecklist.length > 30 || cleanedChecklist.some(i => i.text.length > 160)) {
      errNote.textContent = "チェックリストは30項目、各160文字までです。"; return;
    }
    errNote.textContent = "";
    const unlock = lockCollabEdit(editForm, saveBtn);
    try {
      let stamp;
      if (editForm.dataset.draftBound) {
        const check = audience.checkTarget(() => editForm.isConnected, "保存");
        stamp = await audience.stamp();
        const problem = check(stamp);
        if (problem) throw new Error(problem);
      }
      const res = await updateCollabTask(task, {
        title: nextTitle,
        detail: detailIn.value.trim(),
        priority: prioIn.value,
        due_date: dueDateIn.value || null,
        due_time: dueTimeIn.value || "",
        ...(stepsReadable ? {checklist: cleanedChecklist} : {}),
      }, undefined, stamp);
      resetEdit();
      collabChanged();
      await onSaved(res?.record || null);
    } catch (err) {
      errNote.textContent = err.message || "保存できませんでした。";
      statusLine.textContent = err.message || "保存できませんでした。";
      offerMentionDirectory(err, editForm, detailIn);
      unlock();
      if (err.code === "outcome_unknown") saveBtn.disabled = true;
    }
  };
  return {editForm, titleIn};
}

function buildTaskCard(task, handlers) {
  const {
    staffName,
    onRecordPatched = null,
    onReloadAll = null,
    preserveCommentsOpen = null,
    preserveCommentDraft = "",
  } = handlers;
  const patchCard = (record, opts = {}) => (onRecordPatched ? onRecordPatched(task.task_id, record, opts) : onReloadAll?.());

  const focused = collabState.focusId && collabState.focusId === task.task_id;
  const cardTone = task.overdue ? " card-warn"
    : task.status === "done" ? " card-done"
      : task.status === "cancelled" ? " card-cancelled"
        : task.status === "in_progress" ? " card-planned" : "";
  const card = el("article", null, `card collab-task-card${cardTone}${focused ? " is-focused" : ""}`);
  card.dataset.taskId = String(task.task_id);

  const statusTone = task.status === "done" ? "done" : task.status === "cancelled" ? "cancelled" : task.status === "in_progress" ? "planned" : "muted";
  const prioTone = task.priority === "urgent" || task.priority === "high" ? "warn" : "muted";
  const chips = el("div", null, "chips",
    chip(TASK_STATUSES[task.status] || task.status, statusTone),
    chip(`優先度: ${TASK_PRIORITIES[task.priority] || task.priority}`, prioTone),
    task.overdue ? chip("期限超過", "warn") : task.due_today ? chip("本日締切", "info") : null,
    task.due_date ? chip(`期限 ${dayLabel(task.due_date)}${task.due_time ? " " + task.due_time : ""}`, task.overdue ? "warn" : "muted") : null,
    task.visit ? chip(taskVisitLabel(task.visit), task.visit.status === "cancelled" ? "warn" : "muted") : null,
    task.checklist_total > 0 ? chip(`手順 ${task.checklist_done}/${task.checklist_total}`, task.checklist_done === task.checklist_total ? "done" : "info") : null,
    task.bookmarked ? chip("しおり", "info") : null,
    task.source_message_id ? el("button", `元の連絡: ${task.source_message_label || `#${task.source_message_id}`}`, "chip chip-muted", {
      type: "button",
      onclick: () => setScreen("collab", {section: "messages", id: task.source_message_id}),
    }) : null,
  );
  const metaText = `担当: ${staffName(task.assignee_staff_id, task.assignee_name) || "未割当"} / 依頼: ${staffName(task.created_by, task.creator_name)}`;
  const head = el("div", null, "card-head",
    el("div", null, "collab-card-title-wrap", chips, el("h3", task.title)),
    el("div", null, "collab-author-meta",
      task.assignee_staff_id ? buildStaffAvatar(task.assignee_staff_id, task.assignee_name, {small: true}) : null,
      el("span", metaText, "hc-quiet"),
    ),
  );
  const detailNode = task.detail ? renderRichMessageBody(task.detail) : null;
  const editSlot = el("div", null, "collab-task-edit-slot");
  const doneNote = task.status === "done" && task.completed_at
    ? el("p", `完了: ${staffName(task.completed_by, task.completed_by_name) || ""}（${postTime(task.completed_at)}）${task.completion_note ? ` — ${task.completion_note}` : ""}`, "hc-quiet")
    : null;

  const actions = el("div", null, "card-actions");
  const statusLine = el("span", "", "hc-quiet", {role: "status"});
  const checklist = buildChecklistSection(task, statusLine, patchCard);
  const stepsReadable = task.checklist_total !== null;
  if (!stepsReadable) {
    const problem = readProblem("手順を読み込めませんでした。手順を確認できるまで、手順の変更とタスクの完了はできません。", null,
      () => patchCard(null, {retrySteps: problem}));
    checklist.node.append(problem);
  }

  const applyUpdate = async (patch, label, btn = null) => {
    if (!canChangeCollabCard(card)) return false;
    if (btn) setButtonBusy(btn, true);
    statusLine.textContent = "更新しています…";
    try {
      const actor = hc.actor;
      const res = await updateCollabTask(checklist.ctl.record(), patch);
      if (actor !== hc.actor) return true;
      collabChanged();
      await patchCard(res?.record || null, {refreshCounts: true});
      return true;
    } catch (err) {
      if (btn) {
        setButtonBusy(btn, false);
        if (err.code === "outcome_unknown") btn.disabled = true;
      }
      statusLine.textContent = err.message || `${label}できませんでした`;
      return err;
    }
  };

  const completionNoteInput = stepsReadable && (task.status === "open" || task.status === "in_progress")
    ? el("input", null, "collab-completion-note", {
      type: "text", maxLength: 500, placeholder: "完了メモ（任意）", "aria-label": "完了メモ（任意）",
    })
    : null;

  const completeWithPrompt = async (extraPatch, btn) => {
    if (!canChangeCollabCard(card)) return;
    // The completion check must reflect the checklist as actually saved: queued toggles change
    // the answer, and an uncertain one makes it unknowable until the record is re-fetched.
    if (checklist.ctl.pending()) {
      statusLine.textContent = "手順の保存を確認しています…";
      if (btn) btn.disabled = true;
      await checklist.ctl.whenIdle();
      statusLine.textContent = "";
      if (!card.isConnected) return;
      if (btn) btn.disabled = false;
    }
    if (checklist.ctl.blocked()) {
      statusLine.textContent = "手順の保存結果を確認できません。最新の状態に更新されてから完了にしてください。";
      return;
    }
    const initialNote = completionNoteInput?.value.trim() || "";
    const unchecked = checklist.ctl.unchecked();
    if (!unchecked.length) {
      const patch = {...extraPatch, status: "done"};
      if (initialNote) patch.completion_note = initialNote;
      return applyUpdate(patch, "完了", btn);
    }
    return confirmIncompleteTaskComplete(task, initialNote, unchecked.length).then(res => {
      if (!res) return;
      const patch = {...extraPatch, status: "done"};
      if (res.note) patch.completion_note = res.note;
      return applyUpdate(patch, "完了", btn);
    });
  };

  if (task.status === "open") {
    const startBtn = el("button", null, "button", el("span", "着手する"), {
      type: "button", onclick: () => applyUpdate({status: "in_progress", assignee_staff_id: task.assignee_staff_id || hc.actor}, "着手", startBtn),
    });
    const doneBtn = el("button", null, "button button-primary", el("span", "完了にする"), {
      type: "button", onclick: () => completeWithPrompt({assignee_staff_id: task.assignee_staff_id || hc.actor}, doneBtn),
    });
    actions.append(startBtn);
    if (stepsReadable) actions.append(doneBtn, completionNoteInput);
  } else if (task.status === "in_progress") {
    const doneBtn = el("button", null, "button button-primary", el("span", "完了にする"), {
      type: "button", onclick: () => completeWithPrompt({}, doneBtn),
    });
    const reopenBtn = el("button", null, "text-button", el("span", "未着手へ戻す"), {
      type: "button", onclick: () => applyUpdate({status: "open"}, "戻す", reopenBtn),
    });
    if (stepsReadable) actions.append(doneBtn, completionNoteInput);
    actions.append(reopenBtn);
  } else {
    const restartBtn = el("button", null, "button", el("span", "再開する"), {
      type: "button", onclick: () => applyUpdate({status: "open"}, "再開", restartBtn),
    });
    actions.append(restartBtn);
  }
  const editBtn = el("button", null, "text-button", icon("edit"), el("span", "編集"), {
    type: "button",
    onclick: async () => {
      const existing = editSlot.querySelector(".collab-edit-form");
      if (existing) {existing.querySelector('input[name="title"]')?.focus(); return;}
      // The edit form saves the whole checklist, so it must not race the toggles: opening
      // waits for their saves, and they stay locked until the edit is saved or cancelled.
      if (checklist.ctl.pending()) {
        statusLine.textContent = "手順の保存を確認しています…";
        await checklist.ctl.whenIdle();
        statusLine.textContent = "";
        if (!card.isConnected) return;
      }
      if (checklist.ctl.blocked()) {
        statusLine.textContent = "手順の保存結果を確認できません。最新の状態に更新されてから編集してください。";
        return;
      }
      checklist.ctl.setEnabled(false);
      const {editForm, titleIn} = buildTaskEditForm(
        checklist.ctl.record(),
        statusLine,
        async record => {
          editSlot.replaceChildren();
          await patchCard(record, {refreshCounts: true});
        },
        () => {
          editSlot.replaceChildren();
          checklist.ctl.setEnabled(true);
        },
      );
      editSlot.replaceChildren(editForm);
      titleIn.focus();
    },
  });
  actions.append(editBtn);

  if (task.assignee_staff_id !== hc.actor && (task.status === "open" || task.status === "in_progress")) {
    const claimBtn = el("button", null, "text-button", el("span", "自分が引き受ける"), {
      type: "button", onclick: () => applyUpdate({assignee_staff_id: hc.actor}, "引き受け", claimBtn),
    });
    actions.append(claimBtn);
  }
  if (task.status === "open" || task.status === "in_progress") {
    const reassign = el("select", null, "collab-reassign", new Option("担当変更…", ""), new Option("未割当にする", "none"));
    for (const s of activeStaffOptions()) {
      if (s.staff_id === task.assignee_staff_id) continue;
      reassign.append(new Option(`${staffName(s.staff_id, s.name)} へ変更`, String(s.staff_id)));
    }
    reassign.setAttribute("aria-label", "担当者を変更");
    reassign.onchange = async () => {
      if (!reassign.value || reassign.disabled) return;
      const nextStaff = reassign.value === "none" ? null : Number(reassign.value);
      reassign.disabled = true;
      const outcome = await applyUpdate({assignee_staff_id: nextStaff}, "担当変更");
      if (outcome !== true) {
        if (outcome?.code !== "outcome_unknown") {
          reassign.value = "";
          reassign.disabled = false;
        }
      }
    };
    actions.append(reassign);
    const cancelTaskBtn = el("button", null, "text-button", el("span", "取消"), {
      type: "button", onclick: () => applyUpdate({status: "cancelled"}, "取消", cancelTaskBtn),
    });
    actions.append(cancelTaskBtn);
  }
  const bmBtn = el("button", null, "text-button", icon("bookmark"), el("span", task.bookmarked ? "しおり解除" : "しおり"), {
    type: "button",
    "aria-pressed": String(Boolean(task.bookmarked)),
    onclick: async () => {
      if (!canChangeCollabCard(card)) return;
      setButtonBusy(bmBtn, true);
      try {
        await toggleItemBookmark("task", task.task_id);
        await patchCard(null);
      } catch {
        setButtonBusy(bmBtn, false);
      }
    },
  });
  actions.append(bmBtn);

  // Comments
  const comments = task.comments || [];
  const defaultCommentsOpen = Boolean(focused || (comments.length > 0 && comments.length <= 3));
  const commentBox = el("details", null, "collab-thread", {
    open: preserveCommentsOpen != null ? Boolean(preserveCommentsOpen) : defaultCommentsOpen,
  });
  commentBox.append(el("summary", comments.length ? `経過メモ・コメント ${comments.length}件` : "経過メモを書く"));
  const commentList = el("div", null, "collab-reply-list");
  for (const c of [...comments].reverse()) {
    const cTime = el("span", notifTime(c.created_at), "hc-quiet");
    if (c.created_at) cTime.title = postTime(c.created_at);
    const entry = el("div", null, "collab-reply-item",
      el("div", null, "collab-reply-meta",
        el("div", null, "collab-reply-author",
          buildStaffAvatar(c.author_staff_id, c.author_name, {small: true}),
          el("strong", staffName(c.author_staff_id, c.author_name)),
          cTime,
        ),
      ),
      renderRichMessageBody(c.body, {compact: true}),
    );
    entry.dataset.replyId = String(c.comment_id);
    commentList.append(entry);
  }
  const commentForm = el("form", null, "collab-reply-form");
  const commentInput = el("textarea", null, "", {rows: "2", maxlength: "1000", required: true, placeholder: "進捗や申し送りメモを追記（@で候補表示、Ctrl/Cmd+Enterで送信）"});
  if (preserveCommentDraft) commentInput.value = preserveCommentDraft;
  const commentBtn = el("button", null, "button", el("span", "メモを追加"), {type: "submit"});
  const commentResend = el("button", "同じ内容で再送", "button", {type: "button", hidden: true});
  commentForm.append(attachMentionAutocomplete(commentInput), mentionQuickBar(commentInput),
    el("div", null, "card-actions", commentBtn, commentResend));
  bindCollabReply({form: commentForm, input: commentInput, submit: commentBtn, retry: commentResend,
    kind: "task", parent: task,
    onSaved: text => patchCard(null, {forceCommentsOpen: true, sentCommentText: text})});
  commentBox.append(commentForm, commentList);

  card.append(...[head, detailNode, editSlot, checklist.node, doneNote, actions, statusLine, commentBox].filter(Boolean));
  return card;
}


// Patient and shift summaries use the same list/actions as the full feeds.
function patientComposeAction(isTask, patient, onCreated) {
  // The server resolves a current personal room from this patient. A shared
  // facility room is never attached to a new private patient note implicitly.
  const {patient_id: patientId, name: patientName} = patient;
  const title = ledgerIdentity(patientName, patientId) + (isTask ? " にタスクを追加" : " について事業所内で連絡");
  return el("button", null, "button brief-create", {
    type: "button", title,
    onclick: () => {
      const preset = {patientId, patientName, onCreated};
      if (isTask) openQuickTaskDialog(preset);
      else openQuickMessageDialog({...preset, channel: "patient"});
    },
  }, icon(isTask ? "task" : "chat"), el("span", isTask ? "タスク追加" : "連絡する"));
}

function openBriefFeed(section, patient, id = null) {
  if (section === "tasks") resetTaskFilters("all");
  else resetMessageFilters();
  const patientFilter = patient ? {name: patient.name, patient_id: patient.patient_id} : null;
  return setScreen("collab", {section, id, patientFilter, focusTab: !id});
}

function acknowledgeCollab(messageId, notificationId) {
  const actor = hc.actor;
  return hcPost("message.ack", {message_id: messageId, note: "", notification_id: notificationId}, {quiet: true,
    verify: data => data?.record?.message_id === messageId && data.record.staff_id === actor
      && Number.isFinite(data.record.acked_at) && data.record.acked_at > 0});
}

function updateCollabTask(task, changes, notificationId, stamp) {
  const body = {task_id: task.task_id, values: {...changes, version: task.version}, notification_id: notificationId};
  if (stamp) body.draft_directory = stamp;
  return hcPost("task.update", body, {quiet: true,
    verify: data => data?.record?.task_id === task.task_id && data.record.version === task.version + 1
      && (!changes.status || data.record.status === changes.status)
      && (!Object.hasOwn(changes, "assignee_staff_id") || data.record.assignee_staff_id === changes.assignee_staff_id)});
}

function collabChanged() {
  notifState.pollEtag = "";
  broadcastNotifSync();
  return pollNotifications({force: true});
}

function briefRow(item, section, {patient, actor, staffName, refresh}) {
  const isTask = section === "tasks";
  const id = isTask ? item.task_id : item.message_id;
  const row = el("div", null, "brief-row", {role: "group", tabIndex: -1, "aria-labelledby": "brief-" + section + "-" + id});
  const live = () => row.isConnected && hc.actor === actor;
  const open = () => live() && openBriefFeed(section, patient, id);
  const body = el("button", null, "feed-row", {type: "button", onclick: open},
    feedRowContent(item, isTask, staffName), el("span", "を開く", "sr-only"));
  const subject = body.querySelector(".feed-subject");
  subject.id = "brief-" + section + "-" + id;
  row.append(body);
  const status = el("div", null, "brief-status", {role: "status"});
  const pending = isTask ? item.checklist_total === 0 && Number.isSafeInteger(item.version)
    : item.acked_by_me === false && item.author_staff_id && item.author_staff_id !== actor;
  if (pending) {
    const label = isTask ? "完了" : "確認";
    const title = isTask ? "完了にする" : "確認済みにする";
    const action = el("button", null, "button brief-action", {type: "button", title,
      "aria-label": title + "　" + subject.textContent}, icon("check"), el("span", label));
    action.onclick = async () => {
      if (!live() || action.disabled) return;
      if (document.activeElement === action || document.activeElement === document.body) row.focus({preventScroll: true});
      setButtonBusy(action, true);
      status.replaceChildren();
      try {
        if (isTask) await updateCollabTask(item, {status: "done"});
        else await acknowledgeCollab(id);
      } catch (err) {
        if (!live()) return;
        setButtonBusy(action, false);
        action.disabled = ["outcome_unknown", "version_conflict", "not_found"].includes(err.code);
        const retry = el("button", "再読み込み", "text-button", {type: "button", onclick: () => refresh()});
        status.replaceChildren(el("span", err.message || "記録できませんでした。"), retry);
        if (document.activeElement === row) retry.focus();
        return;
      }
      if (hc.actor === actor) collabChanged();
      if (live()) refresh();
    };
    row.append(action, status);
  } else if (isTask || !item.acked_by_me) {
    body.classList.add("has-chevron");
    body.append(icon("chevron"));
  } else {
    row.append(el("span", null, "brief-confirmed", icon("check"), el("span", "確認済み")));
  }
  row.dataset.itemId = id;
  return row;
}

function briefSection(section, data, context) {
  const task = section === "tasks";
  const items = data[section];
  const total = data.counts?.[task ? "open_tasks" : "messages"];
  const count = total > items.length ? items.length + "/" + total :
    String(items.length) + (data["more_" + section] ? "+" : "");
  const title = task ? "未完了タスク" : "事業所内連絡";
  const head = el("div", null, "brief-head", el("h3", null, "", icon(task ? "task" : "chat"),
    el("span", title), el("span", String(count), "feed-count")));
  if (data.counts) {
    const c = data.counts;
    const badges = task ? [["期限超過", c.overdue_tasks], ["本日", c.due_today_tasks]]
      : [["未解決", c.unresolved_messages], ["未確認", c.unacked_messages]];
    for (const [label, n] of badges) if (n) head.append(chip(label + " " + n, "warn"));
  }
  head.append(el("button", null, "text-button", {
    type: "button", "aria-label": title + "をすべて開く",
    title: context.patient ? "この患者の" + title + "を表示" : "期間を絞らずに" + title + "を表示",
    onclick: () => openBriefFeed(section, context.patient),
  }, el("span", "すべて"), icon("chevron")));
  const body = el("section", null, "brief-section", head);
  body.dataset.section = section;
  if (!items.length) body.append(el("p", "該当なし", "hc-quiet"));
  for (const item of items) body.append(briefRow(item, section, context));
  return body;
}

// The notification poll can supersede the read started by a write. Capture the reader's
// current place at the swap, including a later choice of a different section.
function replaceBrief(root, ...nodes) {
  const active = document.activeElement;
  if (!root.contains(active)) return root.replaceChildren(...nodes);
  const key = active.closest(".brief-section")?.dataset.section;
  const choice = active.closest(".brief-choices") && active.dataset.key;
  const selector = key === "mcs" ? ".notif-item" : ".brief-row";
  const row = active.closest(selector);
  const rows = row ? [...row.parentNode.querySelectorAll(selector)] : [];
  const area = scroller(), top = postStart(area, row);
  root.replaceChildren(...nodes);
  const selected = key || root.querySelector(".brief-columns")?.dataset.selected;
  const section = selected && root.querySelector('[data-section="' + selected + '"]');
  const next = row && section && survivingListRow(rows, row, section.querySelectorAll(selector),
    item => item.dataset.itemId ?? item.dataset.notificationId);
  const target = (choice && root.querySelector('[data-key="' + choice + '"]')) ||
    next?.querySelector(key === "mcs" ? ".notif-open" : ".feed-row") ||
    (key && section?.querySelector(".text-button")) || section?.querySelector("h3") ||
    root.querySelector(".read-problem")?.querySelector("button") || root.querySelector("h3") || root;
  if (target.tagName.toLowerCase() !== "button") target.tabIndex = -1;
  target.focus({preventScroll: true});
  if (next && top != null) area.scrollTop += postStart(area, next) - top;
  else target.scrollIntoView?.({block: "nearest"});
}

// ---------- Shift handover ----------
function mountHandoverTab(container, screenSignal) {
  const actor = hc.actor;
  let selected = "messages";
  const hours = el("select", null, "brief-hours", {"aria-label": "シフト申し送りの期間"});
  for (const h of [12, 24, 48, 72]) hours.append(new Option("直近" + h + "時間", String(h)));
  hours.value = String(collabState.handoverHours);
  hours.onchange = () => {
    collabState.handoverHours = Number(hours.value);
    loadHandover();
  };
  const compose = el("button", null, "button button-primary", {
    type: "button", onclick: () => openQuickMessageDialog({channel: "general", defaultTitle: "シフト申し送り",
      onCreated: () => {selected = "messages"; loadHandover();}}),
  }, icon("chat"), el("span", "申し送りを書く"));
  const duty = el("span", null, "brief-duty");
  const toolbar = el("div", null, "brief-toolbar", hours,
    actionHelp("シフト申し送りの対象", "期間内の事業所内連絡とMCSの新着通知を表示します。ピン留め、重要・緊急、未解決の相談と未完了タスクは期間外も含みます。行を開くと詳細を確認できます。"),
    duty, compose);
  const content = el("div", null, "shift-board");
  container.replaceChildren(toolbar, content);

  async function loadHandover() {
    if (screenSignal?.aborted || !content.isConnected || actor !== hc.actor) return;
    const {signal, current} = collabListReads.begin(() => content.isConnected && hc.actor === actor);
    const duration = collabState.handoverHours;
    const keep = content.querySelector(".read-problem") ||
      content.dataset.hours === String(duration) && content.querySelector(".brief-section");
    const progress = keep ? buildRevalidateBar("シフト申し送りを更新しています…") : null;
    if (progress) content.prepend(progress);
    else {
      duty.textContent = "";
      content.replaceChildren(buildLoadingSkeleton(3, {label: "シフト申し送りを読み込んでいます…"}));
    }
    try {
      const data = await api("hc/handover", {actor, hours: duration}, {signal});
      if (!current()) return;
      const c = data.counts;
      if (data.hours !== duration || !Array.isArray(data.mcs_recent) || !c ||
          ![c.messages, c.open_tasks, c.mcs_recent].every(Number.isSafeInteger)) throw new Error();
      const context = {actor, staffName: collabStaffNames(), refresh: loadHandover};
      const people = data.duty_staff.map(s => context.staffName(s.staff_id, s.name));
      duty.textContent = people.length ? "当番　" + people.join("、") : "";
      const choose = el("div", null, "brief-choices", {role: "group", "aria-label": "シフト申し送りの種類"});
      const grid = el("div", null, "brief-columns");
      const switchSection = key => {
        selected = key;
        grid.dataset.selected = key;
        for (const button of choose.children) button.setAttribute("aria-pressed", String(button.dataset.key === key));
      };
      for (const [key, label, count] of [["messages", "連絡", c.messages], ["tasks", "タスク", c.open_tasks], ["mcs", "MCS", c.mcs_recent]]) {
        const button = el("button", null, "", {type: "button", onclick: () => switchSection(key)},
          el("span", label), el("span", String(count), "feed-count"));
        button.dataset.key = key;
        choose.append(button);
      }
      const mcs = el("section", null, "brief-section",
        el("div", null, "brief-head", el("h3", null, "", icon("bell"), el("span", "MCS新着通知"),
          el("span", String(c.mcs_recent), "feed-count")), c.mcs_unread ? chip("未読 " + c.mcs_unread, "info") : null));
      mcs.dataset.section = "mcs";
      if (!data.mcs_recent.length) mcs.append(el("p", "期間内の受信通知なし", "hc-quiet"));
      for (const item of data.mcs_recent) {
        mcs.append(buildNotificationCard(item, {compact: true, onChanged: () => loadHandover()}));
      }
      if (c.mcs_recent > data.mcs_recent.length) {
        mcs.append(el("button", "通知をすべて開く", "text-button", {type: "button",
          onclick: () => showCollab({section: "notifications", focusTab: true})}));
      }
      grid.append(briefSection("messages", data, context),
        el("div", null, "brief-side", briefSection("tasks", data, context), mcs));
      switchSection(selected);
      content.dataset.hours = duration;
      replaceBrief(content, choose, grid);
    } catch (err) {
      if (!current() || err?.name === "AbortError") return;
      duty.textContent = "";
      replaceBrief(content, readProblem("シフト申し送りを読み込めませんでした。", null, () => loadHandover()));
    } finally {
      progress?.remove();
    }
  }
  collabState.reloadList = () => loadHandover();
  loadHandover();
}

// ---------- Patient sheet and today ----------

function readPatientCollab(patient) {
  if (!notifEnabled() || !scopeAllowsPatient(patient)) return null;
  const actor = hc.actor;
  const result = patientApi("hc/patient-collab", {actor, patient});
  // A failed or superseded sheet may never mount the card that handles this rejection.
  result.catch(() => {});
  return {actor, result};
}

function patientCollabCard(patient, current, initialRead = null) {
  if (!hc.enabled || hc.readOnly || !patient?.patient_id) return null;
  const body = el("div", null, "sheet-collab-body");
  let loadSeq = 0;
  const load = async (keep = false) => {
    const seq = ++loadSeq;
    const actor = hc.actor;
    if (!notifEnabled()) {
      body.replaceChildren(operatorPrompt());
      return;
    }
    const active = () => seq === loadSeq && hc.actor === actor && current() && body.isConnected &&
      notifEnabled() && scopeAllowsPatient(patient.patient_id);
    if (!keep) body.replaceChildren(buildLoadingSkeleton(2, {compact: true, label: "連絡とタスクを読み込んでいます…"}));
    try {
      const read = seq === 1 && initialRead?.actor === actor ? initialRead : readPatientCollab(patient.patient_id);
      initialRead = null;
      if (!read) return;
      const data = await read.result;
      if (!active()) return;
      if (data.patient_id !== patient.patient_id ||
          ![data.messages, data.tasks].every(items => Array.isArray(items) && items.every(item => item.patient_id === patient.patient_id))) {
        throw new Error("患者を照合できませんでした。");
      }
      const context = {patient, actor, staffName: collabStaffNames(), refresh: () => load(true)};
      const sections = ["messages", "tasks"].filter(key => data[key].length);
      if (sections.length) replaceBrief(body, ...sections.map(key => briefSection(key, data, context)));
      else replaceBrief(body, el("p", "事業所内連絡・未完了タスクなし", "hc-quiet"));
    } catch (err) {
      if (active()) replaceBrief(body, readProblem("連絡とタスクを読み込めませんでした。", err, () => load(true)));
    }
  };
  const actions = [false, true].map(task => patientComposeAction(task, patient, () => load()));
  const widget = card("連絡・タスク", [body], {wide: true, actions});
  widget.classList.add("actor-restricted", "sheet-collab");
  widget.refreshActor = () => {
    for (const btn of actions) btn.hidden = !notifEnabled();
    load();
  };
  widget.refreshActor();
  return widget;
}

function resetTaskFilters(view = "mine") {
  collabState.taskView = view;
  collabState.taskStatus = "active";
  collabState.taskAssignee = "";
  collabState.taskPriority = "";
  collabState.taskDueBucket = "";
  collabState.taskSort = "default";
  collabState.taskScopeOnly = false;
  collabState.taskBookmarkedOnly = false;
  collabState.taskQuery = "";
}

function openTaskView(view) {
  resetTaskFilters(view);
  return setScreen("collab", {section: "tasks", focusTab: true});
}

function resetMessageFilters({unacked = false, unresolved = false} = {}) {
  collabState.msgChannel = "";
  collabState.msgMentionsOnly = false;
  collabState.msgUnackedOnly = unacked;
  collabState.msgUnresolvedOnly = unresolved;
  collabState.msgBookmarkedOnly = false;
  collabState.msgQuery = "";
}

function attachTodayCollabStrip(host, screenSignal, read = api) {
  if (!hc.enabled || hc.readOnly || !host) return;
  const slot = el("div", null, "today-collab-slot actor-restricted");
  host.prepend(slot);
  const reads = panelReads(screenSignal);
  const loadStrip = async () => {
    const actor = hc.actor;
    const {signal, current} = reads.begin(() => hc.actor === actor && slot.isConnected);
    slot.replaceChildren();
    slot.hidden = true;
    slot.syncUnread = null;
    if (!notifEnabled() || screenSignal?.aborted) return;
    const metric = (label, tone, onclick) => el("button", null, `today-metric today-${tone}`,
      {type: "button", onclick}, el("span", label), el("strong"));
    const unread = metric("未読通知", "info", () => {
      collabState.notifFilter = "unread";
      collabState.notifCategory = "";
      collabState.notifSeverity = "";
      collabState.notifQuery = "";
      setScreen("collab", {section: "notifications", focusTab: true});
    });
    const items = el("div", null, "today-metrics", unread);
    const more = el("button", "シフト申し送り", "text-button", icon("chevron"), {
      type: "button", onclick: () => setScreen("collab", {section: "handover", focusTab: true}),
    });
    const banner = el("section", null, "today-collab-banner", el("strong", "事業所内"), items, more);
    // The first notification poll and the board totals can arrive in either order.
    slot.syncUnread = () => {
      if (!current()) return;
      const n = notifState.actor === actor ? notifState.unreadTotal : 0;
      unread.hidden = !n;
      unread.querySelector("strong").textContent = `${n}件`;
      slot.hidden = unread.hidden && items.children.length === 1;
    };
    slot.append(banner);
    slot.syncUnread();
    try {
      const data = await read("hc/handover", {actor, overview: 1}, {signal});
      if (!current()) return;
      if (!data?.counts) throw new Error("missing_counts");
      const c = data.counts;
      const add = (label, count, tone, onclick) => {
        if (!count) return;
        const button = metric(label, tone, onclick);
        button.querySelector("strong").textContent = `${count}件`;
        items.append(button);
      };
      const messages = filters => {
        resetMessageFilters(filters);
        return setScreen("collab", {section: "messages", focusTab: true});
      };
      add("期限超過タスク", c.overdue_tasks, "warn", () => openTaskView("overdue"));
      add("本日締切タスク", c.due_today_tasks, "planned", () => openTaskView("due_today"));
      add("未完了タスク", c.open_tasks, "info", () => openTaskView("all"));
      add("未解決の相談", c.unresolved_messages, "warn", () => messages({unresolved: true}));
      add("未確認の連絡", c.unacked_messages, "info", () => messages({unacked: true}));
    } catch {
      if (!current()) return;
      items.append(el("span", "連絡とタスクの件数を取得できませんでした。", "state-note", {role: "status"}),
        el("button", "再試行", "text-button", {type: "button", onclick: loadStrip}));
    }
    slot.syncUnread();
  };
  slot.refreshActor = loadStrip;
  loadStrip();
}

hcScreens.register("collab", {
  label: "連絡・タスク",
  order: 30,
  show: options => showCollab(options),
  available: () => Boolean(hc.enabled && !hc.readOnly),
  listKind: "none",
});
hcNav.collabHash = params => {
  params.set("section", collabState.tab || "notifications");
  if (collabState.focusId != null) params.set("id", String(collabState.focusId));
};
hcNav.reloadCollab = () => showCollab({section: collabState.tab});
hcNav.patientComposeAction = (...args) => patientComposeAction(...args);
