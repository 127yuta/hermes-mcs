"use strict";
// 職員の勤務の表（#656）: 職員×日の割当を直した日だけ入れる月の表。勤怠管理ではない。
// 日の読取りは「日ごとの割当 ＞ 休みの予定 ＞ 曜日の既定」。表は印刷とCSVの出力は #650 に譲る。

function shiftKindMap(grid) {
  return Object.fromEntries((grid.kinds || []).map(kind => [kind.code, kind]));
}

function shiftCellText(state, kinds) {
  if (!state) return "";
  if (state.source === "explicit") return kinds[state.kind]?.label || state.kind;
  if (state.source === "leave") return "休";
  return "";
}

async function showShiftOffice({month: initialMonth = null} = {}) {
  shell.heading("職員の勤務の表");
  const admin = hc.resident ? hc.staffAdmin === true : staffCanManage();
  const current = hcTurn();
  let month = initialMonth || siteToday().slice(0, 7);
  const body = el("div");
  hcMain(officePage("shifts", body));

  async function load() {
    body.replaceChildren(el("p", "読み込んでいます…", "hc-quiet is-loading", {role: "status"}));
    const grid = await api("hc/shifts", {month}, {signal: current.signal}).catch(() => null);
    if (!hc.page?.contains(body)) return;
    if (!grid || !Array.isArray(grid.days) || typeof grid.cells !== "object") {
      body.replaceChildren(readProblem("勤務の表を読み込めませんでした。", null, load));
      return;
    }
    draw(grid);
  }

  function draw(grid) {
    const kinds = shiftKindMap(grid);
    const parts = [el("p", "訪問に出られるかの目安を職員×日で直す表です（勤怠管理ではありません）。"
      + "何も入れない日は稼働曜日と休みの予定から読みます。", "hc-quiet")];
    const nav = el("div", null, "output-period",
      el("button", "前の月", "button", {type: "button", onclick: () => { month = dutyShiftMonth(month, -1); load(); }}),
      el("strong", `${month.replace("-", "年")}月`),
      el("button", "次の月", "button", {type: "button", onclick: () => { month = dutyShiftMonth(month, 1); load(); }}));
    parts.push(nav);
    if (!grid.kinds.length) {
      parts.push(el("p", "勤務の種類がまだありません。管理者が種類を登録すると表に入れられます。", "state-note"));
      if (admin) parts.push(shiftSeedButton());
    } else {
      parts.push(shiftMonthGrid(grid, kinds));
    }
    if (admin && grid.kinds.length) parts.push(shiftKindEditor(grid));
    body.replaceChildren(...parts);
  }

  function shiftSeedButton() {
    const save = recordActions("勤務の種類の登録", () => load());
    const make = el("button", "日勤・午前・午後・休みを登録", "button", {type: "button"});
    make.onclick = () => save.submit({
      op: "shift-kind.seed", body: {},
      review: {title: "勤務の種類を登録しますか", fields: [["種類", "日勤 ・ 午前 ・ 午後 ・ 休み"]],
        description: "事業所の勤務の種類として登録します。登録済みのものは変わりません。", accept: "種類を登録"},
      saved: "勤務の種類を登録しました。"});
    save.controls.append(make);
    return save.box;
  }

  function shiftMonthGrid(grid, kinds) {
    const table = el("table", null, "duty-grid shift-grid");
    const head = el("tr", null, "", el("th", "職員"));
    for (const day of grid.days) head.append(el("th", String(Number(day.slice(8, 10)))));
    table.append(el("thead", null, "", head));
    const rows = el("tbody");
    const entryHost = el("div");
    for (const member of grid.members) {
      const line = el("tr", null, "", el("th", member.name));
      for (const day of grid.days) {
        const state = grid.cells[`${member.staff_id}:${day}`];
        const text = shiftCellText(state, kinds);
        const visits = state?.visits || 0;
        const cell = el("td", null, "", el("span", text || ""));
        if (visits) cell.append(el("small", ` ${visits}件`));
        if (state && !state.working) cell.className = (cell.className ? cell.className + " " : "") + "shift-cell-off";
        if (admin && grid.kinds.length) {
          cell.className = (cell.className ? cell.className + " " : "") + "duty-cell-editable";
          cell.tabIndex = 0;
          cell.setAttribute("role", "button");
          cell.setAttribute("aria-label", `${member.name} ${Number(day.slice(8, 10))}日の勤務を直す`);
          const open = () => showShiftEntry(member, day, state, grid, entryHost);
          cell.onclick = open;
          cell.onkeydown = event => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); open(); } };
        }
        line.append(cell);
      }
      rows.append(line);
    }
    table.append(rows);
    const coverCodes = [...new Set(Object.keys(grid.cover || {}).map(key => key.split(":")[1]))].sort();
    if (coverCodes.length) {
      const coverRows = el("tbody");
      for (const code of coverCodes) {
        const line = el("tr", null, "shift-cover-row", el("th", `${qualificationLabel(code)}の出勤`));
        for (const day of grid.days) {
          const count = grid.cover[`${day}:${code}`] || 0;
          line.append(el("td", count ? String(count) : "", count ? "" : "shift-cell-off"));
        }
        coverRows.append(line);
      }
      table.append(coverRows);
    }
    return card("月の表", [el("p", "マスを選ぶとその日の割当を直せます。数字はその日の訪問予定の件数です。"
      + "休みの予定は「休」と出し、割当を消すと稼働曜日の読みに戻ります。"
      + "下の段は資格ごとの出勤の人数です。", "hc-quiet"),
      el("div", null, "table-scroll", table), entryHost], {wide: true});
  }

  function showShiftEntry(member, day, state, grid, host) {
    const kindOptions = Object.fromEntries(grid.kinds.map(kind => [kind.code, kind.label]));
    host.replaceChildren();
    const form = recordForm("shift", [
      ["kind", "種類（必須）", "select", kindOptions],
      ["note", "備考"],
    ], null, () => load(), {
      defaults: {kind: state?.source === "explicit" ? state.kind : grid.kinds[0]?.code, note: ""},
      createLabel: "割当を保存",
      request: (_record, values) => ({op: "shift.set", body: {
        staff_id: member.staff_id, date: day, expected_version: state?.source === "explicit" ? state.version : 0,
        values: {kind: values.kind, note: values.note || ""}}}),
    });
    const parts = [el("h4", `${member.name} ${Number(day.slice(8, 10))}日の割当`), form];
    if (state?.source === "explicit") {
      const clearing = recordActions("割当の取消", () => load());
      const clear = el("button", "割当を消して既定に戻す", "button", {type: "button"});
      clear.onclick = () => clearing.submit({
        op: "shift.clear", body: {staff_id: member.staff_id, date: day, expected_version: state.version},
        review: {title: "この割当を消しますか", fields: [
          ["職員", member.name], ["日", day],
          ["割当", shiftCellText(state, shiftKindMap(grid)) || state.kind]],
          description: "この日は稼働曜日と休みの予定から読み直します。過去の記録は変わりません。", accept: "割当を消す"},
        saved: "割当を消しました。"});
      clearing.controls.append(clear);
      parts.push(clearing.box);
    }
    host.append(el("div", null, "hc-section-body", ...parts));
    form.querySelector('[name="kind"]')?.focus();
  }

  function shiftKindEditor(grid) {
    const kindOptions = {};
    const form = recordForm("shift-kind", [
      ["code", "符号（必須・英小文字）", "text"],
      ["label", "名前（必須）", "text"],
      ["start_time", "開始", "time"],
      ["end_time", "終了", "time"],
      ["on_visit", "訪問に出られる", "select", {1: "出られる", 0: "出られない"}],
      ["sort", "並び順", "number"],
    ], null, () => load(), {
      defaults: {sort: (grid.kinds.length + 1) * 1, on_visit: 1},
      createLabel: "種類を登録",
      request: (_record, values) => ({op: "shift-kind.create", body: {values: {
        code: values.code, label: values.label, start_time: values.start_time || "", end_time: values.end_time || "",
        on_visit: Number(values.on_visit), sort: Number(values.sort) || 1}}}),
    });
    const list = el("ul", null, "hc-quiet",
      ...grid.kinds.map(kind => el("li", `${kind.label}（${kind.code}）`
        + `${kind.start_time ? ` ${kind.start_time}〜${kind.end_time}` : ""}${kind.on_visit ? "" : " ・ 訪問には出られない"}`)));
    return card("勤務の種類", [list, form]);
  }

  await load();
}

officeScreens.register("shifts", {label: "勤務の表", order: 46, show: options => showShiftOffice(options),
  available: () => hc.enabled});
