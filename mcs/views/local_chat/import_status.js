"use strict";
// 取込の状態（#632）: 取込元ごとの最後の受付・保留・記録の状態。ファイルの中身は出さない。

function importStateText(state) {
  return {unmatched: "結び待ち", ready: "反映待ち", reflected: "反映済み", unimportable: "取り込めない",
    superseded: "置き換えられた", parsed: "受付済み", held: "保留", invalid: "読めない"}[state] || state;
}

async function showImportStatusOffice() {
  shell.heading("取込の状態");
  const current = hcTurn();
  const body = el("div");
  hcMain(officePage("import-status", body));

  async function load() {
    body.replaceChildren(el("p", "読み込んでいます…", "hc-quiet is-loading", {role: "status"}));
    const data = await api("hc/import-status", {}, {signal: current.signal}).catch(() => null);
    if (!hc.page?.contains(body)) return;
    if (!data || !Array.isArray(data.sources)) {
      body.replaceChildren(readProblem("取込の状態を読み込めませんでした。", null, load));
      return;
    }
    draw(data);
  }

  function draw(data) {
    const parts = [el("p", "外のシステムから受け取ったファイルの状態です。ファイルの中身はここには出しません。", "hc-quiet")];
    if (!data.sources.length) {
      parts.push(el("p", "まだファイルを受け取っていません。", "state-note"));
    }
    for (const source of data.sources) {
      const lines = [el("h4", source.source)];
      lines.push(el("p", `最後の受付: ${source.last_received ? new Date(source.last_received * 1000).toLocaleString("ja-JP") : "なし"}`
        + ` ・ 受付 ${source.batches}件`, "hc-quiet"));
      const states = Object.entries(source.records || {});
      if (states.length) {
        lines.push(el("p", states.map(([state, n]) => `${importStateText(state)} ${n}件`).join(" ・ "), "hc-quiet"));
      }
      if (source.held_batches || source.invalid_batches) {
        const holds = el("ul", null, "hc-quiet");
        for (const hold of source.hold_reasons || []) {
          holds.append(el("li", `${hold.filename || "ファイル"} — ${importStateText(hold.state)}（${hold.hold_reason}）`));
        }
        lines.push(el("p", `保留 ${source.held_batches}件 ・ 読めない ${source.invalid_batches}件`, "state-note"), holds);
      }
      parts.push(card("取込元", lines));
    }
    if (data.unmatched_total) {
      parts.push(el("p", `患者に結ばれていない記録が ${data.unmatched_total}件あります。`
        + "「外部番号の照合」で結ぶと反映できるようになります。", "state-note"));
    }
    body.replaceChildren(...parts);
  }

  await load();
}

officeScreens.register("import-status", {
  label: "取込の状態", order: 48,
  show: () => showImportStatusOffice(),
  available: () => hc.enabled});
