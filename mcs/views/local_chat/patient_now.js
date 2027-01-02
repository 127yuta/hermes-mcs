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
const NOW_MISSING = {meal: "食事の区分", component: "食事の種類", condition: "測定条件", scale: "尺度", side: "左右", action: "動作",
  aid: "補助具", sleep: "睡眠の区分", elimination: "排泄の区分", window: "集計期間", basis: "1回量・1日量の別", unit: "単位",
  clock: "時刻", day: "日付", value: "値"};
// Only what the record states: a day stays a day, and another day is always named. The stamps are already in JST.
function nowWhen(at, precision) {
  if (!at) return "日時不明";
  const day = at.slice(0, 10), clock = precision === "minute" ? at.slice(11, 16) : "";
  if (day === siteToday()) return clock || "今日（時刻不明）";
  return [dayLabel(day), clock].filter(Boolean).join(" ");
}
const nowSubject = subject => NOW_SUBJECTS[subject] ? el("span", `対象 ${NOW_SUBJECTS[subject]}`, "hc-quiet") : null;
// One matter can need attention for several reasons at once. They share a row and each one stays named.
function nowConcerns(attention) {
  const found = new Map();
  for (const entry of attention) {
    const key = JSON.stringify([entry.item, entry.label, entry.subject]);
    if (!found.has(key)) found.set(key, {...entry, reasons: [], refs: []});
    const row = found.get(key);
    row.reasons.push(entry.reason);
    row.refs = [...new Set([...row.refs, ...entry.refs])];
  }
  return [...found.values()];
}
function nowState(row) {
  const {current, previous, comparison} = row;
  const value = seen => seen.text ?? "値を読み取れていません";
  const before = previous ? `前回 ${value(previous)}（${nowWhen(previous.observed_at, previous.precision)}${previous.corrected ? "・訂正" : ""}）`
    : comparison === "not_comparable" ? "前回の値は未確定" : "前回の記録は見つかりません";
  return {item: row.item, missing: row.missing, lines: [el("span", row.label), nowSubject(row.subject),
    el("strong", current ? value(current) : "直近の値は未確認", "state-values"),
    current && el("span", nowWhen(current.observed_at, current.precision)), current?.corrected && chip("訂正", "info"),
    el("span", before, "hc-quiet"), current && previous && comparison !== "comparable" && chip("比較不可", "muted")],
    parts: [["直近", current], ["前回", previous]].filter(([, seen]) => seen)
      .map(([label, seen]) => ({label: `${label}　${nowWhen(seen.observed_at, seen.precision)}`, refs: seen.refs}))};
}
function nowConcern(row) {
  return {item: row.item, reasons: row.reasons, parts: [{refs: row.refs}], lines: [el("span", row.label), nowSubject(row.subject),
    ...row.reasons.map(reason => chip(...(NOW_REASONS[reason] || ["要確認", "warn"])))]};
}
function nowPlan(row) {
  return {item: row.item, parts: [{refs: row.refs}], lines: [el("span", row.label), el("span", nowWhen(row.at, row.precision)),
    chip(row.kind === "conditional" ? "条件付き" : "予定", "planned"),
    row.passed && el("span", "予定の日時を過ぎています。実施は未確認です。", "state-note")]};
}
// ``data`` is the checked answer that carries ``now``, a list with one entry for each readable room. ``ctx`` is the reader:
// channel, live(), read(kind, values, signal), sheet (openDetail's access, null in the open room), signal,
// denied(error), links(entry, index), the patient's own records about the same matter, and render (renderPanel), given only
// in the open room: an item's history is read by room alone, so a patient's sheet has no way to recheck its link there.
function patientNow(data, ctx) {
  if (!Array.isArray(data?.now) || !data.now.length) return [];
  const ids = channelIds(ctx.channel), cards = [];
  if (!data.now.every(room => ids.includes(room.project_id))) throw new Error("患者の部屋を確認できません。");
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
      `記録 ${source.recorded_at == null ? "不明" : postTime(source.recorded_at)}`,
      source.received_at != null && `取得 ${postTime(source.received_at)}`].filter(Boolean).join(" ・ ");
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
  function entry({lines, parts, item, reasons = [], missing = []}, room) {
    const line = el("span", null, "state-lines", ...lines.filter(Boolean));
    if (!parts.some(part => part.refs.length)) return el("div", null, "now-fixed", line);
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
          const source = room.sources[ref];
          return [source ? [source.message_id, source.attachment_id, source.page].join("-") : "", source];
        }));
        for (const source of posts.values()) {
          const box = el("div", null, "now-source", label ? el("strong", label) : null);
          sources.append(box);
          reading.push(original(box, room.project_id, source, read));
        }
      }
      const undecided = missing.map(key => NOW_MISSING[key]).filter(Boolean);
      if (undecided.length) body.append(el("p", `原文から決められない項目　${undecided.join("・")}`, "hc-quiet"));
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
    const room = data.now.find(part => part.project_id === id);
    const side = ids.length > 1 ? roomSource({room_kind: ["medical", "patient"][position]}) : "";
    const box = card(side ? `患者のいま（${side}）` : "患者のいま", [], {wide: true});
    box.className += " patient-now actor-restricted";
    box.refreshActor = box.refreshActorRead = live;
    cards.push(box);
    if (!room || room.version !== 1) {
      box.append(el("p", "この部屋の患者のいまは未確認です。", "state-note"));
      return;
    }
    const concerns = nowConcerns(room.attention), caution = row => row.reasons.includes("allergy_report");
    const groups = [["要確認", concerns.filter(row => !caution(row)).map(nowConcern)], ["薬剤の注意", concerns.filter(caution).map(nowConcern)],
      ["いまの状態", room.rows.map(nowState)], ["予定", room.plans.map(nowPlan)],
      ["未反映", room.pending.map(({reason, count: posts}) =>
        ({parts: [], lines: [el("span", (NOW_PENDING[reason] || "状況不明") + (posts == null ? "" : `　${posts}件`))]}))]]
      .filter(([, rows]) => rows.length);
    const note = {ok: "", partial: "一部の記録は未反映か未確認です。", empty: "この範囲で該当する記録は見つかりません。"}[room.status]
      ?? "患者のいまは未確認です。必要な記録は原文で確認してください。";
    if (note) box.append(el("p", note, room.status === "empty" ? "hc-quiet" : "state-note"));
    const headings = groups.map(([label, rows]) => el("h4", `${label}（${rows.length}件）`, "", {tabIndex: -1}));
    // Nothing that needs attention is cut. A long list instead says what follows it and leads there.
    if (concerns.length > 3 && groups.length > 1) box.append(el("nav", null, "sheet-jumps", {"aria-label": `${side}患者のいまの中の移動`},
      headings.map(heading => el("button", heading.textContent, "chip chip-link", {type: "button", onclick: () => {
        heading.focus({preventScroll: true});
        heading.scrollIntoView({block: "start"});
      }}))));
    groups.forEach(([, rows], index) => box.append(headings[index], ...rows.map(row => entry(row, room))));
  });
  return cards;
}
