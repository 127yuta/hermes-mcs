"use strict";
// 依頼元ごとの面と挨拶の記録（#723）の画面。一覧は日数で並べるだけ——順位・点数・評価は付けない。
// 挨拶の記録は追記だけで、誤りは打ち消しの行で直す。職員ごとの件数は出さない。

function partnerDays(since) {
  if (!since) return "—";
  const days = Math.floor((Date.now() - new Date(since + "T00:00:00").getTime()) / 86400000);
  return days < 0 ? since : `${days} 日前`;
}

async function showPartnersOffice({organization: initial = null} = {}) {
  shell.heading("依頼元");
  const current = hcTurn();
  const body = el("div");
  hcMain(officePage("partners", body));

  async function load() {
    body.replaceChildren(el("p", "読み込んでいます…", "hc-quiet is-loading", {role: "status"}));
    const data = await api("hc/partners", {today: siteToday()}, {signal: current.signal}).catch(() => null);
    if (!hc.page?.contains(body)) return;
    if (!data || !Array.isArray(data.items)) {
      body.replaceChildren(readProblem("依頼元を読み込めませんでした。", null, load));
      return;
    }
    draw(data);
  }

  function draw(data) {
    const parts = [];
    parts.push(el("p", data.note || "", "hc-quiet"));
    if (!data.items.length) {
      parts.push(el("p", "依頼元（事業所）はまだありません。関係機関の登録から追加できます。", "state-note"));
    } else {
      const rows = el("tbody");
      for (const item of data.items) {
        const line = el("tr", null, "",
          el("th", null, "", el("button", item.name, "text-button", {type: "button",
            onclick: () => showDetail(item.organization_id)})),
          el("td", String(item.active_patients)),
          el("td", partnerDays(item.last_referral_date)),
          el("td", partnerDays(item.last_visit_date)));
        rows.append(line);
      }
      const table = el("table", null, "duty-grid",
        el("thead", null, "", el("tr", null, "",
          el("th", "依頼元"), el("th", "患者"), el("th", "最後の依頼"), el("th", "最後の挨拶"))), rows);
      parts.push(card("依頼元の一覧", [el("div", null, "table-scroll", table)], {wide: true}));
    }
    const detailHost = el("div");
    parts.push(detailHost);
    body.replaceChildren(...parts);
    if (initial) showDetail(Number(initial));

    async function showDetail(organizationId) {
      detailHost.replaceChildren(el("p", "読み込んでいます…", "hc-quiet is-loading", {role: "status"}));
      const page = await api("hc/partner-overview", {organization: organizationId, today: siteToday()},
        {signal: current.signal}).catch(() => null);
      if (!hc.page?.contains(body)) return;
      if (!page) {
        detailHost.replaceChildren(readProblem("依頼元の面を読み込めませんでした。", null, () => showDetail(organizationId)));
        return;
      }
      drawDetail(page, detailHost);
    }
  }

  function drawDetail(page, host) {
    const parts = [];
    parts.push(el("p", page.source_note || "", "hc-quiet"));
    const counts = el("p", null, "",
      el("strong", `関係する患者 ${page.active_patients} 人`),
      el("span", `（全 ${page.patients.length} 人）`, "hc-quiet"));
    parts.push(counts);
    if (page.referrals.length) {
      const list = el("ul", null, "staff-assignments-list");
      for (const row of page.referrals.slice(0, 10)) {
        const stage = typeof REFERRAL_STAGE_LABELS !== "undefined" ? (REFERRAL_STAGE_LABELS[row.stage] || row.stage) : row.stage;
        list.append(el("li", `${row.referral_date}　${row.name}　${stage}`));
      }
      parts.push(card("依頼の経過", [list]));
    } else {
      parts.push(el("p", "この名前の依頼はまだありません。", "hc-quiet"));
    }
    const visits = el("ul", null, "staff-assignments-list");
    for (const row of page.partner_visits) {
      const item = el("li", null, "", el("span", `${row.on_date}　${row.kind_label}${row.note ? `　${row.note}` : ""}`));
      const actions = recordActions(`${row.on_date} ${row.kind_label}の操作`, load);
      const undo = el("button", "打ち消し", "text-button", {type: "button",
        "aria-label": `打ち消し　${row.on_date} ${row.kind_label}`});
      undo.onclick = () => actions.submit({
        op: "partner-visit.reverse", body: {partner_visit: row.partner_visit_id},
        review: {title: "この記録を打ち消しますか", fields: [["記録", `${row.on_date} ${row.kind_label}`]],
          description: "元の行は消えず、打ち消しの行が残ります。打ち消しは取り消せません。", accept: "打ち消し"},
        saved: "打ち消しました。",
      });
      actions.controls.append(undo);
      item.append(actions.box);
      visits.append(item);
    }
    const adder = sectionAdder("＋ 挨拶・説明を記録", saved => recordForm("partner-visit", [
      ["on_date", "日付（必須）", "date"],
      ["kind", "種類（必須）", "select", {greeting: "挨拶", explanation: "説明", study: "勉強会", materials: "資料を渡した", phone: "電話"}],
      ["note", "メモ（200字まで）", "text"],
    ], null, saved, {
      createLabel: "記録",
      request: (_record, values) => ({op: "partner-visit.record", body: {
        organization: page.organization_id, on_date: values.on_date, kind: values.kind, note: values.note || ""}}),
    }));
    parts.push(card("挨拶・説明の記録", page.partner_visits.length ? [visits, adder.area] : [el("p", "記録はまだありません。", "hc-quiet"), adder.area],
      {wide: true, actions: [adder.button]}));
    host.replaceChildren(card(`${page.name} の面`, parts, {wide: true}));
  }

  await load();
}

officeScreens.register("partners", {label: "依頼元", order: 49, show: options => showPartnersOffice(options),
  available: () => hc.enabled});
