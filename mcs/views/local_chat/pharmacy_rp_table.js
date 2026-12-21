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
  // Numeric option keys precede "" in JS objects. Keep the empty selection
  // first so Down starts at the first real choice on every keyboard.
  if (Object.hasOwn(choices, "")) select.append(el("option", choices[""], "", {value: ""}));
  for (const [key, text] of Object.entries(choices)) if (key) select.append(el("option", text, "", {value: key}));
  select.value = value || "";
  if (["form", "potency", "prescription_kind"].includes(name)) {
    const keys = name === "prescription_kind" ? {"1": "regular", "2": "temporary"} :
      Object.fromEntries(Object.keys(choices).filter(key => key).map(key => [key, key]));
    select.title = Object.entries(keys).map(([digit, key]) => digit + " " + choices[key]).join("　");
    select.addEventListener("keydown", event => {
      if (event.defaultPrevented || event.isComposing || event.keyCode === 229 || event.ctrlKey ||
          event.metaKey || event.shiftKey || event.altKey || !Object.hasOwn(keys, event.key)) return;
      event.preventDefault();
      if (select.value === keys[event.key]) return;
      select.value = keys[event.key];
      rxNotify(select, {byStaff: true});
      select.dispatchEvent(new Event("change", {bubbles: true}));
    });
  }
  return select;
}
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
    if (at < 0 || event.target !== entries[at].button) {
      close(false);
      return false;
    }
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
    if ((event.key === "Enter" || event.key === " ") && !event.altKey) {
      event.preventDefault();
      entries[at].button.click();
      return true;
    }
    const hit = entries.find(entry => entry.keys?.includes(event.key) && !entry.disabled);
    if (hit) {event.preventDefault(); hit.button.click(); return true;}
    return false;
  };
  form.addEventListener("focusout", event => {
    if (open && !open.node.contains(event.relatedTarget)) close(false);
  });
  return {show, close, key, isOpen: () => Boolean(open)};
}

// A change of use can leave valid-looking instructions from the previous selection.
// Compare the actual remaining fields, not an edit flag: a correction or undo can resolve the question.
function rxInstructionReview(rp, hasDrug) {
  const {usage, form} = rp.inputs;
  const button = el("button", "前の指示を引き継ぐ", "text-button hc-caution", {type: "button"});
  button.hidden = true;
  const panel = rp.directions.supplements.panel;
  panel.after(button);
  const key = () => {
    const selected = rp.directions.selected();
    return selected && usage.value === selected.name ? {form: form.value, code: selected.code, name: selected.name} : null;
  };
  const fields = replacement => {
    const v = rp.values();
    const entries = [...v.timings.map(time => ["timing", time]), ["interval", v.interval_days],
      ["route", v.route], ["administration", v.administration],
      ...v.direction.supplements.map(({kind, text}) => [kind, text])];
    if (!rp.directions.selected()?.per_day) entries.push(["count", v.per_day]);
    if (replacement) entries.push(["usage", v.usage], ["days", v.days], ["times", v.times]);
    return entries.filter(([, value]) => value).map(entry => JSON.stringify(entry));
  };
  let original = key(), instructions = new Map(), removed = null;
  const matches = (current, prior) => current && current.code === prior.code && current.name === prior.name &&
    (!prior.form || current.form === prior.form);
  const check = () => {
    const current = key();
    const values = fields(false);
    // Preserve each carried value's source through partial edits and repeated changes.
    if (original && !matches(current, original)) {
      for (const value of values) if (!instructions.has(value)) instructions.set(value, original);
    }
    if (current) {
      for (const [value, source] of instructions) if (matches(current, source)) instructions.delete(value);
      original = current.form || !original?.form ? current : {...current, form: original.form};
    }
    const changed = values.some(value => instructions.has(value));
    const pending = current && (changed || (removed?.length && fields(true).some(value => removed.includes(value)))) && hasDrug();
    if (pending && button.hidden) {
      if (rp.directions.supplements.fields.length) panel.open = true;
      rp.expand(true);
    }
    button.hidden = !pending;
    return pending ? button : null;
  };
  button.onclick = () => {
    if (!check()) return;
    original = key();
    instructions.clear();
    removed = null;
    button.hidden = true;
    rxNotify(button, {byStaff: true});
    usage.focus();
  };
  // Observe committed choices directly, and updates to the dynamically added supplement fields.
  for (const control of [usage, form, panel, rp.detail]) control.addEventListener("input", check);
  rp.checkInstructions = check;
  rp.rememberInstructions = () => {removed = fields(true);};
  rp.reviewState = () => ({original, instructions: new Map(instructions), removed});
  rp.restoreReview = state => {
    original = state ? state.original : key();
    instructions = new Map(state?.instructions);
    removed = state?.removed ?? null;
    check();
  };
}

function rxStoredLines(record) {
  return (record?.lines || []).map((line, index) => ({
    ...line, masterUnit: record.product_units?.[index + 1] || line.masterUnit,
    direction_master: record.direction_masters?.[line.direction?.code],
  }));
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
  const cols = [["no", ""], ["name", "薬品名・規格"], ["qty", "用量・単位"], ["potency", "力価区分"], ["prep", "調剤"], ["op", ""]];
  const head = el("thead", null, "", el("tr", null, "",
    ...cols.map(([key, text]) => el("th", text, "rx-c-" + key, {scope: "col"}))));
  head.firstChild.lastChild.setAttribute("aria-label", "操作");
  table.append(head);
  const grid = {table, legend, count, undoBar, record};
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
  const removeRp = rp => {
    rp.cancelPeriod();
    rp.directions.close();
    for (const row of rowsOf(rp)) row.closeDrugPicker?.();
    rp.remove();
  };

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
    for (const rp of rps()) rp.addDrug.disabled = lines >= RX_MAX_LINES;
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

  function drugRow(line = {}) {
    const row = rxLineRow(line);
    const showName = () => {
      row.moreLabel.textContent = "薬剤" + row.number + "　" + (row.inputs.drug_name.value.trim() || "未入力");
    };
    row.relabel = (rpLabel, index) => {
      row.number = index;
      const name = rpLabel + " 薬剤" + index;
      row.drugLabel = name;
      const labels = {drug_name: "薬剤名", drug_code: "薬品コード", code_system: "コード種別", potency: "力価区分",
        unit: "単位", single: "1回量", standard_unit: "標準単位", conversion: "単位変換係数", comment: "コメント"};
      for (const [key, label] of Object.entries(labels)) {
        (row.inputs[key] || row.more[key]).setAttribute("aria-label", name + " " + label);
      }
      row.portions.forEach((input, n) => input.setAttribute("aria-label", name + " " + (n + 1) + "回目の量"));
      row.op.setAttribute("aria-label", name + "の操作");
      row.firstChild.textContent = index === 1 ? rpLabel.replace("新しい剤", "新") : "";
      const rp = grid.rpOf(row);
      row.showBasis(rp?.inputs.form.value, rp?.inputs.per_day.value);
      showName();
    };
    row.op.onclick = () => openRowMenu(row, row.inputs.drug_name);
    row.amountTarget = () => {
      const form = grid.rpOf(row)?.inputs.form;
      return form && !form.value ? form : row.inputs.amount;
    };
    row.wasNamed = Boolean(row.inputs.drug_name.value.trim());
    row.drugChanged = () => {
      if (row.inputs.drug_name.value.trim()) row.wasNamed = true;
      if (row.line.mix_no) drawPreparation();
      grid.rpOf(row)?.checkInstructions();
    };
    row.inputs.drug_name.addEventListener("input", () => {
      showName();
      row.drugChanged();
    });
    return row;
  }

  // One prescription form and one set of instructions per Rp. Copy only unambiguous kinds
  // from old records. Drug-master form codes and text-derived quantities are never used.
  function rpBody(lines, pending = false) {
    const rp = el("tbody", null, pending ? "rx-new-rp" : "rx-rp");
    const first = lines[0] || {};
    rp.originalSupplements = first.direction?.supplements || [];
    const legacy = {regular: "1", prn: "2", topical: "3", injection: "5"};
    // A saved guess from either the old text parser or the product dictionary must not
    // turn into a manual selection on correction, copying or a previous-prescription draft.
    const inferred = !first.direction && (first.kind_source === "usage" || first.kind_source === "master" ||
      first.usage_read === "rule" && first.kind_source !== "manual");
    const initial = first.direction ? first.direction.form : !inferred && legacy[first.line_kind] || "";
    const schedule = first.direction || !inferred && first.usage_read === "manual" ? first : {};
    const form = rxEnter(rxSelect("form", {"": "剤形", ...RX_EP_FORMS}, initial));
    const formName = rxControl("form_name", first.direction?.form_name, "剤形名");
    const formNameBox = rxLabeled("剤形名", formName);
    const input = (name, value, attrs = {}) => rxControl(name, value, name, attrs);
    const integer = (name, value) => input(name, value, {type: "number", inputMode: "numeric"});
    // Only historical as-needed records once stored the count in days. In-progress
    // electronic edits must retain both fields across a split or undo, even if invalid.
    const oldCount = !first.direction && first.line_kind === "prn" && first.times == null;
    const days = rxEnter(integer("days", oldCount ? null : first.days));
    const times = rxEnter(integer("times", oldCount ? first.days : first.times));
    const daysLabel = el("span", "日分", "rx-unit");
    const daysBox = el("label", null, "rx-cell rx-days", days, daysLabel);
    const timesBox = el("label", null, "rx-cell rx-times", times, el("span", "回分", "rx-unit"));
    const perDay = integer("per_day", first.direction ? first.per_day : null);
    const interval = integer("interval_days", schedule.interval_days);
    const started = input("started_on", first.started_on, {type: "date"});
    const ended = input("ended_on", first.ended_on, {type: "date"});
    const route = rxSelect("route", {"": "選ぶ", ...RX_ROUTES}, first.route);
    const administration = input("administration", first.administration);
    const periodText = el("span", "", "rx-period-text");
    const periodNote = el("p", "", "rx-period-note hc-quiet", {role: "status"});
    rp.periodWarning = el("p", "", "rx-period-note hc-caution", {role: "status"});
    const op = rxMenuButton("剤の操作");
    const addDrug = el("button", "＋ 薬品を追加", "text-button rx-add-drug", {type: "button",
      title: "同じ剤に薬品を追加（Shift+Enter）", "aria-keyshortcuts": "Shift+Enter"});
    addDrug.onclick = () => grid.appendDrug(rp);
    rp.addDrug = addDrug;
    const toggle = el("button", "詳細", "text-button rx-rp-detail", {type: "button", "aria-expanded": "false"});
    const directions = rxDirectionFields(first, {form, perDay, id: "rx-usage-" + ++serial,
      next: () => (form.value === "2" ? times : days).focus(), periodChanged: () => rp.refreshPeriod(true)});
    const {usage, supplements} = directions;
    const usageRow = el("tr", null, "rx-usage",
      el("th", "用法", "rx-c-no", {scope: "row"}),
      el("td", null, "rx-c-usagefield", {colSpan: 4},
        el("div", null, "rx-instructions", form, directions.box, daysBox, timesBox, toggle),
        el("div", null, "rx-instruction-meta", addDrug, supplements.panel, periodText), rp.periodWarning),
      el("td", null, "rx-c-op", op));
    const timings = Object.entries(RX_TIMINGS).map(([key, label]) =>
      el("label", null, "rx-timing", el("input", null, "", {type: "checkbox", name: "timing-" + key, checked: (schedule.timings || []).includes(key)}),
        el("span", label)));
    const timingBoxes = timings.map(label => label.querySelector("input"));
    const routeBox = el("fieldset", null, "rx-detail-group rx-route", el("legend", "注射"),
      rxLabeled("投与経路", route), rxLabeled("投与方法", administration));
    const detail = el("tr", null, "rx-detail", el("td", null, "", {colSpan: 6},
      el("div", null, "rx-detail-body", formNameBox,
        el("fieldset", null, "rx-detail-group rx-timings", el("legend", "服用時点"), ...timings,
          el("div", null, "rx-frequency", rxLabeled("1日の回数", perDay), rxLabeled("間隔（日）", interval)), directions.code),
        el("fieldset", null, "rx-detail-group rx-period", el("legend", "服用期間"), rxLabeled("開始日", started), rxLabeled("終了日", ended), periodNote),
        routeBox)));
    detail.hidden = true;
    detail.id = "rx-rp-details-" + serial;
    toggle.setAttribute("aria-controls", detail.id);
    const expand = show => {
      detail.hidden = !show;
      toggle.setAttribute("aria-expanded", String(show));
      toggle.textContent = show ? "閉じる" : "詳細";
    };
    detail.revealField = () => expand(true);
    toggle.onclick = () => expand(detail.hidden);
    usageRow.hidden = pending;
    rp.append(usageRow, detail);
    rp.usageRow = usageRow;
    rp.detail = detail;
    rp.expand = expand;
    rp.directions = directions;
    rp.inputs = {form, form_name: formName, usage, days, times, per_day: perDay, interval_days: interval, started_on: started,
      ended_on: ended, route, administration};
    rp.timingBoxes = timingBoxes;
    rp.relabel = () => {
      const name = "剤" + rp.number;
      const labels = {usage: "用法", days: "日数", times: "回数", form: "剤形", form_name: "剤形名", per_day: "1日の回数",
        interval_days: "間隔（日）", started_on: "開始日", ended_on: "終了日", route: "投与経路", administration: "投与方法"};
      for (const [key, text] of Object.entries(labels)) rp.inputs[key].setAttribute("aria-label", name + " " + text);
      toggle.setAttribute("aria-label", name + "の詳細");
      op.setAttribute("aria-label", name + "の操作");
      addDrug.setAttribute("aria-label", name + "に薬品を追加");
      supplements.relabel(name);
      // A drug's optional fields travel with it through a split, move, join or undo.
      for (const panel of rp.querySelectorAll(".rx-amount-row")) if (panel.drug.parentNode !== rp) panel.remove();
      rowsOf(rp).forEach((row, index) => {
        row.relabel(name, index + 1);
        if (row.nextElementSibling !== row.amountRow) row.after(row.amountRow);
      });
    };
    op.onclick = () => openRpMenu(rp, usage);
    const applyKind = () => {
      const value = form.value;
      rp.kind = RX_EP_KINDS[value] || "";
      // Keep non-empty instructions visible and editable. The server rejects
      // incompatible fields until the user clears them or restores the form.
      daysBox.hidden = value === "2" && !days.value && !days.validity?.badInput;
      timesBox.hidden = value !== "2" && !times.value && !times.validity?.badInput;
      daysLabel.textContent = value && value !== "1" && value !== "2" ? "日間" : "日分";
      days.placeholder = value && value !== "1" && value !== "2" ? "任意" : "";
      routeBox.hidden = value !== "5" && !route.value && !administration.value.trim();
      formNameBox.hidden = value !== "9" && !formName.value.trim();
      for (const row of rowsOf(rp)) row.showBasis(value, perDay.value);
    };
    for (const input of [usage, perDay]) input.addEventListener("input", applyKind);
    form.addEventListener("input", () => {
      applyKind();
      if ((form.value !== "5" && !routeBox.hidden) || (form.value !== "9" && !formNameBox.hidden)) expand(true);
      rp.refreshPeriod();
    });
    rp.hasSpacing = () => Number(interval.value) > 1 || supplements.fields.some(field => field.kind.value === "3");
    // ---- The period: the end follows the start and the days unless it was typed (the server keeps the same rule).
    let derived = false, endCleared = false, periodRequest;
    rp.cancelPeriod = () => {
      periodRequest?.cancel();
      periodRequest = null;
      rp.periodRead = null;
    };
    rp.refreshPeriod = (onlyDerived = false) => {
      const count = rxNumber(days.value);
      const eligible = form.value === "1" && !rp.hasSpacing() && started.value && Number.isInteger(count) &&
        count >= 1 && count <= 999 && days.validity?.valid !== false;
      if (eligible && !ended.value && !ended.validity?.badInput && periodRequest &&
          periodRequest.asked.started_on === started.value && periodRequest.asked.days === String(count)) return;
      rp.cancelPeriod();
      const show = () => {periodText.textContent = rxPeriodText(started.value, ended.value);};
      if (ended.validity?.badInput || (onlyDerived && ended.value && !derived)) {show(); return;}
      if (derived) ended.value = "";
      derived = false;
      periodNote.textContent = "";
      rp.periodWarning.textContent = "";
      show();
      if (ended.value) {rp.periodWarning.textContent = "終了日は入力済みです。期間を確認してください。"; return;}
      if (rp.hasSpacing() && form.value === "1") {
        rp.periodWarning.textContent = "間隔指定あり。見込みには詳細の終了日が必要です。";
        return;
      }
      if (!eligible || endCleared) return;
      const asked = {started_on: started.value, days: String(count)};
      const read = readPeriod(asked);
      periodRequest = read;
      rp.periodRead = (async () => {
        try {
          const data = await read.result;
          if (!rp.isConnected || periodRequest !== read || ended.value ||
              started.value !== asked.started_on || rxNumber(days.value) !== count) return;
          if (!data.ended_on) throw new Error();
          ended.value = data.ended_on;
          derived = true;
          periodNote.textContent = "開始日から計算";
          show();
          await periodFilled(ended);
        } catch {
          if (periodRequest === read && rp.isConnected) rp.periodWarning.textContent = "終了日を計算できません。日数と開始日を確認してください。";
        } finally {
          if (periodRequest === read) periodRequest = null;
        }
      })();
    };
    // Only a typed end stops following.
    ended.addEventListener("input", event => {
      if (event?.rxFilled) return;
      rp.cancelPeriod();
      endCleared = !ended.value && !ended.validity?.badInput;
      derived = false; periodNote.textContent = ""; rp.periodWarning.textContent = "";
      periodText.textContent = rxPeriodText(started.value, ended.value);
    });
    for (const control of [started, days, interval]) control.addEventListener("input", () => rp.refreshPeriod());
    started.addEventListener("input", () => {rp.startFromBand = false;});
    rp.carry = () => ({startFromBand: rp.startFromBand, endDerived: derived, endCleared,
      calculating: Boolean(periodRequest && !ended.value), warning: rp.periodWarning.textContent,
      direction: directions.save(), review: rp.reviewState()});
    rp.adopt = state => {
      rp.startFromBand = state.startFromBand;
      endCleared = state.endCleared;
      derived = Boolean(state.endDerived && ended.value);
      periodNote.textContent = derived ? "開始日から計算" : "";
      rp.periodWarning.textContent = state.warning;
      if (state.direction.selected?.name === usage.value) directions.restore(state.direction);
      rp.restoreReview(state.review);
    };
    // Equal dates can have different origins. An explicit choice on either
    // course must survive a later change of the common start or day count.
    rp.keepEnteredDates = other => {
      const fixedStart = started.value && Boolean(rp.startFromBand) !== Boolean(other.startFromBand);
      const fixedEnd = ended.value && derived !== other.endDerived;
      if (fixedStart) rp.startFromBand = false;
      if (fixedEnd) {
        derived = false;
        periodNote.textContent = "個別に入力した終了日";
      }
      if (!ended.value && other.endCleared) endCleared = true;
      if (fixedStart || fixedEnd) {
        const fields = [fixedStart && "開始日", fixedEnd && "終了日"].filter(Boolean).join("と");
        options.message?.(`まとめた剤の${fields}は個別の入力を優先し、自動では変更しません。`);
      }
    };
    rp.hasInstructions = () => [form, formName, usage, days, times, perDay, interval, route, administration]
      .some(input => input.value.trim() || input.validity?.badInput) || timingBoxes.some(box => box.checked) ||
      supplements.fields.length || started.validity?.badInput || ended.validity?.badInput ||
      (started.value && !rp.startFromBand) || (ended.value && !derived);
    rp.settleReads = async () => {
      directions.close();
      for (const row of rowsOf(rp)) row.closeDrugPicker?.();
      await rp.periodRead;
    };
    rp.values = () => ({
      usage: usage.value.trim(), line_kind: rp.kind, kind_source: form.value ? "manual" : "",
      direction: {...directions.direction(), form_name: formName.value.trim()},
      timings: timingBoxes.filter(box => box.checked).map(box => box.name.slice(7)),
      per_day: rxNumber(perDay.value), interval_days: rxNumber(interval.value),
      days: rxNumber(days.value), times: rxNumber(times.value),
      started_on: started.value || null, ended_on: ended.value || null,
      route: route.value, administration: administration.value.trim(),
    });
    rxInstructionReview(rp, () => named(rp).length > 0);
    const prepPending = hide => {
      usageRow.hidden = hide;
      for (const row of rowsOf(rp)) {
        row.parts.codes.hidden = hide;
        row.op.hidden = hide;
        const nameCell = row.querySelector(".rx-c-name");
        for (const cell of row.querySelectorAll("td")) {
          if (cell !== nameCell) cell.hidden = hide;
        }
        nameCell.colSpan = hide ? 5 : 1;
        if (!hide) row.inputs.drug_name.placeholder = "薬品名・規格";
        else row.inputs.drug_name.placeholder = "新しい剤を追加";
      }
    };
    rp.promote = () => {
      rp.className = "rx-rp";
      prepPending(false);
      applyKind();
    };
    rp.applyKind = applyKind;
    for (const line of lines.length ? lines : [{}]) rp.insertBefore(drugRow(line), usageRow);
    prepPending(pending);
    applyKind();
    periodText.textContent = rxPeriodText(started.value, ended.value);
    if (rp.hasSpacing() && !ended.value && form.value === "1") {
      rp.periodWarning.textContent = "間隔指定あり。見込みには詳細の終了日が必要です。";
    }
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
    if (grid.full()) {
      options.message?.("薬剤は" + RX_MAX_LINES + "行までです。");
      return null;
    }
    const rp = fresh;
    rp.promote();
    newPending();
    notify();
    return rp;
  };
  grid.pendingRow = () => fresh.querySelector(".rx-drug");
  grid.appendDrug = rp => {
    if (rp.parentNode !== table || rp === fresh) return;
    const row = grid.insertRow(rp);
    row?.inputs.drug_name.focus();
  };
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
  function reviewRemainingInstructions(rp, departed) {
    if (departed.some(row => row.wasNamed) && !named(rp).length) rp.rememberInstructions();
  }
  grid.removeRow = (row, {undo = true} = {}) => {
    const rp = grid.rpOf(row);
    if (!rp) return;
    row.closeDrugPicker?.();
    options.unmark?.(row.inputs.drug_name);
    const index = rowsOf(rp).indexOf(row);
    const rpIndex = rps().indexOf(rp);
    const shared = rp.values(), state = rp.carry();
    row.remove();
    reviewRemainingInstructions(rp, [row]);
    let rpRemoved = false, placeholder = null;
    if (!rowsOf(rp).length) {
      if (rps().length > 1) {removeRp(rp); rpRemoved = true;} else rp.insertBefore(placeholder = drugRow({}), rp.usageRow);
    }
    if (undo) {
      lastRemoved = {row, rp, index, rpIndex, placeholder, shared, state};
      const name = row.inputs.drug_name.value.trim() || "空欄の薬剤";
      const restore = el("button", "元に戻す", "text-button rx-undo", {type: "button"});
      restore.onclick = () => grid.undo();
      undoBar.replaceChildren(el("span", `${name}を外しました。`), restore);
      undoBar.hidden = false;
    }
    if (!rpRemoved) rp.applyKind();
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
    let rp = removed.rp;
    const current = rp.values();
    // A calculation finishing during the undo window is not an instruction edit.
    if (removed.state.calculating && rp.carry().endDerived) current.ended_on = removed.shared.ended_on;
    const different = JSON.stringify(current) !== JSON.stringify(removed.shared);
    const free = removed.placeholder?.isConnected && spare(removed.placeholder);
    if (different) {
      // A different form can turn a day into a single dose. Restore a separate Rp
      // with the original fields when a sibling changed during the undo window.
      rp = rpBody([removed.shared]);
      rowsOf(rp)[0].remove();
      rp.adopt(removed.state);
      if (removed.rp.isConnected) removed.rp.after(rp);
      if (free && !removed.rp.hasInstructions()) removeRp(removed.rp);
    } else {
      if (free) removed.placeholder.remove();
      if (!named(rp).length) rp.restoreReview(removed.state.review);
    }
    if (!rp.isConnected) (rps()[removed.rpIndex] || fresh).before(rp);
    rp.insertBefore(removed.row, rowsOf(rp)[removed.index] || rp.usageRow);
    rp.applyKind();
    // Restore only an interrupted calculation. A saved blank end is intentional.
    if (removed.state.calculating && !rp.inputs.ended_on.value) rp.refreshPeriod(true);
    edited();
    removed.row.inputs.drug_name.focus();
    rxNotify(removed.row.inputs.drug_name);
  };
  // A move may never change the meaning of a dosage or discard a shared instruction.
  function prepareMove(from, target, rows) {
    const incomplete = [...Object.values(from.inputs), ...Object.values(target?.inputs || {})]
      .find(input => input.validity?.badInput);
    if (incomplete) {
      revealEditorField(incomplete);
      options.message?.(incomplete.getAttribute("aria-label") + "を最後まで入力してください。");
      return false;
    }
    if (!target) return true;
    const carry = from.checkInstructions();
    if (carry) {carry.focus(); return false;}
    const given = from.values(), to = target.values();
    if (!from.hasInstructions() && rows.every(row => !row.hasAmount())) return true;
    if (given.direction.form !== to.direction.form) {
      options.message?.("剤形が異なります。用量を確認してから移してください。");
      return false;
    }
    if (given.route !== to.route || given.administration !== to.administration) {
      options.message?.("投与経路や投与方法が異なります。注射の指示を確認してください。");
      return false;
    }
    const state = from.carry();
    if (state.calculating !== target.carry().calculating) {
      options.message?.("終了日の計算が終わってから移してください。");
      return false;
    }
    if (JSON.stringify(given) !== JSON.stringify(to)) {
      options.message?.("用法・補足・日数・期間が一致する剤にだけ移せます。");
      return false;
    }
    target.keepEnteredDates(state);
    return true;
  }
  grid.joinPrevious = rp => {
    const list = rps(), at = list.indexOf(rp);
    if (at < 1) return false;
    const target = list[at - 1], rows = rowsOf(rp);
    if (!prepareMove(rp, target, rows)) return false;
    for (const row of rows) target.insertBefore(row, target.usageRow);
    removeRp(rp);
    target.applyKind();
    edited();
    return true;
  };
  // Rows from this one down become a new rp with the same usage.
  grid.split = row => {
    const rp = grid.rpOf(row), rows = rowsOf(rp), at = rows.indexOf(row);
    if (at < 1 || !prepareMove(rp, null, rows.slice(at))) return;
    const shared = rp.values();
    const next = rpBody([{...shared}]);
    rowsOf(next).forEach(blank => blank.remove());
    const state = rp.carry(), departed = rows.slice(at);
    for (const moved of departed) next.insertBefore(moved, next.usageRow);
    next.adopt(state);
    reviewRemainingInstructions(rp, departed);
    rp.after(next);
    rp.applyKind();
    next.applyKind();
    if (state.calculating) next.refreshPeriod(true);
    edited();
  };
  grid.moveRow = (row, target) => {
    const rp = grid.rpOf(row);
    if (!prepareMove(rp, target, [row])) return;
    if (!target) {
      const next = rpBody([{...rp.values()}]);
      rowsOf(next).forEach(blank => blank.remove());
      next.insertBefore(row, next.usageRow);
      const state = rp.carry();
      next.adopt(state);
      fresh.before(next);
      if (state.calculating) next.refreshPeriod(true);
      target = next;
    } else target.insertBefore(row, target.usageRow);
    if (!rowsOf(rp).length) removeRp(rp);
    else {
      reviewRemainingInstructions(rp, [row]);
      rp.applyKind();
    }
    target.applyKind();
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
        lines.push({...own, ...shared, rp_no: number});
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
    rps().forEach((rp, index) => rp.adopt({...states[index], review: null}));
  }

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
      row.dataset.code && {label: "薬品を選び直す", run: row.reselectDrug},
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
      {label: "詳細を開く", hint: "D", keys: ["d", "D"], run: () => {row.openMore();}},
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
        rp.expand(rp.detail.hidden);
        (rp.detail.hidden ? back : rp.inputs.per_day).focus();
      }},
      {label: "剤形を選ぶ", hint: "K", keys: ["k", "K"], run: () => {rp.inputs.form.focus();}},
      {label: "薬剤を足す", hint: "O", keys: ["o"], disabled: grid.full(), run: () => grid.appendDrug(rp)},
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
      (rp.inputs.form.value ? rp.inputs.usage : rp.inputs.form).focus();
      return true;
    }
    if (target.name === "form" && target.value) {
      const first = named(target.closest(".rx-rp")).find(drug => !drug.inputs.amount.value.trim());
      if (first) {first.inputs.amount.focus(); return true;}
    }
    if (row && target.name === "drug_code" && target.value.trim()) {
      row.amountTarget().focus();
      return true;
    }
    if (row && target.name === "amount" && row.masterUnitFilled && row.inputs.unit.value) {
      row.inputs.potency.focus();
      return true;
    }
    if (row) {
      const controls = [...row.querySelectorAll('[data-enter="1"]')].filter(control => rxShown(control, row));
      if (controls.at(-1) === target && row === rowsOf(rp).at(-1)) {
        const added = grid.insertRow(rp, row);
        if (added) {added.inputs.drug_name.focus(); return true;}
      }
    }
    return false;
  };
  grid.leave = () => options.leave?.();
  newPending();
  grid.load(rxStoredLines(record), record?.prep_groups, record?.mixes, record?.rp_numbers);
  return grid;
}
function rxOverLimit(count) {
  return `薬剤は${RX_MAX_LINES}行までです。${count - RX_MAX_LINES}行分の空きが足りません。内容を確認して行数を減らしてください。`;
}
