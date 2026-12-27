"use strict";
// The current prescription's 111 and 181 records. A search term, even a local
// shortcut, never becomes a direction until the user selects an official entry.
const RX_EP_DUMMY = "0X0XXXXXXXXX0000";
const RX_EP_EDITION = "20251101";
const rxUsageKey = value => value.normalize("NFKC").toUpperCase().replace(/\s+/g, "");
function rxExtraLabels(entry) {
  if (!entry) return [];
  const extra = [];
  if (entry.specify_count) extra.push("1日の回数");
  if (entry.condition) extra.push("使用条件");
  if (entry.clock) extra.push("時刻");
  if (entry.timing) extra.push("使用時点");
  if (entry.interval) extra.push("間隔");
  if (entry.guide && !extra.length) extra.push("追加指示");
  return extra;
}
function rxUsageHints(entry) {
  const hints = rxExtraLabels(entry);
  if (entry.site >= 2) hints.push(entry.site === 2 ? "左右・両側" : "部位");
  return hints.join("・");
}

// An ordinary and an unsupported usage travel through the same listbox. The latter
// requires its own explicit choice after a successful master search.
function rxUsageSearch(usage, form, choose, status, id) {
  const menu = el("div", null, "rx-usage-choices", {id, role: "listbox", "aria-label": "用法の候補"});
  usage.setAttribute("aria-controls", id);
  let timer, request, active = -1, composing = false, serial = 0;
  const close = () => {
    serial++;
    if (timer) clearTimeout(timer);
    timer = null;
    request?.abort();
    request = null;
    active = -1;
    menu.replaceChildren();
    usage.removeAttribute("aria-activedescendant");
    usage.setAttribute("aria-expanded", "false");
  };
  const select = index => {
    const options = menu.children;
    if (!options[index]) return;
    options[active]?.setAttribute("aria-selected", "false");
    active = index;
    options[active].setAttribute("aria-selected", "true");
    usage.setAttribute("aria-activedescendant", options[active].id);
    options[active].scrollIntoView?.({block: "nearest"});
  };
  const lookup = async (enter = false) => {
    close();
    const query = usage.value.trim(), key = rxUsageKey(query), ofForm = form.value, generation = serial;
    const current = () => generation === serial && usage.isConnected && usage.value.trim() === query && ofForm === form.value;
    const numeric = /^[0-9]{1,3}$/.test(key);
    const exactCode = /^[0-9A-Z]{16}$/.test(key);
    const options = [];
    const append = (label, hint, run, type = "") => {
      const item = el("div", null, ("rx-usage-choice " + type).trim(),
        {role: "option", id: id + "-" + options.length, "aria-selected": "false"},
        el("span", label, "rx-usage-text"), hint && el("small", hint));
      item.onmousedown = event => event.preventDefault();
      item.onclick = () => {if (current()) {close(); return run();}};
      options.push(item);
      return item;
    };
    const shortcut = item => append(item.number + "　" + item.text, "候補を検索", () => {
      usage.value = item.text;
      rxNotify(usage, {byStaff: true});
      return lookup();
    }, "rx-usage-shortcut");
    request = new AbortController();
    try {
      const data = await api("hc/pharmacy/usage-candidates", {q: query, master: "1", form: ofForm || undefined},
        {signal: request.signal});
      if (!current()) return;
      if (data.master?.edition !== RX_EP_EDITION || !Array.isArray(data.master.items)) throw new Error();
      const numbers = data.items || [];
      const exactNumber = numeric && numbers.find(item => item.number === Number(key));
      if (exactNumber) shortcut(exactNumber).dataset.shortcut = String(exactNumber.number);
      const entries = data.master.items;
      for (const entry of entries) {
        const mismatch = ofForm && entry.forms?.length && !entry.forms.includes(ofForm);
        const hint = [mismatch && "剤形が異なります", rxUsageHints(entry), entry.code].filter(Boolean).join("　");
        append(entry.name, hint, () => choose(entry)).dataset.usageCode = entry.code;
      }
      if (!exactNumber && !exactCode) {
        for (const item of numbers.filter(item => rxUsageKey(item.text) !== key).slice(0, query ? 4 : 20)) shortcut(item);
      }
      if (query && !exactCode && !/^[0-9]+$/.test(key) && data.master.listed === false) {
        append("該当なし・原文を使用", query, () => choose({code: RX_EP_DUMMY, name: query}), "rx-usage-other");
      }
      menu.replaceChildren(...options);
      usage.setAttribute("aria-expanded", String(options.length > 0));
      status.textContent = options.length ? "" : "該当する用法がありません。";
      if (enter) {
        if (exactNumber || (exactCode && entries[0]?.code === key)) options[0].onclick();
        else select(0);
      }
    } catch {
      if (current()) status.textContent = "用法を取得できません。↓キーで再検索できます。";
    } finally {
      if (generation === serial) request = null;
    }
  };
  const edit = () => {
    close();
    if (composing) return;
    const value = usage.value;
    if (!value.trim()) return;
    timer = setTimeout(() => {
      timer = null;
      if (usage.isConnected && usage.value === value) lookup();
    }, 150);
  };
  usage.addEventListener("compositionstart", () => {composing = true; close();});
  usage.addEventListener("compositionend", () => {composing = false; edit();});
  usage.addEventListener("input", event => {if (!event?.rxFilled && !event?.isComposing) edit();});
  usage.addEventListener("blur", close);
  form.addEventListener("input", close);
  usage.addEventListener("keydown", event => {
    if (composing || event.isComposing || event.keyCode === 229) return;
    const shown = menu.children;
    if (event.key === "Escape" && (shown.length || timer || request)) {
      event.preventDefault(); event.stopPropagation(); close();
    } else if (event.key === "Tab") close();
    else if (["ArrowDown", "ArrowUp"].includes(event.key) && !event.altKey) {
      event.preventDefault();
      const down = event.key === "ArrowDown";
      if (!shown.length) {lookup(); return;}
      select(active < 0 ? (down ? 0 : shown.length - 1) : (active + (down ? 1 : -1) + shown.length) % shown.length);
    } else if (event.key === "Enter" && !event.altKey && !event.ctrlKey && !event.metaKey && !event.shiftKey) {
      if (!shown.length && usage.dataset.code) return;
      event.preventDefault(); event.stopPropagation();
      if (!shown.length) {lookup(true); return;}
      const key = rxUsageKey(usage.value);
      if (active >= 0) shown[active].onclick();
      else if (/^[0-9]{1,3}$/.test(key) && Number(shown[0].dataset.shortcut) === Number(key)) shown[0].onclick();
      else if (/^[0-9A-Z]{16}$/.test(key) && shown[0].dataset.usageCode === key) shown[0].onclick();
      else select(0);
    }
  });
  return {menu, close, lookup};
}

// One ordered list of 181 supplements. Blank rows remain visible until explicitly
// removed, so one missing text can never shift another instruction into its place.
function rxSupplementFields(saved, changed) {
  const summary = el("summary", "補足");
  const list = el("div", null, "rx-supplement-list");
  const plus = el("button", "補足を追加", "text-button", {type: "button"});
  const panel = el("details", null, "rx-supplements", summary, list, plus);
  const fields = [];
  const values = () => fields.map(({kind, input}) => ({kind: kind.value, text: input.value.trim()}));
  let label = "";
  const refresh = () => {
    const all = values();
    summary.textContent = all.length ? all.map(({kind, text}) => text || RX_EP_SUPPLEMENTS[kind]).join(" ／ ") : "補足";
    summary.setAttribute("aria-label", label + " 用法補足 " + (all.length || "なし"));
    fields.forEach(({kind, input, remove}, n) => {
      const prefix = label + " 補足" + (n + 1);
      kind.setAttribute("aria-label", prefix + "の種類");
      input.setAttribute("aria-label", prefix + " " + RX_EP_SUPPLEMENTS[kind.value]);
      remove.setAttribute("aria-label", prefix + "を外す");
    });
    plus.disabled = fields.length >= 99;
  };
  const add = (value = {}, hint = "") => {
    const kind = rxSelect("supplement_kind", RX_EP_SUPPLEMENTS, value.kind || "5");
    const input = rxControl("supplement_text", value.text, "補足", {placeholder: hint || "指示", maxLength: 150});
    const remove = el("button", "外す", "text-button", {type: "button"});
    const row = el("div", null, "rx-supplement-line", kind, input, remove);
    const field = {kind, input, remove};
    fields.push(field);
    list.append(row);
    kind.addEventListener("input", () => {input.placeholder = "指示"; refresh(); changed();});
    input.addEventListener("input", refresh);
    remove.onclick = () => {
      const next = fields.indexOf(field);
      fields.splice(next, 1);
      row.remove();
      refresh();
      changed();
      rxNotify(plus, {byStaff: true});
      (fields[next]?.kind || plus).focus();
    };
    return input;
  };
  for (const item of saved || []) add(item);
  plus.onclick = () => {
    if (fields.length >= 99) return;
    const input = add();
    refresh();
    rxNotify(plus, {byStaff: true});
    input.focus();
  };
  refresh();
  const required = entry => {
    const needs = rxExtraLabels(entry);
    const slots = [];
    if (needs.length && !fields.some(field => field.kind.value === "5") && fields.length < 99) {
      slots.push(add({kind: "5"}, entry.specify_count ? "例　1日11回" : needs.join("・")));
    }
    if (entry.site >= 2 && !fields.some(field => field.kind.value === "6") && fields.length < 99) {
      slots.push(add({kind: "6"}, entry.site === 2 ? "左・右・両側を含む部位" : "部位"));
    }
    refresh();
    if (fields.length) panel.open = true;
    return slots[0];
  };
  const relabel = prefix => {label = prefix; refresh();};
  const at = name => {
    const [key, pos] = name.split(".");
    if (["supplements", "single", "site_mismatch"].includes(key)) return fields[Number(pos) - 1]?.input || plus;
    return fields.find(field => field.kind.value === (key === "extra" ? "5" : "6"))?.input || plus;
  };
  const replace = items => {
    list.replaceChildren();
    fields.length = 0;
    for (const item of items) add(item);
    refresh();
  };
  return {panel, fields, values, required, relabel, at, refresh, replace};
}

function rxDirectionFields(first, {form, perDay, id, next, periodChanged}) {
  const dir = first.direction;
  const entry = first.direction_master;
  const official = dir?.edition === RX_EP_EDITION && entry?.code === dir.code && entry?.name === first.usage;
  let selected = dir?.code ? {...(official ? entry : {}), code: dir.code, name: first.usage, edition: dir.edition} : null;
  // Only a pick in this list applies to these rows. A copied direction carries no such choice.
  let chosenFor = null;
  // Preserve a conflicting manual count for explicit review, just as on a fresh selection.
  const canFix = item => Boolean(item?.per_day && (!perDay.value || Number(perDay.value) === item.per_day));
  let fixed = canFix(selected);
  if (fixed) perDay.value = String(selected.per_day);
  let linkedCount = null;
  const usage = rxEnter(rxControl("usage", dir ? first.usage : "", "用法", {role: "combobox", "aria-autocomplete": "list",
    "aria-expanded": "false", placeholder: "用法・かな・番号"}));
  const status = el("p", "", "rx-usage-status", {role: "status"});
  const code = el("span", "", "rx-direction-code");
  const supplements = rxSupplementFields(dir?.supplements, periodChanged);
  const warn = el("p", "", "rx-direction-warning hc-caution", {role: "status"});
  const hint = () => {
    const item = selected;
    const conflict = item?.forms?.length && form.value && !item.forms.includes(form.value);
    const text = !item ? "" : item.code === RX_EP_DUMMY ? "マスタ外" : item.code;
    usage.dataset.code = item?.code || "";
    code.textContent = text;
    warn.textContent = conflict ? "用法と剤形が一致しません。" : "";
    status.textContent = "";
    perDay.readOnly = fixed;
  };
  const clear = () => {
    if (!selected) return;
    linkedCount = null;
    selected = null;
    chosenFor = null;
    if (fixed) perDay.value = "";
    fixed = false;
    hint();
  };
  const choose = entry => {
    const hadFixed = fixed;
    selected = {...entry, edition: RX_EP_EDITION};
    chosenFor = entry.code === RX_EP_DUMMY ? null : new WeakSet(usage.closest(".rx-rp")?.querySelectorAll(".rx-drug"));
    usage.value = entry.name;
    const previous = perDay.value;
    fixed = hadFixed ? Boolean(entry.per_day) : canFix(entry);
    if (fixed || hadFixed) perDay.value = String(entry.per_day || "");
    const required = supplements.required(entry);
    if (required && entry.specify_count && !perDay.value) {
      linkedCount = required;
      required.addEventListener("input", () => {if (linkedCount === required) linkedCount = null;});
    }
    hint();
    const badCount = !fixed && previous && (entry.per_day || entry.variable || entry.as_needed);
    if (badCount) warn.textContent = "1日の回数を確認してください。";
    const focus = badCount ? perDay : entry.specify_count ? perDay : required;
    rxNotify(usage, {byStaff: true});
    if (!form.value || entry.forms?.length && !entry.forms.includes(form.value)) form.focus();
    else if (focus) {revealEditorField(focus); focus.focus();}
    else next();
  };
  perDay.addEventListener("input", () => {
    if (!fixed && perDay.value && canFix(selected)) {
      fixed = true;
      perDay.readOnly = true;
    }
    if (linkedCount && supplements.fields.some(field => field.kind.value === "5" && field.input === linkedCount)) {
      linkedCount.value = perDay.value ? "1日" + perDay.value + "回" : "";
      supplements.refresh();
    }
    if (warn.textContent === "1日の回数を確認してください。") warn.textContent = "";
  });
  const picker = rxUsageSearch(usage, form, choose, status, id);
  let composing = false;
  const edited = () => {
    if (usage.value !== selected?.name) clear();
    status.textContent = "";
  };
  usage.addEventListener("compositionstart", () => {composing = true;});
  usage.addEventListener("compositionend", () => {composing = false; edited();});
  usage.addEventListener("input", event => {
    if (!composing && !event?.isComposing && (!event?.rxFilled || usage.value !== selected?.name)) edited();
  });
  usage.addEventListener("blur", () => {
    if (!selected && usage.value.trim() && !status.textContent) status.textContent = "用法の候補を選んでください。";
  });
  form.addEventListener("input", hint);
  const box = el("div", null, "rx-usage-picker", el("div", null, "rx-usage-box", usage, picker.menu), status, warn);
  const direction = () => ({
    form: form.value, form_name: "", code: selected && usage.value === selected.name ? selected.code : "",
    edition: selected?.edition || RX_EP_EDITION, supplements: supplements.values(),
  });
  hint();
  return {usage, box, code, supplements, close: picker.close, direction, selected: () => selected,
    chosenFor: row => chosenFor?.has(row) && usage.value === selected.name,
    save: () => ({selected, fixed}), restore: state => {chosenFor = null; selected = state.selected; fixed = state.fixed; hint();}};
}
