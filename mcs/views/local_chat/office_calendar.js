"use strict";
// The office's closed days and holidays, one year at a time (#1178). People register them; nothing is fetched.
// The server checks the administrator, the versions and the list a confirmation was made against.
const OFFICE_DAY_KINDS = {holiday: "祝日", closed: "休業日", open: "臨時営業"};
const OFFICE_DAY_FORM = [["day", "日付（必須）", "date"], ["kind", "種類", "select", OFFICE_DAY_KINDS], ["name", "名前"]];

function officeYearNote({confirmed, entries}) {
  if (confirmed) return "この年の登録は確認済みです。" + (entries.length ? "" : "登録した日はありません。");
  return entries.length ? "この年の登録は未確認です。登録した日と土日で数えます。" :
    "土日だけを休みとして数えます。祝日は登録されていません。";
}

function officeCalendarCard(current, editable) {
  let year = Number(siteToday().slice(0, 4)), turn = 0, data = null;
  const body = el("div", null, "hc-section-body");
  const label = el("strong", "", "", {role: "status"});
  const move = (text, step) => el("button", text, "button", {type: "button", onclick: () => load(year + step)});
  const previous = move("前年", -1), next = move("翌年", 1);
  const add = editable ? dayAdder() : null;
  const box = card("休業日・祝日", [
    el("p", "営業日で期限を数えるための登録です。今の期限・予定・訪問の候補日には反映されません。", "hc-quiet"),
    ...(add ? [add.area] : []), el("div", null, "output-period", previous, label, next), body],
  {wide: true, actions: add ? [add.button] : []});

  async function load(target, written = false) {
    const seq = ++turn;
    const focused = document.activeElement;
    previous.disabled = target <= 1; next.disabled = target >= 9999;  // the years the server reads
    // The rows are replaced, a saved write has disabled its own button, and a button at the last year stops:
    // a reader there continues at the card's heading. Safari leaves the focus on the page after any click, so that
    // alone is no reason to move it.
    if (body.contains(focused) || (written && box.isConnected && focused === document.body) ||
      [previous, next].some(node => node.disabled && node === focused)) {
      const heading = box.querySelector("h3");
      heading.tabIndex = -1; heading.focus({preventScroll: true});
    }
    year = target; data = null;
    label.textContent = `${year}年`;
    body.replaceChildren(el("p", "読み込んでいます…", "hc-quiet is-loading", {role: "status"}));
    let page = null;
    try {
      page = await api("hc/office-calendar", {year: String(year).padStart(4, "0")});
    } catch {}
    if (seq !== turn || !current()) return;
    if (page?.year !== year || !Array.isArray(page.entries) || typeof page.confirmed !== "boolean") {
      body.replaceChildren(readProblem("休業日・祝日を読み込めませんでした。", null, () => load(year)));
      return;
    }
    data = page;
    draw();
  }

  function draw() {
    const list = el("ul", null, "staff-assignments-list");
    for (const entry of data.entries) list.append(dayRow(entry));
    body.replaceChildren(el("p", officeYearNote(data), data.confirmed ? "hc-quiet" : "state-note"),
      ...(data.entries.length ? [list] : []), ...(editable ? [yearConfirmation()] : []));
  }

  function dayRow(entry) {
    const text = [longDay(entry.day), OFFICE_DAY_KINDS[entry.kind] || entry.kind, entry.name].filter(Boolean).join("　");
    const item = el("li", null, "", el("span", text));
    if (!editable) return item;
    const actions = recordActions(`${text}の操作`, () => load(year, true));
    const drop = el("button", "削除", "text-button", {type: "button", "aria-label": `削除　${text}`});
    drop.onclick = () => actions.submit({
      op: "office-calendar.remove", body: {day: entry.day, expected_version: entry.version},
      review: {title: "この日を削除しますか", fields: [["日付", longDay(entry.day)],
        ["種類", OFFICE_DAY_KINDS[entry.kind] || entry.kind], ["名前", entry.name || "なし"]], accept: "削除"},
      saved: "削除しました。",
    });
    actions.controls.append(drop);
    item.append(actions.box);
    return item;
  }

  function yearConfirmation() {
    const {confirmed, version, revision, entries} = data, shown = year;
    const actions = recordActions(`${shown}年の登録の確認`, () => load(shown, true));
    const name = confirmed ? "確認済みを取り消す" : "この年の登録を確認済みにする";
    const mark = el("button", name, confirmed ? "text-button" : "button", {type: "button"});
    mark.onclick = () => actions.submit({
      op: "office-calendar.confirm-year",
      body: {year: shown, confirmed: !confirmed, expected_version: version, expected_revision: revision},
      verify: result => result?.record?.year === shown && result.record.confirmed === !confirmed,
      review: {title: confirmed ? "確認済みを取り消しますか" : "確認済みにしますか",
        fields: [["年", `${shown}年`], ["登録した日", `${entries.length}日`]],
        description: confirmed ? "登録した日は残ります。" : "休業日と祝日に登録漏れがないか確かめてください。",
        accept: confirmed ? "取り消す" : "確認済みにする"},
      saved: confirmed ? "確認済みを取り消しました。" : "確認済みにしました。",
    });
    actions.controls.append(mark);
    return actions.box;
  }

  function dayAdder() {
    return sectionAdder("＋ 日を追加", saved => {
      const form = recordForm("office-calendar", OFFICE_DAY_FORM, null, saved, {
        idField: "entry_id", defaults: {kind: "holiday"},
        prepare: values => {
          if (data?.entries.some(entry => entry.day === values.day)) throw Object.assign(
            new Error("この日は登録済みです。変えるときは、削除してから追加してください。"), {code: "day_registered", fields: ["day"]});
          return {};
        },
        // The day is registered in a year not shown here, or by another screen after this list was read.
        onConflict: () => load(Number(form.querySelector('[name="day"]').value.slice(0, 4))),
        request: (_record, values) => ({op: "office-calendar.save", body: {values, expected_version: 0}}),
      });
      form.querySelector('[name="name"]').maxLength = 40;
      form.focusEntry = () => form.querySelector('[name="day"]').focus();
      return form;
    }, record => load(Number(record.day.slice(0, 4)), true));
  }

  void load(year);
  return box;
}
