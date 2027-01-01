"use strict";
// 災害のときに確かめる患者の一覧（#666）: 地図なしで全操作ができる。未確認は安否の断定にしない。

const DISASTER_STATUS_LABELS = {reached: "連絡がついた", unreachable: "連絡がつかない", visited: "訪問した"};

async function showDisastersOffice() {
  shell.heading("災害のときの確認");
  const current = hcTurn();
  const body = el("div");
  hcMain(officePage("disasters", body));

  async function load() {
    body.replaceChildren(el("p", "読み込んでいます…", "hc-quiet is-loading", {role: "status"}));
    const data = await api("hc/disasters", {}, {signal: current.signal}).catch(() => null);
    if (!hc.page?.contains(body)) return;
    if (!data || !Array.isArray(data.items)) {
      body.replaceChildren(readProblem("災害の一覧を読み込めませんでした。", null, load));
      return;
    }
    draw(data.items);
  }

  function draw(items) {
    body.replaceChildren();
    const createForm = el("form", null, "disaster-create");
    const nameInput = el("input", null, null, {type: "text", required: true, maxlength: 60, placeholder: "災害・訓練の名前"});
    const kindPick = el("select", null, null, {"aria-label": "訓練か本番か"},
      new Option("訓練", "drill"), new Option("本番", "actual"));
    const dateInput = el("input", null, null, {type: "date", required: true, "aria-label": "始まった日"});
    createForm.append(nameInput, kindPick, dateInput, el("button", "始める", "text-button", {type: "submit"}));
    createForm.onsubmit = async event => {
      event.preventDefault();
      const answer = await hcPost("disaster.create", {values: {name: nameInput.value.trim(),
        kind: kindPick.value, started_on: dateInput.value}});
      if (answer) load();
    };
    body.append(el("section", null, null, el("h3", "災害・訓練を始める"), createForm));
    for (const item of items) {
      const open = el("button", "一覧を開く", "text-button disaster-open", {type: "button"});
      open.onclick = () => openRoster(item);
      const row = el("article", null, "disaster-row",
        el("p", `${item.name}（${item.kind_label}）${item.started_on} 開始${item.ended_on ? ` ・ ${item.ended_on} 終了` : ""}`, "hc-quiet"),
        open);
      body.append(row);
    }
    if (!items.length) body.append(el("p", "まだ災害・訓練の記録はありません。", "hc-quiet"));
  }

  async function openRoster(item) {
    const panel = el("section", null, "disaster-roster");
    panel.append(el("h3", `${item.name} の確認一覧`),
      el("p", "未確認は安否の結果ではありません。まだ確かめていない患者です。", "hc-quiet"));
    const rowsBox = el("div");
    panel.append(rowsBox);
    body.append(panel);
    const data = await api("hc/disaster-roster", {disaster_id: String(item.disaster_id)}).catch(() => null);
    if (!data?.items) {
      rowsBox.replaceChildren(readProblem("一覧を読み込めませんでした。", null, () => openRoster(item)));
      return;
    }
    rowsBox.replaceChildren(el("p",
      `未確認 ${data.counts.unconfirmed} ・ 連絡がついた ${data.counts.reached} ・ 連絡がつかない ${data.counts.unreachable} ・ 訪問した ${data.counts.visited}`, "hc-quiet"));
    for (const row of data.items) {
      const notes = row.annotations.length ? `（${row.annotations.join("・")}）` : "";
      const line = el("article", null, "disaster-patient",
        el("p", `${row.name}${notes} — ${row.status_label}`, "hc-quiet"),
        el("p", `${row.address || "住所 未登録"} ・ ${row.contact || "連絡先 未登録"}`, "hc-quiet"));
      if (!item.ended_on) {
        const actions = el("div", null, "schedule-buttons");
        for (const [value, label] of Object.entries(DISASTER_STATUS_LABELS)) {
          const reasonInput = el("input", null, null, {type: "text", placeholder: "経緯（必須）", maxlength: 200,
            "aria-label": `${row.name}の${label}の経緯`});
          const btn = el("button", label, "text-button disaster-record", {type: "button"});
          btn.onclick = async () => {
            if (!reasonInput.value.trim()) {
              reasonInput.focus();
              return;
            }
            const answer = await hcPost("disaster.record", {id: item.disaster_id,
              values: {patient_id: row.patient_id, status: value, reason: reasonInput.value.trim()}});
            if (answer) openRosterRefresh(item, panel);
          };
          actions.append(reasonInput, btn);
        }
        line.append(actions);
      }
      rowsBox.append(line);
    }
  }

  function openRosterRefresh(item, panel) {
    panel.remove();
    openRoster(item);
  }

  load();
}

officeScreens.register("disasters", {
  label: "災害のときの確認",
  order: 50,
  show: () => showDisastersOffice(),
});
