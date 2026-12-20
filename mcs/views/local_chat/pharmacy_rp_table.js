"use strict";
// #1084 group 2: the rp table of the prescription workspace. One tbody is one rp (剤): its drug rows, the usage row
// the drugs share, and a detail row opened on request. Enter walks the fields in reading order; Alt+Enter, the menu
// key or Shift+F10 opens a row's menu. What group 3 adds (調剤 cells, its legend, more menu items) comes in through
// rxRowAction and rxPrepHooks; the groups and mixes read with a record follow the rows until they are saved.
const RX_MAX_LINES = 60;
const RX_ROW_ACTIONS = [];
const RX_PREP = {};
// Group 3 adds a row menu item: {key, label, run(row, table)}.
function rxRowAction(action) {RX_ROW_ACTIONS.push(action);}
// Group 3 draws the 調剤 cell of a row and the legend above the table: {cell(row, table), legend(node, table)}.
function rxPrepHooks(hooks) {Object.assign(RX_PREP, hooks);}

function rxShown(node, root) {
  for (let at = node; at && at !== root; at = at.parentNode) if (at.hidden) return false;
  return !node.disabled;
}
const rxTag = node => String(node?.tagName || "").toLowerCase();
function rxLabeled(text, control, cls = "rx-field") {return el("label", null, cls, el("span", text), control);}
function rxSelect(name, choices, value) {
  const select = el("select", null, "", {name});
  for (const [key, text] of Object.entries(choices)) select.append(el("option", text, "", {value: key}));
  select.value = value || "";
  return select;
}
const rxDays = value => Number.isInteger(value) ? value : null;
function rxPeriodText(start, end) {
  if (!start && !end) return "";
  return `${start ? dayLabel(start) : ""}〜${end ? dayLabel(end) : ""}`;
}

// The menu of a row, the rp's source of 前回Do, or the screen: one at a time, keyboard first.
function rxMenu(form) {
  let open = null;
  const close = (focus = true) => {
    if (!open) return;
    const {node, back, anchor} = open;
    open = null;
    node.remove();
    anchor?.setAttribute("aria-expanded", "false");
    if (focus && back?.isConnected) back.focus();
  };
  const show = (place, cls, label, items, back, anchor = null) => {
    close(false);
    const node = el("div", null, `rx-popup ${cls}`, {role: "menu", "aria-label": label});
    const entries = items.filter(Boolean).map(item => {
      const button = el("button", null, "rx-menu-item", {type: "button", role: "menuitem", tabIndex: -1});
      button.append(el("span", item.label));
      if (item.hint) button.append(el("kbd", item.hint));
      button.disabled = Boolean(item.disabled);
      button.onmousedown = event => event.preventDefault();
      button.onclick = () => {if (!button.disabled) {close(false); return item.run();}};
      node.append(button);
      return {...item, button};
    });
    place.append(node);
    anchor?.setAttribute("aria-expanded", "true");
    open = {node, back, anchor, entries};
    (entries.find(entry => !entry.disabled) || entries[0])?.button.focus();
    return node;
  };
  // Keys while a menu is open; true when the key belonged to the menu.
  const key = event => {
    if (!open) return false;
    const {entries} = open;
    const at = entries.findIndex(entry => entry.button === document.activeElement);
    if (event.key === "Escape" || event.key === "Tab") {
      if (event.key === "Escape") event.preventDefault();
      close(event.key === "Escape");
      return true;
    }
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const live = entries.filter(entry => !entry.disabled);
      if (!live.length) return true;
      const index = live.findIndex(entry => entry.button === document.activeElement);
      const next = index < 0 ? 0 : (index + (event.key === "ArrowDown" ? 1 : -1) + live.length) % live.length;
      live[next].button.focus();
      return true;
    }
    // Enter or Space on a focused item runs that item; a letter runs its shortcut.
    if ((event.key === "Enter" || event.key === " ") && !event.altKey && at >= 0) {
      event.preventDefault();
      entries[at].button.click();
      return true;
    }
    const hit = entries.find(entry => entry.keys?.includes(event.key) && !entry.disabled);
    if (hit) {event.preventDefault(); hit.button.click(); return true;}
    return false;
  };
  form.addEventListener("focusout", event => {
    if (open && event.relatedTarget && !open.node.contains(event.relatedTarget)) close(false);
  });
  return {show, close, key, isOpen: () => Boolean(open)};
}

// The rp table. ``options.patientId`` asks for usage candidates; ``options.changed`` is told of every change.
function rxGrid(record, options = {}) {
  const table = el("table", null, "rx-grid", {"aria-label": "処方の剤と薬剤"});
  const legend = el("div", null, "rx-prep-legend", {"aria-live": "polite"});
  const count = el("p", "", "rx-count hc-quiet", {role: "status"});
  const undoBar = el("div", null, "rx-undo-bar", {role: "status"});
  undoBar.hidden = true;
  // The last removed drug, until it is restored or the rows it belonged to are replaced.
  let lastRemoved = null;
  const dropUndo = () => {lastRemoved = null; undoBar.hidden = true; undoBar.replaceChildren();};
  const head = el("thead", null, "", el("tr", null, "",
    ...["", "薬剤", "1回量", "用法", "総量", "調剤", "区分", "服用期間", ""].map((text, index) =>
      el("th", text, `rx-c-${["no", "name", "qty", "usage", "total", "prep", "kind", "period", "op"][index]}`, {scope: "col"}))));
  head.firstChild.lastChild.setAttribute("aria-label", "操作");
  const sheet = el("tbody", null, "rx-sheet");
  table.append(head, sheet);
  const grid = {table, legend, count, undoBar, sheet, record};
  let serial = 0, fresh = null;
  // Groups and mixes keep the keys of their rows, and become positions again when they are saved.
  const prep = {groups: [], mixes: []};

  const rps = () => [...table.querySelectorAll(".rx-rp")];
  const rowsOf = rp => [...rp.querySelectorAll(".rx-drug")];
  const allRows = () => rps().flatMap(rowsOf);
  const named = rp => rowsOf(rp).filter(row => row.inputs.drug_name.value.trim());
  // Only a spare row can disappear without the explicit row action. A saved drug may have had just a name.
  const spare = row => !row.recordedDrug && [...Object.values(row.inputs), ...Object.values(row.more)]
    .every(input => !input.value.trim() && !input.validity?.badInput);
  grid.needsName = row => {
    if (row.inputs.drug_name.value.trim()) return false;
    if (!spare(row)) return true;
    // A wholly unnamed rp would lose even its shared instructions. Flag just its first spare row.
    const rp = grid.rpOf(row);
    return Boolean(rp && rowsOf(rp)[0] === row && rowsOf(rp).every(spare) && rp.hasInstructions());
  };
  grid.rps = rps;
  grid.rows = allRows;
  grid.rowsOf = rowsOf;
  grid.rpOf = row => row.closest(".rx-rp");
  grid.prep = prep;
  const notify = () => {draw(); options.changed?.();};
  grid.changed = notify;
  // A row operation by the staff is an edit, as typing is (a read laid over the form waits for it).
  const edited = () => {options.edited?.(); notify();};

  // A period end depends only on the start and the number of days. Share in-flight reads
  // within this prescription, but let each rp change its mind independently.
  const periods = new Map();
  function readPeriod(asked) {
    const key = JSON.stringify(asked);
    let request = periods.get(key);
    if (!request) {
      const controller = new AbortController();
      request = {controller, users: 0};
      periods.set(key, request);
      request.result = api("hc/pharmacy/period-end", asked, {signal: controller.signal}).finally(() => {
        if (periods.get(key) === request) periods.delete(key);
      });
    }
    request.users++;
    return {asked, result: request.result, cancel() {
      if (--request.users === 0 && periods.get(key) === request) {
        periods.delete(key);
        request.controller.abort();
      }
    }};
  }
  // Each end has its own validation mark. Recompute the form and its outlook once for the batch.
  let periodUpdate = null;
  function periodFilled(ended) {
    options.unmark?.(ended);
    periodUpdate ??= Promise.resolve().then(() => {
      periodUpdate = null;
      if (table.isConnected) options.changed?.();
    });
    return periodUpdate;
  }
  const removeRp = rp => {rp.cancelPeriod(); rp.remove();};

  // A ratio is free text. Only the original drugs, in order and still in the same rp, can take it over.
  const mixMember = row => ({key: row.dataset.key, name: row.inputs.drug_name.value.trim(),
    code: row.dataset.code, system: row.dataset.system});
  function mixChange(mix, members) {
    if (!members.length) return "対象の薬剤をすべて外しました。";
    if (members.length < 2 || members.length !== mix.members.length) return "対象の薬剤が変わりました。";
    const rp = grid.rpOf(members[0]);
    if (members.some(row => grid.rpOf(row) !== rp)) return "対象の薬剤が別の剤に分かれました。";
    for (const [index, row] of members.entries()) {
      const now = mixMember(row), was = mix.members[index];
      if (now.key !== was.key) return "薬剤の並び順が変わりました。";
      if (now.name !== was.name || now.code !== was.code || now.system !== was.system) return "薬剤名かコードが変わりました。";
    }
    return "";
  }
  grid.mixPlan = () => {
    const changes = new Map(), numbers = new Map();
    const rows = prep.mixes.length ? rps().flatMap(named) : [];
    for (const mix of prep.mixes) {
      const reason = mixChange(mix, rows.filter(row => row.line.mix_no === mix.mix_no));
      if (reason) changes.set(mix.mix_no, {mix, reason});
      else numbers.set(mix.mix_no, numbers.size + 1);
    }
    return {changes, numbers};
  };
  function drawPrep(row, changes) {
    const cell = row.parts.prep;
    if (RX_PREP.cell) {RX_PREP.cell(row, grid); return;}
    const marks = [];
    for (const group of prep.groups) {
      if (group.keys.includes(row.dataset.key)) marks.push(chip(group.label || `${RX_PREP_KINDS[group.kind] || "グループ"}${group.group_no}`, "info"));
    }
    if (Number.isInteger(row.line.mix_no)) {
      const changed = changes.has(row.line.mix_no);
      marks.push(chip(`混合${row.line.mix_no}${changed ? " 要確認" : ""}`, changed ? "warn" : "muted"));
    }
    if (row.line.pack_exclusion) marks.push(chip(`包外（${RX_PACK_EXCLUSIONS[row.line.pack_exclusion] || "その他"}）`, "muted"));
    cell.replaceChildren(...marks);
  }
  function drawLegend(changes) {
    if (RX_PREP.legend) {RX_PREP.legend(legend, grid); return;}
    const parts = prep.groups.map(group => {
      const when = (group.timings || []).map(key => RX_TIMINGS[key]).filter(Boolean).join("・");
      return `${group.label || "グループ"}　${RX_PREP_KINDS[group.kind] || ""}${when ? `（${when}）` : ""}`;
    });
    for (const mix of prep.mixes) parts.push(changes.has(mix.mix_no) ? `混合${mix.mix_no}　解除の確認が必要です` :
      `混合${mix.mix_no}${mix.ratio_text ? `　${mix.ratio_text}` : ""}`);
    legend.replaceChildren(...(parts.length ? [el("span", "調剤の指示", "rx-legend-title"), ...parts.map(text => el("span", text, "chip"))] : []));
    legend.hidden = !parts.length;
  }
  function draw() {
    const list = rps();
    let lines = 0;
    list.forEach((rp, r) => {
      rp.setAttribute("aria-label", `剤${r + 1}`);
      rp.number = r + 1;
      rp.relabel();
      lines += rowsOf(rp).length;
    });
    const pending = fresh.querySelector(".rx-drug");
    pending?.relabel("新しい剤", 1);
    grid.lineCount = lines;
    count.textContent = lines > RX_MAX_LINES ? `薬剤 ${lines} / ${RX_MAX_LINES}　${rxOverLimit(lines)}` :
      lines >= RX_MAX_LINES ? `薬剤 ${lines} / ${RX_MAX_LINES}　上限の${RX_MAX_LINES}行です。追加や復元には空きが必要です。` :
        `薬剤 ${lines} / ${RX_MAX_LINES}`;
    if (pending) for (const input of Object.values(pending.inputs)) input.disabled = lines >= RX_MAX_LINES && !input.value;
    drawPreparation();
  }
  function drawPreparation() {
    const {changes} = grid.mixPlan();
    for (const row of allRows()) drawPrep(row, changes);
    drawLegend(changes);
  }
  grid.full = () => allRows().length >= RX_MAX_LINES;

  // ---- One drug row inside an rp.
  function drugRow(line = {}) {
    const row = rxLineRow(line);
    row.dataset.key = String(++serial);
    const showName = () => {row.moreLabel.textContent = `薬剤${row.number}　${row.inputs.drug_name.value.trim() || "（未入力）"}`;};
    row.relabel = (rpLabel, index) => {
      row.number = index;
      const name = `${rpLabel} 薬剤${index}`;
      row.inputs.drug_name.setAttribute("aria-label", `${name} 薬剤名`);
      row.inputs.dose.setAttribute("aria-label", `${name} 1回量`);
      row.inputs.total_quantity.setAttribute("aria-label", `${name} 総量`);
      row.inputs.total_unit.setAttribute("aria-label", `${name} 総量の単位`);
      row.more.daily_quantity.setAttribute("aria-label", `${name} 1日の量`);
      row.more.quantity_unit.setAttribute("aria-label", `${name} 1日の量の単位`);
      row.more.comment.setAttribute("aria-label", `${name} コメント`);
      row.op.setAttribute("aria-label", `${name}の操作`);
      row.firstChild.textContent = index === 1 ? rpLabel.replace("新しい剤", "新") : "";
      showName();
    };
    row.moreLabel = el("span", "", "rx-more-name");
    row.op.onclick = () => openRowMenu(row, row.inputs.drug_name);
    const marks = () => {
      const list = [];
      if (row.dataset.adopted === "0") list.push(chip("未採用", "warn"));
      if (row.review && !row.review.done) list.push(chip("要確認", "warn"));
      if (row.copiedComment && row.more.comment.value.trim()) list.push(chip("コメントを写した", "muted"));
      row.parts.marks.replaceChildren(...list);
    };
    row.refreshMarks = marks;
    row.drugChanged = () => {marks(); grid.rpOf(row)?.decide();};
    row.inputs.drug_name.addEventListener("input", () => {
      showName();
      // Free text can suspend the master's decision. Clearing it restores the remaining drugs' kind.
      const rp = grid.rpOf(row);
      if (!row.dataset.code && rp && (rp.kindSource === "master" || !row.inputs.drug_name.value.trim())) rp.decide();
      if (row.line.mix_no) drawPreparation();
    });
    // A typed dose is what the totals and the daily amount are read from; a typed total is the person's own.
    row.inputs.dose.addEventListener("input", event => {if (!event?.rxFilled) grid.rpOf(row)?.doseChanged?.(row);});
    row.inputs.dose.addEventListener("blur", () => grid.rpOf(row)?.syncRead());
    // A quantity and its unit are one decision, including a deliberate clear.
    row.autoDaily = line.usage_read === "rule" && Boolean(line.daily_quantity);
    row.dailyManual = line.usage_read === "manual" && Boolean(line.daily_quantity || line.quantity_unit);
    // A saved "manual" may describe the schedule alone. Keep the amount but check a changed count.
    row.dailyCount = line.daily_quantity ? line.per_day ?? null : null;
    for (const input of [row.more.daily_quantity, row.more.quantity_unit]) {
      input.addEventListener("input", event => {
        if (event?.rxFilled) return;
        row.dailyManual = true;
        row.dailyCount = null;
      });
    }
    const {total_quantity: total, total_unit: unit} = row.inputs;
    total.addEventListener("input", event => {
      if (event?.rxFilled) return;
      row.totalAuto = false;
      row.parts.auto.textContent = "";
    });
    unit.addEventListener("input", event => {
      if (event?.rxFilled) return;
      row.unitEntered = Boolean(unit.value.trim());
      // A unit edit cannot convert a previously calculated number to the new unit.
      if (row.totalAuto && unit.value.trim() !== rxDoseAmount(row.inputs.dose.value)?.unit) {
        total.value = "";
        row.totalAuto = false;
        row.parts.auto.textContent = "";
      }
    });
    marks();
    return row;
  }

  // ---- One rp: its drug rows, its usage row and its detail row.
  function rpBody(lines, pending = false) {
    const rp = el("tbody", null, pending ? "rx-new-rp" : "rx-rp");
    const first = lines[0] || {};
    const input = (name, value, attrs = {}) => rxControl(name, value, name, attrs);
    const usage = rxEnter(input("usage", first.usage, {role: "combobox", "aria-autocomplete": "list", "aria-expanded": "false"}));
    const choices = el("div", null, "rx-usage-choices", {id: `rx-usage-${++serial}`, role: "listbox", "aria-label": "用法の候補"});
    usage.setAttribute("aria-controls", choices.id);
    const days = rxEnter(input("days", first.line_kind === "prn" ? null : first.days, {type: "number", inputMode: "numeric"}));
    const times = rxEnter(input("times", first.times ?? (first.line_kind === "prn" ? first.days : null), {type: "number", inputMode: "numeric"}));
    const daysBox = el("span", null, "rx-cell rx-days", days, el("span", "日分", "rx-unit"));
    const timesBox = el("span", null, "rx-cell rx-times", times, el("span", "回分", "rx-unit"));
    const kindSelect = rxEnter(rxSelect("line_kind", RX_KIND_CHOICES, first.line_kind));
    const kindText = el("span", "", "rx-kind");
    const kindChange = el("button", "変える", "text-button rx-kind-change", {type: "button"});
    const periodText = el("span", "", "rx-period-text");
    const usageNote = el("p", "", "rx-unread hc-quiet", {role: "status"});
    const periodNote = el("p", "", "rx-period-note hc-quiet", {role: "status"});
    rp.periodWarning = el("p", "", "rx-period-note hc-caution", {role: "status"});
    const op = rxMenuButton("剤の操作");
    const usageRow = el("tr", null, "rx-usage",
      el("th", "用法", "rx-c-no", {scope: "row"}),
      el("td", null, "rx-c-usagefield", {colSpan: 3}, el("div", null, "rx-usage-box", usage, choices), usageNote, rp.periodWarning),
      el("td", null, "rx-c-total", daysBox, timesBox),
      el("td", null, "rx-c-prep"),
      el("td", null, "rx-c-kind", kindText, kindChange, kindSelect),
      el("td", null, "rx-c-period", periodText),
      el("td", null, "rx-c-op", op));
    const timings = Object.entries(RX_TIMINGS).map(([key, label]) =>
      el("label", null, "rx-timing", el("input", null, "", {type: "checkbox", name: "timing-" + key, checked: (first.timings || []).includes(key)}),
        el("span", label)));
    const perDay = input("per_day", first.per_day, {type: "number", inputMode: "numeric"});
    const interval = input("interval_days", first.interval_days, {type: "number", inputMode: "numeric"});
    const started = input("started_on", first.started_on, {type: "date"});
    const ended = input("ended_on", first.ended_on, {type: "date"});
    const route = rxSelect("route", {"": "選ぶ", ...RX_ROUTES}, first.route);
    const administration = input("administration", first.administration);
    const usageRead = el("input", null, "", {type: "hidden", name: "usage_read", value: first.usage_read || ""});
    // Each saved line keeps how its breakdown was read until the usage of its rp is read or typed again.
    let readChanged = false;
    const setRead = value => {usageRead.value = value; readChanged = true;};
    const routeBox = el("fieldset", null, "rx-detail-group rx-route", el("legend", "注射"),
      rxLabeled("投与経路", route), rxLabeled("投与方法", administration));
    const drugs = el("div", null, "rx-detail-drugs");
    const detail = el("tr", null, "rx-detail", el("td", null, "", {colSpan: 9},
      el("div", null, "rx-detail-body",
        el("fieldset", null, "rx-detail-group rx-timings", el("legend", "用法の内訳"), ...timings,
          rxLabeled("1日の回数", perDay), rxLabeled("間隔（日）", interval)),
        el("fieldset", null, "rx-detail-group", el("legend", "服用期間"), rxLabeled("開始日", started), rxLabeled("終了日", ended), periodNote),
        routeBox, drugs, usageRead)));
    detail.hidden = true;
    detail.revealField = () => {detail.hidden = false;};
    usageRow.hidden = pending;
    rp.append(usageRow, detail);
    rp.usageRow = usageRow;
    rp.detail = detail;
    rp.kind = first.line_kind || "";
    rp.kindSource = first.kind_source || "";
    rp.usageKind = rp.kindSource === "usage" ? rp.kind : "";
    let chosenKind = "";
    kindSelect.hidden = pending || !(rp.kindSource === "manual" || (first.usage && !rp.kind));
    rp.inputs = {usage, days, times, line_kind: kindSelect, per_day: perDay, interval_days: interval, started_on: started,
      ended_on: ended, route, administration, usage_read: usageRead};

    rp.relabel = () => {
      const name = `剤${rp.number}`;
      const labels = {usage: "用法", days: "日数", times: "回数", line_kind: "区分", per_day: "1日の回数", interval_days: "間隔（日）",
        started_on: "開始日", ended_on: "終了日", route: "投与経路", administration: "投与方法"};
      for (const [key, text] of Object.entries(labels)) rp.inputs[key].setAttribute("aria-label", `${name} ${text}`);
      op.setAttribute("aria-label", `${name}の操作`);
      kindChange.setAttribute("aria-label", `${name}の区分を変える`);
      rowsOf(rp).forEach((row, index) => row.relabel(name, index + 1));
      drugs.replaceChildren(...rowsOf(rp).map(row => el("div", null, "rx-more", row.moreLabel,
        rxLabeled("1日の量", row.more.daily_quantity), rxLabeled("単位", row.more.quantity_unit), rxLabeled("コメント（200字まで）", row.more.comment))));
    };
    op.onclick = () => openRpMenu(rp, usage);

    // ---- The kind: from the master, else from the usage, else a person (design 3.8). A hand choice is kept.
    const applyKind = () => {
      const kind = rp.kind;
      kindSelect.value = kind;
      kindText.replaceChildren(el("b", kind ? RX_LINE_KINDS[kind] || kind : "未定"));
      if (rp.kindSource) kindText.append(chip(RX_KIND_SOURCES[rp.kindSource] || "", rp.kindSource === "manual" ? "warn" : "muted"));
      kindChange.hidden = !kindSelect.hidden || pending;
      const total = RX_TOTAL_KINDS.includes(kind);
      for (const row of rowsOf(rp)) row.parts.totalBox.hidden = !total;
      daysBox.hidden = days.hidden = kind === "prn";
      timesBox.hidden = times.hidden = kind !== "prn";
      routeBox.hidden = kind !== "injection";
      rp.autoTotal?.();
    };
    rp.setKind = (kind, source) => {
      const same = kind === rp.kind;
      rp.kind = kind; rp.kindSource = kind ? source : "";
      applyKind();
      rp.refreshPeriod(same);
    };
    const matchesMaster = row => row.line.kind_source === "master" &&
      row.line.drug_name === row.inputs.drug_name.value.trim() && (row.line.drug_code || "") === row.dataset.code &&
      (row.line.code_system || "") === row.dataset.system;
    // A split or removal changes the rp, but not the saved form of each remaining drug.
    const sameMaster = (rows, kind = rp.kind) => kind && rows.length && rows.every(row =>
      matchesMaster(row) && row.line.line_kind === kind && (row.line.usage || "").trim() === usage.value.trim() &&
      (rp.kindSource === "master" || (kind === first.line_kind && row.readFrom === rp)));
    rp.decide = () => {
      if (rp.kindSource === "manual") return;
      const rows = named(rp);
      const drugsNow = rows.map(row => ({code: row.dataset.code, form: row.dataset.form}));
      const previous = rp.kindSource === "master" ? rp.kind : first.line_kind;
      const saved = !chosenKind && sameMaster(rows, previous) && previous;
      const decided = rxDecideKind(drugsNow, saved === "prn" ? "prn" : rp.usageKind);
      // Saved lines may lack a form code. Their recorded kind only describes those same drugs.
      const known = drugsNow.length > 0 && drugsNow.every(drug => drug.code && drug.form);
      const lostMaster = rp.kindSource === "master" && (!rows.length || !rows.every(matchesMaster));
      if (!known && saved) {
        if (rp.kind !== saved || rp.kindSource !== "master") rp.setKind(saved, "master");
        return;
      }
      if (decided.kind || known || lostMaster || rp.kindSource === "usage") rp.setKind(decided.kind, decided.source);
      if (!rp.kind && (rp.read || known || lostMaster)) {kindSelect.hidden = false; applyKind();}
    };
    const chooseKind = () => {
      rp.setKind(kindSelect.value, "manual");
      kindSelect.hidden = false;
      applyKind();
    };
    kindSelect.addEventListener("change", chooseKind);
    kindSelect.addEventListener("input", chooseKind);
    kindChange.onclick = () => {kindSelect.hidden = false; applyKind(); kindSelect.focus();};

    // ---- The period: the end follows the start and the days unless it was typed (the server keeps the same rule).
    let derived = false, periodRequest;
    rp.cancelPeriod = () => {
      periodRequest?.cancel();
      periodRequest = null;
      rp.periodRead = null;
    };
    rp.refreshPeriod = (onlyDerived = false) => {
      const eligible = !["prn", "topical", "injection"].includes(rp.kind) && started.value && days.value && days.validity?.valid !== false;
      if (eligible && !ended.value && !ended.validity?.badInput && periodRequest &&
          periodRequest.asked.started_on === started.value && periodRequest.asked.days === days.value) return;
      rp.cancelPeriod();
      const show = () => {periodText.textContent = rxPeriodText(started.value, ended.value);};
      if (ended.validity?.badInput || (onlyDerived && ended.value && !derived)) {show(); return;}
      if (derived) ended.value = "";
      derived = false;
      periodNote.textContent = "";
      rp.periodWarning.textContent = "";
      show();
      if (ended.value) {rp.periodWarning.textContent = "終了日はそのままです。変更後の服用期間を確認してください。"; return;}
      if (!eligible) return;
      const asked = {started_on: started.value, days: days.value};
      const read = readPeriod(asked);
      periodRequest = read;
      rp.periodRead = (async () => {
        try {
          const data = await read.result;
          if (!rp.isConnected || periodRequest !== read || ended.value ||
              started.value !== asked.started_on || days.value !== asked.days) return;
          if (!data.ended_on) throw new Error();
          ended.value = data.ended_on;
          derived = true;
          periodNote.textContent = "開始日を1日目として終了日を入れました。";
          show();
          await periodFilled(ended);
        } catch {
          if (periodRequest === read && rp.isConnected) rp.periodWarning.textContent = "終了日を計算できませんでした。開始日と日数を確かめるか、詳細で終了日を入力してください。";
        } finally {
          if (periodRequest === read) periodRequest = null;
        }
      })();
    };
    // Only a typed end stops following.
    ended.addEventListener("input", event => {
      if (event?.rxFilled) return;
      rp.cancelPeriod();
      derived = false; periodNote.textContent = ""; rp.periodWarning.textContent = "";
      periodText.textContent = rxPeriodText(started.value, ended.value);
    });
    for (const control of [started, days]) control.addEventListener("input", () => rp.refreshPeriod());
    // Keep automatic dates and manual breakdown choices across row operations and saves.
    rp.carry = () => ({startFromBand: rp.startFromBand, endDerived: derived, warning: rp.periodWarning.textContent,
      chosenKind, manualNames: new Set([...manual].map(input => input.name))});
    rp.adopt = state => {
      // Some PRN presets have no explicit kind in their text. A split keeps the same selected usage.
      chosenKind = state.chosenKind;
      if (chosenKind) rp.usageKind = chosenKind;
      rp.startFromBand = state.startFromBand;
      derived = Boolean(state.endDerived && ended.value);
      rp.periodWarning.textContent = state.warning;
      // An empty number or an unchecked timing may have been cleared intentionally.
      for (const input of [...breakdown, ...timingBoxes]) {
        if (!state.manualNames.has(input.name)) continue;
        automatic.delete(input);
        manual.add(input);
      }
    };
    // A start typed here is the rp's own: the band changes only a start it filled (the band sets the value without an event).
    started.addEventListener("input", () => {rp.startFromBand = false;});

    // ---- The breakdown of the usage: read from the text or filled from a candidate; a hand-typed value stays.
    const breakdown = [perDay, interval];
    const timingBoxes = timings.map(label => label.querySelector("input"));
    rp.hasInstructions = () => [usage, days, times, perDay, interval, route, administration]
      .some(input => input.value.trim() || input.validity?.badInput) || timingBoxes.some(box => box.checked) ||
      (started.value && !rp.startFromBand) || (ended.value && !derived);
    const automatic = new Set(), manual = new Set();
    // A read is of the first dose and the usage together; the daily amount it filled is dropped when either changes.
    const readKey = text => `${named(rp)[0]?.inputs.dose.value.trim() ?? String(first.dose ?? "").trim()}\n${text}`;
    let lastRead = `${String(first.dose ?? "").trim()}\n${usage.value.trim()}`, readTurn = 0;
    const clearReview = () => {
      if (!rp.usageCheck) return;
      options.unmark?.(rp.usageCheck);
      rp.usageCheck.closest(".rx-usage-review").remove();
      rp.usageCheck = null;
    };
    const lostReading = () => {
      if (!rp.kind && (first.kind_source === "usage" || times.value || route.value || administration.value ||
          named(rp).some(row => row.inputs.total_quantity.value))) return true;
      if (first.usage_read !== "rule") return false;
      return Boolean((first.per_day && !perDay.value && !manual.has(perDay)) ||
        (first.interval_days && !interval.value && !manual.has(interval)) ||
        (first.timings?.length && !timingBoxes.some(box => box.checked || manual.has(box))) ||
        named(rp).some(row => row.line.daily_quantity && !row.dailyManual && !row.more.daily_quantity.value));
    };
    const requireReview = reason => {
      detail.revealField();
      usageNote.textContent = reason;
      const check = el("input", null, "", {type: "checkbox", name: "confirm_usage"});
      rp.usageCheck = check;
      check.onchange = () => {if (check.checked) setRead("manual");};
      const retry = el("button", "用法を読み直す", "text-button", {type: "button", onclick: () => {
        lastRead = null;
        syncRead();
      }});
      retry.hidden = !usage.value.trim();
      usageNote.after(el("div", null, "rx-usage-review", retry,
        el("label", null, "hc-check", check, el("span", "区分、回数、用量と用法を確認しました。未入力の項目は空欄で保存します。"))));
    };
    const dropDaily = row => {
      if (!row.autoDaily || row.dailyManual) return;
      row.autoDaily = false;
      row.more.daily_quantity.value = "";
      row.more.quantity_unit.value = "";
    };
    const dailyCountChanged = row => row.dailyCount != null && row.dailyCount !== rxNumber(perDay.value);
    perDay.addEventListener("input", () => {
      for (const row of rowsOf(rp)) {
        if (row.dailyCount == null) continue;
        if (rp.usageCheck) rp.usageCheck.checked = false;
        if (dailyCountChanged(row)) dropDaily(row);
        else if (!row.more.daily_quantity.value || rp.usageCheck) lastRead = null;
      }
    });
    for (const control of [...breakdown, ...timingBoxes]) {
      if (timingBoxes.includes(control) ? control.checked : control.value) {
        if (first.usage_read === "rule") automatic.add(control); else manual.add(control);
      }
      control.addEventListener("input", () => {
        for (const other of timingBoxes.includes(control) ? timingBoxes : [control]) {automatic.delete(other); manual.add(other);}
        setRead("manual");
      });
      control.addEventListener("change", () => {
        if (!timingBoxes.includes(control)) return;
        for (const other of timingBoxes) {automatic.delete(other); manual.add(other);}
        setRead("manual");
      });
    }
    const fill = values => {
      for (const control of breakdown) {
        const value = values[control.name];
        if (!manual.has(control) && !control.value && value != null && value !== "") {control.value = String(value); automatic.add(control);}
      }
      // Timings are one field. A dose reread can fill a blank, but only a new usage clears the selected set.
      if (!timingBoxes.some(box => box.checked || manual.has(box))) {
        for (const box of timingBoxes) {
          if ((values.timings || []).includes(box.name.slice(7))) {box.checked = true; automatic.add(box);}
        }
      }
      // Spare rows are omitted by collect and do not make a second drug.
      const drugs = named(rp);
      const single = drugs.length === 1 ? drugs[0] : null;
      if (single && !single.dailyManual && values.daily_quantity != null && !single.more.daily_quantity.value && !single.more.quantity_unit.value) {
        single.dailyCount = values.per_day ?? null;
        if (!dailyCountChanged(single)) {
          single.more.daily_quantity.value = String(values.daily_quantity);
          single.more.quantity_unit.value = values.quantity_unit || "";
          single.autoDaily = true;
        }
      }
      setRead(manual.size ? "manual" : (automatic.size || rowsOf(rp).some(row => row.autoDaily)) ? "rule" : "");
      // Changing the dose does not deselect a usage candidate whose text alone cannot express its kind.
      rp.usageKind = chosenKind || values.line_kind || "";
      rp.read = true;
      rp.decide();
      if (!rp.kind) {kindSelect.hidden = false; applyKind();}
    };
    // The persisted manual flag covers both the drug amount and the shared breakdown.
    // Keep edits, but never silently pair a changed usage with a different saved schedule.
    const checkBreakdown = (values, missing) => {
      if (first.usage_read === "manual" && manual.size && usage.value.trim() !== (first.usage || "").trim()) {
        const timingsChanged = timingBoxes.some(box => manual.has(box)) && timingBoxes.some(box =>
          box.checked !== Boolean(values?.timings?.includes(box.name.slice(7))));
        const countChanged = breakdown.some(input => manual.has(input) &&
          rxNumber(input.value) !== (values?.[input.name] ?? null));
        if (timingsChanged || countChanged) {
          requireReview("用法の変更前の内訳を残しています。服用時点、回数、間隔を確認してください。");
          return;
        }
      }
      if (lostReading()) requireReview(missing);
    };
    const invalidate = () => {
      readTurn++;
      lastRead = null;
      chosenKind = "";
      clearReview();
      for (const row of rowsOf(rp)) {
        dropDaily(row);
        if (!row.dailyManual) row.dailyCount = null;
      }
      for (const control of automatic) {
        if (timingBoxes.includes(control)) control.checked = false; else control.value = "";
      }
      automatic.clear();
      setRead(manual.size ? "manual" : "");
      usageNote.textContent = manual.size ? "手入力の内訳を残しています。用法と照らし合わせてください。" : "";
    };
    const readUsage = async text => {
      const turn = ++readTurn, asked = readKey(text), drug = named(rp)[0];
      usageNote.textContent = "用法の内訳を確かめています…";
      try {
        // The dose and the usage to read go in the CSRF-protected body. (The candidates below are a GET whose q is only
        // the search word typed in the field, as the drug search sends its q.)
        const dose = named(rp)[0]?.inputs.dose.value.trim() || "";
        const {ok, data} = await csrfPost("api/hc/pharmacy/usage.preview", {dose, usage: text}, hc.csrf);
        // An answer for another first drug, dose or usage is not laid over this one.
        if (!rp.isConnected || turn !== readTurn || named(rp)[0] !== drug || readKey(usage.value.trim()) !== asked) return;
        if (!ok || !Array.isArray(data?.read?.timings)) throw new Error();
        // A dose-only edit must not turn the ceiling of a chosen PRN usage into a fixed daily schedule.
        const prior = (first.kind_source === "usage" && text === first.usage?.trim()) || sameMaster(named(rp)) ? first.line_kind : "";
        const prn = (rp.kindSource === "manual" ? rp.kind : chosenKind || prior) === "prn";
        const reading = prn && data.read.line_kind !== "prn" ?
          {...data.read, line_kind: "prn", per_day: null, daily_quantity: null, quantity_unit: ""} : data.read;
        fill(reading);
        const notes = [];
        if (automatic.size) notes.push("読み取った内訳を確かめてください。");
        if (manual.size) notes.push("手入力の内訳を残しています。");
        if (data.read.unread?.length) notes.push(`読めなかった部分　${data.read.unread.join("、")}`);
        usageNote.textContent = notes.join(" ");
        checkBreakdown(reading, "前に読み取った内訳を引き継げません。必要な項目を入力してください。");
        rp.refreshPeriod(true);
        options.changed?.();
      } catch {
        if (!rp.isConnected || turn !== readTurn) return;
        // The kind the usage before gave is not this usage's: it leaves, as with a usage that reads as nothing.
        rp.usageKind = chosenKind;
        rp.decide();
        const reason = "用法を読み取れませんでした。内訳を確かめて入れてください。";
        checkBreakdown(null, reason);
        if (!rp.usageCheck) {lastRead = null; usageNote.textContent = reason;}
        options.changed?.();
      }
    };
    const syncRead = () => {
      const text = usage.value.trim();
      if (readKey(text) === lastRead) return;
      clearReview();
      lastRead = readKey(text);
      if (!text) {
        rp.usageKind = "";
        rp.decide();
        checkBreakdown(null, "用法が空欄です。必要な項目を入力してください。");
        options.changed?.();
        return;
      }
      rp.usageRead = readUsage(text);
    };
    rp.syncRead = syncRead;
    rp.settleReads = async () => {
      syncRead();
      await rp.usageRead;
      await rp.periodRead;
      if (rp.usageCheck) return;
      const drugs = named(rp);
      if (drugs.some(dailyCountChanged)) {
        requireReview("回数が変わりました。1日量と単位を確認してください。");
      } else if (drugs.some(row => row.line.daily_quantity && !row.dailyManual && !row.more.daily_quantity.value)) {
        requireReview("保存済みの1日量を引き継げません。各薬剤の1日量と単位を確認してください。");
      }
    };

    // ---- Usage candidates: by number, kana or text, the patient's previous first (design 3.7).
    let candidateTimer = null, candidateTurn = 0, searching = false, active = -1, composing = false, items = [];
    const closeChoices = () => {
      candidateTurn++;
      searching = false;
      if (candidateTimer) clearTimeout(candidateTimer);
      candidateTimer = null;
      active = -1; items = [];
      choices.replaceChildren();
      usage.setAttribute("aria-expanded", "false");
      usage.removeAttribute("aria-activedescendant");
    };
    const choose = item => {
      closeChoices();
      // What the usage before filled leaves first, so the chosen one fills its own breakdown; typed values stay.
      invalidate();
      usage.value = item.text;
      chosenKind = item.line_kind || "";
      lastRead = readKey(item.text);
      readTurn++;
      fill({line_kind: item.line_kind, timings: item.timings, per_day: item.per_day, interval_days: item.interval_days});
      // A previous prescription may share the text of a preset whose breakdown has since changed.
      const previous = item.source === "previous";
      const source = previous ? "前回の用法" : `用法の候補 ${item.number}`;
      usageNote.textContent = `${source}を使いました。${manual.size ? "手入力の内訳を残しています。" : ""}内訳を確かめてください。`;
      if (previous) detail.revealField();
      checkBreakdown(item, "候補にない内訳があります。必要な項目を入力してください。");
      rp.refreshPeriod(true);
      rxNotify(usage, {byStaff: true});
    };
    const candidates = async query => {
      // An immediate lookup (arrow or Enter) replaces the one queued by typing, including its highlight.
      closeChoices();
      searching = true;
      const turn = candidateTurn;
      const coded = named(rp).find(row => row.dataset.code);
      // Saving skips empty rps. This one may still be waiting for its first drug.
      const position = rps().filter(body => body === rp || named(body).length).indexOf(rp) + 1;
      const params = {q: query, patient_id: options.patientId, rp_index: position, exclude_id: options.excludeId?.()};
      if (coded) Object.assign(params, {code_system: coded.dataset.system, drug_code: coded.dataset.code});
      try {
        const data = await api("hc/pharmacy/usage-candidates", params);
        if (turn !== candidateTurn || !rp.isConnected) return false;
        items = data.items || [];
        choices.replaceChildren(...items.map((item, index) => {
          const source = {previous: "前回", frequent: "よく使う"}[item.source];
          const option = el("div", null, "rx-usage-choice", {role: "option", id: `${choices.id}-${index}`, "aria-selected": "false"},
            source ? el("span", source, "chip chip-info") : null,
            item.number && item.source !== "previous" ? el("span", String(item.number), "rx-usage-number") : null,
            el("span", item.text, "rx-usage-text"));
          option.onmousedown = event => event.preventDefault();
          option.onclick = () => {if (turn === candidateTurn && rp.isConnected) choose(item);};
          return option;
        }));
        usage.setAttribute("aria-expanded", String(items.length > 0));
        return true;
      } catch {
        if (turn !== candidateTurn) return false;
        usageNote.textContent = "用法の候補を読み込めませんでした。用法は文字のまま入れられます。";
        return true;
      } finally {if (turn === candidateTurn) searching = false;}
    };
    const typed = () => {
      if (candidateTimer) clearTimeout(candidateTimer);
      const query = usage.value.trim();
      candidateTimer = setTimeout(() => {candidateTimer = null; if (rp.isConnected && usage.value.trim() === query) candidates(query);}, 150);
    };
    usage.addEventListener("compositionstart", () => {composing = true; closeChoices();});
    usage.addEventListener("compositionend", () => {composing = false; typed();});
    usage.addEventListener("input", event => {
      // A chosen candidate already set its breakdown; only typing makes the breakdown stale.
      if (event?.rxFilled) return;
      invalidate();
      // The list shown was for the word before: closed, so Enter never takes one of its candidates.
      closeChoices();
      if (!composing && !event?.isComposing) typed();
    });
    usage.addEventListener("blur", () => {closeChoices(); syncRead();});
    usage.addEventListener("keydown", event => {
      if (composing || event.isComposing || event.keyCode === 229) return;
      const shown = choices.children;
      const mark = next => {
        if (active >= 0) shown[active].setAttribute("aria-selected", "false");
        active = next;
        shown[active].setAttribute("aria-selected", "true");
        usage.setAttribute("aria-activedescendant", shown[active].id);
        shown[active].scrollIntoView?.({block: "nearest"});
      };
      const plain = event.key === "Enter" && !event.altKey && !event.ctrlKey && !event.metaKey;
      const text = usage.value.trim().normalize("NFKC");
      // CSV import and candidate lookup treat zero-padded decimal numbers as the same preset.
      const number = /^\d+$/.test(text) ? Number(text) : null;
      const byNumber = list => number >= 1 && number <= RX_PRESET_MAX_NUMBER ? list.find(entry => entry.number === number) : null;
      if ((event.key === "ArrowDown" || event.key === "ArrowUp") && !event.altKey) {
        event.preventDefault();
        if (!shown.length) {candidates(usage.value.trim()); return;}
        const down = event.key === "ArrowDown";
        mark(active < 0 ? (down ? 0 : shown.length - 1) : (active + (down ? 1 : -1) + shown.length) % shown.length);
      } else if (event.key === "Escape" && (shown.length || candidateTimer || searching)) {
        event.preventDefault(); event.stopPropagation(); closeChoices();
      } else if (plain && shown.length) {
        // A number typed alone takes the candidate of that number; the arrows take the marked one. Enter goes on.
        const item = active >= 0 ? items[active] : byNumber(items);
        if (item) choose(item); else closeChoices();
      } else if (plain && number !== null) {
        // A number and Enter before the list came: wait for it, take that number if it is there, then go on.
        event.preventDefault(); event.stopPropagation();
        const typedNow = usage.value;
        // Only the latest answer takes the number: an older one (Enter pressed twice) leaves the list to the newer.
        candidates(usage.value.trim()).then(latest => {
          if (!latest || !rp.isConnected || usage.value !== typedNow) return;
          const item = byNumber(items);
          if (item) choose(item); else closeChoices();
          // The staff may have gone on meanwhile: the focus moves only from the usage field.
          if (document.activeElement === usage) options.advance?.(usage);
        });
      } else if (event.key === "Tab") closeChoices();
    });

    // ---- A prn rp: the total follows the count and the dose until it is typed.
    // A saved rp opens with its totals as stored: the total follows only once the count is typed here.
    let totalFollows = !lines.length;
    // A total this screen filled is the count times the dose of the rp its row is in now, wherever the row came from
    // (moved or joined): an as-needed rp counts it again, any other kind drops it. A typed or saved total stays.
    rp.autoTotal = () => {
      for (const row of rowsOf(rp)) {
        const total = row.inputs.total_quantity, unit = row.inputs.total_unit;
        if (!row.totalAuto && (rp.kind !== "prn" || !totalFollows || total.value || total.validity?.badInput)) {
          row.parts.auto.textContent = "";
          continue;
        }
        const dose = rxDoseAmount(row.inputs.dose.value), count = Number(times.value);
        if (rp.kind !== "prn" || !dose || !Number.isInteger(count) || count < 1 || count > 999 ||
            (row.unitEntered && unit.value.trim() !== dose.unit)) {
          if (row.totalAuto) {
            total.value = "";
            if (!row.unitEntered) unit.value = "";
            row.totalAuto = false;
          }
          row.parts.auto.textContent = "";
          continue;
        }
        // The server takes a total within 1e-6 of the count times the dose; 1e-7 only trims the float noise.
        total.value = String(Math.round(dose.amount * count * 1e7) / 1e7);
        if (!row.unitEntered) unit.value = dose.unit;
        row.totalAuto = true;
        row.parts.auto.textContent = "回数×1回量";
      }
    };
    times.addEventListener("input", () => {totalFollows = true; rp.autoTotal();});
    rp.doseChanged = row => {
      totalFollows = true;
      rp.autoTotal();
      dropDaily(row);
      if (!row.dailyManual) row.dailyCount = null;
      if (row === named(rp)[0]) dropRead();
    };
    // A read answers for the first drug and its dose: a change of either drops what it filled and any read on its way.
    const dropRead = () => {readTurn++; clearReview(); lastRead = null;};
    // A drug carries its own quantity into an identical schedule. A different usage invalidates that amount.
    rp.dailyBasis = () => JSON.stringify([usage.value.trim(), rp.kind, perDay.value, interval.value,
      timingBoxes.map(box => box.checked)]);
    rp.checkDaily = (row, basis) => {
      if (rp.dailyBasis() === basis || !row.autoDaily || row.dailyManual) return;
      dropDaily(row);
      lastRead = null;
    };
    let firstDrug = null;
    // The drugs of the rp changed (one taken out, moved, split off or restored): the kind and the read follow them.
    rp.drugsChanged = () => {
      if (named(rp)[0] !== firstDrug) {firstDrug = named(rp)[0] || null; dropRead();}
      rp.decide();
    };

    rp.values = () => {
      const value = control => String(control.value ?? "").trim();
      const kind = rp.kind;
      return {usage: value(usage), line_kind: kind, kind_source: kind ? rp.kindSource : "",
        timings: timingBoxes.filter(box => box.checked).map(box => box.name.slice(7)),
        per_day: rxNumber(perDay.value), interval_days: rxNumber(interval.value),
        days: kind === "prn" ? null : rxNumber(days.value), times: kind === "prn" ? rxNumber(times.value) : null,
        started_on: value(started) || null, ended_on: value(ended) || null,
        route: kind === "injection" ? route.value : "", administration: kind === "injection" ? value(administration) : "",
        usage_read: usageRead.value};
    };
    rp.readOf = row => row.dailyManual ? "manual" :
      readChanged || row.readFrom !== rp ? usageRead.value : row.line.usage_read ?? usageRead.value;
    rp.promote = () => {
      rp.className = "rx-rp";
      pending = false;
      usageRow.hidden = false;
      kindSelect.hidden = true;
      applyKind();
    };
    rp.applyKind = applyKind;
    for (const line of lines.length ? lines : [{}]) {
      const row = drugRow(line);
      if (lines.length) row.readFrom = rp;
      rp.insertBefore(row, usageRow);
    }
    firstDrug = named(rp)[0] || null;
    applyKind();
    periodText.textContent = rxPeriodText(started.value, ended.value);
    return rp;
  }
  grid.rpBody = rpBody;

  // ---- Building, adding and removing.
  grid.load = (lines, groups = [], mixes = [], rpNumbers = null) => {
    dropUndo();
    for (const rp of rps()) removeRp(rp);
    const numbers = rpNumbers?.length === lines.length ? rpNumbers : rxRpNumbers(lines);
    const byRp = new Map();
    lines.forEach((line, index) => {
      const number = numbers[index];
      if (!byRp.has(number)) byRp.set(number, []);
      byRp.get(number).push(line);
    });
    const bodies = [...byRp.values()].map(group => rpBody(group));
    for (const body of bodies) fresh.before(body);
    if (!bodies.length) fresh.before(rpBody([]));
    const rows = allRows(), keys = rows.map(row => row.dataset.key);
    if (lines.length) for (const row of rows) row.recordedDrug = true;
    prep.groups = (groups || []).map(group => ({...group, keys: (group.positions || []).map(position => keys[position - 1]).filter(Boolean)}));
    prep.mixes = (mixes || []).map(mix => ({...mix, members: rows.filter(row => row.line.mix_no === mix.mix_no).map(mixMember)}));
    notify();
  };
  grid.reset = () => {
    dropUndo();
    for (const rp of rps()) removeRp(rp);
    fresh.before(rpBody([]));
    prep.groups = []; prep.mixes = [];
    notify();
  };
  // The empty row at the end is an rp waiting for its first drug name.
  function newPending() {
    fresh = rpBody([], true);
    table.append(fresh);
  }
  // Typing a name into it starts a new rp there.
  grid.promote = () => {
    const rp = fresh;
    rp.promote();
    newPending();
    notify();
    return rp;
  };
  grid.pendingRow = () => fresh.querySelector(".rx-drug");
  grid.insertRow = (rp, after = null, before = null, line = {}) => {
    if (grid.full()) {options.message?.(`薬剤は${RX_MAX_LINES}行までです。`); return null;}
    const row = drugRow(line);
    if (before) rp.insertBefore(row, before);
    else if (after) after.after(row);
    else rp.insertBefore(row, rp.usageRow);
    rp.applyKind();
    edited();
    return row;
  };
  grid.removeRow = (row, {undo = true} = {}) => {
    const rp = grid.rpOf(row);
    if (!rp) return;
    row.closeDrugPicker?.();
    options.unmark?.(row.inputs.drug_name);
    const index = rowsOf(rp).indexOf(row);
    const rpIndex = rps().indexOf(rp);
    // Keep saved amounts when undoing an unchanged row. A transient calculation is read again.
    const basis = row.line.daily_quantity ? rp.dailyBasis() : null;
    row.remove();
    let rpRemoved = false, placeholder = null;
    if (!rowsOf(rp).length) {
      if (rps().length > 1) {removeRp(rp); rpRemoved = true;} else rp.insertBefore(placeholder = drugRow({}), rp.usageRow);
    }
    if (undo) {
      lastRemoved = {row, rp, index, rpIndex, placeholder, basis};
      const name = row.inputs.drug_name.value.trim() || "空欄の薬剤";
      const restore = el("button", "元に戻す", "text-button rx-undo", {type: "button"});
      restore.onclick = () => grid.undo();
      undoBar.replaceChildren(el("span", `${name}を外しました。`), restore);
      undoBar.hidden = false;
    }
    if (!rpRemoved) rp.drugsChanged();
    edited();
    return rpRemoved ? null : rp;
  };
  grid.undo = () => {
    const removed = lastRemoved;
    if (!removed) return;
    if (grid.full()) {undoBar.firstChild.textContent = `上限の${RX_MAX_LINES}行です。戻すには空きが必要です。`; return;}
    lastRemoved = null;
    undoBar.hidden = true;
    undoBar.replaceChildren();
    const rp = removed.rp;
    if (!rp.isConnected) (rps()[removed.rpIndex] || fresh).before(rp);
    if (removed.placeholder?.isConnected && spare(removed.placeholder)) removed.placeholder.remove();
    rp.checkDaily(removed.row, removed.basis);
    rp.insertBefore(removed.row, rowsOf(rp)[removed.index] || rp.usageRow);
    rp.applyKind();
    rp.drugsChanged();
    rp.refreshPeriod?.(true);
    edited();
    removed.row.inputs.drug_name.focus();
    rxNotify(removed.row.inputs.drug_name);
  };
  // An rp has one kind and one injection instruction. Check before detaching any row:
  // otherwise moving it back cannot recover the shared instruction of a removed rp.
  function canCombine(from, target, rows) {
    // Removing the last row also removes its shared controls. A partial number or date has no value to copy.
    if (rows.length === rowsOf(from).length) {
      const incomplete = Object.values(from.inputs).find(input => !input.hidden && input.validity?.badInput);
      if (incomplete) {
        if (from.detail.contains(incomplete)) from.detail.revealField();
        options.message?.(`${incomplete.getAttribute("aria-label")}を最後まで入力してから薬剤を移してください。`);
        return false;
      }
    }
    if (!target || !rows.some(row => row.inputs.drug_name.value.trim())) return true;
    const injection = from.kind === "injection" || target.kind === "injection";
    if (injection && ["route", "administration"].some(key =>
        from.inputs[key].value.trim() !== target.inputs[key].value.trim())) {
      options.message?.("投与経路や投与方法が異なるため、薬剤を移していません。注射の指示を確認してください。");
      return false;
    }
    const recorded = rows.some(row => row.recordedDrug) || named(target).some(row => row.recordedDrug);
    const hasTotal = rows.some(row => row.inputs.total_quantity.value || row.inputs.total_unit.value);
    if (from.kind !== target.kind && ((recorded && from.kind && target.kind) || hasTotal || from.inputs.times.value)) {
      options.message?.("区分が異なるため、薬剤を移していません。両方の剤の区分を確認してください。");
      return false;
    }
    return true;
  }
  // Join an rp onto the one before it: the earlier rp's usage and period win.
  grid.joinPrevious = rp => {
    const list = rps(), at = list.indexOf(rp);
    if (at < 1) return false;
    const target = list[at - 1], rows = rowsOf(rp);
    if (!canCombine(rp, target, rows)) return false;
    const basis = rp.dailyBasis();
    for (const row of rows) {target.checkDaily(row, basis); target.insertBefore(row, target.usageRow);}
    removeRp(rp);
    target.applyKind();
    target.drugsChanged();
    edited();
    return true;
  };
  // Rows from this one down become a new rp with the same usage.
  grid.split = row => {
    const rp = grid.rpOf(row), rows = rowsOf(rp), at = rows.indexOf(row);
    if (at < 1) return;
    const shared = rp.values();
    const next = rpBody([{...shared}]);
    rowsOf(next).forEach(blank => blank.remove());
    for (const moved of rows.slice(at)) next.insertBefore(moved, next.usageRow);
    next.adopt(rp.carry());
    rp.after(next);
    for (const body of [rp, next]) {body.applyKind(); body.drugsChanged(); body.refreshPeriod(true);}
    edited();
  };
  grid.moveRow = (row, target) => {
    const rp = grid.rpOf(row);
    if (!canCombine(rp, target, [row])) return;
    if (target) target.checkDaily(row, rp.dailyBasis());
    if (!target) {
      const next = rpBody([{...rp.values()}]);
      rowsOf(next).forEach(blank => blank.remove());
      next.insertBefore(row, next.usageRow);
      next.adopt(rp.carry());
      fresh.before(next);
      if (!next.inputs.ended_on.value) next.refreshPeriod(true);
      target = next;
    } else target.insertBefore(row, target.usageRow);
    if (!rowsOf(rp).length) removeRp(rp);
    else rp.drugsChanged();
    target.applyKind();
    target.drugsChanged();
    edited();
  };

  // ---- Saving: lines with their rp numbers, and the groups and mixes resolved to positions.
  grid.collect = ({changes, numbers} = grid.mixPlan()) => {
    const lines = [], keys = [];
    let number = 0;
    for (const rp of rps()) {
      const rows = named(rp);
      if (!rows.length) continue;
      number++;
      const shared = rp.values();
      for (const row of rows) {
        const own = rxDrugValues(row);
        const total = RX_TOTAL_KINDS.includes(shared.line_kind);
        const quantity = total ? rxNumber(row.inputs.total_quantity.value) : null;
        lines.push({...own, ...shared, usage_read: rp.readOf(row), rp_no: number,
          total_quantity: quantity, total_unit: total && quantity != null ? row.inputs.total_unit.value.trim() : ""});
        keys.push(row.dataset.key);
      }
    }
    const prep_groups = [];
    for (const group of prep.groups) {
      const positions = group.keys.map(key => keys.indexOf(key) + 1).filter(position => position > 0).sort((a, b) => a - b);
      if (!positions.length) continue;
      prep_groups.push({group_no: prep_groups.length + 1, kind: group.kind, label: group.label ?? "", timings: group.timings || [],
        note: group.note ?? "", positions});
    }
    // The preview and the save show the same proposed removal. Only the save asks the reader to approve it.
    const mixes = [];
    for (const mix of prep.mixes) {
      if (changes.has(mix.mix_no)) continue;
      const member = lines.find(line => line.mix_no === mix.mix_no);
      const mix_no = numbers.get(mix.mix_no);
      mixes.push({mix_no, rp_no: member.rp_no, ratio_text: mix.ratio_text ?? "", note: mix.note ?? ""});
    }
    for (const line of lines) applyMix(line, changes, numbers);
    return {lines, prep_groups, mixes};
  };
  function applyMix(line, changes, numbers) {
    if (changes.has(line.mix_no)) line.mixing = null;
    line.mix_no = numbers.get(line.mix_no) ?? null;
  }
  // A successful save can leave the workspace open. Reopen the approved rows here too, so every
  // usage check, quantity and preparation instruction starts from that save. Picker marks stay local.
  grid.saved = ({lines, prep_groups, mixes}) => {
    // Match collect's order, skipping empty rps. Never infer automatic dates or totals from saved values.
    const bodies = rps().filter(rp => named(rp).length);
    const states = bodies.map(rp => rp.carry());
    const rows = bodies.flatMap(named);
    const saved = lines.map((line, index) => {
      const {form, adopted, masterUnit} = rows[index].dataset;
      return {...line, form_code: form, adopted: adopted ? adopted === "1" : null, masterUnit};
    });
    grid.load(saved, prep_groups, mixes);
    allRows().forEach((row, index) => {
      row.totalAuto = rows[index].totalAuto;
      row.unitEntered = rows[index].unitEntered;
    });
    rps().forEach((rp, index) => {
      rp.adopt(states[index]);
      rp.autoTotal();
    });
  };

  // ---- Menus.
  grid.menu = null;
  function openRowMenu(row, back) {
    const rp = grid.rpOf(row);
    if (!rp || !grid.menu) return;
    const list = rps(), at = list.indexOf(rp), rows = rowsOf(rp), index = rows.indexOf(row);
    const items = [
      {label: "この行を選ぶ", hint: "Space", keys: [" "], run: () => {
        const on = row.dataset.selected !== "1";
        row.dataset.selected = on ? "1" : "";
        row.setAttribute("aria-selected", String(on));
        edited();
        back.focus();
      }},
      {label: "上に薬剤を挿入", hint: "Shift+O", keys: ["O"], disabled: grid.full(), run: () => grid.insertRow(rp, null, row)?.inputs.drug_name.focus()},
      {label: "下に薬剤を挿入", hint: "O", keys: ["o"], disabled: grid.full(), run: () => grid.insertRow(rp, row)?.inputs.drug_name.focus()},
      {label: "この薬剤を外す", hint: "Del", keys: ["Delete", "Del"], run: () => {
        const left = grid.removeRow(row);
        const next = left ? rowsOf(left)[Math.min(index, rowsOf(left).length - 1)] : rps()[Math.min(at, rps().length - 1)]?.querySelector(".rx-drug");
        (next?.inputs.drug_name || undoBar.querySelector("button"))?.focus();
      }},
      {label: "前の剤とまとめる", hint: "J", keys: ["j", "J"], disabled: at < 1, run: () => joinInto(rp, back)},
      {label: "ここから下を新しい剤に分ける", hint: "S", keys: ["s", "S"], disabled: index < 1, run: () => {grid.split(row); back.focus();}},
      {label: "別の剤へ移す", hint: "M", keys: ["m", "M"], run: () => openMoveMenu(row, back)},
      {label: "詳細を開く", hint: "D", keys: ["d", "D"], run: () => {rp.detail.hidden = false; row.more.daily_quantity.focus();}},
      ...RX_ROW_ACTIONS.map(action => ({label: action.label, hint: action.hint || action.key, keys: action.key ? [action.key] : [],
        run: () => action.run(row, grid)})),
    ];
    grid.menu.show(row.querySelector(".rx-c-op"), "rx-menu", `${rp.getAttribute("aria-label")}の薬剤の操作`, items, back, row.op);
  }
  function openMoveMenu(row, back) {
    const here = grid.rpOf(row);
    const items = rps().filter(rp => rp !== here).map((rp, index) => ({label: `${rp.getAttribute("aria-label")}へ`, hint: String(index + 1),
      keys: [String(index + 1)], run: () => {grid.moveRow(row, rp); back.focus();}}));
    items.push({label: "新しい剤へ", hint: "N", keys: ["n", "N"], run: () => {grid.moveRow(row, null); back.focus();}});
    grid.menu.show(row.querySelector(".rx-c-op"), "rx-menu", "移す先の剤", items, back, row.op);
  }
  function openRpMenu(rp, back) {
    if (!grid.menu) return;
    const list = rps(), at = list.indexOf(rp);
    const items = [
      {label: rp.detail.hidden ? "詳細を開く" : "詳細を閉じる", hint: "D", keys: ["d", "D"], run: () => {
        rp.detail.hidden = !rp.detail.hidden;
        (rp.detail.hidden ? back : rp.inputs.per_day).focus();
      }},
      {label: "区分を選ぶ", hint: "K", keys: ["k", "K"], run: () => {rp.inputs.line_kind.hidden = false; rp.applyKind(); rp.inputs.line_kind.focus();}},
      {label: "薬剤を足す", hint: "O", keys: ["o"], disabled: grid.full(), run: () => grid.insertRow(rp)?.inputs.drug_name.focus()},
      {label: "前の剤とまとめる", hint: "J", keys: ["j", "J"], disabled: at < 1, run: () => joinInto(rp, back)},
    ];
    grid.menu.show(rp.usageRow.querySelector(".rx-c-op"), "rx-menu", `${rp.getAttribute("aria-label")}の操作`, items, back,
      rp.usageRow.querySelector(".rx-op"));
  }
  // Joined, an rp's own fields are gone: the focus goes to the usage of the rp it joined when it came from them.
  function joinInto(rp, back) {
    const target = rps()[rps().indexOf(rp) - 1];
    if (!grid.joinPrevious(rp)) {back?.focus(); return;}
    // The field it came from went with the rp (its usage row) unless it was a drug, which moved into the target.
    (back && !rp.contains(back) ? back : target?.inputs.usage)?.focus();
  }
  grid.openRowMenu = openRowMenu;
  grid.openRpMenu = openRpMenu;

  // ---- Enter: the rules of design 3.4 that differ from reading order. True when it moved.
  grid.enter = target => {
    const row = target.closest?.(".rx-drug");
    const rp = row && grid.rpOf(row);
    if (row && !rp) {
      // The empty row at the end: nothing typed leaves the table.
      if (target.name === "drug_name" && !target.value.trim()) {options.leave?.(); return true;}
      return false;
    }
    if (row && target.name === "drug_name" && spare(row) && named(rp).length) {
      grid.removeRow(row, {undo: false});
      rp.inputs.usage.focus();
      return true;
    }
    if (row) {
      const controls = [...row.querySelectorAll('[data-enter="1"]')].filter(control => rxShown(control, row));
      if (controls.at(-1) === target && !(row.nextElementSibling?.className || "").split(" ").includes("rx-drug")) {
        const added = grid.insertRow(rp, row);
        if (added) {added.inputs.drug_name.focus(); return true;}
      }
    }
    return false;
  };
  grid.leave = () => options.leave?.();
  newPending();
  grid.load(record?.lines || [], record?.prep_groups, record?.mixes, record?.rp_numbers);
  return grid;
}
function rxOverLimit(count) {
  return `薬剤は${RX_MAX_LINES}行までです。${count - RX_MAX_LINES}行分の空きが足りません。内容を確認して行数を減らしてください。`;
}
