// ---------- 「チャット」画面: a deck of newest-first columns ----------
// The mixed feed is the permanent first column; patient columns open beside it. Columns
// are identified by the patient's integrated channel, never by a single room, so the same
// chart does not stay twice: a column opened before any answer names its unit keeps the room as a
// provisional key, and the two columns of one chart merge once either reads (chatAdoptUnit); until
// then both unread columns are listed. Activating an open patient scrolls to its column instead of
// closing it; only the explicit close button removes a column, and closing forgets that
// column's state. Column state (items, paging, the post-based reading anchor, expansions)
// lives in memory only and survives screen transitions, so a round trip into the patient
// timeline restores the same reading position. A scope or operator change forgets it all
// (the saved posts and the visit flow included); a new snapshot generation forgets the cursors
// and closed columns but keeps the saved references, which are checked again whenever they are
// opened (chatForgetState). Reads go through a
// small concurrency-limited loader: offscreen columns load lazily, closing a column cancels
// its read, and a stale answer is always discarded. Posts render through the unchanged
// post() cards, so summaries, urgency, stamps and detail/thread reads behave exactly as in
// the patient timeline.

// ---------- workspace state ----------
const CHAT_READ_CONCURRENCY = 3;
const CHAT_PATIENT_COLUMN_LIMIT = 20;
const CHAT_POST_LIMIT = 500;
const chatWorkspace = {
  columns: [],        // ordered keys; "feed" first, then "p<primary project id>"
  activeKey: "feed",  // the visible column on mobile, the focused one on desktop
  density: "standard",
  maximized: null,   // the one column shown alone, or null; restore holds the deck to go back to
  restore: null,
  feedCollapsed: false,  // 「すべての患者」 folded to its heading
  epoch: null,       // {sig, generation} the held state belongs to (chatCheckEpoch)
  deckLeft: 0,       // the deck's horizontal position, restored on return
  notice: null,      // a deck-level note shown in the feed (a column that could not open)
};
const chatColumnState = new Map();  // key -> column state, survives navigation within the session
// What the server said about units (#1061): whether its chats answers name them (a column's
// project_ids, a row's unit_id; null until an answer says, false for an older server), and each room's
// unit as answered (room -> the unit's first room). The room map is forgotten with the scope and the
// generation (chatForgetState); whether the server names units is kept, as it does not change with them.
let chatServerUnits = null;
const chatRoomUnits = new Map();
const chatMobile = globalThis.matchMedia?.("(max-width: 899px)");
// The one place the deck asks for the phone layout (the DOM checks replace it to simulate one).
function mobileColumns() {
  return Boolean(chatMobile?.matches);
}

function chatScopeSig() {
  const scope = typeof hc === "undefined" || !hc.enabled ? "all" : hc.scope;
  const revision = scope === "mine" && hc.assignmentRevision ? `:${hc.assignmentRevision}` : "";
  return `${scope}:${typeof hc === "undefined" ? "" : hc.actor ?? ""}${revision}`;
}
// A column is keyed by its unit's first room ("p<id>"). The server decides the unit: an open column
// whose answer named this room, else the unit a read row named, else (before any answer) the room
// itself as a provisional key that the column's own answer corrects. Only an older server, whose
// answers name no unit, keys by the patient list.
function chatKey(project) {
  if (project == null) return "feed";
  for (const key of chatWorkspace.columns) {
    // A stale column's unit is the answer of an older generation: not trusted until it reads again.
    const cs = chatColumnState.get(key);
    if (cs && !cs.stale && cs.unit?.includes(project)) return key;
  }
  if (chatRoomUnits.has(project)) return "p" + chatRoomUnits.get(project);
  if (chatServerUnits === true) return "p" + project;
  const row = chatPatientRow(project);
  const ids = row ? channelIds(row) : [];
  return "p" + (ids.length ? ids[0] : project);
}
function chatReadingConditions() {
  return {
    // Quick filters: the selected conditions (OR), whether the second row is open, whether
    // undecidable posts are shown too, and where the unfiltered reader was.
    filters: new Set(), filtersMore: false, showUndecided: false, unfilteredPlace: null,
    // The period of 「…の変化」 (null takes the default, chatVisitPeriod) and the start typed for
    // 「指定日時以降」: the field as typed, its second once accepted, and why it was not.
    visitPeriod: null, visitSinceText: "", visitSince: null, visitSinceProblem: null,
  };
}
function chatColumn(key) {
  let cs = chatColumnState.get(key);
  if (!cs) {
    cs = {
      key, feed: key === "feed", project: key === "feed" ? null : Number(key.slice(1)),
      name: null, pinned: false,
      items: [], cursor: null, exhausted: false, loaded: false, error: null,
      // Replies page separately from parents: their own cursor (null = none or the server
      // has no continuation) and whether the reader already paged them.
      repliesCursor: null, repliesPaged: false, repliesTruncated: false, repliesContinuation: false, repliesHead: null,
      loading: false, queued: false, controller: null, generation: null,
      readToken: 0, readScope: null, near: false, inView: false, stale: false,
      // Reading position by post: {message, delta} of the first visible card; a pending
      // search for it after a new generation ({pages}); whether the search gave up.
      anchor: null, seek: null, pendingAlign: null, restoreFailed: false, rooms: "",
      // The rooms the server read for this column (project_ids, unit order; null until it answers)
      // and its column_state; the card-level reads waiting for the column to be shown.
      unit: null, columnState: null, sideWaiting: [],
      scrollTop: 0, expandedPosts: new Set(), expandedPostsTouched: new Set(), newestKey: null, reviewedKey: null, width: null,
      pendingDiff: chatEmptyDiff(),
      feedView: "time", viewPlaces: {}, expandedGroups: new Set(), groupOrder: null,
      ...chatReadingConditions(), filterEls: null, visitChanges: null, visitChangesOpen: false,
      // This column's density over the deck-wide one (null follows the deck); the threads
      // opened inside cards (keys, and the read sections kept for re-renders).
      density: null, openReplies: new Set(), inlineThreads: new Map(),
      el: null, postsEl: null, headEls: null,
    };
    chatColumnState.set(key, cs);
  }
  return cs;
}

function writeChatCols(cols) {
  state.chatCols = cols;
  writeScreenHash({cols: cols.length ? cols.join(",") : null});
}
// The open set in column order, as project ids for the hash.
function chatColsOrder() {
  return chatWorkspace.columns.filter(key => key !== "feed").map(key => chatColumn(key).project);
}
function chatPatientColumnCount(keys = chatWorkspace.columns) {
  return keys.filter(key => key !== "feed").length;
}
function chatCapColumns(keys) {
  const out = [];
  let patients = 0, omitted = 0;
  for (const key of new Set(keys)) {
    if (key === "feed" || patients < CHAT_PATIENT_COLUMN_LIMIT) {
      out.push(key);
      if (key !== "feed") ++patients;
    } else ++omitted;
  }
  return {keys: out, omitted};
}

function chatPatientRow(project) {
  if (project == null) return null;
  return state.patients.find(row => visibleChannel(row) && channelIds(row).includes(project)) || null;
}
function chatPatientName(project, fallback = null) {
  const row = chatPatientRow(project);
  return row && patientTitle(row) || fallback || `MCS ID ${project}`;
}
// A column's display name: the patient row when linked, else whatever the feed revealed.
function chatColumnName(cs) {
  if (cs.feed) return "すべての患者";
  return cs.name || chatPatientName(cs.project, null);
}

// ---------- concurrency-limited loader ----------
// At most three reads run at once. Waiting reads start in priority order, decided when a
// slot frees (so a re-selection moves a column up): the selected column first, then the
// columns in view, then the ones just outside it (PC prefetch margin); FIFO within a rank.
// A slot is held until its request settles — an aborted request frees it as soon as the
// browser rejects it, one without AbortController only when the network answers.
let chatReadsActive = 0, chatReadSeq = 0;
const chatReadQueue = [];
// Test-facing counters: API requests actually sent, and the highest concurrency reached.
// Restoring ten columns is not ten requests; these keep the two apart.
const chatReadStats = {requests: 0, peak: 0};
function chatReadPriority(cs) {
  if (!cs) return -1;  // The deck's refresh determines which generation the columns should read.
  if (cs.key === chatWorkspace.activeKey) return 0;
  return cs.inView ? 1 : 2;
}
function chatPumpReads() {
  while (chatReadsActive < CHAT_READ_CONCURRENCY && chatReadQueue.length) {
    let best = 0;
    for (let at = 1; at < chatReadQueue.length; at++) {
      if (chatReadPriority(chatReadQueue[at].cs) < chatReadPriority(chatReadQueue[best].cs)) best = at;
    }
    const [job] = chatReadQueue.splice(best, 1);
    if (job.side) {
      // A card's read: dropped when what asked for it is gone, held back while its column is hidden.
      if (!job.live()) {job.drop(); continue;}
      if (job.cs && !chatColumnShown(job.cs)) {job.cs.sideWaiting.push(job); continue;}
    } else {
      if (job.cs.queued !== job) continue;  // superseded or cancelled before it started
      if (hc.mode !== "chats") {chatDropQueuedRead(job.cs); continue;}
      job.cs.queued = false;
    }
    chatReadsActive += 1;
    chatReadStats.peak = Math.max(chatReadStats.peak, chatReadsActive);
    job.run().finally(() => {chatReadsActive -= 1; chatPumpReads();});
  }
}
function chatQueueRead(cs, kind, run) {
  if (cs.queued) {
    // One queue entry per column: the newer request replaces the stale one.
    const at = chatReadQueue.indexOf(cs.queued);
    if (at >= 0) chatReadQueue.splice(at, 1);
  }
  const job = {cs, kind, run};
  cs.queued = job;
  chatReadQueue.push(job);
  chatPumpReads();
}
// The reads a column's cards make (the replies opened in a card, 「前回の訪問からの変化」) take the same
// three slots as the columns' own reads, without replacing the column's queued read. They wait while
// the column is hidden and start when it is shown (chatEnsureRead). The answer settles the promise; a
// read whose asker is gone (live() false) before it starts is never sent and rejects as aborted.
// run receives the column's signal for card reads: closing the column aborts the ones in flight.
// The deck's own refresh has no column. The generation and patient-list readers own their signals.
function chatQueueSideRead(cs, run, live = () => true) {
  return new Promise((resolve, reject) => {
    const job = {cs, kind: "side", side: true, live,
      run: () => {
        if (cs && !cs.sideAbort && globalThis.AbortController) cs.sideAbort = new AbortController();
        return run(cs?.sideAbort?.signal ?? null).then(resolve, reject);
      },
      drop: () => reject(Object.assign(new Error("chat_read_dropped"), {name: "AbortError"}))};
    chatReadQueue.push(job);
    chatPumpReads();
  });
}
// A column leaving the deck takes its card reads with it: queued or waiting, they settle as aborted.
function chatDropSideReads(cs) {
  try {cs.sideAbort?.abort();} catch {}
  cs.sideAbort = null;
  const mine = chatReadQueue.filter(job => job.side && job.cs === cs);
  for (const job of mine) chatReadQueue.splice(chatReadQueue.indexOf(job), 1);
  for (const job of [...mine, ...cs.sideWaiting.splice(0)]) job.drop();
}
// Cancelling also retires the read's token, so its answer is recognised as replaced even
// where AbortController does not exist and the request runs to completion.
function chatCancelRead(cs) {
  cs.readToken = ++chatReadSeq;
  try {cs.controller?.abort();} catch {}
  cs.controller = null;
  cs.loading = false;
  // A cancelled continuation no longer owes the reader a focus move: a later read (the place search) must not act on it.
  cs.focusAdded = null;
  cs.postsEl?.removeAttribute("aria-busy");
  if (cs.queued) {
    const at = chatReadQueue.indexOf(cs.queued);
    if (at >= 0) chatReadQueue.splice(at, 1);
    cs.queued = false;
  }
}
// Whether a column is on screen for reading purposes — the one rule behind lazy first
// reads, refreshes and selection. Mobile shows only the selected column; a maximized column
// hides the rest; a PC without IntersectionObserver cannot tell, so every deck column counts.
function chatColumnShown(cs) {
  if (hc.mode !== "chats" || !cs.el || !chatWorkspace.columns.includes(cs.key)) return false;
  if (chatWorkspace.maximized && cs.key !== chatWorkspace.maximized) return false;
  if (mobileColumns()) return cs.key === chatWorkspace.activeKey;
  if (cs.feed && chatWorkspace.feedCollapsed) return false;
  if (!globalThis.IntersectionObserver) return true;
  return cs.key === chatWorkspace.activeKey || Boolean(cs.near);
}
// A shown column reads what it is missing: its first page, or the refresh it skipped
// while hidden. Columns already reading or waiting are left alone.
function chatFirstPageConnectionFailure(cs) {
  return !cs.items.length && ["connection_failed", "read_timeout"].includes(cs.error?.code);
}
function chatEnsureRead(cs) {
  if (!chatColumnShown(cs)) return;
  if (cs.sideWaiting.length) {
    chatReadQueue.push(...cs.sideWaiting.splice(0));
    chatPumpReads();
  }
  if (cs.loading || cs.queued) return;
  if (cs.stale) {
    chatSetStale(cs, false);
    chatReadColumn(cs, {restart: true});
  } else if (!cs.loaded && !cs.error) chatReadColumn(cs, {});
  // A first page that only failed on the connection holds nothing: showing the column again
  // is the retry the error control would offer, without losing anything.
  else chatRetryFailedFirstPage(cs);
}
// Waiting reads of columns that are no longer shown are dropped (they re-queue when shown
// again); reads already on the wire finish and fill the column's cache.
function chatDropHiddenReads() {
  for (const key of chatWorkspace.columns) {
    const cs = chatColumn(key);
    if (!cs.queued || chatColumnShown(cs)) continue;
    chatDropQueuedRead(cs);
  }
}
function chatDropQueuedRead(cs) {
  chatCancelRead(cs);
  if (cs.loaded) chatSetStale(cs, true);
}
// A hidden column skips 「更新」 and only carries a mark; it reads when it is shown again.
function chatSetStale(cs, on) {
  if (on && state.detailPatient?.cs === cs) closeDetail();
  cs.stale = on;
  cs.headEls?.review?.sync();
  if (!cs.el) return;
  if (on) cs.el.dataset.stale = "true";
  else delete cs.el.dataset.stale;
}

// ---------- rendering ----------
function chatPatientChip(row) {
  // The mixed feed can arrive before the directory. Use the post's own
  // room, even if a paired chart opens a column under a different ID.
  const room = chatSubIds(null, row.project_id, row.patient_name);
  if (!row.patient_name && !room) return null;
  const name = el("span", row.patient_name || room, "chat-source");
  if (row.patient_name && room) name.append(el("small", room));
  const jump = el("button", null, "chat-patient", {type: "button"});
  jump.append(icon("patients"), name);
  jump.title = "この患者の列を表示";
  jump.setAttribute("aria-label", [row.patient_name, room].filter(Boolean).join("、") + " の列を表示");
  jump.onclick = () => openOrFocusChatColumn(row.project_id, {name: row.patient_name});
  return jump;
}

// Fold secondary states and follow-up actions, including bookmarks in compact mode, into one
// disclosure. What decides care — urgency, missing bodies, missing replies, uncertainty —
// is a warning and never folds; neither does an observed edit or deletion of the post.
function chatFoldTiers(content, compact = false) {
  const footer = content.querySelector(".post-footer");
  const commands = content.querySelector(".post-commands");
  if (!footer && !commands) return;
  const label = el("summary");
  const details = el("details", null, "chat-tiers", label);
  const keep = el("div", null, "post-footer chat-footer-keep");
  const states = el("div", null, "post-footer");
  if (footer) {
    for (const node of [...footer.children]) {
      const classes = node.className || "";
      const warning = /chip-warn|chip-urgent|observed-change/.test(classes);
      const primary = /reply-link|post-original|chat-inline-replies-toggle/.test(classes);
      if (warning || primary || /chip-info/.test(classes) || node.classList.contains("post-primary")) keep.append(node);
      else states.append(node);
    }
    footer.remove();
    if (states.children.length) details.append(states);
  }
  const labels = states.children.length ? ["状態・確認"] : [];
  const stateLabels = labels.length;
  if (commands) {
    // One direct path to stamps at every density, including replies.
    if (!compact) {
      const tools = el("span", null, "chat-quick-tools");
      for (const selector of [".chat-save", ".chat-reviewed-toggle"]) {
        const node = commands.querySelector(selector);
        if (node) tools.append(node);
      }
      if (tools.children.length) {
        const notice = [...keep.children].find(node => node.classList.contains("chip"));
        if (notice) notice.before(tools);
        else keep.append(tools);
      }
    }
    for (const selector of [".stamp-picker", ".stamp-unavailable"]) {
      const node = commands.querySelector(selector);
      if (node) keep.append(node);
    }
    if (commands.children.length) {
      if (compact) labels.push("操作");
      else {
        if (commands.querySelector(".request-create")) labels.push("依頼");
        if (commands.querySelector(".post-collab-actions")) labels.push("連絡・タスク");
      }
      details.append(commands);
    } else commands.remove();
  }
  if (details.children.length > 1) {
    label.title = labels.join("・") || "操作";
    const short = labels.slice(stateLabels).join("・") || labels[0] || "操作";
    label.setAttribute("aria-label", label.title);
    label.append(icon("more"), el("span", short, "chat-tiers-short", {"aria-hidden": "true"}),
      el("span", label.title, "chat-tiers-name"));
    bindPostDisclosure(details);
    const picker = keep.querySelector(".stamp-picker");
    if (picker) keep.append(el("div", null, "chat-reactions", picker, details));
    else keep.append(details);
  }
  if (keep.children.length) content.append(keep);
  // The latest reply closes the card, next to where its thread opens.
  const latest = [...content.children].find(node => node.className === "post-latest-reply");
  if (latest) content.append(latest);
}
// Three densities, deck-wide with a per-column override.
const CHAT_DENSITIES = [["standard", "標準"], ["compact", "コンパクト"], ["original", "原文重視"]];
function chatDensity(cs) {return cs?.density || chatWorkspace.density;}
function chatDensityLabel(key) {return CHAT_DENSITIES.find(([value]) => value === key)?.[1] || "標準";}
function chatOriginalDensity(content, cs, key, density) {
  const original = content.querySelector(".post-original");
  if (original) {
    if (density === "original" && !cs.expandedPostsTouched.has(key)) {
      original.dataset.densityOpen = "1";
      original.open = true;
    }
    // The open/closed original is part of the column state: it survives navigation.
    if (cs.expandedPosts.has(key)) original.open = true;
    // The browser fires "toggle" after a scripted open too. That first event is the page's own
    // opening, not the reader's: recording it would keep 原文重視's originals open in 標準.
    let scripted = Boolean(original.open);
    original.addEventListener("toggle", () => {
      if (scripted) {
        scripted = false;
        if (original.open) return;
      }
      delete original.dataset.densityOpen;
      cs.expandedPostsTouched.add(key);
      if (original.open) cs.expandedPosts.add(key);
      else cs.expandedPosts.delete(key);
    });
  }
}
// Replies open inside the card through the shared thread reader (replySection), with the
// column as its scroll panel. An opened thread is column state: a re-render re-attaches the
// same section instead of reading it again, and a new snapshot generation reads it afresh.
function chatInlineReply(reply, root = null, cs = chatColumn("feed")) {
  const density = chatDensity(cs);
  const card = post(namedPost(reply, root), false, null, {inlineThread: true, chatCard: true});
  card.className += " chat-inline-reply";
  // A reply opened in the card is saved like any card: a reference to the reply and its post (#1071).
  // The thread's rows name no unit; the post they answer was read in the same room by the same column
  // read, so its unit is the reply's (chatSaveRef takes it only for that same room).
  const content = card.querySelector(".post-content") || card;
  const save = chatSaveButton(reply, root);
  const commands = content.querySelector(".post-commands");
  if (commands) commands.append(save);
  else content.append(el("div", null, "post-commands", save));
  const parent = root?.message_id ?? reply.parent_id;
  chatOriginalDensity(content, cs, `inline:${reply.project_id}:${parent}:${reply.message_id}`, density);
  chatFoldTiers(content, density === "compact");
  // Reuse the loaded page and its continuation. Only the replies whose layout
  // changed need new cards, including pages read while the column was hidden.
  card.syncDensity = () => {
    if (density === chatDensity(cs)) return;
    const next = chatInlineReply(reply, root, cs);
    const tiers = next.querySelector(".chat-tiers");
    if (tiers && card.querySelector(".chat-tiers")?.open) tiers.open = true;
    card.before(next);
    card.remove();
  };
  return card;
}
function chatInlineThread(row, cs, key) {
  const kept = cs.inlineThreads.get(key);
  if (kept && kept.generation === state.generation) {
    for (const card of kept.thread.querySelectorAll(".chat-inline-reply")) card.syncDensity();
    syncStampControls(kept.thread);
    // A collapsed thread was off the page when the same post could be saved elsewhere.
    for (const button of kept.thread.querySelectorAll(".chat-save")) syncChatSaveButton(button);
    return kept;
  }
  const project = row.project_id;
  const entry = {generation: state.generation, thread: null};
  const current = () => chatColumnState.get(cs.key) === cs && cs.inlineThreads.get(key) === entry &&
    project != null && scopeAllowsProject(project);
  const {thread, readReplies} = replySection({source: row, project, current, inline: true,
    read: (kind, values) => chatQueueSideRead(cs, signal => api(kind, values, {signal}), current),
    render: reply => chatInlineReply(reply, row, cs),
    scrollPanel: () => cs.postsEl || $("timeline")});
  thread.className += " chat-inline-thread";
  thread.dataset.focusKey = "replies:" + key;
  thread.tabIndex = -1;
  entry.thread = thread;
  kept?.thread.remove();
  cs.inlineThreads.set(key, entry);
  entry.loaded = readReplies(null);
  return entry;
}
function chatInlineToggle(row, cs, key, content) {
  const button = el("button", null, "text-button chat-inline-replies-toggle", {type: "button"});
  const sync = () => {
    const open = cs.openReplies.has(key);
    button.textContent = open ? "返信を閉じる" : `返信 ${row.stored_replies}件`;
    button.setAttribute("aria-label", open ? "返信を閉じる" : `返信 ${row.stored_replies}件をここで開く`);
    button.setAttribute("aria-expanded", String(open));
  };
  sync();
  button.onclick = () => {
    if (cs.openReplies.has(key)) {
      cs.openReplies.delete(key);
      cs.inlineThreads.get(key)?.thread.remove();
    } else {
      cs.openReplies.add(key);
      content.append(chatInlineThread(row, cs, key).thread);
    }
    sync();
  };
  return button;
}
// ---------- review position: 「ここまで確認」 ----------
// Review work breaks constantly — a phone call, a visitor — and the interruption costs the
// mental position: which posts in this column are already absorbed. One tap on a card marks
// it as the review frontier: the strip reads 「ここまで確認済み」 for this post and everything
// newer above it, and the unread remainder below is where the review resumes. The mark is a
// per-column session memory, so it survives moving between screens but never leaves memory.
function chatReviewedButton(cs, card) {
  const key = card.dataset.message, base = card.className;
  const button = el("button", null, "chat-reviewed-toggle", {type: "button"});
  button.append(icon("check"), el("span", "ここまで確認", "chat-action-label"));
  button.syncReviewed = () => {
    const on = cs.reviewedKey === key;
    button.classList.toggle("active", on);
    button.setAttribute("aria-pressed", String(on));
    button.title = on ? "確認の位置の印をはずす" : "この投稿まで確認した印をつける";
    card.className = on ? base + " chat-reviewed" : base;
    const strip = card.querySelector(".chat-reviewed-strip");
    if (on && !strip) card.prepend(el("div", "ここまで確認済み", "chat-reviewed-strip", {role: "note"}));
    if (!on) strip?.remove();
  };
  button.onclick = () => {
    // Keep keyboard focus and open disclosures on the actual cards, including the compact command menu.
    const previous = cs.postsEl?.querySelector(".chat-reviewed")?.querySelector(".chat-reviewed-toggle");
    cs.reviewedKey = cs.reviewedKey === key ? null : key;
    if (previous && previous !== button) previous.syncReviewed();
    button.syncReviewed();
  };
  button.syncReviewed();
  return button;
}
function chatPost(row, cs, {feed = false, cont = false} = {}) {
  const density = chatDensity(cs);
  const inlineThread = !row.parent_id && row.stored_replies > 0;
  const card = post(row, false, null, {inlineThread, chatCard: true});
  card.dataset.message = `${row.project_id}:${row.message_id}`;
  if (cont) card.classList.add("chat-post-cont");
  if ("reply_card" in row) card.classList.add("chat-reply-card");
  if (density !== "standard") card.dataset.density = density;
  const content = card.querySelector(".post-content");
  if (!content) return card;
  // The sticky day heading already names the date on a chronological column.
  // The grouped view and inline replies have no such heading.
  if (!cs.feed || cs.feedView === "time") {
    const time = content.querySelector(".timestamp");
    time.title = time.textContent;
    time.setAttribute("aria-label", time.title);
    time.textContent = fmt(row.posted_at_ts, {hour: "2-digit", minute: "2-digit"});
  }
  // A feed reply card leads with whom it answers and that post's opening lines, so a late
  // answer to an old post reads in context without opening the detail. Activating the
  // card's detail button lands on this reply inside the thread.
  if ("reply_card" in row) {
    const root = row.reply_card;
    const quote = el("div", null, "chat-reply-quote");
    const head = el("p", null, "chat-reply-to");
    head.append(icon("reply"), el("span", !root ? "返信" : root.sender_name ? `${root.sender_name}さんへの返信`
      : "返信（返信先の投稿者は未取得）"));
    quote.append(head);
    if (root) {
      // A deleted root is said as such — never as "not fetched", and its old text is not repeated.
      if (root.body_state === "deleted") {
        quote.append(el("p", null, "chat-reply-quote-text chat-reply-quote-state", el("time", postTime(root.posted_at_ts), "timestamp"),
          el("span", "削除された投稿への返信です。", "state-note")));
      } else {
        // Only an excerpt is cut to the lines that fit; a note on the state of the root is read in full.
        const unfetched = !root.snippet && root.body_state !== "full";
        const text = el("p", null, unfetched ? "chat-reply-quote-text chat-reply-quote-state" : "chat-reply-quote-text");
        text.append(el("time", postTime(root.posted_at_ts), "timestamp"));
        if (root.snippet) text.append(el("span", root.snippet.replace(/\s+/g, " ").trim()));
        else if (unfetched) text.append(el("span", "返信先の本文は未取得です。", "state-note"));
        quote.append(text);
      }
    } else {
      quote.append(el("p", "返信先の投稿は未取得です。", "state-note"));
    }
    content.prepend(quote);
  }
  const footer = content.querySelector(".post-footer");
  chatOriginalDensity(content, cs, card.dataset.message, density);
  // A text not fetched yet says how to read it again (#1066); the body itself stays as the post card draws it.
  if (chatRowBasis(row) === "unfetched") {
    const retry = el("p", "収集が進んだら、画面上部の「更新」か「更新あり」を押して、本文を取得できたか確かめてください。", "state-note chat-body-retry");
    if (footer) footer.before(retry);
    else content.append(retry);
  }
  if (feed) {
    const patient = chatPatientChip(row);
    if (patient) {
      content.querySelector(".post-heading").prepend(patient);
      content.querySelector(".post-end")?.prepend(patient.querySelector(".chat-source").cloneNode(true));
    }
  }
  // A root with stored replies opens them in place; the toggle sits beside the detail link.
  const key = card.dataset.message;
  const replyToggle = inlineThread ? chatInlineToggle(row, cs, key, content) : null;
  const link = content.querySelector(".reply-link");
  if (link) link.textContent = "詳細";
  if (replyToggle) {
    if (link) link.after(replyToggle);
    else content.append(replyToggle);
  }
  // The save toggle is a card-level command, so it folds with the other operations in compact.
  const save = chatSaveButton(row);
  const reviewed = chatReviewedButton(cs, card);
  const commands = content.querySelector(".post-commands");
  if (commands) commands.append(save, reviewed);
  else content.append(el("div", null, "post-commands", save, reviewed));
  chatFoldTiers(content, density === "compact");
  if (replyToggle && cs.openReplies.has(key)) content.append(chatInlineThread(row, cs, key).thread);
  return card;
}

// ---------- feed arrangements: time / per-patient / per-change ----------
// The tiered summary's zones already carry the grouping the arrangements need; no new
// inference runs for them. Everything arranges only what the column has loaded, and the
// views say so — grouping never claims to cover posts beyond the read window.
const CHAT_ZONE_ORDER = ["action", "conditional", "medication", "condition", "measurements", "services", "life"];
const CHAT_ZONE_NAMES = {action: "依頼", conditional: "条件付き依頼", medication: "薬", condition: "状態", measurements: "測定",
  services: "予定・出来事", life: "生活・意向", hearsay: "伝聞", others: "ご家族・ほかの方", unverified: "原文で確かめる"};
function chatZoneItems(row) {
  const out = [];
  for (const zone of row.summary_zones || []) {
    const qualifier = zone.label?.includes("（対象未確認）") ? "（対象未確認）" : "";
    const name = CHAT_ZONE_NAMES[zone.key];
    const label = name ? name + qualifier : zone.label;
    for (const item of zone.items || []) out.push({zone: zone.key, label, qualifier, text: item.text, row});
  }
  return out;
}
// ---------- quick filters ----------
// Structured reads over the loaded window, no typing needed. Every condition answers true
// (matches), false (does not) or null (what the server sent cannot decide it): the one table
// below defines all three, and the bar, the counts and the note read it. Selected conditions
// combine with OR; a post counts once however many it matches. Deleted posts are outside every
// condition; undecidable posts are counted apart by reason and can be shown on request.
// A post with no summary yet (or an older server that does not say) cannot be judged by its
// content; only a finished summary with no lines means "nothing classified".
function chatSummaryPending(row) {
  return !chatZoneItems(row).length && !(row.summary_lines || []).some(line => line?.trim()) && row.summary_state !== "done";
}
function chatRowBasis(row) {
  if (row.body_state === "deleted") return "deleted";
  if (row.body_state && row.body_state !== "full") return "unfetched";
  if (chatSummaryPending(row)) return "pending";
  return "ok";
}
// Older summaries have readable lines but no classification. Their subject
// cannot be inferred from a keyword or a missing zone.
function chatPlainSummary(row) {
  return row.body_state !== "deleted" && (!row.summary_state || row.summary_state === "done") &&
    !row.summary_zones?.some(zone => zone.items?.length) && row.summary_lines?.some(line => line?.trim());
}
const chatZoneTest = (...keys) => row => {
  if (row.summary_zones?.some(zone => keys.includes(zone.key) && zone.items?.length)) return true;
  return chatRowBasis(row) === "ok" && !chatPlainSummary(row) ? false : null;
};
const chatBool = value => typeof value === "boolean" ? value : null;
const CHAT_FILTERS = [
  // [key, label, tier, test, title]
  ["action", "依頼", "main", chatZoneTest("action", "conditional")],
  ["medication", "薬剤", "main", chatZoneTest("medication")],
  ["reply", "返信", "main", row => Boolean(row.parent_id)],
  ["condition", "症状・状態", "more", chatZoneTest("condition")],
  ["measurements", "測定", "more", chatZoneTest("measurements")],
  ["services", "予定", "more", chatZoneTest("services")],
  // A post whose body is not fetched cannot say it has no attachments.
  ["attachment", "添付", "more", row => (row.attachments || []).length > 0 ? true : chatRowBasis(row) === "unfetched" ? null : false],
  ["mention_self", "自分宛て", "more", row => chatBool(row.flags?.mention_self?.value),
    "取得に使っている MCS アカウント宛ての @メンションです。操作者ごとの宛先ではありません。"],
  ["own_station", "自事業所発", "more", row => row.sender_own_station == null ? null : Boolean(row.sender_own_station && !row.sender_self),
    "自事業所の職員の投稿です（取得に使っているアカウント本人の投稿は除きます）。"],
  ["own_station_mention", "自事業所宛て", "more", row => chatBool(row.mention_own_station), "自事業所宛ての投稿です。"],
  // The server names why a post needs review: "subject_unconfirmed" or "urgent_request" (null: none).
  ["review", "要確認", "more", row => typeof row.urgency?.review === "string" && row.urgency.review ? true
    : row.urgency || chatRowBasis(row) === "ok" ? false : null,
    "要確認の投稿です。内訳は、要約で対象の人物・時点を確かめる必要があるとされた投稿と、急ぎの確認依頼（本人の緊急状態とは別）の投稿です。"],
  ["unclassified", "未分類", "more", row => chatRowBasis(row) === "ok" ? !chatZoneItems(row).length : null,
    "要約はあるものの、どの分類にも当たらなかった投稿です。"],
  // The catch-all: what no other condition holds (未分類 aside, which it contains), so nothing
  // falls between the cracks.
  ["uncovered", "どれにも当たらない", "more", row => {
    if (chatRowBasis(row) !== "ok") return null;
    const answers = CHAT_FILTERS.filter(([key]) => !["uncovered", "unclassified"].includes(key)).map(([, , , test]) => test(row));
    // Any match: covered. Any condition it cannot decide: it cannot be said to match none.
    return answers.includes(true) ? false : answers.includes(null) ? null : true;
  },
  "ほかのどの条件にも当たらない投稿です（未分類の投稿を含みます）。"],
];
function chatFilterTest(key) {return CHAT_FILTERS.find(([name]) => name === key)?.[3] || (() => null);}
function chatFilterLabel(key) {return CHAT_FILTERS.find(([name]) => name === key)?.[1] || key;}
// The loaded window split by the selected conditions: matched (any true), undecidable (none
// true, some null), and the deleted posts no condition covers.
function chatFilterSplit(cs) {
  if (!cs.filters.size) return null;
  const tests = [...cs.filters].map(chatFilterTest);
  const matched = [], undecided = [], excluded = [];
  for (const row of cs.items) {
    if (row.body_state === "deleted") {excluded.push(row); continue;}
    const answers = tests.map(test => test(row));
    if (answers.includes(true)) matched.push(row);
    else if (answers.includes(null)) undecided.push(row);
  }
  return {matched, undecided, excluded};
}
function chatFilteredItems(cs, split = chatFilterSplit(cs)) {
  if (!split) return cs.items;
  const {matched, undecided} = split;
  if (!cs.showUndecided) return matched;
  const keep = new Set([...matched, ...undecided]);
  return cs.items.filter(row => keep.has(row));
}
function chatRememberViewPlace(cs) {
  const anchor = cs.feedView === "time" ? chatCaptureAnchor(cs) || cs.anchor : null;
  const reply = Boolean(anchor && cs.items.find(row => `${row.project_id}:${row.message_id}` === anchor.message)?.parent_id);
  cs.viewPlaces[cs.feedView] = {top: cs.postsEl?.scrollTop ?? cs.scrollTop, anchor, reply};
}
function chatRestoreViewPlace(cs) {
  const back = cs.viewPlaces[cs.feedView] || {top: 0, anchor: null};
  cs.scrollTop = back.top;
  cs.anchor = back.anchor;
  cs.restoreFailed = false;
  // Refreshing a filtered list can discard older pages. Reuse the bounded search
  // used on snapshot changes; a reply is never found by paging parent posts.
  const missing = back.anchor && !cs.items.some(row => `${row.project_id}:${row.message_id}` === back.anchor.message);
  cs.seek = missing ? {pages: 0, reply: back.reply} : null;
  renderChatPosts(cs, {switched: true});
  if (cs.seek && !cs.loading && !cs.queued) {
    if (cs.stale || cs.windowMoved) chatSeekFailed(cs);
    else chatContinueSeek(cs);
  }
}
// Filtered arrangements keep their own positions until the last condition is cleared.
function chatSetFilters(cs, keys) {
  const before = cs.filters.size;
  if (!before && keys.size) {
    chatRememberViewPlace(cs);
    cs.unfilteredPlace = cs.viewPlaces;
    cs.viewPlaces = {};
  }
  cs.filters = keys;
  if (!keys.size) cs.showUndecided = false;
  if (before && !keys.size && cs.unfilteredPlace) {
    cs.viewPlaces = cs.unfilteredPlace;
    cs.unfilteredPlace = null;
    chatRestoreViewPlace(cs);
  } else {
    // A new result starts at its count, even if the same post also appeared
    // far down the previous list. Clearing still restores the original view.
    renderChatPosts(cs, {top: keys.size > 0});
  }
}
function chatFilterButton(cs, key, label, title) {
  const button = el("button", null, "chat-filter", {type: "button"});
  button.dataset.filter = key;
  if (title) button.title = title;
  button.onclick = () => {
    const next = new Set(cs.filters);
    if (next.has(key)) next.delete(key); else next.add(key);
    chatSetFilters(cs, next);
    // In a short column the applied conditions can add a row above this button.
    if (button.hidden || button.disabled) cs.filterEls.toggle.focus();
    else button.scrollIntoView({block: "nearest", inline: "nearest"});
  };
  button.append(el("span", label), el("span", "", "chat-filter-count"));
  return button;
}
const CHAT_QUICK = [["medication", "薬剤"], ["condition", "状態"], ["measurements", "測定"], ["action", "依頼"], ["review", "要確認"]];
// Keep one set of controls and listeners when rotating a phone or resizing a desktop.
function syncChatFilterLayout(cs, mobile) {
  const els = cs.filterEls;
  const reading = mobile && document.body.classList.contains("chat-reading");
  if (!els || (els.mobile === mobile && els.reading === reading)) return;
  const enteringPhone = mobile && !els.mobile;
  els.mobile = mobile;
  els.reading = reading;
  for (const {node, next} of [...els.moves].reverse()) {
    if (node.parentNode !== els.head) els.head.insertBefore(node, next);
  }
  if (mobile) {
    for (const {node, patientAction} of els.moves) {
      if (!patientAction || reading) els.tools.append(node);
    }
  }
  if (enteringPhone || reading) els.bar.hidden = true;
  els.tools.hidden = !mobile;
  els.expand.hidden = !mobile;
  if (mobile && !cs.feed && !reading) els.head.firstElementChild.after(els.expand);
  else if (els.refresh.nextElementSibling !== els.expand) els.refresh.after(els.expand);
  els.expand.textContent = reading ? "戻す" : "広げる";
  els.expand.setAttribute("aria-label", reading ? "元の表示に戻す" : "投稿欄を広げる");
  els.refresh.hidden = !reading && !(mobile && cs.feed);
  if (cs.feed && enteringPhone) {
    const list = el("button", "一覧", "button chat-feed-list", {type: "button",
      "aria-label": "患者一覧を開く", "aria-controls": "sidebar", "aria-haspopup": "dialog"});
    list.onclick = () => shell.openList(true, list);
    els.head.insertBefore(list, els.head.firstElementChild);
  } else if (cs.feed && !mobile) els.head.querySelector(".chat-feed-list")?.remove();
  const label = mobile && !reading ? "絞込み・表示" : "絞込み";
  els.toggle.title = label;
  els.toggle.setAttribute("aria-label", label);
  if (cs.feed && mobile) els.toggle.replaceChildren(icon("filter"), el("span", label));
  else els.toggle.textContent = label;
  els.toggle.setAttribute("aria-expanded", String(!els.bar.hidden));
  syncChatFilterBar(cs);
}
// An unavailable window is not an observed zero. A failed extension keeps the loaded rows.
function chatWindowCountable(cs) {
  return cs.loaded && (cs.items.length > 0 || (!cs.error && cs.columnState !== "no_access"));
}
// The bar's state and counts follow the loaded window; a condition no loaded post can decide is
// disabled with the reason. The head shows what is applied, with a one-tap 解除.
function syncChatFilterBar(cs) {
  const els = cs.filterEls;
  if (!els) return;
  const countable = chatWindowCountable(cs);
  const live = cs.items.filter(row => row.body_state !== "deleted");
  const undecidable = [];
  for (const button of els.bar.querySelectorAll(".chat-filter")) {
    const key = button.dataset.filter;
    if (!key) continue;  // その他 only opens the second row
    if (key === "all") {
      const on = !cs.filters.size;
      button.setAttribute("aria-pressed", String(on));
      button.classList.toggle("active", on);
      continue;
    }
    const test = chatFilterTest(key);
    const answers = live.map(test);
    const count = answers.filter(answer => answer === true).length;
    const decidable = !live.length || answers.some(answer => answer !== null);
    const on = cs.filters.has(key);
    button.setAttribute("aria-pressed", String(on));
    button.classList.toggle("active", on);
    const figure = !countable ? "" : decidable ? String(count) : "—";
    button.querySelector(".chat-filter-count").textContent = figure;
    const label = chatFilterLabel(key);
    button.setAttribute("aria-label", !countable ? label : decidable
      ? `${label}　読込み済みの投稿${count}件` : `${label}　判定できる情報がありません`);
    const shortcut = els.shortcuts.get(key);
    if (shortcut) {
      shortcut.hidden = !cs.loaded || !count && !on;
      shortcut.setAttribute("aria-pressed", String(on));
      shortcut.classList.toggle("active", on);
      shortcut.title = CHAT_FILTERS.find(([name]) => name === key)?.[4] || chatFilterLabel(key);
      shortcut.querySelector(".chat-filter-count").textContent = figure;
      shortcut.setAttribute("aria-label", button.getAttribute("aria-label"));
    }
    button.disabled = !decidable && !on;
    const title = CHAT_FILTERS.find(([name]) => name === key)?.[4] || "";
    button.title = decidable ? title : "読込み済みの投稿には、この条件を判定できる情報がありません。";
    if (!decidable) undecidable.push(chatFilterLabel(key));
  }
  els.quick.hidden = els.mobile || !els.bar.hidden || ![...els.shortcuts.values()].some(button => !button.hidden);
  const quickOnly = !els.quick.hidden && [...cs.filters].every(key => els.shortcuts.has(key));
  const host = quickOnly ? els.quick : els.head;
  if (els.active.parentNode !== host) host.append(els.active);
  els.reasons.hidden = !undecidable.length;
  els.reasons.textContent = undecidable.length
    ? `判定できない条件: ${undecidable.join("・")}（読込み済みの投稿には、判定に必要な情報がありません）` : "";
  els.more.setAttribute("aria-expanded", String(cs.filtersMore));
  els.moreRow.hidden = !cs.filtersMore;
  els.active.hidden = !cs.filters.size;
  if (cs.filters.size) {
    els.activeText.textContent = `絞込み: ${[...cs.filters].map(chatFilterLabel).join("・")}`;
  }
}

// A row's patient unit: the server's unit_id and unit_kind when it names them (#1068), so the grouping
// does not depend on what the patient list has loaded or is searching. A row of unknown kind is never
// called shared: it is a person only when the list knows its room as one. An older server's rows keep
// the list's channel; rooms it cannot resolve stay their own group, never merged into a patient they
// might not belong to.
function chatRowUnit(row) {
  if (Object.hasOwn(row, "unit_id") && Number.isSafeInteger(row.unit_id) && row.unit_id > 0) {
    const patient = chatPatientRow(row.unit_id) || chatPatientRow(row.project_id);
    const kind = row.unit_kind === "shared" ? "shared" : row.unit_kind === "patient" ? "person"
      : patient && !patient.is_group ? "person" : "unresolved";
    return {key: row.unit_id, patient, kind};
  }
  const patient = chatPatientRow(row.project_id);
  const ids = patient ? channelIds(patient) : [];
  return {key: ids.length ? ids[0] : row.project_id, patient, kind: !patient ? "unresolved" : patient.is_group ? "shared" : "person"};
}
function chatPatientGroups(items) {
  // Group by the patient, not the room: the two rooms of one chart are one person, and a
  // facility's shared room is its own group.
  const groups = new Map();
  for (const row of items) {
    const {key, patient, kind} = chatRowUnit(row);
    if (!groups.has(key)) {
      groups.set(key, {project: key, name: patient ? patientTitle(patient) : row.patient_name, rows: [], replies: 0, latest: null,
        kind, patient});
    }
    const group = groups.get(key);
    group.rows.push(row);
    if (row.parent_id) group.replies += 1;
    if (row.posted_at_ts != null) group.latest = Math.max(group.latest ?? row.posted_at_ts, row.posted_at_ts);
    if (!group.name && row.patient_name) group.name = row.patient_name;
  }
  const latest = group => group.latest ?? -Infinity;
  return [...groups.values()].sort((a, b) => latest(b) - latest(a));
}
// The per-patient brief: zone items in reading order. The same sentence from several posts is
// one line that keeps every post it came from (time, sender, room), newest first; posts whose
// summary cannot be confirmed and posts marked urgent or for review are counted.
const CHAT_BRIEF_ZONES = [...CHAT_ZONE_ORDER, "unverified"];
const CHAT_BRIEF_SHOWN = 3;
function chatGroupBrief(group) {
  const lines = new Map();
  const rows = [...group.rows].sort((a, b) => (b.posted_at_ts ?? -1) - (a.posted_at_ts ?? -1));
  for (const key of CHAT_BRIEF_ZONES) {
    for (const row of rows) {
      for (const item of chatZoneItems(row)) {
        if (item.zone !== key) continue;
        const id = `${key}\n${item.qualifier}\n${item.text}`;
        if (!lines.has(id)) lines.set(id, {...item, refs: []});
        lines.get(id).refs.push(row);
      }
    }
  }
  const unsummarized = group.rows.filter(row => row.body_state !== "deleted" &&
    !postHasSummary(row) && !postAwaitingSummary(row)).length;
  const warnings = group.rows.filter(row => row.urgency?.label || row.urgency?.review).length;
  return {bullets: [...lines.values()], unsummarized, warnings};
}
// The same sentence reported again: every report stays reachable on its own.
function chatRepeatRefs(rows, label) {
  const again = el("div", null, "chat-group-refs", {role: "group", "aria-label": "同じ内容のほかの報告"});
  again.append(el("span", `同じ内容の報告 ほか${rows.length}件:`, "chat-group-refs-label"));
  for (const row of rows) {
    const ref = el("button", label(row), "text-button chat-group-ref", {type: "button"});
    ref.dataset.room = String(row.project_id);
    ref.onclick = () => openDetail(row, {opener: ref});
    again.append(ref);
  }
  return again;
}
function chatBriefRefLabel(row, rooms) {
  return [postTime(row.posted_at_ts), row.sender_name, rooms > 1 ? `MCS ID ${row.project_id}` : null].filter(Boolean).join(" · ");
}
// The patient's secondary identifiers under a group's name, so same-named people read apart: the
// list's MCS ids and place when it knows the patient, else the rooms the loaded rows came from.
function chatGroupSub(group) {
  if (group.patient) return chatSubIds(group.patient);
  const rooms = [...new Set([group.project, ...group.rows.map(row => row.project_id)])];
  return `MCS ID ${rooms.join(" / ")}`;
}
// What the grouping summed and how to read further (#1068): the loaded window, the conditions
// applied with what they left, and the continuations, parents and replies apart.
function chatPatientRangeNote(cs, split) {
  const count = rows => {
    const roots = rows.filter(row => !row.parent_id).length;
    return `投稿${roots}件・返信${rows.length - roots}件`;
  };
  const labels = [...cs.filters].map(chatFilterLabel).join("・");
  // The matches and, when 「判定できない投稿も表示」 shows them too, the undecidable posts, counted apart.
  const undecided = split && cs.showUndecided && split.undecided.length ? `と、判定できない${count(split.undecided)}` : "";
  const parts = [`読込み済みの範囲（${count(cs.items)}）` +
    (split ? `のうち、絞込み「${labels}」に当たる${count(split.matched)}${undecided}` : "") + "を患者ごとにまとめています。"];
  const limitReached = Boolean((cs.cursor || cs.repliesCursor) && cs.items.length >= CHAT_POST_LIMIT);
  if (limitReached) parts.push(`読込みは${CHAT_POST_LIMIT}件までのため、これより過去は検索で確認してください。`);
  else if (cs.cursor && cs.repliesCursor) parts.push("過去の投稿と以前の返信の続きは投稿順の表示で読み込めます（「さらに過去の投稿を表示」「以前の返信を表示」）。");
  else if (cs.cursor) parts.push("過去の投稿の続きは投稿順の表示で読み込めます（「さらに過去の投稿を表示」）。");
  else if (cs.repliesCursor) parts.push("以前の返信の続きは投稿順の表示で読み込めます（「以前の返信を表示」）。");
  else if (cs.repliesTruncated && !cs.repliesContinuation) parts.push("古い返信は読込み済みの範囲に入っていないことがあります。");
  return parts.join("");
}
function chatPlainSummaries(rows) {
  const plain = rows.filter(chatPlainSummary);
  if (!plain.length) return null;
  const box = el("details", null, "chat-plain-summaries", el("summary", `分類なしの要約 ${plain.length}件`));
  for (const row of plain) {
    const source = [row.patient_name || `MCS ID ${row.project_id}`, postTime(row.posted_at_ts)].join("　");
    const jump = el("button", null, "chat-group-jump", {type: "button", title: "根拠の投稿を開く"});
    jump.append(el("span", source, "chat-group-zone"), el("span", row.summary_lines.join("\n")));
    jump.onclick = () => openDetail(row, {opener: jump});
    box.append(jump);
  }
  return box;
}
function chatPendingSource(row) {
  // A post whose summary is still in preparation shows as itself: source, time and the
  // opening of its text, never as a classified line. Opens the original directly.
  const jump = el("button", null, "chat-group-jump chat-pending-source", {type: "button", title: "原文を開く"});
  jump.dataset.room = String(row.project_id);
  jump.append(el("span", row.patient_name || `MCS ID ${row.project_id}`, "chat-group-zone"),
    el("time", postTime(row.posted_at_ts), "timestamp"), postPreview(row));
  jump.onclick = () => openDetail(row, {opener: jump, expandOriginal: true});
  return jump;
}
function renderChatPatientView(cs, fragment, items, split) {
  // While news waits in the pill, the patients keep the order the reader last accepted: a
  // refresh never moves a card under the reader's eyes. Accepting (the pill, or the top) re-sorts.
  let groups = chatPatientGroups(items);
  const held = Boolean(cs.groupOrder && chatDiffCount(cs));
  if (held) {
    const at = new Map(cs.groupOrder.map((key, index) => [key, index]));
    groups = groups.map((group, index) => ({group, index}))
      .sort((a, b) => (at.get(a.group.project) ?? 1e9 + a.index) - (at.get(b.group.project) ?? 1e9 + b.index))
      .map(entry => entry.group);
  } else cs.groupOrder = groups.map(group => group.project);
  const scope = el("div", null, "chat-group-scope");
  const reading = el("details", null, "chat-group-range",
    el("summary", `読込み済み ${cs.items.length}件　表示 ${items.length}件`), el("p", chatPatientRangeNote(cs, split)));
  scope.append(reading);
  if (held) scope.append(el("span", "並びは更新前のままです。上の帯で並べ直せます。"));
  fragment.append(scope);
  for (const group of groups) {
    const card = el("section", null, "chat-group");
    const head = el("div", null, "chat-group-head");
    const name = el("h3", group.name || `MCS ID ${group.project}`);
    head.append(name, el("span", chatGroupSub(group), "chat-group-sub"));
    if (group.kind === "shared") head.append(el("span", "施設の共有部屋", "chat-group-kind"));
    if (group.kind === "unresolved") head.append(el("span", "患者を確認できない部屋", "chat-group-kind"));
    const {bullets, unsummarized, warnings} = chatGroupBrief(group);
    const meta = el("div", null, "chat-group-meta");
    const counts = `投稿${group.rows.length - group.replies}` + (group.replies ? `・返信${group.replies}` : "");
    meta.append(el("span", `最終 ${postTime(group.latest)}`), el("span", counts));
    if (warnings) meta.append(el("span", `緊急・要確認 ${warnings}件`, "chat-group-warn"));
    head.append(meta);
    card.append(head);
    if (!cs.expandedGroups.has("g" + group.project)) {
      for (const row of group.rows) if (postAwaitingSummary(row)) card.append(chatPendingSource(row));
    }
    if (bullets.length) {
      const briefKey = "b" + group.project;
      const all = cs.expandedGroups.has(briefKey);
      const shown = all ? bullets : bullets.slice(0, CHAT_BRIEF_SHOWN);
      const rooms = new Set(group.rows.map(row => row.project_id)).size;
      const list = el("ul", null, "chat-group-brief");
      for (const item of shown) {
        const line = el("li", null, "chat-group-line");
        const [newest, ...older] = item.refs;
        const jump = el("button", null, "chat-group-jump", {type: "button"});
        jump.append(el("span", item.label, "chat-group-zone"), item.text,
          el("small", chatBriefRefLabel(newest, rooms), "chat-group-ref-meta"));
        jump.title = "根拠の投稿を開く";
        jump.dataset.room = String(newest.project_id);
        jump.onclick = () => openDetail(newest, {opener: jump});
        line.append(jump);
        if (older.length) line.append(chatRepeatRefs(older, row => chatBriefRefLabel(row, rooms)));
        list.append(line);
      }
      card.append(list);
      if (bullets.length > CHAT_BRIEF_SHOWN) {
        // The rest stays one key press away, and what it holds is never silent.
        const hidden = bullets.slice(CHAT_BRIEF_SHOWN);
        const requests = hidden.filter(item => item.zone === "action").length;
        const conditional = hidden.filter(item => item.zone === "conditional").length;
        const checks = hidden.filter(item => item.zone === "unverified").length;
        const extra = [requests && `依頼 ${requests}件`, conditional && `条件付き依頼 ${conditional}件`,
          checks && `原文で確かめる ${checks}件`].filter(Boolean).join("・");
        const toggle = el("button", all ? "要点をたたむ" : `ほか${hidden.length}件の要点を表示` + (extra ? `（${extra}）` : ""),
          "text-button chat-group-more", {type: "button"});
        toggle.dataset.focusKey = "brief:" + group.project;
        toggle.setAttribute("aria-expanded", String(all));
        toggle.onclick = () => {
          if (all) cs.expandedGroups.delete(briefKey); else cs.expandedGroups.add(briefKey);
          renderChatPosts(cs);
        };
        card.append(toggle);
      }
    }
    const plain = chatPlainSummaries(group.rows);
    if (plain) card.append(plain);
    if (unsummarized) card.append(el("p", `うち${unsummarized}件は要約を確認できません。原文で確認してください。`, "state-note"));
    const actions = el("div", null, "chat-group-actions");
    const expand = el("button", null, "text-button", {type: "button"});
    const openKey = "g" + group.project;
    expand.dataset.focusKey = "related:" + group.project;
    const expanded = cs.expandedGroups.has(openKey);
    const syncExpand = () => {
      expand.textContent = `${cs.expandedGroups.has(openKey) ? "関連投稿を閉じる" : `関連投稿${group.rows.length}件`}`;
      expand.setAttribute("aria-expanded", String(cs.expandedGroups.has(openKey)));
    };
    syncExpand();
    expand.onclick = () => {
      if (cs.expandedGroups.has(openKey)) cs.expandedGroups.delete(openKey);
      else cs.expandedGroups.add(openKey);
      renderChatPosts(cs);
    };
    const open = el("button", "患者チャットを開く", "text-button", {type: "button"});
    open.onclick = () => openOrFocusChatColumn(group.project, {name: group.name});
    actions.append(expand, open);
    card.append(actions);
    if (expanded) {
      const postsBox = el("div", null, "chat-group-posts");
      for (const row of group.rows) postsBox.append(chatPost(row, cs, {feed: false}));
      card.append(postsBox);
    }
    fragment.append(card);
  }
}

function renderChatChangeView(cs, fragment, items) {
  const byZone = new Map(), unclassified = [];
  for (const row of items) {
    if (postAwaitingSummary(row)) {fragment.append(chatPendingSource(row)); continue;}
    const items = chatZoneItems(row);
    if (!items.length) {unclassified.push(row); continue;}
    for (const item of items) {
      if (!byZone.has(item.zone)) byZone.set(item.zone, []);
      byZone.get(item.zone).push(item);
    }
  }
  const keys = [...CHAT_ZONE_ORDER, "hearsay", "others", "unverified"].filter(key => byZone.has(key));
  for (const key of keys) {
    const items = byZone.get(key);
    const section = el("section", null, "chat-change-zone");
    section.append(el("h3", CHAT_ZONE_NAMES[key] || key));
    const list = el("ul", null, "chat-change-list");
    const openKey = "z" + key;
    const cap = cs.expandedGroups.has(openKey) ? Infinity : 20;
    // One line per sentence in a room, led by its first (newest) report; the same sentence
    // reported again in that room stays reachable from the line.
    const lines = new Map();
    for (const item of items) {
      const dedupeKey = `${item.row.project_id}:${item.qualifier}:${item.text}`;
      if (!lines.has(dedupeKey)) lines.set(dedupeKey, {item, rows: []});
      const rows = lines.get(dedupeKey).rows;
      if (!rows.includes(item.row)) rows.push(item.row);
    }
    let shown = 0;
    for (const {item, rows} of lines.values()) {
      if (shown >= cap) break;
      shown += 1;
      const line = el("li", null, "chat-group-line");
      const jump = el("button", null, "chat-group-jump", {type: "button"});
      jump.append(el("span", item.row.patient_name || `MCS ID ${item.row.project_id}`, "chat-group-zone"),
        item.qualifier + item.text,
        el("time", postTime(item.row.posted_at_ts), "timestamp"));
      jump.title = "根拠の投稿を開く";
      jump.dataset.room = String(item.row.project_id);
      jump.onclick = () => openDetail(item.row, {opener: jump});
      line.append(jump);
      const older = rows.slice(1);
      if (older.length) line.append(chatRepeatRefs(older, row => [postTime(row.posted_at_ts), row.sender_name].filter(Boolean).join(" · ")));
      list.append(line);
    }
    section.append(list);
    const distinct = lines.size;
    if (distinct > 20) {
      // The 21st and later lines are one key press away.
      const open = cs.expandedGroups.has(openKey);
      const toggle = el("button", open ? "20件までに戻す" : `ほか${distinct - shown}件を表示`, "text-button chat-change-more", {type: "button"});
      toggle.dataset.focusKey = "zone:" + key;
      toggle.setAttribute("aria-expanded", String(open));
      toggle.onclick = () => {
        if (open) cs.expandedGroups.delete(openKey); else cs.expandedGroups.add(openKey);
        renderChatPosts(cs);
      };
      section.append(toggle);
    }
    fragment.append(section);
  }
  const plain = chatPlainSummaries(unclassified);
  if (plain) fragment.append(plain);
  const missing = unclassified.filter(row => !chatPlainSummary(row));
  if (missing.length) {
    // Why each post has no line here, by reason: none of them is assumed to say nothing.
    const reasons = {ok: 0, pending: 0, unfetched: 0, deleted: 0};
    for (const row of missing) reasons[chatRowBasis(row)] += 1;
    const parts = [reasons.ok && `未分類 ${reasons.ok}件`, reasons.pending && `解析待ち ${reasons.pending}件`,
      reasons.unfetched && `本文未取得 ${reasons.unfetched}件`, reasons.deleted && `削除 ${reasons.deleted}件`].filter(Boolean).join("・");
    const note = el("p", `分類の行がない投稿 ${missing.length}件（${parts}）。投稿順の表示に原文があります。`, "state-note chat-change-unclassified");
    fragment.append(note);
  }
}

// The sender is matched by the server's opaque sender key. An older server without the key
// falls back to the display name; a missing key or name never matches anything.
function chatSameSender(a, b) {
  if ("sender_key" in a || "sender_key" in b) return a.sender_key != null && a.sender_key === b.sender_key;
  return Boolean(a.sender_name) && a.sender_name === b.sender_name;
}
// Rebuild a column's posts from its cached items. Cheaper than it looks: pages arrive in
// chunks of 50 and renders only happen on data change, never on scroll. Every rebuild keeps
// the reader on the same post: rows can arrive above it (new posts, older replies merged by
// their time), so the pixel offset alone would point at unrelated content.
// A reader at the top (a first-page read while within 80px of it) is shown the newest posts:
// the column goes to 0 instead of following the post that was first before the news arrived.
// A page of older replies can interleave with previously shown posts. Their order
// relative to one another never changes, so insert only new siblings around them.
function extendChatTimeline(posts, nodes) {
  const kept = new Set(nodes);
  for (const child of [...posts.children]) if (!kept.has(child)) child.remove();
  let next = posts.firstElementChild;
  for (const node of nodes) {
    if (next === node) next = next.nextElementSibling;
    else if (next) next.before(node);
    else posts.append(node);
  }
}
// A folded feed, like a hidden patient column, has no scroll box to measure.
function chatPostsHidden(cs) {
  return Boolean(cs.el?.classList.contains("chat-col-hidden") || cs.el?.classList.contains("chat-col-collapsed"));
}
function renderChatPosts(cs, {switched = false, top = false, extend = false} = {}) {
  const posts = cs.postsEl;
  if (!posts) return;
  cs.pendingAlign = null;
  // While a search for the remembered post is pending, that post wins over whatever card
  // happens to be at the top; a remount (no cards yet) falls back to the remembered anchor;
  // switching arrangements restores the place that arrangement had.
  // A hidden column (a phone's other columns, the others of a maximized one) has no layout: its scroll box
  // reads 0 and takes no position, so its place is kept as it was and put back when it shows (chatShowPlace).
  const hidden = chatPostsHidden(cs);
  const live = cs.seek || switched || hidden ? null : chatCaptureAnchor(cs);
  const anchor = live || cs.anchor;
  // A toggle inside the posts re-renders them: focus returns to the same control afterwards.
  const active = document.activeElement;
  const focusKey = active && posts.contains?.(active) ? active.dataset?.focusKey : null;
  const inline = focusKey ? active.closest?.(".chat-inline-thread") : null;
  const threadKey = inline?.closest(".post")?.dataset.message;
  const height = inline?.getBoundingClientRect?.().height;
  // Only continuations of this exact read may reuse nodes. A refresh, scope or
  // density change builds a fresh card including its current action permissions.
  const incremental = extend && (!cs.feed || cs.feedView === "time");
  const fragment = incremental ? [] : document.createDocumentFragment();
  // Grouping, counts and posts reflect a single pass over this window.
  const split = chatFilterSplit(cs), items = chatFilteredItems(cs, split);
  if (cs.feed && cs.feedView === "patient") renderChatPatientView(cs, fragment, items, split);
  else if (cs.feed && cs.feedView === "change") renderChatChangeView(cs, fragment, items);
  else {
    const previousCards = new Map();
    if (incremental) {
      for (const card of posts.children) if (card.chatRow) previousCards.set(card.chatRow, card);
    }
    const append = node => incremental ? fragment.push(node) : fragment.append(node);
    let lastDay, previous = null;
    for (const row of items) {
      const day = Number.isFinite(row.posted_at_ts) ? jstDayStart(row.posted_at_ts) : null;
      if (day !== lastDay) {
        append(relativeDayHeading(row.posted_at_ts, postDay, "date-divider"));
        lastDay = day; previous = null;
      }
      // Consecutive posts by the same sender in the same room and thread read as one train
      // of thought: tighter spacing, never merged identity; each keeps its own time.
      // Patients, threads and days always break the run.
      const cont = Boolean(previous && chatSameSender(row, previous) && row.project_id === previous.project_id &&
        (row.parent_id ?? null) === (previous.parent_id ?? null));
      let card = previousCards.get(row);
      if (!card || card.chatContinuation !== cont) {
        card = chatPost(row, cs, {feed: cs.feed, cont});
        card.chatRow = row;
        card.chatContinuation = cont;
      }
      append(card);
      previous = row;
    }
  }
  const status = el("p", null, "empty", {role: "status"});
  const more = el("button", "さらに過去の投稿を表示", "button chat-more", {type: "button"});
  more.hidden = true;
  // The reply page arrives separately. Keep its space so the browser won't clamp
  // a reader at the end of a long thread back to the first post while it loads.
  const replacement = threadKey && cs.inlineThreads.get(threadKey);
  if (incremental) extendChatTimeline(posts, [...fragment, status, more]);
  else posts.replaceChildren(fragment, status, more);
  const next = replacement?.thread;
  if (next && next !== inline && height && posts.contains(next)) next.style.minHeight = height + "px";
  syncChatColumnTail(cs, split);
  syncChatFilterBar(cs);
  syncChatNewPill(cs);
  if (top) {cs.scrollTop = 0; cs.anchor = null; cs.seek = null;}
  if (!hidden) {
    posts.scrollTop = cs.scrollTop;
    cs.lastSetTop = posts.scrollTop;
    if (!top && chatRestoreAnchor(cs, anchor)) {
      cs.anchor = anchor;
      cs.seek = null;
    }
  }
  if (hidden || !focusKey) return;
  const selector = `[data-focus-key="${focusKey}"]`;
  if (inline && (!next || !posts.contains(next))) return;
  if (!next || next === inline) {
    const restored = active === next ? next : (next || posts).querySelector(selector);
    restored?.focus({preventScroll: true});
    return;
  }
  next.focus({preventScroll: true});
  const position = posts.scrollTop;
  replacement.loaded.then(() => {
    const stayed = document.activeElement === next && posts.scrollTop === position;
    next.style.minHeight = "";
    if (stayed && next.isConnected) next.querySelector(selector)?.focus({preventScroll: true});
  });
}
// A column whose every room is closed to the collection (column_state "no_access", D-05) stays open and
// says why in the patient list's own words. The reason is the collecting MCS account's, never the reader's.
function chatNoAccessText(cs) {
  const row = chatPatientRow(cs.project);
  const state = row && row.fetch_state !== "complete" ? fetchStateLabel(row.fetch_state) : null;
  const reason = row?.fetch_reason_label;
  const label = state && reason && reason !== state ? `${state}（${reason}）` : state || reason || null;
  return "この部屋は、収集に使う MCS アカウントで取得できない状態のため、投稿を表示できません" +
    (label ? `（患者一覧の表示: ${label}）。` : "。");
}
// The list may already be on the new snapshot. Keep the old-window warning and the first-page
// retry above the scroll area until this column catches up, including on remount.
function chatPreviousWindow(cs) {
  let notice = cs.el.querySelector(".chat-previous");
  if (!cs.items.length || cs.generation == null || cs.generation === state.generation) {
    notice?.remove();
    return null;
  }
  if (!notice) {
    notice = el("div", null, "chat-previous");
    cs.postsEl.before(notice);
  }
  if (!notice.firstElementChild && (!cs.error || cs.errorKind !== "first")) {
    notice.append(el("p", "前回取得した投稿を表示しています。最新の投稿は未確認です。", "state-note", {role: "status"}));
  }
  return notice;
}
// Status line, the paging button and the new-posts pill reflect the column state.
function syncChatColumnTail(cs, split = chatFilterSplit(cs)) {
  cs.headEls?.review?.sync();
  const posts = cs.postsEl;
  if (!posts) return;
  const previous = chatPreviousWindow(cs);
  const status = posts.querySelector(".empty");
  const more = posts.querySelector(".chat-more");
  const empty = cs.loaded && !cs.items.length && !cs.error;
  status.classList.toggle("is-loading", !cs.loaded && Boolean(cs.loading || cs.queued));
  if (!cs.loaded && (cs.loading || cs.queued)) {
    status.hidden = false;
    status.textContent = "投稿を読込中…";
  } else if (empty) {
    status.hidden = false;
    status.textContent = cs.feed
      ? "表示できる投稿はまだありません。収集が進むとここに並びます。"
      : cs.columnState === "no_access" ? chatNoAccessText(cs) : "この患者の保存済みの投稿はありません。";
  } else if (cs.loaded && split && !split.matched.length && (!cs.showUndecided || !split.undecided.length) && !cs.error) {
    status.hidden = false;
    status.textContent = "この範囲で一致なし（読込み済みの投稿に、選んだ条件に当たるものはありません）。";
  } else if (!cs.error) {
    status.hidden = true;
  }
  // One read per column at a time: while one runs, both paging buttons wait and say so.
  const busy = Boolean(cs.loaded && (cs.loading || cs.queued));
  // The window limit counts replies too: neither continuation is offered once it is reached.
  const limitReached = Boolean((cs.cursor || cs.repliesCursor) && cs.items.length >= CHAT_POST_LIMIT);
  more.hidden = !cs.cursor || limitReached;
  more.disabled = busy;
  more.textContent = busy && cs.readKind === "page" ? "読込中…" : "さらに過去の投稿を表示";
  more.onclick = () => {if (cs.cursor) {cs.focusAdded = {kind: "page", from: document.activeElement, top: posts.scrollTop}; chatReadColumn(cs, {page: true});}};
  let limitNote = posts.querySelector(".chat-post-limit");
  if (limitReached) {
    if (!limitNote) {
      const again = el("button", "最新の投稿から更新する", "text-button chat-post-limit-reset", {type: "button"});
      again.dataset.focusKey = "post-limit-reset";
      again.onclick = () => {
        if (document.activeElement === again) chatFocusHead(cs);
        chatResetWindow(cs);
        cs.scrollTop = 0; cs.anchor = null; cs.seek = null; cs.restoreFailed = false;
        renderChatPosts(cs);
        chatReadColumn(cs, {restart: true});
      };
      limitNote = el("p", null, "chat-post-limit", {role: "status"},
        `表示を軽く保つため、読込みは${CHAT_POST_LIMIT}件までです（返信も含めて数えます）。これより過去は検索で確認してください。`, again);
      more.after(limitNote);
    }
    limitNote.querySelector(".chat-post-limit-reset").disabled = busy;
  } else limitNote?.remove();
  const tally = cs.filterEls?.tally;
  const countable = chatWindowCountable(cs);
  if (tally) {
    let count = "";
    if (countable) {
      count = split ? `${cs.filters.size > 1 ? "いずれかに" : ""}一致 ${split.matched.length}件` : `読込み済み ${cs.items.length}件`;
      if (split?.undecided.length) count += `\n判定できず ${split.undecided.length}件${cs.showUndecided ? "も表示" : ""}`;
    }
    if (tally.textContent !== count) tally.textContent = count;
  }
  let filterNote = posts.querySelector(".chat-filter-note");
  if (split && countable) {
    if (!filterNote) {
      filterNote = el("div", null, "chat-filter-note", {role: "status"});
      posts.prepend(filterNote);
    }
    const {matched, undecided, excluded} = split;
    const labels = [...cs.filters].map(chatFilterLabel).join("・");
    const lines = [el("p", `「${labels}」${cs.filters.size > 1 ? "のいずれか" : ""}に当たる投稿${matched.length}件を、読込み済みの範囲から表示しています。`)];
    if (undecided.length) {
      // What could not be decided, by reason, and the way to read them.
      const reasons = {pending: 0, unfetched: 0, ok: 0};
      for (const row of undecided) reasons[chatRowBasis(row)] = (reasons[chatRowBasis(row)] || 0) + 1;
      const parts = [reasons.pending && `解析待ち ${reasons.pending}件`, reasons.unfetched && `本文未取得 ${reasons.unfetched}件`,
        reasons.ok && `判定に必要な情報なし ${reasons.ok}件`].filter(Boolean).join("・");
      const show = el("button", cs.showUndecided ? "判定できない投稿を隠す" : "判定できない投稿も表示", "text-button chat-filter-undecided", {type: "button"});
      show.setAttribute("aria-pressed", String(cs.showUndecided));
      show.dataset.focusKey = "undecided";
      show.onclick = () => {cs.showUndecided = !cs.showUndecided; renderChatPosts(cs);};
      lines.push(el("p", null, null, `判定できない投稿 ${undecided.length}件（${parts}）。`, show));
    }
    if (excluded.length) lines.push(el("p", `削除された投稿${excluded.length}件は絞込みの対象外です。`));
    filterNote.replaceChildren(...lines);
  } else filterNote?.remove();
  // A next page asked on a snapshot generation the screen has not adopted yet: the loaded posts
  // stay, and 「更新」 reads the column again (and looks for the reader's post).
  let movedNote = posts.querySelector(".chat-window-moved");
  if (cs.windowMoved && !cs.error) {
    if (!movedNote) {
      movedNote = el("p", "表示中の内容が更新されたため、これより前を読み込めませんでした。「更新」を押してください。",
        "chat-window-moved state-note", {role: "status"});
      more.before(movedNote);
    }
  } else movedNote?.remove();
  // A failed read says so through every redraw (density, filters, a remount), with its retry.
  if (cs.error) {
    const kind = cs.errorKind, target = kind === "first" && previous ? previous : status;
    status.hidden = target !== status;
    if (target.readError !== cs.error) {
      target.readError = cs.error;
      const label = target === previous ? "更新に失敗しました。前回取得した投稿です。" :
        kind === "replies" ? "以前の返信を取得できませんでした。" : kind === "page" ? "過去の投稿を取得できませんでした。" : "投稿を取得できませんでした。";
      target.replaceChildren(readProblem(label, cs.error, () => {
        if (!target.isConnected) return;
        if (cs.error?.code === "cursor_scope_or_generation_changed") return refreshChatDeck();
        chatReadColumn(cs, {page: kind === "page", replies: kind === "replies"});
      }));
    }
    if (target === previous) target.querySelector("button").disabled = busy;
  }
  let restoreNote = posts.querySelector(".chat-restore-note");
  if (cs.restoreFailed) {
    if (!restoreNote) {
      restoreNote = el("p", "元の位置を復元できません。最新の投稿から表示しています。", "chat-restore-note", {role: "status"});
      posts.prepend(restoreNote);
    }
  } else restoreNote?.remove();
  let notice = posts.querySelector(".chat-deck-notice");
  if (cs.feed && chatWorkspace.notice) {
    if (!notice) {
      notice = el("p", null, "chat-deck-notice", {role: "status"});
      posts.prepend(notice);
    }
    notice.textContent = chatWorkspace.notice;
  } else notice?.remove();
  // Replies beyond the first window: a server with the continuation offers 「以前の返信を
  // 表示」 (queued like any read); an older server only says some may be missing.
  let repliesMore = posts.querySelector(".chat-replies-more");
  if (!repliesMore) {
    repliesMore = el("button", "以前の返信を表示", "button chat-replies-more", {type: "button"});
    more.before(repliesMore);
  }
  repliesMore.hidden = !cs.repliesCursor || limitReached;
  repliesMore.disabled = busy;
  repliesMore.textContent = busy && cs.readKind === "replies" ? "読込中…" : "以前の返信を表示";
  repliesMore.onclick = () => {if (cs.repliesCursor) {cs.focusAdded = {kind: "replies", from: document.activeElement, top: posts.scrollTop}; chatReadColumn(cs, {replies: true});}};
  let note = posts.querySelector(".chat-replies-note");
  const continued = Boolean(cs.repliesCursor && !limitReached);
  const truncated = !continued && cs.repliesTruncated && !cs.repliesContinuation;
  const noteText = continued ? "返信は新しいものから表示しています。以前の返信は、読み込むと投稿の日時の位置に加わります。"
    : truncated ? "古い返信はここに並びきらないことがあります。患者の画面ではすべての返信を確認できます。" : null;
  if (noteText) {
    if (!note) {
      note = el("p", null, "chat-replies-note");
      repliesMore.before(note);
    }
    note.replaceChildren(noteText);
    // An older server cannot continue the replies here: the note leads to the patient screen, from the
    // feed too (its list), not only from a patient column's own link (#1065).
    if (truncated) {
      const open = el("button", cs.feed ? "患者一覧を開く" : "この患者の画面を開く", "text-button chat-replies-patient", {type: "button"});
      open.onclick = () => setScreen("patients", cs.feed ? {view: "mcs"} : {view: "mcs", project: cs.project});
      note.append(" ", open);
    }
  } else note?.remove();
}

// The reading position as a message anchor: the first card visible in the column's scroll
// port plus its pixel distance from the port's top. Layout-less environments (tests) simply
// capture nothing and keep the plain pixel fallback inside renderChatPosts.
function chatCaptureAnchor(cs) {
  const posts = cs.postsEl;
  if (!posts || typeof posts.getBoundingClientRect !== "function") return null;
  const viewTop = posts.getBoundingClientRect().top;
  for (const card of posts.querySelectorAll(".post")) {
    if (!card.dataset?.message) continue;
    const rect = card.getBoundingClientRect();
    if (rect.bottom > viewTop + 1) return {message: card.dataset.message, delta: rect.top - viewTop};
  }
  return null;
}
function chatRestoreAnchor(cs, anchor) {
  const posts = cs.postsEl;
  if (!posts || !anchor || typeof posts.getBoundingClientRect !== "function") return;
  for (const card of posts.querySelectorAll(".post")) {
    if (card.dataset?.message !== anchor.message) continue;
    const align = () => {
      const now = card.getBoundingClientRect().top - posts.getBoundingClientRect().top;
      posts.scrollTop += now - anchor.delta;
      cs.scrollTop = cs.lastSetTop = posts.scrollTop;
    };
    align();
    // Newly mounted cards use intrinsic placeholder heights until the first
    // paint. Correct the remaining shift once, only for a stationary reader.
    if (globalThis.requestAnimationFrame) {
      const top = posts.scrollTop;
      cs.pendingAlign = align;
      requestAnimationFrame(() => requestAnimationFrame(() => {
        if (cs.pendingAlign !== align) return;
        cs.pendingAlign = null;
        if (cs.postsEl !== posts || !posts.isConnected || !posts.contains(card) ||
            chatPostsHidden(cs) || posts.scrollTop !== top) return;
        align();
      }));
    }
    return true;
  }
  return false;
}
// A column shown again (a phone switching back, a maximized column restored) lost its scroll position while
// hidden: the kept place is put back, once.
function chatShowPlace(cs) {
  const posts = cs.postsEl;
  if (!posts || !cs.loaded || chatPostsHidden(cs)) return;
  posts.scrollTop = cs.scrollTop;
  cs.lastSetTop = posts.scrollTop;
  if (chatRestoreAnchor(cs, cs.anchor)) cs.seek = null;
}
// After a new generation the window restarts from its first page; the remembered post is
// searched for over at most three more pages. The search stops when the reader scrolls or
// touches the column, and gives up honestly: 「元の位置を復元できません」 and the newest posts.
const CHAT_SEEK_PAGES = 3;
function chatContinueSeek(cs) {
  if (!cs.seek) return;
  if (cs.items.some(row => `${row.project_id}:${row.message_id}` === cs.anchor?.message)) {cs.seek = null; return;}
  if (cs.cursor && !cs.seek.reply && cs.seek.pages < CHAT_SEEK_PAGES) {
    cs.seek.pages += 1;
    chatReadColumn(cs, {page: true, restart: true});
    return;
  }
  chatSeekFailed(cs);
}
function chatSeekFailed(cs) {
  cs.seek = null; cs.anchor = null; cs.restoreFailed = true; cs.scrollTop = 0;
  if (!cs.postsEl) return;
  cs.postsEl.scrollTop = cs.lastSetTop = 0;
  syncChatColumnTail(cs);
}
// The reader took over: a pending restore stops, and the failure note has served its purpose.
function chatUserMoved(cs) {
  cs.pendingAlign = null;
  cs.seek = null;
  if (!cs.restoreFailed) return;
  cs.restoreFailed = false;
  cs.postsEl?.querySelector(".chat-restore-note")?.remove();
}

// Roots and independently read replies (first page, or later replies-only pages) merge into
// one newest-first stream by their own posted time. A reply page can repeat a row the column
// already holds; the key guard keeps each post exactly once.
function mergeChatActivity(roots, replies) {
  const seen = new Set(), merged = [];
  for (const item of [...roots, ...replies]) {
    const key = `${item.project_id}:${item.message_id}`;
    if (seen.has(key)) continue;
    seen.add(key);
    merged.push(item);
  }
  merged.sort((a, b) => (b.posted_at_ts ?? -1) - (a.posted_at_ts ?? -1) || b.message_id - a.message_id);
  return merged;
}

// A loaded window is a memory budget as well as a reading aid. Keep the newest posts and
// drop every per-post expansion or cached thread whose card fell outside the window.
function chatEnforcePostLimit(cs) {
  if (cs.items.length <= CHAT_POST_LIMIT) return false;
  cs.items = cs.items.slice(0, CHAT_POST_LIMIT);
  const kept = new Set(cs.items.map(item => `${item.project_id}:${item.message_id}`));
  for (const set of [cs.expandedPosts, cs.expandedPostsTouched, cs.openReplies]) {
    for (const key of set) {
      const owner = key.startsWith("inline:") ? key.slice("inline:".length, key.lastIndexOf(":")) : key;
      if (!kept.has(owner)) set.delete(key);
    }
  }
  for (const [key, entry] of [...cs.inlineThreads]) {
    if (kept.has(key)) continue;
    entry.thread?.remove();
    cs.inlineThreads.delete(key);
  }
  for (const key of [...cs.pendingDiff.kinds.keys()]) if (!kept.has(key)) cs.pendingDiff.kinds.delete(key);
  if (cs.anchor && !kept.has(cs.anchor.message)) cs.anchor = null;
  if (cs.newestKey && !kept.has(cs.newestKey)) cs.newestKey = null;
  if (cs.reviewedKey && !kept.has(cs.reviewedKey)) cs.reviewedKey = null;
  return true;
}

// ---------- reads ----------
// One read lifetime per column state, identified by a token. The answer is applied only
// when the token is still the column's (not closed, cancelled or replaced — with or without
// AbortController) and the scope it was asked in is still the screen's scope.
async function chatPerformRead(cs, kind) {
  const page = kind === "page", replies = kind === "replies", first = !page && !replies;
  const recovery = connection.recovery;
  const token = ++chatReadSeq;
  const controller = globalThis.AbortController ? new AbortController() : null;
  cs.readToken = token;
  cs.controller = controller;
  cs.loading = true;
  // api() rejects an answer from another snapshot generation; a scope or operator switch
  // is not visible to it, so the scope is captured here and compared on arrival.
  const startScope = chatScopeSig();
  cs.readScope = startScope;
  const live = () => cs.readToken === token && chatColumnState.get(cs.key) === cs;
  try {
    // A replies page asks only for replies after the column's replies cursor; it never
    // moves the parents' cursor.
    const params = scopeParams(replies ? {replies_cursor: cs.repliesCursor} : {cursor: page ? cs.cursor : null});
    if (!cs.feed) params.project = cs.project;
    chatReadStats.requests += 1;
    const data = await api("chats", params, {signal: controller?.signal});
    if (!live()) return;
    if (chatScopeSig() !== startScope) {chatScopeMoved(cs); return;}
    chatLearnUnits(data, !cs.feed);
    if (!cs.feed && Array.isArray(data.project_ids)) {
      // A room the snapshot does not know closes its column, whatever the answer carried (D-05).
      if (data.column_state === "unknown_room") {
        chatCloseRefused(cs, `MCS ID ${cs.project} の部屋は見つからないため、列を閉じました。`);
        return;
      }
      const unit = data.project_ids.filter(id => Number.isSafeInteger(id) && id > 0);
      const known = cs.unit;
      cs.columnState = data.column_state ?? "ok";
      // Another open column already read this unit: this one merged into it and draws nothing.
      if (!chatAdoptUnit(cs, unit)) return;
      // The server reads another room set for the column now (linked, separated): the window of the
      // old set goes, and this answer starts it again.
      if (first && known && known.join(",") !== unit.join(",") && cs.items.length) chatResetWindow(cs);
    }
    const before = cs.items.length && first ? cs.items[0] : null;
    // The posts held before a page the reader asked for: the first one added takes focus after drawing.
    const reader = cs.focusAdded?.kind === kind ? cs.focusAdded : null;
    const known = reader ? new Set(cs.items.map(item => `${item.project_id}:${item.message_id}`)) : null;
    const askedCursor = cs.cursor, askedRepliesCursor = cs.repliesCursor;
    // A reader within 80px of the top is shown what arrived (renderChatPosts' top), whether the
    // new first page joins the window or restarts it; further down, a restarted window searches
    // for the reader's post.
    let showTop = false;
    let rows = replies ? data.replies || [] : data.items || [];
    if (first && data.replies?.length) rows = mergeChatActivity(rows, data.replies);
    if (replies) {
      cs.items = mergeChatActivity(cs.items, rows);
      cs.repliesCursor = typeof data.replies_next_cursor === "string" ? data.replies_next_cursor : null;
      cs.repliesPaged = true;
    } else if (page) {
      cs.items = mergeChatActivity(cs.items, rows);
      cs.cursor = data.next_cursor; cs.exhausted = !data.next_cursor;
    } else {
      // The old window's newest post and newest reply are looked up in the new first page.
      // Found (or the page holds everything), the counts below are exact and the window joins
      // on. Not found while more lies beyond the page, more arrived than one page holds: the
      // count is unknown (「更新あり」 without a number) and the window cannot join without a gap.
      const key = item => `${item.project_id}:${item.message_id}`;
      const oldRoot = first ? cs.items.find(item => !item.parent_id) : null;
      // The newest reply is the one the last first page carried; replies paged in later are
      // older by construction and never stand for the head.
      const rootsJoin = !oldRoot || (data.items || []).some(row => key(row) === key(oldRoot)) || !data.next_cursor;
      const repliesJoin = !first || !cs.repliesHead || (data.replies || []).some(row => key(row) === cs.repliesHead) ||
        !(data.replies_truncated || typeof data.replies_next_cursor === "string");
      // Diff the first page against everything the column knows, by kind: new posts and
      // replies (only the leading run is seen at the top),
      // records that arrived late, posts without a known time, edits, deletions and summaries
      // made again (a re-analysis is never a new post). The last ones never move to the top,
      // so they count until acknowledged.
      if (before && rows.length) {
        const oldByKey = new Map(cs.items.map(item => [key(item), item]));
        const headTime = oldRoot?.posted_at_ts ?? null;
        // A reply new to the column but older than the newest reply it held arrived late: it lands
        // inside the window, not at the top, so it is counted apart from the new replies.
        const replyHeadTime = cs.repliesHead ? oldByKey.get(cs.repliesHead)?.posted_at_ts ?? null : null;
        const diff = cs.pendingDiff;
        for (const row of rows) {
          const old = oldByKey.get(key(row));
          if (!old) {
            chatDiffAdd(diff, key(row), row.posted_at_ts == null ? "untimed"
              : row.parent_id ? (replyHeadTime != null && row.posted_at_ts < replyHeadTime ? "late_replies" : "replies")
                : headTime != null && row.posted_at_ts < headTime ? "backfill" : "posts");
          } else if (row.body_state === "deleted" && old.body_state !== "deleted") {
            chatDiffAdd(diff, key(row), "deleted");
          } else if (old.body_state === "full" && row.body_state === "full" && row.body_text !== old.body_text) {
            // Only a text the column already held in full can be edited; a body arriving late is not an edit.
            chatDiffAdd(diff, key(row), "edits");
          } else if (chatHasSummary(old) && chatSummarySig(row) !== chatSummarySig(old)) {
            // A first summary is not a re-analysis; only one that replaced an earlier summary is.
            chatDiffAdd(diff, key(row), "reanalyzed");
          }
        }
        if (!rootsJoin || !repliesJoin) diff.unknown = true;
      }
      // A refresh re-reads the first page only. The reader may hold several pages of
      // history: when the old newest post is in the new page, union instead of replacing, so
      // the loaded window and the paging position at its end survive. When it is not (more
      // arrived than a page holds), or the window was read on an older snapshot generation
      // (its cursors are void there), the column restarts from this first page and searches
      // for the post the reader was on (chatContinueSeek) — never a window with a hole.
      const regenerated = cs.generation != null && state.generation != null && cs.generation !== state.generation;
      // A window whose next page was refused as moved (windowMoved) restarts too.
      const restart = cs.items.length > 0 && (regenerated || !rootsJoin || Boolean(cs.windowMoved));
      const hadWindow = cs.items.length > 0 && !restart;
      if (hadWindow && cs.scrollTop <= 80) showTop = true;
      if (restart) {
        cs.repliesPaged = false;
        if (cs.scrollTop <= 80) showTop = true;
        else {
          cs.anchor = chatCaptureAnchor(cs) || cs.anchor;
          // Parent pages never carry a reply: a reader on a reply the first page lacks cannot be found
          // by paging them (chatContinueSeek gives up at once).
          const reply = Boolean(cs.anchor && cs.items.find(item => key(item) === cs.anchor.message)?.parent_id);
          if (cs.anchor && !rows.some(row => key(row) === cs.anchor.message)) cs.seek = {pages: 0, reply};
        }
      }
      // Replies that no longer join the window's newest reply page from the new cursor again.
      if (!repliesJoin) cs.repliesPaged = false;
      const priorCursor = cs.cursor, priorExhausted = cs.exhausted;
      cs.items = hadWindow ? mergeChatActivity(rows, cs.items) : rows;
      if (hadWindow) {cs.cursor = priorCursor; cs.exhausted = priorExhausted;}
      else {cs.cursor = data.next_cursor; cs.exhausted = !data.next_cursor;}
      // The replies continuation follows the same rule: once the reader paged replies, the
      // deep replies cursor stays; otherwise the newest first page decides. A server without
      // the key has no continuation at all (only the truncation note).
      cs.repliesTruncated = Boolean(data.replies_truncated);
      cs.repliesContinuation = "replies_next_cursor" in data;
      const newest = (data.replies || []).reduce((top, row) => !top || (row.posted_at_ts ?? -1) > (top.posted_at_ts ?? -1) ? row : top, null);
      cs.repliesHead = newest ? key(newest) : null;
      if (!hadWindow || !cs.repliesPaged) {
        cs.repliesCursor = typeof data.replies_next_cursor === "string" ? data.replies_next_cursor : null;
        cs.repliesPaged = false;
      }
    }
    // Rows the window limit cut from this page are not behind the cursor: it stays where it was,
    // so the limit note says the window is full instead of the continuation skipping them.
    if (chatEnforcePostLimit(cs)) {
      if (page) cs.cursor = askedCursor;
      if (replies) cs.repliesCursor = askedRepliesCursor;
    }
    cs.loaded = true;
    cs.error = null;
    if (first && cs.scrollTop <= 80 && chatDiffCount(cs)) chatDiffSeenTop(cs);
    if (first) cs.windowMoved = false;
    cs.generation = state.generation;
    cs.scopeSig = startScope;
    if (!cs.feed) cs.rooms = cs.unit ? cs.unit.join(",") : chatRoomSig(cs);
    if (first) chatSetStale(cs, false);
    if (chatWorkspace.epoch && !chatWorkspace.epoch.generation) chatWorkspace.epoch.generation = state.generation;
    if (!cs.feed && !cs.name) {
      const found = rows.find(item => item.patient_name)?.patient_name;
      if (found) {cs.name = found; syncChatColumnHead(cs);}
    }
    if (cs.newestKey == null && rows.length) cs.newestKey = `${rows[0].project_id}:${rows[0].message_id}`;
    if (known) cs.focusAdded = null;
    if (!cs.postsEl) return;
    const moved = reader && !chatPostsHidden(cs) && cs.postsEl.scrollTop !== reader.top;
    if (moved) cs.scrollTop = cs.postsEl.scrollTop;
    renderChatPosts(cs, {top: showTop, extend: !first});
    if (recovery && first && live() && chatColumnShown(cs)) {
      const folded = !mobileColumns() && chatWorkspace.activeKey === "feed" && chatWorkspace.feedCollapsed;
      const visibleFallback = folded && (!globalThis.IntersectionObserver || cs.inView);
      if (cs.key === chatWorkspace.activeKey || visibleFallback) screenReadSucceeded(recovery);
    }
    if (known && !moved && !chatPostsHidden(cs) && chatReaderStayed(reader.from)) chatFocusAdded(cs, known);
    chatContinueSeek(cs);
  } catch (error) {
    if (!live()) return;
    if (cs.focusAdded?.kind === kind) cs.focusAdded = null;
    if (error?.name === "AbortError") return;
    if (chatScopeSig() !== startScope) {chatScopeMoved(cs); return;}
    // A cursor that outlived its snapshot or scope is not a failure of the reader. Until the
    // screen adopts the new generation every read is refused the same way, so the loaded posts
    // stay, both void cursors go, and the column asks for 「更新」, which restarts it and searches
    // for the reader's post.
    if (!first && error?.code === "cursor_scope_or_generation_changed") {
      cs.cursor = null; cs.repliesCursor = null; cs.repliesPaged = false;
      cs.seek = null;  // a search's page read stops here too; 「更新」 searches again
      cs.windowMoved = true;
      return;
    }
    // A patient column the server refuses (an id outside the allowed rooms, or malformed)
    // closes; the deck falls back to the feed and says which column could not open.
    if (first && !cs.feed && ["project_not_allowed", "bad_arguments"].includes(error?.code)) {
      chatCloseRefused(cs, `MCS ID ${cs.project} の列は開けないため閉じました。`);
      return;
    }
    if (cs.seek) {cs.seek = null; cs.restoreFailed = true;}
    // A newly opened column can race publication: its first read is refused as belonging to
    // a generation the screen has not adopted. Probe once, so the deck can adopt and restart
    // instead of leaving the failed first page as the column's final state.
    const movedOnOpen = first && !cs.loaded && error?.code === "cursor_scope_or_generation_changed";
    cs.error = error;
    cs.errorKind = kind;
    cs.loaded = true;
    if (movedOnOpen && chatColumnShown(cs)) pollSnapshotGeneration();
    if (!cs.postsEl) return;
    renderChatPosts(cs);  // syncChatColumnTail draws the failure and its retry
  } finally {
    if (cs.readToken === token) {
      cs.loading = false;
      cs.controller = null;
      if (cs.postsEl) {
        cs.postsEl.removeAttribute("aria-busy");
        syncChatColumnTail(cs);  // the paging buttons are free again
      }
    }
  }
}
// The scope or operator changed while a read was out: its rows belong to the old scope and
// are never drawn. The column starts over in the new scope if it is still allowed and shown.
function chatScopeMoved(cs) {
  chatResetWindow(cs);
  cs.error = null;
  if (cs.postsEl) renderChatPosts(cs);
  if (!cs.feed && !scopeAllowsProject(cs.project)) return;
  if (chatColumnShown(cs)) chatReadColumn(cs, {restart: true});
}

// The patient's rooms as the list knows them now ("" while its row is not loaded).
function chatRoomSig(cs) {
  const row = chatPatientRow(cs.project);
  return row ? channelIds(row).join(",") : "";
}
// Stop and drop a column's 「前回の訪問からの変化」 read.
function chatStopVisitChanges(cs) {
  try {cs.visitChanges?.controller?.abort();} catch {}
  cs.visitChanges = null;
}
// Forget the loaded window and both continuation positions; the next read starts fresh.
function chatResetWindow(cs) {
  cs.items = []; cs.cursor = null; cs.exhausted = false; cs.loaded = false; cs.scopeSig = null; cs.windowMoved = false;
  cs.repliesCursor = null; cs.repliesPaged = false; cs.repliesTruncated = false; cs.repliesContinuation = false; cs.repliesHead = null;
  for (const entry of cs.inlineThreads.values()) entry.thread?.remove();
  cs.inlineThreads.clear();
  chatClearDiff(cs);
}

// One place forgets what the deck holds for patients.
// - "scope" (scope or operator changed): every column's window, reading position, expansions,
//   marks and names; closed columns' kept state; the saved tray. Shown columns read again.
// - "generation" (a new snapshot): the cursors (void on the new generation), closed columns'
//   state and the visit-change reads. The saved tray holds references only and stays: its next
//   opening reads them again; an open tray or comparison closes so no old content stays up. Open columns keep their window until
//   their next first-page read replaces it and searches for the reader's post; reading
//   position and expansions belong to the same staff and scope, so they stay.
function chatForgetState(reason) {
  if (state.detailPatient) closeDetail();
  const everything = reason !== "generation";
  // Units are named per scope and generation: the next answers name them again.
  chatRoomUnits.clear();
  for (const [key, cs] of [...chatColumnState]) {
    chatStopVisitChanges(cs);
    cs.clearPatientLookup?.();
    // An open panel starts reading immediately. Reset the previous operator's dates before drawing.
    if (everything) Object.assign(cs, chatReadingConditions());
    // Off the chat screen the column elements are stale: the panel reads again when it remounts.
    if (cs.el && hc.mode === "chats") syncChatVisitChanges(cs);
    if (!chatWorkspace.columns.includes(key)) {
      chatCancelRead(cs);
      chatDropSideReads(cs);
      chatColumnState.delete(key);
      continue;
    }
    if (everything) {
      cs.el?.querySelector(".heading-dialog[open]")?.close();
      chatCancelRead(cs);
      chatResetWindow(cs);
      Object.assign(cs, {error: null, generation: null, name: null, newestKey: null, reviewedKey: null,
        scrollTop: 0, anchor: null, seek: null, restoreFailed: false, rooms: "", viewPlaces: {}, unit: null, columnState: null});
      for (const set of [cs.expandedPosts, cs.expandedPostsTouched, cs.openReplies, cs.expandedGroups]) set.clear();
      chatSetStale(cs, false);
    } else {
      const reading = cs.loading || cs.queued;
      if (reading) chatCancelRead(cs);
      cs.cursor = null; cs.repliesCursor = null; cs.repliesPaged = false;
      if (cs.loaded || reading) chatSetStale(cs, true);
    }
    if (cs.postsEl) renderChatPosts(cs);
  }
  if (everything) {
    // A scope or operator change closes what shows a post of the old scope.
    if (hc.mode === "chats" && $("detail")?.classList.contains("open")) closeDetail();
    closeChatSwitcher();
    chatSavedPosts.clear();
    chatFlow = null;
    chatFlowEnded = null;  // names a patient and a visit of the old scope
    closeChatFlow({restore: false});
    syncChatFlowBars();
  }
  chatPeopleCache = null;
  closeChatSavedTray();
  closeChatCompare();
  syncChatSaved();
  chatWorkspace.notice = null;
  if (everything) {
    // Nothing stays maximized on, or selected to, a column the new scope excludes: the
    // selection falls to the first allowed patient column, else the feed.
    if (!chatKeyInScope(chatWorkspace.activeKey)) {
      chatWorkspace.activeKey = chatWorkspace.columns.find(key => key !== "feed" && chatKeyInScope(key)) || "feed";
      chatWorkspace.columns.forEach(k => chatColumnState.get(k)?.el?.classList.toggle("chat-col-active", k === chatWorkspace.activeKey));
    }
    syncChatMobileVisibility();
  }
  if (everything && hc.mode === "chats") {
    for (const key of chatWorkspace.columns) {
      const cs = chatColumn(key);
      syncChatColumnHead(cs);
      if (cs.feed || scopeAllowsProject(cs.project)) chatEnsureRead(cs);
    }
  }
}
function chatKeyInScope(key) {
  const cs = chatColumnState.get(key);
  return !cs || cs.feed || scopeAllowsProject(cs.project);
}
// Compare the held state's scope and generation with the screen's; forget on a change.
// Called where those change (scope bar, operator select, a new snapshot) and on entry.
function chatCheckEpoch() {
  const sig = chatScopeSig(), generation = state.generation ?? null;
  const epoch = chatWorkspace.epoch;
  chatWorkspace.epoch = {sig, generation: generation ?? epoch?.generation ?? null};
  if (!epoch) return;
  if (epoch.sig !== sig) chatForgetState("scope");
  else if (epoch.generation && generation && epoch.generation !== generation) chatForgetState("generation");
}

function chatReadColumn(cs, {page = false, replies = false, restart = false} = {}) {
  if (cs.loading || cs.queued) {
    if (!restart) return;  // an equivalent read is already in flight or queued
    chatCancelRead(cs);
  }
  if (cs.postsEl) {
    cs.postsEl.setAttribute("aria-busy", "true");
    const status = cs.postsEl.querySelector(".empty");
    if (status && !cs.loaded && !page && !replies) {
      status.hidden = false; status.classList.add("is-loading"); status.textContent = "投稿を読込中…";
    }
  }
  const kind = replies ? "replies" : page ? "page" : "first";
  cs.readKind = kind;
  chatQueueRead(cs, kind, () => chatPerformRead(cs, kind));
  if (cs.postsEl && cs.loaded) syncChatColumnTail(cs);
}

// The chat screen refreshes in place: the generation advances, every shown column re-reads
// its first page, and positions, expansions and the hash survive. What arrived shows in the
// per-column pill by kind — a full reload would drop all of that context. Hidden columns
// (mobile's unselected ones, those scrolled far away) only take a mark and read when shown.
// A confirmed operation can follow its own focused card. Ordinary arrivals
// can refresh an idle deck without replacing anything the reader is editing.
const stampRefreshTargets = new WeakMap();
const hasPendingStamps = () => [...stampAttempts.values()].some(entry => entry.pending);
function settleChatStamp(box, target) {
  // The focused press may settle before a previous press on another post.
  // Wait for both before probing, and only follow the one the reader is still on.
  const active = document.activeElement;
  if (active === box && target.attempt.state === "confirmed") stampRefreshTargets.set(box, target);
  if (stampRefreshTargets.has(active) && !hasPendingStamps()) pollSnapshotGeneration();
}
const CHAT_OPEN_DETAILS = ".post-original[open]:not([data-density-open]), .summary-support[open], .zone-fold[open], .stamp-actors[open], .stamp-unavailable[open], .stamp-restriction[open]";
// The reader is into a column's history, or past the start of its visit changes, when any of these
// hold. An automatic refresh then waits: it would restart both from their first page and search for
// the post under the reader's eyes.
function chatReadingHistory() {
  return chatWorkspace.columns.some(key => {
    const cs = chatColumnState.get(key);
    return cs && chatColumnShown(cs) && (cs.postsEl?.scrollTop > 80 || cs.seek || cs.loading || cs.queued ||
      (cs.visitChangesOpen && (cs.visitChanges?.page > 0 || cs.el.querySelector(".chat-visit-panel")?.scrollTop > 2)) ||
      cs.postsEl?.querySelector(CHAT_OPEN_DETAILS + ", .chat-tiers[open], .chat-inline-thread"));
  });
}
let publishedChatRefreshing = false;
// Adopt the published generation when nothing the reader holds would move. A confirmed stamp
// on the focused card may follow it further (its own stricter conditions); an idle deck adopts
// on its own, so a screen left open shows what arrived without tearing down any input.
async function refreshPublishedChat() {
  const box = document.activeElement, target = stampRefreshTargets.get(box);
  if (publishedChatRefreshing) return;
  const scope = chatScopeSig(), generation = pendingSnapshotGeneration?.generation_id;
  // Re-checked after the read queue and the session probe: anything the reader started
  // meanwhile (a draft, a disclosure, scrolling back, focus inside a post) keeps the old window.
  // Focus on the column heading is normal on a phone after selecting a patient.
  const ready = () => pendingSnapshotGeneration?.generation_id === generation && generation &&
    chatScopeSig() === scope && !document.hidden && !connection.lost && !connection.newer &&
    !pageDrafts.size && !hasEditors(document.body) && !snapshotEditing() &&
    !$("detail").classList.contains("open") && !document.body.classList.contains("list-open") &&
    !document.querySelector?.("dialog[open], [aria-modal=true], [data-keep-snapshot]") &&
    globalThis.getSelection?.()?.isCollapsed !== false && !hasPendingStamps() &&
    (target ? box.isConnected && document.activeElement === box && hc.user === target.user &&
      hc.stamps === true && stampAttempts.get(box.dataset.stampKey) === target.attempt &&
      box.closest(".chat-col-posts")?.scrollTop === target.top &&
      !document.querySelector?.(CHAT_OPEN_DETAILS) :
      !document.activeElement?.closest?.(".chat-col-posts, #patients, input, textarea, select, [contenteditable]") &&
      !chatReadingHistory());
  if (!ready()) return;
  publishedChatRefreshing = true;
  try {await refreshChatDeck(ready);}
  catch { /* A dropped read can be retried with the regular refresh button. */ }
  finally {publishedChatRefreshing = false;}
}
function refreshChatDeck(ready = null) {
  // Adopting a snapshot can immediately reopen threads. Keep a slot for the sidebar until its read settles.
  const screen = hc.view;
  return chatQueueSideRead(null, () => chatPerformRefresh(screen, ready));
}
async function retryChatAfterReconnect(current) {
  const foldedOnly = () => !mobileColumns() && chatWorkspace.feedCollapsed && chatWorkspace.columns.length === 1;
  const reveal = foldedOnly();
  await refreshChatDeck();
  // Only an explicit retry opens the sole folded column. The refresh already
  // marked it stale, so showing it performs exactly one first-page read.
  if (reveal && current() && foldedOnly()) chatToggleFeed();
}
function chatRetryFailedFirstPage(cs) {
  if (!chatFirstPageConnectionFailure(cs)) return false;
  cs.error = null;
  cs.errorKind = null;
  cs.loaded = false;
  chatReadColumn(cs, {restart: true});
  return true;
}
// A shown column whose first page failed to load holds nothing yet: retrying it loses no
// position, draft or disclosure. Refused rooms and malformed ids are not retried — they fail
// again the same way; a generation race is settled through the probe instead.
function chatRetryFailedVisible() {
  if (hc.mode !== "chats") return;
  for (const key of chatWorkspace.columns) {
    const cs = chatColumnState.get(key);
    if (!cs || !chatColumnShown(cs) || cs.loading || cs.queued || !cs.error) continue;
    chatRetryFailedFirstPage(cs);
  }
}
async function refreshChatDetail() {
  if (state.detailPatient) return state.detailPatient.refresh();
  const content = $("detail-content"), info = $("message-info");
  if (!$("detail").classList.contains("open") || !info || !content.contains(info)) return;
  const row = info.initialRow, project = state.detailProject;
  if (!row || project == null || !scopeAllowsProject(project)) return;
  const target = content.querySelector('.thread-reply[data-selected="true"]') || content.firstElementChild;
  const options = {expandOriginal: Boolean(target?.querySelector(".post-original")?.open),
    opener: state.detailOpener, onReaderClose: state.detailReturn};
  // openDetail reads the root itself, but renders a selected reply from its argument.
  if (!row.parent_id) return openDetail(row, options);
  const request = state.detailRequest, generation = state.generation;
  const current = () => request === state.detailRequest && generation === state.generation &&
    hc.mode === "chats" && !closingSession && scopeAllowsProject(project);
  try {
    const reply = await readEvidence(project, row.message_id, patientApi);
    if (current()) return openDetail(namedPost(reply, row), options);
  } catch (error) {
    if (current()) content.prepend(readProblem("返信を取得できませんでした。", error, () => current() && refreshChatDetail()));
  }
}
async function chatPerformRefresh(screen, ready) {
  if (closingSession || hc.mode !== "chats" || screen !== hc.view) return;
  // Unlike a page reload, the deck keeps its session. The first snapshot probe already checks it.
  if (state.generation && hc.resident && hc.user) {
    if (!await checkResidentSession() && ready) return;
    if (closingSession || hc.mode !== "chats" || screen !== hc.view) return;
  }
  // A generation published since the last periodic probe must be adopted before the columns read:
  // otherwise every answer is rejected as belonging to the generation the screen does not know yet.
  if (!ready) await checkSnapshotGeneration();
  else if (!ready()) return;
  if (closingSession || hc.mode !== "chats" || screen !== hc.view) return;
  // The visit panels re-read with the posts: a cached answer would otherwise outlive the
  // refresh it was supposed to follow. Dropped first, so a generation change that forgets
  // state below and the redraw here start one read per open panel, not two.
  const visits = chatWorkspace.columns.map(key => chatColumn(key)).filter(cs => !cs.feed && cs.visitChanges);
  for (const cs of visits) chatStopVisitChanges(cs);
  // The sidebar shares the deck's snapshot. Drop its old rows before the new timestamp is shown,
  // then read the current search from page one, superseding any in-flight search or page.
  const reloadList = pendingSnapshotGeneration && pendingSnapshotGeneration.generation_id !== state.generation;
  if (reloadList) {
    state.patients = [];
    $("patients").replaceChildren();
  }
  if (ready && reloadList) keepStampRejections(pendingSnapshotGeneration.generation_id);
  usePendingSnapshot();
  chatCheckEpoch();
  if (!ready) refreshChatDetail();
  const listed = reloadList ? previewMcsPatients() : null;
  for (const cs of visits) if (cs.el) syncChatVisitChanges(cs);
  for (const key of chatWorkspace.columns) {
    const cs = chatColumn(key);
    // A column that never started reading still has its first read due when shown.
    if (!cs.loaded && !cs.loading && !cs.queued && !cs.stale) continue;
    if (chatColumnShown(cs)) chatReadColumn(cs, {restart: true});
    else {
      // A read already out was asked on the previous generation; it would only fail.
      if (cs.loading || cs.queued) chatCancelRead(cs);
      chatSetStale(cs, true);
    }
  }
  return listed;
}

// ---------- saved posts: a session tray of references for later reads and comparison ----------
// Saving keeps a reference only — the room, the post, its parent, the generation it was read
// on and when the collector last observed a change to it — never the text or the patient's
// name. Every opening reads the post again and checks the reference: an edit, a deletion, a
// room outside the scope or a failed read marks it unusable instead of showing an old copy.
// The tray lives in this tab's memory only: a scope or operator change, and closing the
// column of the post's patient, drop it. A new generation keeps it; the next opening checks it.
const chatSavedPosts = new Map();  // "project:message" -> {project, message, parent, generation, changedAt, savedAt}
function chatSaveKey(row) {return `${row.project_id}:${row.message_id}`;}
// The server's unit of the row (unit_id, unit_kind) is kept with the reference: the comparison requires
// the posts read again (evidence, which names the unit at that read) to name this same unit (#1071). An
// older server's row has none.
// unitRow is the row that names the unit: the row itself, or for a reply read in a thread (whose rows
// name none) the post it answers, taken only when it was read in the same room.
function chatSaveRef(row, unitRow = row) {
  const named = unitRow && unitRow.project_id === row.project_id && Object.hasOwn(unitRow, "unit_id");
  return {project: row.project_id, message: row.message_id, parent: row.parent_id ?? null,
    generation: state.generation ?? null, changedAt: row.change_observed_at ?? null, savedAt: Date.now(),
    ...(row.source_hash ? {sourceHash: row.source_hash} : {}),
    ...(named ? {unit: unitRow.unit_id ?? null, unitKind: unitRow.unit_kind ?? null} : {})};
}
// A post can appear in several columns and the detail at once. Keep no references
// to discarded cards or their patient data. New cards start in their current state.
function syncChatSaved(key = null) {
  for (const area of [$("timeline"), $("detail-content")]) {
    for (const button of area.querySelectorAll(".chat-save")) {
      if (key == null || button.dataset.key === key) syncChatSaveButton(button);
    }
  }
  syncChatSavedBadge();
}
function chatToggleSave(row, unitRow = row) {
  const key = chatSaveKey(row);
  if (chatSavedPosts.has(key)) chatSavedPosts.delete(key);
  else chatSavedPosts.set(key, chatSaveRef(row, unitRow));
  syncChatSaved(key);
}
// Closing a patient's column drops the saved posts of that patient's rooms.
// The rooms of a column's chart as the list knows them, and the rooms the column itself read (a
// column opened before the list arrived knows only those).
function chatColumnRooms(cs) {
  const row = chatPatientRow(cs.project);
  return new Set([cs.project, ...(row ? channelIds(row) : []), ...String(cs.rooms || "").split(",").filter(Boolean).map(Number),
    ...cs.items.map(item => item.project_id)]);
}
// Whether the open post detail belongs to these rooms: opened from inside the column, or from a
// card or line elsewhere that names one of them.
function chatDetailIn(rooms, column = null) {
  if (!$("detail")?.classList.contains("open")) return false;
  // A post's detail belongs to the room of the post it shows (recorded when it opened), not to its opener:
  // the comparison's original goes with its patient's column, never with the column of the 「保存」 it came from.
  if (state.detailProject != null) return rooms.has(Number(state.detailProject));
  // Other item panels have no post of their own: their opener's column and room decide.
  const opener = state.detailOpener;
  if (!opener) return false;
  if (column?.contains(opener)) return true;
  const room = Number(opener.dataset?.room ?? opener.closest?.(".post")?.dataset?.message?.split(":")[0]);
  return Number.isSafeInteger(room) && rooms.has(room);
}
function chatDropSavedFor(cs) {
  const rooms = chatColumnRooms(cs);
  for (const [key, ref] of [...chatSavedPosts]) if (rooms.has(ref.project)) chatSavedPosts.delete(key);
  syncChatSaved();
}
function syncChatSaveButton(button) {
  const on = chatSavedPosts.has(button.dataset.key);
  button.setAttribute("aria-pressed", String(on));
  button.classList.toggle("active", on);
  button.title = on ? "あとで確認から外す" : "あとで確認に一時保存";
}
function chatSaveButton(row, unitRow = row) {
  const button = el("button", null, "chat-save", {type: "button"});
  button.append(icon("bookmark"), el("span", "一時保存", "chat-action-label"));
  button.setAttribute("aria-label", "あとで確認に一時保存");
  button.dataset.key = chatSaveKey(row);
  button.onclick = () => chatToggleSave(row, unitRow);
  syncChatSaveButton(button);
  return button;
}
// The post detail opened on the chat screen offers the same 「あとで確認」 (#1071): a reply in its thread names
// no unit, so the root read with it lends its unit (chatSaveRef takes it only for the same room). A visit
// sheet's detail (access.room) and other screens add nothing.
detailToolSlot = (row, access) => hc.mode === "chats" && !access.room ? chatSaveButton(row, row.parent_id ? access.root : row) : null;
function chatSavedBadge(node) {
  const count = chatSavedPosts.size;
  node.replaceChildren(icon("bookmark"), el("span", count ? `保存 ${count}` : "保存"));
  node.title = "あとで確認の投稿を開く";
}
function syncChatSavedBadge() {
  for (const opener of $("timeline").querySelectorAll(".chat-saved-open")) chatSavedBadge(opener);
}
// Read a saved reference again (the single-post read the evidence links use) and decide whether
// it still points at the same post. A different room, post or parent is never substituted.
async function chatResolveSaved(ref) {
  if (!scopeAllowsProject(ref.project)) return {ref, problem: "閲覧範囲の外のため表示できません。"};
  try {
    const row = (await api("evidence", {project: ref.project, message: ref.message}))?.message;
    if (!row || row.project_id !== ref.project || row.message_id !== ref.message || (row.parent_id ?? null) !== ref.parent) {
      return {ref, problem: "保存した投稿と一致しないため表示できません。"};
    }
    if (row.body_state === "deleted" || row.deleted_observed_at != null) return {ref, problem: "削除された投稿のため表示できません。"};
    if (ref.sourceHash && !row.source_hash) {
      return {ref, problem: "保存した内容を照合できないため、比較には使えません。投稿を開いて確かめてください。", row};
    }
    if ((row.change_observed_at ?? null) !== ref.changedAt || (ref.sourceHash && row.source_hash !== ref.sourceHash)) {
      return {ref, problem: "保存した後に変更されたため、比較には使えません。投稿を開いて確かめてください。", row};
    }
    return {ref, row};
  } catch (error) {
    if (error?.code === "project_not_allowed") return {ref, problem: "閲覧範囲の外のため表示できません。"};
    return {ref, problem: "投稿を取得できませんでした。"};
  }
}
// Several references, at most three reads at once, answers in the references' order.
async function chatResolveAllSaved(refs, {current = () => true, show} = {}) {
  const results = new Array(refs.length);
  let next = 0;
  const worker = async () => {
    while (next < refs.length && current()) {
      const at = next++;
      results[at] = await chatResolveSaved(refs[at]);
      if (current()) show?.(results[at], at);
    }
  };
  await Promise.all(Array.from({length: Math.min(3, refs.length)}, worker));
  return results;
}
// Two posts compare only inside one patient's own chat (#1071, D-11). The pairing of the reads made just
// now decides, never the one the posts were saved in: each post read again (evidence) names its unit and
// the unit's rooms as the server pairs them at that read, and that must be the unit it was saved in, the
// same for both with both rooms in one room set, of kind "patient", with no room the ledger links as a facility's shared room (ledgerShared, from
// chatReadLedgerShared; null when the ledger's links could not be read). Anything that cannot confirm the
// patient (no unit in the answer, rooms separated or joined since saving, a unit of unknown kind, the
// ledger unread) is "unknown"; everything else that cannot compare is "other". Only when neither reference
// nor either read names a unit (an older server throughout) does the loaded patient row decide; a pair
// where any of them names a unit and a reference has none is "unknown". null when the two compare.
function chatSavedCompareProblem(a, b, ledgerShared) {
  if (!a?.row || !b?.row || a.problem || b.problem) return "other";
  if (a.ref.project === b.ref.project && a.ref.message === b.ref.message) return "other";
  if (ledgerShared == null) return "unknown";
  const linked = room => ledgerShared.has(room);
  const unitNamed = "unit" in a.ref || "unit" in b.ref || Object.hasOwn(a.row, "unit_id") || Object.hasOwn(b.row, "unit_id");
  if (unitNamed) {
    if (!("unit" in a.ref && "unit" in b.ref)) return "unknown";
    const now = [a.row.unit_id, b.row.unit_id];
    if (!now.every(Number.isSafeInteger) || now[0] !== a.ref.unit || now[1] !== b.ref.unit) return "unknown";
    if (now[0] !== now[1]) return "other";
    // Each read names its unit's rooms at that read (unit_project_ids): both must hold both posts' rooms
    // and be one set. A separation between the two reads leaves one unit id with two room sets.
    const sets = [a.row.unit_project_ids, b.row.unit_project_ids];
    if (!sets.every(ids => Array.isArray(ids) && ids.includes(a.ref.project) && ids.includes(b.ref.project))) return "unknown";
    const sig = ids => [...ids].sort((x, y) => x - y).join(",");
    if (sig(sets[0]) !== sig(sets[1])) return "unknown";
    if (linked(now[0]) || linked(a.ref.project) || linked(b.ref.project)) return "other";
    const kinds = [a.row.unit_kind ?? null, b.row.unit_kind ?? null];
    if (kinds.includes(null)) return "unknown";
    return kinds.every(kind => kind === "patient") ? null : "other";
  }
  if (linked(a.ref.project) || linked(b.ref.project)) return "other";
  const row = chatPatientRow(a.ref.project);
  if (!row || row.is_group) return "other";
  const rooms = channelIds(row);
  return rooms.includes(a.ref.project) && rooms.includes(b.ref.project) ? null : "other";
}
// The rooms the ledger links as a facility's shared room, with the units they belong to (so the unit's
// other room is out too), read afresh with the references. Empty without the ledger; null when its links
// cannot be read, and then nothing compares.
function chatReadLedgerShared() {
  if (!chatFlowAvailable()) return Promise.resolve(new Set());
  return chatPeopleMap({refresh: true}).then(map => {
    const shared = new Set();
    for (const link of map.values()) {
      if (link.linkKind !== "facility_group" || link.project == null) continue;
      shared.add(link.project);
      shared.add(chatRoomUnitOf(link.project));
    }
    return shared;
  }, () => null);
}
// A room's unit as the server last named it in this scope and generation, else as the loaded list pairs
// it, else the room alone.
function chatRoomUnitOf(room) {
  if (chatRoomUnits.has(room)) return chatRoomUnits.get(room);
  const ids = channelIds(chatPatientRow(room) || {});
  return ids.includes(room) ? ids[0] : room;
}
function chatSavedName(row) {
  const patient = chatPatientRow(row.project_id);
  return patient ? patientTitle(patient) : row.patient_name || `MCS ID ${row.project_id}`;
}

// ---------- columns ----------
// The secondary identifiers that tell same-named patients apart: MCS ids and the place.
function chatSubIds(row, project = null, name = null) {
  const ids = row ? mcsIds(row) : project == null ? "" : `MCS ID ${project}`;
  return [ids === name ? "" : ids, ...(row ? placeNames(row) : [])].filter(Boolean).join(" · ");
}
function syncChatColumnHead(cs) {
  if (!cs.headEls) return;
  const name = chatColumnName(cs) || `MCS ID ${cs.project}`;
  cs.headEls.name.textContent = name;
  if (cs.headEls.sub) cs.headEls.sub.textContent = chatSubIds(chatPatientRow(cs.project), cs.project, name);
  cs.el.setAttribute("aria-label", cs.feed ? "すべての患者の投稿" : `${name} の投稿`);
  cs.headEls.fitTitle();
}
function chatFocusHead(cs) {
  cs?.headEls?.title.focus({preventScroll: true});
}
// One rule where focus must move (#1061, #1072): the column is brought into view, and the pressed control
// keeps focus while it is still in the column and usable; when it went away or was disabled, the column's
// heading takes focus.
function chatFocusColumn(cs, control = null) {
  if (!cs?.el) return;
  cs.el.scrollIntoView?.({block: "nearest", inline: "nearest"});
  if (control?.isConnected && !control.disabled && !control.hidden && cs.el.contains(control)) control.focus({preventScroll: true});
  else chatFocusHead(cs);
}
// Closing a column moves focus only while it is nowhere (the page) or inside the column that closes.
function chatFocusInside(node) {
  const active = document.activeElement;
  return !active || active === document.body || Boolean(node?.contains(active));
}
// The reader stayed where they asked from: focus is still on what had it when they pressed (the button),
// or that control went away or was disabled while reading and focus fell to the page. A move anywhere
// else, the same column's heading included, keeps the reader's place.
function chatReaderStayed(from) {
  const active = document.activeElement;
  if (active === from) return true;
  return (!active || active === document.body) && Boolean(from && (!from.isConnected || from.disabled));
}
// After the reader asked for older posts or replies, focus moves to the first one added, in the column's
// order (known: the posts held before); when none is shown (a filter hides them all), to the heading.
function chatFocusAdded(cs, known) {
  const card = [...cs.postsEl.querySelectorAll(".post")].find(node => node.dataset?.message && !known.has(node.dataset.message));
  if (!card) {chatFocusColumn(cs); return;}
  card.tabIndex = -1;
  card.focus({preventScroll: true});
  card.scrollIntoView?.({block: "nearest", inline: "nearest"});
}
// The PC's patient list stays open while columns are chosen from it (#1061): the list says which column is
// shown (a status inside the list), and closing the list returns focus to that column's heading.
function chatShownFromList(cs) {
  const status = $("chat-list-status");
  if (status) status.textContent = `${chatColumnName(cs) || `MCS ID ${cs.project}`}の列を表示中`;
  if (cs.headEls?.title) state.listOpener = cs.headEls.title;
}

// News since the reader last looked: one kind per post (key -> kind), so a post counts once
// however many refreshes saw it change. A deletion outranks everything; an arrival (new post,
// reply, late record, untimed record) outranks a later edit or summary of that same post; an
// edit outranks a re-analysis.
const CHAT_DIFF_RANK = {deleted: 4, posts: 3, replies: 3, backfill: 3, late_replies: 3, untimed: 3, edits: 2, reanalyzed: 1};
function chatEmptyDiff() {
  return {kinds: new Map(), unknown: false};
}
function chatDiffAdd(diff, key, kind) {
  const held = diff.kinds.get(key);
  if (!held || CHAT_DIFF_RANK[kind] > CHAT_DIFF_RANK[held]) diff.kinds.set(key, kind);
}
function chatDiffTally(diff) {
  const tally = {posts: 0, replies: 0, backfill: 0, late_replies: 0, untimed: 0, edits: 0, deleted: 0, reanalyzed: 0};
  for (const kind of diff.kinds.values()) tally[kind] += 1;
  return tally;
}
// Roots and replies have separate cursors but share one chronological list.
function chatDiffSeenTop(cs) {
  if (cs.feed && cs.feedView === "change") return;
  const diff = cs.pendingDiff;
  // A restarted window has no exact overlap. A retained reply can sit ahead of
  // its entire first page, so reaching the unfiltered top accepts the new page.
  if (diff.unknown && !cs.filters.size) {
    for (const [key, kind] of diff.kinds) if (kind === "posts" || kind === "replies") diff.kinds.delete(key);
    diff.unknown = false;
    return;
  }
  for (const row of chatFilteredItems(cs)) {
    const key = `${row.project_id}:${row.message_id}`;
    const kind = diff.kinds.get(key);
    if (kind !== "posts" && kind !== "replies") break;
    diff.kinds.delete(key);
  }
}
function chatHasSummary(row) {
  return row.summary_state === "done" || (row.summary_lines || []).some(line => line?.trim()) || chatZoneItems(row).length > 0;
}
function chatDiffCount(cs) {
  return cs.pendingDiff.kinds.size + (cs.pendingDiff.unknown ? 1 : 0);
}
function chatClearDiff(cs) {
  cs.pendingDiff = chatEmptyDiff();
}
// What a summary says, to tell a re-analysis from an edit of the text.
function chatSummarySig(row) {
  return JSON.stringify([row.summary_lines || [], (row.summary_zones || []).map(zone => (zone.items || []).map(item => item.text)),
    row.summary_state ?? null]);
}
// Keep filtered-out changes pending until the reader can reach them.
function syncChatNewPill(cs) {
  if (!cs.el) return;
  let pill = cs.el.querySelector(".chat-new-pill");
  if (!chatDiffCount(cs)) {pill?.remove(); return;}
  const pending = cs.pendingDiff;
  const visible = new Set();
  for (const row of chatFilteredItems(cs)) {
    const key = `${row.project_id}:${row.message_id}`;
    if (pending.kinds.has(key)) visible.add(key);
  }
  const outside = new Set(pending.kinds.keys());
  for (const row of cs.items) outside.delete(`${row.project_id}:${row.message_id}`);
  const hidden = visible.size + outside.size < pending.kinds.size;
  const switchToTime = cs.feed && cs.feedView === "change" && (visible.size || pending.unknown);
  if (!pill) {
    pill = el("button", null, "chat-new-pill", {type: "button"});
    cs.postsEl.before(pill);
  }
  pill.disabled = !visible.size && Boolean(cs.filters.size);
  pill.onclick = () => {
    if (pill.disabled) return;
    for (const key of visible) pending.kinds.delete(key);
    if (!cs.filters.size) {
      for (const key of outside) pending.kinds.delete(key);
      pending.unknown = false;
    }
    if (switchToTime) {
      const time = [...cs.el.querySelectorAll(".chat-feed-view")].find(button => button.dataset.feedView === "time");
      time.onclick();
    }
    if (cs.feed && cs.feedView === "patient") renderChatPosts(cs);
    const target = [...cs.postsEl.querySelectorAll(".post")].find(card => visible.has(card.dataset.message));
    if (target) target.scrollIntoView({block: "start"});
    else if (visible.size || !outside.size || switchToTime) cs.postsEl.scrollTo({top: 0, behavior: "smooth"});
    syncChatNewPill(cs);
  };
  const diff = chatDiffTally(cs.pendingDiff), parts = [];
  // More arrived than one page holds: no number is claimed.
  if (cs.pendingDiff.unknown) parts.push("更新あり（件数は確認できません）");
  else {
    if (diff.posts) parts.push(`新しい投稿 ${diff.posts}件`);
    if (diff.replies) parts.push(`返信 ${diff.replies}件`);
  }
  if (diff.backfill) parts.push(`あとから届いた記録 ${diff.backfill}件`);
  if (diff.late_replies) parts.push(`あとから届いた返信 ${diff.late_replies}件`);
  if (diff.untimed) parts.push(`投稿日時が不明な記録 ${diff.untimed}件`);
  if (diff.edits) parts.push(`編集 ${diff.edits}件`);
  if (diff.deleted) parts.push(`削除 ${diff.deleted}件`);
  if (diff.reanalyzed) parts.push(`要約の更新 ${diff.reanalyzed}件`);
  if (outside.size) parts.push(visible.size || hidden ? "一部は読込範囲外" : "読込範囲外");
  if (hidden || (pill.disabled && pending.unknown && !outside.size)) parts.push(visible.size ? "一部は絞り込み対象外" : "絞り込み対象外");
  if (switchToTime && !pill.disabled) parts.push("投稿順で見る");
  pill.textContent = (pill.disabled ? "" : "↑ ") + parts.join("・");
}

// ---------- changes since the last visit ----------
// 「前回の訪問から」 reads the visit sheet's brief (hc/sheet-brief), which resolves the ledger link
// and the last visit itself; a chosen period reads the room's own panel route with that start.
// Either way the change is judged by the collector's times (first seen, edit observed), so the
// panel names its start and that rule. Later pages must come from the same generation and
// start as the first page, or the panel says it could not continue.
const CHAT_VISIT_PERIODS = [["visit", "前回の訪問から"], ["today", "本日"], ["day", "直近24時間"], ["week", "直近7日"], ["since", "指定日時以降"]];
// 「前回の訪問から」 counts from the ledger's last visit. Without the ledger only the periods remain, read
// from the room itself, and 直近7日 (the visit start's own fallback) is the default (#1067, D-08).
function chatVisitPeriods() {
  return CHAT_VISIT_PERIODS.filter(([key]) => key !== "visit" || hc.enabled);
}
function chatVisitPeriod(cs) {
  return chatVisitPeriods().some(([key]) => key === cs.visitPeriod) ? cs.visitPeriod : hc.enabled ? "visit" : "week";
}
// The panel's heading names its period.
function chatVisitTitle(period) {
  if (period === "visit") return "前回の訪問からの変化";
  return `${CHAT_VISIT_PERIODS.find(([key]) => key === period)?.[1] || "期間"}の変化`;
}
// The start of a period, in epoch seconds; null for 「指定日時以降」 before a start is accepted.
function chatVisitSince(period, cs) {
  const now = Math.floor(Date.now() / 1000);
  if (period === "today") return jstDayStart(now);
  if (period === "day") return now - 86400;
  if (period === "week") return now - 7 * 86400;
  if (period === "since") return cs?.visitSince ?? null;
  return null;
}
// A datetime field's value ("YYYY-MM-DDTHH:MM", seconds optional) read as Japan time; null when it is
// not a real date and time.
function chatJstFieldSeconds(text) {
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?$/.exec(text || "");
  if (!match) return null;
  const [year, month, day, hour, minute, second = 0] = match.slice(1).map(part => Number(part || 0));
  if (hour > 23 || minute > 59 || second > 59) return null;
  const at = new Date(Date.UTC(year, month - 1, day, hour, minute, second));
  if (at.getUTCFullYear() !== year || at.getUTCMonth() !== month - 1 || at.getUTCDate() !== day) return null;
  return at.getTime() / 1000 - 9 * 3600;
}
// 「指定日時以降」: the start is typed in Japan time and checked before anything is read. An empty field
// or a time still to come reads nothing and says why.
function chatVisitSinceForm(cs, box) {
  const form = el("form", null, "chat-visit-since", {"aria-label": "変化を数え始める日時"});
  // The panel says its own reasons when the form is sent (a future time included); the field carries no
  // upper bound, which would be fixed at drawing and go stale while the panel stays open.
  form.noValidate = true;
  const input = el("input", null, "chat-visit-since-input", {type: "datetime-local", "aria-label": "この日時以降（日本時間）"});
  input.value = cs.visitSinceText || "";
  const pending = el("p", "入力した日時はまだ反映されていません。「この日時以降を表示」を押してください。", "hc-quiet", {hidden: true});
  input.oninput = () => {pending.hidden = input.value === cs.visitSinceText && !input.validity?.badInput;};
  form.onsubmit = event => {
    event?.preventDefault?.();
    pending.hidden = true;
    const at = chatJstFieldSeconds(input.value);
    cs.visitSinceText = input.value;
    // 1970 begins in Japan time, 9 hours before the epoch.
    cs.visitSinceProblem = at == null ? "日時を入れてください。"
      : at < -9 * 3600 ? "1970年より前の日時は選べません。"
        : at > Date.now() / 1000 ? "未来の日時は選べません。現在より前の日時を入れてください。" : null;
    cs.visitSince = cs.visitSinceProblem ? null : at;
    chatStopVisitChanges(cs);
    syncChatVisitChanges(cs, box);
    if (cs.visitSinceProblem) input.focus();
  };
  form.append(input, el("button", "この日時以降を表示", "button", {type: "submit"}), pending);
  return form;
}
async function readChatVisitChanges(cs, {page = 0, turn = false} = {}) {
  if (cs.visitChanges?.status === "reading" && !turn) return;
  // The read is identified by its own entry: a stopped read's late answer never lands, also
  // where AbortController does not exist.
  const controller = globalThis.AbortController ? new AbortController() : null;
  const first = turn ? cs.visitChanges?.first : null;
  const period = chatVisitPeriod(cs);
  // 「指定日時以降」 reads only once a start is accepted.
  if (period === "since" && !first && cs.visitSince == null) return;
  const entry = {status: "reading", controller, period, first, page};
  cs.visitChanges = entry;
  if (turn && cs.visitChangesOpen && cs.el) syncChatVisitChanges(cs);  // a page turn shows it is reading
  // Through the deck's loader: it waits while the column is hidden, and a read replaced before it
  // starts is never sent.
  const read = (kind, values) => chatQueueSideRead(cs, () => api(kind, values, {signal: controller?.signal}),
    () => cs.visitChanges === entry);
  try {
    let panel, generation, base;
    if (period === "visit") {
      const result = await read("hc/sheet-brief", scopeParams({project: cs.project, section: "changes", page}));
      if (cs.visitChanges !== entry) return;
      if (!result?.data?.panel || result.mcs?.project_id == null) throw Object.assign(new Error("visit_changes_unreadable"), {code: "visit_changes_unreadable"});
      panel = result.data.panel;
      generation = result.snapshot?.generation_id ?? result.data.snapshot?.generation_id ?? null;
      base = {since: result.mcs.since ?? null, group: result.mcs.kind === "facility_group",
        onHold: Boolean(result.mcs.on_hold), projectIds: result.data.project_ids || null};
    } else {
      // The panel route reads one room channel by the launch scope; it takes no scope argument.
      const since = first?.since ?? chatVisitSince(period, cs);
      // The server takes no time before the epoch; nothing is recorded before it, so its first second is the same start.
      const result = await read("panel", {project: cs.project, section: "changes", page, since: since == null ? since : Math.max(0, since)});
      if (cs.visitChanges !== entry) return;
      if (!result?.panel) throw Object.assign(new Error("visit_changes_unreadable"), {code: "visit_changes_unreadable"});
      panel = result.panel;
      generation = result.snapshot?.generation_id ?? null;
      // Whether the room is a facility's shared room is the answer's unit_kind; an older server's
      // answer (or a room of unknown kind) falls back to the patient list.
      const kind = "unit_kind" in result ? result.unit_kind : null;
      const group = kind === "shared" || (kind == null && Boolean(chatPatientRow(cs.project)?.is_group));
      base = {since, group, onHold: false, projectIds: result.project_ids || null};
    }
    // A later page belongs to the first page's generation and start, or it is not shown.
    if (first && (first.generation !== generation || first.since !== base.since)) {
      throw Object.assign(new Error("visit_changes_moved"), {code: "visit_changes_moved"});
    }
    cs.visitChanges = {status: "ready", period, panel, page, ...base, generation,
      first: first || {generation, since: base.since}};
  } catch (error) {
    if (cs.visitChanges !== entry) return;
    if (period === "visit" && (error?.code === "patient_link_ambiguous" || error?.message === "patient_link_ambiguous")) {
      cs.visitChanges = {status: "ambiguous", period};
    } else if (period === "visit" && (error?.code === "patient_not_linked" || error?.message === "patient_not_linked")) {
      // No ledger patient links this room: the visit start does not apply; a period still does.
      cs.visitChanges = {status: "unlinked", period};
    } else {
      cs.visitChanges = {status: "error", error, period, moved: error?.code === "visit_changes_moved"};
    }
  }
  if (cs.visitChangesOpen) syncChatVisitChanges(cs);
}
// The start the panel counts from, in words, and how a change is judged.
function chatVisitStartLine(visit) {
  if (visit.period === "visit") {
    return visit.since == null ? "起点: 訪問の記録がないため直近7日" : `起点: 前回の訪問（${postTime(visit.since)}）`;
  }
  const label = CHAT_VISIT_PERIODS.find(([key]) => key === visit.period)?.[1] || "";
  return `起点: ${postTime(visit.since)}（${label}）`;
}
function syncChatVisitChanges(cs, box = null) {
  box = box || cs.el?.querySelector(".chat-visit");
  if (!box) return;
  const periodNow = chatVisitPeriod(cs);
  // A period chosen with the ledger that is not offered now (the ledger went) falls back to the default.
  if (cs.visitChanges && cs.visitChanges.period !== periodNow) chatStopVisitChanges(cs);
  // An open panel reads again after a refresh or a change of operator, scope or generation.
  if (cs.visitChangesOpen && !cs.visitChanges) void readChatVisitChanges(cs);
  if (!cs.visitChangesOpen) {
    const restore = box.contains(document.activeElement);
    const open = el("button", chatVisitTitle(periodNow), "chat-visit-toggle", {type: "button"});
    open.setAttribute("aria-expanded", "false");
    open.onclick = () => {
      cs.visitChangesOpen = true;
      syncChatVisitChanges(cs, box);
    };
    box.replaceChildren(open);
    if (restore) open.focus({preventScroll: true});
    return;
  }
  const results = chatVisitResults(cs, box, periodNow);
  const restore = results.contains(document.activeElement);
  results.replaceChildren();
  fillChatVisitResults(results, cs, box, periodNow);
  if (restore) results.focus({preventScroll: true});
}
// Keep the controls mounted while results arrive. Rebuilding a datetime-local input discards even
// a partially typed date that the browser cannot yet represent as an input value.
function chatVisitResults(cs, box, periodNow) {
  const previous = box.querySelector(".chat-visit-panel");
  if (previous?.dataset.period === periodNow) return previous.querySelector(".chat-visit-results");
  const restore = box.contains(document.activeElement);
  const wrap = el("div", null, "chat-visit-panel");
  wrap.dataset.period = periodNow;
  const close = el("button", chatVisitTitle(periodNow), "chat-visit-toggle open", {type: "button"});
  close.setAttribute("aria-expanded", "true");
  close.onclick = () => {cs.visitChangesOpen = false; syncChatVisitChanges(cs, box);};
  wrap.append(close);
  // The period: the last visit (the ledger's), a fixed span, or a start typed by the reader, read
  // from the room itself.
  const period = el("select", null, "chat-visit-period", {"aria-label": "変化を数える期間"});
  for (const [key, label] of chatVisitPeriods()) period.append(new Option(label, key));
  period.value = periodNow;
  period.onchange = () => {
    cs.visitPeriod = period.value;
    chatStopVisitChanges(cs);
    syncChatVisitChanges(cs, box);
  };
  wrap.append(period);
  if (periodNow === "since") wrap.append(chatVisitSinceForm(cs, box));
  const results = el("div", null, "chat-visit-results", {tabIndex: -1});
  wrap.append(results);
  box.replaceChildren(wrap);
  if (restore) (previous ? period : close).focus({preventScroll: true});
  return results;
}
function fillChatVisitResults(wrap, cs, box, periodNow) {
  const stateNow = cs.visitChanges;
  if (periodNow === "since" && !stateNow && cs.visitSince == null) {
    wrap.append(el("p", cs.visitSinceProblem || "日時を入れてください。入れた日時以降の変化を表示します。", "state-note chat-visit-since-note", {role: "status"}));
  } else if (!stateNow || stateNow.status === "reading") {
    wrap.append(el("p", "変化を読込んでいます…", "state-note"));
  } else if (stateNow.status === "unlinked") {
    wrap.append(el("p", "この部屋は患者台帳と対応付いていないため、訪問を基準にした変化は表示できません。期間を選ぶと、その期間の変化を表示します。", "state-note"));
  } else if (stateNow.status === "ambiguous") {
    wrap.append(el("p", "この部屋には複数の患者が対応付いているため、誰の訪問を基準にするか決められません。期間を選ぶと、その期間の変化を表示します。", "state-note"));
  } else if (stateNow.status === "error") {
    const retry = () => {chatStopVisitChanges(cs); syncChatVisitChanges(cs, box);};
    wrap.append(readProblem(stateNow.moved ? "表示中の内容が更新されたため、変化の続きを確認できませんでした。最初から表示を更新してください。"
      : "訪問後の変化を確認できませんでした。", stateNow.moved ? null : stateNow.error, retry));
  } else {
    const panel = stateNow.panel;
    wrap.append(el("p", chatVisitStartLine(stateNow), "chat-visit-start"),
      el("p", "変化は取得側の時刻（初めて取得した時刻・編集を観測した時刻）で判定しています。", "chat-visit-rule"));
    if (stateNow.onHold) wrap.append(el("p", "もう一方の部屋は患者を確認できないため、確認できた部屋の記録だけを表示します（対応付けは保留中です）。", "state-note chat-visit-hold"));
    if (stateNow.group) wrap.append(el("p",
      "この部屋は施設で共有しています。ほかの入居者についての投稿も含まれるため、この患者の変化の件数としては数えません。", "state-note"));
    // A period read says 「前回の訪問: …」 in its own head; the start line above replaces it.
    const head = (panel.head || []).filter(line => stateNow.period === "visit" || !/^前回の訪問/.test(line));
    for (const line of head) wrap.append(el("p", line, "panel-head"));
    const single = !stateNow.projectIds || stateNow.projectIds.length <= 1;
    const items = panel.items || [];
    if (!items.length && panel.body == null) wrap.append(el("p", panel.empty || "変化はありません。", "state-note"));
    else if (!stateNow.group) {
      // The panel carries no total: across pages the count line says which page of how many is shown.
      const pages = panel.pages || 1;
      wrap.append(el("p", pages <= 1 ? `変化 ${items.length}件` : `変化 全${pages}ページ中 ${(panel.page || 0) + 1}ページ目`, "chat-visit-count"));
    }
    let group = null, unlinked = 0;
    const list = el("div", null, "chat-visit-items");
    for (const item of items) {
      if (item.group && item.group !== group) {group = item.group; list.append(el("h4", group, "chat-visit-group"));}
      const row = el("div", null, "chat-visit-item");
      if (item.quotes?.length) for (const quote of item.quotes) row.append(el("blockquote", quote));
      else row.append(el("p", item.text || ""));
      const project = item.project_id ?? (single ? cs.project : null);
      if (item.message_id && project != null) {
        const jump = el("button", "根拠の投稿を開く", "text-button", {type: "button"});
        jump.onclick = () => openDetail({project_id: project, message_id: item.message_id}, {opener: jump});
        const meta = el("div", null, "panel-item-meta");
        meta.append(jump);
        row.append(meta);
      } else unlinked += 1;
      list.append(row);
    }
    wrap.append(list);
    if (unlinked) wrap.append(el("p", `根拠の投稿を特定できない項目が${unlinked}件あります。元の部屋の投稿から確かめてください。`, "state-note chat-visit-unlinked"));
    if (panel.notes?.length) wrap.append(panelNotes(panel.notes));
    // Pages of eight: the same read with the next page, checked against the first page.
    if ((panel.pages || 1) > 1) {
      const pager = el("nav", null, "panel-pager chat-visit-pager", {"aria-label": "変化のページ"});
      const page = panel.page || 0;
      if (page > 0) {
        const back = el("button", "前のページ", "text-button", {type: "button"});
        back.onclick = () => void readChatVisitChanges(cs, {page: page - 1, turn: true});
        pager.append(back);
      }
      pager.append(el("span", `${page + 1} / ${panel.pages}`));
      if (page + 1 < panel.pages) {
        const next = el("button", "次のページ", "text-button", {type: "button"});
        next.onclick = () => void readChatVisitChanges(cs, {page: page + 1, turn: true});
        pager.append(next);
      }
      wrap.append(pager);
    }
  }
}

// Build a column's DOM. Reads do not start here: visibility decides that, so columns
// outside the viewport (or inactive on mobile) cost nothing until they are shown.
// ---------- column width (desktop) ----------
// A desktop reader sizes each column for its content: a grip at the column's edge drags the
// width between 280 and 640px, and arrow keys on the focused grip step it by 24px (the
// window-splitter pattern). The width is per-column session state and reapplies on remount.
const CHAT_COL_MIN = 280, CHAT_COL_MAX = 640;
function chatApplyWidth(cs, width) {
  cs.width = Math.round(Math.min(CHAT_COL_MAX, Math.max(CHAT_COL_MIN, width)));
  if (cs.el) {
    cs.el.classList.add("chat-col-sized");
    cs.el.style.flexBasis = `${cs.width}px`;
    cs.el.querySelector(".chat-col-grip")?.setAttribute("aria-valuenow", String(cs.width));
  }
}
function chatWidthGrip(cs) {
  const grip = el("div", null, "chat-col-grip", {role: "separator", tabindex: "0",
    "aria-orientation": "vertical", "aria-valuemin": String(CHAT_COL_MIN), "aria-valuemax": String(CHAT_COL_MAX)});
  grip.title = "列の幅を変える（ドラッグまたは←→キー）";
  grip.setAttribute("aria-label", `${chatColumnName(cs) || "列"} の幅を変える`);
  const currentWidth = () => cs.width || cs.el?.getBoundingClientRect?.().width || 360;
  const resize = (start, delta) => {
    // A lone auto-sized column may already be wider than the manual limit.
    if (!cs.width && start > CHAT_COL_MAX && delta >= 0) return;
    chatApplyWidth(cs, start + delta);
  };
  grip.addEventListener("pointerdown", event => {
    if (event.button) return;
    event.preventDefault();
    const startX = event.clientX, startWidth = currentWidth();
    const move = moveEvent => resize(startWidth, moveEvent.clientX - startX);
    const up = () => {
      document.removeEventListener("pointermove", move);
      document.removeEventListener("pointerup", up);
      document.removeEventListener("pointercancel", up);
    };
    document.addEventListener("pointermove", move);
    document.addEventListener("pointerup", up);
    document.addEventListener("pointercancel", up);
  });
  grip.addEventListener("keydown", event => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    resize(currentWidth(), event.key === "ArrowRight" ? 24 : -24);
  });
  return grip;
}
// The density control: the feed's sets the deck-wide density, a patient column's overrides
// it for that column only. Re-rendering keeps the reading position and sends nothing.
function chatDensityControl(cs) {
  const select = el("select", null, "chat-density");
  select.setAttribute("aria-label", cs.feed ? "カードの表示密度（すべての列）" : "この列のカードの表示密度");
  select.title = cs.feed ? "カードの表示密度（標準・コンパクト・原文重視）。患者の列では列ごとに変えられます。"
    : "この列だけの表示密度。「全体と同じ」で「すべての患者」の列の設定に従います。";
  select.syncDensity = () => {
    const options = cs.feed ? [] : [new Option(`全体と同じ（${chatDensityLabel(chatWorkspace.density)}）`, "")];
    for (const [value, label] of CHAT_DENSITIES) options.push(new Option(label, value));
    select.replaceChildren(...options);
    select.value = cs.feed ? chatWorkspace.density : cs.density || "";
  };
  select.syncDensity();
  select.onchange = () => {
    const value = CHAT_DENSITIES.some(([key]) => key === select.value) ? select.value : null;
    if (!cs.feed) {
      cs.density = value;
      renderChatPosts(cs);
      return;
    }
    chatWorkspace.density = value || "standard";
    for (const key of chatWorkspace.columns) {
      const other = chatColumn(key);
      other.headEls?.density?.syncDensity();
      if (other.feed || !other.density) renderChatPosts(other);
    }
  };
  return select;
}
// ---------- column arrangement: pin, move, maximize, fold the feed ----------
// The reader arranges the deck; nothing else does (new posts and filters never reorder or
// resize columns). Pinned columns sit right after the feed and move only among themselves;
// the others never cut in front of them. One reorder serves the buttons, the keys and drag.
// Moving re-attaches the existing column elements, so nothing reads again, and the hash keeps
// only the column order — never widths, the maximized column or names.
function chatPinnedCount() {
  return chatWorkspace.columns.filter(key => chatColumnState.get(key)?.pinned).length;
}
function chatMoveColumn(key, to) {
  const cols = chatWorkspace.columns, from = cols.indexOf(key), cs = chatColumnState.get(key);
  if (from < 1 || !cs) return false;
  const pinned = chatPinnedCount();
  const [low, high] = cs.pinned ? [1, pinned] : [pinned + 1, cols.length - 1];
  const target = Math.min(high, Math.max(low, to));
  if (target === from) return false;
  cols.splice(from, 1);
  cols.splice(target, 0, key);
  chatApplyOrder();
  return true;
}
// Pinning puts the column at the end of the pinned run; releasing it, at the start of the rest.
function chatTogglePin(key) {
  const cols = chatWorkspace.columns, from = cols.indexOf(key), cs = chatColumnState.get(key);
  if (from < 1 || !cs) return;
  cs.pinned = !cs.pinned;
  const pinned = chatPinnedCount();
  cols.splice(from, 1);
  cols.splice(cs.pinned ? pinned : pinned + 1, 0, key);
  chatApplyOrder();
}
function chatApplyOrder() {
  writeChatCols(chatColsOrder());
  const deck = $("timeline");
  if (deck && hc.mode === "chats") {
    const invite = deck.querySelector(".chat-invite");
    for (const key of chatWorkspace.columns) {
      const cs = chatColumnState.get(key);
      if (!cs?.el) continue;
      deck.insertBefore(cs.el, invite);
      // Re-attaching can reset a scroll box: the column keeps its own place.
      if (cs.postsEl && cs.postsEl.scrollTop !== cs.scrollTop) {cs.lastSetTop = cs.scrollTop; cs.postsEl.scrollTop = cs.scrollTop;}
    }
  }
  syncChatArrangement();
  syncChatOpenList();
}
// Buttons follow the order: a pinned column says so, moves stop at the pinned boundary.
function syncChatArrangement() {
  const cols = chatWorkspace.columns, pinned = chatPinnedCount();
  for (const [at, key] of cols.entries()) {
    const cs = chatColumnState.get(key);
    if (!cs?.el) continue;
    if (cs.feed) {
      const collapsed = chatWorkspace.feedCollapsed && !mobileColumns();
      // A single feed shares its heading with the add button. A folded feed still needs the button outside.
      const deck = cs.el.parentNode, invite = deck?.querySelector(".chat-invite");
      const host = cols.length === 1 && !collapsed ? cs.filterEls.head : deck;
      if (invite && host.lastElementChild !== invite) {
        const restore = holdFocus(invite);
        host.append(invite);
        restore(invite.firstElementChild);
      }
      const wasCollapsed = cs.el.classList.contains("chat-col-collapsed");
      cs.el.classList.toggle("chat-col-collapsed", collapsed);
      // A collapsed column's box measured nothing: the kept place goes back once it shows.
      if (wasCollapsed && !collapsed) chatShowPlace(cs);
      const fold = cs.el.querySelector(".chat-feed-fold");
      if (fold) {
        fold.setAttribute("aria-expanded", String(!collapsed));
        fold.textContent = collapsed ? "広げる" : "たたむ";
        fold.title = collapsed ? "すべての患者の列を広げる" : "すべての患者の列をたたんで、患者の列を広く使う";
      }
      continue;
    }
    cs.el.classList.toggle("chat-col-pinned", Boolean(cs.pinned));
    cs.el.classList.toggle("chat-col-pin-edge", Boolean(cs.pinned) && at === pinned);
    cs.el.classList.toggle("chat-col-max", chatWorkspace.maximized === key);
    const entries = cs.el.querySelector(".chat-deck-entries");
    if (entries) entries.hidden = !(mobileColumns() || chatWorkspace.maximized === key);
    const tools = cs.el.querySelector(".chat-col-arrange");
    if (!tools) continue;
    const [low, high] = cs.pinned ? [1, pinned] : [pinned + 1, cols.length - 1];
    const pin = tools.querySelector(".chat-col-pin");
    pin.setAttribute("aria-pressed", String(Boolean(cs.pinned)));
    pin.querySelector("span").textContent = cs.pinned ? "固定を外す" : "固定";
    const [left, right] = tools.querySelectorAll(".chat-col-move");
    left.disabled = at <= low;
    right.disabled = at >= high;
    const max = tools.querySelector(".chat-col-maximize");
    const on = chatWorkspace.maximized === key;
    max.setAttribute("aria-pressed", String(on));
    max.textContent = on ? "元の表示に戻す" : "最大化";
  }
}
// Maximizing remembers the deck's place; restoring returns to it, with the column worked on still
// selected and in view. Every column keeps its own reading position because hidden columns are only hidden.
function chatMaximize(key) {
  if (!chatWorkspace.columns.includes(key) || key === "feed") return;
  if (!chatWorkspace.maximized) chatWorkspace.restore = {deckLeft: chatWorkspace.deckLeft};
  chatWorkspace.maximized = key;
  setActiveChatColumn(key);
  syncChatArrangement();
}
function chatRestoreLayout({focus = true} = {}) {
  const key = chatWorkspace.maximized;
  if (!key) return false;
  const back = chatWorkspace.restore;
  chatWorkspace.maximized = null;
  chatWorkspace.restore = null;
  syncChatMobileVisibility();
  const deck = $("timeline");
  if (deck && back && hc.mode === "chats") deck.scrollLeft = chatWorkspace.deckLeft = back.deckLeft;
  for (const other of chatWorkspace.columns) chatEnsureRead(chatColumn(other));
  syncChatArrangement();
  const cs = chatColumnState.get(key);
  if (focus && cs) chatFocusColumn(cs, cs.el?.querySelector(".chat-col-maximize"));
  return true;
}
// Esc, after the detail reader (boot.js closes that first): leaves the maximized column.
// It is never taken from a text field or a dialog.
function chatEscape(event) {
  if (hc.mode !== "chats" || !chatWorkspace.maximized) return false;
  const target = event?.target;
  if (target?.closest?.('[role="dialog"]') || ["INPUT", "TEXTAREA", "SELECT"].includes(String(target?.tagName).toUpperCase()) ||
      target?.isContentEditable) return false;
  return chatRestoreLayout();
}
function chatToggleFeed() {
  chatWorkspace.feedCollapsed = !chatWorkspace.feedCollapsed;
  const feed = chatColumnState.get("feed");
  syncChatArrangement();
  if (!chatWorkspace.feedCollapsed && feed) chatEnsureRead(feed);
  else chatDropHiddenReads();
}
// The row of arrangement controls under a patient column's name. Alt+←/→ on the column moves
// it too; drag of the heading does the same through the same reorder.
let chatDragKey = null;
function chatArrangeControls(cs) {
  const tools = el("div", null, "chat-col-arrange", {role: "group", "aria-label": "列の配置"});
  const pin = el("button", null, "text-button chat-col-pin", {type: "button"});
  pin.append(icon("pin"), el("span", "固定"));
  pin.title = "固定した列は「すべての患者」のすぐ右に並び、ほかの列が前に入りません";
  pin.onclick = () => {chatTogglePin(cs.key); chatFocusColumn(cs, pin);};
  const move = (dir, label, key) => {
    const button = el("button", null, "text-button chat-col-move", {type: "button", "aria-keyshortcuts": key});
    button.append(icon("chevron"), el("span", label));
    button.dataset.dir = String(dir);
    button.setAttribute("aria-label", dir < 0 ? "列を左へ移す" : "列を右へ移す");
    button.onclick = () => {chatMoveColumn(cs.key, chatWorkspace.columns.indexOf(cs.key) + dir); chatFocusColumn(cs, button);};
    return button;
  };
  const max = el("button", "最大化", "text-button chat-col-maximize", {type: "button"});
  max.onclick = () => chatWorkspace.maximized === cs.key ? chatRestoreLayout() : chatMaximize(cs.key);
  tools.append(pin, move(-1, "左へ", "Alt+ArrowLeft"), move(1, "右へ", "Alt+ArrowRight"), max);
  return tools;
}
function chatWireArrangement(section, head, cs) {
  section.addEventListener("keydown", event => {
    if (!event.altKey || (event.key !== "ArrowLeft" && event.key !== "ArrowRight")) return;
    const tag = String(event.target?.tagName).toUpperCase();
    if (["INPUT", "TEXTAREA", "SELECT"].includes(tag) || event.target?.isContentEditable) return;
    // The width grip takes its own arrow keys (with or without Alt): they never move the column (#1072).
    if (event.target?.closest?.(".chat-col-grip")) return;
    event.preventDefault();
    chatMoveColumn(cs.key, chatWorkspace.columns.indexOf(cs.key) + (event.key === "ArrowLeft" ? -1 : 1));
    chatFocusColumn(cs, event.target);
  });
  head.draggable = true;
  head.addEventListener("dragstart", event => {
    chatDragKey = cs.key;
    // Only the gesture moves; nothing about the patient goes into the drag data.
    event.dataTransfer?.setData?.("text/plain", "");
    if (event.dataTransfer) event.dataTransfer.effectAllowed = "move";
  });
  head.addEventListener("dragend", () => {chatDragKey = null;});
  section.addEventListener("dragover", event => {
    if (chatDragKey && chatDragKey !== cs.key) event.preventDefault();
  });
  section.addEventListener("drop", event => {
    if (!chatDragKey || chatDragKey === cs.key) return;
    event.preventDefault();
    chatMoveColumn(chatDragKey, chatWorkspace.columns.indexOf(cs.key));
    chatDragKey = null;
  });
}
// 「開いている患者」 at the top of the patient list: every open column in deck order, so a
// column scrolled out of view is one press away.
function syncChatOpenList() {
  const list = $("patients");
  if (!list?.parentNode) return;
  let box = $("chat-open-list");
  const keys = chatWorkspace.columns.filter(key => key !== "feed");
  if (hc.mode !== "chats" || !keys.length) {if (box) box.hidden = true; return;}
  if (!box) {
    box = el("section", null, "chat-open-list", {id: "chat-open-list", "aria-label": "開いている患者"});
    list.before(box);
  }
  box.hidden = false;
  const rows = keys.map(key => {
    const cs = chatColumn(key);
    const button = el("button", null, "chat-open-row" + (key === chatWorkspace.activeKey ? " active" : ""), {type: "button"});
    button.dataset.chatKey = key;
    button.append(el("span", chatColumnName(cs) || `MCS ID ${cs.project}`, "chat-open-name"),
      el("small", [cs.pinned ? "固定" : "", chatWorkspace.maximized === key ? "最大化中" : ""].filter(Boolean).join("・"), "chat-open-state"));
    if (key === chatWorkspace.activeKey) button.setAttribute("aria-current", "true");
    button.onclick = () => focusChatColumn(cs.project);
    return button;
  });
  box.replaceChildren(el("h3", "開いている患者", "chat-open-title"), ...rows);
}

// render: false leaves the first drawing to the caller (showChats draws every column once, after all are
// mounted and shown, so a column's place is put back once per return to the screen).
// 「訪問の順に開く」 and 「保存」 (#1070, #1071). The feed carries them (a folded feed keeps them shown); a patient
// column carries its own pair, shown only while the feed is off the screen: a maximized column, or a phone
// showing one column.
function chatDeckEntries() {
  const box = el("div", null, "chat-deck-entries");
  if (chatFlowAvailable()) {
    const flow = el("button", chatFlowEntryText(), "chat-feed-view chat-flow-open", {type: "button", "aria-haspopup": "dialog"});
    flow.onclick = () => openChatFlow(flow);
    box.append(flow);
  }
  const savedOpen = el("button", null, "chat-feed-view chat-saved-open", {type: "button"});
  savedOpen.onclick = () => openChatSavedTray();
  chatSavedBadge(savedOpen);
  box.append(savedOpen);
  return box;
}
function mountChatColumn(deck, cs, {render = true} = {}) {
  const section = el("section", null, cs.feed ? "chat-col chat-feed" : "chat-col");
  section.dataset.chatKey = cs.key;
  if (!cs.feed) section.dataset.project = String(cs.project);
  if (cs.stale) section.dataset.stale = "true";
  section.setAttribute("aria-label", cs.feed ? "すべての患者の投稿" : `${chatColumnName(cs) || "MCS ID " + cs.project} の投稿`);
  const head = el("div", null, "chat-col-head");
  // On mobile the column name is the patient switcher; there is no horizontal travel. A real
  // button inside the heading keeps the gesture reachable from keyboards as well.
  const title = el("h2", null, "chat-col-title");
  // The heading button is the column's focus target (selection, re-selection, closing a
  // neighbour); a patient column also names its MCS ids and place under the name.
  const titleName = el("span", cs.feed ? "すべての患者" : chatColumnName(cs) || `MCS ID ${cs.project}`, "chat-col-name");
  const titleSub = cs.feed ? null : el("span", chatSubIds(chatPatientRow(cs.project), cs.project, titleName.textContent), "chat-col-sub");
  const titleButton = el("button", null, "chat-col-title-button", {type: "button"}, titleName, titleSub);
  titleButton.append(el("span", $("board-scope").textContent, "chat-col-sub chat-reading-scope"));
  const fitTitle = () => {
    const cut = titleSub && [titleName, titleSub].some(part => part.scrollWidth > part.clientWidth);
    if (mobileColumns() || cut) titleButton.setAttribute("aria-haspopup", "dialog");
    else titleButton.removeAttribute("aria-haspopup");
    return cut;
  };
  titleButton.onclick = () => {
    if (cs.headEls?.title !== titleButton || hc.mode !== "chats") return;
    if (mobileColumns()) openChatSwitcher();
    else if (fitTitle()) showHeading(titleName, titleSub, titleButton, {owner: section});
  };
  title.append(titleButton);
  head.append(title);
  if (cs.feed) {
    // Time order, per-patient grouping, per-change grouping over the same loaded window.
    const views = el("div", null, "chat-feed-views", {role: "group", "aria-label": "フィードの整理方法"});
    for (const [mode, label] of [["time", "投稿順"], ["patient", "患者別"], ["change", "変化別"]]) {
      const button = el("button", label, "chat-feed-view", {type: "button"});
      button.dataset.feedView = mode;
      if (mode === "time") button.title = "新しい投稿から表示";
      button.setAttribute("aria-pressed", String(cs.feedView === mode));
      if (cs.feedView === mode) button.classList.add("active");
      button.onclick = () => {
        if (cs.feedView === mode) return;
        // Each arrangement keeps its own place: leaving one remembers where the reader was,
        // coming back returns there (by post in the time order).
        chatRememberViewPlace(cs);
        cs.feedView = mode;
        for (const peer of views.children) {
          const on = peer.dataset.feedView === mode;
          peer.classList.toggle("active", on);
          peer.setAttribute("aria-pressed", String(on));
        }
        chatRestoreViewPlace(cs);
      };
      views.append(button);
    }
    head.append(views);
    const fold = el("button", "たたむ", "text-button chat-feed-fold", {type: "button"});
    fold.onclick = () => chatToggleFeed();
    head.append(chatDeckEntries(), chatDensityControl(cs), fold);
  }
  const review = !cs.feed && hc.enabled ? chatReviewButton(cs) : null;
  const patientNote = review && el("small", null, "chat-open-note", {role: "status"});
  if (!cs.feed) {
    const full = el("button", "タイムライン", "chip chip-link chat-timeline-link", {type: "button"});
    full.title = "患者ごとの画面で投稿・背景・検索を開く";
    full.onclick = () => setScreen("patients", {view: "mcs", project: cs.project});
    const close = el("button", null, "chat-col-close", {type: "button"});
    close.append(icon("close"), el("span", "列を閉じる", "sr-only"));
    close.setAttribute("aria-label", `${chatColumnName(cs) || "この患者"} の列を閉じる`);
    // The column's own key: a room's key (chatKey) can name another column while this one is stale.
    close.onclick = () => chatCloseKey(cs.key);
    // The entries a patient column carries for when the feed is off the screen (syncChatArrangement).
    const entries = chatDeckEntries();
    entries.hidden = true;
    head.append(chatDensityControl(cs));
    if (review) head.append(review, chatPatientInfoButton(cs, patientNote));
    head.append(full, close, entries, chatArrangeControls(cs));
    chatWireArrangement(section, head, cs);
  }
  // Quick filters: one tap narrows the loaded window by structured kinds. The first row holds
  // すべて・依頼・薬剤・返信 and その他, which opens the rest. The bar is part of the column
  // chrome, so it remounts with the column and reflects the column state.
  const filters = el("div", null, "chat-filters", {role: "group", "aria-label": "絞込み"});
  const mainRow = el("div", null, "chat-filter-row");
  const moreRow = el("div", null, "chat-filter-row chat-filter-more-row", {role: "group", "aria-label": "その他の条件"});
  const all = el("button", "すべて", "chat-filter", {type: "button"});
  all.dataset.filter = "all";
  all.onclick = () => chatSetFilters(cs, new Set());
  mainRow.append(all);
  for (const [key, label, tier, , title] of CHAT_FILTERS) {
    (tier === "main" ? mainRow : moreRow).append(chatFilterButton(cs, key, label, title));
  }
  moreRow.id = "chat-filter-more-" + cs.key;
  const moreFilters = el("button", "その他", "chat-filter chat-filter-more",
    {type: "button", "aria-controls": moreRow.id, "aria-label": "その他の絞込み条件"}, icon("chevron"));
  moreFilters.onclick = () => {cs.filtersMore = !cs.filtersMore; syncChatFilterBar(cs);};
  mainRow.append(moreFilters);
  // Conditions the loaded posts cannot decide, by name and why, in words (#1069; a tooltip alone is not read).
  const reasons = el("p", null, "chat-filter-reasons state-note");
  reasons.hidden = true;
  const tools = el("div", null, "chat-display-options", {role: "group", "aria-label": "表示と保存"});
  const tally = el("span", null, "chat-filter-tally", {id: "chat-tally-" + cs.key});
  const done = el("button", "投稿に戻る", "button button-primary chat-filter-done", {type: "button", "aria-describedby": tally.id});
  filters.id = "chat-filters-" + cs.key;
  filters.append(mainRow, moreRow, tools, reasons, el("div", null, "chat-filter-actions", tally, done));
  filters.hidden = !cs.filters.size;  // opened from the header button; closed by default to keep posts dense
  const toggle = el("button", "絞込み", "chip chip-link chat-filter-toggle", {type: "button"});
  toggle.setAttribute("aria-controls", filters.id);
  toggle.setAttribute("aria-expanded", String(!filters.hidden));
  const setOpen = open => {
    filters.hidden = !open;
    toggle.setAttribute("aria-expanded", String(open));
    syncChatFilterBar(cs);
  };
  toggle.onclick = event => {
    setOpen(filters.hidden);
    if (!filters.hidden && event?.detail === 0) all.focus();
  };
  done.onclick = () => {
    setOpen(false);
    posts.tabIndex = -1;
    posts.focus({preventScroll: true});
    posts.scrollIntoView({block: "nearest", inline: "nearest"});
  };
  const escape = event => {
    if (event.key !== "Escape" || filters.hidden || event.defaultPrevented || event.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    event.stopPropagation();
    setOpen(false);
    toggle.focus();
  };
  filters.addEventListener("keydown", escape);
  toggle.addEventListener("keydown", escape);
  const expand = el("button", null, "chat-read-toggle text-button", {type: "button"});
  expand.onclick = () => {
    if (hc.mode !== "chats" || !mobileColumns()) return;
    document.body.classList.toggle("chat-reading", !document.body.classList.contains("chat-reading"));
    syncChatMobileVisibility();
    expand.focus({preventScroll: true});
  };
  const refresh = el("button", null, "chat-read-refresh text-button",
    {type: "button", "aria-label": "更新", title: "更新"}, icon("refresh"));
  refresh.onclick = () => $("refresh").click();
  head.append(toggle, refresh, expand);
  // What is applied stays in the head while the bar is folded, with a one-tap release.
  const activeText = el("span", null, "chat-filter-active-text");
  const release = el("button", "解除", "text-button chat-filter-clear", {type: "button", "aria-label": "絞込みを解除"});
  release.onclick = () => {
    chatSetFilters(cs, new Set());
    (filters.hidden ? toggle : all).focus();
  };
  const active = el("div", null, "chat-filter-active", {role: "status"}, activeText, release);
  head.append(active);
  const shortcuts = new Map(CHAT_QUICK.map(([key, label]) => [key, chatFilterButton(cs, key, label)]));
  const quick = el("div", null, "chat-quick-filters", {role: "group", "aria-label": "読込み済みの投稿を絞り込み"}, ...shortcuts.values());
  const density = head.querySelector(".chat-density");
  const moves = [];
  for (const node of head.children) {
    const patientAction = node.matches(".chat-review-open") || node.matches(".chat-patient-info") || node.matches(".chat-col-close");
    if (patientAction || node === density || node.matches(".chat-feed-views") ||
        node.matches(".chat-deck-entries") || node.matches(".chat-timeline-link")) {
      moves.push({node, next: node.nextElementSibling, patientAction});
    }
  }
  cs.filterEls = {bar: filters, more: moreFilters, moreRow, active, activeText, reasons, tally, quick, shortcuts, head, tools, toggle, expand, refresh, moves};
  syncChatFilterLayout(cs, mobileColumns());
  // 「前回の訪問からの変化」: the visit sheet's own read, reused inside the column. The
  // evidence posts open in the detail reader; a shared facility room never attributes
  // other residents' notes to this patient.
  let visitBox = null;
  if (!cs.feed) {
    visitBox = el("div", null, "chat-visit");
    const syncVisit = () => syncChatVisitChanges(cs, visitBox);
    visitBox.sync = syncVisit;
    syncVisit();
  }
  const posts = el("div", null, "chat-col-posts");
  // Scroll position is column state: capture it continuously so any rebuild restores it.
  posts.addEventListener("scroll", () => {
    // A hiding column's box drops to 0 without the reader: its kept place stays.
    if (chatPostsHidden(cs)) return;
    // A scroll to a position the page did not set (a scrollbar drag included) is the reader's own.
    if (cs.seek && posts.scrollTop !== cs.lastSetTop) chatUserMoved(cs);
    cs.scrollTop = posts.scrollTop;
    // The anchor follows the reader; a restore in progress keeps the one it is looking for.
    if (!cs.seek) cs.anchor = chatCaptureAnchor(cs) || cs.anchor;
    if (!posts.scrollTop && chatDiffCount(cs)) {
      const before = chatDiffCount(cs);
      chatDiffSeenTop(cs);
      if (chatDiffCount(cs) !== before) {
        syncChatNewPill(cs);
        // Nothing left to accept: the patient grouping takes its new order.
        if (!chatDiffCount(cs) && cs.feed && cs.feedView === "patient") renderChatPosts(cs);
      }
    }
  }, {passive: true});
  // Any direct move by the reader stops an automatic restore.
  for (const type of ["wheel", "touchstart", "keydown"]) posts.addEventListener(type, () => chatUserMoved(cs), {passive: true});
  const status = el("p", "投稿を読込中…", "empty is-loading", {role: "status"});
  const more = el("button", "さらに過去の投稿を表示", "button chat-more", {type: "button"});
  more.hidden = true;
  posts.append(status, more);
  section.append(head, ...(patientNote ? [patientNote] : []), quick, filters, ...(visitBox ? [visitBox] : []), posts, chatWidthGrip(cs));
  deck.append(section);
  cs.el = section;
  cs.postsEl = posts;
  cs.headEls = {title: titleButton, name: titleName, sub: titleSub, fitTitle, density, review};
  if (cs.width) chatApplyWidth(cs, cs.width);
  if (render && (cs.items.length || cs.loaded)) renderChatPosts(cs);
  syncChatNewPill(cs);
  chatObserveColumn(cs);
  return section;
}

// Lazy reads: a column reads its first page when it comes near the viewport, and never
// while it is hidden (mobile's inactive columns stay unloaded until selected). Two watchers
// stay attached for the column's lifetime: "near" (with the PC prefetch margin) decides
// whether a column should load. "In view" (no margin) ranks reads and excludes prefetches
// from recovery when the active feed is folded. Callbacks for
// an element the column no longer owns (closed, remounted) are ignored.
let chatObservers = null;
function chatWatchers() {
  if (!globalThis.IntersectionObserver) return null;
  if (chatObservers) return chatObservers;
  const watch = (field, rootMargin) => new IntersectionObserver(entries => {
    for (const entry of entries) {
      const cs = chatColumnState.get(entry.target.dataset.chatKey);
      if (!cs || cs.el !== entry.target) continue;
      cs[field] = Boolean(entry.isIntersecting);
      if (field !== "near") continue;
      if (cs.near) chatEnsureRead(cs);
      else chatDropHiddenReads();
    }
    chatPumpReads();
  }, {root: $("timeline"), rootMargin, threshold: 0.01});
  const headings = globalThis.ResizeObserver && new ResizeObserver(entries => {
    for (const {target} of entries) {
      const cs = chatColumnState.get(target.closest(".chat-col")?.dataset.chatKey);
      if (cs?.headEls?.title === target) cs.headEls.fitTitle();
    }
  });
  chatObservers = {near: watch("near", "0px 240px 0px 240px"), view: watch("inView", "0px"), headings};
  return chatObservers;
}
function chatUnwatchAll() {
  chatObservers?.near.disconnect();
  chatObservers?.view.disconnect();
  chatObservers?.headings?.disconnect();
  chatObservers = null;
}
function unwatchChatColumn(cs) {
  chatObservers?.near.unobserve(cs.el);
  chatObservers?.view.unobserve(cs.el);
  if (cs.headEls?.sub) chatObservers?.headings?.unobserve(cs.headEls.title);
}
function chatObserveColumn(cs) {
  if (!cs.el) return;
  const watchers = chatWatchers();
  if (watchers) {
    watchers.view.observe(cs.el);
    watchers.near.observe(cs.el);
    if (cs.headEls?.sub) watchers.headings?.observe(cs.headEls.title);
  }
  chatEnsureRead(cs);
}

// Mobile visibility: only the active column is shown; hidden columns must not be focusable.
function syncChatMobileVisibility() {
  const mobile = mobileColumns();
  if (!mobile) document.body.classList.remove("chat-reading");
  const deck = $("timeline");
  // A maximized column that closed or left the scope leaves nothing maximized.
  if (chatWorkspace.maximized && (!chatWorkspace.columns.includes(chatWorkspace.maximized) ||
      !chatKeyInScope(chatWorkspace.maximized))) {
    chatWorkspace.maximized = null;
    chatWorkspace.restore = null;
  }
  document.body.classList.toggle("chat-maximized", Boolean(chatWorkspace.maximized));
  if (!deck || hc.mode !== "chats") return;
  // A folded feed unfolds on the phone (which has no fold control) and folds again on the PC.
  syncChatArrangement();
  let closedHeading = false;
  for (const key of chatWorkspace.columns) {
    const cs = chatColumn(key);
    if (!cs.el) continue;
    const hide = (mobile && key !== chatWorkspace.activeKey) ||
      (chatWorkspace.maximized && key !== chatWorkspace.maximized);
    const wasHidden = cs.el.classList.contains("chat-col-hidden");
    cs.el.classList.toggle("chat-col-hidden", Boolean(hide));
    cs.el.inert = Boolean(hide);
    const dialog = hide && !wasHidden && cs.el.querySelector(".heading-dialog[open]");
    if (dialog) {
      dialog.close();
      closedHeading = true;
    }
    syncChatFilterLayout(cs, mobile);
    if (wasHidden && !hide) chatShowPlace(cs);
    cs.headEls?.fitTitle();
  }
  const invite = deck.querySelector(".chat-invite");
  if (invite) invite.classList.toggle("chat-col-hidden", Boolean(mobile && chatWorkspace.activeKey !== "feed" && chatWorkspace.columns.length > 1));
  document.body.classList.toggle("chat-mobile", Boolean(mobile));
  updateChatMobileBar();
  if (closedHeading) chatFocusHead(chatColumnState.get(chatWorkspace.maximized || chatWorkspace.activeKey));
}

function setActiveChatColumn(key, {scroll = false} = {}) {
  // Choosing another column while one is maximized first returns to the full deck.
  if (chatWorkspace.maximized && chatWorkspace.maximized !== key) chatRestoreLayout({focus: false});
  chatWorkspace.activeKey = key;
  if (chatFlow?.retry && chatFlow.retry.active !== key) syncChatFlowBars();
  chatWorkspace.columns.forEach(k => chatColumn(k).el?.classList.toggle("chat-col-active", k === key));
  syncChatMobileVisibility();
  const cs = chatColumn(key);
  if (cs.el && scroll) cs.el.scrollIntoView({behavior: "smooth", block: "nearest", inline: "nearest"});
  // An inactive column may never have loaded; becoming visible is its first read. A
  // re-selection also re-ranks the waiting reads, and drops those no longer shown.
  chatDropHiddenReads();
  chatEnsureRead(cs);
  chatPumpReads();
  syncChatRowMarks();
  syncChatOpenList();
}

// ---------- column operations ----------
// Opening is idempotent: an open patient scrolls into view instead of duplicating or closing.
function openOrFocusChatColumn(project, {name = null, button = null} = {}) {
  const key = chatKey(project);
  if (chatWorkspace.columns.includes(key)) return focusChatColumn(project);
  if (chatPatientColumnCount() >= CHAT_PATIENT_COLUMN_LIMIT) {
    chatWorkspace.notice = `患者の列は${CHAT_PATIENT_COLUMN_LIMIT}人までです。不要な列を閉じてから開いてください。`;
    const feed = chatColumnState.get("feed");
    if (feed?.postsEl) syncChatColumnTail(feed);
    shell.openList(false);
    chatWorkspace.feedCollapsed = false;
    setActiveChatColumn("feed");
    // The control that asked (a sheet's row, a list row) is gone or hidden: focus goes where the notice is.
    chatFocusColumn(feed);
    return Promise.resolve(null);
  }
  const cs = chatColumn(key);
  if (name && !cs.name) cs.name = name;
  chatWorkspace.columns.push(key);
  writeChatCols(chatColsOrder());
  const deck = $("timeline");
  if (deck && hc.mode === "chats") {
    mountChatColumn(deck, cs);
    syncChatRows();
  }
  const keepListOpen = !mobileColumns() && document.body.classList.contains("list-open");
  if (!keepListOpen) shell.openList(false);
  chatWorkspace.notice = null;
  setActiveChatColumn(key, {scroll: true});
  syncChatArrangement();
  updateChatHeading();
  if (keepListOpen) chatShownFromList(cs);
  else chatFocusHead(cs);
  return Promise.resolve(cs.el);
}
// Re-selecting an open patient moves to its column (keeping its vertical position) and puts
// focus on the column's heading button, so keyboard and screen-reader users land there too.
// A wide drawer stays open for adding another column; the small-screen drawer closes first.
function focusChatColumn(project) {
  const key = chatKey(project);
  const cs = chatColumn(key);
  if (mobileColumns()) {
    setActiveChatColumn(key);
  } else {
    setActiveChatColumn(key, {scroll: true});
  }
  const keepListOpen = !mobileColumns() && document.body.classList.contains("list-open");
  if (keepListOpen) chatShownFromList(cs);
  else {
    shell.openList(false);
    chatFocusHead(cs);
  }
  return Promise.resolve(cs.el);
}
// Only the close control removes a column, and closing forgets it: its reads (posts and
// 「前回の訪問からの変化」) stop and its state is deleted, so reopening starts fresh. The
// selection moves right, else left, else to the feed; focus follows to that heading.
function closeChatColumn(project) {
  return chatCloseKey(chatKey(project));
}
// fallback names the column that takes the selection when the closing column had it (a refused column
// hands it to the feed, where the notice is); otherwise the right neighbour, else the left, else the feed.
// Whether the visit flow is on this column: its step's room is one of the rooms the column read (or,
// before an answer names them, the room the column was opened for).
function chatFlowOn(cs) {
  const stepRoom = chatFlow?.steps[chatFlow.at]?.project;
  return Boolean(chatFlow && cs && stepRoom != null &&
    (cs.unit?.length ? cs.unit.includes(stepRoom) : cs.project === stepRoom));
}
function chatCloseKey(key, {fallback = null} = {}) {
  const at = chatWorkspace.columns.indexOf(key);
  if (at < 0) return Promise.resolve();
  const flowHere = chatFlowOn(chatColumnState.get(key));
  chatWorkspace.columns.splice(at, 1);
  writeChatCols(chatColsOrder());
  const cs = chatColumn(key);
  chatCancelRead(cs);
  chatDropSideReads(cs);
  chatStopVisitChanges(cs);
  if (cs.el) unwatchChatColumn(cs);
  // The detail of this patient's post and the switcher listing the column close with it.
  const closesDetail = chatDetailIn(chatColumnRooms(cs), cs.el);
  closeChatSwitcher();
  const focusNext = chatFocusInside(cs.el) || (closesDetail && $("detail").contains(document.activeElement));
  const neighborKey = fallback || chatWorkspace.columns[at] || chatWorkspace.columns[at - 1] || "feed";
  chatDropSavedFor(cs);
  // Closing the patient the visit flow is on ends the flow: the reader chose to leave it.
  if (flowHere) chatFlow = null;
  cs.el?.remove();
  chatColumnState.delete(key);
  // The last patient column closing never leaves a folded feed as the whole deck.
  if (chatWorkspace.columns.length === 1 && chatWorkspace.feedCollapsed) {
    chatWorkspace.feedCollapsed = false;
    syncChatArrangement();
    chatEnsureRead(chatColumn("feed"));
  }
  const wasActive = chatWorkspace.activeKey === key;
  syncChatRows();
  updateChatHeading();
  if (wasActive) setActiveChatColumn(neighborKey);
  else syncChatMobileVisibility();
  syncChatArrangement();
  syncChatOpenList();
  syncChatFlowBars();
  if (closesDetail) closeDetail();
  if (focusNext) chatFocusColumn(chatColumnState.get(wasActive ? neighborKey : chatWorkspace.activeKey));
  return Promise.resolve();
}
// A column that left the deck without its close control (a link that leaves it out, a scope that does not
// allow it) is forgotten as closing does: its reads stop, its state and its saved posts go.
function chatForgetColumn(key) {
  const cs = chatColumnState.get(key);
  if (!cs || cs.feed) return;
  chatCancelRead(cs);
  chatDropSideReads(cs);
  chatStopVisitChanges(cs);
  chatDropSavedFor(cs);
  // Forgetting a column ends what closing it ends: the visit flow on it and its patient's open detail.
  if (chatFlowOn(cs)) chatFlow = null;
  if (chatDetailIn(chatColumnRooms(cs), cs.el)) closeDetail();
  chatColumnState.delete(key);
}
// Kept for the sidebar rows: the first activation opens, the next one focuses — never closes.
function toggleChatColumn(project, {name = null, button = null} = {}) {
  return openOrFocusChatColumn(project, {name, button});
}

// A column the server refuses (an id outside the allowed rooms, malformed, or a room the snapshot does
// not know) closes; the deck falls back to the feed and says which column could not open.
function chatCloseRefused(cs, notice) {
  chatWorkspace.notice = notice;
  chatCloseKey(cs.key, {fallback: "feed"});
  const feed = chatColumnState.get("feed");
  if (feed?.postsEl) syncChatColumnTail(feed);
}

// ---------- the unit contract (#1061) ----------
// Every chats answer tells whether the server names units and which: a column's project_ids (the
// rooms it read, in unit order; [] when every room is closed to it) and each row's unit_id. An
// answer without them comes from an older server, whose columns follow the patient list
// (rekeyChatColumns); a newer server's columns never take their key or rooms from the list.
function chatLearnUnits(data, column) {
  const rows = [...(data?.items || []), ...(data?.replies || [])];
  const named = column ? Array.isArray(data?.project_ids) : rows.length ? rows.some(row => Object.hasOwn(row, "unit_id")) : null;
  if (named == null) return;
  chatServerUnits = named;
  if (!named) return;
  const valid = id => Number.isSafeInteger(id) && id > 0;
  if (column) {
    const ids = data.project_ids.filter(valid);
    // A column names the whole unit, including when a room has left it since the last read.
    for (const [room, unit] of chatRoomUnits) {
      if (unit === ids[0] && !ids.includes(room)) chatRoomUnits.delete(room);
    }
    for (const id of ids) chatRoomUnits.set(id, ids[0]);
  }
  for (const row of rows) if (valid(row.unit_id) && valid(row.project_id)) chatRoomUnits.set(row.project_id, row.unit_id);
}
// A column's answer names its rooms; the column takes its unit's key (the first room). When another open
// column holds that key, both show one patient: the one that has read keeps its window and the other
// goes. Nothing the patient owns is dropped (saved posts, the open detail, the visit flow), unlike
// closing. Returns false when this column is the one that went.
function chatAdoptUnit(cs, unit) {
  if (state.detailPatient?.cs === cs && cs.unit?.join(",") !== unit.join(",")) closeDetail();
  cs.unit = unit;
  if (!unit.length) return true;
  const key = "p" + unit[0];
  if (key === cs.key) return true;
  const other = chatWorkspace.columns.includes(key) ? chatColumnState.get(key) : null;
  const focused = column => Boolean(column?.el?.contains?.(document.activeElement));
  // A column that holds a read window keeps it, even when a later read (a refresh, a next page) failed;
  // only one whose first read failed, holding nothing, gives way to this answer.
  if (other?.loaded && !(other.error && !other.items.length)) {
    const refocus = focused(cs);
    if (chatWorkspace.activeKey === cs.key) chatWorkspace.activeKey = key;
    if (chatWorkspace.maximized === cs.key) chatWorkspace.maximized = key;
    chatDropColumn(cs);
    chatColumnsMoved();
    if (refocus) chatFocusHead(other);
    return false;
  }
  const refocus = focused(other);
  if (other) chatDropColumn(other);
  const at = chatWorkspace.columns.indexOf(cs.key);
  chatColumnState.delete(cs.key);
  if (chatWorkspace.activeKey === cs.key) chatWorkspace.activeKey = key;
  if (chatWorkspace.maximized === cs.key) chatWorkspace.maximized = key;
  chatSetColumnKey(cs, key);
  if (at >= 0) chatWorkspace.columns[at] = key;
  chatColumnsMoved();
  if (refocus) chatFocusHead(cs);
  return true;
}
function chatSetColumnKey(cs, key) {
  cs.clearPatientLookup?.();
  cs.key = key;
  cs.project = Number(key.slice(1));
  chatColumnState.set(key, cs);
  if (cs.el) {cs.el.dataset.chatKey = key; cs.el.dataset.project = String(cs.project);}
}
// Take a column off the deck without the closing side effects: its reads stop and its frame goes.
function chatDropColumn(cs) {
  if (state.detailPatient?.cs === cs) closeDetail();
  const at = chatWorkspace.columns.indexOf(cs.key);
  if (at >= 0) chatWorkspace.columns.splice(at, 1);
  chatCancelRead(cs);
  chatDropSideReads(cs);
  chatStopVisitChanges(cs);
  if (cs.el) unwatchChatColumn(cs);
  cs.el?.remove();
  cs.el = cs.postsEl = cs.headEls = null;
  if (chatColumnState.get(cs.key) === cs) chatColumnState.delete(cs.key);
}
// The deck's columns changed keys or count: the hash, the selection mark and every list follow.
function chatColumnsMoved() {
  writeChatCols(chatColsOrder());
  for (const key of chatWorkspace.columns) {
    const column = chatColumnState.get(key);
    if (!column) continue;
    column.el?.classList.toggle("chat-col-active", key === chatWorkspace.activeKey);
    if (!column.feed) syncChatColumnHead(column);  // a column renamed to its unit's first room names that room's ids
  }
  syncChatMobileVisibility();
  updateChatHeading();
  syncChatArrangement();
  syncChatOpenList();
  syncChatRowMarks();
  syncChatFlowBars();
}

// An older server (chatServerUnits !== true) keys columns by the patients list, which pages in lazily: a column opened by a
// non-primary room id (before its chart row arrived) migrates to the channel's primary key
// as soon as the row is known. The server resolves the same channel for either room id, so
// the content is identical and only the key moves. If the canonical column already exists
// the room-keyed duplicate closes instead — one chart never shows as two columns.
function rekeyChatColumns() {
  let changed = false;
  for (const key of [...chatWorkspace.columns]) {
    if (key === "feed") continue;
    const cs = chatColumnState.get(key);
    if (!cs) continue;
    const canonical = chatKey(cs.project);
    if (canonical === key) continue;
    const at = chatWorkspace.columns.indexOf(key);
    if (chatWorkspace.columns.includes(canonical)) {
      // Both keys are open for the same chart: keep the canonical column, drop the duplicate.
      chatWorkspace.columns.splice(at, 1);
      chatCancelRead(cs);
      chatStopVisitChanges(cs);
      if (cs.el) unwatchChatColumn(cs);
      cs.el?.remove();
      chatColumnState.delete(key);
      if (chatWorkspace.activeKey === key) chatWorkspace.activeKey = canonical;
    } else {
      chatColumnState.delete(key);
      chatSetColumnKey(cs, canonical);
      chatWorkspace.columns[at] = canonical;
      if (chatWorkspace.activeKey === key) chatWorkspace.activeKey = canonical;
    }
    changed = true;
  }
  if (changed) {
    writeChatCols(chatColsOrder());
    // A merged-away column can leave the survivor hidden on mobile: resync what shows.
    syncChatMobileVisibility();
    updateChatHeading();
    syncChatArrangement();
    syncChatOpenList();
  }
  return changed;
}
function syncChatRows({renderFeed = true} = {}) {
  // A newer server's answers decide keys and rooms (chatAdoptUnit); the list only names the columns.
  const listDecides = chatServerUnits !== true;
  if (listDecides) rekeyChatColumns();
  // Patient grouping keys sharpen as the list resolves: regroup the feed in place, even when
  // no column key changed (a feed-only deck has nothing to rekey but everything to regroup).
  const feed = chatColumnState.get("feed");
  if (renderFeed && feed?.loaded && feed.feedView === "patient" && feed.el) renderChatPosts(feed);
  for (const key of chatWorkspace.columns) {
    const cs = chatColumnState.get(key);
    if (!cs || cs.feed) continue;
    syncChatColumnHead(cs);
    if (!listDecides) continue;
    // A column read while its rooms were unknown just learns them. A column whose known
    // rooms changed (linked, separated) holds rows of the old set: it drops them and reads again.
    let rooms = chatRoomSig(cs);
    // Its own row unlisted (a later page, another search): another room of the known set
    // listing apart from this column's room is enough to know the set split.
    if (!rooms && cs.rooms.includes(",") && cs.rooms.split(",").map(Number).some(id => id !== cs.project &&
        chatPatientRow(id) && !channelIds(chatPatientRow(id)).includes(cs.project))) rooms = String(cs.project);
    if (!rooms) continue;
    if (cs.rooms && cs.rooms !== rooms && (cs.loaded || cs.loading || cs.queued)) {
      chatCancelRead(cs);
      chatResetWindow(cs);
      cs.error = null;
      if (cs.postsEl) renderChatPosts(cs);
      chatEnsureRead(cs);
    }
    cs.rooms = rooms;
  }
  syncChatRowMarks();
  syncChatOpenList();
}
// The list tells an open column from the selected one: 「開いている」 is a quiet mark,
// 「表示中」 the selection (aria-current). Rows of closed patients carry neither.
function chatMarkRow(button) {
  const project = Number(button.dataset.project);
  const key = Number.isSafeInteger(project) ? chatKey(project) : null;
  const open = key != null && chatWorkspace.columns.includes(key);
  const active = open && chatWorkspace.activeKey === key;
  button.className = "patient" + (active ? " selected" : open ? " open" : "");
  button.setAttribute("aria-current", active ? "true" : "false");
  let mark = button.querySelector(".patient-open-mark");
  if (!open) {mark?.remove(); return;}
  const top = button.querySelector(".patient-top");
  if (!top) return;
  if (!mark) {mark = el("span", null, "patient-open-mark"); top.append(mark);}
  mark.textContent = active ? "表示中" : "開いている";
}
function syncChatRowMarks() {
  if (hc.mode !== "chats") return;
  for (const button of $("patients").querySelectorAll(".patient")) chatMarkRow(button);
}

// ---------- mobile patient switcher ----------
// Three ways to the next column: the feed (すべて), the open columns (開いている), and a
// patient search over the same patients read as the list. Rows carry the MCS ids and place
// so same-named patients stay apart. Choosing moves focus to the chosen column's heading;
// cancelling (閉じる, Esc, the backdrop) returns it to the button that opened the sheet.
let chatSwitcherSheet = null;
function chatSwitcherRow(label, sub, {current = false, note = null, iconName = "patients"} = {}) {
  const row = el("button", null, "chat-switcher-row" + (current ? " active" : ""), {type: "button"});
  const text = el("span", null, "chat-switcher-text", el("span", label, "chat-switcher-name"));
  if (sub) text.append(el("small", sub, "chat-switcher-sub"));
  row.append(icon(iconName), text);
  if (current) {row.append(el("span", "表示中", "chat-switcher-current")); row.setAttribute("aria-current", "true");}
  else if (note) row.append(el("span", note, "chat-switcher-stale"));
  return row;
}
// Search uses the directory's scoped pages, with a lifetime of its own:
// neither selecting the chat nor asking for more should advance the sidebar.
function chatSwitcherSearch(sheet) {
  const actor = hc.actor, scope = hc.scope, reads = sectionRuntime({turn: 0}, "turn");
  const active = () => chatSwitcherSheet === sheet && actor === hc.actor && scope === hc.scope && !closingSession;
  const search = el("section", null, "chat-switcher-section", el("h3", "患者検索"));
  const form = el("form", null, "chat-switcher-search", {role: "search"});
  const input = el("input", null, "chat-switcher-input", {type: "search", autocomplete: "off", enterKeyHint: "search",
    "aria-label": "患者の氏名・MCS IDで検索", placeholder: "氏名・MCS ID"});
  const submit = el("button", "検索", "button", {type: "submit"});
  const results = el("div", null, "chat-switcher-results");
  const status = el("div", null, "chat-switcher-hint", {role: "status", tabIndex: -1});
  form.append(input, submit);
  search.append(form, status, results);
  sheet.cancelSearch = reads.cancel;
  let composing = false;
  input.addEventListener("compositionstart", () => {composing = true;});
  input.addEventListener("compositionend", () => {composing = false;});
  input.addEventListener("input", () => {
    reads.cancel();
    submit.removeAttribute("aria-disabled");
    results.replaceChildren();
    status.textContent = "";
  });
  bindDirectoryArrows(search, (from, down) => {
    if (composing) return;
    const rows = [...results.querySelectorAll(".chat-switcher-row")];
    if (from === status || from === input) return down ? rows[0] : from === status ? input : null;
    const index = rows.indexOf(from);
    if (index >= 0) return !index && !down ? input : rows[index + (down ? 1 : -1)];
  });
  async function load(partial = false) {
    if (composing || !active() || submit.getAttribute("aria-disabled") === "true") return;
    const q = input.value.trim();
    const {signal, current} = reads.begin(() => active() && input.value.trim() === q);
    results.replaceChildren();
    if (!q) {status.textContent = "氏名かMCS IDを入れてください。"; input.focus(); return;}
    const params = scopeParams(partial ? {q, partial_id: 1} : {q});
    const matches = el("div", null, "chat-switcher-matches"), feedback = el("div");
    const more = el("button", "患者をさらに表示", "load-more");
    let cursor = null;
    async function read() {
      const page = await api("patients", {...params, cursor}, {signal});
      if (!Array.isArray(page?.items)) throw new Error("患者一覧の応答を読み取れませんでした。");
      return page;
    }
    function append(page) {
      const added = page.items.filter(visibleChannel).map(row => {
        const key = chatKey(row.project_id);
        const button = chatSwitcherRow(patientTitle(row), chatSubIds(row),
          {current: key === chatWorkspace.activeKey, note: chatWorkspace.columns.includes(key) ? "開いている" : null});
        button.onclick = () => {
          if (!current() || !visibleChannel(row) || !matches.contains(button)) return;
          closeChatSwitcher();
          return openOrFocusChatColumn(row.project_id, {name: patientTitle(row)});
        };
        return button;
      });
      matches.append(...added);
      cursor = page.next_cursor;
      more.hidden = !cursor;
      const count = matches.children.length;
      status.textContent = (partial ? "ID部分一致 · " : "") + (count || cursor
        ? count + "件表示" + (cursor ? "（続きあり）" : "") : "該当する患者はいません。");
      if (!count && !cursor && !partial && hasIdTerm(q)) {
        const retry = el("button", "IDの一部で探す", "text-button", {type: "button"});
        retry.onclick = () => current() && load(true);
        status.append(retry);
      }
      return added[0] || (cursor ? more : status);
    }
    submit.setAttribute("aria-disabled", "true");
    status.textContent = "検索しています…";
    status.focus({preventScroll: true});
    try {
      const page = await read();
      if (!current()) return;
      append(page);
      results.append(matches, feedback, more);
      listContinuation({more, feedback, valid: current}, read, append, "続きの患者を検索できませんでした。");
    } catch (error) {
      if (!current()) return;
      status.replaceChildren(readProblem("患者を検索できませんでした。", error, () => current() && load(partial)));
    } finally {
      if (current()) {
        submit.removeAttribute("aria-disabled");
        if (document.activeElement === status) search.scrollIntoView({block: "start", inline: "nearest"});
      }
    }
  }
  form.onsubmit = event => {event?.preventDefault?.(); return load();};
  return search;
}
function openChatSwitcher() {
  if (chatSwitcherSheet) {closeChatSwitcher(); return;}
  const opener = document.activeElement;
  const sheet = el("div", null, "chat-switcher", {id: "chat-switcher"});
  const panel = el("div", null, "chat-switcher-panel", {role: "dialog", "aria-label": "患者を切り替える"});
  const search = chatSwitcherSearch(sheet), input = search.querySelector("input");
  const jump = el("button", "患者検索", "text-button", {type: "button"}, icon("search"));
  jump.onclick = () => {
    input.focus({preventScroll: true});
    search.scrollIntoView({block: "start", inline: "nearest"});
  };
  panel.append(el("div", null, "chat-switcher-head", el("h2", "チャットの切り替え", "chat-switcher-title"), jump));
  const body = el("div", null, "chat-switcher-list");
  const choose = key => {
    closeChatSwitcher();
    if (!chatWorkspace.columns.includes(key)) return;
    setActiveChatColumn(key);
    chatFocusHead(chatColumnState.get(key));
  };
  const feed = chatColumn("feed");
  const all = chatSwitcherRow("範囲内のすべての患者", "", {current: chatWorkspace.activeKey === "feed",
    note: feed.stale ? "表示すると更新" : null, iconName: "chat"});
  all.onclick = () => choose("feed");
  body.append(el("section", null, "chat-switcher-section", el("h3", "すべて", "sr-only"), all));
  const open = el("section", null, "chat-switcher-section", el("h3", "開いている患者"));
  const patientKeys = chatWorkspace.columns.filter(key => key !== "feed");
  if (!patientKeys.length) open.append(el("p", "開いている患者の列はありません。", "chat-switcher-hint"));
  for (const key of patientKeys) {
    const cs = chatColumn(key);
    const name = chatColumnName(cs);
    const row = chatSwitcherRow(name, chatSubIds(chatPatientRow(cs.project), cs.project, name),
      {current: key === chatWorkspace.activeKey, note: cs.stale ? "表示すると更新" : null});
    const project = cs.project;
    row.onclick = () => choose(chatWorkspace.columns.includes(key) ? key : chatKey(project));
    open.append(row);
  }
  body.append(open);
  body.append(search);
  panel.append(body);
  const close = el("button", "閉じる", "button chat-switcher-close", {type: "button"});
  close.onclick = () => closeChatSwitcher();
  panel.append(close);
  sheet.append(panel);
  sheet.addEventListener("click", event => {if (event.target === sheet) closeChatSwitcher();});
  sheet.addEventListener("keydown", event => {
    if (event.key !== "Escape" || event.isComposing || event.keyCode === 229 || event.defaultPrevented) return;
    event.preventDefault?.();
    closeChatSwitcher();
  });
  document.body.append(sheet);
  setModal(panel, true);
  sheet.opener = opener;
  chatSwitcherSheet = sheet;
  sheet.viewport = watchVisibleArea(area => {
    sheet.style.paddingBlock = area ? `${area.top}px ${area.bottom}px` : "";
    if (area && document.activeElement === input) input.scrollIntoView({block: "nearest", inline: "nearest"});
  });
  const current = body.querySelector(".active") || all;
  current.focus({preventScroll: true});
  current.scrollIntoView({block: "nearest", inline: "nearest"});
}
function closeChatSwitcher() {
  const sheet = chatSwitcherSheet;
  if (!sheet) return;
  chatSwitcherSheet = null;
  sheet.cancelSearch();
  sheet.viewport?.abort();
  setModal(sheet.querySelector(".chat-switcher-panel"), false);
  const opener = sheet.opener;
  sheet.remove();
  if (opener?.isConnected) opener.focus({preventScroll: true});
}
// ---------- the saved-posts tray and the side-by-side comparison ----------
let chatTraySheet = null;
function chatSavedLines(row) {
  if (!postHasSummary(row)) return [];
  const zones = chatZoneItems(row).filter(item => item.text?.trim())
    .map(item => [item.label, item.text].filter(Boolean).join(" "));
  return zones.length ? zones : row.summary_lines.filter(line => line.trim());
}
function chatTraySnippet(row) {
  if (chatRowBasis(row) === "unfetched") return chip(row.body_text ? "本文は一部未取得です" : "本文未取得", "warn");
  const [summary] = chatSavedLines(row);
  if (!summary) return summaryStateChip(row) || el("p", row.body_text ? "要約なし" : "本文なし", "chat-tray-snippet");
  const letters = Array.from(summary);
  return el("p", letters.slice(0, 60).join("") + (letters.length > 60 ? "…" : ""), "chat-tray-snippet");
}
const CHAT_SAVED_NOTE = "保存はこのタブだけです。タブや患者の列を閉じると消えます。範囲や操作者の変更でも消えます。";
function openChatSavedTray() {
  if (chatTraySheet) {closeChatSavedTray(); return;}
  const opener = document.activeElement;
  const sheet = el("div", null, "chat-switcher chat-tray", {id: "chat-tray"});
  const panel = el("div", null, "chat-switcher-panel chat-tray-panel", {role: "dialog", "aria-label": "あとで確認の投稿"});
  const note = el("p", CHAT_SAVED_NOTE, "chat-tray-note");
  panel.append(el("h2", "あとで確認の投稿", "chat-switcher-title"), note);
  const list = el("div", null, "chat-tray-list");
  const picked = new Set();
  const choices = new Map();  // eligible posts only
  const resolved = new Map();  // key -> {ref, row?, problem?}
  let ledgerShared;  // undefined while checking, null when the ledger cannot be read
  const hint = el("p", null, "chat-tray-hint", {role: "status"});
  const compareButton = el("button", "2件を比較する", "button chat-tray-compare", {type: "button", disabled: true});
  const clearAll = el("button", "すべて外す", "text-button chat-tray-clear", {type: "button"});
  const close = el("button", "閉じる", "button chat-switcher-close", {type: "button"});
  const empty = () => list.replaceChildren(el("p", null, "chat-tray-note", "投稿の ", icon("bookmark"), el("span", "あとで確認", "sr-only"), " で一時保存できます。"));
  const syncCompare = () => {
    const [a, b] = [...picked].map(key => resolved.get(key));
    const problem = picked.size === 2 ? chatSavedCompareProblem(a, b, ledgerShared) : null;
    compareButton.disabled = picked.size !== 2 || problem !== null;
    compareButton.hidden = choices.size < 2;
    if (choices.size <= 2) for (const choice of choices.values()) choice.hidden = compareButton.hidden;
    note.hidden = !chatSavedPosts.size;
    hint.textContent = compareButton.hidden ? "" : picked.size < 2 ? "同じ患者の個人チャットから2件を選択"
      : ledgerShared === undefined ? "患者の対応付けを確認しています…"
      : problem === "unknown" ? "患者を確かめられないため比較できません。"
        : problem ? "別の患者・施設の共有部屋・関係を確認できない部屋の投稿は比較できません。" : "";
    clearAll.hidden = !chatSavedPosts.size;
  };
  const drop = key => {
    chatSavedPosts.delete(key);
    picked.delete(key);
    resolved.delete(key);
    choices.delete(key);
    // Focus moves to the next row (else the previous one, else 閉じる), never to the page.
    const row = list.querySelector(`.chat-tray-row[data-key="${key}"]`);
    const rows = [...list.querySelectorAll(".chat-tray-row")];
    const at = rows.indexOf(row);
    const neighbour = rows[at + 1] || rows[at - 1] || null;
    row?.remove();
    if (!chatSavedPosts.size) empty();
    syncChatSaved();
    syncCompare();
    ([...(neighbour?.querySelectorAll("button") || [])].find(button => !button.hidden) || close).focus({preventScroll: true});
  };
  const fill = (item, key, result) => {
    resolved.set(key, result);
    const {row, problem} = result;
    const head = el("div", null, "chat-tray-row-head");
    if (row) head.append(el("span", chatSavedName(row), "chat-tray-patient"), el("time", postTime(row.posted_at_ts), "timestamp"));
    else head.append(el("span", `MCS ID ${result.ref.project}`, "chat-tray-patient"));
    const nodes = [head];
    if (problem) {
      item.classList.add("invalid");
      nodes.push(el("p", problem, "chat-tray-problem"));
    } else {
      if (row.sender_name) nodes.push(el("p", [row.sender_name, row.profession].filter(Boolean).join(" · "), "chat-tray-sender"));
      nodes.push(chatTraySnippet(row));
    }
    const actions = el("div", null, "chat-tray-actions");
    if (row) {
      const open = el("button", "詳細を開く", "text-button", {type: "button"});
      open.onclick = () => {closeChatSavedTray(); openDetail(row);};
      actions.append(open);
    }
    if (!problem) {
      const pick = el("button", "比較に選ぶ", "text-button chat-tray-pick", {type: "button"});
      pick.setAttribute("aria-pressed", "false");
      pick.dataset.key = key;
      choices.set(key, pick);
      pick.onclick = () => {
        // Two picks at most; a third replaces the oldest, so the pair is always the latest choice.
        if (picked.has(key)) picked.delete(key);
        else {
          if (picked.size >= 2) picked.delete(picked.keys().next().value);
          picked.add(key);
        }
        for (const node of list.querySelectorAll(".chat-tray-pick")) {
          const on = picked.has(node.dataset.key);
          node.setAttribute("aria-pressed", String(on));
          node.classList.toggle("active", on);
        }
        syncCompare();
      };
      actions.append(pick);
    }
    const remove = el("button", "外す", "text-button", {type: "button"});
    remove.onclick = () => drop(key);
    actions.append(remove);
    nodes.push(actions);
    item.replaceChildren(...nodes);
    if (choices.size <= 2) syncCompare();
  };
  const entries = [...chatSavedPosts];
  if (!entries.length) empty();
  for (const [key] of entries) {
    const item = el("div", null, "chat-tray-row");
    item.dataset.key = key;
    item.append(el("p", "投稿を確かめています…", "state-note"));
    list.append(item);
  }
  compareButton.onclick = () => {
    const refs = [...picked].map(key => chatSavedPosts.get(key));
    if (refs.length !== 2 || refs.some(ref => !ref)) return;
    const back = sheet.opener;
    closeChatSavedTray();
    openChatCompare(refs[0], refs[1], back);
  };
  clearAll.onclick = () => {
    chatSavedPosts.clear();
    picked.clear();
    resolved.clear();
    choices.clear();
    empty();
    syncChatSaved();
    syncCompare();
    close.focus({preventScroll: true});
  };
  syncCompare();
  close.onclick = () => closeChatSavedTray();
  const footer = el("div", null, "chat-tray-footer", compareButton, clearAll, close);
  panel.append(list, hint, footer);
  sheet.append(panel);
  sheet.addEventListener("click", event => {if (event.target === sheet) closeChatSavedTray();});
  sheet.addEventListener("keydown", event => {if (event.key === "Escape") {event.preventDefault?.(); closeChatSavedTray();}});
  document.body.append(sheet);
  setModal(panel, true);
  sheet.opener = opener;
  chatTraySheet = sheet;
  // Make each checked post usable without waiting for other posts or the register.
  const scope = chatScopeSig();
  const current = () => chatTraySheet === sheet && chatScopeSig() === scope && chatSavedPosts.size > 0;
  void chatResolveAllSaved(entries.map(([, ref]) => ref), {current, show: (result, at) => {
    const [key, ref] = entries[at];
    const item = list.querySelector(`.chat-tray-row[data-key="${key}"]`);
    if (item && chatSavedPosts.get(key) === ref) fill(item, key, result);
  }});
  if (entries.length) void chatReadLedgerShared().then(shared => {
    if (!current()) return;
    ledgerShared = shared;
    syncCompare();
  });
  close.focus({preventScroll: true});
}
function closeChatSavedTray({restore = true} = {}) {
  const sheet = chatTraySheet;
  if (!sheet) return;
  chatTraySheet = null;
  setModal(sheet.querySelector(".chat-tray-panel"), false);
  const opener = sheet.opener;
  sheet.remove();
  if (restore && opener?.isConnected) opener.focus({preventScroll: true});
}
const CHAT_COMPARE_LINES = 8;
// One side of the comparison, read again just now: the summary leads, the original follows,
// and the card names its room and offers the original post and the room's column.
function chatCompareCard(row) {
  const card = el("article", null, "chat-compare-card");
  const head = el("div", null, "chat-compare-head");
  const name = chatSavedName(row);
  if (name !== `MCS ID ${row.project_id}`) head.append(el("strong", name));
  head.append(
    el("span", `元の部屋: MCS ID ${row.project_id}`, "chat-compare-room"),
    el("span", [row.sender_name, row.profession].filter(Boolean).join(" · "), "chat-compare-sender"),
    el("time", postTime(row.posted_at_ts), "timestamp"));
  card.append(head);
  // What this side holds beyond its text: attachments (opened from the original), an analysis still
  // to come, a text not fetched yet (#1071).
  const states = el("div", null, "chat-compare-states");
  const files = attachmentChip(row.attachments, row.attachments_ocr);
  if (files) states.append(files);
  // The summary's state in the post card's own words and tone (summaryStateChip): a failure is never waiting.
  const summary = summaryStateChip(row);
  if (summary) states.append(summary);
  if (row.body_text && chatRowBasis(row) === "unfetched") states.append(chip("本文は一部未取得です", "warn"));
  if (states.children.length) card.append(states);
  const openLabel = row.body_text ? "原文を開く" : "詳細を開く";
  const zones = chatSavedLines(row);
  if (zones.length) {
    const list = el("ul", null, "chat-compare-zones");
    for (const text of zones.slice(0, CHAT_COMPARE_LINES)) list.append(el("li", text));
    if (zones.length > CHAT_COMPARE_LINES) {
      list.append(el("li", `ほか${zones.length - CHAT_COMPARE_LINES}件は「${openLabel}」で確かめてください。`, "chat-compare-more"));
    }
    card.append(list);
  }
  const body = postBody(row);
  body.className += " chat-compare-body";
  card.append(postOriginal(row, body, zones.length > 0) || body);
  const actions = el("div", null, "chat-compare-actions");
  const original = el("button", openLabel, "text-button chat-compare-original", {type: "button"});
  original.onclick = () => {
    // The reader closing this detail returns to the same two posts, read and judged again; the program
    // closing it (a screen or scope change, a column closing) does not.
    const sheet = chatCompareSheet, back = sheet?.opener, pair = sheet?.pair;
    closeChatCompare({restore: false});
    openDetail(row, {expandOriginal: true, opener: back, onReaderClose: pair ? () => chatReturnToCompare(pair, back) : null});
  };
  const room = el("button", "元の部屋の列を開く", "text-button chat-compare-column", {type: "button"});
  room.onclick = () => {closeChatCompare({restore: false}); openOrFocusChatColumn(row.project_id);};
  actions.append(original, room);
  card.append(actions);
  return card;
}
let chatCompareSheet = null;
// Back to a comparison the reader left for an original, only while both posts are still saved in this scope.
function chatReturnToCompare([a, b], opener) {
  if (hc.mode !== "chats" || ![a, b].every(ref => chatSavedPosts.get(chatSaveKey({project_id: ref.project, message_id: ref.message})) === ref)) return;
  openChatCompare(a, b, opener);
}
function closeChatCompare({restore = true} = {}) {
  const sheet = chatCompareSheet;
  if (!sheet) return;
  chatCompareSheet = null;
  setModal(sheet.querySelector(".chat-compare-panel"), false);
  const opener = sheet.opener;
  sheet.remove();
  if (restore && opener?.isConnected) opener.focus({preventScroll: true});
}
// The pair is read again on opening. Only two valid posts of one patient's own chat compare;
// when one side no longer holds, the other is shown alone with the reason.
function openChatCompare(a, b, opener = document.activeElement) {
  closeChatCompare({restore: false});
  const sheet = el("div", null, "chat-switcher chat-compare", {id: "chat-compare"});
  const panel = el("div", null, "chat-switcher-panel chat-compare-panel", {role: "dialog", "aria-label": "投稿の比較"});
  panel.append(el("h2", "投稿の比較", "chat-switcher-title"));
  const grid = el("div", null, "chat-compare-grid");
  grid.append(el("p", "投稿を確かめています…", "state-note"));
  panel.append(grid);
  const close = el("button", "閉じる", "button chat-switcher-close", {type: "button"});
  close.onclick = () => closeChatCompare();
  panel.append(close);
  sheet.append(panel);
  sheet.addEventListener("click", event => {if (event.target === sheet) closeChatCompare();});
  sheet.addEventListener("keydown", event => {if (event.key === "Escape") {event.preventDefault?.(); closeChatCompare();}});
  document.body.append(sheet);
  sheet.opener = opener;
  sheet.pair = [a, b];
  chatCompareSheet = sheet;
  setModal(panel, true);
  close.focus({preventScroll: true});
  const scope = chatScopeSig();
  return Promise.all([chatResolveAllSaved([a, b]), chatReadLedgerShared()]).then(([[left, right], shared]) => {
    if (chatCompareSheet !== sheet || chatScopeSig() !== scope) return;
    const valid = [left, right].filter(side => !side.problem);
    const nodes = [];
    const problem = valid.length === 2 ? chatSavedCompareProblem(left, right, shared) : null;
    if (problem) {
      nodes.push(el("p", problem === "unknown" ? "患者を確かめられないため比較できません。"
        : "2件が同じ患者の個人のチャットにあることを確かめられないため、比較できません。", "chat-compare-problem"));
    } else {
      for (const side of [left, right]) {
        nodes.push(side.problem ? el("p", `比較できない投稿があります: ${side.problem}`, "chat-compare-problem") : chatCompareCard(side.row));
      }
    }
    grid.replaceChildren(...nodes);
  });
}

// ---------- the visit flow: today's schedule into the chat, one patient after another ----------
// Candidates come from the ledger's own reads (the day's visits, its facility rounds) joined to
// MCS through the people list, so a visit only opens a chat its patient is linked to and the
// scope allows. Nothing is written: choosing, opening and moving on only read. The scope is
// checked when the candidates are made and again at every step; a visit that was cancelled,
// moved to another patient or left the scope since ends the flow and asks to choose again.
// One patient visited twice keeps one column; each step keeps its own visit ID, which stays
// internal: the screen names a visit by its day and time, as the visit list does.
const CHAT_FLOW_KINDS = [["today", "本日の訪問"], ["mine", "自分の担当"], ["facility", "施設の巡回"]];
let chatFlow = null;        // {sig, date, steps: [{visitId, patientId, project, name, time, staff, kind, visitDate}], at}
let chatFlowSheet = null;
let chatFlowEnded = null;   // why the last flow ended, shown in the column the reader is on until dismissed
let chatPeopleCache = null; // {sig, generation, map: patient_id -> {project, state}}
function chatFlowAvailable() {return Boolean(hc.enabled);}
async function chatPeopleMap({refresh = false, signal} = {}) {
  const sig = chatScopeSig(), generation = state.generation ?? null;
  if (!refresh && chatPeopleCache?.sig === sig && chatPeopleCache.generation === generation && chatPeopleCache.map) return chatPeopleCache.map;
  const entry = {sig, generation, map: null};
  chatPeopleCache = entry;
  const data = await api("people", scopeParams({view: "chat_links"}), {signal});
  if (!Array.isArray(data?.items)) throw new Error("患者一覧の応答を読み取れませんでした。");
  const map = new Map();
  for (const row of data.items) {
    if (row.patient_id == null) continue;
    map.set(row.patient_id, {project: row.project_id ?? null, state: row.mcs_state || null,
      linkKind: row.link_kind || null});
  }
  entry.map = map;  // a late read cannot replace a newer map or undo invalidation
  return map;
}
// Why a visit cannot open a chat, in words that name the next step; null when it can.
function chatFlowProblem(step) {
  if (step.status === "cancelled") return "中止の訪問です。";
  if (step.roundProblem) return step.roundProblem;
  if (!scopeAllowsPatient(step.patientId)) return PATIENT_OUT_OF_SCOPE;
  if (step.project == null) {
    return {on_hold: "MCSとの連携を保留しています。患者の画面で連携を確かめてください。",
      out_of_scope: "MCSの部屋がこの端末の閲覧範囲外です。"}[step.state] ||
      "MCSの部屋と連携していません。患者の画面で連携すると開けます。";
  }
  if (!scopeAllowsProject(step.project)) return "MCSの部屋がいまの範囲に入りません。";
  return null;
}
function chatFlowStep(visit, people, extra = {}) {
  const link = people.get(visit.patient_id) || {project: null, state: "missing"};
  return {visitId: visit.visit_id, patientId: visit.patient_id, name: visit.patient_name || "氏名未取得",
    time: visit.start_time || null, staff: visit.staff_name || null, staffId: visit.staff_id ?? null, status: visit.status,
    kind: visit.kind || null, absence: visit.absence_kind || null, visitDate: visit.visit_date || null,
    project: link.project, state: link.state, linkKind: link.linkKind || null, ...extra};
}
// The schedule still lists a visit after it leaves a round. Read the round's own membership
// and the residence on the visit day both in the picker and before opening its patient.
function chatFlowRoundSteps(rounds, people) {
  if (!Array.isArray(rounds?.items)) throw new Error("巡回の応答を読み取れませんでした。");
  return rounds.items.flatMap(round => round.visits.map(visit => {
    const roundProblem = visit.residency_mismatch ? ROUND_ISSUES.residency_mismatch
      : visit.duplicate_patient ? ROUND_ISSUES.duplicate_patient : null;
    return chatFlowStep({...visit, visit_date: round.round_date}, people, {
      roundId: round.round_id ?? visit.round_id, residencyId: visit.residency_id, residentUnitId: visit.resident_unit_id,
      place: [round.facility_name, round.unit_name].filter(Boolean).join(" / "),
      room: visit.residency_mismatch ? null : visit.room_label || null, roundProblem,
    });
  }));
}
// The day's candidates by kind, in the schedule's own order (time, or the round order).
async function chatFlowCandidates(date, signal) {
  const [schedule, people] = await Promise.all([api("hc/schedule", scopeParams({date}), {signal}), chatPeopleMap({signal})]);
  if (!Array.isArray(schedule?.visits)) throw new Error("予定の応答を読み取れませんでした。");
  const visits = schedule.visits.filter(visit => scopeAllowsPatient(visit.patient_id)).map(visit => chatFlowStep(visit, people));
  return {today: visits, mine: hc.actor == null ? null : visits.filter(visit => visit.staffId === hc.actor), people};
}
function chatFlowWhen(step, date) {
  return visitWhen({visit_date: step.visitDate || date, start_time: step.time});
}
function chatFlowLabel(step) {
  return [step.time || "時刻未定", step.name, `患者ID ${step.patientId}`].join("　");
}
// The picker: the three kinds as one switch, each row chosen explicitly. Unopenable rows stay
// listed with the reason, so the day reads in full.
function openChatFlow(opener = document.activeElement) {
  if (chatFlowSheet) {closeChatFlow(); return;}
  const date = siteToday(), sig = chatScopeSig();
  const sheet = el("div", null, "chat-switcher chat-flow", {id: "chat-flow"});
  const panel = el("div", null, "chat-switcher-panel chat-flow-panel", {role: "dialog", "aria-label": "訪問の順にチャットを開く"});
  panel.append(el("h2", "訪問の順にチャットを開く", "chat-switcher-title"),
    el("p", `${longDay(date)}の予定　開くだけでは訪問や確認の記録は付きません。`, "chat-tray-note"));
  const kinds = el("div", null, "chat-feed-views chat-flow-kinds", {role: "group", "aria-label": "候補の種類"});
  const list = el("div", null, "chat-flow-list");
  const status = el("p", null, "chat-tray-hint", {role: "status"});
  const start = el("button", "選んだ患者を順に開く", "button button-primary chat-flow-start", {type: "button", disabled: true});
  const close = el("button", "閉じる", "button chat-switcher-close", {type: "button"});
  const picked = [];   // steps in the order chosen
  sheet.controller = globalThis.AbortController ? new AbortController() : null;
  const signal = sheet.controller?.signal;
  const current = () => chatFlowSheet === sheet && chatScopeSig() === sig;
  const loadingRounds = el("p", "施設の巡回を読み込んでいます…", "state-note", {role: "status"});
  let data = null, kind = "today", roundNotice = null;
  const readRounds = async () => {
    if (!current() || roundNotice === loadingRounds) return;
    if (roundNotice?.contains(document.activeElement)) kinds.querySelector(".active")?.focus({preventScroll: true});
    roundNotice = loadingRounds;
    list.replaceChildren(loadingRounds);
    try {
      const result = await api("hc/rounds", scopeParams({date}), {signal});
      if (!current()) return;
      data.facility = chatFlowRoundSteps(result, data.people);
    } catch (error) {
      if (!current()) return;
      roundNotice = readProblem("施設の巡回を読み込めませんでした。", error, readRounds);
    }
    if (kind === "facility") draw();
  };
  const sync = () => {
    start.disabled = !picked.length;
    start.textContent = picked.length ? `選んだ${picked.length}人を順に開く` : "選んだ患者を順に開く";
    for (const row of list.querySelectorAll(".chat-flow-pick")) {
      const at = picked.findIndex(step => step.visitId === Number(row.dataset.visit));
      row.setAttribute("aria-pressed", String(at >= 0));
      row.classList.toggle("active", at >= 0);
      row.querySelector(".chat-flow-order").textContent = at >= 0 ? String(at + 1) : "";
    }
  };
  const draw = () => {
    for (const button of kinds.children) {
      const on = button.dataset.kind === kind;
      button.classList.toggle("active", on);
      button.setAttribute("aria-pressed", String(on));
    }
    if (!data) return;  // still reading: the list says so
    if (kind === "facility" && !data.facility) {
      if (!roundNotice) return readRounds();
      list.replaceChildren(roundNotice);
      return;
    }
    const rows = data[kind];
    if (rows === null) {
      list.replaceChildren(el("p", "操作者を選ぶと、自分が担当する訪問が出ます。画面上部で操作者を選んでください。", "state-note"));
      return;
    }
    if (!rows.length) {
      const empty = el("p", kind === "facility" ? "今日の施設の巡回はありません。" : "今日の訪問予定はありません。", "state-note");
      const go = el("button", "訪問の予定を開く", "text-button", {type: "button"});
      go.onclick = () => {closeChatFlow({restore: false}); setScreen("visits", {date});};
      list.replaceChildren(empty, go);
      return;
    }
    let place = null;
    const nodes = [];
    for (const step of rows) {
      if (kind === "facility" && step.place !== place) {place = step.place; nodes.push(el("h3", place || "施設", "chat-flow-place"));}
      const problem = chatFlowProblem(step);
      const item = el("div", null, "chat-flow-row" + (problem ? " invalid" : ""));
      const text = el("span", null, "chat-flow-text", el("span", chatFlowLabel(step), "chat-flow-name"),
        el("small", [step.room, step.staff ? `担当 ${step.staff}` : "担当未定", step.kind ? kindLabel(step.kind) : null,
          step.linkKind === "facility_group" ? "施設で共有する部屋" : null]
          .filter(Boolean).join("・"), "chat-flow-sub"));
      if (step.absence) text.append(el("small", absentLabel(step.absence), "chat-flow-caution"));
      if (problem) {
        item.append(el("span", null, "chat-flow-order"), text, el("small", problem, "chat-flow-problem"));
      } else {
        const pick = el("button", null, "chat-flow-pick", {type: "button", "aria-pressed": "false"});
        pick.dataset.visit = String(step.visitId);
        pick.setAttribute("aria-label", `${chatFlowLabel(step)} を選ぶ`);
        pick.append(el("span", "", "chat-flow-order", {"aria-hidden": "true"}), text);
        pick.onclick = () => {
          const at = picked.findIndex(other => other.visitId === step.visitId);
          // Each visit keeps the list it was chosen from: a visit chosen as the operator's stays theirs.
          if (at >= 0) picked.splice(at, 1); else picked.push({...step, from: kind});
          sync();
        };
        item.append(pick);
      }
      nodes.push(item);
    }
    list.replaceChildren(...nodes);
    sync();
  };
  for (const [key, label] of CHAT_FLOW_KINDS) {
    const button = el("button", label, "chat-feed-view", {type: "button"});
    button.dataset.kind = key;
    button.onclick = () => {kind = key; draw();};
    kinds.append(button);
  }
  const read = async () => {
    list.replaceChildren(el("p", "今日の予定を読み込んでいます…", "state-note"));
    try {
      const result = await chatFlowCandidates(date, signal);
      if (chatFlowSheet !== sheet) return;
      if (chatScopeSig() !== sig) {list.replaceChildren(el("p", "範囲が変わりました。閉じて開き直してください。", "state-note")); return;}
      data = result;
      draw();
    } catch (error) {
      if (chatFlowSheet !== sheet) return;
      list.replaceChildren(readProblem("今日の予定を読み込めませんでした。", error, read));
    }
  };
  start.onclick = () => {
    if (chatFlowSheet !== sheet) return;
    const steps = [...picked];
    closeChatFlow({restore: false});
    startChatFlow(steps, {sig, date});
  };
  close.onclick = () => closeChatFlow();
  panel.append(kinds, list, status, el("div", null, "chat-tray-footer", start, close));
  sheet.append(panel);
  sheet.addEventListener("click", event => {if (event.target === sheet) closeChatFlow();});
  sheet.addEventListener("keydown", event => {if (event.key === "Escape") {event.preventDefault?.(); closeChatFlow();}});
  document.body.append(sheet);
  setModal(panel, true);
  sheet.opener = opener;
  chatFlowSheet = sheet;
  draw();
  kinds.querySelector(".active")?.focus({preventScroll: true});
  return read();
}
function closeChatFlow({restore = true} = {}) {
  const sheet = chatFlowSheet;
  if (!sheet) return;
  chatFlowSheet = null;
  sheet.controller?.abort();
  setModal(sheet.querySelector(".chat-flow-panel"), false);
  const opener = sheet.opener;
  sheet.remove();
  if (restore && opener?.isConnected) opener.focus({preventScroll: true});
}
// Each step names the picker's list it was chosen from (from); the flow keeps the operator it was
// started by, so a step chosen under 「自分の担当」 checks the visit is still theirs.
function startChatFlow(steps, {sig, date}) {
  if (!steps.length) return Promise.resolve(false);
  chatFlowEnded = null;
  chatFlow = {sig, date, steps, at: -1, actor: hc.actor ?? null, current: careScopeGuard()};
  return chatFlowGo(0);
}
// Every step checks again before it opens: same scope, the visit still on the day's schedule
// for the same patient and not cancelled, the link still allowed. Only a lost connection permits an explicit retry.
// The step opens only where it was asked for: a reader who left the chat screen (or whose
// button went) while the schedule was read is not pulled back; the flow stops and says why.
async function chatFlowGo(at, {from = null} = {}) {
  const flow = chatFlow;
  if (!flow || !flow.steps[at] || flow.retry?.reading) return false;
  // A retry belongs to this step and column. The bar can be rebuilt when an unrelated column closes.
  if (flow.retry) flow.retry.reading = true;
  const step = flow.steps[at];
  const mode = hc.mode, link = hc.linkRequest, active = chatWorkspace.activeKey;
  const left = () => chatWorkspace.activeKey !== active || (from && !from.isConnected) || hc.mode !== mode || hc.linkRequest !== link || hc.mode !== "chats";
  const end = message => {
    chatFlow = null;
    chatFlowEnded = message;
    syncChatFlowBars({focus: true});
    return false;
  };
  if (!flow.current() || chatScopeSig() !== flow.sig) return end("範囲か操作者が変わったため、訪問の流れを終えました。「訪問の順に開く」から選び直してください。");
  const facility = step.from === "facility";
  let current, member;
  try {
    const params = scopeParams({date: flow.date, view: "chat-step", patient: step.patientId, visit: step.visitId});
    const [schedule, people, rounds] = await Promise.all([api("hc/schedule", params), chatPeopleMap({refresh: true}),
      facility ? api("hc/rounds", scopeParams({date: flow.date})) : null]);
    const visit = (schedule?.visits || []).find(row => row.visit_id === step.visitId);
    const planned = visit?.status === "planned" && Number.isSafeInteger(visit.version) && Number.isFinite(visit.created_at);
    current = visit && chatFlowStep(visit, people, {scheduleRef: planned ? dayVisitRef(visit) : null});
    if (facility && step.roundId != null && visit?.round_id === step.roundId) {
      member = chatFlowRoundSteps(rounds, people).find(row => row.roundId === step.roundId && row.visitId === step.visitId);
    }
  } catch (error) {
    if (chatFlow !== flow) return false;
    const disconnected = workspaceProxyUnavailable(error?.status) ||
      (error?.status == null && (error?.code === "connection_failed" || error?.name === "TimeoutError"));
    if (disconnected && !left() && flow.current() && chatScopeSig() === flow.sig) {
      flow.retry = {at, active, link};
      syncChatFlowBars({focus: true});
      return false;
    }
    return end("予定を確かめられなかったため、訪問の流れを止めました。「訪問の順に開く」から選び直してください。");
  }
  if (chatFlow !== flow) return false;
  if (!flow.current() || chatScopeSig() !== flow.sig) return end("範囲か操作者が変わったため、訪問の流れを終えました。「訪問の順に開く」から選び直してください。");
  if (left()) return end("読み込み中に画面を移ったため、次の患者を開かずに訪問の流れを止めました。「訪問の順に開く」から選び直してください。");
  if (!current || current.patientId !== step.patientId || chatFlowProblem(current) || current.project == null ||
      current.visitDate !== flow.date || (step.project != null && (current.project !== step.project || current.linkKind !== step.linkKind))) {
    return end(`${step.name}（${chatFlowWhen(step, flow.date)}の訪問）の予定が変わったため、訪問の流れを終えました。「訪問の順に開く」から選び直してください。`);
  }
  if (step.from === "mine" && (flow.actor == null || current.staffId !== flow.actor)) {
    return end(`${step.name}（${chatFlowWhen(step, flow.date)}の訪問）の担当が変わったため、「自分の担当」の訪問の流れを終えました。「訪問の順に開く」から選び直してください。`);
  }
  if (facility && (!member || member.patientId !== step.patientId || member.visitDate !== flow.date
      || chatFlowProblem(member) || member.residencyId !== step.residencyId || member.residentUnitId !== step.residentUnitId
      || member.place !== step.place || member.room !== step.room)) {
    const reason = member?.roundProblem || "巡回の予定か入居先が変わりました。";
    return end(`${step.name}（${chatFlowWhen(step, flow.date)}の訪問）を開けません。${reason}「訪問の順に開く」から選び直してください。`);
  }
  // Twenty patient columns already open: the step cannot open its column, so the flow ends in
  // the column the reader is on instead of moving to the feed.
  if (!chatWorkspace.columns.includes(chatKey(current.project)) && chatPatientColumnCount() >= CHAT_PATIENT_COLUMN_LIMIT) {
    return end(`患者の列が${CHAT_PATIENT_COLUMN_LIMIT}人まで開いているため、${step.name}（${chatFlowWhen(step, flow.date)}の訪問）の列を開けませんでした。不要な列を閉じてから、「訪問の順に開く」から選び直してください。`);
  }
  flow.retry = null;
  flow.steps[at] = {...step, ...current};
  flow.at = at;
  if (current.linkKind === "facility_group") {
    chatColumn(chatKey(current.project)).name = null;
    await openOrFocusChatColumn(current.project);
  } else {
    await openOrFocusChatColumn(current.project, {name: current.name});
  }
  syncChatFlowBars();
  return true;
}
function endChatFlow() {
  chatFlow = null;
  chatFlowEnded = null;
  syncChatFlowBars();
  chatFocusHead(chatColumnState.get(chatWorkspace.activeKey));
}
// The bar of the flow sits in the current patient's column: where the visit stands, the
// next patient by name and ID, and the visit's own memo, message and task.
function chatFlowEntryText() {
  return chatFlow ? `訪問の順 ${(chatFlow.retry?.at ?? chatFlow.at) + 1}/${chatFlow.steps.length}` : "訪問の順に開く";
}
function syncChatFlowBars({focus = false} = {}) {
  for (const cs of chatColumnState.values()) cs.el?.querySelector(".chat-flow-bar")?.remove();
  if (chatFlow?.retry && (hc.mode !== "chats" || hc.linkRequest !== chatFlow.retry.link ||
      chatWorkspace.activeKey !== chatFlow.retry.active || !chatFlow.current() || chatScopeSig() !== chatFlow.sig)) chatFlow = null;
  const feedOpen = chatColumnState.get("feed")?.el?.querySelector(".chat-flow-open");
  for (const cs of chatColumnState.values()) for (const node of cs.el?.querySelectorAll(".chat-flow-open") || []) node.textContent = chatFlowEntryText();
  const pending = chatFlow?.retry;
  if (pending || (!chatFlow && chatFlowEnded)) {
    // An ended flow says why where the reader is looking (the selected column, which stays
    // shown when the feed is folded, a column is maximized or the phone shows one column).
    const cs = chatColumnState.get(chatWorkspace.activeKey);
    if (!cs?.el) return;
    const bar = el("section", null, "chat-flow-bar chat-flow-ended", {"aria-label": "訪問の流れ"});
    const repick = el("button", "選び直す", pending ? "text-button chat-flow-repick" : "button button-primary chat-flow-repick", {type: "button", "aria-haspopup": "dialog"});
    // Closing the picker returns to 「訪問の順に開く」 when the feed is shown, else to this column's head
    // (a folded feed, a maximized column or the phone's single column hide the feed's button).
    const feedCs = chatColumnState.get("feed");
    repick.onclick = () => {
      chatFlow = null;
      chatFlowEnded = null;
      syncChatFlowBars();
      openChatFlow(feedOpen && feedCs && chatColumnShown(feedCs) ? feedOpen : cs.headEls?.title || null);
    };
    const dismiss = el("button", "閉じる", "text-button chat-flow-dismiss", {type: "button"});
    dismiss.onclick = () => endChatFlow();
    const moves = el("div", null, "chat-flow-moves");
    if (pending) {
      const retry = el("button", pending.reading ? "読み込み中…" : "もう一度確かめる", "button button-primary chat-flow-retry", {type: "button"});
      if (pending.reading) {
        retry.setAttribute("aria-busy", "true");
        retry.setAttribute("aria-disabled", "true");
      }
      bindReadButton(retry, () => chatFlowGo(pending.at), () =>
        retry.isConnected && chatFlow?.retry === pending && pending.active === chatWorkspace.activeKey &&
        hc.mode === "chats" && pending.link === hc.linkRequest);
      moves.append(retry);
    }
    moves.append(repick, dismiss);
    const reason = pending ? `${pending.at + 1}人目の予定を確認できませんでした。` : chatFlowEnded;
    bar.append(el("p", reason, "chat-flow-reason", {role: "status"}), moves);
    cs.el.querySelector(".chat-col-head").after(bar);
    if (focus && hc.mode === "chats") moves.firstElementChild.focus({preventScroll: true});
    return;
  }
  const step = chatFlow?.steps[chatFlow.at];
  if (!step) return;
  const cs = chatColumnState.get(chatKey(step.project));
  if (!cs?.el) return;
  const bar = el("section", null, "chat-flow-bar", {"aria-label": "訪問の流れ"});
  bar.append(el("p", null, "chat-flow-where", el("strong", `訪問 ${chatFlow.at + 1}/${chatFlow.steps.length}`),
    el("span", chatFlowWhen(step, chatFlow.date))));
  // A facility's shared room holds several residents: the bar says whose visit this is (the
  // column heading keeps the room's own name).
  if (step.linkKind === "facility_group") bar.append(el("p", `${step.name}さんの訪問`, "chat-flow-whose"));
  const actions = el("div", null, "chat-flow-actions");
  const memo = el("button", "訪問メモを開く", "text-button chat-flow-memo", {type: "button"});
  memo.title = `${step.name} の「訪問・業務」を開きます。${chatFlowWhen(step, chatFlow.date)}の訪問の行でメモを${canWriteNonclinical() ? "書けます" : "確認できます"}`;
  // The lead names the visit itself (its ID and day): the tab opens on that day with that visit's row
  // open, also when the patient has two visits that day (#1070).
  memo.onclick = () => {
    chatFlow.back = ".chat-flow-memo";
    setScreen("patients", {patient: step.patientId, tab: "visits", section: {visit: step.visitId, date: step.visitDate || chatFlow.date}});
  };
  actions.append(memo);
  if (typeof notifEnabled === "function" && notifEnabled()) {
    const context = `${chatFlowWhen(step, chatFlow.date)}の訪問`;
    const message = el("button", "事業所内に連絡", "text-button chat-flow-message", {type: "button"});
    message.title = "事業所内の連絡です。MCSには送りません。";
    message.onclick = () => openQuickMessageDialog({patientId: step.patientId, patientName: step.name, contextNote: context});
    const task = el("button", "タスクを作る", "text-button chat-flow-task", {type: "button"});
    task.onclick = () => openVisitTaskDialog({patient_id: step.patientId, patient_name: step.name, visit_date: step.visitDate || chatFlow.date,
      visit_id: step.visitId, status: step.status, start_time: step.time, kind: step.kind});
    actions.append(message, task);
  }
  bar.append(actions);
  const nextStep = chatFlow.steps[chatFlow.at + 1];
  const moves = el("div", null, "chat-flow-moves");
  if (nextStep) {
    const next = el("button", null, "button button-primary chat-flow-next", {type: "button"});
    next.append(el("span", "次の患者へ"), el("small", `${nextStep.name}（患者ID ${nextStep.patientId}）`));
    next.onclick = () => {
      if (next.disabled) return;
      next.disabled = true;
      return chatFlowGo(chatFlow.at + 1, {from: next});
    };
    moves.append(next);
  } else moves.append(el("span", "選んだ患者はこれで最後です。", "chat-flow-last"));
  const schedule = el("button", "訪問の予定へ", "text-button chat-flow-schedule", {type: "button"});
  schedule.onclick = () => {
    if (!chatFlow?.current() || chatFlow.steps[chatFlow.at] !== step || !schedule.isConnected) return;
    chatFlow.back = ".chat-flow-schedule";
    const {date, current} = chatFlow;
    const chatVisitTarget = step.scheduleRef && {date, current, next: step.scheduleRef, source: "chat"};
    setScreen("visits", {date, chatVisitTarget});
  };
  const stop = el("button", "訪問の流れを終える", "text-button chat-flow-end", {type: "button"});
  stop.onclick = () => endChatFlow();
  moves.append(schedule, stop);
  bar.append(moves);
  cs.el.querySelector(".chat-col-head").after(bar);
  // Coming back from the memo lands on the control the reader left from.
  if (chatFlow.back && hc.mode === "chats") {
    bar.querySelector(chatFlow.back)?.focus({preventScroll: true});
    chatFlow.back = null;
  }
}
// From the schedule, the rounds and the residents: open this ledger patient's chat. A patient
// without an allowed MCS link says why beside the button instead of opening anything.
let chatOpenTurn = 0;
function chatPatientInfoButton(cs, note) {
  const button = el("button", "患者情報", "chip chip-link chat-patient-info", {type: "button"});
  let lookup = null;
  cs.clearPatientLookup = () => {
    lookup = null;
    note.textContent = "";
    button.disabled = false;
  };
  button.onclick = async () => {
    if (button.disabled || !scopeAllowsProject(cs.project)) return;
    note.textContent = "";
    const turn = ++chatOpenTurn, scope = chatScopeSig(), project = cs.project, request = hc.linkRequest;
    const detail = state.detailRequest;
    lookup = turn;
    const current = () => lookup === turn && turn === chatOpenTurn && detail === state.detailRequest && button.isConnected && chatColumnShown(cs) &&
      request === hc.linkRequest && chatScopeSig() === scope && cs.project === project && scopeAllowsProject(project);
    button.disabled = true;
    try {
      const data = await linkedPatientHeader(project);
      if (!current()) return;
      if (data.kind === "facility_group") {
        note.textContent = "施設の共有部屋です。患者一覧から入居者を選んでください。";
        return;
      }
      const id = data.patient?.patient_id;
      if (data.kind !== "patient_room" || !Number.isSafeInteger(id) || id < 1 || !scopeAllowsPatient(id)) {
        note.textContent = "患者との対応付けを確認できません。";
        return;
      }
      await openPatient(id);
    } catch {
      if (current()) note.textContent = "患者情報を開けません。もう一度お試しください。";
    } finally {if (lookup === turn) button.disabled = false;}
  };
  return button;
}
function chatOpenButton(patientId, name, feedbackParent = null) {
  const wrap = el("span", null, "chat-open-from");
  const button = el("button", null, "text-button chat-open-chat", {type: "button"});
  button.append(icon("chat"), el("span", "チャットを開く"));
  button.setAttribute("aria-label", `${ledgerIdentity(name, patientId)} のチャットを開く`);
  const note = el("small", null, "chat-open-note", {role: "status"});
  button.onclick = async () => {
    note.textContent = "";
    // Only the latest choice may navigate, and a link can change without a new MCS snapshot.
    const turn = ++chatOpenTurn, mode = hc.mode, request = hc.linkRequest, scope = chatScopeSig();
    const current = () => turn === chatOpenTurn && button.isConnected && hc.mode === mode &&
      hc.linkRequest === request && chatScopeSig() === scope;
    // A late reply must not interrupt work on the same screen (such as entering a task).
    const from = document.activeElement, area = scroller(), top = area.scrollTop;
    const waiting = () => chatReaderStayed(from) && scroller() === area && Math.abs(area.scrollTop - top) < 2;
    const explain = text => {
      const follow = waiting();
      preserveFollowing(scroller(), feedbackParent?.nextElementSibling, () => {note.textContent = text;});
      if (follow) note.scrollIntoView({block: "nearest", inline: "nearest"});
    };
    try {
      const link = (await chatPeopleMap({refresh: true})).get(patientId) || {project: null, state: "missing"};
      if (!current()) return;
      const problem = chatFlowProblem({patientId, project: link.project, state: link.state});
      if (problem) return explain(problem);
      if (waiting()) await setScreen("chats", {project: link.project});
    } catch {
      if (current()) explain("連携を確かめられませんでした。もう一度押してください。");
    }
  };
  wrap.append(button);
  // In a row of shortcuts, an explanation must not move the buttons under the pointer.
  (feedbackParent || wrap).append(note);
  return wrap;
}

function updateChatMobileBar() {
  // On mobile the column head doubles as the switcher affordance; nothing else is needed.
  if (!mobileColumns()) closeChatSwitcher();
}

// ---------- heading ----------
function updateChatHeading() {
  if (hc.mode !== "chats") return;
  const count = chatWorkspace.columns.length - 1;
  const scope = hc.enabled && hc.scope !== "all" ? "選択範囲内" : "";
  shell.heading("MCSチャット", [scope, !mobileColumns() && count && `患者の列 ${count}件`].filter(Boolean).join(" · "));
}

// syncChatArrangement places this button beside the feed controls or after the patient columns.
function chatDeckInvite(deck) {
  const invite = el("div", null, "chat-invite");
  const open = el("button", "患者の列を追加", "text-button", {type: "button", title: "一覧から患者を選ぶ"});
  open.prepend(icon("patients"));
  open.onclick = () => {
    shell.openList(true);
    $("patient-search")?.focus({preventScroll: true});
  };
  invite.append(open);
  deck.append(invite);
}

// ---------- screen ----------
async function showChats(options = {}) {
  sectionReads.context.cancel(); clearTimeline();
  $("patient-context").replaceChildren(); $("panel-view").replaceChildren();
  $("panel-view").hidden = true; $("timeline").hidden = false; $("timeline-status").hidden = true;
  $("timeline-tools").hidden = true;
  state.project = null;
  // A hash restore names its columns exactly; in-app navigation keeps the session's deck.
  const restored = options.cols ? options.cols.map(project => chatKey(project)) : null;
  // A link names its columns exactly: a column it leaves out is forgotten as a closed one is (#1062).
  // The patient the link opens (project) is named by it too.
  if (restored) {
    const named = new Set([...restored, ...(options.project != null ? [chatKey(options.project)] : [])]);
    for (const key of [...chatColumnState.keys()]) if (!named.has(key)) chatForgetColumn(key);
  }
  const keys = restored ?? [...chatWorkspace.columns];
  if (!keys.includes("feed")) keys.unshift("feed");
  const capped = chatCapColumns(keys);
  // A column the limit leaves out is not opened, so nothing of it is kept either.
  for (const key of keys) if (!capped.keys.includes(key)) chatForgetColumn(key);
  // Pinned columns sit right after the feed whatever order a link lists them in (#1072).
  const pinned = key => key !== "feed" && Boolean(chatColumnState.get(key)?.pinned);
  chatWorkspace.columns = [...capped.keys.filter(key => key === "feed"), ...capped.keys.filter(pinned),
    ...capped.keys.filter(key => key !== "feed" && !pinned(key))];
  state.chatCols = chatColsOrder();
  if (!chatWorkspace.columns.includes(chatWorkspace.activeKey)) chatWorkspace.activeKey = "feed";
  const deck = $("timeline");
  const deckLeft = chatWorkspace.deckLeft;  // emptying the deck reports a scroll to 0
  deck.replaceChildren();
  // Unmount column elements without discarding their state: items, the reading anchor and
  // expansions are reapplied as each column remounts. Visibility is re-learned per mount.
  chatUnwatchAll();
  for (const cs of chatColumnState.values()) {cs.el = null; cs.postsEl = null; cs.headEls = null; cs.near = false; cs.inView = false;}
  // A scope, operator or generation change since the deck was last shown forgets what it
  // must before anything remounts; columns the scope excludes then close.
  chatCheckEpoch();
  if (capped.omitted) {
    chatWorkspace.notice = `患者の列は${CHAT_PATIENT_COLUMN_LIMIT}人までです。リンクの${capped.omitted}件は開きませんでした。`;
    chatWorkspace.feedCollapsed = false;
  }
  const sig = chatScopeSig();
  const outside = [];
  for (const key of [...chatWorkspace.columns]) {
    const cs = chatColumn(key);
    if (!cs.feed && cs.project != null && !scopeAllowsProject(cs.project)) {
      chatWorkspace.columns.splice(chatWorkspace.columns.indexOf(key), 1);
      outside.push(cs.project);
      chatForgetColumn(key);
      if (chatWorkspace.activeKey === key) chatWorkspace.activeKey = "feed";
      continue;
    }
    // A read still out under the previous scope is cancelled; the column reads again once mounted.
    if (cs.loading && cs.readScope && cs.readScope !== sig) chatCancelRead(cs);
    if (cs.loaded && cs.scopeSig && cs.scopeSig !== sig) chatResetWindow(cs);
  }
  // Columns the scope does not allow close; the feed says how many and which (#1062).
  if (outside.length) {
    chatWorkspace.notice = [chatWorkspace.notice, `閲覧範囲の外のため、${outside.length}件の列を閉じました（MCS ID ${outside.join("・")}）。`]
      .filter(Boolean).join(" ");
    chatWorkspace.feedCollapsed = false;
  }
  // The initial selection: an allowed explicit patient link, else the session's selection
  // while it is still open, else the feed.
  // An explicit patient (a link, the schedule's 「チャットを開く」) opens its column when needed.
  // The inbox shortcut targets the feed even when a patient column was active.
  let revealColumn = false;
  if (options.showFeed) {
    chatWorkspace.activeKey = "feed";
    chatWorkspace.feedCollapsed = false;
    revealColumn = true;
  }
  if (options.project != null && scopeAllowsProject(options.project)) {
    const key = chatKey(options.project);
    if (!chatWorkspace.columns.includes(key) && chatPatientColumnCount() < CHAT_PATIENT_COLUMN_LIMIT) chatWorkspace.columns.push(key);
    if (chatWorkspace.columns.includes(key)) {
      chatWorkspace.activeKey = key;
      revealColumn = true;
    } else {
      chatForgetColumn(key);
      chatWorkspace.notice = `患者の列は${CHAT_PATIENT_COLUMN_LIMIT}人までです。不要な列を閉じてから開いてください。`;
      chatWorkspace.feedCollapsed = false;
    }
  }
  // The hash names the columns that are open now: after the scope closed some, before any mounts.
  state.chatCols = chatColsOrder();
  updateChatHeading();
  writeScreenHash({cols: state.chatCols.length ? state.chatCols.join(",") : null, project: null});
  for (const key of chatWorkspace.columns) mountChatColumn(deck, chatColumn(key), {render: false});
  chatDeckInvite(deck);
  syncChatRows({renderFeed: false});
  syncChatMobileVisibility();
  for (const key of chatWorkspace.columns) {
    const cs = chatColumn(key);
    if ((cs.items.length || cs.loaded) && cs.postsEl) renderChatPosts(cs);
  }
  // The deck's horizontal position comes back with it.
  if (!deck.chatScrollWatch) {
    deck.chatScrollWatch = true;
    deck.addEventListener("scroll", () => {if (hc.mode === "chats") chatWorkspace.deckLeft = deck.scrollLeft;}, {passive: true});
  }
  deck.scrollLeft = chatWorkspace.deckLeft = deckLeft;
  setActiveChatColumn(chatWorkspace.activeKey, {scroll: revealColumn});
  syncChatArrangement();
  syncChatOpenList();
  syncChatFlowBars();
}

// Crossing the phone breakpoint changes which columns are shown, so it changes what reads.
chatMobile?.addEventListener?.("change", () => {
  if (hc.mode !== "chats") return;
  const current = chatColumnState.get(chatWorkspace.activeKey), phone = current?.filterEls?.expand;
  const active = document.activeElement;
  const mobile = mobileColumns(), board = $("board-expand");
  const move = phone && active === (mobile ? board : phone);
  const list = current?.feed && active === (mobile ? $("patients-toggle") : current.el?.querySelector(".chat-feed-list"));
  const refresh = current?.feed && active === (mobile ? $("refresh") : current.filterEls?.refresh);
  if (mobile) shell.setReading?.(false);
  updateChatHeading();
  syncChatMobileVisibility();
  if (move) (mobile ? phone : board).focus({preventScroll: true});
  else if (list) restoreFocus(current.el?.querySelector(".chat-feed-list"), $("patients-toggle"));
  else if (refresh) restoreFocus(current.filterEls?.refresh, $("refresh"));
  chatDropHiddenReads();
  for (const key of chatWorkspace.columns) chatEnsureRead(chatColumn(key));
});

hcScreens.register("chats", {
  label: "MCSチャット",
  order: 10,
  show: options => showChats(options),
  available: () => true,
  listKind: "mcs",
});
state.onSnapshotAdopted = () => chatCheckEpoch();
state.onRefreshPublishedChat = () => refreshPublishedChat();
state.onChatRetryFailedVisible = () => chatRetryFailedVisible();
state.onFocusChatHeading = () => {
  const column = chatColumnState.get(chatWorkspace.activeKey);
  if (!column?.headEls?.title || !chatColumnShown(column) || column.el.inert) return false;
  chatFocusHead(column);
  return true;
};
hcNav.chatCheckEpoch = () => chatCheckEpoch();
hcNav.chatDropHiddenReads = () => chatDropHiddenReads();
hcNav.syncChatMobileVisibility = () => syncChatMobileVisibility();
