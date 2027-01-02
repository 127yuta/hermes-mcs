"use strict";
// 割当の案と訪問の窓（#699/#700 の画面尾）。
// 案は読取りだけ。確定は既存の予定の画面で行い、ここでは変えない。

const ASSIGN_STATE = {already: "担当あり", proposal: "案あり", unassigned: "入れられる職員なし"};

async function showAssignOffice() {
  shell.heading("割当の案");
  const current = hcTurn();
  const body = el("div");
  hcMain(officePage("assign", body));

  const dayInput = el("input", null, "", {type: "date", value: siteToday()});
  const picker = el("div", null, "output-period", el("div", null, "hc-section-body",
    el("label", null, "", el("span", "日付　"), dayInput),
    el("p", "案だけで予定は変わりません。確定は予定の画面で人が行います。", "hc-quiet")));
  const host = el("div");

  async function load() {
    host.replaceChildren(el("p", "案を読み込んでいます…", "hc-quiet is-loading", {role: "status"}));
    const data = await api("hc/assignment-proposals", {day: dayInput.value}, {signal: current.signal}).catch(() => null);
    if (!hc.page?.contains(body)) return;
    if (!data) {
      host.replaceChildren(readProblem("案を読み込めませんでした。", null, load));
      return;
    }
    const parts = [];
    if (!data.items.length) {
      parts.push(el("p", "その日の予定はありません。", "state-note"));
    } else {
      const list = el("ul", null, "staff-assignments-list");
      for (const item of data.items) {
        const row = el("li", null, "",
          el("strong", item.patient_name || `患者${item.patient_id ?? "?"}`),
          el("span", `　${item.start_time || "時刻未定"}`),
          el("span", `　${ASSIGN_STATE[item.state] || item.state}`));
        if (item.staff_name) row.append(el("span", `　→ ${item.staff_name}`));
        const rejected = Object.entries(item.rejected || {});
        if (rejected.length) {
          const names = data.staff_names || {};
          row.append(el("p", `入らない: ${rejected.map(([sid, why]) => `${names[sid] || sid}は${why}`).join("、")}`, "hc-quiet"));
        }
        list.append(row);
      }
      parts.push(list);
      if (data.unassigned) parts.push(el("p", `入れられない予定が ${data.unassigned} 件あります。`, "visit-caution"));
    }
    parts.push(el("p", data.note || "", "hc-quiet"));
    host.replaceChildren(card(`${data.day} の割当の案`, parts));
  }

  dayInput.onchange = load;
  body.append(picker, host);
  load();
}

officeScreens.register("assign", {label: "割当の案", order: 45, show: () => showAssignOffice(),
  available: () => typeof hc !== "undefined" && hc.enabled});

const WINDOW_STATUS = {proposal: "提案", planned: "予定あり", overdue: "限度を超える見込み"};

async function showWindowsOffice() {
  shell.heading("訪問の窓");
  const current = hcTurn();
  const body = el("div");
  hcMain(officePage("visit-windows", body));

  const plus = (iso, n) => {const d = new Date(iso + "T00:00:00"); d.setDate(d.getDate() + n); return d.toISOString().slice(0, 10);};
  const todayInput = el("input", null, "", {type: "date", value: siteToday()});
  const endInput = el("input", null, "", {type: "date", value: plus(siteToday(), 30)});
  const picker = el("div", null, "output-period", el("div", null, "hc-section-body",
    el("label", null, "", el("span", "起点の日　"), todayInput),
    el("label", null, "", el("span", "　期間の終わり　"), endInput),
    el("p", "目標は終了日の3日前、限度は2日前。提案だけで確定しません。", "hc-quiet")));
  const host = el("div");

  async function load() {
    host.replaceChildren(el("p", "窓を読み込んでいます…", "hc-quiet is-loading", {role: "status"}));
    const data = await api("hc/pharmacy/visit-windows", {today: todayInput.value, period_end: endInput.value}, {signal: current.signal}).catch(() => null);
    if (!hc.page?.contains(body)) return;
    if (!data) {
      host.replaceChildren(readProblem("窓を読み込めませんでした。", null, load));
      return;
    }
    const parts = [];
    if (!data.items.length) {
      parts.push(el("p", "期間に窓のある患者はいません。", "state-note"));
    } else {
      const rows = data.items.map(item => el("tr", null, "",
        el("th", item.patient_name || `患者${item.patient_id}`),
        el("td", WINDOW_STATUS[item.status] || item.status),
        el("td", item.medication_end || "—"),
        el("td", item.earliest || "—"),
        el("td", item.target || "—"),
        el("td", item.limit || "—")));
      parts.push(el("div", null, "table-scroll",
        el("table", null, "",
          el("thead", null, "", el("tr", null, "", el("th", "患者"), el("th", "状態"), el("th", "終了日"), el("th", "最早"), el("th", "目標"), el("th", "限度"))),
          el("tbody", null, "", ...rows))));
      const overdue = data.items.filter(item => item.status === "overdue");
      if (overdue.length) parts.push(el("p", `${overdue.length} 人は間隔の決まりと限度が両立しません。別に確かめてください。`, "visit-caution"));
    }
    if (data.frequency_unknown?.length) {
      parts.push(el("p", `頻度や服用期間が確定待ちで窓を出せない患者が ${data.frequency_unknown.length} 人います: ${data.frequency_unknown.map(item => item.patient_name || item.patient_id).join("、")}`, "hc-quiet"));
    }
    parts.push(el("p", data.note || "", "hc-quiet"));
    host.replaceChildren(card("訪問の窓", parts));
  }

  todayInput.onchange = endInput.onchange = load;
  body.append(picker, host);
  load();
}

officeScreens.register("visit-windows", {label: "訪問の窓", order: 44, show: () => showWindowsOffice(),
  available: () => typeof hc !== "undefined" && hc.enabled});
