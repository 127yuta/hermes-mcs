"use strict";
// 事業所の状況ボード（#550）: 今日の訪問の数・未割当・不在の人数・未確認の申し送りを1枚に。
// 職員ごとの数字は出さない（評価に使わない）。率・順位・点数は付けない。
// 未取得は0件と区別する。

function officeBoardRows(page) {
  const rows = [];
  const v = page.visits || {};
  const total = (v.planned || 0) + (v.done || 0) + (v.cancelled || 0);
  rows.push(el("p", null, "",
    el("strong", `今日の訪問 ${total} 件`),
    el("span", `（予定 ${v.planned || 0}・実施 ${v.done || 0}・取消 ${v.cancelled || 0}）`, "hc-quiet")));
  if (page.unassigned > 0) rows.push(el("p", `担当の決まっていない訪問が ${page.unassigned} 件あります。`, "state-note"));
  rows.push(el("p", `不在の患者: ${page.absent_patients} 人`, "hc-quiet"));
  if (page.sheet_lines_unconfirmed === null) {
    rows.push(el("p", "申し送りの未確認は読めませんでした（未取得。0件ではありません）。", "hc-quiet"));
  } else if (page.sheet_lines_unconfirmed > 0) {
    rows.push(el("p", `未確認の申し送り: ${page.sheet_lines_unconfirmed} 行`, "hc-quiet"));
  }
  rows.push(el("p", page.note || "職員ごとの数字は出しません。率・順位・点数は付けません。", "hc-quiet"));
  return rows;
}

function officeBoardCard(signal) {
  const body = el("div", null, "hc-section-body", el("p", "読み込んでいます…", "hc-quiet is-loading", {role: "status"}));
  const box = card("事業所の状況", [body]);
  (async () => {
    const page = await api("hc/office-board", {day: siteToday()}, {signal}).catch(() => null);
    if (signal?.aborted || !box.isConnected) return;
    if (!page || !page.visits) {
      body.replaceChildren(readProblem("事業所の状況を読み込めませんでした。", null, null));
      return;
    }
    body.replaceChildren(...officeBoardRows(page));
  })();
  return box;
}
