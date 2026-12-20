"use strict";
// #1084 group 4: the office's usage presets, the numbered usages offered in a prescription's usage field.
// Editors add, correct, remove and restore them, move them with Alt+↑/↓ or the row buttons, and import a CSV
// (one line = number,usage,reading) that the server checks before anything is saved.
const RX_PRESET_EDITORS = "用法の候補を変えられるのは管理者・薬剤師・事務です。";
const RX_PRESET_CSV_BYTES = 64 * 1024;
// The fields a correction changes; a move changes only the order and the version.
const RX_PRESET_EDITED = ["number", "text", "reading", "line_kind", "timings", "per_day", "interval_days", "active"];
const RX_PRESET_CSV_LINES = 500;
const RX_PRESET_PROBLEMS_SHOWN = 20;
const RX_PRESET_MAX_NUMBER = 999;
const RX_PRESET_ROW_ERRORS = {columns: "列が足りないか多すぎます（1行に「番号,用法,かな」）", number: "番号が読めません",
  text: "用法が空か長すぎます", reading: "かなが読めません", duplicate: "ファイルの中で番号が重複しています"};
const RX_PRESET_COLUMNS = ["番号", "用法", "かな", "区分", "内訳（時点・1日の回数・間隔）", "使った回数", "最終更新", ""];

function rxUsagePresetsEntry() {
  return el("p", null, "rx-preset-entry",
    el("button", "用法の候補を開く", "text-button", {type: "button", onclick: () => setScreen("pharmacy.usage-presets")}));
}

// The server's order, whatever order the items came in: the rows in use first, then sort_order, then the number.
function rxPresetOrder(items) {
  return [...items].sort((a, b) => Number(Boolean(b.active)) - Number(Boolean(a.active)) ||
    (a.sort_order ?? 0) - (b.sort_order ?? 0) || (a.number ?? 0) - (b.number ?? 0));
}
function rxPresetBreakdown(row) {
  return [Object.keys(RX_TIMINGS).filter(key => row.timings?.includes(key)).map(key => RX_TIMINGS[key]).join("・"),
    row.per_day ? `1日${row.per_day}回` : "", row.interval_days ? `${row.interval_days}日ごと` : ""].filter(Boolean).join("、");
}
// A CSV's lines as written; only the blank lines at the end go, so each line keeps its number in the file.
function rxPresetLines(text) {
  const lines = text.split(/\r?\n/);
  while (lines.length && !lines.at(-1).trim()) lines.pop();
  return lines;
}
// The fields of one preset, shared by the add form and a row's correction. read() returns the body to send.
function rxPresetFields(values = {}) {
  const number = el("input", null, "", {type: "number", name: "number", min: 1, max: RX_PRESET_MAX_NUMBER, step: 1, inputMode: "numeric", required: true});
  const text = el("input", null, "", {type: "text", name: "text", autocomplete: "off", required: true});
  const reading = el("input", null, "", {type: "text", name: "reading", autocomplete: "off"});
  const kind = el("select", null, "", {name: "line_kind"}, el("option", "指定なし", "", {value: ""}),
    Object.entries(RX_LINE_KINDS).map(([key, label]) => el("option", key === "regular" ? "内服（定時）" : label, "", {value: key})));
  const checks = Object.fromEntries(Object.keys(RX_TIMINGS).map(key => [key, el("input", null, "", {type: "checkbox", name: "timing", value: key})]));
  const perDay = el("input", null, "", {type: "number", name: "per_day", min: 1, step: 1, inputMode: "numeric"});
  const interval = el("input", null, "", {type: "number", name: "interval_days", min: 1, step: 1, inputMode: "numeric"});
  const fill = (next = {}) => {
    number.value = next.number == null ? "" : String(next.number);
    text.value = next.text || ""; reading.value = next.reading || ""; kind.value = next.line_kind || "";
    for (const [key, box] of Object.entries(checks)) box.checked = Boolean(next.timings?.includes(key));
    perDay.value = next.per_day == null ? "" : String(next.per_day);
    interval.value = next.interval_days == null ? "" : String(next.interval_days);
  };
  fill(values);
  const optional = input => input.value.trim() ? Number(input.value) : null;
  const read = () => ({number: number.value.trim() ? Number(number.value) : null, text: text.value.trim(), reading: reading.value.trim(),
    line_kind: kind.value || "", timings: Object.keys(RX_TIMINGS).filter(key => checks[key].checked),
    per_day: optional(perDay), interval_days: optional(interval)});
  // What is wrong before sending, in plain words; "" when the form can go.
  const problem = body => !Number.isInteger(body.number) || body.number < 1 || body.number > RX_PRESET_MAX_NUMBER ?
    `番号は1〜${RX_PRESET_MAX_NUMBER} の番号で入れてください。` :
    !body.text ? "用法を入れてください。" :
      [body.per_day, body.interval_days].some(value => value != null && !(Number.isInteger(value) && value >= 1)) ?
        "1日の回数と間隔は1以上の整数で入れてください。" : "";
  const node = el("div", null, "rx-preset-fields",
    el("label", null, "hc-field rx-preset-number", el("span", "番号"), number),
    el("label", null, "hc-field rx-preset-text", el("span", "用法（処方の用法欄に入る文字）"), text),
    el("label", null, "hc-field", el("span", "かな（探すときの読み）"), reading),
    el("label", null, "hc-field", el("span", "区分"), kind),
    el("fieldset", null, "rx-timings", el("legend", "時点"),
      Object.entries(checks).map(([key, box]) => el("label", null, "rx-timing", box, el("span", RX_TIMINGS[key])))),
    el("label", null, "hc-field", el("span", "1日の回数"), perDay),
    el("label", null, "hc-field", el("span", "間隔（日ごと）"), interval));
  return {node, read, problem, fill, focus: () => number.focus()};
}

function usagePresetsPanel(current, readPart = api) {
  const box = el("div", null, "rx-preset");
  const message = el("p", "", "rx-preset-message", {role: "status"});
  const importStatus = el("p", "", "rx-preset-note", {role: "status"});
  const include = el("input", null, "", {type: "checkbox", name: "include_removed"});
  const file = el("input", null, "rx-preset-file", {type: "file", accept: ".csv,.txt,text/csv,text/plain", hidden: true});
  const add = el("button", "＋ 用法を足す", "button button-primary", {type: "button", "aria-expanded": "false"});
  const csv = el("button", "一覧から取り込む（CSV）", "button", {type: "button", onclick: () => file.click()});
  const tools = el("div", null, "rx-preset-tools",
    el("label", null, "rx-timing", include, el("span", "外した用法も表示")), el("span", null, "rx-preset-actions", csv, add));
  const adder = el("form", null, "rx-preset-add", {"aria-label": "用法を足す", noValidate: true});
  const review = el("section", null, "rx-preset-review", {"aria-label": "取り込みの確認"});
  const list = el("div", null, "rx-preset-list");
  const readError = el("div", null, "", {hidden: true});
  const footer = el("p", `変更は監査の記録に残ります。${RX_PRESET_EDITORS}`, "hc-quiet rx-preset-status");
  adder.hidden = true; review.hidden = true;
  box.append(el("p", "処方の用法欄で、番号・かな・文字の一部から選べる定型の用法です。事業所全体で使います。", "hc-quiet"),
    el("p", "一覧の並びを変えられます（行を選んで Alt+↑／Alt+↓ でも動かせます）。処方の用法欄の候補は、前回・よく使う用法のあとに番号の順で出ます。", "hc-quiet"),
    tools, file, importStatus, message, adder, review, readError, list, footer);
  let data = null, showRemoved = false, editing = null, focusId = null, busy = false, syncReview = null;
  // The open correction is kept across redraws (a toggle, another row moved), so what is typed in it stays.
  let editForm = null;
  const fields = rxPresetFields();
  const addNote = el("p", "", "rx-preset-note", {role: "status"});
  const save = el("button", "足す", "button", {type: "submit"});
  // One green button: the import's acceptance while it is reviewed, else saving an open form, else opening it.
  const primary = () => {
    add.className = review.hidden && adder.hidden ? "button button-primary" : "button";
    save.className = review.hidden && !adder.hidden ? "button button-primary" : "button";
  };

  const failure = (error, body) => error.code === "not_qualified" ? RX_PRESET_EDITORS :
    error.code === "version_conflict" ? "ほかの人が先に用法の候補を変えました。読み直した一覧を確かめて、もう一度お試しください。" :
      error.code === "invalid_fields" && error.fields?.includes("number") && body?.number != null ? `番号 ${body.number} はほかの用法で使っています。` :
        error.code === "invalid_fields" ? `内容を確認できませんでした。番号は1〜${RX_PRESET_MAX_NUMBER} の番号、用法は必須です。` : error.message;
  // An import reports its result separately: another file may already be under review.
  const write = async (op, body, done, {note = message, form = null, report = null, keep = () => false} = {}) => {
    if (!hc.actor) {note.textContent = HC_ERRORS.actor_required; return null;}
    if (busy) {
      if (note !== message) note.textContent = "別の保存処理が終わってから、もう一度保存してください。";
      return null;
    }
    busy = true;
    form?.setAttribute("aria-busy", "true");
    syncReview?.();
    try {
      const result = await hcPost(op, body, {quiet: true});
      if (!box.isConnected || !current()) return null;
      const said = done(result.record || {});
      if (report) report(said);
      else {note.textContent = ""; message.textContent = said;}
      // The form can still change while the follow-up read is pending.
      await load(() => {if (form && editForm?.contains(form) && !keep()) editing = null;});
      return result;
    } catch (error) {
      if (!box.isConnected || !current()) return null;
      if (report) report(failure(error, body), error.code);
      else note.textContent = failure(error, body);
      // Keep a correction open to compare it with the new version.
      if (error.code === "version_conflict") {
        if (!report && !form) message.textContent = note.textContent;
        await load();
      }
      return null;
    } finally {form?.setAttribute("aria-busy", "false"); busy = false; syncReview?.();}
  };

  const ordered = () => rxPresetOrder(data.items);
  const visible = () => ordered().filter(row => showRemoved || row.active || editing === row.preset_id);
  // Moving swaps a row with its neighbour among the rows in use; every row in use is sent once, with the list's digest.
  const move = (row, step) => {
    const shown = ordered().filter(item => item.active), at = shown.findIndex(item => item.preset_id === row.preset_id), other = shown[at + step];
    if (at < 0 || !other) return null;
    const ids = shown.map(item => item.preset_id);
    const from = ids.indexOf(row.preset_id), to = ids.indexOf(other.preset_id);
    [ids[from], ids[to]] = [ids[to], ids[from]];
    focusId = row.preset_id;
    return write("pharmacy/usage-preset.reorder", {ids, ...(data.digest ? {digest: data.digest} : {})},
      () => `「${row.text}」を${step < 0 ? "上" : "下"}へ移しました。`);
  };
  const editRow = row => {
    const form = el("form", null, "rx-preset-edit", {"aria-label": `${row.text}を直す`, noValidate: true});
    const own = rxPresetFields(row), note = el("p", "", "rx-preset-note", {role: "status"});
    // The row the correction is based on: the saved one once a save answers, so the next save is at its version.
    let base = row;
    const cancel = () => leaveEditors(form, () => {editing = null; focusId = row.preset_id; render();}, {closing: true});
    const comparison = el("div", null, "hc-caution", {hidden: true});
    const submit = el("button", "保存する", "button", {type: "submit"});
    form.append(comparison, own.node, note, el("div", null, "rx-preset-form-actions",
      el("button", "やめる", "button", {type: "button", onclick: cancel}), submit));
    // The saved baseline is the submitted fields, even if the staff kept typing during the write.
    let baseline = JSON.stringify(own.read());
    const mark = () => trackEditor(form, JSON.stringify(own.read()) !== baseline, "用法の訂正");
    form.tabIndex = -1;
    for (const type of ["input", "change"]) form.addEventListener(type, mark);
    form.onsubmit = async event => {
      event?.preventDefault?.();
      if (submit.disabled) return null;
      const body = own.read(), wrong = own.problem(body);
      if (wrong) {note.textContent = wrong; return null;}
      focusId = row.preset_id;
      const typedOn = () => JSON.stringify(own.read()) !== JSON.stringify(body);
      const result = await write("pharmacy/usage-preset.update", {id: row.preset_id, expected_version: base.version, ...body}, record => {
        if (record.preset_id === row.preset_id) base = record;
        baseline = JSON.stringify(body);
        if (form.isConnected) mark();
        return `「${body.text}」を保存しました。`;
      }, {note, form, keep: typedOn});
      if (result && editForm === tr && editing === row.preset_id && typedOn()) note.textContent = "保存した後に入れた内容は、まだ保存していません。";
      return result;
    };
    const cell = el("td", null, "rx-preset-edit-cell", form);
    cell.colSpan = RX_PRESET_COLUMNS.length;
    const tr = el("tr", null, "rx-preset-editing", cell);
    tr.setAttribute("role", "row");
    tr.focusForm = own.focus;
    tr.presetId = row.preset_id;
    tr.compareWith = latest => {
      if (latest.version < base.version) latest = base;
      // A move changes the version but no editable field. A changed value needs a deliberate review.
      const same = RX_PRESET_EDITED.every(key => JSON.stringify(latest[key]) === JSON.stringify(base[key]));
      if (same) base = latest;
      submit.disabled = !same || !latest.active;
      comparison.hidden = !submit.disabled;
      if (!submit.disabled) {comparison.replaceChildren(); return;}
      comparison.replaceChildren(el("p", latest.active ?
        "用法が変わりました。下の入力は未保存です。最新の内容と比べてください。" :
        "この用法は候補から外されました。下の入力は未保存です。外した用法には保存できません。"),
        el("p", `最新の内容　番号 ${latest.number}「${latest.text}」　かな ${latest.reading || "なし"}　` +
          `区分 ${RX_LINE_KINDS[latest.line_kind] || "指定なし"}　内訳 ${rxPresetBreakdown(latest) || "なし"}`));
      if (latest.active) comparison.append(el("button", "最新の内容を確認した", "button", {type: "button", onclick: () => {
        base = latest;
        tr.compareWith(latest);
        note.textContent = "「保存する」を押すと、下書きで最新の内容を上書きします。";
      }}));
    };
    return tr;
  };
  const editingRow = row => {
    if (!editForm || editForm.presetId !== row.preset_id) editForm = editRow(row);
    editForm.compareWith(row);
    return editForm;
  };
  const presetRow = (row, shown) => {
    const name = el("div", null, "rx-preset-name", el("strong", row.text));
    if (!row.active) name.append(chip("外した", "muted"));
    // Only the rows in use move, among themselves; a removed row keeps its place at the end.
    const actions = el("span", null, "rx-preset-row-actions");
    if (row.active) {
      const inUse = shown.filter(item => item.active), at = inUse.indexOf(row);
      const up = el("button", "上へ", "text-button", {type: "button", "aria-label": `${row.text}を上へ`, onclick: () => move(row, -1)});
      const down = el("button", "下へ", "text-button", {type: "button", "aria-label": `${row.text}を下へ`, onclick: () => move(row, 1)});
      up.disabled = at === 0; down.disabled = at === inUse.length - 1;
      actions.append(up, down);
    }
    if (row.active) {
      actions.append(el("button", "直す", "text-button", {type: "button", "aria-label": `${row.text}を直す`,
        onclick: () => leaveEditors(list, () => {editing = row.preset_id; render();})}),
      el("button", "外す", "text-button", {type: "button", "aria-label": `${row.text}を外す`,
        onclick: () => write("pharmacy/usage-preset.remove", {id: row.preset_id, expected_version: row.version},
          () => `「${row.text}」を外しました。番号つきの候補には出なくなります（患者の前回の処方で使った用法は、前回として番号なしで出ます）。`)}));
    } else {
      actions.append(el("button", "戻す", "text-button", {type: "button", "aria-label": `${row.text}を戻す`,
        onclick: () => write("pharmacy/usage-preset.restore", {id: row.preset_id, expected_version: row.version},
          () => `「${row.text}」を候補に戻しました。`)}));
    }
    const updated = [row.updated_by_name, row.updated_at ? fmt(row.updated_at, {year: "numeric", month: "2-digit", day: "2-digit"}) : ""]
      .filter(Boolean).join("・");
    const tr = plainRow([String(row.number ?? ""), name, row.reading, RX_LINE_KINDS[row.line_kind] || "", rxPresetBreakdown(row),
      `${row.use_count || 0}回`, updated, actions]);
    tr.className = row.active ? "rx-preset-row" : "rx-preset-row rx-preset-removed";
    tr.tabIndex = 0;
    tr.dataset.presetId = String(row.preset_id);
    if (row.active) tr.setAttribute("aria-keyshortcuts", "Alt+ArrowUp Alt+ArrowDown");
    tr.addEventListener("keydown", event => {
      if (!event.altKey || event.isComposing || (event.key !== "ArrowUp" && event.key !== "ArrowDown")) return undefined;
      event.preventDefault();
      return move(row, event.key === "ArrowUp" ? -1 : 1);
    });
    return tr;
  };
  const render = () => {
    if (editing == null) editForm = null;
    const shown = visible();
    const table = rowTable(RX_PRESET_COLUMNS, {label: "用法の候補の一覧", className: "hc-table rx-preset-rows"});
    if (!shown.length) {
      table.body.append(emptyRow(data.items.length ? "外していない用法はありません。「外した用法も表示」で外した用法を見られます。" :
        "用法の候補はまだありません。「＋ 用法を足す」か CSV から入れられます。", RX_PRESET_COLUMNS.length));
    }
    let target = null;
    for (const row of shown) {
      const tr = editing === row.preset_id ? editingRow(row) : presetRow(row, shown);
      if (row.preset_id === focusId) target = tr;
      table.body.append(tr);
    }
    const active = data.items.filter(row => row.active).length;
    list.replaceChildren(el("p", `使っている用法 ${active}件${data.items.length > active ? `・外した用法 ${data.items.length - active}件` : ""}`, "hc-quiet"), table.table);
    const form = editing != null && table.body.querySelector(".rx-preset-editing");
    if (form && review.hidden) form.focusForm(); else target?.focus();
    focusId = null;
  };
  // Only the read started last is drawn: the first read answered after a save's read never brings the old list back.
  let loadTurn = 0;
  const load = async beforeRender => {
    const turn = ++loadTurn;
    try {
      const next = await readPart("hc/pharmacy/usage-presets");
      if (!box.isConnected || !current() || turn !== loadTurn) return;
      data = {...next, items: next.items || []};
      readError.hidden = true;
      readError.replaceChildren();
      beforeRender?.();
      if (editing != null && !data.items.some(row => row.preset_id === editing)) editing = null;
      render();
    } catch (error) {
      if (!box.isConnected || !current() || turn !== loadTurn) return;
      // A failed refresh must not detach an open correction or its navigation guard.
      readError.hidden = false;
      readError.replaceChildren(readProblem("用法の候補を読み込めませんでした。", error, () => load()));
    }
  };
  include.onchange = () => {showRemoved = Boolean(include.checked); if (data) render();};

  // Adding one preset.
  adder.append(el("h3", "用法を足す"), fields.node, addNote, el("div", null, "rx-preset-form-actions",
    el("button", "閉じる", "button", {type: "button", onclick: () => toggleAdder(false)}), save));
  const resetAdd = guardForm(adder, "用法の追加");
  adder.revealField = () => {if (adder.hidden) toggleAdder(true);};
  adder.onsubmit = async event => {
    event?.preventDefault?.();
    const body = fields.read(), wrong = fields.problem(body);
    if (wrong) {addNote.textContent = wrong; return null;}
    const result = await write("pharmacy/usage-preset.create", body, () => `番号 ${body.number}「${body.text}」を足しました。`, {note: addNote, form: adder});
    // Cleared for the next one only as it was sent: a usage typed while this one saved stays.
    if (result && box.isConnected && JSON.stringify(fields.read()) === JSON.stringify(body)) {fields.fill(); resetAdd(); if (!adder.hidden) fields.focus();}
    return result;
  };
  const toggleAdder = open => {
    adder.hidden = !open;
    add.setAttribute("aria-expanded", String(open));
    primary();
    if (open) fields.focus(); else add.focus();
  };
  add.onclick = () => toggleAdder(adder.hidden);

  // CSV: read on the screen, checked by the server without saving, then imported as reviewed in one write.
  // Only the file chosen last is answered: a check or an import of an earlier file never changes its review.
  let chosenFile = 0;
  const tooLarge = body => new TextEncoder().encode(JSON.stringify({...body, actor: hc.actor})).length > RX_PRESET_CSV_BYTES;
  const tooLargeText = "一度に取り込める量を超えています。ファイルを2つ以上に分けて、1つずつ取り込んでください。";
  const closeReview = () => {syncReview = null; review.hidden = true; review.replaceChildren(); primary();};
  const showReview = (fileName, count, preview, latest) => {
    const rows = preview.rows || [];
    const good = rows.filter(row => !row.error).map(row => ({line: row.line, number: row.number, text: row.text, reading: row.reading ?? ""}));
    const taken = el("ul", null, "rx-preset-review-list rx-preset-review-taken", {"aria-label": "取り込む用法", tabIndex: 0});
    const replaced = new Set(rows.filter(row => !row.error && row.existing).map(row => row.line));
    for (const row of good) taken.append(el("li", `${row.line}行目　番号 ${row.number}「${row.text}」${row.reading ? `（${row.reading}）` : ""}${replaced.has(row.line) ? "　今の番号を上書き" : ""}`));
    const problems = rows.filter(row => row.error).sort((a, b) => a.line - b.line).map(row =>
      `${row.line}行目${row.text ? `「${row.text}」` : ""}: ${RX_PRESET_ROW_ERRORS[row.error] || "読めません（1行に「番号,用法,かな」の形で書いてください）"}。取り込みません。`);
    const items = el("ul", null, "rx-preset-review-list", {"aria-label": "取り込まない行"});
    for (const text of problems.slice(0, RX_PRESET_PROBLEMS_SHOWN)) items.append(el("li", text));
    if (problems.length > RX_PRESET_PROBLEMS_SHOWN) items.append(el("li", `ほか ${problems.length - RX_PRESET_PROBLEMS_SHOWN} 行も取り込みません。`));
    const accept = el("button", "この内容で取り込む", "button button-primary", {type: "button"});
    // The import sends each row with its line and fields: larger than the lines checked, so it is measured itself.
    const body = {rows: good, digest: preview.digest}, large = tooLarge(body);
    const cancel = el("button", "やめる", "button", {type: "button", onclick: closeReview});
    const state = el("p", "", "hc-quiet", {role: "status"});
    let sending = false;
    syncReview = () => {
      accept.disabled = busy || !good.length || large;
      cancel.disabled = sending;
      state.textContent = sending ? "取り込んでいます…" : busy ? "保存が終わるまでお待ちください。" : "まだ保存していません。";
    };
    syncReview();
    accept.onclick = async () => {
      if (accept.disabled || !latest() || review.hidden) return null;
      sending = true;
      const report = (text, code) => {
        const conflict = code === "version_conflict";
        importStatus.textContent = `${fileName}　${conflict ? "一覧が変わったため、取り込んでいません。" : text}`;
        if (conflict && latest()) {
          closeReview();
          message.textContent = "最新の一覧を確かめて、もう一度ファイルを選んでください。";
        }
      };
      report("取り込んでいます…");
      const result = await write("pharmacy/usage-preset.import", body,
        record => `取り込みました（新規 ${record.created ?? 0}件・上書き ${record.updated ?? 0}件・変更なし ${record.unchanged ?? 0}件）。`,
        {report});
      sending = false;
      if (latest() && result) closeReview();
      else syncReview?.();
      return result;
    };
    const parts = [el("h3", `取り込みの確認（${fileName}・${count}行）`), state,
      el("p", `取り込むのは次の${good.length}件です。`), good.length ? taken : el("p", "取り込める行はありません。", "hc-quiet")];
    if (problems.length) parts.push(el("p", `取り込まない行 ${problems.length}行`), items);
    if (large) parts.push(el("p", tooLargeText, "hc-caution"));
    review.replaceChildren(...parts,
      el("div", null, "rx-preset-review-actions", cancel, accept));
    review.hidden = false;
    primary();
    accept.focus();
  };
  file.onchange = async () => {
    const chosen = file.files?.[0];
    file.value = "";
    if (!chosen) return;
    const turn = ++chosenFile, actor = hc.actor;
    const latest = () => turn === chosenFile && box.isConnected && current() && hc.actor === actor;
    closeReview();
    if (!hc.actor) {message.textContent = HC_ERRORS.actor_required; return;}
    if (chosen.size > RX_PRESET_CSV_BYTES) {message.textContent = "ファイルが大きすぎます。64KBまでにしてください。"; return;}
    let lines;
    try {lines = rxPresetLines(rxDecodeCsv(await chosen.arrayBuffer()));} catch {
      if (latest()) message.textContent = "ファイルを読めませんでした。UTF-8 か Shift_JIS の文字のファイルを選んでください。";
      return;
    }
    if (!latest()) return;
    if (lines.length > RX_PRESET_CSV_LINES) {
      message.textContent = `1回に取り込めるのは${RX_PRESET_CSV_LINES}行までです（このファイルは${lines.length}行）。ファイルを分けてください。`; return;
    }
    const count = lines.filter(line => line.trim()).length;
    if (!count) {message.textContent = "取り込める行がありません。1行に「番号,用法,かな」の形で書いてください。"; return;}
    // A Shift_JIS file under 64KB can grow past the request limit as UTF-8: refuse before sending.
    if (tooLarge({lines})) {message.textContent = tooLargeText; return;}
    message.textContent = "ファイルの内容を確認しています…";
    try {
      const preview = await hcPost("pharmacy/usage-preset.preview", {lines}, {quiet: true});
      if (!latest()) return;
      message.textContent = "";
      showReview(chosen.name, count, preview, latest);
    } catch (error) {
      if (latest()) message.textContent = error.code === "invalid_fields" ?
        "1行が長すぎるか、行が多すぎます。1行に「番号,用法,かな」の形で書いてください。" : failure(error, null);
    }
  };

  load();
  return box;
}

function showUsagePresetsScreen() {
  const current = hcScreen(); markPatient(null);
  shell.heading("用法の候補", "事業所全体");
  hcMain(usagePresetsPanel(current));
}
hcScreens.register("pharmacy.usage-presets", {
  label: "用法の候補", order: 69, nav: true,
  available: () => hc.enabled && Boolean(hc.meta?.modules?.some(m => m.name === "pharmacy")),
  listKind: "none", show: () => showUsagePresetsScreen()
});
