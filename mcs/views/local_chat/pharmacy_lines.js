"use strict";
// A prescription line owns its own reads. Saved or hand-edited values remain under the operator's control.
const RX_LINE = [["drug_name", "薬剤名（必須）"], ["dose", "用量"], ["usage", "用法"], ["days", "日数", "number"], ["started_on", "服用開始日", "date"], ["ended_on", "服用終了日", "date"]];
const RX_LINE_KINDS = {regular: "毎日使う薬", prn: "頓用", topical: "外用", injection: "注射", other: "その他"};
const RX_TIMINGS = {morning: "朝", noon: "昼", evening: "夕", bedtime: "眠前", waking: "起床時"};
const RX_INPUT = {
  drug_name: {maxLength: 100, required: true}, dose: {maxLength: 60}, usage: {maxLength: 100}, comment: {maxLength: 200},
  days: {min: "1", max: "365"}, per_day: {min: "1", max: "24"},
  daily_quantity: {min: "0", step: "any"}, quantity_unit: {maxLength: 10}, interval_days: {min: "1", max: "31"},
};
function rxField(spec, source) {
  const [key] = spec, wrap = field(spec, source[key], "rx-line");
  const input = wrap.querySelector(`[name="${key}"]`);
  Object.assign(input, RX_INPUT[key] || {});
  return wrap;
}

function drugPicker(row, name, line) {
  const current = el("p", "", "rx-code hc-quiet", {role: "status"});
  const choices = el("div", null, "rx-choices", {id: name.id + "-choices", role: "listbox", "aria-label": "薬剤の候補"});
  const search = el("button", "マスターから選ぶ", "text-button", {type: "button"});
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
    current.textContent = rxAdoptedState(row.dataset.code, row.dataset.adopted);
  };
  const select = item => {
    row.dataset.code = item.code || "";
    row.dataset.system = item.code_system || "";
    row.dataset.name = item.name || "";
    // Only a candidate from the ledger-aware search knows whether the office adopted it.
    row.dataset.adopted = item.adopted === true ? "1" : item.adopted === false ? "0" : "";
    close();
  };
  select({code: line.drug_code, code_system: line.code_system, name: line.drug_name});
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
          name.dispatchEvent(new Event("input", {bubbles: true}));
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
    if (row.dataset.code && name.value.trim() !== row.dataset.name) select({});
    else close();
    if (composing || event?.isComposing || !name.value.trim() || row.dataset.code) return;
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
    } else if (event.key === "Enter" && options.length) {
      event.preventDefault();
      if (active >= 0) options[active].click();
      else close();
    } else if (event.key === "Tab" && (options.length || timer || pending)) {
      // Tab moves on without choosing: the typed name stays as free input.
      close();
    }
  });
  search.onclick = () => {name.focus(); return lookup();};
  row.closeDrugPicker = close;
  return el("div", null, "rx-search", search, current, choices);
}

function rxInstructions(line) {
  const group = el("fieldset", null, "rx-instructions", el("legend", "薬剤ごとの指示"));
  for (const [key, label] of [["one_pack", "一包化"], ["mixing", "混合"]]) {
    const check = el("input", null, "", {name: key, type: "checkbox", checked: !!line[key]});
    group.append(el("label", null, "rx-timing", check, el("span", label)));
  }
  group.append(rxField(["comment", "コメント（200字まで）"], line));
  return group;
}

function rxStructuredRow(line) {
  const group = el("fieldset", null, "rx-structured", el("legend", "用法の内訳"));
  const times = el("fieldset", null, "rx-timings", el("legend", "服用の時点"));
  for (const [key, label] of Object.entries(RX_TIMINGS)) {
    const box = el("input", null, "", {type: "checkbox", name: "timing-" + key, checked: (line.timings || []).includes(key)});
    times.append(el("label", null, "rx-timing", box, el("span", label)));
  }
  group.append(times,
    rxField(["per_day", "1日の回数", "number"], line), rxField(["daily_quantity", "1日の量", "number"], line),
    rxField(["quantity_unit", "単位"], line), rxField(["interval_days", "間隔（日）", "number"], line),
    el("input", null, "", {name: "usage_read", type: "hidden", value: line.usage_read || ""}));
  return group;
}

const rxInput = (row, key) => row.querySelector(`[name="${key}"]`);
function rxPeriod(row) {
  const [start, days, end, kind] = ["started_on", "days", "ended_on", "line_kind"].map(key => rxInput(row, key));
  const note = row.querySelector(".rx-period-note");
  const badge = row.querySelector(".rx-auto-end");
  const showBadge = on => {if (badge) badge.hidden = !on;};
  let derived = false, token = 0;
  const update = async (onlyDerived = false) => {
    if (end.validity?.badInput || (onlyDerived && end.value && !derived)) return;
    const turn = ++token;
    if (derived) end.value = "";
    derived = false;
    showBadge(false);
    note.textContent = "";
    if (end.value) {
      note.textContent = "終了日はそのままです。開始日と日数に合っているか確認してください。";
      return;
    }
    if (["prn", "topical", "injection"].includes(kind.value) || !start.value || !days.value || !days.validity.valid) return;
    const input = {started_on: start.value, days: days.value};
    try {
      const data = await api("hc/pharmacy/period-end", input);
      if (!row.isConnected || turn !== token || end.value || end.validity?.badInput || start.value !== input.started_on || days.value !== input.days) return;
      if (!data.ended_on) throw new Error();
      end.value = data.ended_on;
      derived = true;
      showBadge(true);
      note.textContent = "開始日を1日目として終了日を入力しました。";
      row.dispatchEvent(new Event("input", {bubbles: true}));
    } catch {
      if (turn === token) note.textContent = "終了日を計算できませんでした。入力内容を確認するか、日付を直接入力してください。";
    }
  };
  end.addEventListener("input", () => {token++; derived = false; showBadge(false); note.textContent = "";});
  for (const input of [start, days, kind]) input.addEventListener("input", () => {row.periodRead = update();});
  return update;
}

function rxUsage(row, line, group, updatePeriod) {
  const field = key => rxInput(row, key);
  const dose = field("dose"), usage = field("usage"), source = field("usage_read");
  const message = el("p", "", "hc-quiet rx-unread", {role: "status"});
  const inputs = ["line_kind", "per_day", "daily_quantity", "quantity_unit", "interval_days"].map(field);
  const times = Object.keys(RX_TIMINGS).map(key => field("timing-" + key));
  const automatic = new Set(), manual = new Set();
  let token = 0, last = {dose: dose.value.trim(), usage: usage.value.trim()};
  // An operator's choice of times, or a quantity together with its unit, is one decision.
  const related = input => times.includes(input) ? times :
    ["daily_quantity", "quantity_unit"].includes(input.name) ? [field("daily_quantity"), field("quantity_unit")] : [input];
  const protect = input => {
    for (const other of related(input)) {automatic.delete(other); manual.add(other);}
  };
  for (const input of [...inputs, ...times]) {
    if (times.includes(input) ? input.checked : input.value) {
      if (line.usage_read === "rule") automatic.add(input);
      else protect(input);
    }
    input.addEventListener("input", () => {
      protect(input);
      source.value = "manual";
    });
  }
  const invalidate = () => {
    token++; last = null;
    for (const input of automatic) {
      if (times.includes(input)) input.checked = false;
      else input.value = "";
    }
    automatic.clear();
    row.syncExclusion?.();
    source.value = manual.size ? "manual" : "";
    message.textContent = manual.size ? "手入力の内訳を残しています。用法と照らし合わせてください。" : "";
  };
  const read = async values => {
    const turn = ++token;
    message.textContent = "用法の内訳を確認しています…";
    try {
      // Dosing text belongs in the CSRF-protected request body, never in a query string.
      const {ok, data} = await csrfPost("api/hc/pharmacy/usage.preview", values, hc.csrf);
      if (!row.isConnected || turn !== token) return;
      if (!ok || !data.read) throw new Error();
      const read = data.read;
      for (const input of inputs) {
        const value = read[input.name];
        if (!manual.has(input) && !input.value && value != null && value !== "") {
          input.value = value; automatic.add(input);
        }
      }
      for (const input of times) {
        if (!manual.has(input) && read.timings.includes(input.name.slice(7))) {
          input.checked = true; automatic.add(input);
        }
      }
      source.value = manual.size ? "manual" : automatic.size ? "rule" : "";
      const parts = [];
      if (automatic.size) parts.push("読み取った内訳を確認してください。");
      if (manual.size) parts.push("手入力の内訳を残しています。");
      if (read.unread?.length) parts.push(`読めなかった部分　${read.unread.join("、")}`);
      message.textContent = parts.join(" ");
      if (automatic.has(field("line_kind"))) row.periodRead = updatePeriod(true);
      row.syncExclusion?.();
      row.dispatchEvent(new Event("input", {bubbles: true}));
    } catch {
      if (turn !== token) return;
      last = null;
      message.textContent = "用法を読み取れませんでした。入力を確かめて内訳を記入してください。";
    }
  };
  const sync = () => {
    const values = {dose: dose.value.trim(), usage: usage.value.trim()};
    if ((!values.dose && !values.usage) || (values.dose === last?.dose && values.usage === last?.usage)) return;
    last = values;
    row.usageRead = read(values);
  };
  for (const input of [dose, usage]) {
    input.addEventListener("input", invalidate);
    input.addEventListener("blur", sync);
  }
  row.settleReads = async () => {
    sync();
    await row.usageRead;
    await row.periodRead;
  };
  row.restartReads = () => {
    // A delete can discard an in-flight read. After an undo, read again from the settled values.
    last = null;
    sync();
  };
  group.append(message);
}

const RX_EXCLUDED_KINDS = ["prn", "topical", "injection"];
function rxLineRow(line = {}, onRemove = node => node.remove()) {
  // One drug is one compact row: the columns carry the reading order of a prescription.
  // Everything beyond the columns keeps its place in the per-row detail, so the row stays one line tall.
  const row = el("fieldset", null, "rx-line"), group = rxStructuredRow(line);
  const legend = el("legend", "薬剤", "rx-line-no");
  const labels = RX_LINE.map(spec => rxField(spec, line));
  const [nameField, doseField, usageField, daysField, startField, endField] = labels;
  const kindField = rxField(["line_kind", "区分", "select", {"": "未設定", ...RX_LINE_KINDS}], line);
  const picker = drugPicker(row, rxInput(nameField, "drug_name"), line);
  const badge = el("span", "自動", "rx-auto-end", {hidden: true});
  const endCell = el("div", null, "rx-cell rx-cell-end", endField, badge);
  const detail = el("div", null, "rx-line-detail", {hidden: true});
  const toggle = el("button", "詳細", "text-button rx-detail-toggle", {type: "button", "aria-expanded": "false"});
  const remove = el("button", "削除", "text-button rx-line-remove", {type: "button", onclick: () => onRemove(row)});
  const state = el("p", "", "rx-line-state", {role: "status"});
  const note = el("p", "", "hc-quiet rx-period-note", {role: "status"});
  const syncExclusion = () => {
    const excluded = RX_EXCLUDED_KINDS.includes(rxInput(row, "line_kind").value);
    const classes = row.className.split(" ").filter(item => item && item !== "rx-excluded");
    if (excluded) classes.push("rx-excluded");
    row.className = classes.join(" ");
    state.textContent = excluded ? "頓服・外用・注射は、薬が切れる見込み日の計算に入りません。" : "";
  };
  const hasDetail = (line.timings || []).length || line.per_day || line.daily_quantity || line.interval_days ||
    (line.comment || "").trim() || line.one_pack || line.mixing;
  toggle.onclick = () => {
    const open = detail.hidden;
    detail.hidden = !open;
    toggle.setAttribute("aria-expanded", String(open));
    toggle.textContent = open ? "詳細を閉じる" : "詳細";
  };
  detail.reveal = () => { if (detail.hidden) toggle.onclick(); };
  if (hasDetail) toggle.onclick();
  const main = el("div", null, "rx-line-main",
    el("div", null, "rx-cell rx-cell-drug", nameField, picker),
    el("div", null, "rx-cell", doseField), el("div", null, "rx-cell", usageField),
    el("div", null, "rx-cell", kindField), el("div", null, "rx-cell rx-cell-days", daysField),
    el("div", null, "rx-cell", startField), endCell,
    el("div", null, "rx-cell rx-cell-tools", toggle, remove));
  detail.append(group, rxInstructions(line), note);
  row.append(legend, main, state, detail);
  rxInput(row, "line_kind").addEventListener("input", syncExclusion);
  row.syncExclusion = syncExclusion;
  syncExclusion();
  const updatePeriod = rxPeriod(row);
  rxUsage(row, line, group, updatePeriod);
  row.refreshPeriod = () => {row.periodRead = updatePeriod();};
  return row;
}
function rxLines(form) {
  return [...form.querySelectorAll(".rx-line")].map(row => {
    const value = name => String(rxInput(row, name).value ?? "").trim();
    const line = {drug_name: value("drug_name"), dose: value("dose"), usage: value("usage"), days: value("days") ? Number(value("days")) : null,
      line_kind: value("line_kind"),
      timings: [...row.querySelectorAll(".rx-timings input:checked")].map(check => check.name.replace("timing-", "")),
      per_day: value("per_day") ? Number(value("per_day")) : null,
      daily_quantity: value("daily_quantity") ? Number(value("daily_quantity")) : null,
      quantity_unit: value("quantity_unit"), interval_days: value("interval_days") ? Number(value("interval_days")) : null,
      usage_read: value("usage_read"), comment: value("comment"),
      one_pack: rxInput(row, "one_pack").checked || null, mixing: rxInput(row, "mixing").checked || null,
      started_on: value("started_on") || null, ended_on: value("ended_on") || null};
    if (row.dataset.code && row.dataset.name === line.drug_name) {line.code_system = row.dataset.system; line.drug_code = row.dataset.code;}
    return line;
  });
}
