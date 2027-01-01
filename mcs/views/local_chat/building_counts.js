"use strict";
// 単一建物の人数の見える化（#577）: 参考の表示。算定の可否は断定しない。

async function showBuildingCountsOffice() {
  shell.heading("建物ごとの人数");
  const current = hcTurn();
  const body = el("div");
  hcMain(officePage("building-counts", body));

  async function load(month) {
    body.replaceChildren(el("p", "読み込んでいます…", "hc-quiet is-loading", {role: "status"}));
    const data = await api("hc/building-counts", {month}, {signal: current.signal}).catch(() => null);
    if (!hc.page?.contains(body)) return;
    if (!data || !Array.isArray(data.items)) {
      body.replaceChildren(readProblem("人数を読み込めませんでした。", null, () => load(month)));
      return;
    }
    draw(data, month);
  }

  function draw(data, month) {
    body.replaceChildren();
    const picker = el("input", null, null, {type: "month", value: month, "aria-label": "表示する月"});
    picker.onchange = () => {if (picker.value) load(picker.value);};
    body.append(el("section", null, null, picker,
      el("p", "区分の人数は参考の表示です。算定の可否はレセコンと人が確かめます。", "hc-quiet")));
    if (!data.kinds?.length) {
      body.append(el("p", "数える訪問の種類の宣言がありません。", "hc-quiet"));
      return;
    }
    if (!data.items.length) {
      body.append(el("p", "この月に訪問のある建物はありません。", "hc-quiet"));
    }
    for (const item of data.items) {
      const lines = [el("p", `${item.name} — ${item.residents}人（${item.tier}の区分）`, null)];
      lines.push(el("p", `実施 ${item.done}人 ・ 予定 ${item.planned}人`
        + (item.to_next_tier ? ` ・ あと${item.to_next_tier}人で次の区分` : ""), "hc-quiet"));
      const previous = data.previous?.[item.facility_id];
      if (previous != null && previous !== item.residents) {
        lines.push(el("p", `前の月は ${previous}人`, "hc-quiet"));
      }
      body.append(el("article", null, "building-count-row", ...lines));
    }
    if (data.mid_month_changes?.length) {
      const notes = data.mid_month_changes.map(change =>
        el("p", `${change.on} に${change.kind}の予定・記録あり`, "hc-quiet"));
      body.append(el("section", null, "building-count-changes", el("h4", "月の途中の入退去"), ...notes));
    }
  }

  load(new Date().toISOString().slice(0, 7));
}

officeScreens.register("building-counts", {
  label: "建物ごとの人数",
  order: 51,
  show: () => showBuildingCountsOffice(),
});
