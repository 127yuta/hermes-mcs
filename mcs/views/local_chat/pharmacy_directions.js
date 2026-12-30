"use strict";
// The current prescription's 111 and 181 records. A search term, even a local
// shortcut, never becomes a direction until the user selects an official entry.
const RX_EP_DUMMY = "0X0XXXXXXXXX0000";
const RX_EP_EDITION = "20251101";
const rxUsageKey = value => value.normalize("NFKC").toUpperCase().replace(/\s+/g, "");
const rxUsageNumber = value => /^[0-9０-９]{1,3}$/.test(value) ? Number(rxUsageKey(value)) : 0;
function rxDirectionMasterMatches(line, entry) {
  const dir = line.direction;
  return Boolean(dir?.edition === RX_EP_EDITION && dir.code && dir.code !== RX_EP_DUMMY &&
    entry?.code === dir.code && entry.name === line.usage);
}
function rxDirectionFormConflict(entry, form) {
  return Boolean(form && entry?.forms?.length && !entry.forms.includes(form));
}
function rxDirectionCountConflict(entry, count) {
  return count != null && count !== "" &&
    Boolean(entry?.per_day && Number(count) !== entry.per_day || entry?.variable || entry?.as_needed);
}
function rxDirectionFormWarning(editing) {
  return "用法と剤形が一致しません。" + (editing ? "用法か剤形を選び直してください。" : "原本を確認してください。");
}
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
  const retry = el("button", "再検索", "text-button rx-usage-retry", {type: "button", hidden: true});
  usage.setAttribute("aria-controls", id);
  let timer, request, active = -1, composing = false, serial = 0;
  const close = () => {
    serial++;
    if (timer) clearTimeout(timer);
    timer = null;
    if (request) status.textContent = "";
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
  const lookup = async (enter = false, expected = null) => {
    close();
    const scope = usage.closest("form")?.usageSearchScope?.();
    const ofForm = form.value, generation = serial;
    let draft = usage.value;
    const current = () => generation === serial && usage.isConnected && usage.value === draft && ofForm === form.value &&
      (!scope || scope());
    if (composing || !current()) return;
    const options = [];
    const append = (label, hint, run, type = "") => {
      const item = el("div", null, ("rx-usage-choice " + type).trim(),
        {role: "option", id: id + "-" + options.length, "aria-selected": "false"},
        el("span", label, "rx-usage-text"), hint && el("small", hint));
      item.onmousedown = event => event.preventDefault();
      if (!run) item.setAttribute("aria-disabled", "true");
      item.onclick = () => {if (run && current()) {close(); return run();}};
      options.push(item);
      return item;
    };
    const shortcut = item => append(item.number + "　" + item.text, "正式用法を検索",
      () => lookup(true, item), "rx-usage-shortcut");
    const read = async q => {
      const data = await api("hc/pharmacy/usage-candidates", {q, master: "1", form: ofForm || undefined},
        {signal: request.signal});
      if (data.master?.edition !== RX_EP_EDITION || !Array.isArray(data.master.items) || !Array.isArray(data.items) ||
          !data.master.items.every(entry => /^[0-9A-Z]{16}$/.test(entry.code) && entry.code !== RX_EP_DUMMY &&
            entry.name?.trim() && Array.isArray(entry.forms) && entry.forms.length)) {
        throw new Error();
      }
      return data;
    };
    request = new AbortController();
    retry.hidden = true;
    status.textContent = "用法を検索しています…";
    try {
      // Recheck a displayed shortcut: its number may have been removed or
      // reassigned. Keep the original input until both searches succeed.
      let query = expected ? String(expected.number) : draft.trim();
      let data = await read(query);
      if (!current()) return;
      const number = rxUsageNumber(query);
      const numbers = data.items.filter(item => item.active !== false && item.active !== 0);
      const matches = number ? numbers.filter(item => item.number === number) : [];
      const exact = matches.length === 1 ? matches[0] : null;
      if (expected && (!exact || exact.text !== expected.text)) {
        retry.hidden = false;
        status.textContent = "番号の登録が変わりました。再検索してください。";
        return;
      }
      const preset = enter ? exact : null;
      if (preset) {
        query = preset.text;
        data = await read(query);
        if (!current()) return;
      } else if (exact) shortcut(exact).dataset.shortcut = String(number);

      const key = rxUsageKey(query);
      const exactCode = /^[0-9A-Z]{16}$/.test(key);
      const entries = data.master.items;
      const candidates = entries.filter(entry => exactCode ? entry.code === key : preset && rxUsageKey(entry.name) === key);
      const direct = candidates.length === 1 && candidates[0];
      // A shortcut chosen via kana or a partial word is only a new search.
      const confirm = enter && (!preset || rxUsageNumber(draft.trim()) === preset.number);
      if (confirm && ofForm && direct && direct.forms.includes(ofForm)) {
        close();
        choose(direct, preset?.number);
        return;
      }
      const compatible = entries.some(entry => !ofForm || entry.forms.includes(ofForm));
      if (preset && compatible) {
        usage.value = draft = query;
        rxNotify(usage, {byStaff: true});
      }
      for (const entry of entries) {
        const mismatch = ofForm && !entry.forms.includes(ofForm);
        const forms = ofForm && !mismatch ? RX_EP_FORMS[ofForm] :
          entry.forms.map(value => RX_EP_FORMS[value]).join("・");
        const hint = [mismatch && "剤形が異なります", forms, rxUsageHints(entry), entry.code].filter(Boolean).join("　");
        const pick = () => choose(entry, preset?.number);
        const option = append(entry.name, hint, mismatch ? null : pick);
        if (ofForm && entry === direct && !mismatch && exactCode) option.dataset.usageCode = entry.code;
      }
      if (!preset && !exact && !exactCode) {
        for (const item of numbers.filter(item => rxUsageKey(item.text) !== key).slice(0, query ? 4 : 20)) shortcut(item);
      }
      if (query && query === draft.trim() && !exactCode && !/^[0-9]+$/.test(key) && data.master.listed === false) {
        append("該当なし・原文を使用", query, () => choose({code: RX_EP_DUMMY, name: query}), "rx-usage-other");
      }
      menu.replaceChildren(...options);
      usage.setAttribute("aria-expanded", String(options.length > 0));
      const message = !preset && number && !exact ? "一致する番号がありません。" :
        !entries.length && (!exact || preset) ? "該当する正式用法がありません。" :
        entries.length && !compatible ? "剤形が異なります。用法か剤形を確認してください。" :
        candidates.length > 1 ? "候補が複数あります。コードを確認して選んでください。" : "";
      status.textContent = [preset && "番号 " + preset.number, message].filter(Boolean).join("　");
    } catch {
      if (current()) {
        retry.hidden = false;
        status.textContent = "用法を取得できません。↓キーで再検索できます。";
      }
    } finally {
      if (generation === serial) request = null;
    }
  };
  const edit = () => {
    close();
    retry.hidden = true;
    if (composing) return;
    const value = usage.value;
    if (!value.trim()) return;
    timer = setTimeout(() => {
      timer = null;
      if (usage.isConnected && usage.value === value) lookup();
    }, 150);
  };
  retry.onclick = () => {usage.focus(); return lookup();};
  usage.addEventListener("compositionstart", () => {composing = true; close(); retry.hidden = true;});
  usage.addEventListener("compositionend", () => {composing = false; edit();});
  usage.addEventListener("input", event => {if (!event?.rxFilled && !event?.isComposing) edit();});
  usage.addEventListener("blur", close);
  form.addEventListener("input", close);
  usage.addEventListener("keydown", event => {
    if (rxEditingKey(event)) return;
    if (composing) {event.stopPropagation(); return;}
    if (event.ctrlKey || event.metaKey || event.altKey || event.shiftKey && event.key !== "Tab") return;
    const shown = menu.children;
    if (event.key === "Escape" && (shown.length || timer || request)) {
      event.preventDefault(); event.stopPropagation(); close();
    } else if (event.key === "Tab") close();
    else if (["ArrowDown", "ArrowUp"].includes(event.key)) {
      event.preventDefault();
      const down = event.key === "ArrowDown";
      if (!shown.length) {lookup(); return;}
      select(active < 0 ? (down ? 0 : shown.length - 1) : (active + (down ? 1 : -1) + shown.length) % shown.length);
    } else if (event.key === "Enter") {
      if (!shown.length && usage.dataset.code) return;
      event.preventDefault(); event.stopPropagation();
      if (event.repeat) return;
      if (!shown.length) {lookup(true); return;}
      const key = rxUsageKey(usage.value);
      if (active >= 0) shown[active].onclick();
      else if (/^[0-9]{1,3}$/.test(key) && Number(shown[0].dataset.shortcut) === Number(key)) shown[0].onclick();
      else if (/^[0-9A-Z]{16}$/.test(key)) {
        const match = [...shown].find(option => option.dataset.usageCode === key);
        match?.onclick();
      }
    }
  });
  return {menu, close, retry, choosing: () => Boolean(composing || timer || request || menu.children.length)};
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
    summary.textContent = all.length ? all.map(rxSupplementText).join(" ／ ") : "補足";
    summary.setAttribute("aria-label", label + " 用法補足 " + (all.length ? summary.textContent : "なし"));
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

function rxDirectionFields(first, {form, perDay, id, next, periodChanged, hasOneDrug}) {
  const dir = first.direction;
  const entry = first.direction_master;
  const official = rxDirectionMasterMatches(first, entry) && Array.isArray(entry.forms) && entry.forms.length > 0;
  let selected = dir?.code ? {...(official ? entry : {}), code: dir.code, name: first.usage, edition: dir.edition} : null;
  // Only a pick in this list applies to these rows. A copied direction carries no such choice.
  let chosenFor = null;
  let selectedForm = form.value;
  let cleared = null;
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
  const shortcut = el("span", "", "rx-usage-number");
  const countConflict = () => rxDirectionCountConflict(selected, perDay.value);
  const countProblem = () => {
    if (countConflict()) return RX_EP_ERRORS.per_day;
    if (selected?.specify_count && !(Number(perDay.value) >= 11)) {
      return "○回の用法には11〜99回を記入します。1〜10回は回数別の用法を選んでください。";
    }
    return perDay.validity?.valid === false ? "1日の回数は1〜99の整数で入力してください。" : "";
  };
  // Keep each standalone 181 count attached to its own input (_declared_counts).
  const conflictingSupplements = (readCount = 0, matchesDose = null) => {
    const declared = [];
    supplements.fields.forEach(({kind, input}, index) => {
      if (kind.value !== "5") return;
      const match = rxUsageKey(input.value).match(/^(1日|毎日)?(\d{1,2})回[。.]?$/);
      if (match && (match[1] || selected?.specify_count)) declared.push({input, index, value: Number(match[2])});
    });
    if (!declared.length) return [];
    const shared = !readCount && !hasOneDrug();
    // A new usage can itself be the field that disagrees with the scan.
    const expected = readCount || selected?.per_day || Number(perDay.value);
    let matches = value => value === expected;
    // When an unlisted 111 omits the count, check each 181 against one drug's
    // validated dose. Never use that comparison to fill in the frequency.
    if (!expected && (!selected || selected.code === RX_EP_DUMMY)) {
      if (!shared && matchesDose) matches = matchesDose;
      else {
        const counts = new Set(declared.map(item => item.value).filter(Boolean));
        matches = () => counts.size === 1;
      }
    }
    return declared.filter(item => !item.value || !matches(item.value)).map(({input, index}) =>
      ({input, shared, text: "補足" + (index + 1) + "の回数を確認してください。"}));
  };
  const hint = () => {
    const item = selected;
    const conflict = rxDirectionFormConflict(item, form.value);
    const text = !item ? "" : item.code === RX_EP_DUMMY ? "マスタ外" : item.code;
    usage.dataset.code = item?.code || "";
    code.textContent = text;
    if (shortcut.textContent) usage.setAttribute("aria-description", shortcut.textContent);
    else usage.removeAttribute("aria-description");
    warn.textContent = conflict ? rxDirectionFormWarning(true) :
      countConflict() ? "用法と1日の回数を確認してください。" : "";
    status.textContent = "";
    perDay.readOnly = fixed;
  };
  const clear = () => {
    if (!selected) return;
    linkedCount = null;
    selected = null;
    shortcut.textContent = "";
    chosenFor = null;
    if (fixed) perDay.value = "";
    fixed = false;
    hint();
  };
  const choose = (entry, number) => {
    cleared = null;
    shortcut.textContent = number ? "番号 " + number : "";
    const hadFixed = fixed;
    selected = {...entry, edition: RX_EP_EDITION};
    selectedForm = form.value;
    chosenFor = entry.code === RX_EP_DUMMY ? null : new WeakSet(usage.closest(".rx-rp")?.querySelectorAll(".rx-drug"));
    usage.value = entry.name;
    fixed = hadFixed ? Boolean(entry.per_day) : canFix(entry);
    if (fixed || hadFixed) perDay.value = String(entry.per_day || "");
    const required = supplements.required(entry);
    if (required && entry.specify_count && !perDay.value) {
      linkedCount = required;
      required.addEventListener("input", () => {if (linkedCount === required) linkedCount = null;});
    }
    hint();
    const focus = countConflict() || entry.specify_count ? perDay : required;
    rxNotify(usage, {byStaff: true});
    if (!form.value || rxDirectionFormConflict(entry, form.value)) form.focus();
    else if (focus) {revealEditorField(focus); focus.focus();}
    else next();
  };
  perDay.addEventListener("input", () => {
    if (!fixed && canFix(selected)) {
      fixed = true;
      perDay.value = String(selected.per_day);
      perDay.readOnly = true;
    }
    if (linkedCount && supplements.fields.some(field => field.kind.value === "5" && field.input === linkedCount)) {
      linkedCount.value = perDay.value ? "1日" + perDay.value + "回" : "";
      supplements.refresh();
    }
    hint();
  });
  const picker = rxUsageSearch(usage, form, choose, status, id);
  let composing = false;
  const edited = () => {
    cleared = null;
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
  // Keep known form conflicts visible. Free text and unverified codes need a
  // new choice when the form changes, including when a draft sets it directly.
  // Returning to the original form restores cleared original text unless it was edited.
  // A code that could not be verified against the current master is never restored.
  const checkForm = () => {
    if (selected && selectedForm !== form.value && !selected.forms?.length) {
      if (selected.code === RX_EP_DUMMY) cleared = {selected, form: selectedForm, shortcut: shortcut.textContent};
      clear();
    } else if (!composing && !selected && cleared && form.value === cleared.form && usage.value === cleared.selected.name) {
      selected = cleared.selected;
      shortcut.textContent = cleared.shortcut;
      fixed = canFix(selected);
      if (fixed) perDay.value = String(selected.per_day);
      cleared = null;
      hint();
    }
    selectedForm = form.value;
  };
  form.addEventListener("input", () => {
    checkForm();
    hint();
    picker.retry.hidden = Boolean(selected || !usage.value.trim());
    if (!picker.retry.hidden) status.textContent = "剤形を変更しました。用法を再検索してください。";
  });
  const box = el("div", null, "rx-usage-picker", el("div", null, "rx-usage-box", shortcut, usage, picker.menu), status, picker.retry, warn);
  const direction = () => ({
    form: form.value, form_name: "", code: selected && usage.value === selected.name ? selected.code : "",
    edition: selected?.edition || RX_EP_EDITION, supplements: supplements.values(),
  });
  hint();
  return {usage, box, code, supplements, close: picker.close, direction, selected: () => selected,
    composing: () => composing, choosing: picker.choosing, countProblem, conflictingSupplements, checkForm,
    chosenFor: row => chosenFor?.has(row) && usage.value === selected.name && selected.forms?.includes(form.value),
    save: () => ({selected, fixed, selectedForm, cleared}), restore: state => {
      chosenFor = null;
      shortcut.textContent = "";
      selected = state.selected;
      fixed = state.fixed;
      selectedForm = state.selectedForm ?? form.value;
      cleared = state.cleared ?? null;
      checkForm();
      hint();
    }};
}
