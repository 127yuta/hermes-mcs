"use strict";
// まとめ配信. A slot has two independent lists: morning actions and new posts. Only
// scoped rows returned by the server may be named. No patients are cached across visits.
const SUMMARY_TONES = {med_change: "planned", adherence: "done", pharmacy: "info", own: "", admission: "warn", discharge: "warn", eol: "", unsummarized: "muted"};
const summaryDay = ts => fmt(ts, {year: "numeric", month: "numeric", day: "numeric"});
const summaryClock = ts => fmt(ts, {hour: "2-digit", minute: "2-digit"});
// A time on the same JST day as `base` is shown without its date.
const summaryWhen = (ts, base) => ts != null && summaryDay(ts) === summaryDay(base) ? summaryClock(ts) : postTime(ts);
const summarySlot = record => Date.parse(record.slot) / 1000;
const summaryDayLabel = ts => `${shortDate(ts)}（${fmt(ts, {weekday: "short"})}）`;
function summaryOpen(entry, hit = null) {
  const id = mcsIds(entry), name = entry.name || "名前未登録";
  const post = entry.message_id != null;
  const action = isOcrHit(hit) ? `添付の${hit.page}ページを開く` : post ? "元の投稿を開く" : "タイムラインを開く";
  const who = el("button", name, "text-button summary-who");
  who.type = "button";
  who.title = action;
  who.setAttribute("aria-label", `${name}（${id}）${action}${post ? " " + entry.message_id : ""}`);
  who.onclick = () => (post ? openLinkedMessage(entry.project_id, entry.message_id, null, hit) : openMcs(entry.project_id)).catch(fail);
  return el("span", null, "summary-person", who, el("small", id));
}
// A section's icon as a badge: the icon alone is shown, and the section's full name is its tooltip and its spoken name.
function summaryBadge(section) {
  const badge = chip(section.icon, SUMMARY_TONES[section.key] || "");
  badge.className += " summary-badge"; badge.title = section.title;
  badge.setAttribute("role", "img"); badge.setAttribute("aria-label", section.title);
  return badge;
}
// The time may include a date when the slot crosses midnight.
function summaryRow(entry, section, base) {
  const row = el("li", null, "summary-row"); row.dataset.section = section.key;
  const text = entry.summary ? el("span", entry.summary, "summary-text")
    : el("span", section.key === "unsummarized" ? "要約はまだありません（本文を確認してください）" : "要約なし（本文を確認してください）", "summary-text summary-none");
  row.append(summaryBadge(section), el("time", summaryWhen(entry.posted_at, base), "summary-time"), summaryOpen(entry), text);
  return row;
}
// The posts as one list, in the sections' order or — `by` "patient" — patient by patient in the order the sections first
// name each one. A thin rule marks where the section or the patient changes.
function summaryList(sections, base, by) {
  let posts = sections.flatMap(section => section.entries.map(entry => ({entry, section})));
  if (by === "patient") {
    const order = new Map();
    for (const {entry} of posts) if (!order.has(entry.project_id)) order.set(entry.project_id, order.size);
    posts = posts.sort((a, b) => order.get(a.entry.project_id) - order.get(b.entry.project_id) || a.entry.posted_at - b.entry.posted_at);
  }
  const list = el("ul", null, "summary-rows");
  let last = null;
  for (const {entry, section} of posts) {
    const group = by === "patient" ? entry.project_id : section.key, row = summaryRow(entry, section, base);
    if (last !== null && group !== last) row.className += " summary-row-break";
    last = group; list.append(row);
  }
  return list;
}
// A count badge: icon, short name, count. With `onPick` it is a filter button whose pressed state says whether it narrows
// the list. Give the short label and its explanation to assistive technology.
function summaryCount(label, count, {icon = "", tone = "", title = label, pressed = false, onPick = null, key = ""} = {}) {
  const badge = el(onPick ? "button" : "span", null, ["chip", tone && `chip-${tone}`, "summary-count"].filter(Boolean).join(" "));
  if (onPick) {badge.type = "button"; badge.dataset.tile = key; badge.setAttribute("aria-pressed", String(pressed)); badge.onclick = onPick;}
  else badge.setAttribute("role", "img");
  badge.title = title;
  badge.setAttribute("aria-label", `${label} ${count}件${title === label ? "" : "（" + title + "）"}`);
  if (icon) badge.append(el("span", icon, "summary-count-icon"));
  badge.append(el("span", label, "summary-count-label"), el("b", String(count)));
  return badge;
}
function morningBrief(brief) {
  const box = el("section", null, "summary-brief"), rows = brief.rows || [], counts = brief.counts || {};
  box.append(el("h3", `朝の確認事項${brief.date ? "　" + brief.date : ""}`));
  if (rows.length) {
    const list = el("ul", null, "summary-rows");
    for (const row of rows) {
      const label = row.kind === "visit" ? `${row.visit_time || "時刻未定"} 訪問` : "要対応";
      list.append(el("li", null, "summary-action", el("b", label), summaryOpen(row), el("span", row.reason || "要確認", "summary-text")));
    }
    box.append(list);
  }
  // Health totals refer to the entire recorded delivery, never to a displayed patient.
  const notes = [
    counts.stale_alerts && `確認待ちの通知 ${counts.stale_alerts}件`,
    counts.ocr_unacknowledged && `文字の読み取り失敗（未確認）${counts.ocr_unacknowledged}件${brief.ocr_partial ? "以上" : ""}`,
  ].filter(Boolean);
  if (notes.length) box.append(el("p", "配信全体　" + notes.join(" ／ "), "summary-notes"));
  if (!rows.length && !notes.length) box.append(el("p", "この閲覧範囲で表示できる朝の確認事項はありません。"));
  return box;
}
// Missing content is distinct from a recorded zero.
function summaryNotes(record) {
  return [
    record.outside_scope && `閲覧範囲外 ${record.outside_scope}件（表示していません）`,
    record.attachment_only && `添付のみ ${record.attachment_only}件（中身は未読）`,
    record.unfetched && `本文未取得 ${record.unfetched}件（内容は未確認）`,
    record.skipped && `24時間より前の${record.skipped}件は対象外`,
    record.upcoming && `${summaryClock(record.until)}以降は次回（${postTime(Date.parse(record.upcoming) / 1000)}）`,
  ].filter(Boolean).join(" ／ ");
}
// The picked slot. `view` is {filter, by}: the section the count badges narrow to (or null) and "section" | "patient".
// A control that redraws names itself by selector, so the keyboard focus stays on its new copy.
function summaryPane(record, view, latest, redraw) {
  const slot = summarySlot(record), base = record.until ?? slot, nodes = [];
  const narrow = (key, tile = key || "all") => {view.filter = key; redraw(`[data-tile="${tile}"]`);};
  if (!record.sections.some(section => section.key === view.filter)) view.filter = null;
  const head = el("div", null, "summary-head"), title = el("h2", `${summaryClock(slot)} のまとめ`);
  head.append(title, el("span", `${postTime(record.since)}〜${summaryWhen(record.until, record.since)} に届いた投稿`, "summary-period"));
  if (latest) head.append(chip("最新", "info"));
  nodes.push(head);
  if (record.morning_brief) nodes.push(morningBrief(record.morning_brief));
  const shown = record.sections.filter(section => !view.filter || section.key === view.filter);
  if (shown.length) {
    const order = record.morning_brief ? el("div", null, "summary-head", el("h3", "新着の投稿")) : head;
    if (order !== head) nodes.push(order);
    order.append(tabs([["section", "区分ごと"], ["patient", "患者ごと"]], view.by, by => {view.by = by; redraw('.tab[aria-selected="true"]');}, {label: "投稿の並び順"}));
  }
  const counts = el("div", null, "summary-counts");
  counts.setAttribute("role", "group"); counts.setAttribute("aria-label", "件数と絞り込み");
  counts.append(summaryCount("新着", record.total, {key: "all", pressed: !view.filter, onPick: record.sections.length ? () => narrow(null) : null}));
  for (const section of record.sections) {
    counts.append(summaryCount(section.short, section.entries.length, {icon: section.icon, key: section.key, tone: SUMMARY_TONES[section.key], title: section.title,
      pressed: view.filter === section.key, onPick: () => narrow(view.filter === section.key ? null : section.key, section.key)}));
  }
  if (record.other) counts.append(summaryCount("その他", record.other, {tone: "muted", title: "薬局に関係しない投稿（一覧には載せていません）"}));
  if (record.unfetched) counts.append(summaryCount("本文未取得", record.unfetched, {tone: "warn", title: "本文をまだ取得できていない投稿（内容は確認できていません）"}));
  nodes.push(counts);
  if (shown.length) {
    const n = shown.reduce((total, section) => total + section.entries.length, 0);
    const hint = el("p", `${view.filter ? shown[0].short + "　" : ""}${n}件を表示　患者名から元の投稿を開けます`, "summary-result");
    hint.setAttribute("role", "status");
    nodes.push(hint);
  }
  nodes.push(shown.length ? summaryList(shown, base, view.by)
    : el("p", record.total ? "この時間帯に、一覧へ載せる投稿はありませんでした。" : "この時間帯に記録された新しい投稿はありません。", "empty"));
  const notes = summaryNotes(record);
  if (notes) nodes.push(el("p", notes, "hc-quiet summary-notes"));
  return nodes;
}
// Keep the current buttons and their keyboard focus when an older page arrives.
function appendSummarySlots(rail, records, buttons, previous, onPick) {
  let day = previous ? summaryDay(summarySlot(previous)) : null;
  for (const record of records) {
    const slot = summarySlot(record);
    if (summaryDay(slot) !== day) {day = summaryDay(slot); rail.append(relativeDayHeading(slot, summaryDayLabel, "summary-day"));}
    const morning = Boolean(record.morning_brief);
    const button = el("button", null, record.total || morning ? "summary-slot" : "summary-slot summary-slot-empty"); button.type = "button";
    const count = record.total ? `${record.total}件` : "新着の記録なし";
    button.setAttribute("aria-label", [day, summaryClock(slot), morning && "朝の確認事項", count, ...record.sections.map(s => s.short)].filter(Boolean).join(" "));
    button.append(el("b", summaryClock(slot)), el("span", morning ? "朝の確認" : count, "summary-slot-count"),
      el("span", record.sections.map(section => section.icon).join(""), "summary-slot-marks"));
    button.onclick = () => onPick(record, {focus: true});
    buttons.set(record, button); rail.append(button);
  }
}
function summaryDigestSection(current) {
  const box = el("section", null, "summary-tool summary-digest");
  const controls = el("div", null, "summary-tool-bar"), body = el("div", null, "summary-tool-body");
  let days = 1, loaded = false, seq = 0;
  const dayButtons = [];
  async function load(targetDays) {
    days = targetDays;
    for (const [d, btn] of dayButtons) btn.setAttribute("aria-pressed", String(d === days));
    const turn = ++seq;
    body.replaceChildren(el("p", `直近${days}日分の集計を読み込んでいます…`, "hc-quiet", {role: "status"}));
    let data;
    try {data = await api("digest", scopeParams({days}));} catch (error) {
      if (current() && seq === turn) body.replaceChildren(readProblem("横断新着集計を読み込めませんでした。", error, () => load(days)));
      return;
    }
    if (!current() || seq !== turn) return;
    loaded = true;
    const parts = data?.parts || {}, nodes = [];
    for (const container of parts.containers || []) {
      const text = container?.text || "";
      if (!text) continue;
      if (container.type === "heading") {
        nodes.push(el("h3", text));
        continue;
      }
      const cardBox = el("div", null, "summary-digest-section");
      const lines = text.split("\n");
      if (lines[0]?.startsWith("■ ")) {
        cardBox.append(el("h4", lines[0].slice(2)));
        const rest = lines.slice(1).join("\n").trim();
        if (rest) cardBox.append(el("pre", rest, "summary-digest-text"));
      } else {
        cardBox.append(el("pre", text, "summary-digest-text"));
      }
      nodes.push(cardBox);
    }
    const footerItems = Array.isArray(parts.footer) ? parts.footer : parts.footer ? [{text: String(parts.footer)}] : [];
    for (const item of footerItems) {
      const text = typeof item === "string" ? item : item?.text || "";
      if (text) nodes.push(el("p", text, "hc-quiet summary-notes"));
    }
    if (!nodes.length) nodes.push(el("p", "この期間に集計できる記録はありません。", "empty"));
    body.replaceChildren(...nodes);
  }
  const dayGroup = el("div", null, "summary-days", {role: "group", "aria-label": "集計日数"});
  for (let d = 1; d <= 7; d++) {
    const btn = el("button", `${d}日`, "button", {type: "button", "aria-pressed": String(d === days)});
    btn.onclick = () => load(d);
    dayButtons.push([d, btn]);
    dayGroup.append(btn);
  }
  const reload = el("button", "再集計", "button", {type: "button", onclick: () => load(days)});
  controls.append(el("span", "集計期間（1〜7日）", "hc-quiet"), dayGroup, reload);
  box.append(el("h2", "横断新着集計"), controls, body);
  return {box, ensureLoaded: () => {if (!loaded) load(days);}};
}

function searchCoverageText(coverage) {
  if (!coverage || coverage.range_complete) return "";
  const parts = [];
  if (coverage.scan_interrupted) parts.push("時間内に終わらなかった範囲");
  if (coverage.rooms_incomplete) parts.push(`取得が完了していない部屋${coverage.rooms_incomplete}件`);
  if (coverage.body_unavailable) parts.push(`本文を取得できていない投稿${coverage.body_unavailable}件`);
  if (coverage.ocr_skipped === "disabled") parts.push("添付OCRは設定で無効");
  else if (coverage.ocr_skipped === "settings") parts.push("添付OCRの設定を確認できません");
  else if (coverage.ocr_skipped) parts.push("添付OCRの記録を参照できません");
  else if (coverage.ocr_pending) parts.push(`OCRで検索できない添付${coverage.ocr_pending}件`);
  return parts.length ? `検索できていない部分があります（${parts.join("、")}）。` : "";
}

// The submitted term owns both its result list and its retry. Editing invalidates them immediately.
function summarySearchSection(current, {title, className, placeholder, help, empty, route, params, render}) {
  const box = el("section", null, `summary-tool ${className}`);
  const input = el("input", null, "search-input", {type: "search", placeholder, "aria-label": title + "キーワード"});
  const submit = el("button", "検索", "button button-primary", {type: "submit"});
  const form = el("form", null, "summary-tool-bar", input, submit);
  const note = text => el("p", text, "hc-quiet", {role: "status"});
  const body = el("div", null, "summary-tool-body", note(help));
  const reads = sectionRuntime({turn: 0}, "turn");
  let composing = false;
  input.addEventListener("compositionstart", () => {composing = true;});
  input.addEventListener("compositionend", () => {composing = false;});
  input.oninput = () => {
    reads.cancel();
    body.replaceChildren(note(input.value.trim() ? "「検索」を押すと結果を表示します。" : help));
  };
  async function runSearch() {
    if (composing || !current()) return;
    reads.cancel();
    const q = input.value.trim();
    if (!q) {body.replaceChildren(note(empty)); return;}
    if (Array.from(q).length > 500) {body.replaceChildren(note("検索語は500文字以内で入力してください。")); return;}
    const {signal, current: valid} = reads.begin(() => current() && input.value.trim() === q);
    body.replaceChildren(note("検索しています…"));
    let data;
    try {data = await api(route, params(q), {signal});} catch (error) {
      if (valid()) body.replaceChildren(readProblem(title + "に失敗しました。", error, runSearch));
      return;
    }
    if (valid()) render(body, data);
  }
  form.onsubmit = event => {event.preventDefault(); return runSearch();};
  box.append(el("h2", title), form, body);
  return {box};
}

function summarySearchAllSection(current) {
  return summarySearchSection(current, {
    title: "全患者MCS検索", className: "summary-search-all", placeholder: "キーワード（例: 発熱、処方変更）",
    help: "閲覧範囲内の全患者のMCS投稿を検索します。添付OCRが有効な場合は、読み取った文字も検索します。",
    empty: "検索キーワードを入力してください。", route: "search-all", params: q => scopeParams({q}),
    render: renderSummarySearchAll,
  });
}

function renderSummarySearchAll(body, data) {
  const items = data?.items || [];
  if (data?.scan_interrupted && !items.length) {
    body.replaceChildren(el("p", "時間内に検索を完了できませんでした。該当する投稿や添付があるかは確認できていません。", "state-note", {role: "status"}),
      el("p", "患者の範囲を絞るか、患者の投稿画面から検索してください。", "hc-quiet"));
    return;
  }
  const coverage = searchCoverageText(data?.coverage);
  if (!items.length) {
    const incomplete = coverage || data?.truncated;
    const nodes = [el("p", incomplete
      ? "検索できた範囲では一致する投稿・OCR記録は見つかりませんでした。"
      : "一致する投稿・OCR記録は見つかりませんでした。", "empty")];
    if (data?.truncated) {
      nodes.push(el("p", "上限に達したため、結果は一部です。", "hc-quiet", {role: "status"}));
    }
    if (coverage) nodes.push(el("p", coverage, "hc-quiet", {role: "status"}));
    body.replaceChildren(...nodes);
    return;
  }
  const list = el("ul", null, "summary-rows");
  for (const item of items) {
    const badge = chip(item.source === "attachment_ocr" ? "添付OCR" : "投稿", item.source === "attachment_ocr" ? "info" : "");
    const who = summaryOpen({project_id: item.project_id, message_id: item.message_id, name: item.patient_name}, item);
    const meta = el("span", [item.sender_name, item.page != null ? `p.${item.page}` : ""].filter(Boolean).join(" · "), "hc-quiet");
    list.append(el("li", null, "summary-row", badge, el("time", postTime(item.posted_at_ts), "summary-time"), who, meta, el("span", item.excerpt || "", "summary-text")));
  }
  const note = el("p", `${items.length}件表示${data.truncated ? "（上限に達したため一部のみ表示）" : ""}`, "hc-quiet", {role: "status"});
  body.replaceChildren(...(coverage ? [note, el("p", coverage, "hc-quiet", {role: "status"}), list] : [note, list]));
}

function summaryDrugSearchSection(current) {
  return summarySearchSection(current, {
    title: "薬剤辞書検索", className: "summary-drug-search", placeholder: "薬品名・一般名・コード",
    help: "承認済みの薬剤辞書から検索します。", empty: "検索する薬名を入力してください。",
    route: "drug-search", params: q => ({q}), render: renderSummaryDrugSearch,
  });
}

function renderSummaryDrugSearch(body, data) {
  const nodes = [];
  for (const line of data?.head || []) nodes.push(el("p", line, "hc-quiet"));
  const items = data?.items || [];
  if (!items.length) {
    nodes.push(el("p", data?.empty || "一致する候補はありません。", "empty"));
  } else {
    const list = el("ul", null, "summary-rows");
    for (const item of items) {
      const line = item.text || [item.name, item.generic_name, item.unit].filter(Boolean).join(" ／ ");
      list.append(el("li", null, "summary-row", el("span", line, "summary-text")));
    }
    nodes.push(list);
    if (data?.more) nodes.push(el("p", `ほか ${data.more}件あります。検索語を追加して絞り込んでください。`, "hc-quiet"));
  }
  body.replaceChildren(...nodes);
}

async function showSummaries() {
  const current = hcScreen(); markPatient(null);
  shell.heading("まとめ配信");
  const rail = el("nav", null, "summary-rail"), slots = el("div", null, "summary-slots"), pane = el("section", null, "summary-pane"), layout = el("div", null, "summary-layout");
  rail.setAttribute("aria-label", "まとめの一覧");
  const more = el("button", "以前のまとめを表示", "load-more"), feedback = el("div", null, "summary-feedback");
  more.hidden = true;
  rail.append(slots, el("div", null, "summary-paging", feedback, more));
  const status = el("div", "まとめを読み込んでいます…", "summary-status");
  status.setAttribute("role", "status");
  layout.append(rail, pane); layout.hidden = true;
  const summaryBox = el("div", null, "summary-mode-box", status, layout);
  const digestSection = summaryDigestSection(current);
  const searchSection = summarySearchAllSection(current);
  const drugSection = summaryDrugSearchSection(current);
  digestSection.box.hidden = true;
  searchSection.box.hidden = true;
  drugSection.box.hidden = true;
  let activeMode = "summaries";
  const modeBar = el("div", null, "summary-mode-bar");
  function switchMode(mode) {
    activeMode = mode;
    summaryBox.hidden = mode !== "summaries";
    digestSection.box.hidden = mode !== "digest";
    searchSection.box.hidden = mode !== "search";
    drugSection.box.hidden = mode !== "drugs";
    // New data redraws the screen on its first tab: hold it while another one is open.
    if (mode === "summaries") delete modeBar.dataset.keepSnapshot; else modeBar.dataset.keepSnapshot = "1";
    if (mode === "digest") digestSection.ensureLoaded();
    drawModeBar();
  }
  function drawModeBar() {
    const strip = tabs([
      ["summaries", "まとめ配信"],
      ["digest", "横断新着集計（1〜7日）"],
      ["search", "全患者MCS検索"],
      ["drugs", "薬剤辞書検索"],
    ], activeMode, switchMode, {label: "まとめ・横断機能の切替"});
    const restoreTabs = captureTabStripFocus(modeBar);
    modeBar.replaceChildren(strip);
    restoreTabs(strip);
  }
  drawModeBar();
  hcMain(modeBar, summaryBox, digestSection.box, searchSection.box, drugSection.box);
  const records = [], view = {filter: null, by: "section"};
  const buttons = new Map();
  let cursor = null, picked = null;
  const draw = focus => {
    if (focus || picked !== records[0] || view.filter || view.by !== "section") layout.dataset.keepSnapshot = "1";
    pane.replaceChildren(...summaryPane(picked, view, picked === records[0], draw));
    if (focus) pane.querySelector(focus)?.focus();
  };
  function pick(record, {focus = false} = {}) {
    picked = record;
    for (const [item, button] of buttons) button.setAttribute("aria-current", String(item === record));
    if (focus) buttons.get(record).focus();
    draw();
  }
  // ↑↓ (←→ on the phone strip) move between slots without leaving the rail: from the slot that holds the focus, which Tab
  // can move away from the picked one.
  slots.onkeydown = event => {
    const step = {ArrowDown: 1, ArrowRight: 1, ArrowUp: -1, ArrowLeft: -1}[event.key];
    const focused = records.findIndex(record => buttons.get(record) === event.target);
    const next = event.key === "Home" ? records[0] : event.key === "End" ? records.at(-1)
      : step && records[(focused >= 0 ? focused : records.indexOf(picked)) + step];
    if (next) {event.preventDefault(); pick(next, {focus: true});}
  };
  const read = () => api("summaries", scopeParams({cursor}));
  function append(data) {
    const first = !records.length;
    appendSummarySlots(slots, data.items, buttons, records.at(-1), pick);
    records.push(...data.items);
    cursor = data.next_cursor;
    more.hidden = !cursor;
    // A page of unreadable records can have a cursor but no usable slots.
    layout.hidden = !records.length && !cursor;
    status.hidden = records.length > 0;
    if (!records.length) {
      status.textContent = cursor ? "この期間に表示できるまとめはありません。前の期間も確認できます。"
        : "表示できるまとめはありません。配信されると、ここに表示します。";
      return cursor ? more : status;
    }
    if (first) pick(records[0]);
    return buttons.get(data.items[0]) || (cursor ? more : listEnd(feedback, "表示できるまとめはここまでです。"));
  }
  listContinuation({more, feedback, valid: current}, () => {
    layout.dataset.keepSnapshot = "1";
    return read();
  }, append, "以前のまとめを読み込めませんでした。");
  async function load() {
    let data;
    try {data = await read();} catch (error) {
      if (current()) status.replaceChildren(readProblem("まとめを読み込めませんでした。", error, load));
      return;
    }
    if (current()) append(data);
  }
  await load();
}
hcScreens.register("summary", {label: "まとめ配信", order: 70, navGroup: "office", show: () => showSummaries(), available: () => Boolean(hc.summary), listKind: "none"});
