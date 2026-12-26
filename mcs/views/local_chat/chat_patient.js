"use strict";
// Patient details belong to the channel that opened them. The ledger resolves the
// person on demand. Never use a name or a cached post to infer the room's owner.
function chatReviewButton(cs) {
  const hasEvents = hc.meta?.modules?.some(({name}) => hc.modules[name]?.reviewEvents);
  const button = el("button", hasEvents ? "処方・経過" : "経過", "chip chip-link chat-review-open",
    {type: "button", "aria-controls": "detail", "aria-expanded": "false"});
  // The header mounts before the first response identifies all the rooms for this patient.
  const ready = () => cs.loaded && !cs.stale && cs.generation === state.generation && cs.unit?.includes(cs.project);
  button.sync = () => {
    const disabled = !ready();
    // Closing a review can return focus here just as the column becomes stale.
    if (disabled && document.activeElement === button) chatFocusHead(cs);
    button.disabled = disabled;
  };
  button.sync();
  button.onclick = () => {
    if (state.detailPatient?.cs === cs && state.detailOpener === button) return closeDetail();
    if (!chatColumnShown(cs) || !ready()) {
      return showNotice("患者の列を読み直してから開いてください。");
    }
    return openChatReview(cs, button);
  };
  return button;
}
const reviewId = value => Number.isSafeInteger(value) && value > 0;
function chatReviewMatches(data, ctx) {
  const id = data?.patient?.patient_id, room = data?.mcs;
  if (!reviewId(id) || ctx.patient != null && ctx.patient !== id || data.clinical_restricted ||
      !scopeAllowsPatient(id) || room?.kind !== "patient_room" || !sameChannel(room, ctx.room) ||
      !visibleChannel(room) || data.review?.project_id !== room.project_id) return false;
  const sources = data.review_project_ids ?? [data.review.project_id], ids = channelIds(room);
  if (!Array.isArray(sources) || ids.length !== sources.length || !ids.every((pid, i) => pid === sources[i])) return false;
  const valid = row => ids.includes(row?.project_id) && reviewId(row.message_id);
  const sections = data.review.sections, values = data.review.measurements;
  return Array.isArray(sections) && sections.every(group => Array.isArray(group?.items) && group.items.every(valid)) &&
    (!values || Array.isArray(values.items) && values.items.every(valid));
}

async function openChatReview(cs, opener, restore = {}) {
  const scope = chatScopeSig(), screen = hc.view, generation = state.generation, column = cs.el;
  const ids = [...(cs.unit || [])], room = {project_id: ids[0], kind: "patient_room"};
  if (ids.length > 1) room.project_ids = ids;
  const ctx = {cs, opener, room, patient: restore.patient, filter: restore.filter || "timeline", anchor: restore.anchor,
    expanded: restore.expanded || new Set()};
  const active = () => !closingSession && hc.enabled && hc.mode === "chats" && hc.view === screen &&
    scope === chatScopeSig() && generation === state.generation && opener.isConnected && column === cs.el &&
    chatColumnState.get(cs.key) === cs && chatWorkspace.columns.includes(cs.key) && !cs.stale &&
    cs.generation === generation && ids.includes(cs.project) && ids.join(",") === cs.unit?.join(",") &&
    visibleChannel(room) && (ctx.patient == null || scopeAllowsPatient(ctx.patient));
  if (!active()) return;
  ++chatOpenTurn; // This choice supersedes any pending patient-info navigation.
  const panel = el("div", null, "chat-review",
    el("p", "経過を読込中…", "hc-quiet is-loading", {role: "status"}));
  const request = openItemPanel(panel, opener);
  const controller = detailReads = globalThis.AbortController ? new AbortController() : null;
  state.detailPatient = ctx;
  state.detailProject = cs.project;
  $("detail-title").textContent = "患者の経過";
  $("detail-position").textContent = "";
  const live = () => state.detailRequest === request && ctx.current();
  ctx.current = () => state.detailPatient === ctx && active();
  ctx.refresh = () => {
    if (!active()) return;
    return openChatReview(cs, opener, {patient: ctx.patient, filter: ctx.filter, anchor: ctx.anchor, expanded: ctx.expanded});
  };
  const linked = candidate => ctx.current() && candidate?.kind === room.kind && sameChannel(candidate, room);
  const get = (kind, params, signal) => patientApi(kind, scopeParams({patient: ctx.patient, ...params}), signal);
  ctx.sheet = {chatPatient: ctx, room, scope: hc.scope, current: ctx.current, read: async (...args) => {
    try {
      return await readLinkedPost(room, ctx.patient, linked, get, ...args);
    } catch (error) {
      if (ctx.current() && (patientScopeDenied(error) || error?.code === "patient_link_changed")) {
        closeDetail();
        showNotice("患者と投稿元を照合できませんでした。");
      }
      throw error;
    }
  }};
  ctx.source = async (row, button, key) => {
    if (!live() || !button.isConnected) return;
    const turn = ++ctx.sourceTurn;
    const current = () => live() && turn === ctx.sourceTurn && button.isConnected;
    const content = button.textContent;
    button.setAttribute("aria-busy", "true");
    button.classList.add("is-loading");
    try {
      const source = await readEvidence(row.project_id, row.message_id,
        (kind, args) => ctx.sheet.read(kind, args, controller?.signal));
      if (!current()) return;
      ctx.anchor = key;
      return openDetail(source, {fromEvidence: true, expandOriginal: true, sheet: ctx.sheet, opener,
        onReaderClose: ctx.refresh});
    } catch (error) {
      if (current()) {
        button.textContent = "再取得";
        button.setAttribute("aria-label", content + "を取得できません。もう一度読み込む");
        ctx.notice.textContent = "投稿を取得できませんでした。";
      }
    } finally {
      button.removeAttribute("aria-busy");
      button.classList.remove("is-loading");
    }
  };
  ctx.sourceTurn = 0;
  try {
    // The detail panel stays visible even when the user maximizes another column.
    const data = await chatQueueSideRead(null,
      () => get("hc/patient-workspace", {project: cs.project, part: "chat"}, controller?.signal), live);
    if (!live()) return;
    if (!chatReviewMatches(data, ctx)) {
      panel.replaceChildren(el("p", "患者と投稿元を照合できませんでした。", "state-note", {role: "alert"}));
      return;
    }
    ctx.patient = ctx.sheet.patient = data.patient.patient_id;
    ctx.name = data.patient.name;
    $("detail-title").textContent = ctx.name;
    $("detail-position").textContent = "患者ID " + ctx.patient + " ・ " + ids.map(id => "MCS ID " + id).join(" / ");
    renderChatReview(panel, data, ctx);
  } catch (error) {
    if (!live()) return;
    const denied = patientScopeDenied(error) || ["patient_link_ambiguous", "patient_not_linked"].includes(error?.code);
    panel.replaceChildren(denied
      ? el("p", "患者と対応付けた個人の部屋で開けます。", "state-note", {role: "alert"})
      : readProblem("患者の経過を取得できませんでした。", error, ctx.refresh));
  }
}

// Post times are not measurement times. Only a source-checked calendar date
// can place an observation beside a date-only event from a ledger module.
function reviewPostDay(ts) {
  if (!Number.isFinite(ts)) return "";
  const date = new Date(ts * 1000 + 9 * 3600e3);
  return Number.isFinite(date.getTime()) ? date.toISOString().slice(0, 10) : "";
}
function reviewContext(row) {
  const parts = [];
  if (row.text_kind !== "action") {
    parts.push(subjectLabels[row.subject] || "対象未確認");
    if (row.reported_subject && row.reported_subject !== row.subject && row.reported_subject !== "unspecified") {
      parts.push("記載対象 " + (subjectLabels[row.reported_subject] || "未確認"));
    }
    const time = row.temporal || {};
    const period = time.period || row.temporality;
    if (row.revision_state === "retracted") parts.push("撤回済み");
    else if (row.revision_state === "corrected") parts.push("訂正前");
    else if (row.revision_state === "source_withdrawn") parts.push("根拠未確認");
    else if (period === "past" || row.view_bucket === "history") parts.push("過去");
    if (period === "future" || period === "planned") parts.push("予定");
    if (time.unknown) parts.push("時点未確認");
    if (time.negated || row.mention?.negated || row.assertion === "negated") parts.push("否定");
  }
  if (row.unverified || row.mention?.unverified) parts.push("未確認");
  if (row.reply_conflict) parts.push("完了・取消の記録あり");
  else if (row.reply_evaluation === "unavailable") parts.push("返信の状況を取得できません");
  else if (row.state_label) parts.push(row.state_label);
  return parts.join(" ・ ");
}
function reviewSource(ctx, row, key, label = "原文") {
  const button = el("button", label, "text-button chat-review-source", {type: "button"});
  button.setAttribute("aria-label", label + "を開く　MCS ID " + row.project_id + " 投稿" + row.message_id);
  button.onclick = () => button.getAttribute("aria-busy") !== "true" && ctx.source(row, button, key);
  if (ctx.anchor === key) ctx.returnButton = button;
  return button;
}
function reviewPostSummary(row) {
  if (row.text_kind === "action") return el("p", row.action || row.text);
  const quote = row.quote || row.text;
  if (!quote) return null;
  // Extracted numbers without their scope are unsafe to repeat. Values are shown
  // only by reviewMeasurementEntry, after the original and the date were checked.
  const fields = (row.details || []).filter(d => d.label && typeof d.value === "string" &&
    d.value && quote.includes(d.value) && !["value", "unit"].includes(d.key));
  const excluded = row.summary_allowed === false || row.revision_state || row.unverified ||
    row.mention?.unverified || row.mention?.negated ||
    row.temporal?.negated || row.assertion === "negated" || row.category === "observations";
  const preview = excluded ? [] : fields.slice(0, 2).map(d => d.label + " " + d.value);
  const excerpt = el("details", null, "review-excerpt", el("summary", preview.join("　") || "記載箇所"),
    el("blockquote", quote));
  return excerpt;
}
// Keep only disclosure keys for this review. Returning from a source re-reads the patient's current records.
function restoreReviewDisclosure(ctx, box, key) {
  box.open = ctx.expanded.has(key) || Boolean(ctx.returnButton && box.contains(ctx.returnButton));
  box.ontoggle = () => {
    if (!box.isConnected) return;
    if (box.open) ctx.expanded.add(key); else ctx.expanded.delete(key);
  };
}
function reviewPostEntry(ctx, group, row) {
  const attachment = row.source_kind === "attachment_ocr";
  const key = [group.key, row.project_id, row.message_id, row.id].join("-");
  const top = el("div", null, "review-entry-top",
    el("strong", row.text_kind === "action" ? "依頼" : group.label),
    el("span", reviewContext(row), "review-context"),
    reviewSource(ctx, row, key, attachment ? "元の投稿" : "原文"));
  const summary = reviewPostSummary(row);
  if (summary?.matches("details")) restoreReviewDisclosure(ctx, summary, "excerpt-" + key);
  const entry = el("article", null, "review-entry review-post-entry", top, summary);
  // A request is a recorded action. It is never formatted as a direct quotation.
  const meta = el("small", row.source, "review-origin");
  entry.append(meta);
  const replies = (row.reply_events || []).filter(event => reviewId(event.message_id) &&
    (event.project_id == null || event.project_id === row.project_id));
  if (replies.length) {
    const list = el("details", null, "review-replies", el("summary", "返信の記録 " + replies.length + "件"));
    for (const event of replies) {
      const reply = {project_id: row.project_id, message_id: event.message_id};
      const state = {done: "完了", cancel: "取消"}[event.reply_state] || "返信";
      list.append(el("div", null, "review-entry-top",
        el("span", fmt(event.posted_at_ts) + (event.same_time_unordered ? " ・ 同時刻" : "")),
        reviewSource(ctx, reply, key + "-reply-" + reply.message_id, state + "の投稿")));
    }
    restoreReviewDisclosure(ctx, list, "replies-" + key);
    entry.append(list);
  }
  return entry;
}
function reviewMeasurementEntry(ctx, row) {
  const key = ["value", row.project_id, row.message_id, row.attachment_id, row.page, row.day,
    row.label, row.value, row.unit, row.condition].join("-");
  const top = el("div", null, "review-entry-top", el("strong", row.date_kind === "observed_on" ? "観察" : "測定"),
    el("span", row.condition, "review-context"),
    reviewSource(ctx, row, key, row.attachment_id ? "元の投稿" : "原文"));
  const entry = el("article", null, "review-entry review-value", top,
    el("p", null, "", el("span", row.label + "　"), el("strong", row.value + " " + row.unit)));
  if (row.attachment_id) entry.append(el("small", "添付" + row.attachment_id + " ・ " + row.page + "ページ", "review-origin"));
  return entry;
}
function reviewCoverage(review) {
  const notes = [], measured = review.measurements;
  if (review.analysis_incomplete) notes.push("解析が完了していません");
  if (!measured) notes.push("測定値は未取得です");
  if (measured?.incomplete) {
    const reasons = measured.reasons || [];
    if (reasons.includes("read_failed")) notes.push("測定記録を取得できませんでした");
    if (reasons.includes("source_limit")) notes.push("測定記録は各部屋50出典まで照合");
    if (reasons.includes("source_unavailable")) notes.push("測定記録の一部は原文未取得");
    if (!reasons.length || reasons.includes("analysis_incomplete") && !review.analysis_incomplete) {
      notes.push("測定記録は一部未確認です");
    }
  }
  if (measured?.unconfirmed) notes.push("測定日・対象など未確認 " + measured.unconfirmed + "件");
  if (measured?.truncated) notes.push("測定記録 " + measured.total + "件のうち最新" + measured.items.length + "件");
  const truncated = review.sections.filter(group => group.truncated);
  if (truncated.length) notes.push(truncated.map(g => g.label + " " + g.total + "件中" + g.items.length + "件").join("、"));
  const box = el("div", null, "review-coverage");
  if (notes.length) box.append(el("p", notes.join(" ・ "), "state-note"));
  if (review.status?.length) box.append(el("details", null, "", el("summary", "取得状況"),
    review.status.map(line => el("p", line))));
  return box;
}

function reviewTimeline(ctx, data, target) {
  // Show timed posts in posting order inside the day. Date-only records are
  // grouped separately at the top of that day. No assumed administration time.
  const entries = [], review = data.review;
  for (const {name} of hc.meta?.modules || []) {
    const render = hc.modules[name]?.reviewEvents;
    if (render) entries.push(...render(data.workspace_modules?.[name], target));
  }
  for (const value of review.measurements?.items || []) {
    entries.push({day: value.day, node: () => reviewMeasurementEntry(ctx, value)});
  }
  for (const group of review.sections) {
    for (const row of group.items) {
      // The checks tab keeps all measurement mentions, including undated and
      // unconfirmed ones. The timeline uses the verified measurements above.
      if (row.category === "observations") continue;
      entries.push({day: reviewPostDay(row.posted_at_ts), ts: row.posted_at_ts, node: () => reviewPostEntry(ctx, group, row)});
    }
  }
  entries.sort((a, b) => b.day.localeCompare(a.day) ||
    (a.ts == null ? b.ts == null ? 0 : -1 : b.ts == null ? 1 : b.ts - a.ts));
  if (!entries.length) {
    target.append(el("p", "表示できる経過はありません。", "hc-quiet"));
    return;
  }
  let at = 0, day, group;
  function appendPage() {
    const limit = Math.min(at + 24, entries.length);
    while (at < limit) {
      const event = entries[at++];
      if (event.day !== day) {
        day = event.day;
        const unordered = day && event.ts == null && entries[at]?.day === day;
        const heading = el("h3", day ? dayLabel(day) : "日時未取得", "review-day-label");
        if (unordered) heading.append(el("small", "同日内は順不同"));
        group = el("section", null, "review-day", heading);
        target.append(group);
      }
      group.append(event.node());
    }
  }
  do {appendPage();} while (ctx.anchor && !ctx.returnButton && at < entries.length);
  if (at < entries.length) {
    const more = el("button", "過去の経過を表示", "button review-more", {type: "button"});
    more.onclick = () => {
      const previous = group.lastElementChild;
      more.remove();
      appendPage();
      if (at < entries.length) target.append(more);
      const first = previous.nextElementSibling || previous.parentElement.nextElementSibling;
      if (first) {first.tabIndex = -1; first.focus();}
    };
    target.append(more);
  }
}
function reviewGroups(ctx, review, target) {
  for (const group of review.sections) {
    const title = el("summary", null, "", el("strong", group.label), el("span", group.total + "件"), icon("chevron"));
    const body = el("div", null, "review-group-body");
    const box = el("details", null, "review-group", title, body);
    if (!group.items.length) {
      body.append(el("p", review.analysis_incomplete ? "解析済みの記載なし" : "該当する記載なし", "hc-quiet"));
    }
    for (const row of group.items) body.append(reviewPostEntry(ctx, group, row));
    if (group.truncated) body.append(el("p", "最新" + group.items.length + "件を表示", "hc-quiet"));
    restoreReviewDisclosure(ctx, box, "group-" + group.key);
    target.append(box);
  }
}
function renderChatReview(panel, data, ctx) {
  const patient = data.patient, review = data.review;
  const controls = el("div", null, "review-nav", {role: "group", "aria-label": "経過の表示"});
  const body = el("div", null, "review-body");
  const tabs = new Map();
  const display = (filter, restore = false) => {
    if (!ctx.current()) return;
    ctx.filter = filter;
    ctx.returnButton = null;
    if (!restore) ctx.anchor = null;
    for (const [key, tab] of tabs) tab.setAttribute("aria-pressed", String(key === filter));
    body.replaceChildren();
    if (filter === "checks") reviewGroups(ctx, review, body);
    else reviewTimeline(ctx, data, body);
    if (ctx.returnButton) {
      ctx.returnButton.focus({preventScroll: true});
      ctx.returnButton.scrollIntoView({block: "center"});
    }
  };
  for (const [key, title] of [["timeline", "時系列"], ["checks", "確認事項"]]) {
    const tab = el("button", title, "text-button", {type: "button"});
    tab.onclick = () => {if (ctx.filter !== key) display(key);};
    controls.append(tab);
    tabs.set(key, tab);
  }
  const open = el("button", "患者情報へ", "text-button review-chart", {type: "button"});
  open.onclick = () => ctx.current() && openPatient(ctx.patient);
  controls.append(open);
  ctx.notice = el("p", "", "state-note", {role: "alert"});
  const info = patientAlerts(patient, data.profile_sections || []);
  panel.replaceChildren();
  if (info) panel.append(info);
  panel.append(controls, ctx.notice, reviewCoverage(review), body);
  display(ctx.filter, true);
}
