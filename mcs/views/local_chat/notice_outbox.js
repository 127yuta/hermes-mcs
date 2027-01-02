"use strict";
// 外への知らせと返信の確認（#674/#677/#1194 の画面）。宛先と本文を1件ずつ見て承認する。
// 送信そのものは別の処理（まだ実装されていません）。承認は宛先・本文・版に結び、
// 版が変われば取り直しになる。権限がなければ操作を出さない（#1194）。

function outboxStateLabel(state) {
  return {unsent: "未送信", hand_edited: "手編集あり", approved: "承認済み", sent: "渡した",
    unknown: "結果不明", cancelled: "取消", obsolete: "不要になった案内", draft: "下書き",
    rejected: "拒まれた"}[state] || state;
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
  notes.push(el("p", "送信の処理はまだ実装されていません。承認は記録されますが、外へは出ません。", "hc-quiet"));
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
      saved: "承認しました。送信の処理ができるまで外へは出ません。",
    });
    const drop = el("button", "取消", "text-button", {type: "button",
      "aria-label": `取消　${item.patient_name} ${text}`});
    drop.onclick = () => actions.submit({
      op: "notice-draft.cancel", body: {draft_id: item.draft_id},
      review: {title: "この知らせを取り消しますか", fields: [["本文", item.body]], accept: "取消"},
      saved: "取り消しました。",
    });
    actions.controls.append(approve, drop);
  }
  return el("li", null, "outbox-row", head, body, ...notes, actions.box);
}

function outboxReplyRow(item, reload) {
  const head = el("div", null, "outbox-row-head",
    el("strong", item.patient_name || `患者${item.patient_id}`),
    el("span", ` 返信（元の投稿 ${item.parent_post}）`, ""),
    el("span", outboxStateLabel(item.state), `outbox-state outbox-state-${item.state}`));
  const body = el("pre", item.body, "outbox-body");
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
      saved: "承認しました。送信の処理ができるまで外へは出ません。",
    });
    const drop = el("button", "取消", "text-button", {type: "button",
      "aria-label": `取消　${item.patient_name} 返信`});
    drop.onclick = () => actions.submit({
      op: "reply.cancel", body: {reply_id: item.reply_id},
      review: {title: "この返信を取り消しますか", fields: [["本文", item.body]], accept: "取消"},
      saved: "取り消しました。",
    });
    actions.controls.append(approve, drop);
  }
  return el("li", null, "outbox-row", head, body, actions.box);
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
    parts.push(el("p", "外へ出す知らせと返信を1件ずつ確認します。承認は宛先・本文・版に結びつき、変われば取り直しになります。まとめての承認はありません。", "hc-quiet"));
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
