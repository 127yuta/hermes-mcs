"use strict";
// #1084 group 4: one drug candidate row, and the adopted-drug screen whose drugs come first among the candidates.
// Form codes 3 and 8 have no meaning recorded in the repository, so only these three are named (design 3.8).
const RX_FORM_NAMES = {1: "内用", 4: "注射", 6: "外用"};
const RX_ADOPTED_CSV_BYTES = 64 * 1024;
const RX_ADOPTED_CSV_LINES = 500;
const RX_ADOPTED_PROBLEMS_SHOWN = 20;
const RX_CATALOG_STATES = {active: "承認済みの辞書", unapproved: "未承認の辞書（候補は出ません）",
  unconfigured: "未設定（候補は出ません）", invalid: "読めません（候補は出ません）"};
const RX_ADOPTED_EDITORS = "採用薬を変えられるのは管理者・薬剤師・事務です。";

const rxDrugLabel = item => item.unit ? `${item.name}（${item.unit}）` : item.name;
function rxDrugDetail(item, includeUnit = true) {
  return [includeUnit && item.unit, item.generic_name, RX_FORM_NAMES[item.form_code], rxPublicDrugCode(item)].filter(Boolean).join("・");
}
// A recent or adopted mark is not a product identifier. Only compare the visible product details.
const rxDrugText = text => directoryKey(String(text || "").normalize("NFKC").replace(/([0-9])\s+(?=[0-9])/g, "$1\x00"));
const rxDrugDisplayKey = item => JSON.stringify([rxDrugText(item.name), rxDrugText(rxDrugDetail(item)), item.generic === true]);
const RX_DRUG_AMBIGUOUS = "同名の薬があります。コードで絞り込んでください。";
// Keep complete decimal numbers together, as in drug_catalog._text_key. Codes remain searchable in part.
const rxDrugKey = text => rxDrugText(text)
  .replace(/[0-9]+(?:\.[0-9]+)?/g, number =>
    "\x1e" + (number.includes(".") ? number.replace(/\.?0+$/, "") : number) + "\x1e");
function rxAdoptedFilter(filter) {
  const words = filter.split(/\s+/).filter(Boolean).map(word => {
    const code = directoryKey(word);
    return {text: rxDrugKey(word), code: /^[0-9]{1,3}$/.test(code) ? null : code};
  });
  return row => {
    if (!words.length) return true;
    const fields = [row.name, row.generic_name, row.unit].map(rxDrugKey);
    const code = directoryKey(row.drug_code);
    return words.every(word => fields.some(text => text.includes(word.text)) || (word.code && code.includes(word.code)));
  };
}
function rxDrugMarks(item) {
  const marks = el("span", null, "chips rx-choice-marks");
  if (item.adopted) marks.append(chip("採用", "done"));
  if (item.recent) marks.append(chip("最近", "info"));
  if (item.generic === true) marks.append(chip("後発", "muted"));
  return marks;
}
function rxDrugChoice(item, id, items = []) {
  const option = id ? {role: "option", tabIndex: -1, "aria-selected": "false", id} : {};
  const key = rxDrugDisplayKey(item);
  const ambiguous = item.ambiguous === true || items.some(other => other.code !== item.code && rxDrugDisplayKey(other) === key);
  const detail = [rxDrugDetail(item), ambiguous && RX_DRUG_AMBIGUOUS].filter(Boolean).join("　");
  return el("button", null, "text-button rx-choice", {type: "button", disabled: ambiguous, ...option},
    el("span", item.name, "rx-choice-name"), rxDrugMarks(item), el("span", detail, "rx-choice-sub"));
}
// What the status line reads out for a candidate list: the count, adopted first, and how many were cut.
function rxDrugCount(data) {
  const lead = data.items[0]?.adopted ? "、採用薬が先頭" : "";
  const more = data.more ? `ほかに ${data.more} 件。規格や剤形を足すと絞れます。` : "";
  return `候補${data.items.length}件${lead}${more ? "。" + more : ""}`;
}
function rxAdoptedEntry() {
  return el("p", null, "rx-adopted-entry",
    el("button", "採用薬を開く", "text-button", {type: "button", onclick: () => setScreen("pharmacy.adopted")}));
}

// Reading a CSV in the browser: UTF-8 first, else Shift_JIS; both strict, so unreadable bytes throw instead of
// turning into replacement characters. Each line names one drug by code or name (its first cell).
function rxDecodeCsv(buffer) {
  try {return new TextDecoder("utf-8", {fatal: true}).decode(buffer).replace(/^\uFEFF/, "");} catch {
    return new TextDecoder("shift_jis", {fatal: true}).decode(buffer);
  }
}
// Blank lines stay (as "") so each line keeps its number in the file; only the blanks at the end go.
function rxCsvLines(text) {
  const input = text.replace(/^\uFEFF/, "").replace(/\r\n?/g, "\n");
  const field = /(?:"((?:[^"]|"")*)"|([^",\t\n]*))([,\t\n]|$)/y;
  const lines = [];
  let first = true;
  while (field.lastIndex < input.length) {
    const match = field.exec(input);
    if (!match) return null;
    const value = match[1] ?? match[2];
    if (first) {
      if (value.includes("\n")) return null;
      lines.push(value.replace(/""/g, '"').trim());
    } else {
      // Preserve physical line numbers across quoted notes.
      for (const char of value) if (char === "\n") lines.push("");
    }
    first = match[3] === "\n";
  }
  while (lines.length && !lines.at(-1)) lines.pop();
  return lines;
}

function adoptedDrugsPanel(current, readPart = api, searchTarget = null) {
  const box = el("div", null, "rx-adopted");
  const message = el("p", "", "rx-adopted-message", {role: "status"});
  const query = el("input", null, "", {type: "search", name: "adopted_query", autocomplete: "off"});
  const include = el("input", null, "", {type: "checkbox", name: "include_removed"});
  const file = el("input", null, "rx-adopted-file", {type: "file", accept: ".csv,.txt,text/csv,text/plain", hidden: true});
  const add = el("button", "＋ 薬を採用する", "button button-primary", {type: "button", "aria-expanded": "false"});
  const csv = el("button", "一覧から取り込む（CSV）", "button", {type: "button", onclick: () => file.click()});
  const tools = el("div", null, "rx-adopted-tools",
    el("label", null, "hc-field rx-adopted-query", el("span", "採用薬を探す"), query),
    el("label", null, "rx-timing", include, el("span", "外した薬も表示")), el("span", null, "rx-adopted-actions", csv, add));
  const adder = el("section", null, "rx-adopted-add", {"aria-label": "薬を採用する"});
  const review = el("section", null, "rx-adopted-review", {"aria-label": "取り込みの確認"});
  const list = el("div", null, "rx-adopted-list");
  const footer = el("p", "", "hc-quiet rx-adopted-status");
  adder.hidden = true; review.hidden = true;
  box.append(tools, file, message, adder, review, list, footer);
  let data = null, filter = "", searched = "";
  // One green button: the import's acceptance while it is reviewed, else adding a drug.
  const primary = () => {add.className = review.hidden ? "button button-primary" : "button";};

  const failure = error => error.code === "not_qualified" ? RX_ADOPTED_EDITORS :
    error.code === "version_conflict" ? "確認の後にマスターか採用薬が変わりました。変更は保存していません。もう一度お試しください。" :
      error.code === "invalid_fields" ? "内容を確認できませんでした。ファイルや選んだ薬を確かめてください。" : error.message;
  const reload = () => {
    if (searched && searched === term.value.trim()) lookup(searched);
    return load();
  };
  const write = async (op, body, done) => {
    if (!hc.actor) {message.textContent = HC_ERRORS.actor_required; return null;}
    try {
      const result = await hcPost(op, body, {quiet: true});
      if (!box.isConnected || !current()) return null;
      message.textContent = done(result.record);
      await reload();
      return result;
    } catch (error) {
      if (box.isConnected && current()) {
        message.textContent = failure(error);
        if (op === "pharmacy/adopted-drug.add" && error.code === "version_conflict") await reload();
      }
      return null;
    }
  };

  const writeOnce = async (button, op, body, done) => {
    if (button.disabled) return;
    button.disabled = true;
    if (!await write(op, body, done)) button.disabled = false;
  };

  const adopt = (button, item, sha256, again = false) => {
    const expected = {sha256, name: item.name, unit: item.unit};
    const body = {code: item.code || item.drug_code, expected_product: expected};
    if (again) Object.assign(body, {id: item.adopted_id, expected_version: item.version});
    return writeOnce(button, "pharmacy/adopted-drug.add", body,
      () => `${rxDrugLabel(item)}を${again ? "もう一度" : ""}採用しました。`);
  };

  const render = (target = null) => {
    const matches = rxAdoptedFilter(filter);
    const catalog = data.catalog || {};
    const rows = data.items.filter(row => (include.checked || !row.removed_at) && matches(row));
    const counts = new Map();
    for (const row of rows) {
      const key = rxDrugDisplayKey(row);
      counts.set(key, (counts.get(key) || 0) + 1);
    }
    const table = rowTable(["薬剤名", "一般名・剤形", "後発", "登録者・登録日", ""], {label: "採用薬の一覧", className: "hc-table rx-adopted-rows"});
    if (!rows.length) {
      table.body.append(emptyRow(data.items.length ? "条件に合う採用薬はありません。" : "採用薬はまだありません。「＋ 薬を採用する」から入れられます。", 5));
    }
    const hits = target ? rows.filter(row => !row.removed_at && row.adopted_id === target.id) : [];
    let match;
    for (const row of rows) {
      const label = rxDrugLabel(row);
      const name = el("div", null, "rx-adopted-name", el("strong", label));
      if (row.in_master === false) name.append(chip("マスターから消えた", "warn"));
      if (row.removed_at) name.append(chip("外した", "muted"));
      if (row.in_master === false) {
        name.append(el("small", row.removed_at ? "辞書にないため採用できません。後継の薬を採用してください。" :
          "今の医薬品マスターに無い薬です。外すか、後継の薬を採用してください。", "rx-adopted-gone"));
      }
      const action = row.removed_at && (!row.in_master || !catalog.sha256) ? "" : row.removed_at ?
        el("button", "もう一度採用する", "text-button", {type: "button", "aria-label": `${label}をもう一度採用する`,
          onclick: () => adopt(action, row, catalog.sha256, true)}) :
        el("button", "外す", "text-button", {type: "button", "aria-label": `${label}を外す`,
          onclick: () => writeOnce(action, "pharmacy/adopted-drug.remove", {id: row.adopted_id, expected_version: row.version},
            () => `${label}を外しました。`)});
      if (action && counts.get(rxDrugDisplayKey(row)) > 1) {
        action.disabled = true;
        name.append(el("small", RX_DRUG_AMBIGUOUS, "rx-adopted-gone"));
      }
      const entry = plainRow([name, rxDrugDetail(row, false),
        row.generic === true ? chip("後発", "muted") : "", `${row.adopted_by_name || `職員ID ${row.adopted_by}`}・${fmt(row.adopted_at, {year: "numeric", month: "2-digit", day: "2-digit"})}`,
        action]);
      table.body.append(entry);
      if (hits.length === 1 && row === hits[0]) match = entry;
    }
    const active = data.items.filter(row => !row.removed_at).length;
    list.replaceChildren(el("p", `採用中 ${active}件${data.items.length > active ? `・外した薬 ${data.items.length - active}件` : ""}`, "hc-quiet"), table.table);
    const edition = catalog.as_of ? `${catalog.as_of.replaceAll("-", "/")} 版・` : "";
    const rebuild = catalog.status === "active" && catalog.search_file && catalog.search_file !== "active" ?
      "検索用のファイルの作り直しを推奨します（運用者が mcs drug build-search で作ります）。" : "";
    footer.textContent = `医薬品マスター　${edition}${RX_CATALOG_STATES[catalog.status] || "状態を確認できません"}${rebuild ? "。" + rebuild : ""}`;
    target?.show(list, match, match?.firstElementChild);
  };
  let loadTurn = 0;
  const load = async () => {
    const turn = ++loadTurn;
    const latest = () => turn === loadTurn && box.isConnected && current();
    try {
      const next = await readPart("hc/pharmacy/adopted-drugs");
      if (!latest()) return;
      data = next;
      render(searchTarget);
      searchTarget = null;
    } catch (error) {
      if (!latest()) return;
      data = null;
      list.replaceChildren(readProblem("採用薬を読み込めませんでした。", error, load));
    }
  };
  bindDebouncedSearch(query, () => filter, next => {filter = next; if (data) render();}, {delay: 150});
  include.onchange = () => {if (data) render();};

  // Adding one drug: search the approved dictionary and adopt a candidate.
  const term = el("input", null, "", {type: "search", name: "adopt_query", autocomplete: "off"});
  const found = el("div", null, "rx-choices rx-adopted-found", {role: "group", "aria-label": "採用できる薬"});
  const note = el("p", "", "hc-quiet", {role: "status"});
  adder.append(el("h3", "薬を採用する"), el("label", null, "hc-field", el("span", "薬剤名・一般名・コードの一部（規格の数字も使えます）"), term),
    note, found, el("button", "閉じる", "text-button", {type: "button", onclick: () => toggleAdder(false)}));
  let searchTurn = 0;
  const lookup = async text => {
    const turn = ++searchTurn;
    const latest = () => turn === searchTurn && box.isConnected && current() && term.value.trim() === text;
    found.replaceChildren();
    if (!text) {note.textContent = ""; return;}
    note.textContent = "医薬品マスターを検索しています…";
    try {
      const result = await readPart("hc/pharmacy/drug-search", {q: text});
      if (!latest()) return;
      if (result.items.length && (result.status !== "active" || !result.catalog_sha256)) {
        note.textContent = "マスターの版を確認できません。画面を再読み込みしてください。";
        return;
      }
      for (const item of result.items) {
        const choice = rxDrugChoice(item, "", result.items);
        if (item.adopted) choice.disabled = true;
        choice.onclick = () => {
          if (!choice.disabled && latest()) return adopt(choice, item, result.catalog_sha256);
        };
        found.append(choice);
      }
      note.textContent = result.items.length ? `候補${result.items.length}件。${result.more ? `ほかに ${result.more} 件。規格や剤形を足すと絞れます。` : ""}押すと採用します。` :
        result.status === "active" ? "一致する薬がありません。" : "医薬品マスターが使えないため、採用薬を追加できません。";
    } catch {
      if (!latest()) return;
      note.textContent = "医薬品マスターを検索できませんでした。";
      found.append(el("button", "もう一度検索する", "text-button", {type: "button", onclick: () => lookup(term.value.trim())}));
    }
  };
  const clearCandidates = () => {
    searchTurn++;
    searched = "";
    found.replaceChildren();
    note.textContent = "";
  };
  term.addEventListener("compositionstart", clearCandidates);
  term.oninput = () => {if (term.value.trim() !== searched) clearCandidates();};
  bindDebouncedSearch(term, () => searched, next => {searched = next; return lookup(next);}, {delay: 300});
  const toggleAdder = open => {
    adder.hidden = !open;
    add.setAttribute("aria-expanded", String(open));
    if (open) term.focus(); else add.focus();
  };
  add.onclick = () => toggleAdder(adder.hidden);

  // CSV: read on the screen, checked by the server without saving, then adopted as reviewed in one write.
  let fileTurn = 0;
  const closeReview = () => {review.hidden = true; review.replaceChildren(); primary();};
  const showReview = (fileName, count, preview) => {
    const duplicates = preview.resolved.length - preview.codes.length;
    // Keep the CSV line number for reconciliation, without echoing identifiers from the source cells.
    const taken = el("ul", null, "rx-adopted-review-list rx-adopted-review-taken", {"aria-label": "採用する薬", tabIndex: 0});
    const first = new Map();
    for (const row of preview.resolved) {
      const duplicate = first.has(row.code) ? `（${first.get(row.code)}行目と重複）` : "";
      if (!duplicate) first.set(row.code, row.line);
      taken.append(el("li", `${row.line}行目　${rxDrugLabel(row)}${duplicate}`));
    }
    const candidates = row => `${row.candidates.join("／")}${row.count > row.candidates.length ? " ほか" : ""}`;
    const skipped = [...preview.ambiguous.map(row => ({...row, problem: "ambiguous"})),
      ...preview.missing.map(row => ({...row, problem: "missing"}))].sort((a, b) => a.line - b.line);
    const source = row => /^[a-z0-9]+$/i.test(directoryKey(row.text)) || /[0-9]{9}/.test(directoryKey(row.text)) ? "" : `「${row.text}」`;
    const problems = skipped.map(row => `${row.line}行目${source(row)}` + (row.problem === "missing" ? "はマスターに見つかりません。入れません。" :
      row.matching_codes ? "は同名の薬が複数あります。該当するコードで書いてください。" :
      row.count > 1 ? `は規格が複数あります（${candidates(row)}）。入れません。規格を足した名前かコードで書いてください。` :
        `は名前が完全には一致しません（候補: ${candidates(row)}）。入れません。品名どおりかコードで書いてください。`));
    const items = el("ul", null, "rx-adopted-review-list", {"aria-label": "入れない行"});
    for (const text of problems.slice(0, RX_ADOPTED_PROBLEMS_SHOWN)) items.append(el("li", text));
    if (problems.length > RX_ADOPTED_PROBLEMS_SHOWN) items.append(el("li", `ほか ${problems.length - RX_ADOPTED_PROBLEMS_SHOWN} 行も入れません。`));
    const accept = el("button", "この内容で採用する", "button button-primary", {type: "button"});
    const cancel = el("button", "やめる", "button", {type: "button", onclick: () => {closeReview(); csv.focus();}});
    accept.disabled = !preview.codes.length;
    accept.onclick = async () => {
      if (accept.disabled) return;
      accept.disabled = cancel.disabled = csv.disabled = file.disabled = true;
      const result = await write("pharmacy/adopted-drug.import", {codes: preview.codes, digest: preview.digest},
        record => `${record.added + record.readopted}件を採用しました${record.unchanged ? `（${record.unchanged}件はすでに採用中）` : ""}。`);
      cancel.disabled = csv.disabled = file.disabled = false;
      if (result) {closeReview(); csv.focus();} else if (box.isConnected) accept.disabled = false;
    };
    const parts = [el("h3", `取り込みの確認（${fileName}・${count}行）`), el("p", "まだ保存していません。", "hc-quiet"),
      el("p", `採用するのは次の${preview.codes.length}件です（コードか品名がマスターと完全に一致した行${duplicates ? `。重複した${duplicates}行は1件にまとめます` : ""}）。`),
      preview.resolved.length ? taken : el("p", "採用できる行はありません。", "hc-quiet")];
    if (problems.length) parts.push(el("p", `入れない行 ${problems.length}行`), items);
    review.replaceChildren(...parts,
      el("div", null, "rx-adopted-review-actions", cancel, accept));
    review.hidden = false;
    primary();
    accept.focus();
  };
  file.onchange = async () => {
    const chosen = file.files?.[0];
    file.value = "";
    if (!chosen || file.disabled) return;
    const turn = ++fileTurn;
    const latest = () => turn === fileTurn && box.isConnected && current();
    closeReview();
    if (chosen.size > RX_ADOPTED_CSV_BYTES) {message.textContent = "ファイルが大きすぎます。64KBまでにしてください。"; return;}
    message.textContent = "ファイルを読み込んでいます…";
    let lines;
    try {lines = rxCsvLines(rxDecodeCsv(await chosen.arrayBuffer()));} catch {
      if (!latest()) return;
      message.textContent = "ファイルを読めませんでした。UTF-8 か Shift_JIS の文字のファイルを選んでください。"; return;
    }
    if (!latest()) return;
    if (!lines) {message.textContent = "CSVの引用符と先頭列の改行を確認してください。"; return;}
    if (lines.length > RX_ADOPTED_CSV_LINES) {
      message.textContent = `1回に取り込めるのは500行までです（このファイルは${lines.length}行）。ファイルを分けてください。`; return;
    }
    const count = lines.filter(Boolean).length;
    if (!count) {message.textContent = "取り込める行がありません。1行に1つ、コードか薬剤名を書いてください。"; return;}
    // A Shift_JIS file under 64KB can grow past the request limit as UTF-8: refuse before sending.
    if (new TextEncoder().encode(JSON.stringify({lines, actor: hc.actor})).length > RX_ADOPTED_CSV_BYTES) {
      message.textContent = "一度に取り込める量を超えています。ファイルを2つ以上に分けて、1つずつ取り込んでください。"; return;
    }
    message.textContent = "ファイルの内容を確認しています…";
    try {
      const preview = await hcPost("pharmacy/adopted-drug.preview", {lines}, {quiet: true});
      if (!latest()) return;
      if (preview.status !== "active") {message.textContent = "医薬品マスターが使えないため、取り込めません。"; return;}
      message.textContent = "";
      showReview(chosen.name, count, preview);
    } catch (error) {
      if (latest()) message.textContent = error.code === "invalid_fields" ?
        "1行が長すぎるか、行が多すぎます。1行に1つ、100字までで書いてください。" : failure(error);
    }
  };

  load();
  return box;
}

function showAdoptedDrugsScreen({searchTarget} = {}) {
  const current = hcScreen(); markPatient(null);
  shell.heading("採用薬", "事業所全体");
  hcMain(adoptedDrugsPanel(current, api, searchTarget));
}
hcScreens.register("pharmacy.adopted", {
  label: "採用薬", order: 68, navGroup: "medicine",
  available: () => hc.enabled && Boolean(hc.meta?.modules?.some(m => m.name === "pharmacy")),
  listKind: "none", show: showAdoptedDrugsScreen
});
