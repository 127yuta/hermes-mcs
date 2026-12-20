"use strict";
// #1084 group 2: the rules of one prescription line and of an rp (剤), and the drug row of the rp table.
// The server keeps the same rules (pharmacy_rp.py); a value the screen cannot read is left empty, never guessed.
// The table says 内服; the select that chooses a kind says 内服（定時） (design 3.9, owner decision 3).
const RX_LINE_KINDS = {regular: "内服", prn: "頓用", topical: "外用", injection: "注射", other: "その他"};
const RX_KIND_CHOICES = {"": "選ぶ", regular: "内服（定時）", prn: "頓用", topical: "外用", injection: "注射", other: "その他"};
// The 761–899px table shows the kind in one letter.
const RX_KIND_SHORT = {regular: "内", prn: "頓", topical: "外", injection: "注", other: "他"};
const RX_KIND_SOURCES = {master: "マスターから", usage: "用法から", manual: "手で変更"};
const RX_TIMINGS = {morning: "朝", noon: "昼", evening: "夕", bedtime: "眠前", waking: "起床時"};
// The provisional lists of pharmacy_rp.py: codes are stored, names are shown.
const RX_ROUTES = {subcutaneous: "皮下", intravenous: "静脈", intramuscular: "筋肉", continuous_sc: "持続皮下", central_venous: "中心静脈", other: "その他"};
const RX_PACK_EXCLUSIONS = {moisture: "吸湿", light: "遮光", size: "大きさ", shape: "形", physician: "医師の指示",
  preference: "本人や家族の希望", prn: "頓用", other: "その他"};
const RX_PREP_KINDS = {one_pack: "一包化", crush: "粉砕", separate: "別包"};
// A total is written for what is not taken every day; a daily line's amount follows from its days.
const RX_TOTAL_KINDS = ["prn", "topical", "injection", "other"];
// The fields every line of one rp shares (pharmacy_rp.RP_SHARED).
const RX_SHARED = ["usage", "line_kind", "kind_source", "timings", "per_day", "interval_days", "days", "times",
  "started_on", "ended_on", "route", "administration"];
// Form codes of the bundled master (design 3.8). 3 and 8 have no meaning in the repository: a person chooses.
const RX_FORM_KINDS = {1: "regular", 4: "injection", 6: "topical"};
const RX_INPUT = {
  drug_name: {maxLength: 100}, dose: {maxLength: 60}, usage: {maxLength: 100}, comment: {maxLength: 200},
  days: {min: "1", max: "365"}, times: {min: "1", max: "999"}, per_day: {min: "1", max: "24"},
  daily_quantity: {min: "0", step: "any"}, quantity_unit: {maxLength: 10}, interval_days: {min: "1", max: "31"},
  total_quantity: {min: "0", step: "any"}, total_unit: {maxLength: 10}, administration: {maxLength: 100},
};

// The kind of an rp (design 3.8). Every drug with a code and one form decides it from the master (form 1 is 内服, or
// 頓用 when the usage says so); a drug without a code leaves it to the usage; anything else is chosen by a person.
function rxDecideKind(drugs, usageKind = "") {
  const none = {kind: "", source: ""};
  const coded = drugs.length > 0 && drugs.every(drug => drug.code && drug.form);
  if (coded) {
    const forms = new Set(drugs.map(drug => String(drug.form)));
    const kind = forms.size === 1 ? RX_FORM_KINDS[[...forms][0]] : "";
    if (!kind) return none;
    return {kind: kind === "regular" && usageKind === "prn" ? "prn" : kind, source: "master"};
  }
  return usageKind ? {kind: usageKind, source: "usage"} : none;
}
// The rp of each line as stored, else neighbours whose shared fields are equal (pharmacy_rp.rp_numbers).
function rxRpNumbers(lines) {
  if (lines.length && lines.every(line => Number.isInteger(line.rp_no))) return lines.map(line => line.rp_no);
  const shared = line => JSON.stringify(RX_SHARED.map(key => line[key] ?? null));
  let current = 0, previous = null;
  return lines.map(line => {
    const key = shared(line);
    if (!current || key !== previous) {current++; previous = key;}
    return current;
  });
}
// Keep the same decimal notation for the fields, the confirmation and the history.
const RX_QUANTITY = new Intl.NumberFormat("ja-JP", {useGrouping: false, maximumSignificantDigits: 17});
function rxQuantity(amount, unit) {
  const gap = /^[\p{N}.．,，]/u.test(unit || "") ? " " : "";
  return RX_QUANTITY.format(amount) + gap + (unit || "");
}
// ``{amount, unit}`` of a plain dose such as 「1錠」 or 「0.5 錠」; null for anything else (pharmacy_rp.dose_amount).
const RX_PLAIN_UNITS = new Set("錠 包 枚 カプセル mg g mL ml 単位 本 瓶 袋 μg mcg 滴 管 個".split(" "));
function rxDoseAmount(dose, count = 1, checkUnit = null) {
  if (!Number.isInteger(count) || count < 1 || count > 999 || !dose || dose.length > 60) return null;
  const match = String(dose).normalize("NFKC").trim()
    .match(/^([0-9]+)(?:\.([0-9]+))?\s*([^\s0-9.]{1,10})$/u);
  if (!match || (checkUnit === null ? !RX_PLAIN_UNITS.has(match[3]) : match[3] !== checkUnit)) return null;
  // Multiply decimal digits first; rounding to seven places used to erase small totals.
  const fraction = match[2] || "";
  const digits = BigInt(match[1] + fraction) * BigInt(count);
  const amount = Number(`${digits}e-${fraction.length}`);
  return amount > 0 || checkUnit ? {amount, unit: match[3]} : null;
}
function rxKeepsPrnTotal(row, count, total, unit) {
  const old = row.line, line = rxDrugValues(row);
  return row.recordedDrug && old.line_kind === "prn" && old.times === count &&
    old.total_quantity === total && old.total_unit === unit &&
    ["drug_name", "code_system", "drug_code", "dose"].every(key => (old[key] || "") === (line[key] || ""));
}
const rxNumber = value => String(value ?? "").trim() === "" ? null : Number(value);
// A value changed by the screen tells the form it changed, as typing would (dirty tracking and problems listen).
// The event is marked: the field's own listeners tell it from typing, so a filled value is not taken for a hand one.
// ``byStaff`` is a value the staff chose from a list (a drug, a usage, a source): the field still tells it from typing,
// but the form counts it as the staff's own edit, unlike a value the screen derived.
function rxNotify(node, {byStaff = false} = {}) {
  if (!node.dispatchEvent) return;
  const event = new Event("input", {bubbles: true});
  event.rxFilled = true;
  if (byStaff) event.rxByStaff = true;
  node.dispatchEvent(event);
}
// An input the staff made: typed, or chosen from a list.
const rxByStaff = event => !event?.rxFilled || event.rxByStaff === true;
const rxInput = (row, key) => row.querySelector(`[name="${key}"]`);
function rxControl(name, value, label, attrs = {}) {
  const text = typeof value === "number" && attrs.inputMode === "decimal" ? rxQuantity(value) : String(value ?? "");
  const input = el("input", null, "", {name, value: text, autocomplete: "off", ...attrs});
  input.setAttribute("aria-label", label);
  Object.assign(input, RX_INPUT[name] || {});
  return input;
}
// Controls the Enter key walks through, in the order of the page (design 3.4).
function rxEnter(control) {control.dataset.enter = "1"; return control;}

function drugPicker(row, name, line) {
  const current = el("p", "", "rx-code hc-quiet", {role: "status"});
  const choices = el("div", null, "rx-choices", {id: name.id + "-choices", role: "listbox", "aria-label": "薬剤の候補"});
  name.setAttribute("role", "combobox");
  name.setAttribute("aria-autocomplete", "list");
  name.setAttribute("aria-controls", choices.id);
  let token = 0, timer, pending, active = -1, composing = false;
  const close = () => {
    token++;
    if (timer) clearTimeout(timer);
    timer = null;
    pending?.abort();
    pending = null;
    active = -1;
    choices.replaceChildren();
    name.removeAttribute("aria-activedescendant");
    name.setAttribute("aria-expanded", "false");
    current.textContent = rxAdoptedState(row.dataset.code, row.dataset.adopted, row.dataset.masterUnit);
  };
  const select = item => {
    row.dataset.code = item.code || "";
    row.dataset.system = item.code_system || "";
    row.dataset.name = item.name || "";
    row.dataset.masterUnit = item.unit || "";
    row.dataset.form = item.form_code == null ? "" : String(item.form_code);
    // Only a candidate from the ledger-aware search knows whether the office adopted it.
    row.dataset.adopted = item.adopted === true ? "1" : item.adopted === false ? "0" : "";
    close();
    row.drugChanged?.();
  };
  select({code: line.drug_code, code_system: line.code_system, name: line.drug_name, form_code: line.form_code,
    unit: line.masterUnit, adopted: line.adopted});
  const lookup = async () => {
    close();
    const query = name.value.trim(), version = token;
    if (!query) {current.textContent = "薬剤名の一部を入力してください。"; return;}
    pending = new AbortController();
    const fresh = () => version === token && row.isConnected && name.value.trim() === query;
    current.textContent = "薬剤マスターを検索しています…";
    try {
      // Adopted and recently used drugs first, ranked before the cut (design 3.12); api/drugs stays ledger-free.
      const data = await api("hc/pharmacy/drug-search", {q: query}, {signal: pending.signal});
      if (!fresh()) return;
      for (const item of data.items) {
        const choice = rxDrugChoice(item, choices.id + "-" + choices.children.length);
        // Keep focus on the text field so a pointer selection survives blur.
        choice.onmousedown = event => event.preventDefault();
        choice.onclick = () => {
          if (!fresh()) return;
          name.value = item.name;
          select(item);
          rxNotify(name, {byStaff: true});
          // A chosen drug goes on to its dose.
          (rxInput(row, "dose") || name).focus();
        };
        choices.append(choice);
      }
      name.setAttribute("aria-expanded", String(data.items.length > 0));
      current.textContent = data.items.length ? rxDrugCount(data) :
        data.status === "active" ? "一致する薬剤がありません。薬剤名だけでも登録できます。" :
          "薬剤マスターは利用できません。薬剤名だけで登録できます。";
    } catch {
      if (fresh()) current.textContent = "薬剤マスターを検索できませんでした。入力した薬剤名は残っています。";
    } finally {if (version === token) pending = null;}
  };
  const changed = event => {
    // A cancelled composition can restore the spelling of the selected drug.
    if (composing || event?.isComposing) {close(); return;}
    if (row.dataset.code && name.value.trim() !== row.dataset.name) select({});
    else close();
    if (event?.rxFilled || !name.value.trim() || row.dataset.code) return;
    const turn = token;
    timer = setTimeout(() => {
      if (turn === token && row.isConnected) return lookup();
    }, 300);
  };
  name.addEventListener("compositionstart", () => {composing = true; close();});
  name.addEventListener("compositionend", () => {composing = false; changed();});
  name.addEventListener("input", changed);
  name.addEventListener("blur", close);
  name.addEventListener("keydown", event => {
    if (composing || event.isComposing || event.keyCode === 229) return;
    const options = choices.children;
    if (event.key === "Escape" && (options.length || timer || pending)) {
      event.preventDefault(); event.stopPropagation(); close();
    } else if (options.length && (event.key === "ArrowDown" || event.key === "ArrowUp")) {
      event.preventDefault();
      const down = event.key === "ArrowDown";
      if (active >= 0) options[active].setAttribute("aria-selected", "false");
      active = active < 0 ? (down ? 0 : options.length - 1) : (active + (down ? 1 : -1) + options.length) % options.length;
      options[active].setAttribute("aria-selected", "true");
      name.setAttribute("aria-activedescendant", options[active].id);
      options[active].scrollIntoView({block: "nearest"});
    } else if (event.key === "Enter" && (timer || pending) && !event.altKey && !event.ctrlKey && !event.metaKey) {
      event.preventDefault();
      // Enter on a free name advances immediately. A delayed result cannot reopen the picker.
      close();
      rxInput(row, "dose")?.focus();
    } else if (event.key === "Enter" && options.length && !event.altKey && !event.ctrlKey && !event.metaKey) {
      event.preventDefault();
      if (active >= 0) options[active].click();
      else close();
    } else if (event.key === "Tab" && (options.length || timer || pending)) {
      // Tab moves on without choosing: the typed name stays as free input.
      close();
    }
  });
  row.closeDrugPicker = close;
  return el("div", null, "rx-search", current, choices);
}

const RX_DOTS = () => {
  const mark = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  mark.setAttribute("viewBox", "0 0 24 24");
  mark.setAttribute("aria-hidden", "true");
  mark.setAttribute("class", "rx-dots");
  for (const y of [5.5, 12, 18.5]) {
    const dot = document.createElementNS("http://www.w3.org/2000/svg", "circle");
    dot.setAttribute("cx", "12"); dot.setAttribute("cy", String(y)); dot.setAttribute("r", "1.8");
    mark.append(dot);
  }
  return mark;
};
// The ︙ button of a row; the table opens its menu (design 3.4).
function rxMenuButton(label) {
  const button = el("button", null, "rx-op", {type: "button", "aria-haspopup": "menu", "aria-expanded": "false"});
  button.setAttribute("aria-label", label);
  button.append(RX_DOTS());
  return button;
}

let rxRowSerial = 0;
// One drug of an rp: a row of the rp table. Its own values (name, dose, total) sit in the row; what the rp shares sits
// in the usage row. ``line`` is the saved line: what this screen does not edit (groups' marks, a mix, the pack
// exclusion) is carried as it was read, for group 3 to edit.
function rxLineRow(line = {}) {
  const row = el("tr", null, "rx-drug");
  row.line = {...line};
  row.dataset.key = String(++rxRowSerial);
  const name = rxEnter(rxControl("drug_name", line.drug_name, "薬剤名", {id: `rx-drug-${row.dataset.key}`}));
  const dose = rxEnter(rxControl("dose", line.dose, "1回量"));
  const total = rxEnter(rxControl("total_quantity", line.total_quantity, "総量", {type: "number", inputMode: "decimal"}));
  const totalUnit = rxEnter(rxControl("total_unit", line.total_unit, "総量の単位"));
  const marks = el("span", null, "rx-marks chips");
  const was = el("span", "", "rx-was");
  const auto = el("span", "", "rx-auto hc-quiet");
  const totalBox = el("div", null, "rx-cell rx-total", total, totalUnit, auto);
  totalBox.hidden = true;
  const prep = el("div", null, "rx-prep-cell");
  const op = rxMenuButton("薬剤の操作");
  // What the rp detail shows for each drug: the daily amount and the comment.
  row.more = {
    daily_quantity: rxControl("daily_quantity", line.daily_quantity, "1日の量", {type: "number", inputMode: "decimal"}),
    quantity_unit: rxControl("quantity_unit", line.quantity_unit, "1日の量の単位"),
    comment: rxControl("comment", line.comment, "コメント（200字まで）"),
  };
  row.append(el("th", null, "rx-c-no", {scope: "rowgroup"}),
    el("td", null, "rx-c-name", el("div", null, "rx-name", marks, name), drugPicker(row, name, line)),
    el("td", null, "rx-c-qty", el("div", null, "rx-cell", dose, was)),
    el("td", null, "rx-c-usage rx-join", {"aria-hidden": "true"}),
    el("td", null, "rx-c-total", totalBox),
    el("td", null, "rx-c-prep", prep),
    el("td", null, "rx-c-kind"), el("td", null, "rx-c-period"),
    el("td", null, "rx-c-op", op));
  row.op = op;
  row.inputs = {drug_name: name, dose, total_quantity: total, total_unit: totalUnit};
  row.parts = {marks, was, auto, totalBox, prep};
  return row;
}
// What a drug row contributes to its line; the rp adds what it shares.
function rxDrugValues(row) {
  const value = input => String(input.value ?? "").trim();
  const {drug_name, dose} = row.inputs;
  const line = {drug_name: value(drug_name), dose: value(dose),
    daily_quantity: rxNumber(row.more.daily_quantity.value), quantity_unit: value(row.more.quantity_unit),
    comment: value(row.more.comment), one_pack: row.line.one_pack === true || null, mixing: row.line.mixing === true || null,
    mix_no: Number.isInteger(row.line.mix_no) ? row.line.mix_no : null,
    pack_exclusion: row.line.pack_exclusion || "", pack_exclusion_note: row.line.pack_exclusion_note || "",
    code_system: null, drug_code: null};
  if (row.dataset.code && row.dataset.name === line.drug_name) {line.code_system = row.dataset.system; line.drug_code = row.dataset.code;}
  return line;
}
