"use strict";
// Real-time local tenant notification center: bell badge, polling, cross-tab sync,
// non-PHI browser notifications, toast stack, quick actions, and quick compose dialogs.
const NOTIF_CATEGORIES = {
  mcs_urgent: {label: "緊急MCS", tone: "warn"},
  mcs_post: {label: "MCS受信", tone: "planned"},
  mention: {label: "メンション", tone: "warn"},
  message: {label: "院内連絡", tone: "info"},
  task_assigned: {label: "タスク割当", tone: "planned"},
  task_overdue: {label: "期限超過", tone: "warn"},
  task_updated: {label: "タスク更新", tone: "muted"},
  task_completed: {label: "タスク完了", tone: "done"},
  handover: {label: "引き継ぎ", tone: "info"},
};

const NOTIF_POLL_MS = 15000;
const BASE_DOC_TITLE = "MCS 訪問薬剤管理";

const notifState = {
  actor: null,
  initialized: false,
  latestId: 0,
  unreadTotal: 0,
  unreadUrgent: 0,
  byCategory: {},
  quietActive: false,
  browserNotify: false,
  open: false,
  unreadOnly: true,
  category: "",
  showSettings: false,
  busy: false,
  timer: null,
  channel: null,
  items: [],
  opener: null,
};

function notifEnabled() {
  return Boolean(hc.enabled && hc.actor && !hc.readOnly);
}

function notifTime(ts) {
  if (ts == null) return "";
  const age = Math.max(0, Date.now() / 1000 - ts);
  if (age < 60) return "たった今";
  if (age < 3600) return `${Math.floor(age / 60)}分前`;
  if (age < 86400) return `${Math.floor(age / 3600)}時間前`;
  return postTime(ts);
}

function broadcastNotifSync(kind = "refresh") {
  try {notifState.channel?.postMessage({kind, actor: notifState.actor});} catch {}
}

function updateBellBadge() {
  const bell = $("notif-bell"), badge = $("notif-badge");
  if (!bell || !badge) return;
  const active = notifEnabled();
  bell.hidden = !active;
  if (!active) {
    if (typeof document.title === "string" && document.title.startsWith("(")) document.title = BASE_DOC_TITLE;
    return;
  }
  const n = notifState.unreadTotal;
  badge.hidden = n <= 0;
  badge.textContent = n > 99 ? "99+" : String(n);
  badge.classList.toggle("urgent", notifState.unreadUrgent > 0);
  bell.classList.toggle("has-unread", n > 0);
  bell.setAttribute("aria-label", n > 0 ? `通知を開く（未読 ${n}件）` : "通知を開く（未読なし）");
  bell.title = n > 0 ? `未読の通知 ${n}件` : "通知";
  if (!closingSession) {
    document.title = n > 0 ? `(${n > 99 ? "99+" : n}) ${BASE_DOC_TITLE}` : BASE_DOC_TITLE;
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

function showNotifToast(item) {
  const stack = $("notif-toasts");
  if (!stack) return;
  if (notifState.quietActive && item.severity !== "urgent") return;
  const meta = NOTIF_CATEGORIES[item.category] || {label: "通知", tone: "info"};
  const toast = el("div", null, `notif-toast notif-sev-${item.severity}`, {role: "status"});
  const head = el("div", null, "notif-toast-head",
    chip(meta.label, meta.tone),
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
  const dismissToast = () => {
    toast.classList.add("leaving");
    setTimeout(() => toast.remove(), 180);
  };
  close.onclick = dismissToast;
  body.onclick = () => {dismissToast(); openNotificationTarget(item);};
  head.append(close);
  toast.append(head, body);
  stack.prepend(toast);
  while (stack.children.length > 3) stack.lastElementChild.remove();
  setTimeout(dismissToast, item.severity === "urgent" ? 12000 : 6500);
}

async function pollNotifications({force = false} = {}) {
  if (!notifEnabled() || notifState.busy) return;
  if (!force && document.hidden) return;
  const actor = hc.actor;
  notifState.busy = true;
  try {
    const data = await api("hc/notifications.poll", {actor, after_id: notifState.latestId});
    if (actor !== hc.actor) return;
    const wasInit = notifState.initialized && notifState.actor === actor;
    notifState.actor = actor;
    notifState.initialized = true;
    notifState.latestId = Number(data.latest_id || 0);
    notifState.unreadTotal = Number(data.unread_total || 0);
    notifState.unreadUrgent = Number(data.unread_urgent || 0);
    notifState.byCategory = data.unread_by_category || {};
    notifState.quietActive = Boolean(data.quiet_active);
    notifState.browserNotify = Boolean(data.browser_notify);
    updateBellBadge();
    if (wasInit && Array.isArray(data.new_items) && data.new_items.length) {
      for (const item of data.new_items.slice(0, 3)) {
        showNotifToast(item);
        showBrowserNotification(item);
      }
      if (notifState.open) loadNotifDrawer();
      if (hc.mode === "collab" && typeof refreshActiveCollabTab === "function") refreshActiveCollabTab();
    }
  } catch {
    // Keep last known badge on temporary read errors without disrupting the workspace.
  } finally {
    notifState.busy = false;
  }
}

function startNotificationCenter() {
  const bell = $("notif-bell");
  if (bell && !bell.dataset.bound) {
    bell.dataset.bound = "1";
    bell.onclick = () => {
      if (notifState.open) closeNotifDrawer();
      else openNotifDrawer(bell);
    };
  }
  if (!notifEnabled()) {
    notifState.actor = null;
    notifState.initialized = false;
    notifState.latestId = 0;
    notifState.unreadTotal = 0;
    notifState.unreadUrgent = 0;
    notifState.byCategory = {};
    closeNotifDrawer();
    updateBellBadge();
    return;
  }
  if (notifState.actor !== hc.actor) {
    notifState.actor = hc.actor;
    notifState.initialized = false;
    notifState.latestId = 0;
    notifState.unreadTotal = 0;
    notifState.unreadUrgent = 0;
    notifState.byCategory = {};
  }
  updateBellBadge();
  pollNotifications({force: true});
  if (!notifState.timer && globalThis.setInterval) {
    notifState.timer = globalThis.setInterval(() => pollNotifications(), NOTIF_POLL_MS);
  }
  if (!notifState.channel && globalThis.BroadcastChannel) {
    try {
      notifState.channel = new BroadcastChannel("mcs-notifications");
      notifState.channel.onmessage = ({data}) => {
        if (data?.actor === hc.actor) pollNotifications({force: true});
      };
    } catch {}
  }
}

document.addEventListener?.("visibilitychange", () => {
  if (!document.hidden && notifEnabled()) pollNotifications({force: true});
});

async function markNotificationRead(notificationId) {
  await hcPost("notification.read", {notification_ids: [notificationId]}, {quiet: true});
  broadcastNotifSync();
  await pollNotifications({force: true});
}

async function markAllNotificationsRead(category = "") {
  const payload = {};
  if (category) payload.category = category;
  if (notifState.latestId > 0) payload.up_to_id = notifState.latestId;
  await hcPost("notification.read-all", payload, {quiet: true});
  broadcastNotifSync();
  await pollNotifications({force: true});
}

async function openNotificationTarget(item) {
  closeNotifDrawer();
  if (!item.read) {
    markNotificationRead(item.notification_id).catch(() => {});
  }
  if (item.entity_type === "mcs_message" && item.project_id) {
    await setScreen("patients", {view: "mcs", project: item.project_id});
    if (item.mcs_message_id && typeof openLinkedMessage === "function") {
      openLinkedMessage(item.project_id, item.mcs_message_id);
    }
    return;
  }
  if (item.entity_type === "tenant_message") {
    await setScreen("collab", {section: "messages", id: item.entity_id});
    return;
  }
  if (item.entity_type === "tenant_task") {
    await setScreen("collab", {section: "tasks", id: item.entity_id});
    return;
  }
  if (item.patient_id) {
    await openPatient(item.patient_id);
  }
}

function buildNotificationCard(item, {onChanged = null, compact = false} = {}) {
  const meta = NOTIF_CATEGORIES[item.category] || {label: "通知", tone: "info"};
  const cardCls = `notif-item${item.read ? " is-read" : " is-unread"} notif-sev-${item.severity}`;
  const card = el("article", null, cardCls);
  const top = el("div", null, "notif-item-head",
    chip(meta.label, meta.tone),
    !item.read ? chip("未読", "info") : null,
    item.patient_name ? chip(item.patient_name, "muted") : null,
    el("span", notifTime(item.created_at), "notif-time"),
  );
  const title = el("h4", item.title, "notif-item-title");
  const summary = item.summary ? el("p", item.summary, "notif-item-summary") : null;
  const actions = el("div", null, "notif-item-actions");
  const status = el("span", "", "notif-item-status", {role: "status"});

  const openBtn = el("button", "開く", "button", {type: "button"});
  openBtn.onclick = () => openNotificationTarget(item);
  actions.append(openBtn);

  // Quick actions directly on notification card
  if (item.entity_type === "tenant_message") {
    const ackBtn = el("button", "確認済みにする", "text-button", {type: "button"});
    ackBtn.onclick = async () => {
      ackBtn.disabled = true;
      try {
        await hcPost("message.ack", {message_id: item.entity_id, note: ""}, {quiet: true});
        status.textContent = "確認済みを記録しました";
        broadcastNotifSync();
        await pollNotifications({force: true});
        onChanged?.();
      } catch (err) {
        status.textContent = err.message || "更新できませんでした";
        ackBtn.disabled = false;
      }
    };
    actions.append(ackBtn);
  } else if (item.entity_type === "tenant_task" && item.category !== "task_completed") {
    const startBtn = el("button", "着手", "text-button", {type: "button"});
    const doneBtn = el("button", "完了にする", "text-button", {type: "button"});
    const runTaskQuick = async (nextStatus, label) => {
      startBtn.disabled = doneBtn.disabled = true;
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
          values: {status: nextStatus, version: rec.version},
        }, {quiet: true});
        status.textContent = label;
        broadcastNotifSync();
        await pollNotifications({force: true});
        onChanged?.();
      } catch (err) {
        status.textContent = err.message || "更新できませんでした";
        startBtn.disabled = doneBtn.disabled = false;
      }
    };
    startBtn.onclick = () => runTaskQuick("in_progress", "進行中にしました");
    doneBtn.onclick = () => runTaskQuick("done", "完了にしました");
    actions.append(startBtn, doneBtn);
  }

  if (!item.read) {
    const readBtn = el("button", "既読", "text-button", {type: "button"});
    readBtn.onclick = async () => {
      readBtn.disabled = true;
      try {
        await markNotificationRead(item.notification_id);
        onChanged?.();
      } catch {
        readBtn.disabled = false;
      }
    };
    actions.append(readBtn);
  }

  if (!compact) {
    const dismissBtn = el("button", "一覧から隠す", "text-button", {type: "button"});
    dismissBtn.onclick = async () => {
      dismissBtn.disabled = true;
      try {
        await hcPost("notification.dismiss", {notification_id: item.notification_id}, {quiet: true});
        broadcastNotifSync();
        await pollNotifications({force: true});
        onChanged?.();
      } catch {
        dismissBtn.disabled = false;
      }
    };
    actions.append(dismissBtn);
  }

  card.append(top, title, summary, actions, status);
  return card;
}

function buildNotificationPrefsForm({onSaved = null} = {}) {
  const box = el("section", null, "notif-prefs-box", el("h3", "通知設定"));
  const form = el("form", null, "notif-prefs-form");
  const status = el("p", "読み込み中…", "hc-quiet", {role: "status"});
  box.append(status, form);

  const toggles = [
    ["mcs_urgent", "緊急のMCS投稿を通知する"],
    ["mcs_posts", "通常のMCS新着投稿を通知する"],
    ["mcs_mine_only", "通常のMCS通知は自分の担当患者だけにする"],
    ["mentions", "自分宛てのメンション・個別連絡を通知する"],
    ["messages", "事業所全体の連絡を通知する"],
    ["tasks", "タスクの割り当て・更新・完了を通知する"],
    ["task_overdue", "期限を過ぎたタスクを通知する"],
    ["browser_notify", "ブラウザのOS通知を使う（患者名や本文は出さず件名のみ）"],
  ];

  api("hc/notification-prefs", {actor: hc.actor}).then(pref => {
    status.textContent = "";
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
    const save = el("button", "設定を保存", "button button-primary", {type: "submit"});
    form.append(quietWrap, permNote, el("div", null, "notif-pref-actions", save));

    form.onsubmit = async event => {
      event.preventDefault();
      save.disabled = true;
      status.textContent = "保存しています…";
      try {
        if (checks.browser_notify.checked && globalThis.Notification && Notification.permission === "default") {
          const granted = await Notification.requestPermission();
          if (granted !== "granted") {
            checks.browser_notify.checked = false;
            permNote.textContent = "ブラウザの通知が許可されなかったため、OS通知はオフのまま保存しました。";
          }
        }
        const values = {quiet_start: quietStart.value, quiet_end: quietEnd.value};
        for (const [key] of toggles) values[key] = checks[key].checked;
        await hcPost("notification-prefs.update", {values}, {quiet: true});
        status.textContent = "通知設定を保存しました。";
        broadcastNotifSync();
        await pollNotifications({force: true});
        onSaved?.();
      } catch (err) {
        status.textContent = err.message || "保存できませんでした。静音時間は開始と終了の両方を指定してください。";
      } finally {
        save.disabled = false;
      }
    };
  }).catch(() => {
    status.textContent = "通知設定を読み込めませんでした。";
  });
  return box;
}

async function loadNotifDrawer() {
  const drawer = $("notif-drawer");
  if (!drawer || !notifState.open || !notifEnabled()) return;
  const list = drawer.querySelector(".notif-drawer-list");
  if (!list) return;
  list.replaceChildren(el("p", "通知を読み込んでいます…", "empty"));
  try {
    const params = {actor: hc.actor, limit: 30};
    if (notifState.unreadOnly) params.unread = "1";
    if (notifState.category) params.category = notifState.category;
    const data = await api("hc/notifications", params);
    if (!notifState.open) return;
    notifState.items = data.items || [];
    notifState.unreadTotal = Number(data.unread_total || 0);
    notifState.unreadUrgent = Number(data.unread_urgent || 0);
    notifState.latestId = Number(data.latest_id || 0);
    updateBellBadge();
    if (!notifState.items.length) {
      list.replaceChildren(el("p", notifState.unreadOnly ? "未読の通知はありません。" : "通知はまだありません。", "empty"));
      return;
    }
    list.replaceChildren(...notifState.items.map(item => buildNotificationCard(item, {
      compact: true,
      onChanged: () => loadNotifDrawer(),
    })));
  } catch {
    list.replaceChildren(el("p", "通知を読み込めませんでした。「再読込」でお試しください。", "read-problem"));
  }
}

function renderNotifDrawer() {
  const drawer = $("notif-drawer");
  if (!drawer) return;
  const closeBtn = el("button", null, "text-button notif-close", icon("close"), el("span", "閉じる"), {type: "button"});
  closeBtn.onclick = () => closeNotifDrawer(true);
  const head = el("div", null, "notif-drawer-head",
    el("h2", "通知", null, {id: "notif-drawer-title", tabIndex: -1}),
    el("div", null, "notif-drawer-head-actions",
      el("button", null, "text-button", icon("sliders"), el("span", notifState.showSettings ? "一覧へ" : "設定"), {
        type: "button",
        onclick: () => {notifState.showSettings = !notifState.showSettings; renderNotifDrawer();},
      }),
      closeBtn,
    ),
  );

  if (notifState.showSettings) {
    const body = el("div", null, "notif-drawer-body", buildNotificationPrefsForm({
      onSaved: () => {},
    }));
    drawer.replaceChildren(head, body);
    return;
  }

  const unreadBtn = el("button", "未読", notifState.unreadOnly ? "chip chip-info" : "chip chip-muted", {
    type: "button", "aria-pressed": String(notifState.unreadOnly),
    onclick: () => {notifState.unreadOnly = true; renderNotifDrawer();},
  });
  const allBtn = el("button", "すべて", !notifState.unreadOnly ? "chip chip-info" : "chip chip-muted", {
    type: "button", "aria-pressed": String(!notifState.unreadOnly),
    onclick: () => {notifState.unreadOnly = false; renderNotifDrawer();},
  });
  const readAllBtn = el("button", "すべて既読", "text-button", {
    type: "button",
    disabled: notifState.unreadTotal <= 0,
    onclick: async () => {
      await markAllNotificationsRead(notifState.category);
      renderNotifDrawer();
    },
  });
  const bar = el("div", null, "notif-drawer-bar",
    el("div", null, "chips", unreadBtn, allBtn),
    readAllBtn,
  );
  const list = el("div", null, "notif-drawer-list");
  const foot = el("div", null, "notif-drawer-foot",
    el("button", "連絡・タスク画面を開く", "button button-primary", {
      type: "button",
      onclick: () => {closeNotifDrawer(); setScreen("collab", {section: "notifications"});},
    }),
    el("button", "院内連絡を書く", "button", {
      type: "button",
      onclick: () => {closeNotifDrawer(); openQuickMessageDialog();},
    }),
    el("button", "タスクを割り当て", "button", {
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

document.addEventListener?.("keydown", event => {
  if (event.key === "Escape" && notifState.open && !event.defaultPrevented && !event.isComposing) {
    event.preventDefault();
    closeNotifDrawer(true);
  }
});
document.addEventListener?.("pointerdown", event => {
  if (!notifState.open) return;
  const drawer = $("notif-drawer"), bell = $("notif-bell");
  if (drawer?.contains(event.target) || bell?.contains(event.target)) return;
  closeNotifDrawer(false);
});

// ---------- Quick compose dialogs (from any MCS post, patient sheet, or bell drawer) ----------

function activeStaffOptions() {
  return (hc.staff || []).filter(s => s.active);
}

function openQuickMessageDialog(preset = {}) {
  if (!notifEnabled()) return;
  const dialog = el("dialog", null, "action-review", {"aria-labelledby": "qm-title"});
  const heading = el("h2", "院内連絡を送信", null, {id: "qm-title"});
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
  const bodyInput = el("textarea", null, "", {rows: "4", maxlength: "2000", required: true, placeholder: "連絡内容を入力してください"});
  const pinnedInput = el("input", null, "", {type: "checkbox"});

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
  const submit = el("button", "連絡を送信", "button button-primary", {type: "submit"});

  const content = el("div", null, "review-content",
    reviewField("送信先区分", channel),
    reviewField("重要度", priority),
    reviewField("件名（任意）", titleInput),
    reviewField("本文（必須）", bodyInput),
    mentionChecks.length ? el("fieldset", null, "collab-fieldset", el("legend", "宛先・メンションする職員"), mentionBox) : null,
    el("label", null, "notif-pref-row", pinnedInput, el("span", "重要連絡として上部にピン留めする")),
    errorNote,
  );
  const form = el("form", null, null,
    el("div", null, "review-details", el("div", null, "review-header", heading, contextLine), content),
    el("div", null, "review-actions", cancel, submit),
  );
  form.onsubmit = async event => {
    event.preventDefault();
    const mentions = mentionChecks.filter(cb => cb.checked).map(cb => Number(cb.value));
    if (channel.value === "direct" && !mentions.length) {
      errorNote.textContent = "個別連絡では宛先職員を1人以上選んでください。";
      return;
    }
    if (channel.value === "patient" && !preset.patientId && !preset.projectId) {
      errorNote.textContent = "患者に紐づける場合は、患者画面から開くか連絡・タスク画面で患者を選んでください。";
      return;
    }
    submit.disabled = true;
    errorNote.textContent = "";
    try {
      const values = {
        channel: channel.value,
        priority: priority.value,
        title: titleInput.value.trim(),
        body: bodyInput.value.trim(),
        pinned: pinnedInput.checked,
        mentions,
      };
      if (preset.patientId) values.patient_id = preset.patientId;
      if (preset.projectId) values.project_id = preset.projectId;
      if (preset.mcsMessageId) values.mcs_message_id = preset.mcsMessageId;
      await hcPost("message.create", {values}, {quiet: true});
      dialog.close();
      showNotice("院内連絡を送信しました。", "info");
      broadcastNotifSync();
      pollNotifications({force: true});
      if (hc.mode === "collab" && typeof refreshActiveCollabTab === "function") refreshActiveCollabTab();
    } catch (err) {
      errorNote.textContent = err.message || "送信できませんでした。";
      submit.disabled = false;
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
  const contextLine = preset.patientName || preset.projectId
    ? el("p", `関連: ${preset.patientName || `MCS ID ${preset.projectId}`}${preset.mcsMessageId ? `（投稿 #${preset.mcsMessageId}）` : ""}`, "review-subject")
    : null;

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
  const detailInput = el("textarea", null, "", {rows: "3", maxlength: "2000", placeholder: "背景・引き継ぎメモ（任意）"});
  const errorNote = el("p", "", "state-note", {role: "alert"});
  const cancel = el("button", "キャンセル", "button", {type: "button", onclick: () => dialog.close()});
  const submit = el("button", "タスクを作成", "button button-primary", {type: "submit"});

  const content = el("div", null, "review-content",
    reviewField("タスク名（必須）", titleInput),
    reviewField("担当者", assignee),
    reviewField("優先度", priority),
    el("div", null, "collab-due-row",
      reviewField("期限日", dueDate),
      reviewField("時刻（任意）", dueTime),
    ),
    reviewField("詳細・メモ（任意）", detailInput),
    errorNote,
  );
  const form = el("form", null, null,
    el("div", null, "review-details", el("div", null, "review-header", heading, contextLine), content),
    el("div", null, "review-actions", cancel, submit),
  );
  form.onsubmit = async event => {
    event.preventDefault();
    submit.disabled = true;
    errorNote.textContent = "";
    try {
      const values = {
        title: titleInput.value.trim(),
        detail: detailInput.value.trim(),
        priority: priority.value,
        assignee_staff_id: assignee.value ? Number(assignee.value) : null,
        due_date: dueDate.value || null,
        due_time: dueTime.value || "",
      };
      if (preset.patientId) values.patient_id = preset.patientId;
      if (preset.projectId) values.project_id = preset.projectId;
      if (preset.mcsMessageId) values.mcs_message_id = preset.mcsMessageId;
      await hcPost("task.create", {values}, {quiet: true});
      dialog.close();
      showNotice("タスクを登録しました。", "info");
      broadcastNotifSync();
      pollNotifications({force: true});
      if (hc.mode === "collab" && typeof refreshActiveCollabTab === "function") refreshActiveCollabTab();
    } catch (err) {
      errorNote.textContent = err.message || "タスクを登録できませんでした。";
      submit.disabled = false;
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
  const msgBtn = el("button", null, "text-button", icon("chat"), el("span", "院内連絡"), {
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
