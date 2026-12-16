"use strict";
// Tenant collaboration screen & embedded patient/today widgets:
// notifications center, internal staff messaging (reactions, @mentions, editing, Q&A resolution, bookmarks),
// task assignment board (interactive checklists, bidirectional message links, bookmarks), and shift handover.
const COLLAB_TABS = [
  ["notifications", "通知"],
  ["messages", "院内連絡"],
  ["tasks", "タスク"],
  ["handover", "引き継ぎ"],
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
const TASK_STATUSES = {open: "未着手", in_progress: "進行中", done: "完了", cancelled: "取消"};
const TASK_PRIORITIES = {low: "低", normal: "通常", high: "高", urgent: "緊急"};

const collabState = {
  tab: "notifications",
  focusId: null,
  notifFilter: "all", // "all" | "unread" | "snoozed" | "bookmarked"
  notifCategory: "",
  notifShowPrefs: false,
  msgChannel: "",
  msgMentionsOnly: false,
  msgUnackedOnly: false,
  msgUnresolvedOnly: false,
  msgBookmarkedOnly: false,
  msgQuery: "",
  taskView: "mine",
  taskStatus: "active",
  taskBookmarkedOnly: false,
  taskQuery: "",
  handoverHours: 24,
  patientsCache: null,
  request: 0,
};

function updateCollabNavBadge() {
  for (const btn of ($("hc-modes")?.querySelectorAll("button") || [])) {
    if (btn.screenKey !== "collab") continue;
    btn.querySelectorAll(".nav-badge").forEach(node => node.remove());
    const n = notifState.unreadTotal;
    if (n > 0) {
      const badge = el("span", ` 未読 ${n > 99 ? "99+" : n}`, "nav-badge");
      badge.title = `未読の通知 ${n}件`;
      btn.append(badge);
    }
  }
}

async function ensureCollabPatients() {
  if (Array.isArray(collabState.patientsCache)) return collabState.patientsCache;
  try {
    const data = await api("hc/patients");
    collabState.patientsCache = data.items || [];
  } catch {
    collabState.patientsCache = [];
  }
  return collabState.patientsCache;
}

function patientSelectControl(selectedId = null) {
  const select = el("select", null, "", new Option("患者を紐づけない", ""));
  const list = collabState.patientsCache || [];
  for (const p of list) {
    const label = `${p.name}（台帳ID ${p.patient_id}）`;
    const opt = new Option(label, String(p.patient_id));
    if (selectedId != null && Number(selectedId) === p.patient_id) opt.selected = true;
    select.append(opt);
  }
  return select;
}

function refreshActiveCollabTab() {
  if (hc.mode !== "collab" || !hc.page?.isConnected) return;
  renderCollabBody(hc.page.querySelector(".collab-body"));
}

function showCollab(options = {}) {
  const validTab = COLLAB_TABS.some(([k]) => k === options.section) ? options.section : collabState.tab;
  collabState.tab = validTab;
  collabState.focusId = options.id || null;
  shell.setMode("collab");
  shell.heading("連絡・タスク", "事業所内の通知・メッセージ・タスク・引き継ぎ");
  const tabs = el("div", null, "tabs", {role: "tablist", "aria-label": "連絡・タスクの表示"});
  for (const [key, label] of COLLAB_TABS) {
    const selected = collabState.tab === key;
    const btn = el("button", label, "tab", {
      type: "button", role: "tab", "aria-selected": String(selected), tabIndex: selected ? 0 : -1,
    });
    btn.onclick = () => {
      collabState.tab = key;
      collabState.focusId = null;
      showCollab({section: key});
    };
    tabs.append(btn);
  }
  tabs.onkeydown = event => {
    const buttons = [...tabs.querySelectorAll('[role="tab"]')];
    const idx = buttons.indexOf(document.activeElement);
    if (idx < 0) return;
    let next = -1;
    if (event.key === "ArrowRight") next = (idx + 1) % buttons.length;
    else if (event.key === "ArrowLeft") next = (idx - 1 + buttons.length) % buttons.length;
    else if (event.key === "Home") next = 0;
    else if (event.key === "End") next = buttons.length - 1;
    if (next >= 0) {event.preventDefault(); buttons[next].focus();}
  };
  $("heading-actions").replaceChildren(tabs);

  if (!hc.actor) {
    hcMain(el("section", null, "card",
      el("h2", "操作者を選択してください"),
      el("p", "画面上部で操作者を選ぶと、通知・院内連絡・タスク割り当て・引き継ぎサマリーを利用できます。"),
    ));
    return;
  }

  const body = el("div", null, "collab-body");
  hcMain(body);
  ensureCollabPatients().then(() => {
    if (hc.mode === "collab" && body.isConnected) renderCollabBody(body);
  });
}

function renderCollabBody(container) {
  if (!container || !container.isConnected) return;
  const req = ++collabState.request;
  if (collabState.tab === "notifications") renderNotificationsTab(container, req);
  else if (collabState.tab === "messages") renderMessagesTab(container, req);
  else if (collabState.tab === "tasks") renderTasksTab(container, req);
  else if (collabState.tab === "handover") renderHandoverTab(container, req);
}

// ---------- Tab 1: Notifications ----------

async function renderNotificationsTab(container, req) {
  const filterBar = el("div", null, "collab-toolbar");
  const modeWrap = el("div", null, "chips");
  for (const [mode, label] of [
    ["all", "すべて"],
    ["unread", "未読のみ"],
    ["snoozed", "後で再通知"],
    ["bookmarked", "しおり"],
  ]) {
    modeWrap.append(el("button", label, collabState.notifFilter === mode ? "chip chip-info" : "chip chip-muted", {
      type: "button", "aria-pressed": String(collabState.notifFilter === mode),
      onclick: () => {collabState.notifFilter = mode; renderCollabBody(container);},
    }));
  }
  const catSelect = el("select", null, "",
    new Option("すべての種別", ""),
    ...Object.entries(NOTIF_CATEGORIES).map(([k, v]) => new Option(v.label, k)),
  );
  catSelect.value = collabState.notifCategory;
  catSelect.onchange = () => {collabState.notifCategory = catSelect.value; renderCollabBody(container);};

  const readAllBtn = el("button", "未読をすべて既読", "button", {
    type: "button",
    onclick: async () => {
      readAllBtn.disabled = true;
      await markAllNotificationsRead(collabState.notifCategory);
      renderCollabBody(container);
    },
  });
  const prefsToggle = el("button", null, "button", icon("sliders"), el("span", collabState.notifShowPrefs ? "通知設定を閉じる" : "通知設定"), {
    type: "button",
    onclick: () => {collabState.notifShowPrefs = !collabState.notifShowPrefs; renderCollabBody(container);},
  });
  if (notifState.onDuty) filterBar.append(chip("現在当番中", "info"));
  filterBar.append(modeWrap, el("label", null, "collab-inline-select", el("span", "種別", "sr-only"), catSelect), readAllBtn, prefsToggle);

  const listBox = el("div", null, "collab-list", el("p", "通知を読み込んでいます…", "empty"));
  const prefsPanel = collabState.notifShowPrefs ? buildNotificationPrefsForm() : null;
  container.replaceChildren(filterBar, prefsPanel, listBox);

  try {
    const params = {actor: hc.actor, limit: 60};
    if (collabState.notifFilter === "unread") params.unread = "1";
    else if (collabState.notifFilter === "snoozed") params.snoozed = "1";
    else if (collabState.notifFilter === "bookmarked") params.bookmarked = "1";
    if (collabState.notifCategory) params.category = collabState.notifCategory;
    const data = await api("hc/notifications", params);
    if (req !== collabState.request || !listBox.isConnected) return;
    notifState.unreadTotal = Number(data.unread_total || 0);
    notifState.unreadUrgent = Number(data.unread_urgent || 0);
    notifState.snoozedTotal = Number(data.snoozed_total || 0);
    notifState.bookmarkedTotal = Number(data.bookmarked_total || 0);
    notifState.latestId = Number(data.latest_id || 0);
    updateBellBadge();
    readAllBtn.disabled = notifState.unreadTotal <= 0;
    const items = data.items || [];
    if (!items.length) {
      const emptyText = {
        unread: "未読の通知はありません。",
        snoozed: "スヌーズ（後で再通知）中の通知はありません。",
        bookmarked: "しおりを付けた通知はありません。",
        all: "通知はまだありません。MCSの新着や院内連絡・タスク割り当てがあるとここに届きます。",
      }[collabState.notifFilter];
      listBox.replaceChildren(el("p", emptyText, "empty"));
      return;
    }
    listBox.replaceChildren(...items.map(item => buildNotificationCard(item, {
      onChanged: () => renderCollabBody(container),
    })));
  } catch {
    if (req !== collabState.request || !listBox.isConnected) return;
    listBox.replaceChildren(el("div", null, "read-problem", el("p", "通知を読み込めませんでした。")));
  }
}

// ---------- Tab 2: Internal Tenant Messages ----------

function buildReactionBar(messageId, reactions, onReload) {
  const byKind = new Map((reactions || []).map(r => [r.kind, r]));
  const bar = el("div", null, "collab-reactions", {"aria-label": "リアクションスタンプ"});
  for (const [kind, label] of REACTION_CATALOG) {
    const entry = byKind.get(kind);
    const count = entry?.count || 0;
    const mine = Boolean(entry?.mine);
    const text = count > 0 ? `${label} ${count}` : label;
    const btn = el("button", text, `collab-reaction-btn${mine ? " is-mine" : ""}${count ? " has-count" : ""}`, {
      type: "button",
      "aria-pressed": String(mine),
      title: count ? `${label}: ${entry.actors.join("、")}${mine ? "（もう一度押すと取消）" : ""}` : `「${label}」を押す`,
      onclick: async () => {
        btn.disabled = true;
        try {
          await hcPost("message.react", {message_id: messageId, reaction: kind}, {quiet: true});
          onReload();
        } catch {
          btn.disabled = false;
        }
      },
    });
    bar.append(btn);
  }
  return bar;
}

function buildMessageComposer(onCreated) {
  const details = el("details", null, "card collab-composer");
  const summary = el("summary", null, "collab-composer-summary", icon("chat"), el("span", "新しい院内連絡を書く"));
  const form = el("form", null, "collab-form");

  const channel = el("select", null, "",
    new Option("事業所全体へ連絡", "general"),
    new Option("患者に紐づけて連絡", "patient"),
    new Option("指定した職員へ個別連絡", "direct"),
  );
  const priority = el("select", null, "",
    new Option("通常", "normal"),
    new Option("重要", "important"),
    new Option("緊急", "urgent"),
  );
  const patientSelect = patientSelectControl();
  const titleInput = el("input", null, "", {type: "text", maxlength: "120", placeholder: "件名（任意）"});
  const bodyInput = el("textarea", null, "", {rows: "3", maxlength: "2000", required: true, placeholder: "申し送りや相談内容を入力（@氏名・@当番・@全員 対応、Ctrl/Cmd+Enterで送信）"});
  const needsResInput = el("input", null, "", {type: "checkbox"});
  const pinnedInput = el("input", null, "", {type: "checkbox"});

  const tplBar = el("div", null, "collab-quick-tokens", el("span", "定型文:", "hc-quiet"));
  for (const tpl of MESSAGE_TEMPLATES) {
    tplBar.append(el("button", tpl.label, "chip chip-muted", {
      type: "button",
      onclick: () => {
        if (!titleInput.value.trim()) titleInput.value = tpl.title;
        bodyInput.value = (bodyInput.value ? bodyInput.value + "\n" : "") + tpl.body;
        priority.value = tpl.priority;
        needsResInput.checked = tpl.needsResolution;
        bodyInput.focus();
      },
    }));
  }

  const mentionWrap = el("div", null, "collab-mention-picks");
  const mentionChecks = [];
  for (const s of activeStaffOptions()) {
    if (s.staff_id === hc.actor) continue;
    const cb = el("input", null, "", {type: "checkbox", value: String(s.staff_id)});
    mentionChecks.push(cb);
    mentionWrap.append(el("label", null, "collab-mention-chip", cb, el("span", s.name)));
  }

  const status = el("p", "", "state-note", {role: "alert"});
  const submit = el("button", "連絡を送信", "button button-primary", {type: "submit"});
  const row1 = el("div", null, "collab-form-grid",
    reviewField("区分", channel),
    reviewField("重要度", priority),
    reviewField("関連患者（任意・患者連絡では必須）", patientSelect),
  );
  form.append(
    tplBar,
    row1,
    reviewField("件名（任意）", titleInput),
    reviewField("本文（必須）", bodyInput),
    mentionQuickBar(bodyInput),
    mentionChecks.length ? el("fieldset", null, "collab-fieldset", el("legend", "宛先・メンションする職員"), mentionWrap) : null,
    el("label", null, "notif-pref-row", needsResInput, el("span", "相談・要返答として投稿（解決するまで追跡）")),
    el("label", null, "notif-pref-row", pinnedInput, el("span", "重要連絡として上部にピン留め")),
    el("div", null, "collab-form-actions", submit, status),
  );
  bindCtrlEnterSubmit(bodyInput, form);
  form.onsubmit = async event => {
    event.preventDefault();
    const mentions = mentionChecks.filter(cb => cb.checked).map(cb => Number(cb.value));
    const hasTextMention = /[@＠]\S+/.test(bodyInput.value);
    if (channel.value === "direct" && !mentions.length && !hasTextMention) {
      status.textContent = "個別連絡では宛先職員を選ぶか、本文に @氏名 を入力してください。";
      return;
    }
    if (channel.value === "patient" && !patientSelect.value) {
      status.textContent = "患者連絡では関連患者を選んでください。";
      return;
    }
    submit.disabled = true;
    status.textContent = "";
    try {
      const values = {
        channel: channel.value,
        priority: priority.value,
        title: titleInput.value.trim(),
        body: bodyInput.value.trim(),
        needs_resolution: needsResInput.checked,
        pinned: pinnedInput.checked,
        mentions,
      };
      if (patientSelect.value) values.patient_id = Number(patientSelect.value);
      await hcPost("message.create", {values}, {quiet: true});
      titleInput.value = "";
      bodyInput.value = "";
      needsResInput.checked = false;
      pinnedInput.checked = false;
      for (const cb of mentionChecks) cb.checked = false;
      details.open = false;
      broadcastNotifSync();
      pollNotifications({force: true});
      onCreated();
    } catch (err) {
      status.textContent = err.message || "送信できませんでした。";
    } finally {
      submit.disabled = false;
    }
  };
  details.append(summary, form);
  return details;
}

function buildMessageCard(msg, activeStaffCount, onReload) {
  const focused = collabState.focusId && collabState.focusId === msg.message_id;
  const unresolved = msg.needs_resolution && !msg.resolved;
  const toneCls = msg.priority === "urgent" || unresolved ? " card-warn" : msg.pinned ? " card-info" : "";
  const card = el("article", null, `card collab-msg-card${toneCls}${focused ? " is-focused" : ""}`);

  const chips = el("div", null, "chips",
    chip(MSG_CHANNELS[msg.channel] || msg.channel, msg.channel === "direct" ? "planned" : "muted"),
    msg.priority !== "normal" ? chip(MSG_PRIORITIES[msg.priority], "warn") : null,
    msg.pinned ? chip("ピン留め", "info") : null,
    unresolved ? chip("要返答・未解決", "warn") : msg.resolved ? chip(`解決済み${msg.resolved_by_name ? `（${msg.resolved_by_name}）` : ""}`, "done") : null,
    msg.mentioned_me ? chip("自分宛て", "warn") : null,
    msg.bookmarked ? chip("しおり", "info") : null,
    msg.patient_name ? el("button", `患者: ${msg.patient_name}`, "chip chip-info", {
      type: "button", onclick: () => openPatient(msg.patient_id),
    }) : null,
    msg.project_id ? el("button", `MCS${msg.mcs_message_id ? ` #${msg.mcs_message_id}` : ""}`, "chip chip-planned", {
      type: "button",
      onclick: async () => {
        await setScreen("patients", {view: "mcs", project: msg.project_id});
        if (msg.mcs_message_id && typeof openLinkedMessage === "function") openLinkedMessage(msg.project_id, msg.mcs_message_id);
      },
    }) : null,
  );
  const editedMark = msg.edited_at ? "（編集済み）" : "";
  const head = el("div", null, "card-head",
    el("div", null, "collab-card-title-wrap",
      chips,
      msg.title ? el("h3", msg.title) : null,
    ),
    el("span", `${msg.author_name} · ${postTime(msg.created_at)}${editedMark}`, "hc-quiet"),
  );
  const bodyBox = el("div", null, "collab-msg-body-wrap", el("p", msg.body, "collab-msg-body"));

  const mentionRow = msg.mentions?.length
    ? el("p", `宛先: ${msg.mentions.map(m => `@${m.name}`).join("、")}`, "hc-quiet")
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

  const reactionBar = buildReactionBar(msg.message_id, msg.reactions, onReload);

  const ackNames = (msg.acks || []).map(a => a.name).join("、");
  const ackSummary = el("p", msg.ack_count
    ? `確認済み ${msg.ack_count}名（${ackNames}）`
    : `確認済み 0名（在籍 ${activeStaffCount}名）`, "hc-quiet");

  const actionRow = el("div", null, "card-actions");
  const status = el("span", "", "hc-quiet", {role: "status"});

  const ackBtn = el("button", null, msg.acked_by_me ? "button" : "button button-primary", icon("check"),
    el("span", msg.acked_by_me ? "確認済み" : "確認しました"), {
      type: "button", disabled: msg.acked_by_me,
      onclick: async () => {
        ackBtn.disabled = true;
        try {
          await hcPost("message.ack", {message_id: msg.message_id, note: ""}, {quiet: true});
          broadcastNotifSync();
          pollNotifications({force: true});
          onReload();
        } catch (err) {
          status.textContent = err.message || "記録できませんでした";
          ackBtn.disabled = false;
        }
      },
    });
  actionRow.append(ackBtn);

  if (msg.needs_resolution || msg.resolved) {
    const resBtn = el("button", msg.resolved ? "未解決に戻す" : "解決済みにする", msg.resolved ? "text-button" : "button", {
      type: "button",
      onclick: async () => {
        resBtn.disabled = true;
        try {
          await hcPost("message.resolve", {message_id: msg.message_id, resolved: !msg.resolved, version: msg.version}, {quiet: true});
          onReload();
        } catch (err) {
          status.textContent = err.message || "更新できませんでした";
          resBtn.disabled = false;
        }
      },
    });
    actionRow.append(resBtn);
  }

  const pinBtn = el("button", null, "text-button", icon("pin"), el("span", msg.pinned ? "ピン解除" : "ピン留め"), {
    type: "button",
    onclick: async () => {
      pinBtn.disabled = true;
      try {
        await hcPost("message.pin", {message_id: msg.message_id, pinned: !msg.pinned, version: msg.version}, {quiet: true});
        onReload();
      } catch (err) {
        status.textContent = err.message || "更新できませんでした";
        pinBtn.disabled = false;
      }
    },
  });
  const bmBtn = el("button", null, "text-button", icon("bookmark"), el("span", msg.bookmarked ? "しおり解除" : "しおり"), {
    type: "button",
    "aria-pressed": String(Boolean(msg.bookmarked)),
    onclick: async () => {
      bmBtn.disabled = true;
      try {
        await toggleItemBookmark("message", msg.message_id);
        onReload();
      } catch {
        bmBtn.disabled = false;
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
      defaultTitle: msg.title || msg.body.slice(0, 50),
      defaultDetail: msg.body.slice(0, 400),
      onCreated: onReload,
    }),
  });
  actionRow.append(pinBtn, bmBtn, taskFromMsgBtn);

  if (msg.author_staff_id === hc.actor) {
    const editBtn = el("button", null, "text-button", icon("edit"), el("span", "編集"), {
      type: "button",
      onclick: () => {
        const editForm = el("form", null, "collab-edit-form");
        const tIn = el("input", null, "", {type: "text", maxlength: "120", value: msg.title || "", placeholder: "件名（任意）"});
        const bIn = el("textarea", null, "", {rows: "3", maxlength: "2000", required: true, value: msg.body});
        const saveBtn = el("button", "保存", "button button-primary", {type: "submit"});
        const cancelBtn = el("button", "キャンセル", "button", {
          type: "button", onclick: () => bodyBox.replaceChildren(el("p", msg.body, "collab-msg-body")),
        });
        editForm.append(tIn, bIn, el("div", null, "card-actions", saveBtn, cancelBtn));
        bindCtrlEnterSubmit(bIn, editForm);
        editForm.onsubmit = async ev => {
          ev.preventDefault();
          saveBtn.disabled = true;
          try {
            await hcPost("message.update", {
              message_id: msg.message_id,
              values: {title: tIn.value.trim(), body: bIn.value.trim(), version: msg.version},
            }, {quiet: true});
            broadcastNotifSync();
            pollNotifications({force: true});
            onReload();
          } catch (err) {
            status.textContent = err.message || "保存できませんでした";
            saveBtn.disabled = false;
          }
        };
        bodyBox.replaceChildren(editForm);
        bIn.focus();
      },
    });
    actionRow.append(editBtn);
  }

  if (msg.author_staff_id === hc.actor || hc.staffAdmin) {
    const archiveBtn = el("button", "アーカイブ", "text-button", {
      type: "button",
      onclick: async () => {
        archiveBtn.disabled = true;
        try {
          await hcPost("message.archive", {message_id: msg.message_id, version: msg.version}, {quiet: true});
          onReload();
        } catch (err) {
          status.textContent = err.message || "アーカイブできませんでした";
          archiveBtn.disabled = false;
        }
      },
    });
    actionRow.append(archiveBtn);
  }

  // Thread replies section
  const replies = msg.replies || [];
  const thread = el("details", null, "collab-thread", {open: Boolean(focused || replies.length > 0 && replies.length <= 3)});
  thread.append(el("summary", replies.length ? `返信 ${replies.length}件` : "返信する"));
  const replyList = el("div", null, "collab-reply-list");
  for (const rep of replies) {
    const repBox = el("div", null, "collab-reply-item",
      el("div", null, "collab-reply-meta",
        el("strong", rep.author_name),
        el("span", `${postTime(rep.created_at)}${rep.edited_at ? "（編集済み）" : ""}`, "hc-quiet"),
      ),
      el("p", rep.body),
      buildReactionBar(rep.message_id, rep.reactions, onReload),
    );
    replyList.append(repBox);
  }
  const replyForm = el("form", null, "collab-reply-form");
  const replyInput = el("textarea", null, "", {rows: "2", maxlength: "2000", required: true, placeholder: "返信を入力（@氏名・@当番 対応、Ctrl/Cmd+Enterで送信）"});
  const replySubmit = el("button", "返信を送信", "button", {type: "submit"});
  replyForm.append(replyInput, mentionQuickBar(replyInput), replySubmit);
  bindCtrlEnterSubmit(replyInput, replyForm);
  replyForm.onsubmit = async event => {
    event.preventDefault();
    if (!replyInput.value.trim()) return;
    replySubmit.disabled = true;
    try {
      await hcPost("message.create", {values: {parent_id: msg.message_id, body: replyInput.value.trim()}}, {quiet: true});
      replyInput.value = "";
      broadcastNotifSync();
      pollNotifications({force: true});
      onReload();
    } catch (err) {
      status.textContent = err.message || "返信できませんでした";
      replySubmit.disabled = false;
    }
  };
  thread.append(replyList, replyForm);

  card.append(head, bodyBox, mentionRow, linkedTasksRow, reactionBar, ackSummary, actionRow, status, thread);
  return card;
}

async function renderMessagesTab(container, req) {
  const composer = buildMessageComposer(() => renderCollabBody(container));
  const toolbar = el("div", null, "collab-toolbar");
  const chChips = el("div", null, "chips");
  for (const [key, label] of [["", "すべて"], ["general", "全体連絡"], ["patient", "患者連絡"], ["direct", "個別連絡"]]) {
    chChips.append(el("button", label, collabState.msgChannel === key ? "chip chip-info" : "chip chip-muted", {
      type: "button", "aria-pressed": String(collabState.msgChannel === key),
      onclick: () => {collabState.msgChannel = key; renderCollabBody(container);},
    }));
  }
  const mentionToggle = el("button", "自分宛て", collabState.msgMentionsOnly ? "chip chip-warn" : "chip chip-muted", {
    type: "button", "aria-pressed": String(collabState.msgMentionsOnly),
    onclick: () => {collabState.msgMentionsOnly = !collabState.msgMentionsOnly; renderCollabBody(container);},
  });
  const unackedToggle = el("button", "未確認", collabState.msgUnackedOnly ? "chip chip-info" : "chip chip-muted", {
    type: "button", "aria-pressed": String(collabState.msgUnackedOnly),
    onclick: () => {collabState.msgUnackedOnly = !collabState.msgUnackedOnly; renderCollabBody(container);},
  });
  const unresolvedToggle = el("button", "未解決の相談", collabState.msgUnresolvedOnly ? "chip chip-warn" : "chip chip-muted", {
    type: "button", "aria-pressed": String(collabState.msgUnresolvedOnly),
    onclick: () => {collabState.msgUnresolvedOnly = !collabState.msgUnresolvedOnly; renderCollabBody(container);},
  });
  const bmToggle = el("button", "しおり", collabState.msgBookmarkedOnly ? "chip chip-info" : "chip chip-muted", {
    type: "button", "aria-pressed": String(collabState.msgBookmarkedOnly),
    onclick: () => {collabState.msgBookmarkedOnly = !collabState.msgBookmarkedOnly; renderCollabBody(container);},
  });
  const searchForm = el("form", null, "collab-search-form");
  const searchInput = el("input", null, "", {type: "search", placeholder: "連絡を検索", value: collabState.msgQuery, maxlength: "120"});
  searchForm.append(searchInput, el("button", "検索", "button", {type: "submit"}));
  searchForm.onsubmit = event => {event.preventDefault(); collabState.msgQuery = searchInput.value.trim(); renderCollabBody(container);};
  toolbar.append(chChips, el("div", null, "chips", mentionToggle, unackedToggle, unresolvedToggle, bmToggle), searchForm);

  const listBox = el("div", null, "collab-list", el("p", "院内連絡を読み込んでいます…", "empty"));
  container.replaceChildren(composer, toolbar, listBox);

  try {
    const params = {actor: hc.actor, limit: 40};
    if (collabState.msgChannel) params.channel = collabState.msgChannel;
    if (collabState.msgMentionsOnly) params.mentions = "1";
    if (collabState.msgUnackedOnly) params.unacked = "1";
    if (collabState.msgUnresolvedOnly) params.unresolved = "1";
    if (collabState.msgBookmarkedOnly) params.bookmarked = "1";
    if (collabState.msgQuery) params.q = collabState.msgQuery;
    const data = await api("hc/messages", params);
    if (req !== collabState.request || !listBox.isConnected) return;
    const items = data.items || [];
    if (!items.length) {
      listBox.replaceChildren(el("p", "該当する院内連絡はありません。「新しい院内連絡を書く」から申し送りや相談を投稿できます。", "empty"));
      return;
    }
    listBox.replaceChildren(...items.map(msg => buildMessageCard(msg, data.active_staff_count || 0, () => renderCollabBody(container))));
    listBox.querySelector(".is-focused")?.scrollIntoView({block: "nearest"});
  } catch {
    if (req !== collabState.request || !listBox.isConnected) return;
    listBox.replaceChildren(el("div", null, "read-problem", el("p", "院内連絡を読み込めませんでした。")));
  }
}

// ---------- Tab 3: Task Assignment ----------

function buildTaskComposer(onCreated) {
  const details = el("details", null, "card collab-composer");
  const summary = el("summary", null, "collab-composer-summary", icon("task"), el("span", "新しいタスクを割り当てる"));
  const form = el("form", null, "collab-form");

  const titleInput = el("input", null, "", {type: "text", maxlength: "160", required: true, placeholder: "やることを入力（例：申し送り事項の確認）"});
  const assignee = el("select", null, "", new Option("未割当（誰でも引き受け可）", ""));
  for (const s of activeStaffOptions()) {
    assignee.append(new Option(s.name + (s.staff_id === hc.actor ? "（自分）" : ""), String(s.staff_id)));
  }
  const priority = el("select", null, "",
    new Option("通常", "normal"),
    new Option("高", "high"),
    new Option("緊急", "urgent"),
    new Option("低", "low"),
  );
  const dueDate = el("input", null, "", {type: "date", value: siteToday()});
  const dueTime = el("input", null, "", {type: "time", value: ""});
  const patientSelect = patientSelectControl();
  const checklistInput = el("textarea", null, "", {rows: "2", maxlength: "1500", placeholder: "1行に1項目ずつ入力するとチェックリストになります（任意）"});
  const detailInput = el("textarea", null, "", {rows: "2", maxlength: "2000", placeholder: "詳細・引き継ぎメモ（任意、Ctrl/Cmd+Enterで作成）"});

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

  const status = el("p", "", "state-note", {role: "alert"});
  const submit = el("button", "タスクを作成", "button button-primary", {type: "submit"});

  form.append(
    tplBar,
    reviewField("タスク名（必須）", titleInput),
    el("div", null, "collab-form-grid",
      reviewField("担当者", assignee),
      reviewField("優先度", priority),
      reviewField("関連患者（任意）", patientSelect),
    ),
    el("div", null, "collab-due-row",
      reviewField("期限日", dueDate),
      reviewField("時刻（任意）", dueTime),
    ),
    reviewField("手順チェックリスト（任意・1行1項目）", checklistInput),
    reviewField("詳細（任意）", detailInput),
    el("div", null, "collab-form-actions", submit, status),
  );
  bindCtrlEnterSubmit(detailInput, form);
  bindCtrlEnterSubmit(checklistInput, form);
  form.onsubmit = async event => {
    event.preventDefault();
    submit.disabled = true;
    status.textContent = "";
    try {
      const checklist = checklistInput.value.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
      const values = {
        title: titleInput.value.trim(),
        detail: detailInput.value.trim(),
        priority: priority.value,
        assignee_staff_id: assignee.value ? Number(assignee.value) : null,
        checklist,
        due_date: dueDate.value || null,
        due_time: dueTime.value || "",
      };
      if (patientSelect.value) values.patient_id = Number(patientSelect.value);
      await hcPost("task.create", {values}, {quiet: true});
      titleInput.value = "";
      checklistInput.value = "";
      detailInput.value = "";
      details.open = false;
      broadcastNotifSync();
      pollNotifications({force: true});
      onCreated();
    } catch (err) {
      status.textContent = err.message || "タスクを登録できませんでした。";
    } finally {
      submit.disabled = false;
    }
  };
  details.append(summary, form);
  return details;
}

function buildChecklistSection(task, statusLine, onReload) {
  const items = task.checklist || [];
  const box = el("div", null, "collab-checklist");
  if (items.length) {
    box.append(el("div", null, "collab-checklist-head",
      el("span", `手順 ${task.checklist_done}/${task.checklist_total} 完了`, "hc-quiet"),
    ));
    for (const entry of items) {
      const cb = el("input", null, "", {type: "checkbox", checked: Boolean(entry.done)});
      const row = el("label", null, `collab-check-item${entry.done ? " is-done" : ""}`, cb, el("span", entry.text));
      cb.onchange = async () => {
        cb.disabled = true;
        try {
          await hcPost("task.toggle-check", {
            task_id: task.task_id, item_id: entry.id, done: cb.checked, version: task.version,
          }, {quiet: true});
          onReload();
        } catch (err) {
          statusLine.textContent = err.message || "チェックを更新できませんでした";
          cb.checked = !cb.checked;
          cb.disabled = false;
        }
      };
      box.append(row);
    }
  }
  if ((task.status === "open" || task.status === "in_progress") && items.length < 30) {
    const addForm = el("form", null, "collab-check-add");
    const addInput = el("input", null, "", {type: "text", maxlength: "160", placeholder: "＋ 手順項目を追加…"});
    const addBtn = el("button", "追加", "text-button", {type: "submit"});
    addForm.append(addInput, addBtn);
    addForm.onsubmit = async ev => {
      ev.preventDefault();
      const text = addInput.value.trim();
      if (!text) return;
      addBtn.disabled = true;
      try {
        const nextList = [...items.map(i => ({id: i.id, text: i.text, done: Boolean(i.done)})), {text, done: false}];
        await hcPost("task.update", {
          task_id: task.task_id, values: {checklist: nextList, version: task.version},
        }, {quiet: true});
        onReload();
      } catch (err) {
        statusLine.textContent = err.message || "項目を追加できませんでした";
        addBtn.disabled = false;
      }
    };
    box.append(addForm);
  }
  return box;
}

function buildTaskCard(task, onReload) {
  const focused = collabState.focusId && collabState.focusId === task.task_id;
  const cardTone = task.overdue ? " card-warn"
    : task.status === "done" ? " card-done"
      : task.status === "cancelled" ? " card-cancelled"
        : task.status === "in_progress" ? " card-planned" : "";
  const card = el("article", null, `card collab-task-card${cardTone}${focused ? " is-focused" : ""}`);

  const statusTone = task.status === "done" ? "done" : task.status === "cancelled" ? "cancelled" : task.status === "in_progress" ? "planned" : "muted";
  const prioTone = task.priority === "urgent" || task.priority === "high" ? "warn" : "muted";
  const chips = el("div", null, "chips",
    chip(TASK_STATUSES[task.status] || task.status, statusTone),
    chip(`優先度: ${TASK_PRIORITIES[task.priority] || task.priority}`, prioTone),
    task.overdue ? chip("期限超過", "warn") : task.due_today ? chip("本日締切", "info") : null,
    task.due_date ? chip(`期限 ${dayLabel(task.due_date)}${task.due_time ? " " + task.due_time : ""}`, task.overdue ? "warn" : "muted") : null,
    task.checklist_total > 0 ? chip(`手順 ${task.checklist_done}/${task.checklist_total}`, task.checklist_done === task.checklist_total ? "done" : "info") : null,
    task.bookmarked ? chip("しおり", "info") : null,
    task.patient_name ? el("button", `患者: ${task.patient_name}`, "chip chip-info", {
      type: "button", onclick: () => openPatient(task.patient_id),
    }) : null,
    task.project_id ? el("button", `MCS${task.mcs_message_id ? ` #${task.mcs_message_id}` : ""}`, "chip chip-planned", {
      type: "button",
      onclick: async () => {
        await setScreen("patients", {view: "mcs", project: task.project_id});
        if (task.mcs_message_id && typeof openLinkedMessage === "function") openLinkedMessage(task.project_id, task.mcs_message_id);
      },
    }) : null,
    task.source_message_id ? el("button", `元の連絡: ${task.source_message_label || `#${task.source_message_id}`}`, "chip chip-muted", {
      type: "button",
      onclick: () => setScreen("collab", {section: "messages", id: task.source_message_id}),
    }) : null,
  );
  const metaText = `担当: ${task.assignee_name || "未割当"} / 依頼: ${task.creator_name}`;
  const head = el("div", null, "card-head",
    el("div", null, "collab-card-title-wrap", chips, el("h3", task.title)),
    el("span", metaText, "hc-quiet"),
  );
  const detailNode = task.detail ? el("p", task.detail, "collab-msg-body") : null;
  const doneNote = task.status === "done" && task.completed_at
    ? el("p", `完了: ${task.completed_by_name || ""}（${postTime(task.completed_at)}）${task.completion_note ? ` — ${task.completion_note}` : ""}`, "hc-quiet")
    : null;

  const actions = el("div", null, "card-actions");
  const statusLine = el("span", "", "hc-quiet", {role: "status"});
  const checklistNode = buildChecklistSection(task, statusLine, onReload);

  const applyUpdate = async (patch, label) => {
    statusLine.textContent = "更新しています…";
    try {
      await hcPost("task.update", {task_id: task.task_id, values: {...patch, version: task.version}}, {quiet: true});
      broadcastNotifSync();
      pollNotifications({force: true});
      onReload();
    } catch (err) {
      statusLine.textContent = err.message || `${label}できませんでした`;
    }
  };

  if (task.status === "open") {
    actions.append(
      el("button", "着手する", "button", {type: "button", onclick: () => applyUpdate({status: "in_progress", assignee_staff_id: task.assignee_staff_id || hc.actor}, "着手")}),
      el("button", "完了にする", "button button-primary", {type: "button", onclick: () => applyUpdate({status: "done", assignee_staff_id: task.assignee_staff_id || hc.actor}, "完了")}),
    );
  } else if (task.status === "in_progress") {
    actions.append(
      el("button", "完了にする", "button button-primary", {type: "button", onclick: () => applyUpdate({status: "done"}, "完了")}),
      el("button", "未着手へ戻す", "text-button", {type: "button", onclick: () => applyUpdate({status: "open"}, "戻す")}),
    );
  } else {
    actions.append(
      el("button", "再開する", "button", {type: "button", onclick: () => applyUpdate({status: "open"}, "再開")}),
    );
  }
  if (task.assignee_staff_id !== hc.actor && (task.status === "open" || task.status === "in_progress")) {
    actions.append(el("button", "自分が引き受ける", "text-button", {
      type: "button", onclick: () => applyUpdate({assignee_staff_id: hc.actor}, "引き受け"),
    }));
  }
  if (task.status === "open" || task.status === "in_progress") {
    const reassign = el("select", null, "collab-reassign", new Option("担当変更…", ""), new Option("未割当にする", "none"));
    for (const s of activeStaffOptions()) {
      if (s.staff_id === task.assignee_staff_id) continue;
      reassign.append(new Option(`${s.name} へ変更`, String(s.staff_id)));
    }
    reassign.setAttribute("aria-label", "担当者を変更");
    reassign.onchange = () => {
      if (!reassign.value) return;
      const nextStaff = reassign.value === "none" ? null : Number(reassign.value);
      applyUpdate({assignee_staff_id: nextStaff}, "担当変更");
    };
    actions.append(reassign);
    actions.append(el("button", "取消", "text-button", {
      type: "button", onclick: () => applyUpdate({status: "cancelled"}, "取消"),
    }));
  }
  const bmBtn = el("button", null, "text-button", icon("bookmark"), el("span", task.bookmarked ? "しおり解除" : "しおり"), {
    type: "button",
    "aria-pressed": String(Boolean(task.bookmarked)),
    onclick: async () => {
      bmBtn.disabled = true;
      try {
        await toggleItemBookmark("task", task.task_id);
        onReload();
      } catch {
        bmBtn.disabled = false;
      }
    },
  });
  actions.append(bmBtn);

  // Comments
  const comments = task.comments || [];
  const commentBox = el("details", null, "collab-thread", {open: Boolean(focused || comments.length > 0 && comments.length <= 3)});
  commentBox.append(el("summary", comments.length ? `経過メモ・コメント ${comments.length}件` : "経過メモを書く"));
  const commentList = el("div", null, "collab-reply-list");
  for (const c of comments) {
    commentList.append(el("div", null, "collab-reply-item",
      el("div", null, "collab-reply-meta", el("strong", c.author_name), el("span", postTime(c.created_at), "hc-quiet")),
      el("p", c.body),
    ));
  }
  const commentForm = el("form", null, "collab-reply-form");
  const commentInput = el("textarea", null, "", {rows: "2", maxlength: "1000", required: true, placeholder: "進捗や申し送りメモを追記（@氏名・@当番 対応、Ctrl/Cmd+Enterで送信）"});
  const commentBtn = el("button", "メモを追加", "button", {type: "submit"});
  commentForm.append(commentInput, mentionQuickBar(commentInput), commentBtn);
  bindCtrlEnterSubmit(commentInput, commentForm);
  commentForm.onsubmit = async event => {
    event.preventDefault();
    if (!commentInput.value.trim()) return;
    commentBtn.disabled = true;
    try {
      await hcPost("task.comment", {task_id: task.task_id, body: commentInput.value.trim()}, {quiet: true});
      commentInput.value = "";
      broadcastNotifSync();
      pollNotifications({force: true});
      onReload();
    } catch (err) {
      statusLine.textContent = err.message || "追記できませんでした";
      commentBtn.disabled = false;
    }
  };
  commentBox.append(commentList, commentForm);

  card.append(head, detailNode, checklistNode, doneNote, actions, statusLine, commentBox);
  return card;
}

async function renderTasksTab(container, req) {
  const composer = buildTaskComposer(() => renderCollabBody(container));
  const summaryBar = el("div", null, "collab-summary-strip");
  const toolbar = el("div", null, "collab-toolbar");
  const viewChips = el("div", null, "chips");
  for (const [key, label] of [["mine", "自分の担当"], ["created", "自分が依頼"], ["unassigned", "未割当"], ["overdue", "期限超過"], ["all", "すべて"]]) {
    viewChips.append(el("button", label, collabState.taskView === key ? "chip chip-info" : "chip chip-muted", {
      type: "button", "aria-pressed": String(collabState.taskView === key),
      onclick: () => {collabState.taskView = key; renderCollabBody(container);},
    }));
  }
  const bmToggle = el("button", "しおり", collabState.taskBookmarkedOnly ? "chip chip-info" : "chip chip-muted", {
    type: "button", "aria-pressed": String(collabState.taskBookmarkedOnly),
    onclick: () => {collabState.taskBookmarkedOnly = !collabState.taskBookmarkedOnly; renderCollabBody(container);},
  });
  const statusSelect = el("select", null, "",
    new Option("未完了（未着手・進行中）", "active"),
    new Option("完了済み", "done"),
    new Option("取消済み", "cancelled"),
    new Option("すべての状態", "all"),
  );
  statusSelect.value = collabState.taskStatus;
  statusSelect.onchange = () => {collabState.taskStatus = statusSelect.value; renderCollabBody(container);};

  const searchForm = el("form", null, "collab-search-form");
  const searchInput = el("input", null, "", {type: "search", placeholder: "タスクを検索", value: collabState.taskQuery, maxlength: "120"});
  searchForm.append(searchInput, el("button", "検索", "button", {type: "submit"}));
  searchForm.onsubmit = event => {event.preventDefault(); collabState.taskQuery = searchInput.value.trim(); renderCollabBody(container);};
  toolbar.append(viewChips, bmToggle, el("label", null, "collab-inline-select", el("span", "状態", "sr-only"), statusSelect), searchForm);

  const listBox = el("div", null, "collab-list", el("p", "タスクを読み込んでいます…", "empty"));
  container.replaceChildren(composer, summaryBar, toolbar, listBox);

  try {
    const params = {actor: hc.actor, view: collabState.taskView, status: collabState.taskStatus};
    if (collabState.taskBookmarkedOnly) params.bookmarked = "1";
    if (collabState.taskQuery) params.q = collabState.taskQuery;
    const data = await api("hc/tasks", params);
    if (req !== collabState.request || !listBox.isConnected) return;
    const c = data.counts || {};
    summaryBar.replaceChildren(
      chip(`自分担当 ${c.mine_open || 0}件`, "planned"),
      chip(`未割当 ${c.unassigned_open || 0}件`, c.unassigned_open ? "info" : "muted"),
      chip(`期限超過 ${c.overdue || 0}件`, c.overdue ? "warn" : "muted"),
      chip(`本日締切 ${c.due_today || 0}件`, c.due_today ? "info" : "muted"),
    );
    const items = data.items || [];
    if (!items.length) {
      listBox.replaceChildren(el("p", "該当するタスクはありません。「新しいタスクを割り当てる」から作成できます。", "empty"));
      return;
    }
    listBox.replaceChildren(...items.map(task => buildTaskCard(task, () => renderCollabBody(container))));
    listBox.querySelector(".is-focused")?.scrollIntoView({block: "nearest"});
  } catch {
    if (req !== collabState.request || !listBox.isConnected) return;
    listBox.replaceChildren(el("div", null, "read-problem", el("p", "タスクを読み込めませんでした。")));
  }
}

// ---------- Tab 4: Shift Handover Summary ----------

async function renderHandoverTab(container, req) {
  const toolbar = el("div", null, "collab-toolbar");
  const hoursWrap = el("div", null, "chips");
  for (const h of [12, 24, 48, 72]) {
    hoursWrap.append(el("button", `直近 ${h}時間`, collabState.handoverHours === h ? "chip chip-info" : "chip chip-muted", {
      type: "button", "aria-pressed": String(collabState.handoverHours === h),
      onclick: () => {collabState.handoverHours = h; renderCollabBody(container);},
    }));
  }
  const quickMsg = el("button", "引き継ぎ連絡を書く", "button", {
    type: "button",
    onclick: () => openQuickMessageDialog({channel: "general", defaultTitle: "シフト引き継ぎ", onCreated: () => renderCollabBody(container)}),
  });
  toolbar.append(hoursWrap, quickMsg);

  const content = el("div", null, "collab-handover-grid", el("p", "引き継ぎ情報をまとめています…", "empty"));
  container.replaceChildren(toolbar, content);

  try {
    const data = await api("hc/handover", {actor: hc.actor, hours: collabState.handoverHours});
    if (req !== collabState.request || !content.isConnected) return;
    const c = data.counts || {};
    const dutyNames = (data.duty_staff || []).map(s => s.name).join("、");
    const statsStrip = el("div", null, "collab-summary-strip",
      dutyNames ? chip(`現在の当番: ${dutyNames}`, "info") : null,
      chip(`未解決の相談 ${c.unresolved_messages || 0}件`, c.unresolved_messages ? "warn" : "done"),
      chip(`未確認の重要連絡 ${c.unacked_messages || 0}件`, c.unacked_messages ? "warn" : "done"),
      chip(`期限超過タスク ${c.overdue_tasks || 0}件`, c.overdue_tasks ? "warn" : "done"),
      chip(`本日締切タスク ${c.due_today_tasks || 0}件`, c.due_today_tasks ? "info" : "muted"),
      chip(`MCS新着 ${c.mcs_recent || 0}件（未読 ${c.mcs_unread || 0}）`, c.mcs_unread ? "planned" : "muted"),
    );

    const msgSec = el("section", null, "card", el("div", null, "card-head", el("h3", "重要・未解決・直近の院内連絡")));
    if (!(data.messages || []).length) {
      msgSec.append(el("p", "この期間の重要な院内連絡はありません。", "hc-quiet"));
    } else {
      for (const m of data.messages) {
        const unresolved = m.needs_resolution && !m.resolved_at;
        const row = el("div", null, "collab-handover-row",
          el("div", null, "collab-handover-main",
            el("div", null, "chips",
              unresolved ? chip("未解決の相談", "warn") : null,
              m.pinned ? chip("ピン留め", "info") : null,
              m.priority !== "normal" ? chip(MSG_PRIORITIES[m.priority], "warn") : null,
              m.patient_name ? chip(m.patient_name, "muted") : null,
              m.acked_by_me ? chip("確認済み", "done") : chip("未確認", "warn"),
            ),
            el("strong", m.title || m.body.slice(0, 60)),
            el("p", `${m.author_name} · ${postTime(m.created_at)} — ${m.body.slice(0, 120)}`, "hc-quiet"),
          ),
          el("div", null, "card-actions",
            !m.acked_by_me ? el("button", "確認済みにする", "button", {
              type: "button",
              onclick: async () => {
                await hcPost("message.ack", {message_id: m.message_id, note: ""}, {quiet: true});
                broadcastNotifSync();
                pollNotifications({force: true});
                renderCollabBody(container);
              },
            }) : null,
            el("button", "開く", "text-button", {
              type: "button",
              onclick: () => setScreen("collab", {section: "messages", id: m.message_id}),
            }),
          ),
        );
        msgSec.append(row);
      }
    }

    const taskSec = el("section", null, "card", el("div", null, "card-head", el("h3", "未完了・要対応タスク")));
    if (!(data.tasks || []).length) {
      taskSec.append(el("p", "未完了のタスクはありません。", "hc-quiet"));
    } else {
      for (const t of data.tasks) {
        const row = el("div", null, "collab-handover-row",
          el("div", null, "collab-handover-main",
            el("div", null, "chips",
              t.overdue ? chip("期限超過", "warn") : t.due_today ? chip("本日締切", "info") : chip(TASK_STATUSES[t.status], "muted"),
              t.patient_name ? chip(t.patient_name, "muted") : null,
              t.due_date ? chip(dayLabel(t.due_date), t.overdue ? "warn" : "muted") : null,
            ),
            el("strong", t.title),
            el("p", `担当: ${t.assignee_name || "未割当"} / 依頼: ${t.creator_name}`, "hc-quiet"),
          ),
          el("div", null, "card-actions",
            el("button", "完了", "button", {
              type: "button",
              onclick: async () => {
                await hcPost("task.update", {task_id: t.task_id, values: {status: "done", version: t.version}}, {quiet: true});
                broadcastNotifSync();
                pollNotifications({force: true});
                renderCollabBody(container);
              },
            }),
            el("button", "開く", "text-button", {
              type: "button",
              onclick: () => setScreen("collab", {section: "tasks", id: t.task_id}),
            }),
          ),
        );
        taskSec.append(row);
      }
    }

    const mcsSec = el("section", null, "card", el("div", null, "card-head", el("h3", "直近のMCS受信")));
    if (!(data.mcs_recent || []).length) {
      mcsSec.append(el("p", "この期間の新しいMCS受信通知はありません。", "hc-quiet"));
    } else {
      for (const n of data.mcs_recent) {
        mcsSec.append(buildNotificationCard(n, {compact: true, onChanged: () => renderCollabBody(container)}));
      }
    }

    content.replaceChildren(statsStrip, msgSec, taskSec, mcsSec);
  } catch {
    if (req !== collabState.request || !content.isConnected) return;
    content.replaceChildren(el("div", null, "read-problem", el("p", "引き継ぎ情報を読み込めませんでした。")));
  }
}

// ---------- Embedded widgets for Patient Sheet and Today Screen ----------

function patientCollabCard(patient, mcsLink, current) {
  if (!notifEnabled() || !patient?.patient_id) return null;
  const body = el("div", null, "sheet-collab-body", el("p", "院内連絡とタスクを確認しています…", "hc-quiet"));
  const projectId = mcsLink?.project_id || null;
  const load = async () => {
    try {
      const data = await api("hc/patient-collab", {actor: hc.actor, patient: patient.patient_id});
      if (!current() || !body.isConnected) return;
      const tasks = data.tasks || [], msgs = data.messages || [];
      if (!tasks.length && !msgs.length) {
        body.replaceChildren(el("p", "この患者に紐づく未完了のタスクや院内連絡はありません。", "hc-quiet"));
        return;
      }
      const nodes = [];
      if (tasks.length) {
        nodes.push(el("h4", `未完了タスク ${tasks.length}件`));
        for (const t of tasks) {
          nodes.push(el("div", null, "collab-handover-row",
            el("div", null, "collab-handover-main",
              el("div", null, "chips",
                t.overdue ? chip("期限超過", "warn") : t.due_today ? chip("本日締切", "info") : chip(TASK_STATUSES[t.status], "muted"),
                t.due_date ? chip(dayLabel(t.due_date), t.overdue ? "warn" : "muted") : null,
              ),
              el("strong", t.title),
              el("p", `担当: ${t.assignee_name || "未割当"}`, "hc-quiet"),
            ),
            el("div", null, "card-actions",
              el("button", "完了", "button", {
                type: "button",
                onclick: async () => {
                  await hcPost("task.update", {task_id: t.task_id, values: {status: "done", version: t.version}}, {quiet: true});
                  broadcastNotifSync();
                  pollNotifications({force: true});
                  load();
                },
              }),
              el("button", "詳細", "text-button", {
                type: "button",
                onclick: () => setScreen("collab", {section: "tasks", id: t.task_id}),
              }),
            ),
          ));
        }
      }
      if (msgs.length) {
        nodes.push(el("h4", `最近の院内連絡 ${msgs.length}件`));
        for (const m of msgs) {
          const unresolved = m.needs_resolution && !m.resolved_at;
          nodes.push(el("div", null, "collab-handover-row",
            el("div", null, "collab-handover-main",
              el("div", null, "chips",
                unresolved ? chip("未解決の相談", "warn") : null,
                m.pinned ? chip("ピン留め", "info") : null,
                m.acked_by_me ? chip("確認済み", "done") : chip("未確認", "warn"),
              ),
              el("strong", m.title || m.body.slice(0, 60)),
              el("p", `${m.author_name} · ${postTime(m.created_at)}${m.reply_count ? ` · 返信 ${m.reply_count}` : ""}`, "hc-quiet"),
            ),
            el("div", null, "card-actions",
              el("button", "開く", "text-button", {
                type: "button",
                onclick: () => setScreen("collab", {section: "messages", id: m.message_id}),
              }),
            ),
          ));
        }
      }
      body.replaceChildren(...nodes);
    } catch {
      if (current() && body.isConnected) body.replaceChildren(el("p", "院内連絡・タスクを読み込めませんでした。", "hc-quiet"));
    }
  };
  load();
  const actions = [
    el("button", "＋ 院内連絡", "button", {
      type: "button",
      onclick: () => openQuickMessageDialog({channel: "patient", patientId: patient.patient_id, patientName: patient.name, projectId, onCreated: load}),
    }),
    el("button", "＋ タスク追加", "button", {
      type: "button",
      onclick: () => openQuickTaskDialog({patientId: patient.patient_id, patientName: patient.name, projectId, onCreated: load}),
    }),
  ];
  return card("この患者の院内連絡・タスク", [body], {wide: true, actions});
}

function attachTodayCollabStrip(host) {
  if (!notifEnabled() || !host) return;
  const slot = el("div", null, "today-collab-slot");
  host.prepend(slot);
  api("hc/handover", {actor: hc.actor, hours: 24}).then(data => {
    if (!slot.isConnected || !data?.counts) return;
    const c = data.counts;
    const items = [];
    if (notifState.unreadTotal > 0) {
      items.push(el("button", `未読通知 ${notifState.unreadTotal}件`, "chip chip-info", {
        type: "button", onclick: () => setScreen("collab", {section: "notifications"}),
      }));
    }
    if (c.overdue_tasks > 0) {
      items.push(el("button", `期限超過タスク ${c.overdue_tasks}件`, "chip chip-warn", {
        type: "button", onclick: () => {collabState.taskView = "overdue"; setScreen("collab", {section: "tasks"});},
      }));
    }
    if (c.due_today_tasks > 0) {
      items.push(el("button", `本日締切タスク ${c.due_today_tasks}件`, "chip chip-planned", {
        type: "button", onclick: () => setScreen("collab", {section: "tasks"}),
      }));
    }
    if (c.unresolved_messages > 0) {
      items.push(el("button", `未解決の相談 ${c.unresolved_messages}件`, "chip chip-warn", {
        type: "button", onclick: () => {collabState.msgUnresolvedOnly = true; setScreen("collab", {section: "messages"});},
      }));
    }
    if (c.unacked_messages > 0) {
      items.push(el("button", `未確認の重要連絡 ${c.unacked_messages}件`, "chip chip-info", {
        type: "button", onclick: () => {collabState.msgUnackedOnly = true; setScreen("collab", {section: "messages"});},
      }));
    }
    if (!items.length) return;
    slot.replaceChildren(el("section", null, "card today-collab-banner",
      el("strong", "事業所内の動き"),
      el("div", null, "chips", ...items),
      el("button", "引き継ぎを開く", "text-button", {
        type: "button", onclick: () => setScreen("collab", {section: "handover"}),
      }),
    ));
  }).catch(() => {});
}

hcScreens.register("collab", {
  label: "連絡・タスク",
  order: 15,
  show: options => showCollab(options),
  available: () => Boolean(hc.enabled && !hc.readOnly),
  listKind: "none",
});
