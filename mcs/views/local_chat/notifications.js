"use strict";
// Real-time local tenant notification center: bell badge, ETag-304 polling with queued-force retry,
// cross-tab sync, snooze reminders, bookmarks, non-PHI browser notifications, accessible toast stack,
// skeleton/revalidation loading primitives, @mention autocomplete, templates, and quick compose dialogs.
const NOTIF_CATEGORIES = {
  mcs_urgent: {label: "緊急MCS", tone: "warn"},
  mcs_post: {label: "MCS受信", tone: "planned"},
  mention: {label: "メンション", tone: "warn"},
  message: {label: "テナント内連絡", tone: "info"},
  task_assigned: {label: "タスク割当", tone: "planned"},
  task_overdue: {label: "期限超過", tone: "warn"},
  task_updated: {label: "タスク更新", tone: "muted"},
  task_completed: {label: "タスク完了", tone: "done"},
  handover: {label: "引き継ぎ", tone: "info"},
};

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
const NOTIF_MAX_BACKOFF_MS = 180000;
const NOTIF_TAB_DEDUP_MS = 12000;
let baseDocTitle = "";

const notifState = {
  actor: null,
  initialized: false,
  latestId: 0,
  listLatestId: 0,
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
  drawerFilter: "unread", // "unread" | "snoozed" | "bookmarked" | "all"
  category: "",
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

function getBaseDocTitle() {
  if (baseDocTitle) return baseDocTitle;
  if (typeof document.title === "string" && document.title) {
    baseDocTitle = document.title.replace(/^\(\d+\+?\)\s*/, "");
    return baseDocTitle;
  }
  return "Hermes MCS";
}

function notifEnabled() {
  return Boolean(hc.enabled && hc.actor && !hc.readOnly && (typeof closingSession === "undefined" || !closingSession));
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
  if (globalThis.setTimeout) {
    setTimeout(() => {
      if (node.parentNode) node.remove();
      onRemoved?.();
    }, 160);
  } else {
    node.remove();
    onRemoved?.();
  }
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
  if (busy) {
    btn.disabled = true;
    btn.classList.add("is-loading");
    btn.setAttribute("aria-busy", "true");
    if (!btn.querySelector?.(".btn-spinner")) {
      btn.prepend(el("span", null, "btn-spinner", {"aria-hidden": "true"}));
    }
    if (busyLabel) {
      const textNode = [...(btn.children || [])].find(
        n => n.tagName === "span" && !(n.className || "").split(" ").includes("btn-spinner"),
      );
      if (textNode) {
        btn.dataset.origLabel = textNode.textContent;
        textNode.textContent = busyLabel;
      } else if (!btn.children?.length || btn.children.length === 1) {
        btn.dataset.origText = btn.textContent;
      }
    }
  } else {
    btn.disabled = false;
    btn.classList.remove("is-loading");
    btn.removeAttribute("aria-busy");
    btn.querySelector?.(".btn-spinner")?.remove();
    if (btn.dataset?.origLabel) {
      const textNode = [...(btn.children || [])].find(n => n.tagName === "span");
      if (textNode) textNode.textContent = btn.dataset.origLabel;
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

function buildMentionCandidates(query) {
  const q = String(query || "").trim().toLowerCase();
  const base = [
    {token: "@当番", sub: "現在当番中の職員へ通知"},
    {token: "@全員", sub: "在籍職員全員へ通知"},
    ...activeStaffOptions()
      .filter(s => s.staff_id !== hc.actor)
      .map(s => ({token: `@${s.name}`, sub: s.kana || "在籍職員", search: `${s.name} ${s.kana || ""}`.toLowerCase()})),
  ];
  if (!q) return base.slice(0, 7);
  return base.filter(item => {
    const hay = item.search || `${item.token} ${item.sub}`.toLowerCase();
    return hay.includes(q) || item.token.slice(1).toLowerCase().includes(q);
  }).slice(0, 7);
}

// Inline @mention autocomplete popup attached to a textarea wrapper.
function attachMentionAutocomplete(textarea) {
  const host = el("div", null, "mention-autocomplete-wrap");
  const popup = el("div", null, "mention-suggest", {role: "listbox", "aria-label": "メンション候補", hidden: true});
  let items = [];
  let activeIndex = 0;
  let matchStart = -1;
  let matchEnd = -1;

  const closePopup = () => {
    popup.hidden = true;
    popup.replaceChildren();
    items = [];
    matchStart = -1;
    matchEnd = -1;
  };

  const applyChoice = idx => {
    const picked = items[idx];
    if (!picked || matchStart < 0) return false;
    const val = textarea.value || "";
    const curPos = typeof textarea.selectionStart === "number" ? textarea.selectionStart : val.length;
    if (curPos !== matchEnd) {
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
    return true;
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
          type: "button",
          role: "option",
          "aria-selected": String(idx === activeIndex),
        },
      );
      opt.addEventListener("pointerdown", ev => {
        ev.preventDefault();
        applyChoice(idx);
      });
      opt.onclick = ev => {
        ev.preventDefault();
        applyChoice(idx);
      };
      return opt;
    }));
    popup.hidden = false;
  };

  const inspectCaret = () => {
    const val = textarea.value || "";
    const pos = typeof textarea.selectionStart === "number" ? textarea.selectionStart : val.length;
    const before = val.slice(0, pos);
    const m = before.match(/(?:^|\s)([@＠]([^\s@＠]{0,24}))$/);
    if (!m) {
      closePopup();
      return;
    }
    const rawToken = m[1];
    const query = m[2] || "";
    matchStart = pos - rawToken.length;
    matchEnd = pos;
    items = buildMentionCandidates(query);
    activeIndex = 0;
    renderPopup();
  };

  textarea.addEventListener("input", event => {
    if (event?.isComposing) return;
    inspectCaret();
  });
  textarea.addEventListener("compositionend", inspectCaret);
  textarea.addEventListener("click", inspectCaret);
  textarea.addEventListener("select", inspectCaret);
  textarea.addEventListener("keydown", event => {
    if (popup.hidden || !items.length || event.isComposing) return;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      activeIndex = (activeIndex + 1) % items.length;
      renderPopup();
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      activeIndex = (activeIndex - 1 + items.length) % items.length;
      renderPopup();
    } else if ((event.key === "Enter" && !event.metaKey && !event.ctrlKey) || event.key === "Tab") {
      const val = textarea.value || "";
      const curPos = typeof textarea.selectionStart === "number" ? textarea.selectionStart : val.length;
      if (curPos !== matchEnd) {
        closePopup();
        return;
      }
      event.preventDefault();
      applyChoice(activeIndex);
    } else if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation?.();
      closePopup();
    }
  });
  textarea.addEventListener("blur", () => {
    if (globalThis.setTimeout) setTimeout(closePopup, 140);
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

function mentionQuickBar(textarea) {
  const bar = el("div", null, "collab-quick-tokens", el("span", "宛先挿入:", "hc-quiet"));
  for (const token of ["@当番", "@全員"]) {
    bar.append(el("button", token, "chip chip-info", {
      type: "button",
      title: token === "@当番" ? "現在当番中の職員をメンション" : "在籍職員全員をメンション",
      onclick: () => insertAtCursor(textarea, token),
    }));
  }
  for (const s of activeStaffOptions().slice(0, 8)) {
    if (s.staff_id === hc.actor) continue;
    bar.append(el("button", `@${s.name}`, "chip chip-muted", {
      type: "button",
      onclick: () => insertAtCursor(textarea, `@${s.name}`),
    }));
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
  if (typeof updateCollabNavBadge === "function") updateCollabNavBadge();
}

function showBrowserNotification(item) {
  if (!notifState.browserNotify || !globalThis.Notification) return;
  if (Notification.permission !== "granted") return;
  if (notifState.quietActive && item.severity !== "urgent") return;
  // Strictly non-PHI title and generic body: never expose patient names or post content on OS lock screens.
  const title = item.os_title || "新しい通知があります";
  try {
    const notice = new Notification(title, {
      body: "クリックして Hermes MCS のローカル画面を開きます。",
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
      body: "クリックして Hermes MCS の通知一覧を開きます。",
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

function showNotifToast(item) {
  const stack = $("notif-toasts");
  if (!stack) return;
  if (notifState.quietActive && item.severity !== "urgent") return;
  const meta = NOTIF_CATEGORIES[item.category] || {label: "通知", tone: "info"};
  const toast = el("div", null, `notif-toast notif-sev-${item.severity}`, {role: "status"});
  const head = el("div", null, "notif-toast-head",
    chip(meta.label, meta.tone),
    item.snoozed_due ? chip("リマインド", "info") : null,
    el("span", notifTime(item.created_at), "notif-time"),
  );
  const close = el("button", null, "notif-toast-close", icon("close"), {
    type: "button", "aria-label": "通知トーストを閉じる",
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
    toast.classList.add("leaving");
    setTimeout(() => toast.remove(), 180);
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
  body.onclick = () => {dismissToast(); openNotificationTarget(item);};
  head.append(close);
  toast.append(head, body);
  stack.prepend(toast);
  while (stack.children.length > 3) stack.lastElementChild.remove();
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
    // Pause completely when hidden unless this browser can actually emit OS notifications.
    if (!canDeliverBackgroundOsAlert()) return null;
    return saveData ? Math.round(NOTIF_BG_OS_MS * 1.5) : NOTIF_BG_OS_MS;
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
  notifState.timer = setTimeout(() => {
    notifState.timer = null;
    pollNotifications();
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
  notifState.actor = actor;
  notifState.initialized = true;
  const reportedLatest = Number(data.latest_id || 0);
  if (!preserveDeliveryCursor) {
    notifState.latestId = reportedLatest;
    notifState.lastSyncedAt = Date.now();
  }
  notifState.listLatestId = Math.max(notifState.listLatestId, reportedLatest);
  notifState.unreadTotal = Number(data.unread_total || 0);
  notifState.unreadUrgent = Number(data.unread_urgent || 0);
  notifState.snoozedTotal = Number(data.snoozed_total || 0);
  notifState.bookmarkedTotal = Number(data.bookmarked_total || 0);
  notifState.byCategory = data.unread_by_category || {};
  notifState.onDuty = Boolean(data.on_duty);
  notifState.quietActive = Boolean(data.quiet_active);
  notifState.browserNotify = Boolean(data.browser_notify);
  updateBellBadge();
}

async function pollNotifications({force = false} = {}) {
  if (!notifEnabled()) return;
  if (isRemoteOffline()) {
    clearNotifPollTimer();
    return;
  }
  // Never consume server-side due snoozes from a hidden tab that cannot emit OS alerts.
  if (document.hidden && !canDeliverBackgroundOsAlert() && !(force && !notifState.initialized)) {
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
    if (!wasInit) query.initial = "1";
    const data = await api(
      "hc/notifications.poll",
      query,
      {
        ifNoneMatch: wasInit ? notifState.pollEtag : "",
        onEtag: tag => {notifState.pollEtag = tag || "";},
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
    applyPollSummary(actor, data);
    const incoming = Array.isArray(data.new_items) ? data.new_items : [];
    // Always surface due snooze reminders even on initial load; suppress only historical non-snooze backlog.
    const alertItems = wasInit ? incoming : incoming.filter(item => item.snoozed_due);
    try {
      notifState.channel?.postMessage({
        kind: "poll-sync",
        actor,
        ts: notifState.lastSyncedAt,
        isInitial: !wasInit,
        hasNewAlerts: alertItems.length > 0,
        summary: {
          latest_id: notifState.latestId,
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
      const urgentAlerts = alertItems.filter(item => item.severity === "urgent");
      const regularAlerts = alertItems.filter(item => item.severity !== "urgent");
      if (!document.hidden) {
        for (const item of [...urgentAlerts, ...regularAlerts].slice(0, 3)) {
          showNotifToast(item);
        }
      }
      for (const item of urgentAlerts) showBrowserNotification(item);
      for (const item of regularAlerts.slice(0, 3)) showBrowserNotification(item);
      if (regularAlerts.length > 3) showAggregateBrowserNotification(regularAlerts.length - 3);
      if (!document.hidden) {
        notifState.pendingViewRefresh = false;
        if (notifState.open) loadNotifDrawer();
        if (hc.mode === "collab" && typeof refreshActiveCollabTab === "function") refreshActiveCollabTab({background: true});
      } else {
        notifState.pendingViewRefresh = true;
      }
    }
    if (data.has_more_new && (!document.hidden || canDeliverBackgroundOsAlert())) {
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
    closeNotifDrawer();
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
    notifState.drawerRequest++;
    if (hadPreviousActor && notifState.open) closeNotifDrawer(false);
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
            // keep this tab's delivery cursor intact, refresh views if a due snooze fired, and poll unseen IDs.
            applyPollSummary(hc.actor, data.summary, {preserveDeliveryCursor: true});
            if (Boolean(data.hasNewAlerts)) {
              if (!document.hidden) {
                notifState.pendingViewRefresh = false;
                if (notifState.open) loadNotifDrawer();
                if (hc.mode === "collab" && typeof refreshActiveCollabTab === "function") {
                  refreshActiveCollabTab({background: true});
                }
              } else {
                notifState.pendingViewRefresh = true;
              }
            }
            if (nextLatest > prevLatest) {
              notifState.pollEtag = "";
              pollNotifications({force: true});
            }
            return;
          }
          applyPollSummary(hc.actor, data.summary);
          if (Boolean(data.hasNewAlerts) || (wasInitialized && nextLatest > prevLatest)) {
            if (!document.hidden) {
              notifState.pendingViewRefresh = false;
              if (notifState.open) loadNotifDrawer();
              if (hc.mode === "collab" && typeof refreshActiveCollabTab === "function") {
                refreshActiveCollabTab({background: true});
              }
            } else {
              notifState.pendingViewRefresh = true;
            }
          }
          scheduleNextNotifPoll();
          return;
        }
        notifState.pollEtag = "";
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

async function markNotificationRead(notificationId) {
  await hcPost("notification.read", {notification_ids: [notificationId]}, {quiet: true});
  notifState.pollEtag = "";
  broadcastNotifSync();
  await pollNotifications({force: true});
}

async function markAllNotificationsRead(category = "") {
  const payload = {};
  if (category) payload.category = category;
  const upTo = Math.max(notifState.latestId, notifState.listLatestId || 0);
  if (upTo > 0) payload.up_to_id = upTo;
  await hcPost("notification.read-all", payload, {quiet: true});
  notifState.pollEtag = "";
  broadcastNotifSync();
  await pollNotifications({force: true});
}

async function toggleItemBookmark(itemType, itemId) {
  const res = await hcPost("bookmark.toggle", {item_type: itemType, item_id: itemId}, {quiet: true});
  notifState.pollEtag = "";
  broadcastNotifSync();
  pollNotifications({force: true});
  return res;
}

async function openNotificationTarget(item) {
  closeNotifDrawer();
  let opened = true;
  if (item.entity_type === "mcs_message" && item.project_id) {
    await setScreen("patients", {view: "mcs", project: item.project_id});
    if (item.mcs_message_id && typeof openLinkedMessage === "function") {
      openLinkedMessage(item.project_id, item.mcs_message_id);
    }
  } else if (item.entity_type === "tenant_message") {
    await setScreen("collab", {section: "messages", id: item.entity_id});
  } else if (item.entity_type === "tenant_task") {
    await setScreen("collab", {section: "tasks", id: item.entity_id});
  } else if (item.patient_id) {
    await openPatient(item.patient_id);
  } else {
    opened = false;
  }
  if (opened && !item.read) {
    markNotificationRead(item.notification_id).catch(() => {});
  }
}

function buildNotificationCard(item, {onChanged = null, onRemovedFromFilter = null, compact = false} = {}) {
  const meta = NOTIF_CATEGORIES[item.category] || {label: "通知", tone: "info"};
  const cardCls = `notif-item${item.read ? " is-read" : " is-unread"} notif-sev-${item.severity}`;
  const card = el("article", null, cardCls);
  card.dataset.notificationId = String(item.notification_id);
  const timeEl = el("span", notifTime(item.created_at), "notif-time");
  if (item.created_at) timeEl.title = postTime(item.created_at);
  const top = el("div", null, "notif-item-head",
    chip(meta.label, meta.tone),
    item.snoozed_active ? chip(`後で ${postTime(item.snoozed_until)}`, "planned") : (!item.read ? chip("未読", "info") : null),
    item.bookmarked ? chip("しおり", "info") : null,
    item.patient_name ? chip(item.patient_name, "muted") : null,
    timeEl,
  );
  const title = el("h4", item.title, "notif-item-title");
  const summary = item.summary ? el("p", item.summary, "notif-item-summary") : null;
  const actions = el("div", null, "notif-item-actions");
  const status = el("span", "", "notif-item-status", {role: "status"});

  const openBtn = el("button", "開く", "button", {type: "button"});
  openBtn.onclick = () => openNotificationTarget(item);
  actions.append(openBtn);

  if (item.entity_type === "tenant_message") {
    const ackBtn = el("button", "確認済みにする", "text-button", {type: "button"});
    ackBtn.onclick = async () => {
      setButtonBusy(ackBtn, true);
      try {
        await hcPost("message.ack", {message_id: item.entity_id, note: ""}, {quiet: true});
        status.textContent = "確認済みを記録しました";
        notifState.pollEtag = "";
        broadcastNotifSync();
        await pollNotifications({force: true});
        if (onRemovedFromFilter) animateRemoveNode(card, () => onRemovedFromFilter(item));
        else onChanged?.();
      } catch (err) {
        status.textContent = err.message || "更新できませんでした";
        setButtonBusy(ackBtn, false);
      }
    };
    actions.append(ackBtn);
  } else if (item.entity_type === "tenant_task" && item.category !== "task_completed") {
    const startBtn = el("button", "着手", "text-button", {type: "button"});
    const doneBtn = el("button", "完了にする", "text-button", {type: "button"});
    const runTaskQuick = async (btn, nextStatus, label) => {
      startBtn.disabled = doneBtn.disabled = true;
      setButtonBusy(btn, true);
      try {
        const current = await api("hc/task", {actor: hc.actor, id: item.entity_id});
        const rec = current.record;
        if (!rec || rec.status === "done" || rec.status === "cancelled") {
          status.textContent = "すでに終了しています";
          await markNotificationRead(item.notification_id);
          onChanged?.();
          return;
        }
        await hcPost("task.update", {
          task_id: rec.task_id,
          values: {status: nextStatus, assignee_staff_id: rec.assignee_staff_id || hc.actor, version: rec.version},
        }, {quiet: true});
        status.textContent = label;
        notifState.pollEtag = "";
        broadcastNotifSync();
        await pollNotifications({force: true});
        onChanged?.();
      } catch (err) {
        status.textContent = err.message || "更新できませんでした";
        setButtonBusy(btn, false);
        startBtn.disabled = doneBtn.disabled = false;
      }
    };
    startBtn.onclick = () => runTaskQuick(startBtn, "in_progress", "進行中にしました");
    doneBtn.onclick = () => runTaskQuick(doneBtn, "done", "完了にしました");
    actions.append(startBtn, doneBtn);
  }

  if (!item.read && !item.snoozed_active) {
    const readBtn = el("button", "既読", "text-button", {type: "button"});
    readBtn.onclick = async () => {
      setButtonBusy(readBtn, true);
      try {
        await markNotificationRead(item.notification_id);
        if (onRemovedFromFilter) animateRemoveNode(card, () => onRemovedFromFilter(item));
        else onChanged?.();
      } catch {
        setButtonBusy(readBtn, false);
      }
    };
    actions.append(readBtn);
  }

  // Snooze / unsnooze control (Slack "Remind me later" style)
  if (item.snoozed_active) {
    const unsnoozeBtn = el("button", "スヌーズ解除", "text-button", {
      type: "button",
      onclick: async () => {
        setButtonBusy(unsnoozeBtn, true);
        try {
          await hcPost("notification.snooze", {notification_id: item.notification_id}, {quiet: true});
          notifState.pollEtag = "";
          broadcastNotifSync();
          await pollNotifications({force: true});
          if (onRemovedFromFilter) animateRemoveNode(card, () => onRemovedFromFilter(item));
          else onChanged?.();
        } catch {
          setButtonBusy(unsnoozeBtn, false);
        }
      },
    });
    actions.append(unsnoozeBtn);
  } else {
    const canSnoozeEvening = eveningSnoozeUtcSec() > Date.now() / 1000 + 600;
    const snoozeOpts = [
      new Option("後で再通知…", ""),
      new Option("30分後", "30m"),
      new Option("1時間後", "1h"),
      canSnoozeEvening ? new Option("今日の夕方（17:00）", "evening") : new Option("2時間後", "2h"),
      new Option("3時間後", "3h"),
      new Option("明日の朝（09:00）", "morning"),
    ];
    const snoozeSelect = el("select", null, "notif-snooze-select", ...snoozeOpts);
    snoozeSelect.setAttribute("aria-label", "この通知を後で再通知する");
    snoozeSelect.onchange = async () => {
      if (!snoozeSelect.value) return;
      const spec = computeSnoozeTarget(snoozeSelect.value);
      snoozeSelect.disabled = true;
      try {
        await hcPost("notification.snooze", {notification_id: item.notification_id, ...spec}, {quiet: true});
        status.textContent = "後で再通知します";
        notifState.pollEtag = "";
        broadcastNotifSync();
        await pollNotifications({force: true});
        if (onRemovedFromFilter) animateRemoveNode(card, () => onRemovedFromFilter(item));
        else onChanged?.();
      } catch (err) {
        status.textContent = err.message || "設定できませんでした";
        snoozeSelect.value = "";
        snoozeSelect.disabled = false;
      }
    };
    actions.append(snoozeSelect);
  }

  // Personal bookmark ("しおり")
  const bmLabel = el("span", item.bookmarked ? "しおり解除" : "しおり");
  const bmBtn = el("button", null, "text-button", icon("bookmark"), bmLabel, {
    type: "button",
    "aria-pressed": String(Boolean(item.bookmarked)),
    onclick: async () => {
      setButtonBusy(bmBtn, true);
      try {
        const res = await toggleItemBookmark("notification", item.notification_id);
        item.bookmarked = Boolean(res?.bookmarked ?? !item.bookmarked);
        bmBtn.setAttribute("aria-pressed", String(item.bookmarked));
        bmLabel.textContent = item.bookmarked ? "しおり解除" : "しおり";
        setButtonBusy(bmBtn, false);
        onChanged?.({inPlaceBookmark: true, item});
      } catch {
        setButtonBusy(bmBtn, false);
      }
    },
  });
  actions.append(bmBtn);

  if (!compact) {
    const dismissBtn = el("button", "一覧から隠す", "text-button", {type: "button"});
    dismissBtn.onclick = async () => {
      setButtonBusy(dismissBtn, true);
      try {
        await hcPost("notification.dismiss", {notification_id: item.notification_id}, {quiet: true});
        notifState.pollEtag = "";
        broadcastNotifSync();
        await pollNotifications({force: true});
        animateRemoveNode(card, () => onChanged?.({removed: true}));
      } catch {
        setButtonBusy(dismissBtn, false);
      }
    };
    actions.append(dismissBtn);
  }

  card.append(...[top, title, summary, actions, status].filter(Boolean));
  return card;
}

function buildNotificationPrefsForm({onSaved = null} = {}) {
  const box = el("section", null, "notif-prefs-box", el("h3", "通知設定"));
  const form = el("form", null, "notif-prefs-form");
  const skel = buildLoadingSkeleton(2, {compact: true, label: "通知設定を読み込んでいます…"});
  const status = el("p", "", "hc-quiet", {role: "status"});
  box.append(status, skel, form);

  const toggles = [
    ["mcs_urgent", "緊急のMCS投稿を通知する（後追い緊急検出を含む）"],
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
  api("hc/notification-prefs", {actor: formActor}).then(pref => {
    if (hc.actor !== formActor || !box.isConnected) return;
    skel.remove();
    status.textContent = pref.on_duty ? "現在あなたは当番時間帯に入っています。" : "";
    const checks = {};
    for (const [key, label] of toggles) {
      const input = el("input", null, "", {type: "checkbox", name: key, checked: Boolean(pref[key])});
      checks[key] = input;
      form.append(el("label", null, "notif-pref-row", input, el("span", label)));
    }
    const quietStart = el("input", null, "", {type: "time", name: "quiet_start", value: pref.quiet_start || ""});
    const quietEnd = el("input", null, "", {type: "time", name: "quiet_end", value: pref.quiet_end || ""});
    const quietWrap = el("div", null, "notif-quiet-row",
      el("span", "静音時間（緊急以外のトースト・OS通知を抑止）", "notif-quiet-label"),
      el("div", null, "notif-quiet-inputs",
        el("label", null, "", el("span", "開始", "sr-only"), quietStart),
        el("span", "〜"),
        el("label", null, "", el("span", "終了", "sr-only"), quietEnd),
        el("button", "クリア", "text-button", {type: "button", onclick: () => {quietStart.value = ""; quietEnd.value = "";}}),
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

    form.onsubmit = async event => {
      event.preventDefault();
      if (save.disabled || hc.actor !== formActor) return;
      setButtonBusy(save, true, "保存中…");
      status.textContent = "保存しています…";
      try {
        if (checks.browser_notify.checked && globalThis.Notification && Notification.permission === "default") {
          const granted = await Notification.requestPermission();
          if (hc.actor !== formActor) return;
          if (granted !== "granted") {
            checks.browser_notify.checked = false;
            permNote.textContent = "ブラウザの通知が許可されなかったため、OS通知はオフのまま保存しました。";
          }
        }
        if (hc.actor !== formActor) return;
        const values = {quiet_start: quietStart.value, quiet_end: quietEnd.value};
        for (const [key] of toggles) values[key] = checks[key].checked;
        await hcPost("notification-prefs.update", {values}, {quiet: true});
        status.textContent = "通知設定を保存しました。";
        notifState.pollEtag = "";
        broadcastNotifSync();
        await pollNotifications({force: true});
        onSaved?.();
      } catch (err) {
        status.textContent = err.message || "保存できませんでした。静音時間は開始と終了の両方を指定してください。";
      } finally {
        setButtonBusy(save, false);
      }
    };
  }).catch(() => {
    skel.remove();
    status.textContent = "通知設定を読み込めませんでした。";
  });
  return box;
}

function emptyDrawerMessage() {
  return {
    unread: "未読の通知はありません。",
    snoozed: "スヌーズ（後で再通知）中の通知はありません。",
    bookmarked: "しおりを付けた通知はありません。",
    all: "通知はまだありません。",
  }[notifState.drawerFilter] || "通知はありません。";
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
    all: "すべて",
  };
  for (const btn of bar.querySelectorAll("button")) {
    const key = btn.dataset?.filterKey;
    if (key && labels[key]) btn.textContent = labels[key];
    if (btn.dataset?.action === "read-all") btn.disabled = notifState.unreadTotal <= 0;
  }
}

async function loadNotifDrawer({append = false, moreBtn = null} = {}) {
  const drawer = $("notif-drawer");
  if (!drawer || !notifState.open || !notifEnabled()) return;
  const list = drawer.querySelector(".notif-drawer-list");
  if (!list) return;
  const req = ++notifState.drawerRequest;
  let progressBar = null;
  if (!append) {
    const hasCards = list.querySelectorAll(".notif-item").length > 0;
    if (hasCards) {
      progressBar = buildRevalidateBar("通知を更新しています…");
      list.prepend(progressBar);
    } else {
      list.replaceChildren(buildLoadingSkeleton(3, {compact: true, label: "通知を読み込んでいます…"}));
    }
  }
  try {
    const params = {actor: hc.actor, limit: 30};
    if (notifState.drawerFilter === "unread") params.unread = "1";
    else if (notifState.drawerFilter === "snoozed") params.snoozed = "1";
    else if (notifState.drawerFilter === "bookmarked") params.bookmarked = "1";
    if (notifState.category) params.category = notifState.category;
    if (append && notifState.nextBefore) params.before = notifState.nextBefore;
    const data = await api("hc/notifications", params);
    if (!notifState.open || req !== notifState.drawerRequest) return;
    progressBar?.remove();
    const fetched = data.items || [];
    const newlyAdded = [];
    if (append) {
      const seen = new Set(notifState.items.map(i => i.notification_id));
      for (const item of fetched) {
        if (!seen.has(item.notification_id)) {
          seen.add(item.notification_id);
          notifState.items.push(item);
          newlyAdded.push(item);
        }
      }
    } else {
      notifState.items = fetched;
    }
    notifState.nextBefore = data.next_before || null;
    notifState.unreadTotal = Number(data.unread_total || 0);
    notifState.unreadUrgent = Number(data.unread_urgent || 0);
    notifState.snoozedTotal = Number(data.snoozed_total || 0);
    notifState.bookmarkedTotal = Number(data.bookmarked_total || 0);
    notifState.listLatestId = Math.max(notifState.listLatestId || 0, Number(data.latest_id || 0));
    notifState.pollEtag = "";
    updateBellBadge();
    syncDrawerHeaderChips();
    if (!notifState.items.length) {
      list.replaceChildren(el("p", emptyDrawerMessage(), "empty"));
      return;
    }
    const handleRemovedFromFilter = removedItem => {
      if (removedItem?.notification_id != null) {
        notifState.items = notifState.items.filter(i => i.notification_id !== removedItem.notification_id);
      }
      syncDrawerHeaderChips();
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
    let nextBtn = null;
    if (notifState.nextBefore) {
      nextBtn = el("button", null, "load-more", el("span", "過去の通知をさらに表示"), {
        type: "button",
        onclick: () => {
          setButtonBusy(nextBtn, true, "読み込み中…");
          loadNotifDrawer({append: true, moreBtn: nextBtn});
        },
      });
    }
    if (append && list.querySelector(".notif-item")) {
      const newCards = newlyAdded.map(makeDrawerCard);
      if (moreBtn && moreBtn.parentNode === list) moreBtn.remove();
      else list.querySelector(".load-more")?.remove();
      list.append(...newCards, ...(nextBtn ? [nextBtn] : []));
      return;
    }
    const cards = notifState.items.map(makeDrawerCard);
    if (nextBtn) cards.push(nextBtn);
    list.replaceChildren(...cards);
  } catch {
    progressBar?.remove();
    if (append) {
      setButtonBusy(moreBtn, false);
      if (typeof showNotice === "function") showNotice("通知の続きを読み込めませんでした。もう一度お試しください。", "warn");
    } else {
      list.replaceChildren(el("p", "通知を読み込めませんでした。", "read-problem"));
    }
  }
}

function renderNotifDrawer() {
  const drawer = $("notif-drawer");
  if (!drawer) return;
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
        onclick: () => {notifState.showSettings = !notifState.showSettings; renderNotifDrawer();},
      }),
      closeBtn,
    ),
  );

  if (notifState.showSettings) {
    const body = el("div", null, "notif-drawer-body", buildNotificationPrefsForm());
    drawer.replaceChildren(head, body);
    return;
  }

  const filterChips = el("div", null, "chips");
  for (const [key, label] of [
    ["unread", `未読${notifState.unreadTotal ? ` ${notifState.unreadTotal}` : ""}`],
    ["snoozed", `後で${notifState.snoozedTotal ? ` ${notifState.snoozedTotal}` : ""}`],
    ["bookmarked", "しおり"],
    ["all", "すべて"],
  ]) {
    const fBtn = el("button", label, notifState.drawerFilter === key ? "chip chip-info" : "chip chip-muted", {
      type: "button", "aria-pressed": String(notifState.drawerFilter === key),
      onclick: () => {
        if (notifState.drawerFilter === key) return;
        notifState.drawerFilter = key;
        notifState.nextBefore = null;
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
  const readAllBtn = el("button", null, "text-button", el("span", "すべて既読"), {
    type: "button",
    disabled: notifState.unreadTotal <= 0,
    onclick: async () => {
      if (readAllBtn.disabled) return;
      setButtonBusy(readAllBtn, true);
      try {
        await markAllNotificationsRead(notifState.category);
        loadNotifDrawer();
      } catch (err) {
        if (typeof showNotice === "function") showNotice(err?.message || "既読にできませんでした。", "warn");
      } finally {
        setButtonBusy(readAllBtn, false);
        syncDrawerHeaderChips();
      }
    },
  });
  readAllBtn.dataset.action = "read-all";
  const bar = el("div", null, "notif-drawer-bar", filterChips, readAllBtn);
  const list = el("div", null, "notif-drawer-list");
  const foot = el("div", null, "notif-drawer-foot",
    el("button", "連絡・タスク画面", "button button-primary", {
      type: "button",
      onclick: () => {closeNotifDrawer(); setScreen("collab", {section: "notifications"});},
    }),
    el("button", "テナント内連絡を書く", "button", {
      type: "button",
      onclick: () => {closeNotifDrawer(); openQuickMessageDialog();},
    }),
    el("button", "タスク作成", "button", {
      type: "button",
      onclick: () => {closeNotifDrawer(); openQuickTaskDialog();},
    }),
  );
  drawer.replaceChildren(head, bar, list, foot);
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
  $("notif-bell")?.setAttribute("aria-expanded", "true");
  renderNotifDrawer();
  drawer.querySelector("#notif-drawer-title")?.focus({preventScroll: true});
}

function closeNotifDrawer(restoreFocus = false) {
  const drawer = $("notif-drawer");
  if (!drawer) return;
  notifState.open = false;
  drawer.hidden = true;
  $("notif-bell")?.setAttribute("aria-expanded", "false");
  if (restoreFocus && notifState.opener?.isConnected) {
    notifState.opener.focus({preventScroll: true});
  }
}

// Capture-phase Escape closes only the open notification drawer without tearing down background panels.
document.addEventListener?.("keydown", event => {
  if (event.key === "Escape" && notifState.open && !event.defaultPrevented && !event.isComposing) {
    // Allow an active @mention suggestion popup inside the drawer (if any) to close first.
    if ([...(event.target?.parentNode?.querySelectorAll?.(".mention-suggest") || [])].some(n => !n.hidden)) return;
    event.preventDefault();
    event.stopImmediatePropagation?.();
    closeNotifDrawer(true);
  }
}, true);
document.addEventListener?.("pointerdown", event => {
  if (!notifState.open) return;
  const drawer = $("notif-drawer"), bell = $("notif-bell");
  if (drawer?.contains(event.target) || bell?.contains(event.target)) return;
  closeNotifDrawer(false);
});

// ---------- Quick compose dialogs (from any MCS post, patient sheet, message, or bell drawer) ----------

function activeStaffOptions() {
  return (hc.staff || []).filter(s => s.active);
}

function openQuickMessageDialog(preset = {}) {
  if (!notifEnabled()) return;
  const dialog = el("dialog", null, "action-review", {"aria-labelledby": "qm-title"});
  const heading = el("h2", "テナント内連絡を送信", null, {id: "qm-title"});
  const contextLine = preset.patientName || preset.projectId
    ? el("p", `関連: ${preset.patientName || `MCS ID ${preset.projectId}`}${preset.mcsMessageId ? `（投稿 #${preset.mcsMessageId}）` : ""}`, "review-subject")
    : null;

  const channel = el("select", null, "",
    new Option("事業所全体へ連絡", "general"),
    new Option("患者に紐づけて連絡", "patient"),
    new Option("指定した職員へ個別連絡", "direct"),
  );
  channel.value = preset.channel || (preset.patientId || preset.projectId ? "patient" : "general");

  const priority = el("select", null, "",
    new Option("通常", "normal"),
    new Option("重要", "important"),
    new Option("緊急", "urgent"),
  );
  const titleInput = el("input", null, "", {type: "text", maxlength: "120", value: preset.defaultTitle || "", placeholder: "件名（任意）"});
  const bodyInput = el("textarea", null, "", {rows: "4", maxlength: "2000", required: true, placeholder: "連絡内容を入力（@で候補表示、@氏名・@当番・@全員 対応、Ctrl/Cmd+Enterで送信）"});
  const needsResInput = el("input", null, "", {type: "checkbox", checked: Boolean(preset.needsResolution)});
  const pinnedInput = el("input", null, "", {type: "checkbox"});
  const counter = attachCharCounter(bodyInput, 2000);

  const tplBar = el("div", null, "collab-quick-tokens", el("span", "定型文:", "hc-quiet"));
  for (const tpl of MESSAGE_TEMPLATES) {
    tplBar.append(el("button", tpl.label, "chip chip-muted", {
      type: "button",
      onclick: () => {
        if (!titleInput.value.trim()) titleInput.value = tpl.title;
        bodyInput.value = (bodyInput.value ? bodyInput.value + "\n" : "") + tpl.body;
        priority.value = tpl.priority;
        needsResInput.checked = tpl.needsResolution;
        counter.update();
        bodyInput.focus();
      },
    }));
  }

  const mentionBox = el("div", null, "collab-mention-picks");
  const mentionChecks = [];
  for (const member of activeStaffOptions()) {
    if (member.staff_id === hc.actor) continue;
    const cb = el("input", null, "", {type: "checkbox", value: String(member.staff_id)});
    mentionChecks.push(cb);
    mentionBox.append(el("label", null, "collab-mention-chip", cb, el("span", member.name)));
  }

  const errorNote = el("p", "", "state-note", {role: "alert"});
  const cancel = el("button", "キャンセル", "button", {type: "button", onclick: () => dialog.close()});
  const submit = el("button", null, "button button-primary", el("span", "連絡を送信"), {type: "submit"});

  const bodyField = reviewField("本文（必須）", attachMentionAutocomplete(bodyInput));
  bodyField.append(counter.node);

  const content = el("div", null, "review-content",
    tplBar,
    reviewField("送信先区分", channel),
    reviewField("重要度", priority),
    reviewField("件名（任意）", titleInput),
    bodyField,
    mentionQuickBar(bodyInput),
    mentionChecks.length ? el("fieldset", null, "collab-fieldset", el("legend", "宛先・メンションする職員"), mentionBox) : null,
    el("label", null, "notif-pref-row", needsResInput, el("span", "相談・要返答として投稿（解決するまで追跡）")),
    el("label", null, "notif-pref-row", pinnedInput, el("span", "重要連絡として上部にピン留めする")),
    errorNote,
  );
  const form = el("form", null, null,
    el("div", null, "review-details", el("div", null, "review-header", heading, contextLine), content),
    el("div", null, "review-actions", cancel, submit),
  );
  bindCtrlEnterSubmit(bodyInput, form);
  form.onsubmit = async event => {
    event.preventDefault();
    if (submit.disabled) return;
    const mentions = mentionChecks.filter(cb => cb.checked).map(cb => Number(cb.value));
    const hasTextMention = /[@＠]\S+/.test(bodyInput.value);
    if (channel.value === "direct" && !mentions.length && !hasTextMention) {
      errorNote.textContent = "個別連絡では宛先職員を選ぶか、本文に @氏名 を入力してください。";
      return;
    }
    if (channel.value === "patient" && !preset.patientId && !preset.projectId) {
      errorNote.textContent = "患者に紐づける場合は、患者画面から開くか連絡・タスク画面で患者を選んでください。";
      return;
    }
    const prevDisabled = setFormControlsLocked(form, true);
    setButtonBusy(submit, true, "送信中…");
    errorNote.textContent = "";
    try {
      const sentTitleRaw = titleInput.value;
      const sentBodyRaw = bodyInput.value;
      const values = {
        channel: channel.value,
        priority: priority.value,
        title: sentTitleRaw.trim(),
        body: sentBodyRaw.trim(),
        needs_resolution: needsResInput.checked,
        pinned: pinnedInput.checked,
        mentions,
      };
      if (preset.patientId) values.patient_id = preset.patientId;
      if (preset.projectId) values.project_id = preset.projectId;
      if (preset.mcsMessageId) values.mcs_message_id = preset.mcsMessageId;
      await hcPost("message.create", {values}, {quiet: true});
      const editedDuringSend = titleInput.value !== sentTitleRaw || bodyInput.value !== sentBodyRaw;
      showNotice("テナント内連絡を送信しました。", "info");
      notifState.pollEtag = "";
      broadcastNotifSync();
      pollNotifications({force: true});
      if (hc.mode === "collab" && typeof refreshActiveCollabTab === "function") refreshActiveCollabTab({background: true});
      preset.onCreated?.();
      if (editedDuringSend) {
        setFormControlsLocked(form, false, prevDisabled);
        setButtonBusy(submit, false);
        if (titleInput.value === sentTitleRaw) titleInput.value = "";
        if (bodyInput.value === sentBodyRaw) bodyInput.value = "";
        counter.update();
      } else {
        dialog.close();
      }
    } catch (err) {
      errorNote.textContent = err.message || "送信できませんでした。";
      setFormControlsLocked(form, false, prevDisabled);
      setButtonBusy(submit, false);
    }
  };
  dialog.onclose = () => dialog.remove();
  dialog.append(form);
  document.body.append(dialog);
  dialog.showModal();
  bodyInput.focus();
}

function openQuickTaskDialog(preset = {}) {
  if (!notifEnabled()) return;
  const dialog = el("dialog", null, "action-review", {"aria-labelledby": "qt-title"});
  const heading = el("h2", "タスクを割り当て", null, {id: "qt-title"});
  const contextParts = [];
  if (preset.patientName || preset.projectId) {
    contextParts.push(`${preset.patientName || `MCS ID ${preset.projectId}`}${preset.mcsMessageId ? `（投稿 #${preset.mcsMessageId}）` : ""}`);
  }
  if (preset.sourceMessageId) contextParts.push(`元のテナント内連絡 #${preset.sourceMessageId}`);
  const contextLine = contextParts.length ? el("p", `関連: ${contextParts.join(" / ")}`, "review-subject") : null;

  const titleInput = el("input", null, "", {type: "text", maxlength: "160", required: true, value: preset.defaultTitle || "", placeholder: "やることを簡潔に入力"});
  const assignee = el("select", null, "", new Option("未割当（誰でも引き受け可）", ""));
  for (const member of activeStaffOptions()) {
    assignee.append(new Option(member.name + (member.staff_id === hc.actor ? "（自分）" : ""), String(member.staff_id)));
  }
  const priority = el("select", null, "",
    new Option("通常", "normal"),
    new Option("高", "high"),
    new Option("緊急", "urgent"),
    new Option("低", "low"),
  );
  const dueDate = el("input", null, "", {type: "date", value: preset.dueDate || siteToday()});
  const dueTime = el("input", null, "", {type: "time", value: ""});
  const checklistInput = el("textarea", null, "", {rows: "3", maxlength: "1500", placeholder: "1行に1項目ずつ入力するとチェックリストになります（任意）"});
  const detailInput = el("textarea", null, "", {rows: "3", maxlength: "2000", value: preset.defaultDetail || "", placeholder: "背景・引き継ぎメモ（任意、@メンション可、Ctrl/Cmd+Enterで作成）"});

  const tplBar = el("div", null, "collab-quick-tokens", el("span", "定型:", "hc-quiet"));
  for (const tpl of TASK_TEMPLATES) {
    tplBar.append(el("button", tpl.label, "chip chip-muted", {
      type: "button",
      onclick: () => {
        if (!titleInput.value.trim()) titleInput.value = tpl.title;
        checklistInput.value = tpl.checklist;
        titleInput.focus();
      },
    }));
  }

  const errorNote = el("p", "", "state-note", {role: "alert"});
  const cancel = el("button", "キャンセル", "button", {type: "button", onclick: () => dialog.close()});
  const submit = el("button", null, "button button-primary", el("span", "タスクを作成"), {type: "submit"});

  const content = el("div", null, "review-content",
    tplBar,
    reviewField("タスク名（必須）", titleInput),
    reviewField("担当者", assignee),
    reviewField("優先度", priority),
    el("div", null, "collab-due-row",
      reviewField("期限日", dueDate),
      reviewField("時刻（任意）", dueTime),
    ),
    reviewField("手順チェックリスト（任意・1行1項目）", checklistInput),
    reviewField("詳細・メモ（任意）", attachMentionAutocomplete(detailInput)),
    errorNote,
  );
  const form = el("form", null, null,
    el("div", null, "review-details", el("div", null, "review-header", heading, contextLine), content),
    el("div", null, "review-actions", cancel, submit),
  );
  bindCtrlEnterSubmit(detailInput, form);
  bindCtrlEnterSubmit(checklistInput, form);
  form.onsubmit = async event => {
    event.preventDefault();
    if (submit.disabled) return;
    const prevDisabled = setFormControlsLocked(form, true);
    setButtonBusy(submit, true, "作成中…");
    errorNote.textContent = "";
    try {
      const sentTitleRaw = titleInput.value;
      const sentChecklistRaw = checklistInput.value;
      const sentDetailRaw = detailInput.value;
      const checklist = sentChecklistRaw.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
      const values = {
        title: sentTitleRaw.trim(),
        detail: sentDetailRaw.trim(),
        priority: priority.value,
        assignee_staff_id: assignee.value ? Number(assignee.value) : null,
        checklist,
        due_date: dueDate.value || null,
        due_time: dueTime.value || "",
      };
      if (preset.patientId) values.patient_id = preset.patientId;
      if (preset.projectId) values.project_id = preset.projectId;
      if (preset.mcsMessageId) values.mcs_message_id = preset.mcsMessageId;
      if (preset.sourceMessageId) values.source_message_id = preset.sourceMessageId;
      await hcPost("task.create", {values}, {quiet: true});
      const editedDuringSend = (
        titleInput.value !== sentTitleRaw
        || checklistInput.value !== sentChecklistRaw
        || detailInput.value !== sentDetailRaw
      );
      showNotice("タスクを登録しました。", "info");
      notifState.pollEtag = "";
      broadcastNotifSync();
      pollNotifications({force: true});
      if (hc.mode === "collab" && typeof refreshActiveCollabTab === "function") refreshActiveCollabTab({background: true});
      preset.onCreated?.();
      if (editedDuringSend) {
        setFormControlsLocked(form, false, prevDisabled);
        setButtonBusy(submit, false);
        if (titleInput.value === sentTitleRaw) titleInput.value = "";
        if (checklistInput.value === sentChecklistRaw) checklistInput.value = "";
        if (detailInput.value === sentDetailRaw) detailInput.value = "";
      } else {
        dialog.close();
      }
    } catch (err) {
      errorNote.textContent = err.message || "タスクを登録できませんでした。";
      setFormControlsLocked(form, false, prevDisabled);
      setButtonBusy(submit, false);
    }
  };
  dialog.onclose = () => dialog.remove();
  dialog.append(form);
  document.body.append(dialog);
  dialog.showModal();
  titleInput.focus();
}

// Hook for MCS timeline post cards: one-click tenant message or task assignment linked to the post.
function postCollabButtons(row, room) {
  if (!notifEnabled() || !row?.message_id) return null;
  const projectId = room?.project_id || row.project_id || state.project;
  if (!projectId) return null;
  const patientName = room?.patient_name || state.openPatient?.patient_name || "";
  const preview = String(row.body_text || "").trim().slice(0, 48);
  const wrap = el("span", null, "post-collab-actions");
  const msgBtn = el("button", null, "text-button", icon("chat"), el("span", "テナント内連絡"), {
    type: "button",
    title: "このMCS投稿について事業所内で連絡する",
    onclick: () => openQuickMessageDialog({
      channel: "patient",
      projectId,
      mcsMessageId: row.message_id,
      patientName,
      defaultTitle: preview ? `MCS投稿 #${row.message_id} の確認` : "",
    }),
  });
  const taskBtn = el("button", null, "text-button", icon("task"), el("span", "タスク化"), {
    type: "button",
    title: "このMCS投稿からタスクを割り当てる",
    onclick: () => openQuickTaskDialog({
      projectId,
      mcsMessageId: row.message_id,
      patientName,
      defaultTitle: preview ? `【MCS対応】${preview}` : `MCS投稿 #${row.message_id} への対応`,
    }),
  });
  wrap.append(msgBtn, taskBtn);
  return wrap;
}
