"use strict";
// Tenant collaboration screen & embedded patient/today widgets:
// - In-place single-card DOM patching (zero full-list redraws on reactions, acks, pins, edits, replies, checklists)
// - Separated toolbar/composer & list host so live debounced search and background sync never drop focus or drafts
// - Structured rich message rendering (@mention pills & clean quote blocks without innerHTML), quote-reply, reply editing
// - Skeleton loading on first fetch, top progress bar on revalidation, and keyset cursor pagination.
const COLLAB_TABS = [
  ["notifications", "通知"],
  ["messages", "テナント内連絡"],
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

function freshMessageDraft() {
  return {
    open: false,
    channel: "general",
    priority: "normal",
    patientId: "",
    title: "",
    body: "",
    needsResolution: false,
    pinned: false,
    mentions: [],
  };
}

const collabState = {
  tab: "notifications",
  focusId: null,
  notifFilter: "all", // "all" | "unread" | "snoozed" | "bookmarked"
  notifCategory: "",
  notifShowPrefs: false,
  notifNextBefore: null,
  notifItems: [],
  msgChannel: "",
  msgMentionsOnly: false,
  msgUnackedOnly: false,
  msgUnresolvedOnly: false,
  msgBookmarkedOnly: false,
  msgQuery: "",
  msgNextBefore: null,
  msgItems: [],
  activeStaffCount: 0,
  msgDraft: freshMessageDraft(),
  msgDraftsByActor: new Map(),
  taskView: "mine",
  taskStatus: "active",
  taskBookmarkedOnly: false,
  taskQuery: "",
  taskNextBefore: null,
  taskItems: [],
  handoverHours: 24,
  patientsCache: null,
  request: 0,
  listAbort: null,
  reloadList: null,
};

function beginCollabListFetch() {
  try {collabState.listAbort?.abort();} catch {}
  collabState.listAbort = globalThis.AbortController ? new AbortController() : null;
  return {req: ++collabState.request, signal: collabState.listAbort?.signal || null};
}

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

async function ensureCollabPatients() {
  if (Array.isArray(collabState.patientsCache)) return collabState.patientsCache;
  try {
    const data = await api("hc/patients");
    collabState.patientsCache = Array.isArray(data?.items) ? data.items : [];
    return collabState.patientsCache;
  } catch {
    collabState.patientsCache = null;
    return [];
  }
}

function patientSelectControl(selectedId = null) {
  const select = el("select", null, "", new Option("患者を紐づけない", ""));
  const list = collabState.patientsCache || [];
  for (const p of list) {
    const label = `${p.name}（台帳ID ${p.patient_id}）`;
    const opt = new Option(label, String(p.patient_id));
    if (selectedId != null && String(selectedId) !== "" && Number(selectedId) === p.patient_id) opt.selected = true;
    select.append(opt);
  }
  return select;
}

function isUserEditingInsideList(container) {
  const listHost = container?.querySelector?.(".collab-list");
  if (!listHost) return false;
  if (listHost.querySelector(".collab-edit-form")) return true;
  for (const box of listHost.querySelectorAll?.("textarea") || []) {
    if (box.value?.trim()) return true;
  }
  for (const inp of listHost.querySelectorAll?.("input") || []) {
    if (inp.type === "text" && inp.value?.trim()) return true;
  }
  const active = document.activeElement;
  if (active && listHost.contains(active) && (active.tagName === "TEXTAREA" || active.tagName === "INPUT")) {
    return Boolean(active.value?.trim());
  }
  return false;
}

function refreshActiveCollabTab({background = false} = {}) {
  if (hc.mode !== "collab" || !hc.page?.isConnected) return;
  const container = hc.page.querySelector(".collab-body");
  if (!container) return;
  if (background && isUserEditingInsideList(container)) return;
  if (typeof collabState.reloadList === "function") {
    collabState.reloadList({preserveComposer: true, background});
    return;
  }
  renderCollabBody(container);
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

function buildMentionMatcher() {
  const staff = activeStaffOptions();
  const me = staff.find(s => s.staff_id === hc.actor);
  const myNames = new Set();
  if (me?.name) {
    myNames.add(me.name);
    myNames.add(me.name.replace(/\s+/g, ""));
  }
  const tokens = ["全員", "当番"];
  for (const s of staff) {
    if (!s.name) continue;
    tokens.push(s.name);
    const compact = s.name.replace(/\s+/g, "");
    if (compact && compact !== s.name) tokens.push(compact);
  }
  const unique = [...new Set(tokens)].sort((a, b) => b.length - a.length);
  const pattern = new RegExp(`([@＠](?:${unique.map(escapeRegExp).join("|")}))`, "g");
  return {pattern, myNames};
}

function appendRichTextWithMentions(target, lineText, matcher) {
  if (!lineText) return;
  const parts = String(lineText).split(matcher.pattern);
  for (const part of parts) {
    if (!part) continue;
    if ((part.startsWith("@") || part.startsWith("＠")) && part.length > 1) {
      const bare = part.slice(1);
      const isMe = bare === "全員" || (bare === "当番" && notifState.onDuty) || matcher.myNames.has(bare);
      target.append(el("span", part, `collab-mention-pill${isMe ? " is-me" : ""}`));
    } else {
      target.append(part);
    }
  }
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
        appendRichTextWithMentions(qBox, line, matcher);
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
    const qMatch = rawLine.match(/^(?:>\s?|＞\s?)(.*)$/);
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

function bindDebouncedSearch(searchInput, getCurrentQuery, applyQuery) {
  let timerId = null;
  const trigger = () => {
    if (timerId != null && globalThis.clearTimeout) {
      clearTimeout(timerId);
      timerId = null;
    }
    const next = searchInput.value.trim();
    if (next === getCurrentQuery()) return;
    applyQuery(next);
  };
  const schedule = () => {
    if (timerId != null && globalThis.clearTimeout) clearTimeout(timerId);
    if (globalThis.setTimeout) timerId = setTimeout(trigger, 220);
    else trigger();
  };
  searchInput.addEventListener("input", ev => {
    if (ev?.isComposing) return;
    schedule();
  });
  searchInput.addEventListener("compositionend", schedule);
  return trigger;
}

// ---------- Screen Shell ----------

function showCollab(options = {}) {
  const validTab = COLLAB_TABS.some(([k]) => k === options.section) ? options.section : collabState.tab;
  collabState.tab = validTab;
  collabState.focusId = options.id || null;
  collabState.reloadList = null;
  getActorMessageDraft();
  shell.setMode("collab");
  shell.heading("連絡・タスク", "事業所内の通知・メッセージ・タスク・引き継ぎ");
  if (typeof writeScreenHash === "function") writeScreenHash();
  const tabs = el("div", null, "tabs", {role: "tablist", "aria-label": "連絡・タスクの表示"});
  let activeTabBtn = null;
  for (const [key, label] of COLLAB_TABS) {
    const selected = collabState.tab === key;
    const btn = el("button", label, "tab", {
      type: "button", role: "tab", "aria-selected": String(selected), tabIndex: selected ? 0 : -1,
    });
    if (selected) activeTabBtn = btn;
    btn.onclick = () => {
      collabState.tab = key;
      collabState.focusId = null;
      showCollab({section: key, focusTab: true});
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
  if (options.focusTab && activeTabBtn) activeTabBtn.focus({preventScroll: true});

  if (!hc.actor) {
    hcMain(el("section", null, "card",
      el("h2", "操作者を選択してください"),
      el("p", "画面上部で操作者を選ぶと、通知・テナント内連絡・タスク割り当て・引き継ぎサマリーを利用できます。"),
    ));
    return;
  }

  const body = el("div", null, "collab-body");
  body.append(buildLoadingSkeleton(3, {label: "連絡・タスク画面を準備しています…"}));
  hcMain(body);
  ensureCollabPatients().then(() => {
    if (hc.mode === "collab" && body.isConnected) renderCollabBody(body);
  });
}

function renderCollabBody(container) {
  if (!container || !container.isConnected) return;
  collabState.reloadList = null;
  if (collabState.tab === "notifications") mountNotificationsTab(container);
  else if (collabState.tab === "messages") mountMessagesTab(container);
  else if (collabState.tab === "tasks") mountTasksTab(container);
  else if (collabState.tab === "handover") mountHandoverTab(container);
}

// ---------- Tab 1: Notifications ----------

function mountNotificationsTab(container) {
  const filterBar = el("div", null, "collab-toolbar");
  const modeWrap = el("div", null, "chips");
  const modeBtns = new Map();

  const syncToolbarState = () => {
    for (const [mode, btn] of modeBtns.entries()) {
      const active = collabState.notifFilter === mode;
      btn.className = active ? "chip chip-info" : "chip chip-muted";
      btn.setAttribute("aria-pressed", String(active));
    }
    readAllBtn.disabled = notifState.unreadTotal <= 0;
  };

  for (const [mode, label] of [
    ["all", "すべて"],
    ["unread", "未読のみ"],
    ["snoozed", "後で再通知"],
    ["bookmarked", "しおり"],
  ]) {
    const btn = el("button", label, collabState.notifFilter === mode ? "chip chip-info" : "chip chip-muted", {
      type: "button", "aria-pressed": String(collabState.notifFilter === mode),
      onclick: () => {
        if (collabState.notifFilter === mode) return;
        collabState.notifFilter = mode;
        collabState.notifNextBefore = null;
        syncToolbarState();
        loadList();
      },
    });
    modeBtns.set(mode, btn);
    modeWrap.append(btn);
  }

  const catSelect = el("select", null, "",
    new Option("すべての種別", ""),
    ...Object.entries(NOTIF_CATEGORIES).map(([k, v]) => new Option(v.label, k)),
  );
  catSelect.value = collabState.notifCategory;
  catSelect.onchange = () => {
    collabState.notifCategory = catSelect.value;
    collabState.notifNextBefore = null;
    loadList();
  };

  const readAllBtn = el("button", null, "button", el("span", "未読をすべて既読"), {
    type: "button",
    disabled: notifState.unreadTotal <= 0,
    onclick: async () => {
      if (readAllBtn.disabled) return;
      setButtonBusy(readAllBtn, true, "既読化中…");
      try {
        await markAllNotificationsRead(collabState.notifCategory);
        loadList();
      } catch (err) {
        if (typeof showNotice === "function") showNotice(err?.message || "既読にできませんでした。", "warn");
      } finally {
        setButtonBusy(readAllBtn, false);
        syncToolbarState();
      }
    },
  });

  const prefsSlot = el("div", null, "collab-prefs-slot");
  if (collabState.notifShowPrefs) prefsSlot.append(buildNotificationPrefsForm());
  const prefsLabel = el("span", collabState.notifShowPrefs ? "通知設定を閉じる" : "通知設定");
  const prefsToggle = el("button", null, "button", icon("sliders"), prefsLabel, {
    type: "button",
    onclick: () => {
      collabState.notifShowPrefs = !collabState.notifShowPrefs;
      prefsLabel.textContent = collabState.notifShowPrefs ? "通知設定を閉じる" : "通知設定";
      if (collabState.notifShowPrefs) prefsSlot.replaceChildren(buildNotificationPrefsForm());
      else prefsSlot.replaceChildren();
    },
  });

  if (notifState.onDuty) filterBar.append(chip("現在当番中", "info"));
  filterBar.append(modeWrap, el("label", null, "collab-inline-select", el("span", "種別", "sr-only"), catSelect), readAllBtn, prefsToggle);

  const filterMeta = el("div", null, "collab-active-filters", {hidden: true});
  const listBox = el("div", null, "collab-list");
  container.replaceChildren(filterBar, prefsSlot, filterMeta, listBox);

  const emptyMessage = () => ({
    unread: "未読の通知はありません。",
    snoozed: "スヌーズ（後で再通知）中の通知はありません。",
    bookmarked: "しおりを付けた通知はありません。",
    all: "通知はまだありません。MCSの新着やテナント内連絡・タスク割り当てがあるとここに届きます。",
  }[collabState.notifFilter]);

  async function loadList({append = false, moreBtn = null} = {}) {
    if (!listBox.isConnected) return;
    const {req, signal} = beginCollabListFetch();
    let progressBar = null;
    if (!append) {
      if (listBox.querySelectorAll(".notif-item").length > 0) {
        progressBar = buildRevalidateBar("通知一覧を更新しています…");
        listBox.prepend(progressBar);
      } else {
        listBox.replaceChildren(buildLoadingSkeleton(3, {label: "通知を読み込んでいます…"}));
      }
    }
    try {
      const params = {actor: hc.actor, limit: 50};
      if (collabState.notifFilter === "unread") params.unread = "1";
      else if (collabState.notifFilter === "snoozed") params.snoozed = "1";
      else if (collabState.notifFilter === "bookmarked") params.bookmarked = "1";
      if (collabState.notifCategory) params.category = collabState.notifCategory;
      if (append && collabState.notifNextBefore) params.before = collabState.notifNextBefore;
      const data = await api("hc/notifications", params, {signal});
      if (req !== collabState.request || !listBox.isConnected) return;
      progressBar?.remove();

      notifState.unreadTotal = Number(data.unread_total || 0);
      notifState.unreadUrgent = Number(data.unread_urgent || 0);
      notifState.snoozedTotal = Number(data.snoozed_total || 0);
      notifState.bookmarkedTotal = Number(data.bookmarked_total || 0);
      notifState.listLatestId = Math.max(notifState.listLatestId || 0, Number(data.latest_id || 0));
      notifState.pollEtag = "";
      updateBellBadge();
      syncToolbarState();

      const fetched = data.items || [];
      const newlyAdded = [];
      if (append) {
        const seen = new Set(collabState.notifItems.map(i => i.notification_id));
        for (const item of fetched) {
          if (!seen.has(item.notification_id)) {
            seen.add(item.notification_id);
            collabState.notifItems.push(item);
            newlyAdded.push(item);
          }
        }
      } else {
        collabState.notifItems = fetched;
      }
      collabState.notifNextBefore = data.next_before || null;

      const hasFilter = collabState.notifFilter !== "all" || Boolean(collabState.notifCategory);
      if (hasFilter) {
        filterMeta.hidden = false;
        filterMeta.replaceChildren(
          el("span", `絞り込み表示中（${collabState.notifItems.length}${collabState.notifNextBefore ? "+" : ""}件）`, "hc-quiet"),
          el("button", "絞り込みを解除", "text-button", {
            type: "button",
            onclick: () => {
              collabState.notifFilter = "all";
              collabState.notifCategory = "";
              catSelect.value = "";
              collabState.notifNextBefore = null;
              syncToolbarState();
              loadList();
            },
          }),
        );
      } else {
        filterMeta.hidden = true;
        filterMeta.replaceChildren();
      }

      if (!collabState.notifItems.length) {
        listBox.replaceChildren(el("p", emptyMessage(), "empty"));
        return;
      }
      const leavesFilter = collabState.notifFilter === "unread" || collabState.notifFilter === "snoozed";
      const handleRemoved = removedItem => {
        if (removedItem?.notification_id != null) {
          collabState.notifItems = collabState.notifItems.filter(n => n.notification_id !== removedItem.notification_id);
        }
        syncToolbarState();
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
      let nextBtn = null;
      if (collabState.notifNextBefore) {
        nextBtn = el("button", null, "load-more", el("span", "過去の通知をさらに表示"), {
          type: "button",
          onclick: () => {
            setButtonBusy(nextBtn, true, "読み込み中…");
            loadList({append: true, moreBtn: nextBtn});
          },
        });
      }
      if (append && listBox.querySelector(".notif-item")) {
        const newNodes = newlyAdded.map(makeNotifNode);
        if (moreBtn && moreBtn.parentNode === listBox) moreBtn.remove();
        else listBox.querySelector(".load-more")?.remove();
        listBox.append(...newNodes, ...(nextBtn ? [nextBtn] : []));
        return;
      }
      const nodes = collabState.notifItems.map(makeNotifNode);
      if (nextBtn) nodes.push(nextBtn);
      listBox.replaceChildren(...nodes);
    } catch (err) {
      progressBar?.remove();
      if (err?.name === "AbortError") return;
      if (req !== collabState.request || !listBox.isConnected) return;
      if (append) {
        setButtonBusy(moreBtn, false);
        if (typeof showNotice === "function") showNotice("通知の続きを読み込めませんでした。もう一度お試しください。", "warn");
      } else {
        listBox.replaceChildren(el("div", null, "read-problem", el("p", "通知を読み込めませんでした。")));
      }
    }
  }

  collabState.reloadList = () => loadList();
  loadList();
}

// ---------- Tab 2: Internal Tenant Messages ----------

function buildReactionBar(messageId, reactions, onFallbackReload) {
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
          const res = await hcPost("message.react", {message_id: messageId, reaction: kind}, {quiet: true});
          if (Array.isArray(res?.reactions) && bar.parentNode) {
            // Instant zero-GET in-place update directly from write receipt!
            const nextBar = buildReactionBar(messageId, res.reactions, onFallbackReload);
            replaceNodeInPlace(bar, nextBar);
          } else {
            onFallbackReload?.();
          }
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
  const draft = getActorMessageDraft();
  const details = el("details", null, "card collab-composer", {open: Boolean(draft.open)});
  const draftBadge = chip("", "info");
  draftBadge.hidden = true;
  const summary = el("summary", null, "collab-composer-summary",
    icon("chat"),
    el("span", "新しいテナント内連絡を書く"),
    draftBadge,
  );
  const form = el("form", null, "collab-form");

  const channel = el("select", null, "",
    new Option("事業所全体へ連絡", "general"),
    new Option("患者に紐づけて連絡", "patient"),
    new Option("指定した職員へ個別連絡", "direct"),
  );
  channel.value = draft.channel || "general";
  const priority = el("select", null, "",
    new Option("通常", "normal"),
    new Option("重要", "important"),
    new Option("緊急", "urgent"),
  );
  priority.value = draft.priority || "normal";
  const patientSelect = patientSelectControl(draft.patientId);
  const titleInput = el("input", null, "", {type: "text", maxlength: "120", value: draft.title || "", placeholder: "件名（任意）"});
  const bodyInput = el("textarea", null, "", {rows: "3", maxlength: "2000", required: true, value: draft.body || "", placeholder: "申し送りや相談内容を入力（@で候補表示、@氏名・@当番・@全員 対応、Ctrl/Cmd+Enterで送信）"});
  const needsResInput = el("input", null, "", {type: "checkbox", checked: Boolean(draft.needsResolution)});
  const pinnedInput = el("input", null, "", {type: "checkbox", checked: Boolean(draft.pinned)});
  const counter = attachCharCounter(bodyInput, 2000);

  const mentionWrap = el("div", null, "collab-mention-picks");
  const mentionChecks = [];
  const savedMentions = new Set(draft.mentions || []);
  for (const s of activeStaffOptions()) {
    if (s.staff_id === hc.actor) continue;
    const cb = el("input", null, "", {type: "checkbox", value: String(s.staff_id), checked: savedMentions.has(s.staff_id)});
    mentionChecks.push(cb);
    mentionWrap.append(el("label", null, "collab-mention-chip", cb, el("span", s.name)));
  }

  const patientField = reviewField("関連患者（任意・患者連絡では必須）", patientSelect);
  const mentionLegend = el("legend", "宛先・メンションする職員");
  const mentionFieldset = mentionChecks.length ? el("fieldset", null, "collab-fieldset", mentionLegend, mentionWrap) : null;

  const syncDraftAndHints = () => {
    draft.open = Boolean(details.open);
    draft.channel = channel.value;
    draft.priority = priority.value;
    draft.patientId = patientSelect.value;
    draft.title = titleInput.value;
    draft.body = bodyInput.value;
    draft.needsResolution = needsResInput.checked;
    draft.pinned = pinnedInput.checked;
    draft.mentions = mentionChecks.filter(cb => cb.checked).map(cb => Number(cb.value));
    const showDraftChip = !details.open && Boolean(draft.title.trim() || draft.body.trim());
    draftBadge.hidden = !showDraftChip;
    draftBadge.textContent = showDraftChip ? "下書きあり" : "";
    patientField.classList.toggle("is-emphasized-field", channel.value === "patient");
    if (mentionFieldset) {
      mentionFieldset.classList.toggle("is-emphasized-field", channel.value === "direct");
      const pickedCount = draft.mentions.length;
      mentionLegend.textContent = channel.value === "direct"
        ? `個別連絡の宛先職員（必須${pickedCount ? `・${pickedCount}名選択中` : ""}）`
        : `宛先・メンションする職員${pickedCount ? `（${pickedCount}名選択中）` : ""}`;
    }
    clearBtn.hidden = !draft.title.trim() && !draft.body.trim() && !draft.mentions.length;
  };

  channel.onchange = syncDraftAndHints;
  priority.onchange = syncDraftAndHints;
  patientSelect.onchange = () => {
    if (patientSelect.value && channel.value === "general") channel.value = "patient";
    syncDraftAndHints();
  };
  titleInput.addEventListener("input", syncDraftAndHints);
  bodyInput.addEventListener("input", syncDraftAndHints);
  needsResInput.onchange = syncDraftAndHints;
  pinnedInput.onchange = syncDraftAndHints;
  for (const cb of mentionChecks) cb.onchange = syncDraftAndHints;
  details.addEventListener("toggle", syncDraftAndHints);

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
        syncDraftAndHints();
        bodyInput.focus();
      },
    }));
  }

  const status = el("p", "", "state-note", {role: "alert"});
  const submit = el("button", null, "button button-primary", el("span", "連絡を送信"), {type: "submit"});
  const clearBtn = el("button", "下書きをクリア", "text-button", {
    type: "button",
    hidden: true,
    onclick: () => {
      titleInput.value = "";
      bodyInput.value = "";
      channel.value = "general";
      priority.value = "normal";
      patientSelect.value = "";
      needsResInput.checked = false;
      pinnedInput.checked = false;
      for (const cb of mentionChecks) cb.checked = false;
      status.textContent = "";
      counter.update();
      syncDraftAndHints();
    },
  });

  const row1 = el("div", null, "collab-form-grid",
    reviewField("区分", channel),
    reviewField("重要度", priority),
    patientField,
  );
  const bodyField = reviewField("本文（必須）", attachMentionAutocomplete(bodyInput));
  bodyField.append(counter.node);

  form.append(...[
    tplBar,
    row1,
    reviewField("件名（任意）", titleInput),
    bodyField,
    mentionQuickBar(bodyInput),
    mentionFieldset,
    el("label", null, "notif-pref-row", needsResInput, el("span", "相談・要返答として投稿（解決するまで追跡）")),
    el("label", null, "notif-pref-row", pinnedInput, el("span", "重要連絡として上部にピン留め")),
    el("div", null, "collab-form-actions", submit, clearBtn, status),
  ].filter(Boolean));
  syncDraftAndHints();
  bindCtrlEnterSubmit(bodyInput, form);

  form.onsubmit = async event => {
    event.preventDefault();
    if (submit.disabled) return;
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
    setButtonBusy(submit, true, "送信中…");
    status.textContent = "";
    try {
      const sentChannel = channel.value;
      const sentPriority = priority.value;
      const sentPatient = patientSelect.value;
      const sentTitleRaw = titleInput.value;
      const sentBodyRaw = bodyInput.value;
      const sentNeedsRes = needsResInput.checked;
      const sentPinned = pinnedInput.checked;
      const sentMentionsKey = mentions.slice().sort((a, b) => a - b).join(",");
      const values = {
        channel: sentChannel,
        priority: sentPriority,
        title: sentTitleRaw.trim(),
        body: sentBodyRaw.trim(),
        needs_resolution: sentNeedsRes,
        pinned: sentPinned,
        mentions,
      };
      if (sentPatient) values.patient_id = Number(sentPatient);
      const res = await hcPost("message.create", {values}, {quiet: true});
      const curMentionsKey = mentionChecks.filter(cb => cb.checked).map(cb => Number(cb.value)).sort((a, b) => a - b).join(",");
      const editedDuringSend = (
        titleInput.value !== sentTitleRaw
        || bodyInput.value !== sentBodyRaw
        || channel.value !== sentChannel
        || priority.value !== sentPriority
        || patientSelect.value !== sentPatient
        || needsResInput.checked !== sentNeedsRes
        || pinnedInput.checked !== sentPinned
        || curMentionsKey !== sentMentionsKey
      );
      if (!editedDuringSend) {
        Object.assign(draft, freshMessageDraft());
        collabState.msgDraft = draft;
        channel.value = "general";
        priority.value = "normal";
        patientSelect.value = "";
        titleInput.value = "";
        bodyInput.value = "";
        needsResInput.checked = false;
        pinnedInput.checked = false;
        for (const cb of mentionChecks) cb.checked = false;
        details.open = false;
      } else {
        if (titleInput.value === sentTitleRaw) titleInput.value = "";
        if (bodyInput.value === sentBodyRaw) bodyInput.value = "";
      }
      counter.update();
      syncDraftAndHints();
      notifState.pollEtag = "";
      broadcastNotifSync();
      pollNotifications({force: true});
      onCreated(res?.record || null);
    } catch (err) {
      status.textContent = err.message || "送信できませんでした。";
    } finally {
      setButtonBusy(submit, false);
    }
  };
  details.append(summary, form);
  return details;
}

function messageMatchesActiveFilters(msg) {
  if (collabState.msgChannel && msg.channel !== collabState.msgChannel) return false;
  if (collabState.msgMentionsOnly && !msg.mentioned_me) return false;
  if (collabState.msgUnackedOnly && (msg.author_staff_id === hc.actor || msg.acked_by_me)) return false;
  if (collabState.msgUnresolvedOnly && !(msg.needs_resolution && !msg.resolved)) return false;
  if (collabState.msgBookmarkedOnly && !msg.bookmarked) return false;
  if (collabState.msgQuery) {
    const q = collabState.msgQuery.toLowerCase();
    const hay = `${msg.title || ""} ${msg.body || ""} ${msg.patient_name || ""}`.toLowerCase();
    if (!hay.includes(q)) return false;
  }
  return true;
}

function buildMessageCard(msg, activeStaffCount, handlers = {}) {
  const {onRefreshSingle = null, onReloadAll = null, onArchived = null, preserveThreadOpen = null, preserveReplyDraft = ""} = handlers;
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

  const timeSpan = el("span", `${notifTime(msg.created_at)}${msg.edited_at ? "（編集済み）" : ""}`, "hc-quiet");
  if (msg.created_at) timeSpan.title = postTime(msg.created_at);
  const authorMeta = el("div", null, "collab-author-meta",
    buildStaffAvatar(msg.author_staff_id, msg.author_name),
    el("div", null, "collab-author-lines",
      el("strong", msg.author_name, "collab-author-name"),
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

  const reactionBar = buildReactionBar(msg.message_id, msg.reactions, () => reloadCard());

  const ackNames = (msg.acks || []).map(a => a.name).join("、");
  const ackSummary = el("p", msg.ack_count
    ? `確認済み ${msg.ack_count}名（${ackNames}）`
    : `確認済み 0名（在籍 ${activeStaffCount}名）`, "hc-quiet");

  // Thread replies section (declared before actionRow so "引用返信" can target replyInput directly)
  const replies = msg.replies || [];
  const defaultOpen = Boolean(focused || (replies.length > 0 && replies.length <= 4));
  const thread = el("details", null, "collab-thread", {
    open: preserveThreadOpen != null ? Boolean(preserveThreadOpen) : defaultOpen,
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
  const status = el("span", "", "hc-quiet", {role: "status"});

  const ackBtn = el("button", null, msg.acked_by_me ? "button" : "button button-primary", icon("check"),
    el("span", msg.acked_by_me ? "確認済み" : "確認しました"), {
      type: "button", disabled: msg.acked_by_me,
      onclick: async () => {
        setButtonBusy(ackBtn, true);
        try {
          await hcPost("message.ack", {message_id: msg.message_id, note: ""}, {quiet: true});
          notifState.pollEtag = "";
          broadcastNotifSync();
          pollNotifications({force: true});
          await reloadCard();
        } catch (err) {
          status.textContent = err.message || "記録できませんでした";
          setButtonBusy(ackBtn, false);
        }
      },
    });
  actionRow.append(ackBtn);

  if (msg.needs_resolution || msg.resolved) {
    const resBtn = el("button", null, msg.resolved ? "text-button" : "button",
      el("span", msg.resolved ? "未解決に戻す" : "解決済みにする"), {
        type: "button",
        onclick: async () => {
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
    onclick: () => insertQuoteReply(msg.author_name, msg.body),
  });

  const pinBtn = el("button", null, "text-button", icon("pin"), el("span", msg.pinned ? "ピン解除" : "ピン留め"), {
    type: "button",
    onclick: async () => {
      setButtonBusy(pinBtn, true);
      try {
        await hcPost("message.pin", {message_id: msg.message_id, pinned: !msg.pinned, version: msg.version}, {quiet: true});
        // Pinning reorders the top of the feed, so revalidate list order smoothly.
        if (onReloadAll) onReloadAll();
        else await reloadCard();
      } catch (err) {
        status.textContent = err.message || "更新できませんでした";
        setButtonBusy(pinBtn, false);
      }
    },
  });
  const bmBtn = el("button", null, "text-button", icon("bookmark"), el("span", msg.bookmarked ? "しおり解除" : "しおり"), {
    type: "button",
    "aria-pressed": String(Boolean(msg.bookmarked)),
    onclick: async () => {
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
      // Never pre-fill private direct-message content into a workspace-visible task form.
      defaultTitle: msg.channel === "direct" ? "" : (msg.title || msg.body.slice(0, 50)),
      defaultDetail: msg.channel === "direct" ? "" : msg.body.slice(0, 400),
      onCreated: () => reloadCard(),
    }),
  });
  actionRow.append(quoteBtn, pinBtn, bmBtn, taskFromMsgBtn);

  if (msg.author_staff_id === hc.actor) {
    const editBtn = el("button", null, "text-button", icon("edit"), el("span", "編集"), {
      type: "button",
      onclick: () => {
        const editForm = el("form", null, "collab-edit-form");
        const tIn = el("input", null, "", {type: "text", maxlength: "120", value: msg.title || "", placeholder: "件名（任意）"});
        const bIn = el("textarea", null, "", {rows: "3", maxlength: "2000", required: true, value: msg.body});
        const saveBtn = el("button", null, "button button-primary", el("span", "保存"), {type: "submit"});
        const cancelBtn = el("button", "キャンセル", "button", {
          type: "button", onclick: () => bodyBox.replaceChildren(renderRichMessageBody(msg.body)),
        });
        editForm.append(tIn, attachMentionAutocomplete(bIn), el("div", null, "card-actions", saveBtn, cancelBtn));
        bindCtrlEnterSubmit(bIn, editForm);
        editForm.onsubmit = async ev => {
          ev.preventDefault();
          if (saveBtn.disabled) return;
          setButtonBusy(saveBtn, true, "保存中…");
          try {
            await hcPost("message.update", {
              message_id: msg.message_id,
              values: {title: tIn.value.trim(), body: bIn.value.trim(), version: msg.version},
            }, {quiet: true});
            notifState.pollEtag = "";
            broadcastNotifSync();
            pollNotifications({force: true});
            await reloadCard();
          } catch (err) {
            status.textContent = err.message || "保存できませんでした";
            setButtonBusy(saveBtn, false);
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
        setButtonBusy(archiveBtn, true);
        try {
          await hcPost("message.archive", {message_id: msg.message_id, version: msg.version}, {quiet: true});
          animateRemoveNode(card, () => onArchived?.(msg.message_id));
        } catch (err) {
          status.textContent = err.message || "アーカイブできませんでした";
          setButtonBusy(archiveBtn, false);
        }
      },
    });
    actionRow.append(archiveBtn);
  }

  for (const rep of replies) {
    const repTime = el("span", `${notifTime(rep.created_at)}${rep.edited_at ? "（編集済み）" : ""}`, "hc-quiet");
    if (rep.created_at) repTime.title = postTime(rep.created_at);
    const repBodyWrap = el("div", null, "collab-reply-body-wrap", renderRichMessageBody(rep.body, {compact: true}));
    const repActions = el("div", null, "collab-reply-actions");
    repActions.append(el("button", "引用", "text-button", {
      type: "button",
      onclick: () => insertQuoteReply(rep.author_name, rep.body),
    }));
    if (rep.author_staff_id === hc.actor) {
      repActions.append(el("button", "編集", "text-button", {
        type: "button",
        onclick: () => {
          const rf = el("form", null, "collab-edit-form");
          const rb = el("textarea", null, "", {rows: "2", maxlength: "2000", required: true, value: rep.body});
          const rs = el("button", null, "button button-primary", el("span", "保存"), {type: "submit"});
          const rc = el("button", "キャンセル", "button", {
            type: "button",
            onclick: () => repBodyWrap.replaceChildren(renderRichMessageBody(rep.body, {compact: true})),
          });
          rf.append(attachMentionAutocomplete(rb), el("div", null, "card-actions", rs, rc));
          bindCtrlEnterSubmit(rb, rf);
          rf.onsubmit = async ev => {
            ev.preventDefault();
            if (rs.disabled) return;
            setButtonBusy(rs, true, "保存中…");
            try {
              await hcPost("message.update", {
                message_id: rep.message_id,
                values: {body: rb.value.trim(), version: rep.version},
              }, {quiet: true});
              notifState.pollEtag = "";
              broadcastNotifSync();
              pollNotifications({force: true});
              await reloadCard({forceThreadOpen: true});
            } catch (err) {
              status.textContent = err.message || "返信を保存できませんでした";
              setButtonBusy(rs, false);
            }
          };
          repBodyWrap.replaceChildren(rf);
          rb.focus();
        },
      }));
    }
    const repBox = el("div", null, "collab-reply-item",
      el("div", null, "collab-reply-meta",
        el("div", null, "collab-reply-author",
          buildStaffAvatar(rep.author_staff_id, rep.author_name, {small: true}),
          el("strong", rep.author_name),
          repTime,
        ),
        repActions,
      ),
      repBodyWrap,
      buildReactionBar(rep.message_id, rep.reactions, () => reloadCard({forceThreadOpen: true})),
    );
    replyList.append(repBox);
  }

  const replySubmit = el("button", null, "button", el("span", "返信を送信"), {type: "submit"});
  replyForm.append(attachMentionAutocomplete(replyInput), mentionQuickBar(replyInput), replySubmit);
  bindCtrlEnterSubmit(replyInput, replyForm);
  replyForm.onsubmit = async event => {
    event.preventDefault();
    if (replySubmit.disabled) return;
    const sentBody = replyInput.value.trim();
    if (!sentBody) return;
    setButtonBusy(replySubmit, true, "送信中…");
    try {
      await hcPost("message.create", {values: {parent_id: msg.message_id, body: sentBody}}, {quiet: true});
      if (replyInput.value.trim() === sentBody) replyInput.value = "";
      notifState.pollEtag = "";
      broadcastNotifSync();
      pollNotifications({force: true});
      await reloadCard({forceThreadOpen: true, sentReplyText: sentBody});
    } catch (err) {
      status.textContent = err.message || "返信できませんでした";
      setButtonBusy(replySubmit, false);
    }
  };
  thread.append(replyList, replyForm);

  card.append(...[head, bodyBox, mentionRow, linkedTasksRow, reactionBar, ackSummary, actionRow, status, thread].filter(Boolean));
  return card;
}

function mountMessagesTab(container) {
  const toolbar = el("div", null, "collab-toolbar");
  const chChips = el("div", null, "chips");
  const chBtns = new Map();

  const syncToolbarChips = () => {
    for (const [key, btn] of chBtns.entries()) {
      const active = collabState.msgChannel === key;
      btn.className = active ? "chip chip-info" : "chip chip-muted";
      btn.setAttribute("aria-pressed", String(active));
    }
    mentionToggle.className = collabState.msgMentionsOnly ? "chip chip-warn" : "chip chip-muted";
    mentionToggle.setAttribute("aria-pressed", String(collabState.msgMentionsOnly));
    unackedToggle.className = collabState.msgUnackedOnly ? "chip chip-info" : "chip chip-muted";
    unackedToggle.setAttribute("aria-pressed", String(collabState.msgUnackedOnly));
    unresolvedToggle.className = collabState.msgUnresolvedOnly ? "chip chip-warn" : "chip chip-muted";
    unresolvedToggle.setAttribute("aria-pressed", String(collabState.msgUnresolvedOnly));
    bmToggle.className = collabState.msgBookmarkedOnly ? "chip chip-info" : "chip chip-muted";
    bmToggle.setAttribute("aria-pressed", String(collabState.msgBookmarkedOnly));
  };

  for (const [key, label] of [["", "すべて"], ["general", "全体連絡"], ["patient", "患者連絡"], ["direct", "個別連絡"]]) {
    const btn = el("button", label, collabState.msgChannel === key ? "chip chip-info" : "chip chip-muted", {
      type: "button", "aria-pressed": String(collabState.msgChannel === key),
      onclick: () => {
        if (collabState.msgChannel === key) return;
        collabState.msgChannel = key;
        collabState.msgNextBefore = null;
        syncToolbarChips();
        loadList();
      },
    });
    chBtns.set(key, btn);
    chChips.append(btn);
  }
  const mentionToggle = el("button", "自分宛て", collabState.msgMentionsOnly ? "chip chip-warn" : "chip chip-muted", {
    type: "button", "aria-pressed": String(collabState.msgMentionsOnly),
    onclick: () => {collabState.msgMentionsOnly = !collabState.msgMentionsOnly; collabState.msgNextBefore = null; syncToolbarChips(); loadList();},
  });
  const unackedToggle = el("button", "未確認", collabState.msgUnackedOnly ? "chip chip-info" : "chip chip-muted", {
    type: "button", "aria-pressed": String(collabState.msgUnackedOnly),
    onclick: () => {collabState.msgUnackedOnly = !collabState.msgUnackedOnly; collabState.msgNextBefore = null; syncToolbarChips(); loadList();},
  });
  const unresolvedToggle = el("button", "未解決の相談", collabState.msgUnresolvedOnly ? "chip chip-warn" : "chip chip-muted", {
    type: "button", "aria-pressed": String(collabState.msgUnresolvedOnly),
    onclick: () => {collabState.msgUnresolvedOnly = !collabState.msgUnresolvedOnly; collabState.msgNextBefore = null; syncToolbarChips(); loadList();},
  });
  const bmToggle = el("button", "しおり", collabState.msgBookmarkedOnly ? "chip chip-info" : "chip chip-muted", {
    type: "button", "aria-pressed": String(collabState.msgBookmarkedOnly),
    onclick: () => {collabState.msgBookmarkedOnly = !collabState.msgBookmarkedOnly; collabState.msgNextBefore = null; syncToolbarChips(); loadList();},
  });

  const searchForm = el("form", null, "collab-search-form");
  const searchInput = el("input", null, "", {type: "search", placeholder: "件名・本文・患者名で検索", value: collabState.msgQuery, maxlength: "120"});
  const flushSearch = bindDebouncedSearch(
    searchInput,
    () => collabState.msgQuery,
    next => {collabState.msgQuery = next; collabState.msgNextBefore = null; loadList();},
  );
  searchForm.append(searchInput, el("button", "検索", "button", {type: "submit"}));
  searchForm.onsubmit = event => {
    event.preventDefault();
    const next = searchInput.value.trim();
    if (next !== collabState.msgQuery) flushSearch();
    else loadList();
  };
  toolbar.append(chChips, el("div", null, "chips", mentionToggle, unackedToggle, unresolvedToggle, bmToggle), searchForm);

  const filterMeta = el("div", null, "collab-active-filters", {hidden: true});
  const listBox = el("div", null, "collab-list");

  const emptyMessage = () => "該当するテナント内連絡はありません。「新しいテナント内連絡を書く」から申し送りや相談を投稿できます。";

  const findCardNode = messageId =>
    [...listBox.querySelectorAll(".collab-msg-card")].find(n => n.dataset?.messageId === String(messageId));

  const checkEmptyList = () => {
    if (!listBox.querySelectorAll(".collab-msg-card").length) {
      if (collabState.msgNextBefore) {
        collabState.msgNextBefore = null;
        loadList();
      } else {
        listBox.replaceChildren(el("p", emptyMessage(), "empty"));
      }
    }
  };

  const cardHandlers = {
    onReloadAll: () => loadList(),
    onArchived: messageId => {
      collabState.msgItems = collabState.msgItems.filter(m => m.message_id !== messageId);
      checkEmptyList();
    },
    onRefreshSingle: async (messageId, {forceThreadOpen = false, clearReplyDraft = false, sentReplyText = null} = {}) => {
      const existing = findCardNode(messageId);
      if (!existing) {
        loadList();
        return;
      }
      try {
        const res = await api("hc/message", {actor: hc.actor, id: messageId});
        const fresh = res?.record;
        const liveNode = findCardNode(messageId);
        if (!fresh || !liveNode?.parentNode) return;
        const prevThread = liveNode.querySelector(".collab-thread");
        const prevReplyBox = liveNode.querySelector(".collab-reply-textarea");
        const keepOpen = forceThreadOpen ? true : Boolean(prevThread?.open);
        const curReplyVal = prevReplyBox?.value || "";
        const keepDraft = clearReplyDraft || (sentReplyText != null && curReplyVal.trim() === sentReplyText)
          ? ""
          : curReplyVal;
        const idx = collabState.msgItems.findIndex(m => m.message_id === messageId);
        if (idx >= 0) collabState.msgItems[idx] = fresh;
        if (!messageMatchesActiveFilters(fresh)) {
          collabState.msgItems = collabState.msgItems.filter(m => m.message_id !== messageId);
          animateRemoveNode(liveNode, checkEmptyList);
          return;
        }
        const nextCard = buildMessageCard(fresh, collabState.activeStaffCount, {
          ...cardHandlers,
          preserveThreadOpen: keepOpen,
          preserveReplyDraft: keepDraft,
        });
        nextCard.classList.add("is-updated");
        replaceNodeInPlace(liveNode, nextCard);
      } catch {
        loadList();
      }
    },
  };

  const composer = buildMessageComposer(() => {
    collabState.msgNextBefore = null;
    loadList({highlightFirst: true});
  });
  container.replaceChildren(composer, toolbar, filterMeta, listBox);

  async function loadList({append = false, highlightFirst = false, background = false, moreBtn = null} = {}) {
    if (!listBox.isConnected) return;
    if (background && isUserEditingInsideList(container)) return;
    const {req, signal} = beginCollabListFetch();
    let progressBar = null;
    if (!append) {
      if (listBox.querySelectorAll(".collab-msg-card").length > 0) {
        progressBar = buildRevalidateBar("テナント内連絡を更新しています…");
        listBox.prepend(progressBar);
      } else {
        listBox.replaceChildren(buildLoadingSkeleton(3, {label: "テナント内連絡を読み込んでいます…"}));
      }
    }
    try {
      const params = {actor: hc.actor, limit: 30};
      if (collabState.msgChannel) params.channel = collabState.msgChannel;
      if (collabState.msgMentionsOnly) params.mentions = "1";
      if (collabState.msgUnackedOnly) params.unacked = "1";
      if (collabState.msgUnresolvedOnly) params.unresolved = "1";
      if (collabState.msgBookmarkedOnly) params.bookmarked = "1";
      if (collabState.msgQuery) params.q = collabState.msgQuery;
      if (append && collabState.msgNextBefore) params.before = collabState.msgNextBefore;
      const data = await api("hc/messages", params, {signal});
      if (req !== collabState.request || !listBox.isConnected) return;
      progressBar?.remove();

      collabState.activeStaffCount = Number(data.active_staff_count || 0);
      const fetched = data.items || [];
      const newlyAdded = [];
      if (append) {
        const seen = new Set(collabState.msgItems.map(m => m.message_id));
        for (const m of fetched) {
          if (!seen.has(m.message_id)) {
            seen.add(m.message_id);
            collabState.msgItems.push(m);
            newlyAdded.push(m);
          }
        }
      } else {
        collabState.msgItems = fetched;
      }
      collabState.msgNextBefore = data.next_before || null;

      // When navigated with a target ID, fetch it directly if excluded by active filters or pagination.
      let missingFocusNotice = null;
      if (!append && collabState.focusId && !collabState.msgItems.some(m => m.message_id === collabState.focusId)) {
        try {
          const targeted = await api("hc/message", {actor: hc.actor, id: collabState.focusId}, {signal});
          if (req !== collabState.request || !listBox.isConnected) return;
          if (targeted?.record) {
            collabState.msgItems = [targeted.record, ...collabState.msgItems];
          } else {
            missingFocusNotice = el("p", "指定されたテナント内連絡を表示できませんでした（アーカイブ済み、または閲覧範囲外です）。", "state-note", {role: "status"});
          }
        } catch (focusErr) {
          if (focusErr?.name === "AbortError") return;
          missingFocusNotice = el("p", "指定されたテナント内連絡を表示できませんでした（アーカイブ済み、または閲覧範囲外です）。", "state-note", {role: "status"});
        }
      }

      const hasActiveFilter = Boolean(
        collabState.msgChannel || collabState.msgMentionsOnly || collabState.msgUnackedOnly
        || collabState.msgUnresolvedOnly || collabState.msgBookmarkedOnly || collabState.msgQuery
      );
      if (hasActiveFilter) {
        filterMeta.hidden = false;
        filterMeta.replaceChildren(
          el("span", `絞り込み中（${collabState.msgItems.length}${collabState.msgNextBefore ? "+" : ""}件表示）`, "hc-quiet"),
          el("button", "絞り込みを解除", "text-button", {
            type: "button",
            onclick: () => {
              collabState.msgChannel = "";
              collabState.msgMentionsOnly = false;
              collabState.msgUnackedOnly = false;
              collabState.msgUnresolvedOnly = false;
              collabState.msgBookmarkedOnly = false;
              collabState.msgQuery = "";
              collabState.msgNextBefore = null;
              searchInput.value = "";
              syncToolbarChips();
              loadList();
            },
          }),
        );
      } else {
        filterMeta.hidden = true;
        filterMeta.replaceChildren();
      }

      if (background && isUserEditingInsideList(container)) return;
      if (!collabState.msgItems.length) {
        listBox.replaceChildren(...[missingFocusNotice, el("p", emptyMessage(), "empty")].filter(Boolean));
        return;
      }
      let nextBtn = null;
      if (collabState.msgNextBefore) {
        nextBtn = el("button", null, "load-more", el("span", "過去の連絡をさらに表示"), {
          type: "button",
          onclick: () => {
            setButtonBusy(nextBtn, true, "読み込み中…");
            loadList({append: true, moreBtn: nextBtn});
          },
        });
      }
      if (append && listBox.querySelector(".collab-msg-card")) {
        const newCards = newlyAdded.map(msg => buildMessageCard(msg, collabState.activeStaffCount, cardHandlers));
        if (moreBtn && moreBtn.parentNode === listBox) moreBtn.remove();
        else listBox.querySelector(".load-more")?.remove();
        listBox.append(...newCards, ...(nextBtn ? [nextBtn] : []));
        return;
      }
      const preservedMsgDrafts = new Map();
      for (const node of listBox.querySelectorAll(".collab-msg-card")) {
        const mid = Number(node.dataset?.messageId);
        if (!mid) continue;
        const th = node.querySelector(".collab-thread");
        const draftVal = th?.querySelector(".collab-reply-form")?.querySelector("textarea")?.value || "";
        if (th?.open || draftVal) {
          preservedMsgDrafts.set(mid, {open: Boolean(th?.open) || Boolean(draftVal), draft: draftVal});
        }
      }
      const cards = collabState.msgItems.map((msg, i) => {
        const saved = preservedMsgDrafts.get(msg.message_id);
        const c = buildMessageCard(msg, collabState.activeStaffCount, saved ? {
          ...cardHandlers,
          preserveThreadOpen: saved.open,
          preserveReplyDraft: saved.draft,
        } : cardHandlers);
        if (highlightFirst && i === 0) c.classList.add("is-entering");
        return c;
      });
      if (missingFocusNotice) cards.unshift(missingFocusNotice);
      if (nextBtn) cards.push(nextBtn);
      listBox.replaceChildren(...cards);
      if (!append) listBox.querySelector(".is-focused")?.scrollIntoView({block: "nearest"});
    } catch (err) {
      progressBar?.remove();
      if (err?.name === "AbortError") return;
      if (req !== collabState.request || !listBox.isConnected) return;
      if (append) {
        setButtonBusy(moreBtn, false);
        if (typeof showNotice === "function") showNotice("過去の連絡を読み込めませんでした。もう一度お試しください。", "warn");
      } else {
        listBox.replaceChildren(el("div", null, "read-problem", el("p", "テナント内連絡を読み込めませんでした。")));
      }
    }
  }

  collabState.reloadList = (opts = {}) => loadList(opts);
  loadList();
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
  const detailInput = el("textarea", null, "", {rows: "2", maxlength: "2000", placeholder: "詳細・引き継ぎメモ（任意、@メンション可、Ctrl/Cmd+Enterで作成）"});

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
  const submit = el("button", null, "button button-primary", el("span", "タスクを作成"), {type: "submit"});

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
    reviewField("詳細（任意）", attachMentionAutocomplete(detailInput)),
    el("div", null, "collab-form-actions", submit, status),
  );
  bindCtrlEnterSubmit(detailInput, form);
  bindCtrlEnterSubmit(checklistInput, form);
  form.onsubmit = async event => {
    event.preventDefault();
    if (submit.disabled) return;
    setButtonBusy(submit, true, "作成中…");
    status.textContent = "";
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
      if (patientSelect.value) values.patient_id = Number(patientSelect.value);
      const res = await hcPost("task.create", {values}, {quiet: true});
      const taskEditedDuringSend = (
        titleInput.value !== sentTitleRaw
        || checklistInput.value !== sentChecklistRaw
        || detailInput.value !== sentDetailRaw
      );
      if (titleInput.value === sentTitleRaw) titleInput.value = "";
      if (checklistInput.value === sentChecklistRaw) checklistInput.value = "";
      if (detailInput.value === sentDetailRaw) detailInput.value = "";
      if (!taskEditedDuringSend) details.open = false;
      notifState.pollEtag = "";
      broadcastNotifSync();
      pollNotifications({force: true});
      onCreated(res?.record || null);
    } catch (err) {
      status.textContent = err.message || "タスクを登録できませんでした。";
    } finally {
      setButtonBusy(submit, false);
    }
  };
  details.append(summary, form);
  return details;
}

function buildChecklistSection(task, statusLine, onRecordPatched) {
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
        row.classList.toggle("is-done", cb.checked);
        try {
          const res = await hcPost("task.toggle-check", {
            task_id: task.task_id, item_id: entry.id, done: cb.checked, version: task.version,
          }, {quiet: true});
          onRecordPatched(res?.record || null);
        } catch (err) {
          statusLine.textContent = err.message || "チェックを更新できませんでした";
          cb.checked = !cb.checked;
          row.classList.toggle("is-done", cb.checked);
          cb.disabled = false;
        }
      };
      box.append(row);
    }
  }
  if ((task.status === "open" || task.status === "in_progress") && items.length < 30) {
    const addForm = el("form", null, "collab-check-add");
    const addInput = el("input", null, "", {type: "text", maxlength: "160", placeholder: "＋ 手順項目を追加…"});
    const addBtn = el("button", null, "text-button", el("span", "追加"), {type: "submit"});
    addForm.append(addInput, addBtn);
    addForm.onsubmit = async ev => {
      ev.preventDefault();
      if (addBtn.disabled) return;
      const text = addInput.value.trim();
      if (!text) return;
      setButtonBusy(addBtn, true);
      try {
        const nextList = [...items.map(i => ({id: i.id, text: i.text, done: Boolean(i.done)})), {text, done: false}];
        const res = await hcPost("task.update", {
          task_id: task.task_id, values: {checklist: nextList, version: task.version},
        }, {quiet: true});
        onRecordPatched(res?.record || null);
      } catch (err) {
        statusLine.textContent = err.message || "項目を追加できませんでした";
        setButtonBusy(addBtn, false);
      }
    };
    box.append(addForm);
  }
  return box;
}

function taskMatchesActiveFilters(task) {
  if (collabState.taskStatus === "active" && task.status !== "open" && task.status !== "in_progress") return false;
  if (collabState.taskStatus === "done" && task.status !== "done") return false;
  if (collabState.taskStatus === "cancelled" && task.status !== "cancelled") return false;
  if (collabState.taskView === "mine" && task.assignee_staff_id !== hc.actor) return false;
  if (collabState.taskView === "created" && task.created_by !== hc.actor) return false;
  if (collabState.taskView === "unassigned" && task.assignee_staff_id != null) return false;
  if (collabState.taskView === "overdue" && !task.overdue) return false;
  if (collabState.taskView === "due_today" && !task.due_today) return false;
  if (collabState.taskBookmarkedOnly && !task.bookmarked) return false;
  if (collabState.taskQuery) {
    const q = collabState.taskQuery.toLowerCase();
    const hay = `${task.title || ""} ${task.detail || ""} ${task.patient_name || ""}`.toLowerCase();
    if (!hay.includes(q)) return false;
  }
  return true;
}

function buildTaskCard(task, handlers = {}) {
  const {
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
    el("div", null, "collab-author-meta",
      task.assignee_staff_id ? buildStaffAvatar(task.assignee_staff_id, task.assignee_name, {small: true}) : null,
      el("span", metaText, "hc-quiet"),
    ),
  );
  const detailNode = task.detail ? renderRichMessageBody(task.detail) : null;
  const doneNote = task.status === "done" && task.completed_at
    ? el("p", `完了: ${task.completed_by_name || ""}（${postTime(task.completed_at)}）${task.completion_note ? ` — ${task.completion_note}` : ""}`, "hc-quiet")
    : null;

  const actions = el("div", null, "card-actions");
  const statusLine = el("span", "", "hc-quiet", {role: "status"});
  const checklistNode = buildChecklistSection(task, statusLine, rec => patchCard(rec));

  const applyUpdate = async (patch, label, btn = null) => {
    if (btn) setButtonBusy(btn, true);
    statusLine.textContent = "更新しています…";
    try {
      const res = await hcPost("task.update", {task_id: task.task_id, values: {...patch, version: task.version}}, {quiet: true});
      notifState.pollEtag = "";
      broadcastNotifSync();
      pollNotifications({force: true});
      await patchCard(res?.record || null, {refreshCounts: true});
    } catch (err) {
      if (btn) setButtonBusy(btn, false);
      statusLine.textContent = err.message || `${label}できませんでした`;
    }
  };

  if (task.status === "open") {
    const startBtn = el("button", null, "button", el("span", "着手する"), {
      type: "button", onclick: () => applyUpdate({status: "in_progress", assignee_staff_id: task.assignee_staff_id || hc.actor}, "着手", startBtn),
    });
    const doneBtn = el("button", null, "button button-primary", el("span", "完了にする"), {
      type: "button", onclick: () => applyUpdate({status: "done", assignee_staff_id: task.assignee_staff_id || hc.actor}, "完了", doneBtn),
    });
    actions.append(startBtn, doneBtn);
  } else if (task.status === "in_progress") {
    const doneBtn = el("button", null, "button button-primary", el("span", "完了にする"), {
      type: "button", onclick: () => applyUpdate({status: "done"}, "完了", doneBtn),
    });
    const reopenBtn = el("button", null, "text-button", el("span", "未着手へ戻す"), {
      type: "button", onclick: () => applyUpdate({status: "open"}, "戻す", reopenBtn),
    });
    actions.append(doneBtn, reopenBtn);
  } else {
    const restartBtn = el("button", null, "button", el("span", "再開する"), {
      type: "button", onclick: () => applyUpdate({status: "open"}, "再開", restartBtn),
    });
    actions.append(restartBtn);
  }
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
      reassign.append(new Option(`${s.name} へ変更`, String(s.staff_id)));
    }
    reassign.setAttribute("aria-label", "担当者を変更");
    reassign.onchange = () => {
      if (!reassign.value) return;
      const nextStaff = reassign.value === "none" ? null : Number(reassign.value);
      applyUpdate({assignee_staff_id: nextStaff}, "担当変更");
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
  for (const c of comments) {
    const cTime = el("span", notifTime(c.created_at), "hc-quiet");
    if (c.created_at) cTime.title = postTime(c.created_at);
    commentList.append(el("div", null, "collab-reply-item",
      el("div", null, "collab-reply-meta",
        el("div", null, "collab-reply-author",
          buildStaffAvatar(c.author_staff_id, c.author_name, {small: true}),
          el("strong", c.author_name),
          cTime,
        ),
      ),
      renderRichMessageBody(c.body, {compact: true}),
    ));
  }
  const commentForm = el("form", null, "collab-reply-form");
  const commentInput = el("textarea", null, "", {rows: "2", maxlength: "1000", required: true, placeholder: "進捗や申し送りメモを追記（@で候補表示、Ctrl/Cmd+Enterで送信）"});
  if (preserveCommentDraft) commentInput.value = preserveCommentDraft;
  const commentBtn = el("button", null, "button", el("span", "メモを追加"), {type: "submit"});
  commentForm.append(attachMentionAutocomplete(commentInput), mentionQuickBar(commentInput), commentBtn);
  bindCtrlEnterSubmit(commentInput, commentForm);
  commentForm.onsubmit = async event => {
    event.preventDefault();
    if (commentBtn.disabled) return;
    const sentComment = commentInput.value.trim();
    if (!sentComment) return;
    setButtonBusy(commentBtn, true, "追加中…");
    try {
      await hcPost("task.comment", {task_id: task.task_id, body: sentComment}, {quiet: true});
      if (commentInput.value.trim() === sentComment) commentInput.value = "";
      notifState.pollEtag = "";
      broadcastNotifSync();
      pollNotifications({force: true});
      await patchCard(null, {forceCommentsOpen: true, sentCommentText: sentComment});
    } catch (err) {
      statusLine.textContent = err.message || "追記できませんでした";
      setButtonBusy(commentBtn, false);
    }
  };
  commentBox.append(commentList, commentForm);

  card.append(...[head, detailNode, checklistNode, doneNote, actions, statusLine, commentBox].filter(Boolean));
  return card;
}

function mountTasksTab(container) {
  const summaryBar = el("div", null, "collab-summary-strip");
  const toolbar = el("div", null, "collab-toolbar");
  const viewChips = el("div", null, "chips");
  const viewBtns = new Map();

  const syncToolbarState = () => {
    for (const [key, btn] of viewBtns.entries()) {
      const active = collabState.taskView === key;
      btn.className = active ? "chip chip-info" : "chip chip-muted";
      btn.setAttribute("aria-pressed", String(active));
    }
    bmToggle.className = collabState.taskBookmarkedOnly ? "chip chip-info" : "chip chip-muted";
    bmToggle.setAttribute("aria-pressed", String(collabState.taskBookmarkedOnly));
  };

  for (const [key, label] of [["mine", "自分の担当"], ["created", "自分が依頼"], ["unassigned", "未割当"], ["overdue", "期限超過"], ["due_today", "本日締切"], ["all", "すべて"]]) {
    const btn = el("button", label, collabState.taskView === key ? "chip chip-info" : "chip chip-muted", {
      type: "button", "aria-pressed": String(collabState.taskView === key),
      onclick: () => {
        if (collabState.taskView === key) return;
        collabState.taskView = key;
        collabState.taskNextBefore = null;
        syncToolbarState();
        loadList();
      },
    });
    viewBtns.set(key, btn);
    viewChips.append(btn);
  }
  const bmToggle = el("button", "しおり", collabState.taskBookmarkedOnly ? "chip chip-info" : "chip chip-muted", {
    type: "button", "aria-pressed": String(collabState.taskBookmarkedOnly),
    onclick: () => {
      collabState.taskBookmarkedOnly = !collabState.taskBookmarkedOnly;
      collabState.taskNextBefore = null;
      syncToolbarState();
      loadList();
    },
  });
  const statusSelect = el("select", null, "",
    new Option("未完了（未着手・進行中）", "active"),
    new Option("完了済み", "done"),
    new Option("取消済み", "cancelled"),
    new Option("すべての状態", "all"),
  );
  statusSelect.value = collabState.taskStatus;
  statusSelect.onchange = () => {
    collabState.taskStatus = statusSelect.value;
    collabState.taskNextBefore = null;
    loadList();
  };

  const searchForm = el("form", null, "collab-search-form");
  const searchInput = el("input", null, "", {type: "search", placeholder: "タスク名・詳細・患者名で検索", value: collabState.taskQuery, maxlength: "120"});
  const flushSearch = bindDebouncedSearch(
    searchInput,
    () => collabState.taskQuery,
    next => {collabState.taskQuery = next; collabState.taskNextBefore = null; loadList();},
  );
  searchForm.append(searchInput, el("button", "検索", "button", {type: "submit"}));
  searchForm.onsubmit = event => {
    event.preventDefault();
    const next = searchInput.value.trim();
    if (next !== collabState.taskQuery) flushSearch();
    else loadList();
  };
  toolbar.append(viewChips, bmToggle, el("label", null, "collab-inline-select", el("span", "状態", "sr-only"), statusSelect), searchForm);

  const filterMeta = el("div", null, "collab-active-filters", {hidden: true});
  const listBox = el("div", null, "collab-list");

  const renderCounts = c => {
    summaryBar.replaceChildren(
      chip(`自分担当 ${c.mine_open || 0}件`, "planned"),
      chip(`未割当 ${c.unassigned_open || 0}件`, c.unassigned_open ? "info" : "muted"),
      chip(`期限超過 ${c.overdue || 0}件`, c.overdue ? "warn" : "muted"),
      chip(`本日締切 ${c.due_today || 0}件`, c.due_today ? "info" : "muted"),
    );
  };

  const emptyMessage = () => "該当するタスクはありません。「新しいタスクを割り当てる」から作成できます。";
  const findTaskNode = taskId =>
    [...listBox.querySelectorAll(".collab-task-card")].find(n => n.dataset?.taskId === String(taskId));
  const checkEmptyList = () => {
    if (!listBox.querySelectorAll(".collab-task-card").length) {
      if (collabState.taskNextBefore) {
        collabState.taskNextBefore = null;
        loadList();
      } else {
        listBox.replaceChildren(el("p", emptyMessage(), "empty"));
      }
    }
  };

  const taskHandlers = {
    onReloadAll: () => loadList(),
    onRecordPatched: async (
      taskId,
      directRecord = null,
      {forceCommentsOpen = false, clearCommentDraft = false, sentCommentText = "", refreshCounts = false} = {},
    ) => {
      const existing = findTaskNode(taskId);
      if (!existing) {
        loadList();
        return;
      }
      try {
        const isHydratedTask = directRecord && typeof directRecord.status === "string" && Array.isArray(directRecord.checklist);
        const fresh = isHydratedTask ? directRecord : (await api("hc/task", {actor: hc.actor, id: taskId}))?.record;
        const liveNode = findTaskNode(taskId);
        if (!fresh || !liveNode?.parentNode) return;
        const prevThread = liveNode.querySelector(".collab-thread");
        const curDraft = prevThread?.querySelector(".collab-reply-form")?.querySelector("textarea")?.value || "";
        const keepDraft = (clearCommentDraft || (sentCommentText && curDraft.trim() === sentCommentText)) ? "" : curDraft;
        const keepOpen = forceCommentsOpen ? true : (Boolean(prevThread?.open) || Boolean(keepDraft));
        if (refreshCounts) {
          api("hc/tasks", {actor: hc.actor, view: "mine", status: "active", limit: 1})
            .then(d => {if (summaryBar.isConnected && d?.counts) renderCounts(d.counts);})
            .catch(() => {});
        }
        const idx = collabState.taskItems.findIndex(t => t.task_id === taskId);
        if (idx >= 0) collabState.taskItems[idx] = fresh;
        if (!taskMatchesActiveFilters(fresh)) {
          collabState.taskItems = collabState.taskItems.filter(t => t.task_id !== taskId);
          animateRemoveNode(liveNode, checkEmptyList);
          return;
        }
        const nextCard = buildTaskCard(fresh, {
          ...taskHandlers,
          preserveCommentsOpen: keepOpen,
          preserveCommentDraft: keepDraft,
        });
        nextCard.classList.add("is-updated");
        replaceNodeInPlace(liveNode, nextCard);
      } catch {
        loadList();
      }
    },
  };

  const composer = buildTaskComposer(() => {
    collabState.taskNextBefore = null;
    loadList({highlightFirst: true});
  });
  container.replaceChildren(composer, summaryBar, toolbar, filterMeta, listBox);

  async function loadList({append = false, highlightFirst = false, background = false, moreBtn = null} = {}) {
    if (!listBox.isConnected) return;
    if (background && isUserEditingInsideList(container)) return;
    const {req, signal} = beginCollabListFetch();
    let progressBar = null;
    if (!append) {
      if (listBox.querySelectorAll(".collab-task-card").length > 0) {
        progressBar = buildRevalidateBar("タスク一覧を更新しています…");
        listBox.prepend(progressBar);
      } else {
        listBox.replaceChildren(buildLoadingSkeleton(3, {label: "タスクを読み込んでいます…"}));
      }
    }
    try {
      const params = {actor: hc.actor, view: collabState.taskView, status: collabState.taskStatus};
      if (collabState.taskBookmarkedOnly) params.bookmarked = "1";
      if (collabState.taskQuery) params.q = collabState.taskQuery;
      if (append && collabState.taskNextBefore) params.before = collabState.taskNextBefore;
      const data = await api("hc/tasks", params, {signal});
      if (req !== collabState.request || !listBox.isConnected) return;
      progressBar?.remove();
      renderCounts(data.counts || {});
      const fetched = data.items || [];
      const newlyAdded = [];
      if (append) {
        const seen = new Set(collabState.taskItems.map(t => t.task_id));
        for (const t of fetched) {
          if (!seen.has(t.task_id)) {
            seen.add(t.task_id);
            collabState.taskItems.push(t);
            newlyAdded.push(t);
          }
        }
      } else {
        collabState.taskItems = fetched;
      }
      collabState.taskNextBefore = data.next_before || null;

      // When navigated with a target task ID (e.g. from a completion notification), fetch it directly
      // so it always appears even if excluded by active/mine/search filters.
      let missingFocusNotice = null;
      if (!append && collabState.focusId && !collabState.taskItems.some(t => t.task_id === collabState.focusId)) {
        try {
          const targeted = await api("hc/task", {actor: hc.actor, id: collabState.focusId}, {signal});
          if (req !== collabState.request || !listBox.isConnected) return;
          if (targeted?.record) {
            collabState.taskItems = [targeted.record, ...collabState.taskItems];
          } else {
            missingFocusNotice = el("p", "指定されたタスクを表示できませんでした（現在の閲覧範囲外、または見つかりません）。", "state-note", {role: "status"});
          }
        } catch (focusErr) {
          if (focusErr?.name === "AbortError") return;
          missingFocusNotice = el("p", "指定されたタスクを表示できませんでした（現在の閲覧範囲外、または見つかりません）。", "state-note", {role: "status"});
        }
      }

      const items = collabState.taskItems;
      const hasCustomFilter = Boolean(
        collabState.taskView !== "mine" || collabState.taskStatus !== "active"
        || collabState.taskBookmarkedOnly || collabState.taskQuery
      );
      if (hasCustomFilter) {
        filterMeta.hidden = false;
        filterMeta.replaceChildren(
          el("span", `絞り込み中（${items.length}${collabState.taskNextBefore ? "+" : ""}件表示）`, "hc-quiet"),
          el("button", "標準（自分の未完了）に戻す", "text-button", {
            type: "button",
            onclick: () => {
              collabState.taskView = "mine";
              collabState.taskStatus = "active";
              collabState.taskBookmarkedOnly = false;
              collabState.taskQuery = "";
              collabState.taskNextBefore = null;
              statusSelect.value = "active";
              searchInput.value = "";
              syncToolbarState();
              loadList();
            },
          }),
        );
      } else {
        filterMeta.hidden = true;
        filterMeta.replaceChildren();
      }

      if (background && isUserEditingInsideList(container)) return;
      if (!items.length) {
        listBox.replaceChildren(...[missingFocusNotice, el("p", emptyMessage(), "empty")].filter(Boolean));
        return;
      }
      let nextBtn = null;
      if (collabState.taskNextBefore) {
        nextBtn = el("button", null, "load-more", el("span", "残りのタスクをさらに表示"), {
          type: "button",
          onclick: () => {
            setButtonBusy(nextBtn, true, "読み込み中…");
            loadList({append: true, moreBtn: nextBtn});
          },
        });
      }
      if (append && listBox.querySelector(".collab-task-card")) {
        const newCards = newlyAdded.map(task => buildTaskCard(task, taskHandlers));
        if (moreBtn && moreBtn.parentNode === listBox) moreBtn.remove();
        else listBox.querySelector(".load-more")?.remove();
        listBox.append(...newCards, ...(nextBtn ? [nextBtn] : []));
        return;
      }
      const preservedTaskDrafts = new Map();
      for (const node of listBox.querySelectorAll(".collab-task-card")) {
        const tid = Number(node.dataset?.taskId);
        if (!tid) continue;
        const th = node.querySelector(".collab-thread");
        const draftVal = th?.querySelector(".collab-reply-form")?.querySelector("textarea")?.value || "";
        if (th?.open || draftVal) {
          preservedTaskDrafts.set(tid, {open: Boolean(th?.open) || Boolean(draftVal), draft: draftVal});
        }
      }
      const cards = items.map((task, idx) => {
        const saved = preservedTaskDrafts.get(task.task_id);
        const c = buildTaskCard(task, saved ? {
          ...taskHandlers,
          preserveCommentsOpen: saved.open,
          preserveCommentDraft: saved.draft,
        } : taskHandlers);
        if (highlightFirst && idx === 0) c.classList.add("is-entering");
        return c;
      });
      if (missingFocusNotice) cards.unshift(missingFocusNotice);
      if (nextBtn) cards.push(nextBtn);
      listBox.replaceChildren(...cards);
      if (!append) listBox.querySelector(".is-focused")?.scrollIntoView({block: "nearest"});
    } catch (err) {
      progressBar?.remove();
      if (err?.name === "AbortError") return;
      if (req !== collabState.request || !listBox.isConnected) return;
      if (append) {
        setButtonBusy(moreBtn, false);
        if (typeof showNotice === "function") showNotice("残りのタスクを読み込めませんでした。もう一度お試しください。", "warn");
      } else {
        listBox.replaceChildren(el("div", null, "read-problem", el("p", "タスクを読み込めませんでした。")));
      }
    }
  }

  collabState.reloadList = (opts = {}) => loadList(opts);
  loadList();
}

// ---------- Tab 4: Shift Handover Summary ----------

function mountHandoverTab(container) {
  const toolbar = el("div", null, "collab-toolbar");
  const hoursWrap = el("div", null, "chips");
  const hourBtns = new Map();
  for (const h of [12, 24, 48, 72]) {
    const btn = el("button", `直近 ${h}時間`, collabState.handoverHours === h ? "chip chip-info" : "chip chip-muted", {
      type: "button", "aria-pressed": String(collabState.handoverHours === h),
      onclick: () => {
        if (collabState.handoverHours === h) return;
        collabState.handoverHours = h;
        for (const [val, b] of hourBtns.entries()) {
          const active = val === h;
          b.className = active ? "chip chip-info" : "chip chip-muted";
          b.setAttribute("aria-pressed", String(active));
        }
        loadHandover();
      },
    });
    hourBtns.set(h, btn);
    hoursWrap.append(btn);
  }
  const quickMsg = el("button", "引き継ぎ連絡を書く", "button", {
    type: "button",
    onclick: () => openQuickMessageDialog({channel: "general", defaultTitle: "シフト引き継ぎ", onCreated: () => loadHandover()}),
  });
  toolbar.append(hoursWrap, quickMsg);

  const content = el("div", null, "collab-handover-grid");
  container.replaceChildren(toolbar, content);

  async function loadHandover() {
    if (!content.isConnected) return;
    const {req, signal} = beginCollabListFetch();
    let progressBar = null;
    if (content.querySelectorAll(".card").length > 0) {
      progressBar = buildRevalidateBar("引き継ぎサマリーを更新しています…");
      content.prepend(progressBar);
    } else {
      content.replaceChildren(buildLoadingSkeleton(3, {label: "引き継ぎ情報をまとめています…"}));
    }
    try {
      const data = await api("hc/handover", {actor: hc.actor, hours: collabState.handoverHours}, {signal});
      if (req !== collabState.request || !content.isConnected) return;
      progressBar?.remove();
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

      const msgSec = el("section", null, "card", el("div", null, "card-head", el("h3", "重要・未解決・直近のテナント内連絡")));
      if (!(data.messages || []).length) {
        msgSec.append(el("p", "この期間の重要なテナント内連絡はありません。", "hc-quiet"));
      } else {
        for (const m of data.messages) {
          const unresolved = m.needs_resolution && !m.resolved_at;
          const ackChip = m.acked_by_me ? chip("確認済み", "done") : chip("未確認", "warn");
          let ackBtn = null;
          if (!m.acked_by_me) {
            ackBtn = el("button", null, "button", el("span", "確認済みにする"), {
              type: "button",
              onclick: async () => {
                setButtonBusy(ackBtn, true);
                try {
                  await hcPost("message.ack", {message_id: m.message_id, note: ""}, {quiet: true});
                  notifState.pollEtag = "";
                  broadcastNotifSync();
                  pollNotifications({force: true});
                  replaceNodeInPlace(ackChip, chip("確認済み", "done"));
                  ackBtn.remove();
                } catch {
                  setButtonBusy(ackBtn, false);
                }
              },
            });
          }
          const row = el("div", null, "collab-handover-row",
            el("div", null, "collab-handover-main",
              el("div", null, "chips",
                unresolved ? chip("未解決の相談", "warn") : null,
                m.pinned ? chip("ピン留め", "info") : null,
                m.priority !== "normal" ? chip(MSG_PRIORITIES[m.priority], "warn") : null,
                m.patient_name ? chip(m.patient_name, "muted") : null,
                ackChip,
              ),
              el("strong", m.title || m.body.slice(0, 60)),
              el("p", `${m.author_name} · ${notifTime(m.created_at)} — ${m.body.slice(0, 120)}`, "hc-quiet"),
            ),
            el("div", null, "card-actions",
              ackBtn,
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
          let rowNode = null;
          const doneBtn = el("button", null, "button", el("span", "完了"), {
            type: "button",
            onclick: async () => {
              setButtonBusy(doneBtn, true);
              try {
                await hcPost("task.update", {task_id: t.task_id, values: {status: "done", version: t.version}}, {quiet: true});
                notifState.pollEtag = "";
                broadcastNotifSync();
                pollNotifications({force: true});
                animateRemoveNode(rowNode, () => {
                  if (!taskSec.querySelectorAll(".collab-handover-row").length) {
                    taskSec.append(el("p", "未完了のタスクはありません。", "hc-quiet"));
                  }
                });
              } catch {
                setButtonBusy(doneBtn, false);
              }
            },
          });
          rowNode = el("div", null, "collab-handover-row",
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
              doneBtn,
              el("button", "開く", "text-button", {
                type: "button",
                onclick: () => setScreen("collab", {section: "tasks", id: t.task_id}),
              }),
            ),
          );
          taskSec.append(rowNode);
        }
      }

      const mcsSec = el("section", null, "card", el("div", null, "card-head", el("h3", "直近のMCS受信")));
      if (!(data.mcs_recent || []).length) {
        mcsSec.append(el("p", "この期間の新しいMCS受信通知はありません。", "hc-quiet"));
      } else {
        for (const n of data.mcs_recent) {
          mcsSec.append(buildNotificationCard(n, {compact: true, onChanged: () => loadHandover()}));
        }
      }

      content.replaceChildren(statsStrip, msgSec, taskSec, mcsSec);
    } catch (err) {
      progressBar?.remove();
      if (err?.name === "AbortError") return;
      if (req !== collabState.request || !content.isConnected) return;
      content.replaceChildren(el("div", null, "read-problem", el("p", "引き継ぎ情報を読み込めませんでした。")));
    }
  }

  collabState.reloadList = () => loadHandover();
  loadHandover();
}

// ---------- Embedded widgets for Patient Sheet and Today Screen ----------

function patientCollabCard(patient, mcsLink, current) {
  if (!hc.enabled || hc.readOnly || !patient?.patient_id) return null;
  const body = el("div", null, "sheet-collab-body");
  const projectId = mcsLink?.project_id || null;
  let loadSeq = 0;
  const load = async () => {
    const seq = ++loadSeq;
    const reqActor = hc.actor;
    if (!notifEnabled() || !reqActor) {
      body.replaceChildren(el("p", "画面上部で操作者を選択すると、この患者のテナント内連絡とタスクを表示します。", "hc-quiet"));
      return;
    }
    body.replaceChildren(buildLoadingSkeleton(2, {compact: true, label: "テナント内連絡とタスクを確認しています…"}));
    try {
      const data = await api("hc/patient-collab", {actor: reqActor, patient: patient.patient_id});
      if (seq !== loadSeq || hc.actor !== reqActor || !current() || !body.isConnected) return;
      const tasks = data.tasks || [], msgs = data.messages || [];
      if (!tasks.length && !msgs.length) {
        body.replaceChildren(el("p", "この患者に紐づく未完了のタスクやテナント内連絡はありません。", "hc-quiet"));
        return;
      }
      const nodes = [];
      if (tasks.length) {
        nodes.push(el("h4", `未完了タスク ${tasks.length}件`));
        for (const t of tasks) {
          let rowNode = null;
          const doneBtn = el("button", null, "button", el("span", "完了"), {
            type: "button",
            onclick: async () => {
              setButtonBusy(doneBtn, true);
              try {
                await hcPost("task.update", {task_id: t.task_id, values: {status: "done", version: t.version}}, {quiet: true});
                notifState.pollEtag = "";
                broadcastNotifSync();
                pollNotifications({force: true});
                animateRemoveNode(rowNode, load);
              } catch {
                setButtonBusy(doneBtn, false);
              }
            },
          });
          rowNode = el("div", null, "collab-handover-row",
            el("div", null, "collab-handover-main",
              el("div", null, "chips",
                t.overdue ? chip("期限超過", "warn") : t.due_today ? chip("本日締切", "info") : chip(TASK_STATUSES[t.status], "muted"),
                t.due_date ? chip(dayLabel(t.due_date), t.overdue ? "warn" : "muted") : null,
              ),
              el("strong", t.title),
              el("p", `担当: ${t.assignee_name || "未割当"}`, "hc-quiet"),
            ),
            el("div", null, "card-actions",
              doneBtn,
              el("button", "詳細", "text-button", {
                type: "button",
                onclick: () => setScreen("collab", {section: "tasks", id: t.task_id}),
              }),
            ),
          );
          nodes.push(rowNode);
        }
      }
      if (msgs.length) {
        nodes.push(el("h4", `最近のテナント内連絡 ${msgs.length}件`));
        for (const m of msgs) {
          const unresolved = m.needs_resolution && !m.resolved_at;
          const ackChip = m.acked_by_me ? chip("確認済み", "done") : chip("未確認", "warn");
          let ackBtn = null;
          if (!m.acked_by_me) {
            ackBtn = el("button", null, "button", el("span", "確認"), {
              type: "button",
              onclick: async () => {
                setButtonBusy(ackBtn, true);
                try {
                  await hcPost("message.ack", {message_id: m.message_id, note: ""}, {quiet: true});
                  notifState.pollEtag = "";
                  broadcastNotifSync();
                  pollNotifications({force: true});
                  replaceNodeInPlace(ackChip, chip("確認済み", "done"));
                  ackBtn.remove();
                } catch {
                  setButtonBusy(ackBtn, false);
                }
              },
            });
          }
          nodes.push(el("div", null, "collab-handover-row",
            el("div", null, "collab-handover-main",
              el("div", null, "chips",
                unresolved ? chip("未解決の相談", "warn") : null,
                m.pinned ? chip("ピン留め", "info") : null,
                ackChip,
              ),
              el("strong", m.title || m.body.slice(0, 60)),
              el("p", `${m.author_name} · ${notifTime(m.created_at)}${m.reply_count ? ` · 返信 ${m.reply_count}` : ""}`, "hc-quiet"),
            ),
            el("div", null, "card-actions",
              ackBtn,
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
      if (seq === loadSeq && hc.actor === reqActor && current() && body.isConnected) {
        body.replaceChildren(el("p", "テナント内連絡・タスクを読み込めませんでした。", "hc-quiet"));
      }
    }
  };
  const actions = [
    el("button", "＋ テナント内連絡", "button", {
      type: "button",
      onclick: () => openQuickMessageDialog({channel: "patient", patientId: patient.patient_id, patientName: patient.name, projectId, onCreated: load}),
    }),
    el("button", "＋ タスク追加", "button", {
      type: "button",
      onclick: () => openQuickTaskDialog({patientId: patient.patient_id, patientName: patient.name, projectId, onCreated: load}),
    }),
  ];
  const widget = card("この患者のテナント内連絡・タスク", [body], {wide: true, actions});
  widget.classList.add("actor-restricted");
  widget.refreshActor = () => {
    const active = notifEnabled();
    for (const btn of actions) btn.hidden = !active;
    load();
  };
  widget.refreshActor();
  return widget;
}

function attachTodayCollabStrip(host) {
  if (!hc.enabled || hc.readOnly || !host) return;
  const slot = el("div", null, "today-collab-slot actor-restricted");
  host.prepend(slot);
  let stripSeq = 0;
  const loadStrip = () => {
    const seq = ++stripSeq;
    slot.replaceChildren();
    if (!notifEnabled()) return;
    const reqActor = hc.actor;
    api("hc/handover", {actor: reqActor, hours: 24}).then(data => {
      if (seq !== stripSeq || hc.actor !== reqActor || !slot.isConnected || !data?.counts) return;
      const c = data.counts;
      const items = [];
      if (notifState.unreadTotal > 0) {
        items.push(el("button", `未読通知 ${notifState.unreadTotal}件`, "chip chip-info", {
          type: "button", onclick: () => {
            collabState.notifFilter = "unread";
            collabState.notifCategory = "";
            setScreen("collab", {section: "notifications"});
          },
        }));
      }
      if (c.overdue_tasks > 0) {
        items.push(el("button", `期限超過タスク ${c.overdue_tasks}件`, "chip chip-warn", {
          type: "button", onclick: () => {
            collabState.taskView = "overdue";
            collabState.taskStatus = "active";
            collabState.taskBookmarkedOnly = false;
            collabState.taskQuery = "";
            setScreen("collab", {section: "tasks"});
          },
        }));
      }
      if (c.due_today_tasks > 0) {
        items.push(el("button", `本日締切タスク ${c.due_today_tasks}件`, "chip chip-planned", {
          type: "button", onclick: () => {
            collabState.taskView = "due_today";
            collabState.taskStatus = "active";
            collabState.taskBookmarkedOnly = false;
            collabState.taskQuery = "";
            setScreen("collab", {section: "tasks"});
          },
        }));
      }
      if (c.unresolved_messages > 0) {
        items.push(el("button", `未解決の相談 ${c.unresolved_messages}件`, "chip chip-warn", {
          type: "button", onclick: () => {
            collabState.msgChannel = "";
            collabState.msgMentionsOnly = false;
            collabState.msgUnackedOnly = false;
            collabState.msgUnresolvedOnly = true;
            collabState.msgBookmarkedOnly = false;
            collabState.msgQuery = "";
            setScreen("collab", {section: "messages"});
          },
        }));
      }
      if (c.unacked_messages > 0) {
        items.push(el("button", `未確認の重要連絡 ${c.unacked_messages}件`, "chip chip-info", {
          type: "button", onclick: () => {
            collabState.msgChannel = "";
            collabState.msgMentionsOnly = false;
            collabState.msgUnackedOnly = true;
            collabState.msgUnresolvedOnly = false;
            collabState.msgBookmarkedOnly = false;
            collabState.msgQuery = "";
            setScreen("collab", {section: "messages"});
          },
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
  };
  slot.refreshActor = loadStrip;
  loadStrip();
}

hcScreens.register("collab", {
  label: "連絡・タスク",
  order: 15,
  show: options => showCollab(options),
  available: () => Boolean(hc.enabled && !hc.readOnly),
  listKind: "none",
});
