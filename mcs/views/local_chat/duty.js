"use strict";
// 夜間・休日の当番（#695）: 「今日」と「事業所」に今の当番と次の当番を出し、
// 事業所の画面に月の表（職員 × 日）の入力を持つ。連絡先は事業所の当番用番号だけ。
// 当番だけでは患者閲覧・訪問完了・自動送信の権限は増えない。

function dutyTimeSpan(row) {
  const start = row.start_at?.slice(5).replace("T", " "), end = row.end_at?.slice(5).replace("T", " ");
  return `${start} 〜 ${end}`;
}

function dutyTelLink(phone) {
  if (!phone) return null;
  return el("a", `当番用番号 ${phone}`, "", {href: `tel:${phone.replace(/[^0-9+]/g, "")}`});
}

// The compact duty card for Today and the office dashboard: current, next, the office duty phone.
function dutyNowRows(page) {
  const rows = [];
  if (page.now.length) {
    const list = el("ul", null, "staff-assignments-list");
    for (const row of page.now) {
      list.append(el("li", null, "", el("span", `${row.kind_label || row.kind} ${row.seq}番: ${row.staff_name || "（不明な職員）"}　${dutyTimeSpan(row)}`)));
    }
    rows.push(el("p", "いまの当番", "hc-quiet"), list);
  } else {
    rows.push(el("p", "いまは当番が決まっていません。", "state-note"));
  }
  if (page.next?.length) {
    const upcoming = el("ul", null, "staff-assignments-list");
    for (const row of page.next) {
      upcoming.append(el("li", null, "", el("span", `${dutyTimeSpan(row)}　${row.kind_label || row.kind} ${row.seq}番: ${row.staff_name || "（不明な職員）"}`)));
    }
    rows.push(el("p", "次の当番", "hc-quiet"), upcoming);
  }
  const tel = dutyTelLink(page.phone);
  if (tel) rows.push(el("p", null, "", tel));
  return rows;
}

function dutyNowCard(signal) {
  const body = el("div", null, "hc-section-body", el("p", "読み込んでいます…", "hc-quiet is-loading", {role: "status"}));
  const box = card("当番", [body]);
  (async () => {
    const page = await api("hc/duty-now", {}, {signal}).catch(() => null);
    if (signal?.aborted || !box.isConnected) return;
    if (!page || !Array.isArray(page.now)) {
      body.replaceChildren(readProblem("当番を読み込めませんでした。", null, null));
      return;
    }
    const rows = dutyNowRows(page);
    if (page.pending_swaps?.length) rows.push(el("p", `交代の申し出が ${page.pending_swaps.length} 件あります。事業所の当番で確認できます。`, "hc-quiet"));
    body.replaceChildren(...rows);
  })();
  return box;
}

// --- 事業所の画面の「当番」: 月の表（職員 × 日）と種類の管理、交代の承認 ----------------------------

function dutyKindLabel(kinds, code) {
  const found = (kinds || []).find(kind => kind.code === code);
  return found ? found.label : code;
}

function dutyShiftMonth(value, step) {
  const [year, no] = value.split("-").map(Number);
  const shifted = new Date(year, no - 1 + step, 1);
  return `${shifted.getFullYear()}-${String(shifted.getMonth() + 1).padStart(2, "0")}`;
}

async function showDutyOffice({month: initialMonth = null} = {}) {
  shell.heading("事業所の当番");
  const admin = hc.resident ? hc.staffAdmin === true : staffCanManage();
  const current = hcTurn();
  let month = initialMonth || siteToday().slice(0, 7);
  const body = el("div");
  hcMain(officePage("duty", body));

  async function load() {
    body.replaceChildren(el("p", "読み込んでいます…", "hc-quiet is-loading", {role: "status"}));
    const [grid, now] = await Promise.all([
      api("hc/duties", {month}, {signal: current.signal}).catch(() => null),
      api("hc/duty-now", {}, {signal: current.signal}).catch(() => null),
    ]);
    if (!hc.page?.contains(body)) return;
    if (!grid || !Array.isArray(grid.items) || !Array.isArray(grid.kinds)) {
      body.replaceChildren(readProblem("当番を読み込めませんでした。", null, load));
      return;
    }
    draw(grid, now);
  }

  function draw(grid, now) {
    const parts = [];
    if (now && Array.isArray(now.now)) parts.push(card("いまの当番と次の当番", dutyNowRows(now)));
    const nav = el("div", null, "output-period",
      el("button", "前の月", "button", {type: "button", onclick: () => { month = dutyShiftMonth(month, -1); load(); }}),
      el("strong", `${month.replace("-", "年")}月`),
      el("button", "次の月", "button", {type: "button", onclick: () => { month = dutyShiftMonth(month, 1); load(); }}));
    parts.push(nav);
    if (!grid.kinds.length) {
      parts.push(el("p", "当番の種類がまだありません。管理者が種類を登録すると表に入れられます。", "state-note"));
    } else {
      parts.push(dutyMonthGrid(grid));
    }
    parts.push(dutyRowsList(grid));
    if (admin) parts.push(dutyKindEditor(grid));
    if (now?.pending_swaps?.length) parts.push(dutySwapList(now.pending_swaps));
    body.replaceChildren(...parts);
  }

  function dutyMonthGrid(grid) {
    const members = (hc.staff || []).filter(person => person.active);
    const [year, no] = month.split("-").map(Number);
    const days = new Date(year, no, 0).getDate();
    const table = el("table", null, "duty-grid");
    const head = el("tr", null, "", el("th", "職員"));
    for (let day = 1; day <= days; day++) head.append(el("th", String(day)));
    table.append(el("thead", null, "", head));
    const rows = el("tbody");
    const byStaffDay = {};
    for (const row of grid.items) {
      const at = row.start_at.slice(0, 10);
      if (!at.startsWith(month)) continue;
      const key = `${row.staff_id}:${Number(at.slice(8, 10))}`;
      byStaffDay[key] = (byStaffDay[key] || []).concat(row);
    }
    const entryHost = el("div");
    for (const member of members) {
      const line = el("tr", null, "", el("th", member.name));
      for (let day = 1; day <= days; day++) {
        const entries = byStaffDay[`${member.staff_id}:${day}`] || [];
        const marks = entries.map(row => `${dutyKindLabel(grid.kinds, row.kind)}${row.seq > 1 ? row.seq : ""}`).join(" ");
        const cell = el("td", marks || "");
        if (admin && grid.kinds.length) {
          cell.className = (cell.className ? cell.className + " " : "") + "duty-cell-editable";
          cell.tabIndex = 0;
          cell.setAttribute("role", "button");
          cell.setAttribute("aria-label", `${member.name} ${day}日の当番を追加`);
          const open = () => showDutyEntry(member, day, grid, entryHost);
          cell.onclick = open;
          cell.onkeydown = event => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); open(); } };
        }
        line.append(cell);
      }
      rows.append(line);
    }
    table.append(rows);
    return card("月の表", [el("p", "マスを選ぶとその日の当番を入れられます。種類の既定の時刻が入り、あとで一覧から終了できます。", "hc-quiet"),
      el("div", null, "table-scroll", table), entryHost], {wide: true});
  }

  function showDutyEntry(member, day, grid, host) {
    const kindOptions = Object.fromEntries(grid.kinds.map(kind => [kind.code, kind.label]));
    const date = `${month}-${String(day).padStart(2, "0")}`;
    const first = grid.kinds[0];
    host.replaceChildren();
    const form = recordForm("duty", [
      ["kind", "種類（必須）", "select", kindOptions],
      ["seq", "順番", "select", {1: "1番", 2: "2番", 3: "3番"}],
      ["start_at", "開始（必須）", "datetime-local"],
      ["end_at", "終了（必須）", "datetime-local"],
      ["note", "備考"],
    ], null, () => load(), {
      defaults: {kind: first?.code, seq: 1, start_at: `${date}T${first?.start_time || "17:00"}`,
        end_at: `${date}T${first?.end_time || "08:30"}`},
      createLabel: "登録",
      request: (_record, values) => ({op: "duty-assignment.create", body: {values: {
        kind: values.kind, seq: Number(values.seq) || 1, staff_id: member.staff_id,
        start_at: values.start_at, end_at: values.end_at, note: values.note || ""}}}),
    });
    form.querySelector('[name="kind"]')?.addEventListener("change", event => {
      const kind = grid.kinds.find(one => one.code === event.target.value);
      if (!kind) return;
      const start = form.querySelector('[name="start_at"]'), end = form.querySelector('[name="end_at"]');
      if (start) start.value = `${date}T${kind.start_time}`;
      if (end) end.value = `${date}T${kind.end_time}`;
    });
    host.append(el("div", null, "hc-section-body", el("h4", `${member.name} ${Number(day)}日の当番`), form));
    form.querySelector('[name="start_at"]')?.focus();
  }

  function dutyRowsList(grid) {
    const list = el("ul", null, "staff-assignments-list");
    const swapHost = el("div");
    for (const row of grid.items) {
      const text = `${dutyTimeSpan(row)}　${dutyKindLabel(grid.kinds, row.kind)} ${row.seq}番: ${row.staff_name || "（不明な職員）"}${row.note ? `　${row.note}` : ""}`;
      const item = el("li", null, "", el("span", text));
      if (admin) {
        const actions = recordActions(`${text}の操作`, () => load());
        const swap = el("button", "交代の申し出", "text-button", {type: "button", "aria-label": `交代の申し出　${text}`});
        swap.onclick = () => showSwapEntry(row, text, swapHost);
        const drop = el("button", "終了", "text-button", {type: "button", "aria-label": `終了　${text}`});
        drop.onclick = () => actions.submit({
          op: "duty-assignment.end", body: {id: row.duty_id, expected_version: row.version},
          review: {title: "この当番を終了しますか", fields: [["当番", text]], accept: "終了"},
          saved: "終了しました。",
        });
        actions.controls.append(swap, drop);
        item.append(actions.box);
      }
      list.append(item);
    }
    return card("登録した当番", [grid.items.length ? list : el("p", "この月の当番はありません。", "hc-quiet"), swapHost], {wide: true});
  }

  function showSwapEntry(row, text, host) {
    host.replaceChildren();
    const form = recordForm("duty-swap", [
      ["replacement_id", "代わる職員（必須）", "staff"],
      ["note", "申し出の内容"],
    ], null, () => load(), {
      review: {title: "交代の申し出を出しますか", fields: [["当番", text]],
        description: "管理者が承認するまで当番は変わりません。", accept: "申し出る"},
      request: (_record, values) => ({op: "duty-swap.request", body: {
        duty_id: row.duty_id, replacement_id: Number(values.replacement_id), note: values.note || ""}}),
    });
    host.append(el("div", null, "hc-section-body", el("h4", `交代の申し出　${text}`), form));
    form.querySelector('[name="replacement_id"]')?.focus();
  }

  function dutySwapList(swaps) {
    const list = el("ul", null, "staff-assignments-list");
    for (const swap of swaps) {
      const text = `${dutyTimeSpan(swap)}　${swap.kind}: ${swap.staff_name || "（不明な職員）"} → 職員${swap.replacement_id}${swap.note ? `　${swap.note}` : ""}`;
      const item = el("li", null, "", el("span", text));
      if (admin) {
        const actions = recordActions(`${text}の決定`, () => load());
        for (const [approve, name] of [[true, "承認"], [false, "拒否"]]) {
          const button = el("button", name, approve ? "button" : "text-button", {type: "button", "aria-label": `${name}　${text}`});
          button.onclick = () => actions.submit({
            op: "duty-swap.decide", body: {id: swap.swap_id, approve},
            review: {title: `この交代を${name}しますか`, fields: [["申し出", text]], accept: name},
            saved: `${name}しました。`,
          });
          actions.controls.append(button);
        }
        item.append(actions.box);
      }
      list.append(item);
    }
    return card("交代の申し出", [list], {wide: true});
  }

  function dutyKindEditor(grid) {
    const list = el("ul", null, "staff-assignments-list");
    for (const kind of grid.kinds) {
      const text = `${kind.label}（${kind.code}）　${kind.start_time} 〜 ${kind.end_time}`;
      const item = el("li", null, "", el("span", text));
      const actions = recordActions(`${text}の操作`, () => load());
      const drop = el("button", "終了", "text-button", {type: "button", "aria-label": `終了　${text}`});
      drop.onclick = () => actions.submit({
        op: "duty-kind.end", body: {code: kind.code, expected_version: kind.version},
        review: {title: "この種類を終了しますか", fields: [["種類", text]],
          description: "過去の当番は読めます。新しい当番は入らなくなります。", accept: "終了"},
        saved: "終了しました。",
      });
      actions.controls.append(drop);
      item.append(actions.box);
      list.append(item);
    }
    const adder = sectionAdder("＋ 種類を追加", saved => recordForm("duty-kind", [
      ["code", "符号（必須・英小文字）", "text"],
      ["label", "名前（必須）", "text"],
      ["start_time", "既定の開始時刻（必須）", "time"],
      ["end_time", "既定の終了時刻（必須）", "time"],
      ["sort", "表示順", "number"],
    ], null, saved, {
      defaults: {sort: grid.kinds.length + 1},
      request: (_record, values) => ({op: "duty-kind.create", body: {values: {
        code: values.code, label: values.label, start_time: values.start_time,
        end_time: values.end_time, sort: Number(values.sort) || 1}}}),
    }));
    return card("当番の種類", [el("p", "種類は符号で記録に残るため、あとから名前を変えても過去の当番は変わりません。", "hc-quiet"),
      list, adder.area], {wide: true, actions: [adder.button]});
  }

  await load();
}

officeScreens.register("duty", {label: "当番", order: 45, show: options => showDutyOffice(options),
  available: () => hc.enabled});
