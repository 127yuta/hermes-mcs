// ---------- 「チャット」画面: a deck of newest-first columns ----------
// The mixed feed is the permanent first column; clicking a patient in the sidebar or a
// patient banner on a card opens that patient's column beside it, and a second click
// closes it. Columns scroll and page independently, and the open set lives in the hash
// so a reload or a shared link restores the same deck. Posts render through the
// unchanged post() cards, so summaries, urgency, stamps and detail/thread reads behave
// exactly as in the patient timeline.

function chatDayLabel(ts) {
  const day = fmt(ts, {year: "numeric", month: "long", day: "numeric", weekday: "short"});
  if (ts == null) return day;
  const jstDay = ms => new Date(ms + 9 * 3600e3).toDateString();
  const today = jstDay(Date.now()), own = jstDay(ts * 1000);
  if (own === today) return `今日　${day}`;
  const yesterday = jstDay(Date.now() - 86400e3);
  return own === yesterday ? `昨日　${day}` : day;
}

function writeChatCols(cols) {
  state.chatCols = cols;
  writeScreenHash({cols: cols.length ? cols.join(",") : null});
}

function chatPatientRow(project) {
  if (project == null) return null;
  return state.patients.find(row => visibleChannel(row) && channelIds(row).includes(project)) || null;
}
function chatPatientName(project, fallback = null) {
  const row = chatPatientRow(project);
  return row && patientTitle(row) || fallback || `MCS ID ${project}`;
}

// Opening a column for one of the feed cards' patients. The banner identifies whose post
// it is in the mixed feed; activating it places the patient's own column beside the feed.
function chatPatientChip(row) {
  if (!row.patient_name) return null;
  const jump = el("button", null, "chat-patient", {type: "button"});
  jump.append(icon("patients"), el("span", row.patient_name));
  jump.title = "この患者の列を開く";
  jump.setAttribute("aria-label", `${row.patient_name} の列を開く`);
  jump.onclick = () => toggleChatColumn(row.project_id, {name: row.patient_name});
  return jump;
}

function chatPost(row, {feed = false} = {}) {
  const card = post(row, false);
  const content = card.querySelector(".post-content");
  if (!content) return card;
  const footer = content.querySelector(".post-footer");
  const original = footer?.querySelector(".post-original");
  if (original) content.insertBefore(original, footer);
  if (feed) {
    const patient = chatPatientChip(row);
    if (patient) content.prepend(patient);
  }
  return card;
}

// One column of the deck: its own scroll, its own paging cursor, its own read lifetime.
// The loader dies with the section, so leaving the screen or closing the column is enough.
function openChatColumn(deck, project, {name = null, focus = false} = {}) {
  const feed = project == null;
  const section = el("section", null, feed ? "chat-col chat-feed" : "chat-col");
  section.setAttribute("aria-label", feed ? "すべての患者の投稿" : `${chatPatientName(project, name)} の投稿`);
  if (!feed) section.dataset.project = String(project);
  const head = el("div", null, "chat-col-head");
  const title = el("h2", feed ? "すべての患者" : chatPatientName(project, name));
  head.append(title);
  if (!feed) {
    const full = el("button", "タイムライン", "chip chip-link", {type: "button"});
    full.title = "患者ごとの画面で投稿・背景・検索を開く";
    full.onclick = () => setScreen("patients", {view: "mcs", project});
    const close = el("button", null, "chat-col-close", {type: "button"});
    close.append(icon("close"), el("span", "列を閉じる", "sr-only"));
    close.setAttribute("aria-label", `${chatPatientName(project, name)} の列を閉じる`);
    close.onclick = () => toggleChatColumn(project);
    head.append(full, close);
  }
  const posts = el("div", null, "chat-col-posts");
  const status = el("p", "投稿を読込中…", "empty", {role: "status"});
  const more = el("button", "さらに過去の投稿を表示", "button chat-more", {type: "button"});
  more.hidden = true;
  posts.append(status, more);
  section.append(head, posts);
  deck.append(section);
  if (focus) section.scrollIntoView({behavior: "smooth", block: "nearest", inline: "end"});

  let cursor = null, lastDay = null, named = feed || !title.textContent.startsWith("MCS ID");
  const active = () => section.isConnected && hc.mode === "chats";
  more.onclick = () => {if (cursor && active() && !more.disabled) return read();};
  read();
  return section;

  async function read() {
    const paging = Boolean(cursor);
    more.disabled = true;
    posts.setAttribute("aria-busy", "true");
    status.textContent = paging ? "" : "投稿を読込中…";
    status.hidden = paging;
    more.textContent = "読み込み中…";
    try {
      const params = scopeParams({cursor});
      if (!feed) params.project = project;
      const data = await api("chats", params);
      if (!active()) return;
      const fragment = document.createDocumentFragment();
      for (const row of data.items) {
        const day = chatDayLabel(row.posted_at_ts);
        if (day !== lastDay) {fragment.append(el("h3", day, "date-divider")); lastDay = day;}
        fragment.append(chatPost(row, {feed}));
      }
      cursor = data.next_cursor;
      if (!named) {
        named = true;
        const found = data.items.find(item => item.patient_name)?.patient_name;
        if (found) {
          title.textContent = found;
          section.setAttribute("aria-label", `${found} の投稿`);
        }
      }
      if (paging) {
        status.before(fragment);
      } else {
        posts.replaceChildren(fragment);
        posts.append(status, more);
      }
      const empty = !posts.querySelector(".post");
      status.hidden = !empty;
      status.textContent = empty
        ? feed ? "表示できる投稿はまだありません。収集が進むとここに並びます。" : "この患者の保存済みの投稿はありません。"
        : "";
      more.hidden = !cursor;
      more.textContent = "さらに過去の投稿を表示";
      if (!paging) posts.scrollTop = 0;
      else if (!more.hidden) more.focus({preventScroll: true});
    } catch (error) {
      if (!active()) return;
      status.hidden = false;
      status.replaceChildren(readProblem(
        paging ? "過去の投稿を取得できませんでした。" : "投稿を取得できませんでした。",
        error, paging ? null : () => active() && read()));
      more.textContent = "さらに過去の投稿を表示";
    } finally {
      if (active()) {
        more.disabled = false;
        posts.removeAttribute("aria-busy");
      }
    }
  }
}

// The invite at the deck's end: the empty width is where patient columns open.
function chatDeckInvite(deck) {
  const invite = el("div", null, "chat-invite");
  const text = el("p", "左の患者一覧か、投稿の患者帯を押すと、その患者の列がここに並びます。");
  const open = el("button", "患者一覧へ", "text-button", {type: "button"});
  open.prepend(icon("patients"));
  open.onclick = () => {
    shell.openList(true);
    $("patient-search")?.focus({preventScroll: true});
  };
  invite.append(text, open);
  deck.append(invite);
}

function syncChatRows() {
  const cols = new Set(state.chatCols || []);
  for (const button of $("patients").querySelectorAll(".patient")) {
    const project = Number(button.dataset.project);
    if (Number.isSafeInteger(project)) markPatientRow(button, cols.has(project));
  }
}

// A second activation closes the column again: patients toggle in and out of the deck.
function toggleChatColumn(project, {name = null, button = null} = {}) {
  const cols = [...(state.chatCols || [])];
  const at = cols.indexOf(project);
  const opening = at < 0;
  if (opening) cols.push(project);
  else cols.splice(at, 1);
  writeChatCols(cols);
  if (button) {
    shell.openList(false);
    markPatientRow(button, opening);
  } else syncChatRows();
  const timeline = $("timeline");
  if (opening) {
    const invite = timeline.querySelector(".chat-invite");
    const section = openChatColumn(timeline, project, {name, focus: true});
    if (invite) timeline.append(invite);
    return Promise.resolve(section);
  }
  timeline.querySelector(`.chat-col[data-project="${project}"]`)?.remove();
  return Promise.resolve();
}

async function showChats(options = {}) {
  ++state.contextRequest; abortRead("context"); clearTimeline();
  $("patient-context").replaceChildren(); $("panel-view").replaceChildren();
  $("panel-view").hidden = true; $("timeline").hidden = false; $("timeline-status").hidden = true;
  $("timeline-tools").hidden = true;
  state.project = null;
  // A hash restore names its columns exactly; in-app navigation keeps the session's deck.
  const cols = [...(options.cols ?? state.chatCols ?? [])];
  state.chatCols = cols;
  const count = cols.length;
  shell.heading("チャット", count ? `新しい順 · すべての患者と ${count}人の列` : "新しい順 · 範囲内のすべての患者");
  writeScreenHash({cols: cols.length ? cols.join(",") : null, project: null});
  const deck = $("timeline");
  deck.replaceChildren();
  openChatColumn(deck, null);
  for (const project of cols) openChatColumn(deck, project);
  chatDeckInvite(deck);
  syncChatRows();
}

hcScreens.register("chats", {
  label: "チャット",
  order: 10,
  show: options => showChats(options),
  available: () => true,
  listKind: "mcs",
});
