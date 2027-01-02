"use strict";
// 患者のいま: what the latest checked records of a room say, above the work to open. Reading it confirms nothing.
// The server settles every value, order and comparison. This only names them and opens the originals they rest on.
const NOW_REASONS = {conflicting: ["相反する報告", "warn"], allergy_report: ["MCSの記載", "warn"],
  invalidated: ["根拠の投稿が編集・削除済み", "warn"], source_withdrawn: ["根拠の取消し", "warn"],
  correction: ["訂正の対象が未確認", "warn"], order_unknown: ["順序不明", "warn"], time_unknown: ["時点不明", "muted"],
  unconfirmed: ["関係未確認", "warn"], insufficient: ["値を読み取れていません", "muted"],
  partial_extraction: ["一部を読み取れていません", "muted"]};
const NOW_PENDING = {awaiting_publication: "最新のまとめは未公開", awaiting_analysis: "解析待ちの投稿",
  acquisition_incomplete: "MCSの記録の取得が未完了", analysis_held: "解析未完了・要確認", analysis_off: "解析は停止の設定",
  analysis_unknown: "解析状況は不明", generation_paused: "まとめの作成を一時停止中"};
const NOW_SUBJECTS = {family: "家族", other: "ほかの人", unknown: "未確認"};
const NOW_MISSING = {site: "部位", meal: "食事の区分", component: "食事の種類", condition: "測定条件", scale: "尺度", side: "左右",
  action: "動作", aid: "補助具", sleep: "睡眠の区分", elimination: "排泄の区分", window: "集計期間", basis: "1回量・1日量の別", unit: "単位",
  clock: "時刻", day: "日付", value: "値"};
const NOW_PLANS = {conditional: "条件付き", visit: "予定", other: "予定"};
const NOW_STATUS = {ok: "", partial: "一部の記録は未反映か未確認です。", empty: "この範囲で該当する記録は見つかりません。"};
const NOW_UNSURE = "患者のいまは未確認です。必要な記録は原文で確認してください。";
const NOW_UNREAD = "MCSの投稿で確認してください。";
// Every part is checked before it is read: one that is not as agreed is named as unconfirmed, and the rest stays on screen.
const nowRefs = refs => Array.isArray(refs) ? refs.filter(ref => typeof ref === "string") : [];
const nowNamed = row => typeof row?.label === "string" && row.label !== "";
const nowSeen = seen => seen === null || Array.isArray(seen?.refs) &&
  [seen.text, seen.observed_at].every(value => value === null || typeof value === "string");
// What such a row still has: its name and its originals, never a value.
const nowUnread = (row, refs, {subject = null, chips = []} = {}) => ({item: typeof row?.item === "string" ? row.item : null, parts: [{refs}],
  lines: [el("span", nowNamed(row) ? row.label : "項目 未確認"), subject, ...chips,
    el("span", `内容を確認できません。${NOW_UNREAD}`, "state-note")]});
// Only what the record states: a day stays a day, and another day is always named. The stamps are already in JST.
function nowWhen(at, precision) {
  if (at === null) return "日時不明";
  const day = typeof at === "string" ? at.slice(0, 10) : "";
  if (!/^\d{4}-\d{2}-\d{2}$/.test(day) || Number.isNaN(Date.parse(day))) return "時点 未確認";
  const clock = precision === "minute" ? /^T(\d{2}:\d{2})/.exec(at.slice(10))?.[1] : "";
  if (precision !== "day" && !clock) return "時点 未確認";
  if (day === siteToday()) return clock || "今日（時刻不明）";
  return [dayLabel(day), clock].filter(Boolean).join(" ");
}
// A word the screen does not know is never dropped, and never taken for one it knows.
const nowWord = (words, key, other) => Object.hasOwn(words, key) ? words[key] : other;
// Only the patient's own record goes without a mark.
const nowSubject = subject => subject === "patient" ? null : el("span", `対象 ${nowWord(NOW_SUBJECTS, subject, "未確認")}`, "hc-quiet");
// The record such a reason rests on is gone or taken back. No row opens it, whatever else cites it.
const nowGone = reason => reason === "invalidated" || reason === "source_withdrawn";
// One matter can need attention for several reasons at once. They share a row, and each one stays named with its own records.
function nowConcerns(attention) {
  const found = new Map();
  for (const entry of attention) {
    const sound = nowNamed(entry) && Array.isArray(entry.refs);
    const key = sound ? JSON.stringify([entry.item, entry.label, entry.subject]) : found.size;
    if (!found.has(key)) found.set(key, {...entry, sound, reasons: [], cited: new Map()});
    const row = found.get(key);
    row.reasons.push(entry?.reason);
    for (const ref of nowRefs(entry?.refs)) row.cited.set(ref, [...(row.cited.get(ref) || []), entry.reason]);
  }
  return [...found.values()];
}
// ``disputed`` has the records of the reports that disagree. A value that rests on one of them is never shown without saying so.
function nowState(row, disputed) {
  const {current, previous, comparison} = row ?? {};
  if (!nowNamed(row) || !nowSeen(current) || !nowSeen(previous) || !Array.isArray(row.missing))
    return nowUnread(row, [...nowRefs(current?.refs), ...nowRefs(previous?.refs)], {subject: nowSubject(row?.subject)});
  const value = seen => seen.text ?? "値を読み取れていません", contested = seen => seen.refs.some(ref => disputed.has(ref));
  // Only a value the server set against this one is called the last one. Another stays with its original, in the open row.
  const last = previous && comparison === (current ? "comparable" : "no_current");
  const before = last ? `前回 ${value(previous)}（${nowWhen(previous.observed_at, previous.precision)}${previous.corrected === true ? "・訂正" : ""}${
    contested(previous) ? "・相反する報告" : ""}）`
    : previous ? null : comparison === "no_previous" ? "前回の記録は見つかりません" : "前回の値は未確定";
  return {item: row.item, missing: row.missing, lines: [el("span", row.label), nowSubject(row.subject),
    el("strong", current ? value(current) : "直近の値は未確認", "state-values"),
    current && el("span", nowWhen(current.observed_at, current.precision)), current?.corrected === true && chip("訂正", "info"),
    current && contested(current) && chip(...NOW_REASONS.conflicting),
    before ? el("span", before, "hc-quiet") : chip("比較不可", "muted")],
    parts: [["直近", current], [last ? "前回" : "比較不可", previous]].filter(([, seen]) => seen).flatMap(([label, seen]) => [
      {label: `${label}　${nowWhen(seen.observed_at, seen.precision)}`, refs: seen.refs},
      // What was corrected is opened as an original only. Its value is no longer one.
      {label: `訂正前の記録　${nowWhen(seen.observed_at, seen.precision)}`, refs: nowRefs(seen.correction_refs).filter(ref => !seen.refs.includes(ref))}])};
}
function nowConcern(row) {
  const named = reason => nowWord(NOW_REASONS, reason, ["要確認", "warn"]), chips = row.reasons.map(reason => chip(...named(reason)));
  // An edited or deleted post took with it whose record it was. The server's "unknown" then tells nothing of the person.
  const subject = row.subject === "unknown" && row.reasons.every(reason => reason === "invalidated") ? null : nowSubject(row.subject);
  if (!row.sound) return {...nowUnread(row, [...row.cited.keys()], {subject, chips}), reasons: row.reasons};
  const parts = new Map();
  for (const [ref, reasons] of row.cited) {
    const label = row.reasons.length > 1 ? reasons.map(reason => named(reason)[0]).join("・") : "";
    parts.set(label, [...(parts.get(label) || []), ref]);
  }
  return {item: row.item, reasons: row.reasons, parts: [...parts].map(([label, refs]) => ({label, refs})),
    lines: [el("span", row.label), subject, ...chips]};
}
function nowPlan(row) {
  if (!nowNamed(row) || !Array.isArray(row.refs)) return nowUnread(row, nowRefs(row?.refs));
  return {item: row.item, parts: [{refs: row.refs}], lines: [el("span", row.label), el("span", nowWhen(row.at, row.precision)),
    chip(nowWord(NOW_PLANS, row.kind, "予定・条件"), "planned"),
    row.passed === true && el("span", "予定の日時を過ぎています。実施は未確認です。", "state-note")]};
}
// ``data`` is the checked answer that carries ``now``, a list with one entry for each readable room. ``ctx`` is the reader:
// channel, live(), read(kind, values, signal), sheet (openDetail's access, null in the open room), signal,
// denied(error), links(entry, index), the patient's own records about the same matter, and render (renderPanel), given only
// in the open room: an item's history is read by room alone, so a patient's sheet has no way to recheck its link there.
function patientNow(data, ctx) {
  if (data?.now == null || data.now.length === 0) return [];
  const ids = channelIds(ctx.channel), cards = [], rooms = Array.isArray(data.now) ? data.now : [];
  if (!rooms.every(room => room?.project_id == null || ids.includes(room.project_id))) throw new Error("患者の部屋を確認できません。");
  const retire = () => {
    for (const box of cards) box.replaceChildren(el("p", "患者または閲覧範囲が変わりました。画面を更新してください。", "state-note"));
  };
  const live = () => ctx.live() || (retire(), false);
  const refused = error => ctx.denied?.(error) && (retire(), true);
  const readPost = async (project, message, revision, signal) => {
    const row = await readEvidence(project, message, (kind, values) => ctx.read(kind, values, signal));
    if (revision != null && row.source_revision !== revision) throw new Error("投稿が変わりました。画面を更新してください。");
    return row;
  };
  const showPost = (row, opener, attachment) => live() && openDetail(row, {fromEvidence: true, expandOriginal: true, opener,
    sheet: ctx.sheet, focusAttachments: attachment});
  // Each original is read on its own, so one that cannot be read leaves the other on screen.
  async function original(box, project, source, read) {
    if (source?.message_id == null) {
      box.append(el("p", "投稿との対応がないため、ここから原文は開けません。", "state-note"));
      return;
    }
    const attachment = source.source === "attachment_ocr";
    const times = [attachment && (source.page ? `添付 ${source.page}ページ` : "添付資料"),
      `記録 ${Number.isFinite(source.recorded_at) ? postTime(source.recorded_at) : "不明"}`,
      Number.isFinite(source.received_at) && `取得 ${postTime(source.received_at)}`].filter(Boolean).join(" ・ ");
    const head = el("p", times, "hc-quiet"), body = el("div");
    box.append(head, body);
    const load = async () => {
      if (!read.current()) return;
      body.replaceChildren(el("p", "原文を読み込んでいます…", "state-note is-loading", {role: "status"}));
      try {
        const row = await readPost(project, source.message_id, source.revision, read.signal);
        if (!read.current()) return;
        const open = el("button", attachment ? "添付を開く" : "投稿を開く", "text-button",
          {type: "button", "aria-controls": "detail", "aria-expanded": "false"});
        open.onclick = () => showPost(row, open, attachment);
        const from = [row.sender_name || "投稿者未取得", row.organization, row.profession].filter(Boolean).join(" · ");
        body.replaceChildren(el("p", from, "hc-quiet"), postBody(row), open);
      } catch (error) {
        if (read.current() && !refused(error)) body.replaceChildren(readProblem("原文を取得できませんでした。", error, load));
      }
    };
    await load();
  }
  async function history(target, project, item, page, reads, follow = false) {
    const read = reads.begin(() => target.isConnected && live());
    target.replaceChildren(el("p", "経過を読み込んでいます…", "state-note is-loading", {role: "status"}));
    try {
      const answer = await patientApi("panel", {project, section: "states", state_item: item, page: page || null}, read.signal);
      if (!read.current()) return;
      // A pair answers as a whole, under the room that was asked for.
      if (answer.state_item !== item || answer.project_id !== project || !sameChannel({...answer, project_id: ids[0]}, ctx.channel) ||
          answer.snapshot?.generation_id !== data.snapshot?.generation_id) throw new Error("記録が更新されました。画面を更新してください。");
      const panel = ctx.render(answer.panel, next => history(target, project, item, next, reads, true), async (hit, opener) => {
        if (!read.current()) return;
        try {
          const row = await readPost(hit.project_id ?? project, hit.message_id, hit.source_revision, read.signal);
          if (read.current()) return showPost(row, opener, hit.source_revision == null);
        } catch (error) {
          if (read.current() && !refused(error)) fail(error);
        }
      });
      target.replaceChildren(panel);
      const heading = panel.querySelector("h2");
      if (!follow || ![document.body, null].includes(document.activeElement)) return;
      heading.tabIndex = -1;
      heading.focus({preventScroll: true});
      heading.scrollIntoView({block: "nearest"});
    } catch (error) {
      if (read.current() && !refused(error))
        target.replaceChildren(readProblem("経過を読み込めませんでした。", error, () => history(target, project, item, page, reads, true)));
    }
  }
  let count = 0;
  // A row opens in place, so closing it, by its heading or Escape, is the way back. Nothing under it outlives it.
  function entry({lines, parts: cited, item, reasons = [], missing = []}, room, side, gone) {
    const parts = cited.map(part => ({...part, refs: part.refs.filter(ref => !gone.has(ref))}));
    const line = el("span", null, "state-lines", ...lines.filter(Boolean), side ? el("span", side, "hc-quiet") : null);
    const undecided = [...new Set(missing.map(key => nowWord(NOW_MISSING, key, "その他の項目")))];
    const unsettled = undecided.length ? el("p", `原文から決められない項目　${undecided.join("・")}`, "hc-quiet") : null;
    if (!parts.some(part => part.refs.length)) return el("div", null, "now-fixed", line, unsettled);
    const index = count++, body = el("div", null, "now-evidence");
    const row = el("details", null, "hc-details now-entry", {"data-now": String(index)}, el("summary", null, "", line), body);
    const originals = panelReads(ctx.signal), past = panelReads(ctx.signal);
    bindDisclosureEscape(row);
    row.ontoggle = () => {
      originals.cancel();
      past.cancel();
      body.replaceChildren();
      if (!row.open || !live()) return;
      const read = originals.begin(() => row.open && row.isConnected && live());
      const sources = el("div", null, "state-comparison"), reading = [];
      for (const {label, refs} of parts) {
        const posts = new Map(refs.map(ref => {
          const source = room.sources?.[ref];
          return [source ? [source.message_id, source.attachment_id, source.page].join("-") : "", source];
        }));
        for (const source of posts.values()) {
          const box = el("div", null, "now-source", label ? el("strong", label) : null);
          sources.append(box);
          reading.push(original(box, room.project_id, source, read));
        }
      }
      if (unsettled) body.append(unsettled);
      body.append(sources);
      const actions = el("div", null, "now-actions"), target = el("div");
      if (item && ctx.render) {
        const toggle = el("button", "経過を見る", "text-button", {type: "button", "aria-expanded": "false"});
        toggle.onclick = () => {
          if (!live()) return;
          const open = toggle.getAttribute("aria-expanded") !== "true";
          toggle.setAttribute("aria-expanded", String(open));
          toggle.textContent = open ? "経過を閉じる" : "経過を見る";
          if (open) return history(target, room.project_id, item, 0, past);
          past.cancel();
          target.replaceChildren();
        };
        actions.append(toggle);
      }
      actions.append(...(ctx.links?.({item, reasons}, index) || []));
      body.append(actions, target);
      return Promise.all(reading);
    };
    return row;
  }
  ids.forEach((id, position) => {
    const room = rooms.find(part => part?.project_id === id);
    const side = ids.length > 1 ? roomSource({room_kind: ["medical", "patient"][position]}) : "";
    const box = card(side ? `患者のいま（${side}）` : "患者のいま", [], {wide: true});
    box.className += " patient-now actor-restricted";
    box.refreshActor = box.refreshActorRead = live;
    cards.push(box);
    if (!room || room.version !== 1) {
      box.append(el("p", "この部屋の患者のいまは未確認です。", "state-note"));
      return;
    }
    const listed = (rows, draw) => Array.isArray(rows) ? rows.map(draw) : null;
    const attention = Array.isArray(room.attention), concerns = attention ? nowConcerns(room.attention) : [];
    const citedFor = wanted => new Set((attention ? room.attention : []).filter(entry => wanted(entry?.reason)).flatMap(entry => nowRefs(entry.refs)));
    const gone = citedFor(nowGone), disputed = citedFor(reason => reason === "conflicting");
    const caution = row => row.reasons.includes("allergy_report");
    // A group without its list has no rows to count. It is named all the same, as it may hold what needs attention.
    const groups = [...(attention ? [["要確認", concerns.filter(row => !caution(row)).map(nowConcern)],
      ["薬剤の注意", concerns.filter(caution).map(nowConcern)]] : [["要確認・薬剤の注意", null]]),
      ["いまの状態", listed(room.rows, row => nowState(row, disputed))], ["予定", listed(room.plans, nowPlan)],
      ["未反映", listed(room.pending, entry => ({parts: [], lines: [el("span", nowWord(NOW_PENDING, entry?.reason, "状況不明") +
        (Number.isSafeInteger(entry?.count) ? `　${entry.count}件` : ""))]}))]].filter(([, rows]) => !rows || rows.length);
    // An answer whose word and rows disagree is neither a finding nor an empty record.
    const agreed = room.status === "partial" || (room.status === "ok") === groups.length > 0;
    const note = agreed ? nowWord(NOW_STATUS, room.status, NOW_UNSURE) : NOW_UNSURE;
    if (note) box.append(el("p", note, agreed && room.status === "empty" ? "hc-quiet" : "state-note"));
    if (!room.sources || typeof room.sources !== "object") box.append(el("p", `原文との対応は未確認です。${NOW_UNREAD}`, "state-note"));
    const headings = groups.map(([label, rows]) => el("h4", `${label}（${rows ? `${rows.length}件` : "未確認"}）`, "", {tabIndex: -1}));
    // Nothing that needs attention is cut. A long list instead says what follows it and leads there.
    if (concerns.length > 3 && groups.length > 1) box.append(el("nav", null, "sheet-jumps", {"aria-label": `${side}患者のいまの中の移動`},
      headings.map(heading => el("button", heading.textContent, "chip chip-link", {type: "button", onclick: () => {
        heading.focus({preventScroll: true});
        heading.scrollIntoView({block: "start"});
      }}))));
    groups.forEach(([, rows], index) => box.append(headings[index],
      ...(rows ? rows.map(row => entry(row, room, side, gone)) : [el("p", `この区分は未確認です。${NOW_UNREAD}`, "state-note")])));
  });
  return cards;
}
