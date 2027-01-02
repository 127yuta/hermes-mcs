"use strict";
// The two work lists share paging, selection, and keyboard behaviour. Only the selected
// row needs a full conversation, checklist, staff controls or editable fields.
function feedSearch(label, fields, key, run, canChange) {
  const input = el("input", null, "", {
    type: "search", maxlength: "120", autocomplete: "off", value: collabState[key],
    placeholder: label, enterkeyhint: "search", title: fields, "aria-label": label + "（" + fields + "）",
  });
  const form = el("form", null, "collab-search-form", {role: "search"},
    input, el("button", null, "button", {type: "submit", "aria-label": "検索"}, icon("search")));
  // Enter can follow the debounce while the same read is still in flight.
  // A different filter, refresh or tab immediately retires that read.
  let pending = null;
  async function search() {
    const result = run();
    const current = collabListReads.follow();
    pending = current;
    try {return await result;}
    finally {if (pending === current) pending = null;}
  }
  const flush = bindDebouncedSearch(input, () => collabState[key], value => {
    if (!canChange()) {input.value = collabState[key]; return;}
    collabState[key] = value;
    return search();
  });
  form.onsubmit = event => {
    event.preventDefault();
    if (event.isComposing || flush.composing()) return;
    if (input.value.trim() !== collabState[key]) return flush();
    if (!pending?.() && canChange()) return search();
  };
  function clear() {
    if (flush.composing()) return;
    input.value = "";
    flush();
    input.focus();
  }
  return {form, input, clear};
}

function feedControls(isTask, composer, change, canChange = () => true, patient = null) {
  const state = collabState;
  const defaultView = patient ? "all" : "mine";
  const query = isTask ? "taskQuery" : "msgQuery";
  const search = feedSearch(isTask ? "タスクを検索" : "連絡を検索",
    isTask ? "タスク名・詳細・手順・患者名・担当者" : "件名・本文・返信・患者名", query, reload, canChange);
  const filters = el("div", null, "feed-filters", {role: "group", "aria-label": "絞り込み"});
  const actions = el("div", null, "feed-options");
  const view = el("span", null, "feed-current-view");
  const applied = el("span", null, "feed-applied");
  const result = el("span", null, "feed-result", {role: "status"});
  const deadlines = el("span", null, "feed-deadlines", {hidden: true});
  const switches = [], counters = new Map();
  function reload() {
    sync();
    return change();
  }
  function applyFilter(key, value) {
    if (!canChange()) {sync(); return;}
    state[key] = value;
    if (isTask) reconcileTaskFilters(key, value);
    reload();
  }
  function reconcileTaskFilters(key, value) {
    // The API intersects presets with individual fields. The latest choice wins
    // when two of them are mutually exclusive, regardless of selection order.
    const {taskView, taskStatus, taskDueBucket} = state;
    if (["mine", "unassigned"].includes(taskView)) {
      if (key === "taskView") state.taskAssignee = "";
      if (key === "taskAssignee" && value) state.taskView = "all";
    }
    const byDate = taskView === "overdue" || taskView === "due_today";
    const requiresActive = ["overdue", "today", "this_week"].includes(taskDueBucket);
    if (!["active", "open", "in_progress"].includes(taskStatus)) {
      if (key === "taskStatus") {
        if (byDate) state.taskView = "all";
        if (requiresActive) state.taskDueBucket = "";
      } else if (byDate || requiresActive) state.taskStatus = "active";
    }
    if (byDate && (taskDueBucket === "none" || taskDueBucket === (taskView === "overdue" ? "today" : "overdue"))) {
      if (key === "taskView") state.taskDueBucket = "";
      if (key === "taskDueBucket") state.taskView = "all";
    }
  }
  function addChoice(parent, key, label, value = null, count = null) {
    const button = el("button", null, "chip", {type: "button"});
    if (key.endsWith("BookmarkedOnly")) button.append(icon("bookmark"));
    button.append(el("span", label));
    const active = () => value == null ? state[key] : state[key] === value;
    if (count) {
      const badge = el("span", null, "feed-count");
      counters.set(count, badge);
      button.append(badge);
    }
    switches.push(labels => {
      button.className = active() ? "chip chip-info" : "chip chip-muted";
      button.setAttribute("aria-pressed", String(active()));
      if (key === "taskView" && active()) view.textContent = label;
      else if (key !== "taskScopeOnly" && active() && value !== "") labels.push(label);
    });
    button.onclick = () => {
      if (value != null && active()) return;
      applyFilter(key, value == null ? !state[key] : value);
    };
    parent.append(button);
    return button;
  }
  const status = el("select", null, "feed-status", {"aria-label": "タスクの状態"},
    new Option("未完了", "active"), new Option("未着手", "open"), new Option("進行中", "in_progress"),
    new Option("完了済み", "done"), new Option("取消済み", "cancelled"), new Option("すべての状態", "all"));
  const assignee = el("select", null, "feed-status", {"aria-label": "担当者で絞り込む"},
    new Option("すべての担当", ""), new Option("未割当", "unassigned"),
    ...collabStaff().map(({id, label}) => new Option(label + (id === hc.actor ? "（自分）" : ""), String(id))));
  const priority = el("select", null, "feed-status", {"aria-label": "優先度で絞り込む"},
    new Option("すべての優先度", ""),
    ...Object.entries(TASK_PRIORITIES).map(([k, v]) => new Option("優先度: " + v, k)));
  const dueBucket = el("select", null, "feed-status", {"aria-label": "期限で絞り込む"},
    new Option("すべての期限", ""), new Option("期限超過", "overdue"), new Option("今日", "today"),
    new Option("今日から7日間", "this_week"), new Option("期限なし", "none"));
  const sort = el("select", null, "feed-status", {"aria-label": "並び順"},
    new Option("おすすめ順", "default"), new Option("期限順", "due"),
    new Option("優先度順", "priority"), new Option("更新順", "updated"));
  const fields = isTask ? [
    [status, "taskStatus", "active"], [assignee, "taskAssignee", ""],
    [priority, "taskPriority", ""], [dueBucket, "taskDueBucket", ""], [sort, "taskSort", "default"],
  ] : [];
  let scopeBtn = null;
  if (isTask) {
    for (const [value, label, count] of [
      ["mine", "自分の担当", "mine_open"], ["created", "自分が依頼"], ["unassigned", "未割当", "unassigned_open"],
      ["overdue", "期限超過", "overdue"], ["due_today", "本日締切", "due_today"], ["all", "すべて", "total_open"],
    ]) addChoice(filters, "taskView", label, value, count);
    addChoice(actions, "taskBookmarkedOnly", "しおり");
    scopeBtn = addChoice(actions, "taskScopeOnly", "現在の患者の範囲で絞る");
    for (const [control, key] of fields) {
      control.onchange = () => applyFilter(key, control.value);
      actions.append(control);
    }
  } else {
    for (const [value, label] of [["", "すべて"], ...Object.entries(MSG_CHANNELS)]) {
      addChoice(filters, "msgChannel", label, value);
    }
    addChoice(actions, "msgMentionsOnly", "自分宛て");
    addChoice(actions, "msgUnackedOnly", "未確認");
    addChoice(actions, "msgUnresolvedOnly", "未解決");
    addChoice(actions, "msgBookmarkedOnly", "しおり");
  }
  const reset = el("button", null, "feed-reset text-button", {type: "button"}, icon("close"), el("span", "解除"));
  reset.setAttribute("aria-label", !isTask ? "絞り込みを解除"
    : patient ? "絞り込みを解除してこの患者の未完了タスクに戻す" : "絞り込みを解除して自分の未完了タスクに戻す");
  reset.onclick = () => {
    if (!canChange()) return;
    if (isTask) resetTaskFilters(defaultView);
    else resetMessageFilters();
    search.input.value = "";
    reload();
    search.input.focus({preventScroll: true});
  };
  const activeScope = el("span", null, "chip chip-info feed-applied-scope", {hidden: true});
  function sync() {
    const labels = [];
    for (const update of switches) update(labels);
    for (const [control, key, initial] of fields) {
      control.value = state[key];
      if (state[key] !== initial) {
        const option = [...control.children].find(item => item.value === state[key]);
        let prefix = "";
        if (control === assignee && state[key] !== "unassigned") prefix = "担当 ";
        if (control === dueBucket && ["today", "this_week"].includes(state[key])) prefix = "期限 ";
        labels.push(prefix + (option?.textContent || "指定あり"));
      }
    }
    if (scopeBtn) scopeBtn.hidden = !hc.scope || hc.scope === "all";
    activeScope.hidden = !(isTask && state.taskScopeOnly && hc.scope && hc.scope !== "all");
    activeScope.textContent = activeScope.hidden ? "" : $("board-scope").textContent || "現在の患者の範囲";
    reset.hidden = !labels.length && !state[query] && activeScope.hidden && (!isTask || state.taskView === defaultView);
    applied.textContent = labels.join("・");
    applied.hidden = !labels.length;
    setBoardToolsActive(tools, !reset.hidden);
  }
  function showResults(count, more) {
    result.textContent = count == null || reset.hidden ? "" : count + "件" + (more ? "以上" : "");
  }
  function emptyAction() {
    if (state[query]) return el("button", "検索語を消す", "text-button", {type: "button", onclick: search.clear});
    if (!isTask && reset.hidden) return null;
    return el("button", "絞り込みを見直す", "text-button", {type: "button", onclick: () => {
      tools.open = true;
      tools.querySelector("summary").focus();
    }});
  }
  function showCounts(counts, params = {}) {
    // Like the counts in the menu these precede text search and bookmarks.
    const due = [];
    for (const [key, badge] of counters) {
      // These are totals of open work, independent of text search or the bookmark filter.
      const value = counts?.[key];
      badge.hidden = value == null || state.taskStatus !== "active";
      badge.textContent = value == null ? "" : String(value);
      badge.setAttribute("aria-label", "未完了 " + badge.textContent + "件");
      badge.classList.toggle("is-late", key === "overdue" && value > 0);
      if (!badge.hidden && value > 0 && (key === "overdue" || key === "due_today")) {
        due.push((key === "overdue" ? "期限超過 " : "本日締切 ") + value);
      }
    }
    deadlines.hidden = !due.length;
    const population = params.patient ? "この患者" : params.scope && params.scope !== "all" ? "範囲内" : "全体";
    deadlines.textContent = due.length ? population + "の未完了　" + due.join("・") : "";
  }
  const help = isTask
    ? actionHelp("タスクの絞り込み", "ボタンの数字は、検索や個別の条件で絞る前の未完了件数です。タスク名・詳細・手順・患者名・担当者を検索できます。")
    : actionHelp("事業所内連絡の絞り込み", "件名・本文・返信・患者名を検索できます。未確認や未解決などの条件も組み合わせられます。開くだけでは確認済みになりません。");
  const tools = boardTools("絞込み", help, filters, actions);
  const groups = el("div", null, "feed-groups");
  if (isTask) groups.append(view);
  groups.append(tools, activeScope, reset, applied, result);
  if (isTask) groups.append(deadlines);
  sync();
  return {bar: el("div", null, "feed-controls", composer, search.form, groups), showCounts, showResults, emptyAction};
}

function taskFeedScope(params) {
  return collabState.taskScopeOnly && hc.scope && hc.scope !== "all" ? scopeParams(params) : params;
}

function feedQuery(isTask) {
  const s = collabState;
  if (isTask) {
    const params = {
      view: s.taskView, status: s.taskStatus,
      assignee: s.taskAssignee || null, priority: s.taskPriority || null,
      due_bucket: s.taskDueBucket || null, sort: s.taskSort !== "default" ? s.taskSort : null,
      bookmarked: s.taskBookmarkedOnly ? "1" : null, q: s.taskQuery,
    };
    return taskFeedScope(params);
  }
  return {channel: s.msgChannel, limit: 30, q: s.msgQuery, mentions: s.msgMentionsOnly ? "1" : null,
    unacked: s.msgUnackedOnly ? "1" : null, unresolved: s.msgUnresolvedOnly ? "1" : null,
    bookmarked: s.msgBookmarkedOnly ? "1" : null};
}

function feedIdentity(cls, name, label) {
  // Ellipsize long names only. The distinguishing ID stays visible in a narrow row.
  if (!name || !label?.startsWith(name) || label === name) return el("span", label, cls);
  return el("span", null, cls + " feed-identity", {title: label},
    el("span", name), el("span", label.slice(name.length)));
}

function feedRowContent(item, isTask, staffName) {
  const time = isTask ? item.due_date ? dayLabel(item.due_date) + (item.due_time ? " " + item.due_time : "") : ""
    : notifTime(item.updated_at || item.created_at);
  const author = isTask ? staffName(item.assignee_staff_id, item.assignee_name) || "未割当"
    : staffName(item.author_staff_id, item.author_name);
  const meta = el("span", null, "feed-row-meta");
  const info = el("span", null, "feed-row-info");
  if (item.pinned) meta.append(el("span", null, "feed-symbol", icon("pin"), el("span", "ピン留め", "sr-only")));
  if (item.bookmarked) meta.append(el("span", null, "feed-symbol", icon("bookmark"), el("span", "しおり", "sr-only")));
  if (isTask) {
    if (item.overdue) meta.append(chip("期限超過", "warn"));
    else if (item.due_today) meta.append(chip("本日締切", "planned"));
    if (item.priority === "urgent" || item.priority === "high") meta.append(chip(TASK_PRIORITIES[item.priority], "warn"));
    info.append(el("span", TASK_STATUSES[item.status]));
    if (item.checklist_total === null) info.append(el("span", "手順を読めません", "feed-alert"));
    else if (item.checklist_total) {
      const steps = item.checklist_done == null ? item.checklist_total + "件" : item.checklist_done + "/" + item.checklist_total;
      info.append(el("span", "手順 " + steps));
    }
  } else {
    if (item.priority && item.priority !== "normal") meta.append(chip(MSG_PRIORITIES[item.priority], "warn"));
    if (item.channel === "direct") meta.append(chip("個別", "planned"));
    if (item.needs_resolution && !item.resolved) meta.append(chip("未解決", "warn"));
    if (item.mentioned_me) info.append(el("span", "自分宛て", "feed-alert"));
    if (!item.acked_by_me && item.author_staff_id !== hc.actor) info.append(el("span", "未確認", "feed-pending"));
    if (!item.patient_name && item.channel !== "direct") info.append(el("span", MSG_CHANNELS[item.channel]));
  }
  meta.append(feedIdentity("feed-author", isTask ? item.assignee_name : item.author_name, author));
  if (time) meta.append(el("span", time, "feed-time"));
  if (item.patient_name) info.append(feedIdentity("feed-patient", item.patient_name,
    ledgerIdentity(item.patient_name, item.patient_id)));
  const replies = isTask ? item.comments?.length ?? item.comment_count : item.replies?.length ?? item.reply_count;
  if (replies) info.append(el("span", (isTask ? "メモ " : "返信 ") + replies, "feed-replies"));
  const subject = item.title || item.body || item.detail;
  const heading = el("span", null, "feed-heading", el("strong", subject, "feed-subject"));
  const preview = isTask ? item.detail : item.body;
  if (item.title && preview) heading.append(el("span", preview.replace(/\s+/g, " ").trim().slice(0, 100), "feed-snippet"));
  const lines = [meta, heading, info];
  if (isTask && item.visit) lines.push(el("span", null, "feed-row-info",
    el("span", taskVisitLabel(item.visit, true), item.visit.status === "cancelled" ? "feed-alert" : "",
      {title: taskVisitLabel(item.visit)})));
  return lines;
}

function mountCollabFeed(container, section, patient = null, screenSignal = null) {
  const isTask = section === "tasks";
  const kind = isTask ? "task" : "message";
  const label = isTask ? "タスク" : "事業所内連絡";
  const actor = hc.actor;
  const itemId = item => item[kind + "_id"];
  // A patient filter belongs to this screen and operator only. Never put names in route history.
  const inScope = row => !patient || row?.patient_id === patient.patient_id;
  const filtersMatch = isTask ? taskMatchesActiveFilters : messageMatchesActiveFilters;
  const matches = item => inScope(item) && filtersMatch(item);
  const list = el("div", null, "collab-list");
  const index = el("div", null, "feed-index", {role: "group", "aria-label": label + "一覧"});
  const notice = el("div", null, "feed-notice", {role: "status"});
  const moreNotice = el("div", null, "feed-notice feed-more-notice", {role: "status"});
  const back = el("button", null, "text-button feed-back", {type: "button", "aria-keyshortcuts": "Escape"},
    icon("list"), el("span", "一覧に戻る"));
  const earlier = el("button", null, "text-button feed-prev", {type: "button"}, icon("chevron"), el("span", "前へ"));
  const later = el("button", null, "text-button feed-next", {type: "button"}, el("span", "次へ"), icon("chevron"));
  const position = el("span", "", "feed-position", {"aria-live": "polite"});
  const context = el("div", null, "feed-context");
  const cardHost = el("div", null, "feed-card");
  const detail = el("section", null, "feed-detail",
    {"aria-label": label + "の詳細", tabIndex: -1},
    el("div", null, "feed-paging", back, context, position, earlier, later), cardHost);
  const rows = new Map();
  // Display order may start with a notification target. Track the paged order
  // independently, including that target once it appears in a regular page.
  const pagedIds = new Set();
  let selection = null, before = null, nextButton = null, returnTop = 0;
  let expanded = false, pendingOrderRefresh = false;
  const staffName = collabStaffNames();
  let countRequest = 0;
  const sameTab = () => hc.actor === actor && collabState.tab === section;
  const active = () => !screenSignal?.aborted && list.isConnected && sameTab();
  function setTarget(id) {
    if (id === collabState.focusId) return;
    collabState.focusId = id;
    writeScreenHash();
  }
  const onCreated = item => {
    if (!active() || !canChange()) return;
    setTarget(null);
    load({reset: true, created: item && itemId(item)});
  };
  const composer = patient ? patientComposeAction(isTask, patient, onCreated) : buildComposer(kind, {onCreated});
  const controls = feedControls(isTask, composer, () => {
    if (!active()) return;
    setTarget(null);
    return load({reset: true});
  }, canChange, patient);
  if (patient) {
    const name = ledgerIdentity(patient.name, patient.patient_id);
    const release = el("button", null, "chip chip-info feed-scope", {
      type: "button", "aria-label": name + " の絞り込みを解除", title: "この患者の絞り込みを解除",
      onclick: () => {
        if (!active()) return;
        setScreen("collab", {section, focusTab: true});
      },
    }, icon("patients"), el("span", name), icon("close"));
    controls.bar.querySelector(".feed-groups").prepend(release);
  }
  const draftKey = id => actor + "/" + kind + "/" + id;
  const drafts = collabState.entryDrafts;
  const openThreads = new Map();
  const stepDrafts = new Map();

  function rememberEntry() {
    if (!selection) return;
    const field = cardHost.querySelector(".collab-reply-form")?.querySelector("textarea");
    const thread = cardHost.querySelector(".collab-thread");
    if (thread) openThreads.set(selection, thread.open);
    if (field?.value) drafts.set(draftKey(selection), field.value);
    else drafts.delete(draftKey(selection));
    const step = cardHost.querySelector(".collab-check-add")?.querySelector("input");
    if (step?.value) stepDrafts.set(selection, step.value);
    else stepDrafts.delete(selection);
  }

  function updatePosition() {
    const at = [...rows.keys()].indexOf(selection);
    const atEnd = at === rows.size - 1;
    position.textContent = at < 0 ? "" : (at + 1) + " / " + rows.size + (before ? "+" : "");
    earlier.disabled = at <= 0;
    later.disabled = at < 0 || (atEnd && (!before || Boolean(nextButton?.disabled)));
    later.title = atEnd && before ? "続きを読み込んで次の" + label + "を開く" : "";
  }

  function focusDetail(row, control) {
    if (!list.classList.contains("feed-reading")) returnTop = scroller()?.scrollTop || 0;
    list.classList.add("feed-reading");
    (control && !control.disabled ? control : detail).focus({preventScroll: true});
    row.button.scrollIntoView?.({block: "nearest"});
    if (detail.getBoundingClientRect?.().top < 0) detail.scrollIntoView?.({block: "start"});
  }

  // Reading a reaction list must not pause incoming messages. Match by message,
  // including replies which may move when the thread is updated.
  function restoreReactionLists(card) {
    const selector = ".collab-reaction-people";
    const previous = new Map();
    for (const people of cardHost.querySelectorAll(selector)) previous.set(people.dataset.forMessage, people);
    let focus = null;
    for (const people of card.querySelectorAll(selector)) {
      const old = previous.get(people.dataset.forMessage);
      if (!old) continue;
      people.open = old.open;
      if (old.contains(document.activeElement)) focus = people.querySelector("summary");
    }
    return focus;
  }

  function showCard(id, {restore = false} = {}) {
    moreNotice.remove();
    const row = rows.get(id);
    if (selection !== id) rows.get(selection)?.button.removeAttribute("aria-current");
    selection = row ? id : null;
    detail.hidden = !row;
    if (!row) {
      cardHost.replaceChildren();
      list.classList.remove("feed-reading");
      return;
    }
    const top = restore ? detail.scrollTop : 0;
    // A newer reply arrives above the one being read: hold that reply, not the pixel offset.
    // Only someone already inside the replies is held; above them, the new reply lands below the reader.
    // The replies scroll inside the detail pane on a wide, tall screen and with the page elsewhere.
    const pane = scroller(detail, scroller());
    const edge = restore && pane.scrollTop > 0 ? Math.max(0, pane.getBoundingClientRect?.().top ?? 0) : null;
    const shown = [...(edge == null ? [] : cardHost.querySelectorAll(".collab-reply-item"))];
    const reading = shown[0]?.getBoundingClientRect?.().top < edge
      ? shown.find(node => node.getBoundingClientRect().bottom > edge) : null;
    const held = reading && {id: reading.dataset.replyId, top: reading.getBoundingClientRect().top};
    const draft = drafts.get(draftKey(id)) || "";
    const open = openThreads.get(id) ?? (draft ? true : null);
    const handlers = {
      staffName,
      onReloadAll: () => {
        pendingOrderRefresh = true;
        return load();
      },
      onArchived: id => patch(id, null, {archived: true}),
      onRecordPatched: patch,
      onRefreshSingle: (messageId, options) => patch(messageId, null, options),
      preserveThreadOpen: open, preserveCommentsOpen: open,
      preserveReplyDraft: draft, preserveCommentDraft: draft,
    };
    row.button.setAttribute("aria-current", "true");
    const card = isTask ? buildTaskCard(row.item, handlers) : buildMessageCard(row.item, handlers);
    const links = collabRecordLinks(row.item);
    context.replaceChildren(...(links.length ? links : [el("strong", row.item.title || row.item.body, "feed-subject")]));
    context.classList.toggle("has-links", links.length > 0);
    const field = card.querySelector(".collab-reply-form")?.querySelector("textarea");
    field?.addEventListener("input", rememberEntry);
    const step = card.querySelector(".collab-check-add")?.querySelector("input");
    if (step) step.value = stepDrafts.get(id) || "";
    // A checklist save can replace the same task while its completion memo is being typed.
    // Keep the memo local to this mounted detail, never to another task or a reopened one.
    const previousNote = restore && isTask ? cardHost.querySelector(".collab-completion-note") : null;
    const note = previousNote && card.querySelector(".collab-completion-note");
    const resumeNote = note && previousNote === document.activeElement;
    if (note) note.value = previousNote.value;
    const reactionFocus = restore && !isTask ? restoreReactionLists(card) : null;
    cardHost.replaceChildren(card);
    if (resumeNote) {
      note.focus({preventScroll: true});
      note.setSelectionRange?.(previousNote.selectionStart, previousNote.selectionEnd, previousNote.selectionDirection);
    }
    reactionFocus?.focus({preventScroll: true});
    updatePosition();
    detail.scrollTop = top;
    const same = held && [...card.querySelectorAll(".collab-reply-item")].find(node => node.dataset.replyId === held.id);
    if (same?.getBoundingClientRect) pane.scrollTop += same.getBoundingClientRect().top - held.top;
  }

  function canChange() {
    return canChangeCollabCard(cardHost);
  }

  // A pin can change the order while another card is being edited. A full read
  // then supersedes any single-record refresh, on either save or cancellation.
  function deferForEditor(afterCancel = null) {
    const editor = cardHost.querySelector(".collab-edit-form");
    if (!editor) return false;
    editor.refreshAfterCancel = () => pendingOrderRefresh ? load() : afterCancel?.();
    return true;
  }

  function select(id, control = null) {
    if (!rows.has(id) || selection !== id && !canChange()) return;
    rememberEntry();
    notice.replaceChildren();
    setTarget(id);
    if (selection !== id) showCard(id);
    focusDetail(rows.get(id), control);
    resumeCollabListRefresh(detail);
  }

  function moveBy(delta) {
    const ids = [...rows.keys()];
    const at = ids.indexOf(selection);
    if (at < 0) return;
    if (at + delta === ids.length && before) return loadMore(later);
    select(ids[at + delta], delta > 0 ? later : earlier);
  }
  earlier.onclick = () => moveBy(-1);
  later.onclick = () => moveBy(1);
  back.onclick = () => {
    if (!canChange()) return;
    moreNotice.remove();
    setTarget(null);
    list.classList.remove("feed-reading");
    const button = rows.get(selection)?.button;
    const page = scroller();
    if (page) page.scrollTop = returnTop;
    button?.focus({preventScroll: true});
    button?.scrollIntoView?.({block: "nearest"});
    resumeCollabListRefresh(detail);
  };
  detail.addEventListener("keydown", event => {
    if (event.key !== "Escape" || event.defaultPrevented || event.isComposing || event.keyCode === 229 ||
        !list.classList.contains("feed-reading") ||
        event.target.closest("input, textarea, select, [contenteditable], dialog, [role=listbox], .inline-help")) return;
    event.preventDefault();
    event.stopPropagation();
    back.onclick();
  });

  const selectedIds = new Set();
  let bulkLimit = 50; // Compatibility with servers predating the limit in the list response.
  const bulkCount = el("span", "", "feed-bulk-count", {"aria-live": "polite", "aria-atomic": "true"});
  const bulkStatus = el("span", "", "feed-bulk-status", {role: "status"});
  const bulkSteps = el("div", "", "feed-bulk-status", {role: "status"});
  const bulkAssignee = el("select", null, "feed-status", {"aria-label": "選択したタスクの担当を一括変更"},
    new Option("担当を一括変更…", ""), new Option("未割当にする", "none"),
    ...collabStaff().map(({id, label}) => new Option(label + (id === hc.actor ? "（自分）" : ""), String(id))));
  const bulkAssignBtn = el("button", "担当を適用", "button", {type: "button", disabled: true});
  const bulkDue = el("input", null, "", {type: "date", "aria-label": "選択したタスクの期限日を一括変更"});
  const bulkDueBtn = el("button", "期限を変更", "button", {type: "button", disabled: true});
  const bulkDoneBtn = el("button", "まとめて完了", "button button-primary", {type: "button"});
  const bulkSelectAll = el("button", "", "text-button", {type: "button"});
  const bulkClear = el("button", "選択解除", "text-button", {type: "button"});
  const bulkHint = el("span", "", "hc-quiet");
  const bulkOptions = el("details", null, "feed-bulk-options",
    el("summary", null, null, bulkCount, el("span", "一括操作")),
    bulkSteps,
    el("div", null, "feed-bulk-options-body",
      el("div", null, "feed-bulk-scope", bulkSelectAll, bulkHint),
      el("div", null, "feed-bulk-pair", bulkAssignee, bulkAssignBtn),
      el("div", null, "feed-bulk-pair", bulkDue, bulkDueBtn), bulkDoneBtn));
  const bulkBar = el("div", null, "collab-bulk-bar", {
    role: "region", "aria-label": "選択したタスクの一括操作", hidden: true,
  }, bulkOptions, bulkClear, bulkStatus);
  bindDisclosureEscape(bulkOptions, bulkBar);

  // One bulk operation at a time: while it is in flight the selection and every bulk
  // control are locked, because the success path replaces the selection wholesale.
  let bulkRunning = false;
  function canSelectAll() {
    return !bulkRunning && rows.size > selectedIds.size && rows.size <= bulkLimit;
  }
  function syncBulkBar() {
    if (!isTask) return;
    for (const id of [...selectedIds]) if (!rows.has(id)) selectedIds.delete(id);
    const n = selectedIds.size;
    bulkBar.hidden = n === 0;
    if (!n) {
      bulkOptions.open = false;
      bulkAssignee.value = bulkDue.value = bulkStatus.textContent = "";
    }
    bulkCount.textContent = n ? `${n}件選択中` + (n >= bulkLimit ? "（上限）" : "") : "";
    bulkSelectAll.textContent = `読み込んだ${rows.size}件を選択`;
    bulkSelectAll.hidden = rows.size > bulkLimit;
    bulkSelectAll.disabled = !canSelectAll();
    bulkHint.textContent = `一度に${bulkLimit}件まで` + (rows.size > bulkLimit ? "。対象を選んでください。" : "");
    for (const row of rows.values()) {
      row.checkbox.disabled = bulkRunning || (!row.checkbox.checked && n >= bulkLimit);
    }
    bulkClear.disabled = bulkRunning;
    bulkAssignee.disabled = bulkRunning;
    bulkDue.disabled = bulkRunning;
    bulkAssignBtn.disabled = bulkRunning || !n || !bulkAssignee.value;
    bulkDueBtn.disabled = bulkRunning || !n || !bulkDue.value;
    const unreadable = bulkTargets().filter(item => item.checklist_total === null).length;
    bulkDoneBtn.disabled = bulkRunning || !n || unreadable > 0;
    bulkSteps.textContent = unreadable ? `手順を読めないタスクが${unreadable}件あります。まとめて完了するには選択から外してください。` : "";
  }
  bulkAssignee.onchange = syncBulkBar;
  bulkDue.oninput = syncBulkBar;
  bulkDue.onchange = syncBulkBar;
  bulkSelectAll.onclick = () => {
    if (!canSelectAll()) return;
    for (const [id, row] of rows) {
      selectedIds.add(id);
      if (row.checkbox) row.checkbox.checked = true;
    }
    bulkStatus.textContent = "";
    syncBulkBar();
  };
  bulkClear.onclick = () => {
    if (bulkRunning) return;
    const first = [...rows.values()].find(row => row.checkbox.checked);
    selectedIds.clear();
    for (const row of rows.values()) if (row.checkbox) row.checkbox.checked = false;
    bulkStatus.textContent = "";
    syncBulkBar();
    first?.checkbox.focus();
    resumeCollabListRefresh(list);
  };

  // Every bulk change is confirmed on a list of the tasks it covers. The confirmed versions travel with the
  // request, so a task that changed after the confirmation stops the whole change instead of slipping through.
  function bulkTargets() {
    return [...selectedIds].map(id => rows.get(id)?.item).filter(Boolean);
  }
  // A task whose step counts did not come with the row is unknown, never "all steps done".
  const stepsLeft = item => item.checklist_total == null || (item.checklist_total > 0 && item.checklist_done == null)
    ? null : item.checklist_total - item.checklist_done;
  async function confirmBulk(items, title, change, accept) {
    const list = el("ul", null, "visit-review-list", {"aria-label": "対象のタスク"});
    for (const item of items) {
      const assignee = staffName(item.assignee_staff_id, item.assignee_name) || "未割当";
      const subject = item.patient_name ? ledgerIdentity(item.patient_name, item.patient_id) : "";
      const when = item.due_date ? dayLabel(item.due_date) + (item.due_time ? " " + item.due_time : "") : "";
      list.append(el("li", [`${item.title || "件名なし"}　担当: ${assignee}`, subject, when].filter(Boolean).join("　")));
    }
    const fields = [["対象", `${items.length}件`], ...change];
    const controls = [list];
    if (title.done) {
      const open = items.filter(item => stepsLeft(item) > 0).length;
      const unknown = items.filter(item => stepsLeft(item) == null).length;
      fields.push(["手順が未完了のタスク", `${open}件`]);
      if (unknown) fields.push(["手順の状況を確認できないタスク", `${unknown}件`]);
      if (open || unknown) {
        // The server completes a task whatever its steps; this check is the only stop, as on a single task.
        const box = el("input", null, "", {type: "checkbox", required: true});
        controls.push(el("label", null, "review-batch-check", box,
          el("span", "手順が終わっていないタスクも完了にすることを確認しました")));
      }
    }
    return reviewAction({title: title.text, fields, controls, accept});
  }

  async function runBulk(values, actionLabel, btn, snapshot) {
    if (!isTask || !active() || !canChange() || bulkRunning) return;
    const order = [...rows.keys()];
    const targets = bulkTargets().map(item => ({task_id: item.task_id, version: item.version}));
    // The operator confirmed the snapshot's contents; anything drifted since (including a list read again
    // while the review was open, which clears the selection) means the confirmation no longer covers it.
    const before = new Map(snapshot.map(t => [t.task_id, t.version]));
    const drifted = !targets.length || targets.length > bulkLimit || targets.length !== snapshot.length
      || targets.some(t => before.get(t.task_id) !== t.version);
    if (drifted) {
      bulkStatus.textContent = "確認したあとで対象や内容が変わりました。もう一度確認してください。";
      return;
    }
    const done = new Set([...selectedIds]);
    bulkRunning = true;
    syncBulkBar();
    setButtonBusy(btn, true, "更新中…");
    bulkStatus.textContent = "";
    try {
      await hcPost("task.bulk-update", {items: targets, values}, {quiet: true});
      if (!active()) {
        if (hc.actor === actor) collabChanged();
        return;
      }
      selectedIds.clear();
      bulkAssignee.value = "";
      bulkDue.value = "";
      syncBulkBar();
      collabChanged();
      showNotice(`${targets.length}件のタスクを${actionLabel}しました。`, "info");
      await load({reset: true});
      focusAfterBulk(order, done);
    } catch (err) {
      bulkStatus.textContent = err.message || `一括${actionLabel}できませんでした。最新の状態を確認してください。`;
    } finally {
      bulkRunning = false;
      setButtonBusy(btn, false);
      syncBulkBar();
    }
  }
  // After a bulk change the list is read again from the top. Focus goes back to the row after the last one
  // changed (or the nearest one before it, or the changed row itself if it is still listed).
  function focusAfterBulk(order, done) {
    if (!active()) return;
    const last = Math.max(...order.map((id, at) => done.has(id) ? at : -1));
    const after = order.slice(last + 1).filter(id => !done.has(id));
    const earlier = order.slice(0, last + 1).reverse();
    const target = [...after, ...earlier].find(id => rows.has(id));
    const row = target != null && rows.get(target);
    if (row) {
      row.button.focus({preventScroll: true});
      row.button.scrollIntoView?.({block: "nearest"});
    } else if (rows.size) {
      rows.values().next().value.button.focus({preventScroll: true});
    } else {
      notice.tabIndex = -1;
      notice.focus({preventScroll: true});
    }
  }
  async function bulkConfirmed(values, actionLabel, btn, title, change, accept) {
    if (!active() || !selectedIds.size || selectedIds.size > bulkLimit || bulkRunning || btn.disabled) return;
    const items = bulkTargets();
    const snapshot = items.map(item => ({task_id: item.task_id, version: item.version}));
    const ok = await confirmBulk(items, title, change, accept);
    if (!ok) return;
    await runBulk(values, actionLabel, btn, snapshot);
  }
  bulkAssignBtn.onclick = () => {
    if (!bulkAssignee.value) return;
    // The value is the one chosen when the button was pressed, not whatever the menu shows after the review.
    const nextStaff = bulkAssignee.value === "none" ? null : Number(bulkAssignee.value);
    const name = nextStaff == null ? "未割当" : [...bulkAssignee.options].find(option => option.value === bulkAssignee.value)?.textContent;
    bulkConfirmed({assignee_staff_id: nextStaff}, "担当変更", bulkAssignBtn,
      {text: `選択した ${selectedIds.size} 件のタスクの担当を変更しますか？`}, [["変更後の担当", name]], "担当を変更する");
  };
  bulkDueBtn.onclick = () => {
    if (!bulkDue.value) return;
    const due = bulkDue.value;
    bulkConfirmed({due_date: due}, "期限変更", bulkDueBtn,
      {text: `選択した ${selectedIds.size} 件のタスクの期限を変更しますか？`}, [["変更後の期限", dayLabel(due)]], "期限を変更する");
  };
  bulkDoneBtn.onclick = () => bulkConfirmed({status: "done"}, "完了", bulkDoneBtn,
    {text: `選択した ${selectedIds.size} 件のタスクをまとめて完了にしますか？`, done: true}, [], "まとめて完了にする");

  function selectionLabel(item) {
    const patient = item.patient_name ? ledgerIdentity(item.patient_name, item.patient_id) : "";
    return "一括操作で選択: " + [item.title || "タスク", patient, item.due_date].filter(Boolean).join("　");
  }
  function appendRow(item) {
    const id = itemId(item);
    if (rows.has(id)) return;
    const button = el("button", null, "feed-row", {type: "button"}, feedRowContent(item, isTask, staffName));
    button.onclick = () => select(id);
    button.onkeydown = event => {
      if (event.altKey || event.ctrlKey || event.metaKey) return;
      const ids = [...rows.keys()];
      const at = ids.indexOf(id);
      const next = {ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: ids.length - 1}[event.key];
      if (next == null) return;
      event.preventDefault();
      rows.get(ids[next])?.button.focus();
    };
    if (isTask) {
      const checkbox = el("input", null, "feed-row-check", {
        type: "checkbox", checked: selectedIds.has(id),
        "aria-label": selectionLabel(item),
      });
      checkbox.onchange = () => {
        if (bulkRunning || (checkbox.checked && selectedIds.size >= bulkLimit)) {
          checkbox.checked = selectedIds.has(id);
          return;
        }
        if (checkbox.checked) selectedIds.add(id);
        else selectedIds.delete(id);
        bulkStatus.textContent = "";
        syncBulkBar();
        if (!selectedIds.size) resumeCollabListRefresh(list);
      };
      const wrap = el("div", null, "feed-row-wrap", el("label", null, "feed-row-select", checkbox), button);
      rows.set(id, {item, button, wrap, checkbox, revision: 0});
      index.append(wrap);
    } else {
      rows.set(id, {item, button, wrap: button, checkbox: null, revision: 0});
      index.append(button);
    }
  }

  function showEmpty() {
    list.replaceChildren(el("div", null, "empty feed-empty",
      el("p", "該当する" + label + "はありません。", "", {role: "status"}), controls.emptyAction()));
  }

  function remove(id) {
    if (!active()) return;
    const row = rows.get(id);
    if (!row) return;
    const at = [...rows.keys()].indexOf(id);
    (row.wrap || row.button).remove();
    rows.delete(id);
    pagedIds.delete(id);
    controls.showResults(rows.size, before);
    const clearedSelection = selectedIds.delete(id) && !selectedIds.size;
    syncBulkBar();
    openThreads.delete(id);
    if (id === collabState.focusId) setTarget(null);
    if (selection === id) {
      showCard([...rows.keys()][Math.min(at, rows.size - 1)]);
      list.classList.remove("feed-reading");
      rows.get(selection)?.button.focus({preventScroll: true});
    } else updatePosition();
    if (!rows.size && before) return load({reset: true});
    if (!rows.size) showEmpty();
    if (clearedSelection) resumeCollabListRefresh(list);
  }

  async function refreshCounts() {
    const req = ++countRequest;
    try {
      const params = taskFeedScope({actor, overview: "1", ...(patient && {patient: patient.patient_id})});
      const data = await api("hc/tasks", params, {signal: screenSignal});
      if (active() && countRequest === req) controls.showCounts(data.counts, params);
    } catch {
      if (active() && countRequest === req) controls.showCounts(null);
    }
  }

  async function patch(id, record, opts = {}) {
    const retry = opts.retrySteps;
    if (retry && (!cardHost.contains(retry) || !canChange())) return;
    if (opts.sentStepText && stepDrafts.get(id)?.trim() === opts.sentStepText) stepDrafts.delete(id);
    if (!sameTab()) return;
    const row = rows.get(id);
    // A filter reset can clear the rows before a write returns. Re-read the
    // current feed in its own scope rather than inserting the old card.
    if (!row || !active()) return collabState.reloadList?.({background: true});
    function clearSentStep() {
      if (!opts.sentStepText || selection !== id) return;
      const step = cardHost.querySelector(".collab-check-add")?.querySelector("input");
      if (step?.value.trim() === opts.sentStepText) step.value = "";
    }
    // A later read can already include this save plus new comments or a changed status.
    // Keep that row and its outstanding reads. An editor cancellation can replay the same object.
    if (opts.savedChecklist && row.item !== record && Number.isSafeInteger(row.item.version) &&
        (row.item.version > record.version || (row.item.version === record.version &&
          Array.isArray(row.item.checklist) && row.item.checklist_total != null))) {
      clearSentStep();
      return;
    }
    collabListReads.cancel();
    if (opts.archived) return remove(id);
    const rev = ++row.revision;
    if (opts.refreshCounts) refreshCounts();
    const current = () => active() && rows.get(id) === row && rev === row.revision;
    try {
      let item = record || (await api("hc/" + kind, {actor, id}, {signal: screenSignal})).record;
      if (!current()) return;
      if (opts.editedReply) {
        // The server returns just the reply. Keep its thread, including mentions from other replies.
        const replies = row.item.replies.map(reply => reply.message_id === item.message_id ? item : reply);
        const mentioned = row.item.mentions?.some(person => person.staff_id === actor) || replies.some(reply => reply.mentioned_me);
        item = {...row.item, replies, mentioned_me: mentioned};
      }
      // The reader may have opened an editor or moved on while the steps were being fetched.
      if (retry && (!cardHost.contains(retry) || !retry.contains(document.activeElement))) return;
      if (!item || itemId(item) !== id || !inScope(item)) throw new Error("更新後の内容を取得できませんでした。");
      if (selection === id) {
        // A write or its single-record read may finish after editing began.
        // Saving fetches a newer record. On cancel, reuse only the latest result.
        if (deferForEditor(() => current() && patch(id, item, {...opts, editedReply: false, refreshCounts: false}))) {
          row.item = item;
          return;
        }
        clearSentStep();
        rememberEntry();
      }
      if (!matches(item) && !row.outside) {
        remove(id);
        return;
      }
      row.item = item;
      if (row.checkbox) row.checkbox.setAttribute("aria-label", selectionLabel(item));
      if (selectedIds.has(id)) syncBulkBar();
      row.button.replaceChildren(...feedRowContent(item, isTask, staffName));
      if (opts.forceCommentsOpen || opts.forceThreadOpen) openThreads.set(id, true);
      if (selection === id) showCard(id, {restore: true});
      if (retry && selection === id) {
        const steps = cardHost.querySelector(".collab-checklist");
        const problem = steps.querySelector(".read-problem");
        const target = problem?.querySelector("button") || steps.querySelector(".collab-checklist-head")
          || el("p", "手順は登録されていません。", "hc-quiet");
        if (!target.isConnected) steps.prepend(target);
        if (!problem) target.tabIndex = -1;
        target.focus({preventScroll: true});
        target.scrollIntoView({block: "nearest"});
      }
    } catch {
      if (retry) {
        if (current() && cardHost.contains(retry)) retry.problemLabel.textContent =
          "手順を再取得できませんでした。通信状況を確認して、もう一度読み込んでください。";
        return;
      }
      if (current()) showError("操作後の" + label + "を再取得できませんでした。", () => load());
    } finally {
      if (pendingOrderRefresh && active() && !deferForEditor()) await load();
    }
  }

  function showError(text, retry, slot = notice) {
    slot.replaceChildren(el("span", text), el("button", null, "text-button", icon("refresh"), el("span", "再読み込み"),
      {type: "button", onclick: retry}));
  }

  function pageItems(data) {
    if (!Array.isArray(data?.items)) throw new Error(label + "の一覧を取得できませんでした。");
    if (!data.items.every(inScope)) throw new Error("一覧の患者を照合できませんでした。");
    return data.items;
  }

  // Both the list and the detail request the same continuation. A late reply can
  // extend the list, but must not reopen a detail or take focus from another task.
  async function loadMore(trigger) {
    const button = nextButton, advance = trigger === later, from = selection;
    if (!active() || !before || !button?.isConnected || button.disabled ||
        (advance ? !canChange() : trigger !== button)) return;
    moreNotice.remove();
    // A disabled button would otherwise leave focus on body and Esc would miss the detail.
    if (advance) detail.focus({preventScroll: true});
    const finish = watchActionFocus(advance ? detail : button);
    let follow, result;
    try {
      setButtonBusy(button, true);
      if (advance) setButtonBusy(later, true);
      result = await load({append: true});
    } finally {
      follow = finish();
      if (button.isConnected) setButtonBusy(button, false);
      if (advance) setButtonBusy(later, false);
      if (active()) updatePosition();
    }
    if (!result || !active()) return;
    if (result.error) {
      const here = advance && selection === from && list.classList.contains("feed-reading");
      const retryFrom = here ? later : button;
      (here ? cardHost : button).before(moreNotice);
      showError(result.error, () => loadMore(retryFrom), moreNotice);
      if (follow) {
        retryFrom.focus({preventScroll: true});
        moreNotice.scrollIntoView({block: "nearest"});
      }
      return;
    }
    if (!follow || selection !== from) return;
    if (advance && result.first != null) select(result.first, later);
    else if (advance) (later.disabled ? detail : later).focus({preventScroll: true});
    else (rows.get(result.first)?.button || nextButton || rows.get(selection)?.button)?.focus();
  }

  async function load({append = false, background = false, reset = false, created = null, reviewSlot = null} = {}) {
    // A notification refresh must not clear a selection, including one made while the read was in flight.
    const canRefresh = () => (!background || !shouldDeferCollabBackgroundRefresh(container)) &&
      (append || (pendingOrderRefresh ? !deferForEditor() : canChange()));
    if (!active() || !canRefresh()) return;
    const slot = selection && reviewSlot === draftKey(selection) ? reviewSlot : null;
    const blocked = slot && collabState.pendingReplies.get(slot);
    const focus = collabState.focusId;
    const {signal, current: latest} = collabListReads.begin(active);
    const current = () => latest() && (append || focus === collabState.focusId);
    const button = append ? nextButton : null;
    const showLoading = reset || !rows.size;
    const spinner = !showLoading && !append ? buildRevalidateBar(label + "を更新しています…") : null;
    notice.replaceChildren();
    if (showLoading) {
      rememberEntry();
      controls.showResults(null);
      rows.clear();
      pagedIds.clear();
      if (isTask) {
        countRequest++;
        controls.showCounts(null);
        syncBulkBar();
      }
      showCard(null);
      list.replaceChildren(buildLoadingSkeleton(3, {compact: true, label: label + "を読み込んでいます…"}));
    } else if (spinner) container.prepend(spinner);
    try {
      const params = {actor, ...feedQuery(isTask)};
      if (patient) params.patient = patient.patient_id;
      if (append) params.before = before;
      const data = await api("hc/" + section, params, {signal});
      if (!current()) return;
      const page = [...pageItems(data)];
      let cursor = data.next_before || null;
      if (background && !append && expanded) {
        cursor = await refillLoadedRange(page, cursor, pagedIds, itemId, async (before, limit) => {
          const next = await api("hc/" + section, {...params, before, limit}, {signal});
          return current() ? {items: pageItems(next), next_before: next.next_before} : null;
        });
        if (!current()) return;
      }
      const target = !append && focus && !page.some(item => itemId(item) === focus);
      let linked = null;
      if (target) {
        try {
          linked = (await api("hc/" + kind, {actor, id: focus}, {signal})).record;
        } catch {
          // Never substitute the first visible record for an inaccessible notification target.
        }
        if (!current()) return;
        if (linked && (itemId(linked) !== focus || !inScope(linked))) linked = null;
      }
      if (!canRefresh()) return;
      spinner?.remove();
      const previous = selection;
      const indexTop = index.scrollTop;
      const reading = list.classList.contains("feed-reading");
      const focused = !append && [...rows].find(([, row]) => row.wrap.contains(document.activeElement));
      const control = focused && focused[1].checkbox === document.activeElement ? "checkbox" : "button";
      const anchor = background && expanded &&
        visibleListAnchor(index, rows, ([, row]) => row.wrap);
      if (!append) {
        pendingOrderRefresh = false;
        pendingCollabListRefreshes.delete(list);
        rememberEntry();
        rows.clear();
        pagedIds.clear();
        selectedIds.clear();
        syncBulkBar();
        index.replaceChildren();
        // Keep the mounted detail and its keyboard focus until showCard restores the record.
        if (list.firstElementChild !== index) list.replaceChildren(index, detail);
        if (linked) {
          appendRow(linked);
          rows.get(focus).outside = !matches(linked);
        }
      } else button?.remove();
      before = cursor;
      expanded = append || (background && expanded);
      if (isTask) {
        countRequest++;
        controls.showCounts(data.counts, params);
        if (Number.isSafeInteger(data.bulk_limit) && data.bulk_limit > 0) bulkLimit = data.bulk_limit;
      }
      const start = rows.size;
      for (const item of page) {
        pagedIds.add(itemId(item));
        appendRow(item);
      }
      controls.showResults(rows.size, before);
      if (isTask) syncBulkBar();
      nextButton = null;
      if (before) {
        const moreButton = el("button", isTask ? "残りのタスクをさらに表示" : "過去の連絡をさらに表示",
          "button load-more", {type: "button", onclick: () => loadMore(moreButton)});
        nextButton = moreButton;
        index.append(moreButton);
      }
      if (created && !rows.has(created)) {
        notice.replaceChildren(el("span", isTask ? "タスクを作成しました。" : "送信しました。"),
          el("button", "開く", "text-button", {type: "button", onclick: () => {
            setTarget(created);
            load({reset: true});
          }}));
      } else if (target && !linked) {
        showError("指定の" + label + "を開けません。", () => load({reset: true}));
      } else if (linked && !matches(linked)) {
        notice.textContent = "一覧の条件外にある" + label + "を先頭に表示しています。";
      }
      if (!rows.size) {
        showCard(null);
        showEmpty();
      } else if (append) {
        return {first: [...rows.keys()][start]};
      } else {
        const selected = rows.has(previous) && !reset ? previous
          : rows.has(created) ? created : focus || rows.keys().next().value;
        const keep = selected === previous && rows.has(selected);
        // Only an explicit refresh of this record can release an unrepeatable write.
        if (keep && slot === draftKey(selected) && blocked && !blocked.busy && !blocked.key &&
            collabState.pendingReplies.get(slot) === blocked) collabState.pendingReplies.delete(slot);
        showCard(selected, {restore: keep});
        index.scrollTop = keep ? indexTop : 0;
        list.classList.toggle("feed-reading", rows.has(selected) && (keep ? reading : selected === focus));
        if (anchor) anchor.restore(rows.get(anchor.row[0])?.wrap, scroller(index, scroller()));
        if (focused) rows.get(focused[0])?.[control].focus({preventScroll: true});
        if (selected === focus && !keep) rows.get(selected)?.button.scrollIntoView?.({block: "nearest"});
        if (selection === focus && rows.has(focus)) return selection;
      }
    } catch (err) {
      if (!current() || err.name === "AbortError") return;
      if (showLoading) list.replaceChildren();
      const error = err.message || label + "を取得できませんでした。";
      if (append) return {error};
      showError(error, () => load({reset, background}));
    } finally {
      spinner?.remove();
      // Changing the selected row invalidates its read, but the saved pin still needs
      // a refresh in the new selection. A more recent read already owns that work.
      if (pendingOrderRefresh && latest() && !current()) await load();
    }
  }
  container.replaceChildren(...[controls.bar, isTask ? bulkBar : null, notice, list].filter(Boolean));
  collabState.reloadList = load;
  return load();
}
