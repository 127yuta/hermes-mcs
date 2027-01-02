"use strict";
// 拠点（店舗）の台帳（#657）の画面。拠点が1つもなければ台帳は今までどおり動く。
// 廃止は行を消さず、過去の記録の読み替えを変えない。職員・患者の割当は職員・患者の画面で行う。

async function showSitesOffice() {
  shell.heading("拠点");
  const current = hcTurn();
  const body = el("div");
  hcMain(officePage("sites", body));

  async function load() {
    body.replaceChildren(el("p", "読み込んでいます…", "hc-quiet is-loading", {role: "status"}));
    const data = await api("hc/sites", {include_retired: 1}, {signal: current.signal}).catch(() => null);
    if (!hc.page?.contains(body)) return;
    if (!data || !Array.isArray(data.items)) {
      body.replaceChildren(readProblem("拠点を読み込めませんでした。", null, load));
      return;
    }
    draw(data);
  }

  function draw(data) {
    const parts = [];
    parts.push(el("p", data.note || "", "hc-quiet"));
    if (!data.items.length) {
      parts.push(el("p", "拠点はまだありません。登録しなくても台帳はこれまでどおり事業所全体として動きます。", "state-note"));
    } else {
      const list = el("ul", null, "staff-assignments-list");
      for (const row of data.items) {
        const text = `${row.name}${row.address ? `　${row.address}` : ""}　職員 ${row.staff}・患者 ${row.patients}${row.active ? "" : "　（廃止）"}`;
        const item = el("li", null, "", el("span", text));
        if (staffCanManage() && row.active) {
          const actions = recordActions(`${text}の操作`, load);
          const drop = el("button", "廃止", "text-button", {type: "button", "aria-label": `廃止　${text}`});
          drop.onclick = () => actions.submit({
            op: "site.retire", body: {site: row.site_id},
            review: {title: "この拠点を廃止しますか", fields: [["拠点", row.name]],
              description: "行は残り、所属も残ります。過去の記録の読み替えは変わりません。新しい割当はできなくなります。", accept: "廃止"},
            saved: "廃止しました。",
          });
          actions.controls.append(drop);
          item.append(actions.box);
        }
        list.append(item);
      }
      parts.push(el("div", null, "hc-section-body", list));
    }
    if (staffCanManage()) {
      const adder = sectionAdder("＋ 拠点を登録", saved => recordForm("site", [
        ["name", "名前（必須）", "text"],
        ["address", "住所"],
        ["note", "備考"],
      ], null, saved, {
        createLabel: "登録",
        request: (_record, values) => ({op: "site.create", body: {
          name: values.name, address: values.address || "", note: values.note || ""}}),
      }));
      parts.push(card("拠点の登録", [el("p", "職員の所属は複数可、患者の担当拠点は1つです。割当は職員・患者の画面で行います。", "hc-quiet"), adder.area],
        {wide: true, actions: [adder.button]}));
    }
    body.replaceChildren(...parts);
  }

  await load();
}

officeScreens.register("sites", {label: "拠点", order: 48, show: () => showSitesOffice(),
  available: () => hc.enabled});
