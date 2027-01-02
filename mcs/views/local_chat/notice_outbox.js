"use strict";
// 外への知らせと返信の確認（#674/#677/#1194 の画面）。宛先と本文を1件ずつ見て承認する。
// 送信そのものは既定で無効の定期処理の境界が担当し、この画面は行わない。承認は宛先・本文・版に結び、
// 版が変われば取り直しになる。権限がなければ操作を出さない（#1194）。

function outboxStateLabel(state) {
  return {unsent: "未送信", hand_edited: "手編集あり", approved: "承認済み", sent: "渡した",
    unknown: "結果不明", cancelled: "取消", obsolete: "不要になった案内", draft: "下書き",
    rejected: "拒まれた"}[state] || state;
}

function outboxTransmissionNotes(item) {
  const notes = [];
  if (item.state === "unknown") {
    notes.push(el("p", "結果が確定していません。自動では送り直しません。相手先で確かめてください。", "state-note"));
  } else if (item.state === "approved") {
    notes.push(el("p", "承認済みです。まだ送出されていなければ取消できます。", "hc-quiet"));
  }
  if (item.result_note) notes.push(el("p", item.result_note, "hc-quiet"));
  return notes;
}

function outboxCancelControl(actions, op, idKey, id, body, approved) {
  const drop = el("button", "取消", "text-button", {type: "button", "aria-label": `取消　${body.slice(0, 40)}`});
  drop.onclick = () => actions.submit({
    op, body: {[idKey]: id},
    review: {title: approved ? "承認済みの受付を取り消しますか" : "この下書きを取り消しますか",
      fields: [["本文", body]],
      description: approved ? "まだ送出されていない受付だけを取り消します。送信済み・結果不明は取り消せません。" : null,
      accept: "取消"},
    saved: "取り消しました。",
  });
  return drop;
}

function outboxNoticeRow(item, reload) {
  const text = `${item.day} ${item.time_before || "（不明）"} → ${item.time_after}`;
  const head = el("div", null, "outbox-row-head",
    el("strong", item.patient_name || `患者${item.patient_id}`),
    el("span", ` ${text}`, ""),
    el("span", outboxStateLabel(item.state), `outbox-state outbox-state-${item.state}`));
  const body = el("pre", item.body, "outbox-body");
  const notes = [];
  if (!item.project_id) notes.push(el("p", "MCS の部屋が結ばれていません。電話や紙で伝えてください。", "state-note"));
  notes.push(...outboxTransmissionNotes(item));
  const actions = recordActions(`${item.patient_name} ${text}の操作`, reload);
  if (item.state === "unsent" || item.state === "hand_edited") {
    const approve = el("button", "承認", "text-button", {type: "button",
      "aria-label": `承認　${item.patient_name} ${text}`});
    approve.onclick = () => actions.submit({
      op: "notice-draft.approve",
      body: {draft_id: item.draft_id, reason: ""},
      review: {title: "この知らせを承認しますか", fields: [["宛先", item.project_id ? `部屋 ${item.project_id}` : "（部屋なし）"],
        ["本文", item.body], ["予定の版", String(item.schedule_version)]],
        description: "承認は宛先・本文・予定の版に結びつきます。変われば取り直しになります。",
        reason: {label: "理由（必須）", required: true}, accept: "承認"},
      saved: "承認しました。送信はこの画面では行いません。",
    });
    actions.controls.append(approve);
  }
  if (item.state === "unsent" || item.state === "hand_edited" || item.state === "approved") {
    actions.controls.append(outboxCancelControl(actions, "notice-draft.cancel", "draft_id", item.draft_id,
      item.body, item.state === "approved"));
  }
  return el("li", null, "outbox-row", head, body, ...notes, actions.box);
}

function outboxReplyRow(item, reload) {
  const head = el("div", null, "outbox-row-head",
    el("strong", item.patient_name || `患者${item.patient_id}`),
    el("span", ` 返信（元の投稿 ${item.parent_post}）`, ""),
    el("span", outboxStateLabel(item.state), `outbox-state outbox-state-${item.state}`));
  const body = el("pre", item.body, "outbox-body");
  const notes = outboxTransmissionNotes(item);
  const actions = recordActions(`${item.patient_name} 返信の操作`, reload);
  if (item.state === "draft") {
    const approve = el("button", "承認", "text-button", {type: "button",
      "aria-label": `承認　${item.patient_name} 返信`});
    approve.onclick = () => actions.submit({
      op: "reply.approve",
      body: {reply_id: item.reply_id, reason: ""},
      review: {title: "この返信を承認しますか", fields: [["宛先", `部屋 ${item.project_id}`],
        ["本文", item.body], ["元の投稿の版", String(item.parent_version)]],
        description: "本文は人が書いたものだけです。承認は本文・部屋・元の投稿の版に結びつきます。",
        reason: {label: "理由（必須）", required: true}, accept: "承認"},
      saved: "承認しました。送信はこの画面では行いません。",
    });
    actions.controls.append(approve);
  }
  if (item.state === "draft" || item.state === "approved") {
    actions.controls.append(outboxCancelControl(actions, "reply.cancel", "reply_id", item.reply_id,
      item.body, item.state === "approved"));
  }
  return el("li", null, "outbox-row", head, body, ...notes, actions.box);
}

async function showOutboxOffice() {
  shell.heading("送信の確認");
  const current = hcTurn();
  const body = el("div");
  hcMain(officePage("outbox", body));

  async function load() {
    body.replaceChildren(el("p", "読み込んでいます…", "hc-quiet is-loading", {role: "status"}));
    const [noticesData, repliesData] = await Promise.all([
      api("hc/notice-drafts", {states: "unsent,hand_edited,approved,unknown"}, {signal: current.signal}).catch(() => null),
      api("hc/reply-drafts", {}, {signal: current.signal}).catch(() => null),
    ]);
    if (!hc.page?.contains(body)) return;
    if (!noticesData || !repliesData) {
      body.replaceChildren(readProblem("送信の確認を読み込めませんでした。", null, load));
      return;
    }
    draw(noticesData.items || [], repliesData.items || []);
  }

  function draw(notices, replies) {
    const parts = [];
    parts.push(el("p", "外へ出す知らせと返信を1件ずつ確認します。承認は宛先・本文・版に結びつき、変われば取り直しになります。まとめての承認はありません。送信はこの画面からは行わず、結果不明は自動で送り直しません。", "hc-quiet"));
    const noticeList = el("ul", null, "outbox-list");
    for (const item of notices) noticeList.append(outboxNoticeRow(item, load));
    parts.push(card("予定の知らせ", notices.length ? [noticeList] : [el("p", "確認する知らせはありません。", "state-note")], {wide: true}));
    const replyList = el("ul", null, "outbox-list");
    for (const item of replies) replyList.append(outboxReplyRow(item, load));
    parts.push(card("返信", replies.length ? [replyList] : [el("p", "確認する返信はありません。", "state-note")], {wide: true}));
    body.replaceChildren(...parts);
  }

  await load();
}

officeScreens.register("outbox", {label: "送信の確認", order: 47, show: () => showOutboxOffice(),
  available: () => hc.enabled});
