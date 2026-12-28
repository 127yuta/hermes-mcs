"use strict";
// Real-time local tenant notification center: bell badge, ETag-304 polling with queued-force retry,
// cross-tab sync, snooze reminders, bookmarks, non-PHI browser notifications, accessible toast stack,
// skeleton/revalidation loading primitives, @mention autocomplete, and message templates.
const NOTIF_CATEGORIES = {
  mcs_urgent: {label: "緊急MCS", tone: "warn"},
  mcs_post: {label: "MCS新着", tone: "planned"},
  mention: {label: "メンション", tone: "warn"},
  message: {label: "事業所内の連絡", tone: "info"},
  task_assigned: {label: "タスク割当", tone: "planned"},
  task_overdue: {label: "期限超過", tone: "warn"},
  task_updated: {label: "タスク更新", tone: "muted"},
  task_completed: {label: "タスク完了", tone: "done"},
  system_alert: {label: "システム通知", tone: "warn"},
  system_notice: {label: "システムのお知らせ", tone: "info"},
};

const NOTIF_SEVERITIES = new Map([["urgent", "緊急"], ["important", "重要"], ["normal", "通常"], ["info", "情報"]]);
const NOTIF_SEVERITY_RANK = new Map([...NOTIF_SEVERITIES.keys()].map((key, index) => [key, index]));
const NOTIF_SORTS = new Map([["newest", "新しい順"], ["oldest", "古い順"], ["severity", "重要度順"]]);

function notificationBadge(item, meta) {
  const priority = ["urgent", "important"].includes(item.severity) && NOTIF_SEVERITIES.get(item.severity);
  const label = priority && !meta.label.startsWith(priority) ? priority + "・" + meta.label : meta.label;
  return chip(label, priority ? "warn" : meta.tone);
}

// Share option labels with the collapsed summary. Never copy a name or search term into it.
function notificationFilters(severity, sort, change) {
  const options = choices => Array.from(choices, ([value, text]) => new Option(text, value));
  const sevSelect = el("select", null, "", {"aria-label": "重要度で絞り込み"},
    new Option("全重要度", ""), ...options(NOTIF_SEVERITIES));
  const sortSelect = el("select", null, "", {"aria-label": "通知の並び替え"}, ...options(NOTIF_SORTS));
  sevSelect.value = severity;
  sortSelect.value = sort;
  sevSelect.onchange = sortSelect.onchange = () => change(sevSelect.value, sortSelect.value);
  const labels = query => [
    query.trim() ? "検索中" : "",
    NOTIF_SEVERITIES.get(sevSelect.value),
    sortSelect.value !== "newest" && NOTIF_SORTS.get(sortSelect.value),
  ].filter(Boolean);
  const hint = el("span", "まとめて既読にするには、検索を消して「全重要度」「新しい順」に戻してください。", "hc-quiet");
  return {sevSelect, sortSelect, labels, hint};
}

const MESSAGE_TEMPLATES = [
  {label: "申し送り", title: "シフト申し送り", body: "【対象・背景】\n\n【確認・引き継ぎ事項】\n", priority: "normal", needsResolution: false},
  {label: "折り返し依頼", title: "折り返し連絡のお願い", body: "【相手先】\n【用件】\n【希望時間帯】\n", priority: "important", needsResolution: true},
  {label: "訪問前の確認", title: "訪問前の確認相談", body: "次回の訪問前に以下の点を確認したいです。\n・", priority: "normal", needsResolution: true},
  {label: "至急共有", title: "至急の情報共有", body: "@当番 至急ご確認ください。\n", priority: "urgent", needsResolution: true},
];

const TASK_TEMPLATES = [
  {label: "連絡・照会", title: "関係機関への連絡・照会", checklist: "内容を整理する\n先方へ連絡する\n結果を記録・共有する"},
  {label: "書類準備", title: "書類・報告書の作成と送付", checklist: "下書きを作成する\n内容を確認する\n送付・控えを保存する"},
  {label: "訪問準備", title: "次回訪問の準備", checklist: "持参物を確認する\n前回からの変化を確認する"},
];

const NOTIF_POLL_MS = 15000;
const NOTIF_IDLE_2M_MS = 30000;
const NOTIF_IDLE_5M_MS = 60000;
const NOTIF_BG_OS_MS = 60000;
const NOTIF_BG_BADGE_MS = 120000;
const NOTIF_MAX_BACKOFF_MS = 180000;
const NOTIF_TAB_DEDUP_MS = 12000;
let baseDocTitle = "";

const DRAWER_NOTIF_DEFAULTS = Object.freeze({
  drawerFilter: "unread", // "unread" | "snoozed" | "bookmarked" | "dismissed" | "all"
  category: "",
  severity: "",
  query: "",
  sort: "newest", // "newest" | "oldest" | "severity"
});

const notifState = {
  actor: null,
  filterActor: null,
  initialized: false,
  latestId: 0,
  listLatestId: 0,
  dismissalRevision: "",
  pollEtag: "",
  unreadTotal: 0,
  unreadUrgent: 0,
  snoozedTotal: 0,
  bookmarkedTotal: 0,
  byCategory: {},
  onDuty: false,
  quietActive: false,
  browserNotify: false,
  open: false,
  ...DRAWER_NOTIF_DEFAULTS,
  showSettings: false,
  busy: false,
  queuedForce: false,
  pendingViewRefresh: false,
  consecutiveErrors: 0,
  lastActivityAt: Date.now(),
  lastSyncedAt: 0,
  activityBound: false,
  drawerRequest: 0,
  nextBefore: null,
  timer: null,
  channel: null,
  items: [],
  opener: null,
};
// The drawer has one visible read, either the list (including its continuation) or preferences.
// Polling, the full inbox and writes have independent lifetimes.
const notifDrawerReads = sectionRuntime(notifState, "drawerRequest");
function clearNotifDrawerPage() {
  notifDrawerReads.cancel();
  notifState.items = [];
  notifState.nextBefore = null;
}

function getBaseDocTitle() {
  if (baseDocTitle) return baseDocTitle;
  if (typeof document.title === "string" && document.title) {
    baseDocTitle = document.title.replace(/^\(\d+\+?\)\s*/, "");
    return baseDocTitle;
  }
  return "まちそい";
}

function notifTime(ts) {
  if (ts == null) return "";
  const age = Math.max(0, Date.now() / 1000 - ts);
  if (age < 60) return "たった今";
  if (age < 3600) return `${Math.floor(age / 60)}分前`;
  if (age < 86400) return `${Math.floor(age / 3600)}時間前`;
  return postTime(ts);
}

// ---------- Shared DOM, Loading Motion & Input UX Primitives ----------

function replaceNodeInPlace(oldNode, newNode) {
  if (!oldNode?.parentNode || !newNode) return;
  if (typeof oldNode.replaceWith === "function") {
    oldNode.replaceWith(newNode);
  } else {
    oldNode.after(newNode);
    oldNode.remove();
  }
}

function animateRemoveNode(node, onRemoved = null) {
  if (!node?.parentNode) {
    onRemoved?.();
    return;
  }
  node.classList.add("is-leaving");
  const finish = () => {
    const focused = node.contains(document.activeElement);
    if (node.parentNode) node.remove();
    onRemoved?.(focused);
  };
  if (globalThis.setTimeout) setTimeout(finish, 160);
  else finish();
}

function buildLoadingSkeleton(count = 3, {compact = false, label = "読み込んでいます…"} = {}) {
  const wrap = el("div", null, `skel-wrap${compact ? " skel-compact" : ""}`, {
    role: "status",
    "aria-live": "polite",
    "aria-busy": "true",
  });
  wrap.append(el("span", label, "sr-only"));
  for (let i = 0; i < count; i++) {
    const card = el("div", null, "skel-card", {"aria-hidden": "true"},
      el("div", null, "skel-head",
        el("span", null, "skel-pill"),
        el("span", null, "skel-pill skel-pill-short"),
        el("span", null, "skel-meta"),
      ),
      el("div", null, "skel-line skel-line-title"),
      el("div", null, "skel-line skel-line-body"),
      compact ? null : el("div", null, "skel-line skel-line-short"),
      compact ? null : el("div", null, "skel-foot", el("span", null, "skel-btn"), el("span", null, "skel-btn")),
    );
    wrap.append(card);
  }
  return wrap;
}

function buildRevalidateBar(label = "最新の状態を確認しています…") {
  return el("div", null, "collab-progress-bar", {role: "status", "aria-live": "polite"},
    el("span", null, "collab-progress-track", {"aria-hidden": "true"}),
    el("span", label, "sr-only"),
  );
}

function setButtonBusy(btn, busy, busyLabel = "") {
  if (!btn) return;
  const label = [...btn.children].find(node => node.tagName.toLowerCase() === "span") ||
    (!btn.children.length ? btn : null);
  btn.disabled = busy;
  btn.classList.toggle("is-loading", busy);
  if (busy) {
    btn.setAttribute("aria-busy", "true");
    if (busyLabel && label && btn.dataset.origLabel == null) {
      btn.dataset.origLabel = label.textContent;
      label.textContent = busyLabel;
    }
  } else {
    btn.removeAttribute("aria-busy");
    if (btn.dataset.origLabel != null) {
      if (label) label.textContent = btn.dataset.origLabel;
      delete btn.dataset.origLabel;
    }
  }
}

function attachCharCounter(textarea, max = 2000) {
  const counter = el("span", `${(textarea.value || "").length} / ${max}`, "collab-char-count");
  const update = () => {
    const len = (textarea.value || "").length;
    counter.textContent = `${len} / ${max}`;
    counter.classList.toggle("is-near-limit", len >= max * 0.9);
  };
  textarea.addEventListener("input", update);
  update();
  return {node: counter, update};
}

function setFormControlsLocked(form, locked, snapshot = null) {
  const controls = [...(form.querySelectorAll?.("input, textarea, select, button") || [])];
  if (locked) {
    const prev = new Map();
    for (const ctrl of controls) {
      prev.set(ctrl, Boolean(ctrl.disabled));
      ctrl.disabled = true;
    }
    return prev;
  }
  for (const ctrl of controls) {
    ctrl.disabled = snapshot?.has(ctrl) ? snapshot.get(ctrl) : false;
  }
  return null;
}

function bindCtrlEnterSubmit(textarea, form) {
  textarea.addEventListener("keydown", event => {
    if (event.isComposing || event.defaultPrevented) return;
    if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
      event.preventDefault();
      const busy = [...(form.querySelectorAll?.("button") || [])].some(
        b => b.disabled || b.getAttribute?.("aria-busy") === "true" || b.classList?.contains?.("is-loading"),
      );
      if (busy) return;
      if (typeof form.requestSubmit === "function") form.requestSubmit();
      else form.dispatchEvent(new Event("submit", {cancelable: true}));
    }
  });
}

function insertAtCursor(textarea, token) {
  const cur = textarea.value || "";
  const start = typeof textarea.selectionStart === "number" ? textarea.selectionStart : cur.length;
  const end = typeof textarea.selectionEnd === "number" ? textarea.selectionEnd : cur.length;
  const prefix = start > 0 && !/\s$/.test(cur.slice(0, start)) ? " " : "";
  const inserted = `${prefix}${token} `;
  textarea.value = cur.slice(0, start) + inserted + cur.slice(end);
  const caret = start + inserted.length;
  textarea.focus();
  try {textarea.setSelectionRange(caret, caret);} catch {}
  textarea.dispatchEvent?.(new Event("input", {bubbles: true}));
}

// Explicit choices and text mentions must identify the same staff member, even without spaces in the name.
function collabStaff() {
  const rows = activeStaffOptions().map(s => ({
    id: s.staff_id, name: s.name.trim(), compact: s.name.replace(/\s+/g, ""), kana: s.kana || "",
  }));
  const counts = new Map();
  for (const row of rows) counts.set(row.compact, (counts.get(row.compact) || 0) + 1);
  for (const row of rows) {
    const qualify = counts.get(row.compact) > 1 || /^(?:当番|全員|all|onduty)$/i.test(row.compact);
    row.label = row.name + (qualify ? "（職員ID " + row.id + "）" : "");
  }
  return rows;
}

function collabStaffNames() {
  const people = new Map(collabStaff().map(row => [row.id, row]));
  return (id, name) => {
    if (!id || !name) return name;
    const row = people.get(id);
    return row?.name === name ? row.label : name + "（職員ID " + id + "）";
  };
}

function mentionStaff(participants) {
  return collabStaff().filter(s => s.id !== hc.actor && (!participants || participants.has(s.id)));
}

function buildMentionCandidates(query, participants) {
  const q = directoryKey(query);
  const groups = participants ? [] : [
    {token: "@当番", sub: "現在当番中の職員へ通知"},
    {token: "@全員", sub: "在籍職員全員へ通知"},
  ];
  const base = [
    ...groups,
    ...mentionStaff(participants).map(s => ({
      token: "@" + s.label, sub: s.kana || "在籍職員",
      search: [s.label, s.kana],
    })),
  ];
  return base.filter(item => !q || (item.search || [item.token, item.sub]).some(text => directoryKey(text).includes(q))).slice(0, 7);
}

// Place the list within the editor's own scroll area, excluding its sticky heading and action bar.
function revealMentionOption(textarea, popup, option) {
  if (!option || !textarea.getBoundingClientRect) return;
  const details = textarea.closest(".review-details"), area = details || scroller();
  const bounds = area.getBoundingClientRect();
  const frame = textarea.getBoundingClientRect();
  const page = area === document.scrollingElement;
  const top = details ? Math.max(bounds.top, details.querySelector(".review-header")?.getBoundingClientRect().bottom ?? bounds.top)
    : readingEdge(area);
  const bottom = (page ? area.clientHeight : bounds.bottom) - (parseFloat(getComputedStyle(area).scrollPaddingBottom) || 0);
  const below = bottom - frame.bottom - 6, above = frame.top - top - 6;
  const minimum = option.offsetHeight + 10;
  const up = below < popup.scrollHeight + 2 && above > below && above >= minimum;
  popup.classList.toggle("opens-up", up);
  popup.style.setProperty("--mention-room", Math.max(minimum, Math.floor(up ? above : below)) + "px");
  option.scrollIntoView({block: "nearest", inline: "nearest"});
}

// Inline @mention autocomplete popup attached to a textarea wrapper.
let mentionListSequence = 0;
function attachMentionAutocomplete(textarea, participants) {
  const host = el("div", null, "mention-autocomplete-wrap");
  const popup = el("div", null, "mention-suggest",
    {id: "mention-options-" + ++mentionListSequence, role: "listbox", "aria-label": "メンション候補", hidden: true});
  textarea.setAttribute("aria-controls", popup.id);
  textarea.setAttribute("aria-autocomplete", "list");
  let items = [];
  let activeIndex = 0;
  let matchStart = -1;
  let matchEnd = -1;
  let typedToken = "", composing = false, layout = null;

  const closePopup = () => {
    layout?.disconnect();
    layout = null;
    textarea.removeAttribute("aria-activedescendant");
    popup.hidden = true;
    popup.replaceChildren();
    items = [];
    typedToken = "";
    matchStart = -1;
    matchEnd = -1;
  };

  const caretAtToken = () => textarea.selectionStart === matchEnd && textarea.selectionEnd === matchEnd;
  const applyChoice = idx => {
    const picked = items[idx];
    if (!picked || matchStart < 0) return false;
    const val = textarea.value || "";
    if (!caretAtToken() || val.slice(matchStart, matchEnd) !== typedToken) {
      closePopup();
      return false;
    }
    const after = val.slice(matchEnd);
    const spacer = after.startsWith(" ") ? "" : " ";
    const nextVal = val.slice(0, matchStart) + picked.token + spacer + after;
    const caret = matchStart + picked.token.length + spacer.length;
    textarea.value = nextVal;
    closePopup();
    textarea.focus();
    try {textarea.setSelectionRange(caret, caret);} catch {}
    textarea.dispatchEvent?.(new Event("input", {bubbles: true}));
    textarea.scrollIntoView({block: "nearest", inline: "nearest"});
    return true;
  };

  const revealActive = () => {
    const option = popup.children[activeIndex];
    if (!option) return;
    textarea.setAttribute("aria-activedescendant", option.id);
    revealMentionOption(textarea, popup, option);
  };
  const move = delta => {
    const before = popup.children[activeIndex];
    before.classList.remove("is-active");
    before.setAttribute("aria-selected", "false");
    activeIndex = (activeIndex + delta + items.length) % items.length;
    const option = popup.children[activeIndex];
    option.classList.add("is-active");
    option.setAttribute("aria-selected", "true");
    revealActive();
  };
  const renderPopup = () => {
    if (!items.length) {
      closePopup();
      return;
    }
    if (activeIndex >= items.length) activeIndex = 0;
    popup.replaceChildren(...items.map((item, idx) => {
      const opt = el("button", null, `mention-suggest-item${idx === activeIndex ? " is-active" : ""}`,
        el("strong", item.token),
        el("span", item.sub, "hc-quiet"),
        {
          type: "button", tabIndex: -1, id: popup.id + "-" + idx,
          role: "option",
          "aria-selected": String(idx === activeIndex),
        },
      );
      opt.addEventListener("pointerdown", ev => {if (ev.pointerType !== "touch") ev.preventDefault();});
      opt.onclick = ev => {
        ev.preventDefault();
        if (popup.children[idx] === opt) applyChoice(idx);
      };
      return opt;
    }));
    popup.hidden = false;
    revealActive();
    if (!layout && globalThis.ResizeObserver) {
      layout = new ResizeObserver(() => {
        if (!textarea.isConnected || !textarea.clientHeight) return closePopup();
        revealActive();
      });
      layout.observe(textarea);
      const details = textarea.closest(".review-details");
      if (details) layout.observe(details);
    }
  };

  const inspectCaret = () => {
    const val = textarea.value || "";
    const pos = textarea.selectionStart;
    const before = val.slice(0, pos);
    const m = before.match(/(?:^|\s)([@＠]([^\s@＠]{0,60}))$/);
    if (!m || composing || textarea.selectionEnd !== pos) {
      closePopup();
      return;
    }
    const rawToken = m[1];
    typedToken = rawToken;
    const query = m[2] || "";
    matchStart = pos - rawToken.length;
    matchEnd = pos;
    items = buildMentionCandidates(query, participants);
    activeIndex = 0;
    renderPopup();
  };

  textarea.addEventListener("input", event => {
    if (event?.isComposing) return;
    inspectCaret();
  });
  textarea.addEventListener("compositionstart", () => {composing = true; closePopup();});
  textarea.addEventListener("compositionend", () => {composing = false; inspectCaret();});
  textarea.addEventListener("click", inspectCaret);
  // A delayed select event from replacing text must not reopen a dismissed list.
  const caretMoved = () => {if (!popup.hidden && !caretAtToken()) closePopup();};
  textarea.addEventListener("select", caretMoved);
  textarea.addEventListener("selectionchange", caretMoved);
  textarea.addEventListener("keydown", event => {
    if (popup.hidden || !items.length || event.defaultPrevented || event.isComposing || event.keyCode === 229 || composing ||
        event.shiftKey || event.altKey || event.metaKey || event.ctrlKey) return;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      move(1);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      move(-1);
    } else if (event.key === "Enter" || event.key === "Tab") {
      if (applyChoice(activeIndex)) event.preventDefault();
    } else if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation?.();
      closePopup();
    }
  });
  textarea.addEventListener("blur", () => {
    if (globalThis.setTimeout) setTimeout(() => {if (document.activeElement !== textarea) closePopup();}, 140);
    else closePopup();
  });

  if (textarea.parentNode) {
    replaceNodeInPlace(textarea, host);
    host.append(textarea, popup);
  } else {
    host.append(textarea, popup);
  }
  return host;
}

function mentionQuickBar(textarea, participants) {
  const people = mentionStaff(participants).slice(0, 8);
  if (participants && !people.length) return "";
  const bar = el("div", null, "collab-quick-tokens", el("span", "宛先挿入:", "hc-quiet"));
  for (const token of participants ? [] : ["@当番", "@全員"]) {
    bar.append(el("button", token, "chip chip-info", {
      type: "button",
      title: token === "@当番" ? "現在当番中の職員をメンション" : "在籍職員全員をメンション",
      onclick: () => insertAtCursor(textarea, token),
    }));
  }
  for (const {label} of people) {
    const token = "@" + label;
    bar.append(el("button", token, "chip chip-muted", {type: "button", onclick: () => insertAtCursor(textarea, token)}));
  }
  return bar;
}

function eveningSnoozeUtcSec() {
  const jstNow = new Date(Date.now() + 9 * 3600e3);
  const target = new Date(jstNow);
  target.setUTCHours(17, 0, 0, 0);
  return (target.getTime() - 9 * 3600e3) / 1000;
}

function computeSnoozeTarget(choice) {
  const nowSec = Date.now() / 1000;
  if (choice === "30m") return {minutes: 30};
  if (choice === "1h") return {minutes: 60};
  if (choice === "2h") return {minutes: 120};
  if (choice === "3h") return {minutes: 180};
  if (choice === "evening") {
    const utcSec = eveningSnoozeUtcSec();
    return utcSec > nowSec + 600 ? {until_ts: utcSec} : {minutes: 120};
  }
  if (choice === "morning") {
    const jstNow = new Date(Date.now() + 9 * 3600e3);
    const target = new Date(jstNow);
    target.setUTCDate(target.getUTCDate() + 1);
    target.setUTCHours(9, 0, 0, 0);
    return {until_ts: (target.getTime() - 9 * 3600e3) / 1000};
  }
  return {minutes: 60};
}

function broadcastNotifSync(kind = "refresh") {
  try {notifState.channel?.postMessage({kind, actor: notifState.actor});} catch {}
}

function updateBellBadge() {
  const bell = $("notif-bell"), badge = $("notif-badge");
  if (!bell || !badge) return;
  const baseTitle = getBaseDocTitle();
  const active = notifEnabled();
  bell.hidden = !active;
  if (typeof updateCollabNavBadge === "function") updateCollabNavBadge();
  if (!active) {
    if (typeof document.title === "string" && document.title.startsWith("(")) document.title = baseTitle;
    return;
  }
  const n = notifState.unreadTotal;
  badge.hidden = n <= 0;
  badge.textContent = n > 99 ? "99+" : String(n);
  badge.classList.toggle("urgent", notifState.unreadUrgent > 0);
  bell.classList.toggle("has-unread", n > 0);
  const dutyNote = notifState.onDuty ? "・現在当番中" : "";
  bell.setAttribute("aria-label", n > 0 ? `通知を開く（未読 ${n}件${dutyNote}）` : `通知を開く（未読なし${dutyNote}）`);
  bell.title = n > 0 ? `未読の通知 ${n}件${dutyNote}` : `通知${dutyNote}`;
  if (!closingSession && typeof document.title === "string") {
    document.title = n > 0 ? `(${n > 99 ? "99+" : n}) ${baseTitle}` : baseTitle;
  }
}

function showBrowserNotification(item) {
  if (!notifState.browserNotify || !globalThis.Notification) return;
  if (Notification.permission !== "granted") return;
  if (notifState.quietActive && item.severity !== "urgent") return;
  // Strictly non-PHI title and generic body: never expose patient names or post content on OS lock screens.
  const title = item.os_title || "新しい通知があります";
  try {
    const notice = new Notification(title, {
      body: "クリックしてまちそいの画面を開きます。",
      tag: `hermes-mcs-notif-${item.notification_id}`,
      silent: item.severity === "info",
    });
    notice.onclick = () => {
      try {window.focus();} catch {}
      notice.close();
      openNotificationTarget(item);
    };
  } catch {}
}

function showAggregateBrowserNotification(extraCount) {
  if (!notifState.browserNotify || !globalThis.Notification) return;
  if (Notification.permission !== "granted") return;
  if (notifState.quietActive || extraCount <= 0) return;
  try {
    const notice = new Notification(`ほか ${extraCount} 件の新しい通知があります`, {
      body: "クリックしてまちそいの通知一覧を開きます。",
      tag: "hermes-mcs-notif-overflow",
      silent: false,
    });
    notice.onclick = () => {
      try {window.focus();} catch {}
      notice.close();
      if (!notifState.open) openNotifDrawer($("notif-bell"));
      else loadNotifDrawer();
    };
  } catch {}
}

function removeNotifToast(toast, {fade = false} = {}) {
  const restore = toast.contains(document.activeElement) && $("notif-drawer")?.contains(toast);
  // The exit animation must never extend the time a dismissed action is available.
  toast.inert = true;
  if (restore) $("notif-drawer-title")?.focus({preventScroll: true});
  if (!fade) return toast.remove();
  toast.classList.add("leaving");
  setTimeout(() => toast.remove(), 180);
}

function addNotifToast(stack, toast) {
  const active = document.activeElement, drawer = $("notif-drawer");
  const rect = drawer?.contains(stack) && drawer.contains(active) && active.getBoundingClientRect?.();
  const visible = rect && active.contains(document.elementFromPoint?.(rect.left + rect.width / 2, rect.top + rect.height / 2));
  stack.prepend(toast);
  while (stack.children.length > 3) removeNotifToast(stack.lastElementChild);
  // A new alert can shrink the list or settings while the reader is still editing.
  if (visible && active === document.activeElement) active.scrollIntoView({block: "nearest", inline: "nearest"});
}

function showNotifToast(item, extra = 0) {
  const stack = $("notif-toasts");
  if (!stack) return;
  if (notifState.quietActive && item.severity !== "urgent") return;
  const meta = NOTIF_CATEGORIES[item.category] || {label: "通知", tone: "info"};
  const toast = el("div", null, `notif-toast notif-sev-${item.severity}`, {
    role: item.severity === "urgent" ? "alert" : "status",
  });
  const head = el("div", null, "notif-toast-head",
    notificationBadge(item, meta),
    item.snoozed_due ? chip("リマインド", "info") : null,
    el("span", notifTime(item.created_at), "notif-time"),
  );
  const close = el("button", null, "notif-toast-close", icon("close"), {
    type: "button", "aria-label": "画面のお知らせを閉じる",
  });
  const body = el("button", null, "notif-toast-body",
    el("strong", item.title),
    item.summary ? el("p", item.summary) : null,
    {type: "button"},
  );
  let timerId = null;
  let closed = false;
  const duration = item.severity === "urgent" ? 12000 : 6500;
  const dismissToast = () => {
    if (closed) return;
    closed = true;
    if (timerId != null && globalThis.clearTimeout) clearTimeout(timerId);
    removeNotifToast(toast, {fade: true});
  };
  const startTimer = (ms = duration) => {
    if (closed) return;
    if (timerId != null && globalThis.clearTimeout) clearTimeout(timerId);
    timerId = setTimeout(dismissToast, ms);
  };
  const pauseTimer = () => {
    if (timerId != null && globalThis.clearTimeout) {clearTimeout(timerId); timerId = null;}
  };
  // WCAG 2.2: pause auto-dismiss while hovered or focused so readers aren't cut off mid-action.
  toast.addEventListener("pointerenter", pauseTimer);
  toast.addEventListener("pointerleave", () => startTimer(3500));
  toast.addEventListener("focusin", pauseTimer);
  toast.addEventListener("focusout", event => {
    if (!toast.contains(event.relatedTarget)) startTimer(3500);
  });
  close.onclick = dismissToast;
  body.onclick = () => {
    if (closed || !stack.contains(toast)) return;
    return openNotificationTarget(item, body, dismissToast);
  };
  head.append(close);
  toast.append(head, body);
  if (extra > 0) {
    const actor = hc.actor;
    toast.append(el("button", `ほか${extra}件・すべての通知へ`, "text-button", {type: "button", onclick: () => {
      if (closed || !stack.contains(toast) || actor !== hc.actor || !notifEnabled()) return;
      return leaveNotificationPrefs($("notif-drawer"), () => {
        dismissToast();
        Object.assign(notifState, DRAWER_NOTIF_DEFAULTS, {drawerFilter: "all"});
        openNotifDrawer($("notif-bell"));
      });
    }}));
  }
  addNotifToast(stack, toast);
  startTimer();
}

function isDataSaverActive() {
  const conn = globalThis.navigator?.connection;
  return Boolean(conn?.saveData || conn?.effectiveType === "2g" || conn?.effectiveType === "slow-2g");
}

function isRemoteOffline() {
  return Boolean(hc.resident && globalThis.navigator?.onLine === false);
}

function canDeliverBackgroundOsAlert() {
  return Boolean(notifState.browserNotify && globalThis.Notification && Notification.permission === "granted");
}

function clearNotifPollTimer() {
  if (notifState.timer != null && globalThis.clearTimeout) {
    clearTimeout(notifState.timer);
  }
  notifState.timer = null;
}

function computeNotifPollDelayMs() {
  if (notifState.consecutiveErrors > 0) {
    return Math.min(NOTIF_MAX_BACKOFF_MS, NOTIF_POLL_MS * (2 ** Math.min(notifState.consecutiveErrors, 4)));
  }
  const saveData = isDataSaverActive();
  if (document.hidden) {
    const baseBg = canDeliverBackgroundOsAlert() ? NOTIF_BG_OS_MS : NOTIF_BG_BADGE_MS;
    return saveData ? Math.round(baseBg * 1.5) : baseBg;
  }
  const idleMs = Math.max(0, Date.now() - notifState.lastActivityAt);
  let base = NOTIF_POLL_MS;
  if (idleMs >= 300000) base = NOTIF_IDLE_5M_MS;
  else if (idleMs >= 120000) base = NOTIF_IDLE_2M_MS;
  return saveData ? Math.max(30000, Math.round(base * 1.5)) : base;
}

function scheduleNextNotifPoll() {
  clearNotifPollTimer();
  if (!notifEnabled() || !globalThis.setTimeout) return;
  if (isRemoteOffline()) return;
  const delay = computeNotifPollDelayMs();
  if (delay == null) return;
  const bgBadge = Boolean(document.hidden && !canDeliverBackgroundOsAlert());
  notifState.timer = setTimeout(() => {
    notifState.timer = null;
    pollNotifications(bgBadge ? {bgBadge: true} : {});
  }, delay);
}

function recordUserActivity() {
  const now = Date.now();
  if (now - notifState.lastActivityAt < 10000) return;
  const wasDeepIdle = now - notifState.lastActivityAt >= 120000;
  notifState.lastActivityAt = now;
  if (wasDeepIdle && !document.hidden && notifEnabled()) {
    scheduleNextNotifPoll();
  }
}

function bindActivityWatchers() {
  if (notifState.activityBound) return;
  notifState.activityBound = true;
  for (const ev of ["pointerdown", "keydown", "scroll"]) {
    document.addEventListener?.(ev, recordUserActivity, {passive: true, capture: true});
  }
  globalThis.addEventListener?.("online", () => {
    if (!notifEnabled()) return;
    notifState.consecutiveErrors = 0;
    if (!document.hidden || canDeliverBackgroundOsAlert()) pollNotifications({force: true});
  });
  globalThis.addEventListener?.("offline", () => {
    if (hc.resident) clearNotifPollTimer();
  });
}

function applyPollSummary(actor, data, {preserveDeliveryCursor = false} = {}) {
  const {unreadTotal, unreadUrgent, snoozedTotal, bookmarkedTotal, dismissalRevision} = notifState;
  notifState.actor = actor;
  notifState.initialized = true;
  const reportedLatest = Number(data.latest_id || 0);
  if (!preserveDeliveryCursor) {
    notifState.latestId = reportedLatest;
    notifState.lastSyncedAt = Date.now();
  }
  notifState.unreadTotal = Number(data.unread_total || 0);
  notifState.unreadUrgent = Number(data.unread_urgent || 0);
  notifState.snoozedTotal = Number(data.snoozed_total || 0);
  notifState.bookmarkedTotal = Number(data.bookmarked_total || 0);
  notifState.dismissalRevision = data.dismissal_revision || "";
  notifState.byCategory = data.unread_by_category || {};
  notifState.onDuty = Boolean(data.on_duty);
  notifState.quietActive = Boolean(data.quiet_active);
  notifState.browserNotify = Boolean(data.browser_notify);
  updateBellBadge();
  return dismissalRevision !== notifState.dismissalRevision ||
    unreadTotal !== notifState.unreadTotal || unreadUrgent !== notifState.unreadUrgent ||
    snoozedTotal !== notifState.snoozedTotal || bookmarkedTotal !== notifState.bookmarkedTotal;
}

function refreshVisibleNotifViews() {
  if (!document.hidden) {
    notifState.pendingViewRefresh = false;
    if (notifState.open && !notifState.showSettings) loadNotifDrawer();
    if (hc.mode === "collab" && typeof refreshActiveCollabTab === "function") {
      refreshActiveCollabTab({background: true});
    }
  } else {
    notifState.pendingViewRefresh = true;
  }
}

async function pollNotifications({force = false, bgBadge = false} = {}) {
  if (!notifEnabled()) return;
  if (isRemoteOffline()) {
    clearNotifPollTimer();
    return;
  }
  // A badge-only poll preserves the delivery cursor, so it must not run before the initial poll:
  // it would mark the state initialized while latestId is still 0, and the next visible poll would
  // read the whole backlog as new arrivals.
  const bgBadgeOnly = Boolean(bgBadge && document.hidden && !canDeliverBackgroundOsAlert()
    && notifState.initialized && notifState.actor === hc.actor);
  // Never consume server-side due snoozes from a hidden tab that cannot emit OS alerts.
  if (document.hidden && !canDeliverBackgroundOsAlert() && !bgBadgeOnly && !(force && !notifState.initialized)) {
    clearNotifPollTimer();
    return;
  }
  if (notifState.busy) {
    if (force) notifState.queuedForce = true;
    return;
  }
  // Skip redundant radio wake-up when a sibling tab synced the same actor just seconds ago.
  if (!force && notifState.initialized && notifState.actor === hc.actor && Date.now() - notifState.lastSyncedAt < NOTIF_TAB_DEDUP_MS) {
    scheduleNextNotifPoll();
    return;
  }
  const actor = hc.actor;
  const wasInit = notifState.initialized && notifState.actor === actor;
  const prevAfterId = notifState.latestId;
  notifState.busy = true;
  try {
    const query = {actor, after_id: prevAfterId};
    // A hidden badge needs only counts. Keep bg to leave due snoozes for delivery.
    if (!wasInit || bgBadgeOnly) query.initial = "1";
    if (bgBadgeOnly) query.bg = "1";
    const data = await api(
      "hc/notifications.poll",
      query,
      {
        ifNoneMatch: wasInit ? notifState.pollEtag : "",
        onEtag: tag => {notifState.pollEtag = tag || "";},
        signal: globalThis.AbortSignal?.timeout ? AbortSignal.timeout(20000) : null,
      },
    );
    if (actor !== hc.actor) return;
    notifState.consecutiveErrors = 0;
    if (data === null) {
      // 304 Not Modified: zero JSON or DOM churn; share freshness timestamp with sibling tabs.
      notifState.lastSyncedAt = Date.now();
      try {notifState.channel?.postMessage({kind: "poll-fresh", actor, ts: notifState.lastSyncedAt});} catch {}
      return;
    }
    const nextLatest = Number(data.latest_id || 0);
    if (nextLatest !== prevAfterId) notifState.pollEtag = "";
    const inboxChanged = applyPollSummary(actor, data, {preserveDeliveryCursor: bgBadgeOnly});
    const incoming = bgBadgeOnly ? [] : (Array.isArray(data.new_items) ? data.new_items : []);
    // Always surface due snooze reminders even on initial load; suppress only historical non-snooze backlog.
    const alertItems = wasInit ? incoming : incoming.filter(item => item.snoozed_due);
    try {
      notifState.channel?.postMessage({
        kind: "poll-sync",
        actor,
        ts: notifState.lastSyncedAt,
        isInitial: !wasInit || bgBadgeOnly,
        hasNewAlerts: alertItems.length > 0,
        summary: {
          latest_id: notifState.latestId,
          dismissal_revision: notifState.dismissalRevision,
          unread_total: notifState.unreadTotal,
          unread_urgent: notifState.unreadUrgent,
          snoozed_total: notifState.snoozedTotal,
          bookmarked_total: notifState.bookmarkedTotal,
          unread_by_category: notifState.byCategory,
          on_duty: notifState.onDuty,
          quiet_active: notifState.quietActive,
          browser_notify: notifState.browserNotify,
        },
      });
    } catch {}

    if (alertItems.length) {
      const dueSnoozeItems = alertItems.filter(item => item.snoozed_due);
      const dueSnoozeIds = dueSnoozeItems.map(item => item.notification_id);
      if (dueSnoozeIds.length && (!document.hidden || canDeliverBackgroundOsAlert())) {
        // Echo the displayed generation: a re-snooze since then must not be consumed by this ack.
        const generations = {};
        for (const item of dueSnoozeItems) {
          if (Number.isFinite(item.snoozed_until)) generations[item.notification_id] = item.snoozed_until;
        }
        hcPost("notification.snooze-ack", {notification_ids: dueSnoozeIds, snooze_generations: generations},
          {quiet: true}).catch(() => {});
      }
      const urgentAlerts = alertItems.filter(item => item.severity === "urgent");
      const regularAlerts = alertItems.filter(item => item.severity !== "urgent");
      if (!document.hidden) {
        // Toasts prepend: keep the overview on the bottom alert, even on a short screen.
        const visible = notifState.quietActive ? urgentAlerts : [...urgentAlerts, ...regularAlerts];
        visible.slice(0, 3).forEach((item, index) => showNotifToast(item, index === 0 ? visible.length - 3 : 0));
      }
      for (const item of urgentAlerts) showBrowserNotification(item);
      for (const item of regularAlerts.slice(0, 3)) showBrowserNotification(item);
      if (regularAlerts.length > 3) showAggregateBrowserNotification(regularAlerts.length - 3);
      refreshVisibleNotifViews();
    } else if (wasInit && inboxChanged) {
      refreshVisibleNotifViews();
    }
    if (!bgBadgeOnly && data.has_more_new && (!document.hidden || canDeliverBackgroundOsAlert())) {
      notifState.queuedForce = true;
    }
  } catch {
    // Exponential backoff prevents battery drain and retry storms while keeping last known badge.
    notifState.consecutiveErrors = Math.min(notifState.consecutiveErrors + 1, 6);
  } finally {
    notifState.busy = false;
    if (notifState.queuedForce) {
      notifState.queuedForce = false;
      pollNotifications({force: true});
    } else {
      scheduleNextNotifPoll();
    }
  }
}

function startNotificationCenter() {
  const bell = $("notif-bell");
  if (bell && !bell.dataset.bound) {
    bell.dataset.bound = "1";
    bell.onclick = () => {
      if (notifState.open) closeNotifDrawer(true);
      else openNotifDrawer(bell);
    };
  }
  bindActivityWatchers();
  // Polling can stop temporarily for the same operator without ending their search.
  if (notifState.filterActor !== hc.actor) {
    notifState.filterActor = hc.actor;
    Object.assign(notifState, DRAWER_NOTIF_DEFAULTS);
    if (typeof resetCollabActor === "function") resetCollabActor();
  }
  if (!notifEnabled() || notifState.actor !== hc.actor) {
    $("notif-toasts")?.replaceChildren();
    notifState.dismissalRevision = "";
    if (typeof collabState !== "undefined") {
      collabState.notifItems = [];
      collabState.notifNextBefore = null;
    }
    clearNotifDrawerPage();
    notifState.onDuty = notifState.quietActive = notifState.browserNotify = false;
  }
  if (!notifEnabled()) {
    clearNotifPollTimer();
    notifState.actor = null;
    notifState.initialized = false;
    notifState.latestId = 0;
    notifState.listLatestId = 0;
    notifState.pendingViewRefresh = false;
    notifState.pollEtag = "";
    notifState.consecutiveErrors = 0;
    notifState.unreadTotal = 0;
    notifState.unreadUrgent = 0;
    notifState.snoozedTotal = 0;
    notifState.bookmarkedTotal = 0;
    notifState.byCategory = {};
    dismissNotifDrawer();
    updateBellBadge();
    return;
  }
  if (notifState.actor !== hc.actor) {
    const hadPreviousActor = notifState.actor !== null;
    notifState.actor = hc.actor;
    notifState.initialized = false;
    notifState.latestId = 0;
    notifState.listLatestId = 0;
    notifState.pendingViewRefresh = false;
    notifState.pollEtag = "";
    notifState.consecutiveErrors = 0;
    notifState.lastSyncedAt = 0;
    notifState.unreadTotal = 0;
    notifState.unreadUrgent = 0;
    notifState.snoozedTotal = 0;
    notifState.bookmarkedTotal = 0;
    notifState.byCategory = {};
    if (hadPreviousActor && notifState.open) dismissNotifDrawer();
  }
  updateBellBadge();
  pollNotifications({force: true});
  if (!notifState.channel && globalThis.BroadcastChannel) {
    try {
      notifState.channel = new BroadcastChannel("mcs-notifications");
      notifState.channel.onmessage = ({data}) => {
        if (data?.actor !== hc.actor) return;
        if (data.kind === "poll-fresh") {
          notifState.lastSyncedAt = Number(data.ts || Date.now());
          return;
        }
        if (data.kind === "poll-sync" && data.summary) {
          const prevLatest = notifState.latestId;
          const wasInitialized = notifState.initialized;
          const nextLatest = Number(data.summary.latest_id || 0);
          if (Boolean(data.isInitial) && wasInitialized) {
            // Another newly opened tab performed an initial baseline poll without delivering backlog alerts;
            // keep this tab's delivery cursor intact, refresh views if counts or alerts changed, and poll unseen IDs.
            const inboxChanged = applyPollSummary(hc.actor, data.summary, {preserveDeliveryCursor: true});
            if (Boolean(data.hasNewAlerts) || inboxChanged) {
              refreshVisibleNotifViews();
            }
            if (nextLatest > prevLatest) {
              notifState.pollEtag = "";
              pollNotifications({force: true});
            }
            return;
          }
          const inboxChanged = applyPollSummary(hc.actor, data.summary);
          if (Boolean(data.hasNewAlerts) || (wasInitialized && (inboxChanged || nextLatest > prevLatest))) {
            refreshVisibleNotifViews();
          }
          scheduleNextNotifPoll();
          return;
        }
        notifState.pollEtag = "";
        refreshVisibleNotifViews();
        pollNotifications({force: true});
      };
    } catch {}
  }
}

document.addEventListener?.("visibilitychange", () => {
  if (!notifEnabled()) return;
  if (document.hidden) {
    scheduleNextNotifPoll();
  } else {
    notifState.lastActivityAt = Date.now();
    notifState.consecutiveErrors = 0;
    if (notifState.pendingViewRefresh) {
      notifState.pendingViewRefresh = false;
      if (notifState.open) loadNotifDrawer();
      if (hc.mode === "collab" && typeof refreshActiveCollabTab === "function") {
        refreshActiveCollabTab({background: true});
      }
    }
    pollNotifications({force: true});
  }
});

// A refresh must not replace a card while its write is settling. Coalesce refreshes
// on that card, and fetch again if the write finished after the read began.
function deferNotificationRefresh(list, refresh, revision) {
  const pending = [...list.querySelectorAll(".notif-item")].find(card => card.getAttribute("aria-busy") === "true");
  if (pending) pending.refreshAfterWrite = refresh;
  else if (revision !== list.notificationRevision) refresh();
  else return false;
  return true;
}

// Match the server cursor order: highest severity first, newest ID first on ties.
function compareNotifications(left, right, sort) {
  if (sort === "severity") {
    const rank = item => NOTIF_SEVERITY_RANK.get(item.severity) ?? NOTIF_SEVERITY_RANK.get("info");
    const difference = rank(left) - rank(right);
    if (difference) return difference;
  }
  return sort === "oldest" ? left.notification_id - right.notification_id : right.notification_id - left.notification_id;
}

function notificationRows(data, actor, {sort = "newest"} = {}) {
  if (!Array.isArray(data?.items)) {
    throw new Error("通知の宛先を照合できませんでした。");
  }
  const seen = new Set();
  for (let index = 0; index < data.items.length; index++) {
    const item = data.items[index];
    if (item?.recipient_staff_id !== actor || !Number.isSafeInteger(item.notification_id) || item.notification_id <= 0
        || seen.has(item.notification_id)) {
      throw new Error("通知の宛先を照合できませんでした。");
    }
    seen.add(item.notification_id);
    if (index && compareNotifications(data.items[index - 1], item, sort) >= 0) {
      throw new Error("通知の並び順を照合できませんでした。");
    }
  }
  return data.items;
}

function beginNotificationRefresh(list, compact) {
  const more = list.querySelector(".load-more");
  // Removing the last row of a long list would clamp its scroll position
  // before a fresh page is ready. Retire its cursor but keep the space.
  if (more && list.notificationExpanded) {
    more.disabled = true;
    more.onclick = null;
  } else more?.remove();
  if (!list.querySelector(".notif-item")) {
    list.replaceChildren(buildLoadingSkeleton(3, {compact, label: "通知を読み込んでいます…"}));
    return null;
  }
  const progress = buildRevalidateBar("通知一覧を更新しています…");
  list.prepend(progress);
  return progress;
}

async function notificationPage(list, {actor, mode, category, severity, query, sort, limit, before,
  previous, current, signal}) {
  const params = {actor, limit};
  if (["unread", "snoozed", "bookmarked", "dismissed"].includes(mode)) params[mode] = "1";
  if (category) params.category = category;
  if (severity) params.severity = severity;
  if (query.trim()) params.q = query.trim();
  if (sort && sort !== "newest") params.sort = sort;
  if (before) params.before = before;
  const read = values => api("hc/notifications", values, {signal});
  const data = await read(params);
  if (!current()) return null;
  const fetched = [...notificationRows(data, actor, {sort})];
  let cursor = data.next_before || null;
  const idOf = item => item.notification_id;
  if (before) {
    const seen = new Set(previous.map(idOf));
    const newlyAdded = fetched.filter(item => !seen.has(idOf(item)));
    const items = notificationRows({items: previous.concat(newlyAdded)}, actor, {sort});
    return {data, items, newlyAdded, cursor};
  }
  if (list.notificationExpanded && previous.length && cursor) {
    const tail = previous.at(-1);
    cursor = await refillLoadedRange(fetched, cursor, previous.map(idOf), idOf, async (before, limit) => {
      const next = await read({...params, before, limit});
      return current() ? {items: notificationRows(next, actor, {sort}), next_before: next.next_before} : null;
    }, item => compareNotifications(item, tail, sort) > 0);
    if (!current()) return null;
    notificationRows({items: fetched}, actor, {sort}); // Also check order and duplicates across page boundaries.
  }
  // Keep the read-all cutoff and counts bound to the first response, not a later page.
  return {data, items: fetched, cursor};
}

// When a row leaves the current filter, resume at the next title, or the
// previous title at the end. Never land on a neighbouring write action.
function focusNotificationAt(list, index) {
  if (!list?.isConnected) return;
  const cards = list.querySelectorAll(".notif-item");
  const title = cards[Math.min(index, cards.length - 1)]?.querySelector(".notif-open");
  const target = title || list.querySelector(".empty") || list;
  if (!title) target.tabIndex = -1;
  target.focus({preventScroll: true});
  target.scrollIntoView?.({block: "nearest"});
}

function replaceNotifications(list, nodes) {
  const cards = list.querySelectorAll(".notif-item");
  const control = document.activeElement;
  const focused = [...cards].find(card => card.contains(control));
  const anchor = list.notificationExpanded && visibleListAnchor(list, cards, card => card);
  list.replaceChildren(...nodes);
  const replacements = new Map([...list.querySelectorAll(".notif-item")].map(node => [node.dataset.notificationId, node]));
  const replacement = card => replacements.get(card.dataset.notificationId);
  if (anchor) {
    const drawer = list.closest(".notif-drawer-page");
    anchor.restore(replacement(anchor.row), drawer ? scroller(list, drawer) : scroller());
  }
  if (focused) {
    const card = replacement(focused);
    if (!card) return focusNotificationAt(list, [...cards].indexOf(focused));
    // Button order can change (e.g. "既読" becomes "未読へ"). Never transfer
    // focus to a different write just because it is at the same index.
    const action = card && control.title && focused.querySelector(".notif-item-actions")?.contains(control) &&
      [...card.querySelectorAll("button, select")].find(node => node.tagName === control.tagName &&
        node.getAttribute("aria-label") === control.getAttribute("aria-label") &&
        node.title === control.title && !node.disabled && !node.classList.contains("notif-open"));
    (action || card?.querySelector(".notif-open"))?.focus({preventScroll: true});
  } else if (control === list) focusNotificationAt(list, 0);
}

function notificationReadProblem(retry) {
  return el("div", null, "read-problem", el("p", "通知を読み込めませんでした。"),
    el("button", "再読み込み", "text-button", {type: "button", onclick: retry}));
}

function notificationReadResult(data) {
  return Number.isSafeInteger(data?.updated) && data.updated >= 0 && Number.isFinite(data.read_at) && data.read_at > 0;
}

async function markNotificationRead(notificationId) {
  return hcPost("notification.read", {notification_ids: [notificationId]}, {
    quiet: true, verify: notificationReadResult,
  });
}

async function markNotificationUnread(notificationId) {
  return hcPost("notification.mark-unread", {notification_ids: [notificationId]}, {
    quiet: true, verify: data => Number.isSafeInteger(data?.updated) && data.updated >= 0,
  });
}

async function undismissNotification(notificationId) {
  return hcPost("notification.undismiss", {notification_id: notificationId}, {
    quiet: true, verify: data => data?.notification_id === notificationId && data.dismissed_at === null,
  });
}

// A result on screen with the one action that follows it. With no expiry it stays until it is used or closed.
function showActionToast(text, label, act, {expires = 7000} = {}) {
  const stack = $("notif-toasts");
  if (!stack) return;
  const actor = hc.actor;
  const toast = el("div", null, "notif-toast notif-sev-info", {role: "status"});
  const action = el("button", label, "text-button", {type: "button"});
  const closeBtn = el("button", null, "notif-toast-close", icon("close"), {
    type: "button", "aria-label": "画面のお知らせを閉じる",
  });
  let closed = false;
  let timerId = null;
  const dismissToast = () => {
    if (closed) return;
    closed = true;
    if (timerId != null && globalThis.clearTimeout) clearTimeout(timerId);
    removeNotifToast(toast, {fade: true});
  };
  action.onclick = async () => {
    if (closed || !stack.contains(toast) || action.disabled || hc.actor !== actor) return;
    action.disabled = true;
    try {
      if (await act() === false) action.disabled = false;
      else dismissToast();
    } catch (error) {action.disabled = false; fail(error);}
  };
  closeBtn.onclick = dismissToast;
  toast.append(
    el("div", null, "notif-toast-head", el("span", text), action, closeBtn),
  );
  addNotifToast(stack, toast);
  if (expires && globalThis.setTimeout) timerId = setTimeout(dismissToast, expires);
}

function showDismissUndoToast(item, onUndone) {
  const actor = hc.actor;
  showActionToast("一覧から隠しました", "元に戻す", async () => {
    try {
      await undismissNotification(item.notification_id);
      if (hc.actor === actor) {
        await collabChanged();
        onUndone?.();
      }
      return true;
    } catch {
      if (typeof showNotice === "function") showNotice("通知を元に戻せませんでした。", "warn");
      return false;
    }
  });
}

// Each view owns its first page. A poll, another view or an older page cannot
// move the boundary forward while the operator is reading the current list.
// ``narrowed`` tells whether the list is sorted or filtered beyond what read-all accepts:
// up_to_id only matches the visible range in the unfiltered newest-first order.
function notificationReadAllButton(refresh, narrowed = null) {
  const label = el("span", "すべて既読");
  const button = el("button", null, "text-button notif-bulk", {type: "button", disabled: true}, label);
  // The collab screen builds its button without a getter; its list narrows with collabState instead.
  const isNarrowed = () => narrowed ? narrowed() :
    typeof collabState !== "undefined" && (collabState.notifSort !== "newest"
      || Boolean(collabState.notifSeverity) || Boolean((collabState.notifQuery || "").trim()));
  let scope = null;
  button.dataset.action = "read-all";
  button.bindPage = (mode, category, data) => {
    button.hidden = !["all", "unread"].includes(mode) || isNarrowed();
    const items = (data?.items || []).filter(item =>
      Number.isSafeInteger(item?.notification_id) && item.notification_id > 0
      && (!category || item.category === category) && item.recipient_staff_id === hc.actor);
    const id = items.length ? Math.max(...items.map(item => item.notification_id)) : 0;
    const count = category ? data?.unread_by_category?.[category] : data?.unread_total;
    scope = !button.hidden && count > 0 && id > 0 ? {actor: hc.actor, category, id} : null;
    button.disabled = !scope || button.getAttribute("aria-busy") === "true";
    label.textContent = category ? "この種別を既読" : "すべて既読";
    const target = NOTIF_CATEGORIES[category]?.label;
    button.setAttribute("aria-label", target ? label.textContent + "（" + target + "）" : label.textContent);
    button.title = "この一覧を開いた時点までの未読通知を既読にします。再通知待ちは残ります";
  };
  button.restrictTo = first => {
    if (!scope) return;
    if (first) scope.id = Math.min(scope.id, first.notification_id);
    else {scope = null; button.disabled = true;}
  };
  button.onclick = async () => {
    if (!scope || button.disabled || scope.actor !== hc.actor || !button.isConnected || isNarrowed()) return;
    const {actor, category, id} = scope;
    setButtonBusy(button, true);
    try {
      await hcPost("notification.read-all", {up_to_id: id, ...(category && {category})},
        {quiet: true, verify: notificationReadResult});
      if (hc.actor === actor) await collabChanged();
    } catch (err) {
      if (actor === hc.actor) showNotice(err?.message || "既読にできませんでした。", "warn");
    } finally {
      setButtonBusy(button, false);
      button.disabled = true;
      if (button.isConnected && hc.actor === actor) refresh();
    }
  };
  return button;
}

async function toggleItemBookmark(itemType, itemId) {
  const actor = hc.actor;
  const res = await hcPost("bookmark.toggle", {item_type: itemType, item_id: itemId}, {quiet: true,
    verify: data => data?.item_type === itemType && data.item_id === itemId && typeof data.bookmarked === "boolean"});
  if (hc.actor === actor && itemType !== "notification") collabChanged();
  return res;
}

async function openNotificationTarget(item, source = null, onLeave = null) {
  const actor = hc.actor;
  if (item.recipient_staff_id !== actor) return;
  // The same notification can also be opened from the page, a toast or the browser.
  const opener = source && notifState.open && $("notif-drawer")?.contains(source) ? notifState.opener : null;
  const finishFocus = opener && watchActionFocus(source, {reading: true});
  let restoreFocus;
  try {
    const closing = closeNotifDrawer();
    if (closing && (await closing === false || hc.actor !== actor)) return;
  } finally {
    restoreFocus = finishFocus && finishFocus();
  }
  // Returning to the settings draft must leave the alert available until its normal expiry.
  onLeave?.();
  // Accepting the discard prompt releases the draft guard even if the page stays open.
  let section;
  if (item.entity_type === "mcs_message" && item.project_id && item.mcs_message_id) section = "mcs";
  else if (["tenant_message", "tenant_task"].includes(item.entity_type) && item.entity_id) {
    section = item.entity_type === "tenant_message" ? "messages" : "tasks";
  } else if (item.category === "system_notice") section = "system";
  else if (item.patient_id) section = "patient";
  else {
    if (restoreFocus && !notifState.open && hc.actor === actor && notifEnabled() && document.hasFocus?.() !== false) {
      restoreDrawerFocus();
    }
    return;
  }

  if (hasEditors(hc.page)) return leaveEditors(hc.page, () => openNotificationTarget(item));
  let opened = false;
  try {
    if (section === "mcs") {
      opened = await openLinkedMessage(item.project_id, item.mcs_message_id) === true;
    } else if (section === "messages" || section === "tasks") {
      await setScreen("collab", {section, id: item.entity_id,
        onOpened: id => { opened = id === item.entity_id; }});
    } else if (section === "system") {
      opened = await openSystemNews();
    } else if (section === "patient") {
      await openPatient(item.patient_id);
      opened = hc.mode === "patients" && hc.patientView === "unified" && hc.patientIdentity?.patient_id === item.patient_id;
    }
  } catch {
    if (actor === hc.actor) showNotice("通知の詳細を開けませんでした。");
    return;
  }
  if (opened && !item.read && actor === hc.actor) {
    try {
      await markNotificationRead(item.notification_id);
      if (actor === hc.actor) collabChanged();
    } catch (err) {
      if (actor === hc.actor) showNotice(err?.message || "通知の既読を確認できませんでした。");
    }
  }

  // An aggregate browser notification can open the drawer while the app bar is hidden.
  // Check the original control only after the drawer has released its inert siblings.
  function restoreDrawerFocus() {
    const enabled = node => node?.isConnected && !node.disabled && !node.matches(":disabled") && !node.closest("[inert]");
    if (!enabled(opener)) return;
    const view = globalThis.visualViewport;
    const left = view?.offsetLeft ?? 0, top = view?.offsetTop ?? 0;
    const width = view?.width ?? globalThis.innerWidth, height = view?.height ?? globalThis.innerHeight;
    if (width <= 0 || height <= 0) return;
    const right = left + width, bottom = top + height;
    const panel = $("timeline-panel"), skip = $("skip-main");
    const shown = node => {
      if (node.hidden) return false;
      if (node.checkVisibility) {
        if (!node.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})) return false;
      } else if (globalThis.getComputedStyle) {
        if (getComputedStyle(node).visibility !== "visible") return false;
        for (let el = node; el; el = el.parentElement) {
          if (getComputedStyle(el).opacity === "0") return false;
        }
      }
      const box = node.getBoundingClientRect?.();
      if (!box) return true;
      // Leave the main reading position alone, even when only part of it is visible.
      return box.width > 0 && box.height > 0 && (node !== panel ||
        (box.left < right && box.right > left && box.top < bottom && box.bottom > top));
    };
    let target = opener;
    if (!shown(opener)) {
      if (opener !== $("notif-bell")) return;
      target = [$("patient-name"), panel, skip].find(node => enabled(node) && shown(node));
      if (!target) return;
    }
    target.focus({preventScroll: true});
    if (document.activeElement !== target || target === panel) return;
    // The skip button moves on :focus. Reveal a clipped control only after it has focus.
    const box = target.getBoundingClientRect?.();
    if (box && (box.left < left || box.right > right || box.top < top || box.bottom > bottom)) {
      target.scrollIntoView({block: "nearest", inline: target === skip && box.width > width ? "center" : "start"});
    }
  }
}

function notificationHeading(item) {
  // Only remove exact generated prefixes when the same context is visible in
  // the badge or patient label. Keep direct, reply and response-request text.
  let meta = NOTIF_CATEGORIES[item.category] || {label: "通知", tone: "info"};
  let title = item.title || "";
  if (item.entity_type === "tenant_task" && title.startsWith(meta.label + ": ")) title = title.slice(meta.label.length + 2);
  const office = !item.patient_name && item.entity_type === "tenant_message" && ["mention", "message"].includes(item.category);
  if (office || (item.patient_name && ["tenant_task", "tenant_message"].includes(item.entity_type))) {
    const tag = office ? "【テナント内連絡】" : "【" + item.patient_name + "】";
    for (const prefix of ["", "返信: ", "【要返答】", "返信: 【要返答】"]) {
      const lead = prefix + tag;
      if (!title.startsWith(lead) || title.length === lead.length) continue;
      if (office && item.category === "mention") meta = {...meta, label: "事業所内のメンション"};
      title = prefix + title.slice(lead.length);
      break;
    }
  }
  return {meta, title: title || item.title};
}

// Newest first, the earlier notices of one task fold under its latest one. Every notice keeps its own card, so reading,
// hiding and snoozing stay one by one. Other targets are not folded: a reply or an MCS post is content to read, not
// another state of the same thing. Other orders are what the reader asked for and stay flat.
function notificationNodes(list, items, makeCard, {sort, append = false}) {
  const fragment = document.createDocumentFragment(), leads = new Map(), boxes = new Map(), opened = new Set();
  for (const box of list.querySelectorAll(".notif-group")) {
    if (append) boxes.set(box.task, box);
    else if (box.open) opened.add(box.task);
  }
  if (append) for (const card of list.querySelectorAll(".notif-item")) {
    if (card.task && !leads.has(card.task)) leads.set(card.task, card);
  }
  for (const item of items) {
    const card = makeCard(item);
    card.notice = item;
    card.task = sort === "newest" && item.entity_type === "tenant_task" ? item.entity_id : null;
    const lead = card.task && leads.get(card.task);
    if (!lead) {
      if (card.task) leads.set(card.task, card);
      fragment.append(card);
      continue;
    }
    let box = boxes.get(card.task);
    if (!box) {
      box = el("details", null, "hc-details notif-group", {open: opened.has(card.task)}, el("summary"));
      Object.assign(box, {task: card.task, lead});
      boxes.set(card.task, box);
      lead.after(box);
    }
    box.append(card);
  }
  for (const box of boxes.values()) labelNotificationGroup(box);
  return fragment;
}
function labelNotificationGroup(box) {
  const items = [...box.querySelectorAll(".notif-item")].map(card => card.notice);
  const unread = items.filter(item => !item.read), urgent = unread.filter(item => item.severity === "urgent").length;
  const detail = [unread.length && `未読 ${unread.length}件`, urgent && `うち緊急 ${urgent}件`].filter(Boolean).join("・");
  box.firstElementChild.textContent = `同じタスクの通知 ほか ${items.length}件${detail ? `（${detail}）` : ""}`;
}
// After a card leaves the list: the next notice of its task takes the place of a latest one that left.
function settleNotificationGroups(list) {
  for (const box of list.querySelectorAll(".notif-group")) {
    if (box.lead.parentNode !== list) {
      const next = box.querySelector(".notif-item");
      if (next) {box.before(next); box.lead = next;}
    }
    if (box.querySelector(".notif-item")) labelNotificationGroup(box);
    else box.remove();
  }
}

function buildNotificationCard(item, {onChanged = null, onRemovedFromFilter = null, compact = false} = {}) {
  const actor = hc.actor;
  const id = item.notification_id;
  const {meta, title} = notificationHeading(item);
  const card = el("article", null, "notif-item " + (item.read ? "is-read" : "is-unread") + " notif-sev-" + item.severity);
  card.dataset.notificationId = String(id);
  const live = () => actor === hc.actor && actor === item.recipient_staff_id && card.isConnected;
  const timeEl = el("span", notifTime(item.created_at), "notif-time");
  if (item.created_at) timeEl.title = postTime(item.created_at);
  const task = !item.dismissed_at && item.entity_type === "tenant_task" && !item.dedupe_key?.startsWith("task_unassign:")
    ? item.quick_task : null;
  const top = el("span", null, "notif-item-head",
    notificationBadge(item, meta),
    task?.checklist_total === null ? chip("手順を読めません", "warn") : null,
    item.snoozed_active ? chip("後で " + postTime(item.snoozed_until), "planned") : (!item.read ? chip("未読", "info") : null),
    item.patient_name ? feedIdentity("notif-patient", item.patient_name, ledgerIdentity(item.patient_name, item.patient_id)) : null,
    timeEl,
  );
  const text = el("span", title, "notif-item-title");
  const summary = item.summary ? el("span", item.summary, "notif-item-summary") : null;
  const open = el("button", null, "notif-open", {type: "button", title: item.title,
    onclick: () => live() && openNotificationTarget(item, open)},
    top, el("span", null, "notif-copy", text,
      item.visit ? el("span", taskVisitLabel(item.visit), item.visit.status === "cancelled" ? "hc-caution" : "hc-quiet") : null, summary),
    el("span", "を開く", "sr-only"), icon("chevron"));
  const primary = el("div", null, "notif-primary");
  const secondary = el("div", null, "notif-secondary");
  const actions = el("div", null, "notif-item-actions", primary, secondary);
  const status = el("div", null, "notif-item-status", {role: "status"});
  const controls = [];
  let busy = false;
  const canWrite = () => !busy && live() && Number.isSafeInteger(id) && id > 0;
  const run = async (control, write, success) => {
    if (!canWrite()) return;
    busy = true;
    status.replaceChildren();
    const lock = value => {
      for (const node of controls) node.disabled = value;
      card.setAttribute("aria-busy", String(value));
    };
    // Disabled controls drop focus to body in the browser. Park it on the
    // article so a slow response cannot steal it back from a different row.
    if (document.activeElement === control) {
      card.tabIndex = -1;
      card.focus({preventScroll: true});
    }
    lock(true);
    try {
      const saved = await write();
      const list = live() && (card.closest(".notif-group") || card).parentNode;
      if (list) list.notificationRevision = Symbol();
      if (actor === hc.actor) await collabChanged();
      if (live()) success(saved);
    } catch (err) {
      if (!live()) return;
      const review = ["outcome_unknown", "version_conflict", "not_found"].includes(err?.code);
      const message = err?.message || "更新できませんでした。";
      status.replaceChildren(el("span", message));
      if (card.refreshAfterWrite) showNotice(message, "warn");
      if (review) {
        status.append(el("button", "再読み込み", "text-button", {
          type: "button", onclick: () => live() && onChanged?.(),
        }));
      } else {
        if (control.tagName === "SELECT") control.value = "";
        busy = false;
      }
    } finally {
      card.removeAttribute("aria-busy");
      if (!busy) lock(false);
      if (live() && document.activeElement === card && !card.classList.contains("is-leaving")) {
        const target = busy ? status.querySelector("button") || open : control;
        target.focus({preventScroll: true});
      }
      if (card.refreshAfterWrite && live()) card.refreshAfterWrite();
      delete card.refreshAfterWrite;
    }
  };
  const remove = done => {
    const list = card.parentNode;
    const index = [...list.querySelectorAll(".notif-item")].indexOf(card);
    animateRemoveNode(card, focused => {
      done();
      if (focused && actor === hc.actor) focusNotificationAt(list, index);
    });
  };
  const change = () => onRemovedFromFilter ? remove(() => onRemovedFromFilter(item)) : onChanged?.();
  const add = (group, label, hint, write, done, symbol = "") => {
    const button = el("button", null, "text-button" + (symbol ? " notif-symbol" : ""), {type: "button", title: hint},
      symbol ? icon(symbol) : null, el("span", label, symbol ? "sr-only" : ""));
    button.onclick = () => run(button, write, done);
    controls.push(button);
    group.append(button);
    return button;
  };
  if (!item.dismissed_at && item.entity_type === "tenant_message" && item.can_ack === true && item.summary) {
    card.classList.add("can-confirm");
    add(primary, "確認を伝える", "送信者に確認済みと伝える", () => acknowledgeCollab(item.entity_id, id), change)
      .classList.add("notif-ack");
  } else if (task && task.task_id === item.entity_id && Number.isSafeInteger(task.version) && task.version > 0
      && ["open", "in_progress"].includes(task.status)) {
    if (task.checklist_total === 0) card.classList.add("can-confirm");
    const update = next => updateCollabTask(task, {status: next, assignee_staff_id: task.assignee_staff_id || actor}, id);
    if (task.status === "open") add(primary, "着手", "進行中にする", () => update("in_progress"), change);
    if (task.checklist_total === 0) add(primary, "完了", "タスクを完了する", () => update("done"), change);
    else if (task.checklist_total > 0) primary.append(el("button", "手順 " + task.checklist_total + "件", "text-button",
      {type: "button", title: "手順を確認する", onclick: open.onclick}));
  }
  if (item.dismissed_at) {
    add(primary, "一覧に戻す", "この通知を一覧へ戻す", () => undismissNotification(id), () =>
      remove(() => onChanged?.({removed: true})));
  } else {
    if (!item.read && !item.snoozed_active) {
      add(secondary, "既読", "この通知だけを既読にする", () => markNotificationRead(id), saved => {
        if (saved?.updated === 0) onChanged?.();
        else change();
      });
    } else if (item.read && !item.snoozed_active) {
      add(secondary, "未読へ", "この通知を未読に戻す", () => markNotificationUnread(id), () => onChanged?.());
    }

    const snooze = spec => hcPost("notification.snooze", {notification_id: id, ...spec}, {quiet: true,
      verify: data => data?.notification_id === id && (spec.until_ts ? data.snoozed_until === spec.until_ts
        : spec.minutes ? Number.isFinite(data.snoozed_until) && data.snoozed_until > 0 : data.snoozed_until === null)});
    if (item.snoozed_active) {
      add(secondary, "再通知解除", "後で再通知する設定を解除", () => snooze({}), change);
    } else {
      const evening = new Option("今日の夕方（17:00）", "evening");
      const refreshEvening = () => {
        const target = computeSnoozeTarget("evening");
        if (target.until_ts) return target;
        // Offer the fallback only as a new choice, never as the result of choosing 17:00.
        evening.value = "2h";
        evening.textContent = "2時間後";
        return null;
      };
      refreshEvening();
      const select = el("select", null, "notif-snooze-select", {"aria-label": "この通知を後で再通知する", title: "再通知する時間"},
        new Option("後で", ""), new Option("30分後", "30m"), new Option("1時間後", "1h"),
        evening, new Option("3時間後", "3h"), new Option("明日の朝（09:00）", "morning"));
      select.onfocus = () => {
        if (!select.value && evening.value === "evening" && canWrite()) refreshEvening();
      };
      select.onchange = () => {
        const choice = select.value;
        if (!choice || !canWrite()) return;
        const target = choice === "evening" ? refreshEvening() : computeSnoozeTarget(choice);
        if (!target) {
          select.value = "";
          status.replaceChildren(el("span", "17時は選べません。選び直してください。"));
          if (document.activeElement === select || document.activeElement === document.body) {
            status.scrollIntoView?.({block: "nearest", inline: "nearest"});
          }
          return;
        }
        return run(select, () => snooze(target), change);
      };
      controls.push(select);
      secondary.append(select);
    }
  }

  function syncBookmark() {
    const label = item.bookmarked ? "しおりを外す" : "しおりを付ける";
    bookmark.setAttribute("aria-pressed", String(item.bookmarked));
    bookmark.setAttribute("aria-label", label);
    bookmark.title = label;
  }
  function bookmarkSaved(saved) {
    item.bookmarked = saved.bookmarked;
    syncBookmark();
    busy = false;
    onChanged?.({inPlaceBookmark: true, item});
  }
  if (!item.dismissed_at && item.entity_type === "mcs_message" && opsAvailable()) {
    const feedback = el("button", "却下・誤りを報告", "text-button", {type: "button",
      title: "この投稿の判定を理由を付けて却下する、または読み取りの誤りを報告する"});
    feedback.onclick = () => live() && !busy && notificationFeedback(item, feedback, status, {
      onApplied: () => {
        if (live()) onChanged?.();
      },
    }).catch(fail);
    primary.append(feedback);
  }
  const bookmark = add(secondary, "しおり", "しおり", () => toggleItemBookmark("notification", id), bookmarkSaved, "bookmark");
  syncBookmark();
  if (!compact && !item.dismissed_at) add(secondary, "一覧から隠す", "この通知を一覧から隠す", () =>
    hcPost("notification.dismiss", {notification_id: id}, {quiet: true, verify: data =>
      data?.notification_id === id && Number.isFinite(data.dismissed_at) && data.dismissed_at > 0}),
    () => {
      showDismissUndoToast(item, () => onChanged?.());
      remove(() => onChanged?.({removed: true}));
    }, "close");
  card.append(open, actions, status);
  return card;
}

// Reasoned dismissal and error report: the same human commands as the chat cards' 却下 and 誤りを報告.
// The server picks the target from the stored notification and confirms only what it builds again from it;
// the browser only chooses among its options.
// They share the notification operation routes (api/ops/notification-retire.*), told apart by the body.
const FEEDBACK_FIELD_LABELS = {summary: "要約", urgency: "緊急度", meds: "薬", symptoms: "症状", requests: "依頼",
  vitals: "バイタル", patient_context: "患者情報", labs: "検査値", events: "出来事", other: "その他"};
const DISMISS_REASON_LABELS = {false_positive: "誤検知", already_handled: "対応済み", duplicate: "重複",
  out_of_scope: "対象外", other: "その他"};

function feedbackSelect(entries, placeholder) {
  const select = el("select", null, "", {required: true});
  select.append(new Option(placeholder, ""));
  for (const [value, label] of entries) select.append(new Option(label, value));
  return select;
}

async function notificationFeedback(item, button, status, {onApplied = null} = {}) {
  const actor = hc.actor;
  button.disabled = true;
  status.textContent = "対象を確認しています…";
  let options;
  try {
    options = await opsPost("api/ops/notification-retire.preview", {notification_id: item.notification_id});
  } catch (error) {
    status.textContent = `操作の対象を確認できませんでした。${recordError(error.message)}`;
    button.disabled = false;
    return;
  }
  button.disabled = false;
  status.textContent = "";
  if (!button.isConnected) return;
  const choices = [];
  if (options.report) choices.push(["report", "読み取りの誤りを報告"]);
  for (const signal of options.signals || []) choices.push(["dismiss:" + signal.signal_key, `却下：${signal.label}`]);
  if (!choices.length) {
    status.textContent = "この投稿には、却下できる判定も誤りを報告できる読み取り結果も今はありません。";
    return;
  }
  const kind = feedbackSelect(choices, "操作を選んでください");
  if (choices.length === 1) kind.value = choices[0][0];
  const field = feedbackSelect((options.fields || []).map(key => [key, FEEDBACK_FIELD_LABELS[key] || key]), "誤りのある項目を選んでください");
  if (item.category === "mcs_urgent") field.value = "urgency";
  const code = feedbackSelect((options.reason_codes || []).map(key => [key, DISMISS_REASON_LABELS[key] || key]), "却下の理由を選んでください");
  const fieldRow = reviewField("誤りのある項目（報告するとき必須）", field);
  const codeRow = reviewField("却下の理由（却下するとき必須）", code);
  const sync = () => {
    const report = kind.value === "report";
    fieldRow.hidden = !report; field.required = report;
    codeRow.hidden = !kind.value.startsWith("dismiss:"); code.required = !codeRow.hidden;
  };
  kind.onchange = sync;
  sync();
  // The patient and the notification name the target; the server's preview already fixed the exact post.
  const fields = [["患者", item.patient_name || `患者名未取得（MCS ID ${options.project_id}）`], ["通知", item.title],
    ["受信", notifTime(item.created_at)]];
  let draft = "";
  while (button.isConnected) {
    const reason = await reviewAction({title: "却下・誤りを報告", fields,
      controls: [reviewField("操作（必須）", kind), fieldRow, codeRow],
      reason: {label: "理由（必須・記録に残ります）", limit: 2000, value: draft}, accept: "内容を確認"});
    if (!reason || !button.isConnected) return;
    const report = kind.value === "report";
    const body = report
      ? {notification_id: item.notification_id, operation: "report", field: field.value, reason}
      : {notification_id: item.notification_id, operation: "dismiss", signal_key: kind.value.slice(8),
        reason_code: code.value, reason};
    const picked = choices.find(([value]) => value === kind.value)?.[1] || "";
    let revise = false;
    const approve = async ({payload}) => {
      if (payload.reason !== reason || (report ? payload.field !== body.field
          : payload.signal_key !== body.signal_key || payload.reason_code !== body.reason_code)) throw new Error("request_changed");
      const ok = await reviewAction({title: report ? "誤りを報告しますか" : "判定を却下しますか", fields: [...fields,
        ["操作", picked], report ? ["項目", FEEDBACK_FIELD_LABELS[payload.field] || payload.field]
          : ["却下の理由", DISMISS_REASON_LABELS[payload.reason_code] || payload.reason_code], ["理由", payload.reason]],
        description: "記録はこの画面から取り消せません。MCSのチャットには送信しません。",
        accept: report ? "誤りを報告" : "却下する"});
      revise = !ok;
      return ok;
    };
    const result = await recordToday({kind: "notification-retire", body, button, status, approve,
      applied: report ? "誤りを報告済み" : "却下済み", failure: report ? "誤りを報告できませんでした" : "却下できませんでした"});
    if (!revise) {
      if (result?.applied && actor === hc.actor) {
        if (!item.read) {
          try {await markNotificationRead(item.notification_id);} catch {}
        }
        if (actor === hc.actor) {
          await collabChanged();
          onApplied?.(result);
        }
      }
      return result;
    }
    draft = reason;
  }
}

function leaveNotificationPrefs(panel, proceed) {
  const form = panel?.querySelector(".notif-prefs-form");
  if (!form || !hasEditors(form)) return proceed();
  const actor = hc.actor;
  return leaveEditors(form, proceed, {closing: true,
    current: () => actor === hc.actor && panel.querySelector(".notif-prefs-form") === form});
}

function buildNotificationPrefsForm({onSaved = null, signal = null} = {}) {
  const box = el("section", null, "notif-prefs-box", el("h3", "通知設定"));
  const form = el("form", null, "notif-prefs-form");
  const skel = buildLoadingSkeleton(2, {compact: true, label: "通知設定を読み込んでいます…"});
  const status = el("p", "", "hc-quiet", {role: "status"});
  box.append(status, skel, form);

  const toggles = [
    ["mcs_urgent", "緊急のMCS投稿を通知する（あとから緊急と分かった投稿を含む）"],
    ["mcs_posts", "通常のMCS新着投稿を通知する"],
    ["mcs_mine_only", "通常のMCS通知は自分の担当患者（未割当の共通患者を含む）だけにする"],
    ["duty_override", "自分が当番時間帯（事業所の当番設定）のときは担当外のMCS新着も受け取る"],
    ["mentions", "自分宛てのメンション（@氏名・@当番・@全員）と個別連絡を通知する"],
    ["messages", "事業所全体の連絡を通知する"],
    ["tasks", "タスクの割り当て・更新・完了を通知する"],
    ["task_overdue", "期限を過ぎたタスクを通知する"],
    ["browser_notify", "ブラウザのOS通知を使う（患者名や本文は出さず固定件名のみ）"],
  ];

  const formActor = hc.actor;
  const current = () => !signal?.aborted && hc.actor === formActor && box.isConnected;
  api("hc/notification-prefs", {actor: formActor}, {signal}).then(pref => {
    if (!current()) return;
    skel.remove();
    status.textContent = pref.on_duty ? "現在あなたは当番時間帯に入っています。" : "";
    const checks = {};
    const urgentWarn = el(
      "p",
      "緊急のMCS投稿の通知をオフにすると、緊急性の高い投稿を見逃すおそれがあります。",
      "state-note",
      {role: "alert", hidden: Boolean(pref.mcs_urgent)},
    );
    for (const [key, label] of toggles) {
      const input = el("input", null, "", {type: "checkbox", name: key, checked: Boolean(pref[key])});
      checks[key] = input;
      form.append(el("label", null, "notif-pref-row", input, el("span", label)));
      if (key === "mcs_urgent") {
        input.addEventListener("change", () => {urgentWarn.hidden = input.checked;});
        form.append(urgentWarn);
      }
    }
    const quietStart = el("input", null, "", {type: "time", name: "quiet_start", value: pref.quiet_start || ""});
    const quietEnd = el("input", null, "", {type: "time", name: "quiet_end", value: pref.quiet_end || ""});
    const quietWrap = el("div", null, "notif-quiet-row",
      el("span", "静音時間（緊急以外は画面のお知らせとOS通知を出さない）", "notif-quiet-label"),
      el("div", null, "notif-quiet-inputs",
        el("label", null, "", el("span", "開始", "sr-only"), quietStart),
        el("span", "〜"),
        el("label", null, "", el("span", "終了", "sr-only"), quietEnd),
        el("button", "クリア", "text-button", {type: "button", onclick: () => {
          quietStart.value = quietEnd.value = "";
          quietStart.dispatchEvent(new Event("input", {bubbles: true}));
          draft?.compare();
        }}),
      ),
    );
    const permNote = el("p", "", "hc-quiet");
    if (globalThis.Notification) {
      const perm = Notification.permission;
      permNote.textContent = perm === "granted"
        ? "ブラウザの通知許可は有効です（OS通知には患者名や本文を含めません）。"
        : perm === "denied"
          ? "ブラウザ側で通知がブロックされています。ブラウザのサイト設定から許可してください。"
          : "OS通知をオンにして保存すると、ブラウザの通知許可を求めます。";
    } else {
      permNote.textContent = "このブラウザではOS通知を利用できません。画面内の通知は引き続き届きます。";
    }
    const save = el("button", null, "button button-primary", el("span", "設定を保存"), {type: "submit"});
    form.append(quietWrap, permNote, el("div", null, "notif-pref-actions", save));
    let saved = false;
    const reflectDraft = dirty => {
      // Returning to the previous value is still an edit while the new one is in flight.
      if (!dirty && form.getAttribute("aria-busy") === "true") trackEditor(form, true, "通知設定");
      if (saved) status.textContent = dirty ?
        "未保存の変更があります。もう一度「設定を保存」を押してください。" : "通知設定を保存しました。";
    };
    const draft = typeof guardForm === "function" ? guardForm(form, "通知設定", reflectDraft) : null;
    if (draft) bindEditorDraft(form, ["notificationQuietHoursEdit", formActor, pref.version]);

    form.onsubmit = async event => {
      event.preventDefault();
      if (save.disabled || !current()) return;
      setButtonBusy(save, true, "保存中…");
      saved = false;
      status.textContent = "保存しています…";
      try {
        if (checks.browser_notify.checked && globalThis.Notification && Notification.permission === "default") {
          const granted = await Notification.requestPermission();
          if (!current()) return;
          if (granted !== "granted") {
            checks.browser_notify.checked = false;
            draft?.compare();
            permNote.textContent = "ブラウザの通知が許可されなかったため、OS通知のチェックを外しました。";
          }
        }
        const values = {quiet_start: quietStart.value, quiet_end: quietEnd.value};
        for (const [key] of toggles) values[key] = checks[key].checked;
        const acknowledge = draft?.captureSubmitted();
        form.setAttribute("aria-busy", "true");
        try {await hcPost("notification-prefs.update", {values}, {quiet: true});}
        finally {form.removeAttribute("aria-busy");}
        if (hc.actor !== formActor) return;
        if (current()) {
          saved = true;
          if (acknowledge) acknowledge();
          else reflectDraft(false);
          if (draft && quietStart.value === values.quiet_start && quietEnd.value === values.quiet_end) clearEditorDraft(form);
        }
        notifState.pollEtag = "";
        broadcastNotifSync();
        await pollNotifications({force: true});
        if (current() && !form.dataset.unsaved) onSaved?.();
      } catch (err) {
        if (current()) {
          draft?.compare();
          status.textContent = err.message || "保存できませんでした。静音時間は開始と終了の両方を指定してください。";
        }
      } finally {
        setButtonBusy(save, false);
      }
    };
  }).catch(() => {
    if (!current()) return;
    skel.remove();
    status.textContent = "通知設定を読み込めませんでした。";
  });
  return box;
}

function emptyNotificationMessage(mode, narrowed, detail = "") {
  if (narrowed) return "条件に合う通知はありません。";
  return {
    unread: "未読の通知はありません。",
    snoozed: "スヌーズ（後で再通知）中の通知はありません。",
    bookmarked: "しおりを付けた通知はありません。",
    dismissed: "非表示にした通知はありません。",
    all: "通知はまだありません。" + detail,
  }[mode] || "通知はありません。";
}

function emptyDrawerMessage() {
  return emptyNotificationMessage(notifState.drawerFilter, notifState.category || notifState.severity || notifState.query.trim());
}

function notificationMoreButton(sort, load) {
  const label = sort === "newest" ? "過去の通知をさらに表示" : "続きの通知を表示";
  const button = el("button", null, "load-more", el("span", label), {type: "button"});
  button.onclick = async () => {
    if (button.disabled || !button.isConnected) return;
    const finishFocus = document.activeElement === button && watchActionFocus(button);
    let next, follow;
    try {
      setButtonBusy(button, true, "読み込み中…");
      next = await load({append: true, moreBtn: button});
    } finally {
      follow = finishFocus && finishFocus();
      if (button.isConnected && button.onclick) setButtonBusy(button, false);
    }
    if (!follow || !button.onclick) return;
    const target = next || button;
    if (target.isConnected) target.focus();
  };
  return button;
}

function appendNotifications(list, moreBtn, items, makeCard, sort, next) {
  list.notificationExpanded = true;
  moreBtn.remove();
  let first;
  const nodes = notificationNodes(list, items, item => {
    const card = makeCard(item);
    first ||= card;
    return card;
  }, {sort, append: true});
  list.append(nodes, ...(next ? [next] : []));
  const group = first?.closest(".notif-group");
  if (group && !group.open) return group.querySelector("summary");
  return first?.querySelector(".notif-open") || next || list.lastElementChild?.querySelector(".notif-open");
}

function syncDrawerHeaderChips() {
  const drawer = $("notif-drawer");
  if (!drawer) return;
  const bar = drawer.querySelector(".notif-drawer-bar");
  if (!bar) return;
  const labels = {
    unread: `未読${notifState.unreadTotal ? ` ${notifState.unreadTotal}` : ""}`,
    snoozed: `後で${notifState.snoozedTotal ? ` ${notifState.snoozedTotal}` : ""}`,
    bookmarked: "しおり",
    dismissed: "非表示",
    all: "すべて",
  };
  for (const btn of bar.querySelectorAll("button")) {
    const key = btn.dataset?.filterKey;
    if (key && labels[key]) btn.textContent = labels[key];
    if (btn.dataset?.action === "read-all" && notifState.unreadTotal <= 0) btn.disabled = true;
  }
  const pin = drawer.querySelector(".notif-urgent-pin");
  if (pin) syncUrgentPin(pin, {unread: notifState.drawerFilter === "unread", urgent: notifState.unreadUrgent,
    newest: notifState.sort === "newest",
    narrowed: Boolean(notifState.category || notifState.severity || notifState.query.trim() ||
      drawer.querySelector(".notif-drawer-list")?.waitingForQuery)});
}

// Unread urgent notifications do not sink under newer ordinary ones: on the unread list in newest-first order a fixed
// line names how many there are and puts them first. The count covers every category, so it hides while the list is
// narrowed. Newest-first stays the default because "すべて既読" only works on the unnarrowed newest-first list.
function urgentPin(showFirst) {
  const pin = el("p", null, "state-note notif-urgent-pin", {hidden: true});
  pin.showFirst = showFirst;
  return pin;
}
function syncUrgentPin(pin, {unread, urgent, newest, narrowed}) {
  const count = Number(urgent) || 0;
  pin.hidden = !(unread && newest && !narrowed && count > 0);
  if (pin.hidden) {pin.replaceChildren(); return;}
  pin.replaceChildren(chip(`未読の緊急 ${count}件`, "warn"), " ",
    el("button", "緊急を先に表示", "text-button", {type: "button", onclick: () => pin.showFirst()}));
}

async function loadNotifDrawer({append = false, moreBtn = null} = {}) {
  const drawer = $("notif-drawer");
  if (!drawer || !notifState.open || !notifEnabled()) return;
  const list = drawer.querySelector(".notif-drawer-list");
  if (!list || list.waitingForQuery) return;
  if (append && (!notifState.nextBefore || !list.contains(moreBtn))) return;
  const revision = list.notificationRevision;
  if (deferNotificationRefresh(list, loadNotifDrawer, revision)) return;
  const actor = hc.actor;
  const {signal, current} = notifDrawerReads.begin(() => notifState.open && hc.actor === actor && list.isConnected);
  const bulk = drawer.querySelector(".notif-bulk");
  let progressBar = null;
  if (!append) {
    bulk?.bindPage(notifState.drawerFilter, notifState.category);
    // Only a successful first page may offer a continuation for its own filters.
    notifState.nextBefore = null;
    progressBar = beginNotificationRefresh(list, true);
  }
  try {
    const result = await notificationPage(list, {actor, mode: notifState.drawerFilter, limit: 30, current, signal,
      category: notifState.category, severity: notifState.severity, query: notifState.query, sort: notifState.sort,
      before: append && notifState.nextBefore, previous: notifState.items});
    progressBar?.remove();
    if (!result || !current()) return;
    if (deferNotificationRefresh(list, loadNotifDrawer, revision)) return;
    const {data, items, newlyAdded, cursor} = result;
    notifState.items = items;
    notifState.nextBefore = cursor;
    notifState.unreadTotal = Number(data.unread_total || 0);
    notifState.unreadUrgent = Number(data.unread_urgent || 0);
    notifState.snoozedTotal = Number(data.snoozed_total || 0);
    notifState.bookmarkedTotal = Number(data.bookmarked_total || 0);
    if (!append) bulk?.bindPage(notifState.drawerFilter, notifState.category, data);
    notifState.pollEtag = "";
    updateBellBadge();
    syncDrawerHeaderChips();
    if (!notifState.items.length) {
      replaceNotifications(list, [el("p", emptyDrawerMessage(), "empty")]);
      return;
    }
    const handleRemovedFromFilter = removedItem => {
      if (!list.isConnected || actor !== hc.actor || !notifState.items.includes(removedItem)) return;
      notifState.items = notifState.items.filter(i => i !== removedItem);
      bulk?.restrictTo(notifState.items[0]);
      syncDrawerHeaderChips();
      settleNotificationGroups(list);
      if (!list.querySelectorAll(".notif-item").length) {
        if (notifState.nextBefore) {
          notifState.nextBefore = null;
          loadNotifDrawer();
        } else {
          list.replaceChildren(el("p", emptyDrawerMessage(), "empty"));
        }
      }
    };
    const leavesFilter = notifState.drawerFilter === "unread" || notifState.drawerFilter === "snoozed";
    const makeDrawerCard = item => buildNotificationCard(item, {
      compact: true,
      onRemovedFromFilter: leavesFilter ? handleRemovedFromFilter : null,
      onChanged: info => {
        if (info?.removed) {
          handleRemovedFromFilter(item);
          return;
        }
        if (info?.inPlaceBookmark) {
          if (notifState.drawerFilter === "bookmarked" && !info.item.bookmarked) loadNotifDrawer();
          else syncDrawerHeaderChips();
          return;
        }
        loadNotifDrawer();
      },
    });
    const nextBtn = notifState.nextBefore ? notificationMoreButton(notifState.sort, loadNotifDrawer) : null;
    if (append && list.querySelector(".notif-item")) {
      return appendNotifications(list, moreBtn, newlyAdded, makeDrawerCard, notifState.sort, nextBtn);
    }
    const cards = [notificationNodes(list, notifState.items, makeDrawerCard, {sort: notifState.sort})];
    if (nextBtn) cards.push(nextBtn);
    replaceNotifications(list, cards);
  } catch {
    progressBar?.remove();
    if (!current()) return;
    if (deferNotificationRefresh(list, loadNotifDrawer, revision)) return;
    if (append) {
      if (typeof showNotice === "function") showNotice("通知の続きを読み込めませんでした。もう一度お試しください。", "warn");
    } else {
      list.replaceChildren(notificationReadProblem(() => loadNotifDrawer()));
    }
  }
}

function renderNotifDrawer() {
  const drawer = $("notif-drawer");
  if (!drawer) return;
  // The list and settings redraw independently of live alerts and their dismissal timers.
  const page = drawer.querySelector(".notif-drawer-page") || el("div", null, "notif-drawer-page");
  if (!page.parentNode) drawer.prepend(page);
  const closeBtn = el("button", null, "text-button notif-close", icon("close"), el("span", "閉じる"), {type: "button"});
  closeBtn.onclick = () => closeNotifDrawer(true);
  const headTitle = el("div", null, "notif-drawer-title-group",
    el("h2", "通知", null, {id: "notif-drawer-title", tabIndex: -1}),
    notifState.onDuty ? chip("当番中", "info") : null,
    notifState.quietActive ? chip("静音中", "muted") : null,
  );
  const head = el("div", null, "notif-drawer-head",
    headTitle,
    el("div", null, "notif-drawer-head-actions",
      el("button", null, "text-button", icon("sliders"), el("span", notifState.showSettings ? "一覧へ" : "設定"), {
        type: "button",
        onclick: () => leaveNotificationPrefs(drawer, () => {
          notifState.showSettings = !notifState.showSettings;
          renderNotifDrawer();
        }),
      }),
      closeBtn,
    ),
  );

  if (notifState.showSettings) {
    const {signal} = notifDrawerReads.begin();
    notifState.items = [];
    notifState.nextBefore = null;
    const body = el("div", null, "notif-drawer-body", buildNotificationPrefsForm({signal}));
    page.replaceChildren(head, body);
    if (signal) globalThis.addEventListener?.("resize", () => {
      const active = document.activeElement;
      if (body.contains(active)) active.scrollIntoView({block: "nearest", inline: "nearest"});
    }, {signal});
    return;
  }

  const filterChips = el("div", null, "chips");
  for (const [key, label] of [
    ["unread", `未読${notifState.unreadTotal ? ` ${notifState.unreadTotal}` : ""}`],
    ["snoozed", `後で${notifState.snoozedTotal ? ` ${notifState.snoozedTotal}` : ""}`],
    ["bookmarked", "しおり"],
    ["dismissed", "非表示"],
    ["all", "すべて"],
  ]) {
    const fBtn = el("button", label, notifState.drawerFilter === key ? "chip chip-info" : "chip chip-muted", {
      type: "button", "aria-pressed": String(notifState.drawerFilter === key),
      onclick: () => {
        if (notifState.drawerFilter === key) return;
        notifState.drawerFilter = key;
        resetPage();
        for (const sibling of filterChips.querySelectorAll("button")) {
          const active = sibling.dataset?.filterKey === key;
          sibling.className = active ? "chip chip-info" : "chip chip-muted";
          sibling.setAttribute("aria-pressed", String(active));
        }
        loadNotifDrawer();
      },
    });
    fBtn.dataset.filterKey = key;
    filterChips.append(fBtn);
  }
  const readAllBtn = notificationReadAllButton(() => loadNotifDrawer(),
    () => notifState.sort !== "newest" || Boolean(notifState.severity) || Boolean(notifState.query.trim()));
  const searchInput = el("input", null, "notif-drawer-search", {
    type: "search", placeholder: "通知を検索…", value: notifState.query, "aria-label": "通知を検索",
  });
  // Retire old cards and their read-all boundary immediately, even during the debounce.
  function resetPage() {
    clearNotifDrawerPage();
    list.notificationExpanded = false;
    readAllBtn.bindPage(notifState.drawerFilter, notifState.category);
    syncFilters();
    list.replaceChildren();
    syncDrawerHeaderChips();
  }
  function waitForQuery() {
    list.waitingForQuery = true;
    resetPage();
  }
  searchInput.addEventListener("compositionstart", waitForQuery);
  searchInput.addEventListener("input", waitForQuery);
  const flush = bindDebouncedSearch(searchInput, () => list.waitingForQuery ? null : notifState.query, query => {
    list.waitingForQuery = false;
    notifState.query = query;
    syncFilters();
    loadNotifDrawer();
  }, {enabled: () => notifState.open && drawer.contains(searchInput)});
  const filters = notificationFilters(notifState.severity, notifState.sort, (severity, sort) => {
    notifState.severity = severity;
    notifState.sort = sort;
    resetPage();
    loadNotifDrawer();
  });
  const {sevSelect, sortSelect} = filters;
  const label = el("span");
  const toggle = el("summary", null, "text-button", icon("search"), label, icon("chevron"));
  const clear = el("button", "条件を解除", "text-button", {type: "button", onclick: () => {
    if (flush.composing()) return;
    flush.cancel();
    list.waitingForQuery = false;
    searchInput.value = notifState.query = "";
    sevSelect.value = "";
    sortSelect.value = "newest";
    sortSelect.onchange();
    tools.open = false;
    toggle.focus();
  }});
  const controlsBar = el("div", null, "notif-drawer-controls", searchInput, sevSelect, sortSelect,
    filters.hint, clear);
  const tools = el("details", null, "notif-filter-tools", toggle, controlsBar);
  function syncFilters() {
    const applied = filters.labels(searchInput.value);
    label.textContent = applied.length ? applied.join("・") : "検索・絞り込み";
    toggle.setAttribute("aria-label", applied.length ? "検索・絞り込み　" + label.textContent : label.textContent);
    filters.hint.hidden = !applied.length || !["all", "unread"].includes(notifState.drawerFilter);
    clear.hidden = !applied.length;
  }
  syncFilters();
  const bar = el("div", null, "notif-drawer-bar", filterChips, tools, readAllBtn);
  const pin = urgentPin(() => {
    sortSelect.value = "severity";
    sortSelect.onchange();
    (tools.open ? sortSelect : toggle).focus({preventScroll: true});
  });
  const list = el("div", null, "notif-drawer-list");
  const foot = el("div", null, "notif-drawer-foot",
    el("button", "通知一覧", "button button-primary", {
      type: "button",
      onclick: () => {closeNotifDrawer(); setScreen("collab", {section: "notifications", focusTab: true});},
    }),
    el("button", "連絡を書く", "button", {
      type: "button",
      onclick: () => {closeNotifDrawer(true); openQuickMessageDialog();},
    }),
    el("button", "タスク作成", "button", {
      type: "button",
      onclick: () => {closeNotifDrawer(true); openQuickTaskDialog();},
    }),
  );
  page.replaceChildren(head, bar, pin, list, foot);
  loadNotifDrawer();
}

function openNotifDrawer(opener = null) {
  const drawer = $("notif-drawer");
  if (!drawer || !notifEnabled()) return;
  notifState.open = true;
  notifState.showSettings = false;
  notifState.nextBefore = null;
  notifState.opener = opener || document.activeElement;
  drawer.hidden = false;
  const stack = $("notif-toasts");
  if (stack && !drawer.contains(stack)) drawer.append(stack);
  setModal(drawer, true);
  $("notif-bell")?.setAttribute("aria-expanded", "true");
  renderNotifDrawer();
  drawer.querySelector("#notif-drawer-title")?.focus({preventScroll: true});
}

function closeNotifDrawer(restoreFocus = false) {
  return leaveNotificationPrefs($("notif-drawer"), () => dismissNotifDrawer(restoreFocus));
}
// A session or operator change must always remove the previous operator's settings.
function dismissNotifDrawer(restoreFocus = false) {
  const drawer = $("notif-drawer");
  if (!drawer) return;
  notifState.open = false;
  clearNotifDrawerPage();
  setModal(drawer, false);
  const stack = $("notif-toasts");
  if (stack && drawer.contains(stack)) document.body.append(stack);
  drawer.hidden = true;
  drawer.replaceChildren();
  $("notif-bell")?.setAttribute("aria-expanded", "false");
  if (restoreFocus && notifState.opener?.isConnected) {
    notifState.opener.focus({preventScroll: true});
  }
}

// Capture-phase Escape closes only the open notification drawer without tearing down background panels.
document.addEventListener?.("keydown", event => {
  if (event.key === "Escape" && notifState.open && !event.defaultPrevented && !event.isComposing && event.keyCode !== 229) {
    if (event.target?.closest?.("dialog")) return;
    // Allow an active @mention suggestion popup inside the drawer (if any) to close first.
    if ([...(event.target?.parentNode?.querySelectorAll?.(".mention-suggest") || [])].some(n => !n.hidden)) return;
    event.preventDefault();
    event.stopImmediatePropagation?.();
    const filters = $("notif-drawer")?.querySelector(".notif-filter-tools");
    if (filters?.open) {
      filters.open = false;
      filters.querySelector("summary").focus();
      return;
    }
    closeNotifDrawer(true);
  }
}, true);
document.addEventListener?.("pointerdown", event => {
  if (!notifState.open || event.target?.closest?.("dialog")) return;
  const drawer = $("notif-drawer"), bell = $("notif-bell");
  if (drawer?.contains(event.target) || bell?.contains(event.target)) return;
  closeNotifDrawer(false);
});

// ---------- Staff options and actions on the MCS timeline ----------

function activeStaffOptions() {
  return (hc.staff || []).filter(s => s.active);
}

// The one ledger patient a post's room belongs to, from the links this screen already read. A facility's shared room, a
// link that is not in use and a patient outside the current scope give none: names are never compared.
function postLedgerPatient(projectId) {
  const links = (hc.people || []).filter(row => row.patient_id != null && channelIds(row).includes(projectId))
    .map(row => ({id: row.patient_id, kind: row.link_kind, state: row.mcs_state}));
  const people = typeof chatPeopleCache !== "undefined" && chatPeopleCache?.sig === chatScopeSig() ? chatPeopleCache.map : null;
  for (const [id, row] of people || []) if (row.project === projectId) links.push({id, kind: row.linkKind, state: row.state});
  if (links.some(link => link.kind !== "patient_room" || link.state !== "in_scope")) return null;
  const ids = new Set(links.map(link => link.id));
  const [id] = ids;
  return ids.size === 1 && scopeAllowsPatient(id) ? id : null;
}

// Hook for MCS timeline post cards: one-click tenant message or task assignment linked to the post.
function postCollabButtons(row, room) {
  if (!notifEnabled() || !row?.message_id) return null;
  // The paired channel's first room may not own this post. Quote its original MCS id.
  const projectId = row.project_id || room?.project_id || state.project;
  if (!projectId) return null;
  const patient = postPatient(row, room);
  const patientName = patient?.heading || patient?.patient_name || "";
  // The reference is local to the dialog. Do not copy patient text into a shared title.
  const source = () => postOriginal(row, postBody(row), true);
  const wrap = el("span", null, "post-collab-actions");
  // The post can arrive before the patient links. Only the action needs to wait.
  const withPatient = open => async () => {
    const reading = hc.peopleRead;
    if (!reading) return open(postLedgerPatient(projectId));
    if (wrap.getAttribute("aria-busy") === "true") return;
    const valid = careScopeGuard(), view = hc.view, request = hc.request, focus = document.activeElement;
    const note = el("span", "患者を照合中…", "hc-quiet", {role: "status"});
    wrap.append(note);
    wrap.setAttribute("aria-busy", "true");
    let loaded = false;
    try {await reading; loaded = true;}
    catch { /* The directory shows the read error. Never suggest a patient from a stale list. */ }
    finally {wrap.removeAttribute("aria-busy"); note.remove();}
    if (!wrap.isConnected || !valid() || view !== hc.view || request !== hc.request ||
        focus !== document.activeElement || !notifEnabled()) return;
    return open(loaded ? postLedgerPatient(projectId) : null);
  };
  const msgBtn = el("button", null, "text-button", icon("chat"), el("span", "事業所内で連絡"), {
    type: "button",
    title: "このMCS投稿について事業所内で連絡する",
    onclick: withPatient(suggestedPatientId => openQuickMessageDialog({
      channel: "patient",
      projectId,
      mcsMessageId: row.message_id,
      patientName,
      suggestedPatientId,
      source,
      defaultTitle: row.body_text ? `MCS投稿 #${row.message_id} の確認` : "",
    })),
  });
  const taskBtn = el("button", null, "text-button", icon("task"), el("span", "タスク化"), {
    type: "button",
    title: "このMCS投稿からタスクを割り当てる",
    onclick: withPatient(suggestedPatientId => openQuickTaskDialog({
      projectId,
      mcsMessageId: row.message_id,
      patientName,
      suggestedPatientId,
      source,
      defaultTitle: `MCS投稿 #${row.message_id} への対応`,
    })),
  });
  wrap.append(msgBtn, taskBtn);
  return wrap;
}
state.onPollNotifications = (...args) => pollNotifications(...args);
hcNav.startNotificationCenter = (...args) => startNotificationCenter(...args);
hcNav.notifUnread = () => notifState.actor === hc.actor && notifState.unreadTotal;
