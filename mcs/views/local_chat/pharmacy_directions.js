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
function rxUsageSearch(usage, form, choose, status, id, sameChoices = null) {
  const menu = el("div", null, "rx-usage-choices", {id, role: "listbox", "aria-label": "用法の候補"});
  const retry = el("button", "再検索", "text-button rx-usage-retry", {type: "button", hidden: true});
  usage.setAttribute("aria-controls", id);
  let timer, request, active = -1, composing = false, passive = false, serial = 0;
  const close = () => {
    serial++;
    passive = false;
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
    passive = false;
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
      if (data.master?.edition && data.master.edition !== RX_EP_EDITION) {
        const host = usage.closest("form");
        if (host?.dataset) host.dataset.rxMasterGen = String(Number(host.dataset.rxMasterGen || 0) + 1);
        for (const other of host?.grid?.rps?.() || []) if (other !== usage.closest(".rx-rp")) other.directions?.close?.();
      }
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
      const ambiguousName = entry => new Set(entries.filter(other => rxUsageKey(other.name) === rxUsageKey(entry.name))
        .map(other => other.code)).size > 1;
      const candidates = entries.filter(entry => exactCode ? entry.code === key : preset && rxUsageKey(entry.name) === key);
      const direct = candidates.length === 1 && candidates[0];
      // A shortcut chosen via kana or a partial word is only a new search.
      const confirm = enter && (!preset || rxUsageNumber(draft.trim()) === preset.number);
      if (confirm && ofForm && direct && direct.forms.includes(ofForm)) {
        close();
        choose(direct, preset?.number, ambiguousName(direct));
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
        const pick = () => choose(entry, preset?.number, ambiguousName(entry));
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
  const showSame = () => {
    if (composing || usage.value.trim() || !usage.isConnected || !sameChoices) return;
    const host = usage.closest("form"), scope = host?.grid?.changeScope?.() || host?.usageSearchScope?.();
    if (scope && !scope()) return;
    close();
    const ofForm = form.value, generation = serial, list = sameChoices();
    if (!list.length) return;
    const current = () => generation === serial && usage.isConnected && !usage.value.trim() && ofForm === form.value && (!scope || scope());
    const multiple = list.length > 1;
    const options = list.map((item, i) => {
      const hint = [item.rps.map(n => "剤" + n).join("・"), "この処方内", multiple && item.entry.code].filter(Boolean).join("　");
      const option = el("div", null, "rx-usage-choice rx-usage-same", {role: "option", id: id + "-" + i, "aria-selected": "false"},
        el("span", item.entry.name, "rx-usage-text"), el("small", hint));
      option.onmousedown = event => event.preventDefault();
      option.onclick = () => {
        if (!current()) return;
        const fresh = sameChoices().find(c => c.entry.code === item.entry.code && c.entry.name === item.entry.name);
        close();
        if (fresh) choose(fresh.entry);
      };
      return option;
    });
    menu.replaceChildren(...options);
    passive = true;
    usage.setAttribute("aria-expanded", "true");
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
  usage.addEventListener("focus", showSame);
  usage.addEventListener("compositionstart", () => {composing = true; close(); retry.hidden = true;});
  usage.addEventListener("compositionend", () => {composing = false; edit();});
  usage.addEventListener("input", event => {if (!event?.rxFilled && !event?.isComposing) edit();});
  usage.addEventListener("blur", close);
  form.addEventListener("input", close);
  const isChoosing = () => Boolean(composing || timer || request || (menu.children.length && (!passive || active >= 0)));
  usage.addEventListener("keydown", event => {
    if (rxEditingKey(event)) return;
    if (composing) {event.stopPropagation(); return;}
    const menuKey = (event.key === "Enter" && event.altKey && !event.ctrlKey && !event.metaKey) ||
      event.key === "ContextMenu" || (event.key === "F10" && event.shiftKey);
    const submitKey = event.key === "Enter" && (event.ctrlKey || event.metaKey);
    if (menuKey || submitKey) {
      if (isChoosing()) {event.preventDefault(); event.stopPropagation(); return;}
      if (passive && menu.children.length) close();
      return;
    }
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
  return {menu, close, retry, choosing: isChoosing};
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
      input.rxFieldName = "補足" + (n + 1);
      input.rxFieldDetail = RX_EP_SUPPLEMENTS[kind.value];
      const prefix = label + " " + input.rxFieldName;
      kind.setAttribute("aria-label", prefix + "の種類");
      input.setAttribute("aria-label", prefix + " " + input.rxFieldDetail);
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

// Passive reuse needs a complete reading of the instruction. Keep the comparison
// local to the proposal: never use the text to fill a count, time or dose.
const rxUsageHasSchedule = (() => {
  const units = [...RX_COUNTED_UNITS, "滴", "単位", "吸入", "MG", "ΜG", "G", "ML", "L"];
  const amount = "(\\d+(?:[./]\\d+)?|半)(" + units.join("|") + ")";
  const dailyDose = new RegExp("^" + amount);
  const dosePerDay = new RegExp("^" + amount + "/1?日");
  const singleDose = new RegExp("^、?1回" + amount);
  const duration = /^[1-9]\d{0,2}(?:日間|週間)分?/;
  const timing = /^、?((?:朝昼夕|朝昼|朝夕|昼夕|朝|昼|夕)食(?:直?[前後]|事中|2時間後)(?:と就寝前)?|起床時|就寝前)/;
  const clockExpr = /^、?((?:[01]?\d|2[0-3])時(?:、(?!.*(?:毎|ごと|おき|置き|あけ))(?:[01]?\d|2[0-3])時)*)(?!間|頃|ごろ)/;
  const actionExpr = /^(服用|内服|うがい|鼻腔内洗浄|口腔内塗布|塗布|貼付|湿布|点眼|点鼻|点耳|吸入|噴霧|撒布|消毒|浣腸|肛門挿入|肛門注入|膀胱注入|膀胱洗浄|膣内挿入|舌下|トローチ|バッカル)/;
  const number = "0*[1-9]\\d?|[一二三四五六七八九十]";
  const dailyCount = new RegExp("^(" + number + ")[回度]");
  const divided = new RegExp("^分(" + number + ")");
  const perDayCount = new RegExp("^(" + number + ")回/1?日");
  const daily = text => {
    // Consume only complete daily expressions, keeping the unit attached to
    // its number. A duration is not a rate and a single dose is not a count.
    let rest = text.replace(/毎食/g, "朝昼夕食").replace(/眠前/g, "就寝前")
      .replace(/([朝昼])・(?=[昼夕])/g, "$1");
    const take = pattern => {
      const match = rest.match(pattern);
      if (!match) return "";
      rest = rest.slice(match[0].length);
      return match[1] || match[0];
    };
    const period = take(duration);
    if (period) take(/^、/);
    const day = take(/^(?:毎日(?:1日)?|1日)(?:につき|に付き|あたり|当たり|に)?/);
    const times = day ? take(dailyCount) : take(divided) || take(perDayCount);
    const at = take(timing);
    const rawClock = at ? "" : take(clockExpr);
    const clock = rawClock ? rawClock.split("、").map(h => String(Number(h.slice(0, -1))) + "時").join("、") : "";
    const dose = rest.match(times ? singleDose : day ? dailyDose : dosePerDay);
    if (dose) rest = rest.slice(dose[0].length);
    const durationOnly = period && !day;
    if (!times && !at && !clock && !dose && day !== "毎日" && !durationOnly) return null;
    if (day === "毎日") take(/^、?水で(?=服用)/);
    if (dose) take(/^を(?=服用|内服|\d)/);
    if ((at || clock) && rest.startsWith("に") && actionExpr.test(rest.slice(1))) rest = rest.slice(1);
    const course = period || take(duration);
    const rawAction = take(actionExpr);
    const action = rawAction === "内服" ? "服用" : rawAction;
    if (!course && rest.startsWith("、")) {
      rest = rest.slice(1);
      if (!take(duration)) return null;
    }
    if (rest) return null;
    const slots = at.match(/朝|昼|夕|起床時|就寝前/g) || [];
    const clocks = clock ? clock.split("、") : [];
    const count = times ? Number(times) || "一二三四五六七八九十".indexOf(times) + 1 : (slots.length || clocks.length);
    if (at && (slots.length !== count || (dose && !times && day && count > 1))) return null;
    if (clock && (clocks.length !== count || new Set(clocks).size !== clocks.length || (dose && !times && day && count > 1))) return null;
    return {count, at, clock, action, dose: dose && {value: dose[1], unit: dose[2], single: Boolean(times)}};
  };

  // Text never supplies a missing field. Compare only with the medicine the
  // instruction identifies, in its entered unit and on a daily amount basis.
  const doseFits = ({value, unit, single}, row, perDay) => {
    if (!row || row.epForm !== "1" || !row.inputs.drug_name.value.trim() || row.amountCheck || row.inputs.potency.value !== "1" ||
        !Number.isInteger(perDay) || perDay < 1 || perDay > 99 ||
        row.inputs.unit.value.trim().normalize("NFKC").toUpperCase() !== unit) return false;
    const dose = value === "半" ? "1/2" : value;
    return rxDoseMatchesTotal(dose, single ? perDay : 1, rxDoseUnits(row.inputs.amount.value.trim())) &&
      (!single || rxPortions(row).every(part => rxDoseMatchesTotal(dose, 1, rxDoseUnits(part))));
  };

  // A print verb governs a list of field *names* and formatting, never free
  // text. For example, 服用時刻 is a field but 朝食後 is a concrete instruction.
  const printDay = /^(?:曜日|平日|休日|祝日|[日月火水木金土]+(?:曜日?)?(?:[〜~][日月火水木金土](?:曜日?)?)?)$/;
  const scheduleDay = /^(?:平日|休日|祝日|[日月火水木金土]+(?:曜日?)?(?:[〜~][日月火水木金土](?:曜日?)?)?)$/;
  const printField = /^(?:服用(?:量|時刻|時間|時点|日|日付|回数|方法)|用量|用法|日付|氏名|名前|患者名|薬品名|薬剤名)$/;
  const printStyle = /(?:文字の?)?色(?:を(?:変え|替え|変更し)て|分けして)|違う色で|大きく|太く|(?:大きな|大きめの|太い)?(?:[赤青黒緑]い?)?(?:文字|字|色)で/g;
  const printing = text => {
    if (!/印[字刷]$/.test(text)) return false;
    const labels = text.slice(0, -2).replace(/[「」『』]/g, "").replace(/\(([月火水木金土日])\)/g, "$1曜");
    const group = /^曜日(?:ごと|毎|別)に?/;
    const bag = /(?:薬?袋|分包紙?|ラベル)[にへ][はも]?/;
    // Only a field list ending in を can precede the bag. A standalone
    // weekday followed by a separate print request is not a printed field.
    const [before, after, extra] = labels.replace(printStyle, "").split(bag);
    const lead = before.replace(group, "");
    if (extra !== undefined || (lead && after) || (lead && after === "" && !lead.endsWith("を"))) return false;
    if (!after && lead.includes("、") &&
        lead.split("、").some(part => part && part.replace(/を$/, "").split(/[・と]/).every(item => scheduleDay.test(item)))) {
      return false;
    }
    const fields = (after ? after.replace(group, "") : lead).split(/[、・と]/).filter(Boolean);
    if (!fields.length) return !labels || bag.test(labels) || group.test(labels);
    return fields.every(field => {
      const [first, next, extra] = field.replace(/を$/, "").split("の");
      if (extra !== undefined) return false;
      if (next === undefined) return printDay.test(first) || printField.test(first);
      return printDay.test(first) && (printField.test(next) ||
        (bag.test(labels) && labels.endsWith(field + "と") && /^[朝昼夕]$/.test(next)));
    });
  };

  return (read, perDay, entry, {original = false, row} = {}) => {
    if (typeof read !== "string" || !read.trim() || /[0-9０-９]\s+[0-9０-９]/.test(read)) return true;
    // Normalize affirmative requests only at a clause boundary. Keep the
    // complete field list and any following dosage instructions for validation.
    const text = rxUsageKey(read).replace(/,/g, "、").replace(/。$/, "")
      .replace(/(一包化|粉砕|印[字刷])(?:希望|する|して(?:ください|下さい))(?=】?(?:[、。;]|$))/g, "$1");
    const master = entry && daily(rxUsageKey(entry.name));
    if (original && entry && (!master || master.count !== entry.per_day)) return true;
    // Require timing evidence in the 111 itself, even for an alias or a print-only note.
    const needsTiming = original && Boolean(master?.at || master?.clock || entry?.timings?.length);
    let statedTiming = false;
    // An opaque QR name can only identify the same 111 in this scan. It
    // cannot turn an unrecognised supplement into a safe instruction.
    if (original && /^(?:(?:院内|標準|登録|合成)の?)?(?:略称[A-Z]?|原?用法[A-Z])$/.test(text)) return needsTiming;
    // A 181/281 ending in 。 is followed by the reader's 、 before the next record.
    const parts = text.replace(/(印[字刷])(?:して?)?、/g, "$1。").split(/[。;][。、]*|、(?=(?:一包化|粉砕)(?:[:、。;]|$))/);
    const conflict = parts.some(part => {
      const note = part.replace(/^(?:一包化|粉砕):/, "").replace(/^【(.+)】$/, "$1");
      if (/^(?:[1-9]\d{0,2}(?:週間|日)分を)?(?:一包化|粉砕)$/.test(note) || printing(note)) return false;
      let regimen = daily(note);
      for (let comma = note.indexOf("、"); !regimen && comma > 0; comma = note.indexOf("、", comma + 1)) {
        if (printing(note.slice(comma + 1))) regimen = daily(note.slice(0, comma));
      }
      if (!regimen || (regimen.count && perDay !== undefined && regimen.count !== perDay)) return true;
      if (regimen.dose && perDay !== undefined && !doseFits(regimen.dose, row, perDay)) return true;
      if (regimen.at || regimen.clock) statedTiming = true;
      if (!entry || (!regimen.at && !regimen.clock && !regimen.action)) return false;
      if (!master || master.count !== entry.per_day) return true;
      if (regimen.at && master.at !== regimen.at) return true;
      if ((regimen.clock || (original && master.clock)) && master.clock !== regimen.clock) return true;
      if (regimen.action && master.action && master.action !== regimen.action) return true;
      return false;
    });
    return conflict || (needsTiming && !statedTiming);
  };
})();

const RX_USAGE_PREPARATIONS = new Set(["packing", "processing", "mixing", "powder_liquid_mix"]);
// The Rp describes the entire day. Only preparation instructions may cover a
// subset. A clock time with a known count does not establish a meal slot.
function rxUsageTimingConflict(rule, perDay, entry, {partial = false} = {}) {
  if (rxUnreadableTiming(rule)) return true;
  if (!entry || !rule.timings?.length) return false;
  return rxUnreadableTiming(entry) || !entry.timings?.length || entry.timings.length !== perDay ||
    (!partial && rule.timings.length !== perDay) || rule.timings.some(t => !entry.timings.includes(t));
}

function rxUsagePreparationConflict(rule, row, perDay, entry) {
  if (rxUsageTimingConflict(rule, perDay, entry, {partial: true})) return true;
  return [rule.note, rule.value?.note, rule.value?.exclusion_note].some(text =>
    text != null && text !== "" && rxUsageHasSchedule(text, perDay, entry, {row}));
}

function rxUsageInstructionConflict(instruction, targets, groups, perDay, entry) {
  return !RX_USAGE_PREPARATIONS.has(instruction.kind) || !targets.length ||
    rxUsagePreparationConflict(instruction, targets.length === 1 ? targets[0] : null, perDay, entry) ||
    groups.some(group => group.timings?.length && instruction.timings?.some(t => !group.timings.includes(t)));
}

function rxDirectionFields(first, {form, perDay, id, next, periodChanged, hasOneDrug}) {
  const dir = first.direction;
  const entry = first.direction_master;
  const official = rxDirectionMasterMatches(first, entry) && Array.isArray(entry.forms) && entry.forms.length > 0;
  let selected = dir?.code ? {...(official ? entry : {}), code: dir.code, name: first.usage, edition: dir.edition} : null;
  // Only a pick in this list applies to these rows. A copied direction carries no such choice.
  let chosenFor = null, picked = null;
  let selectedForm = form.value;
  let cleared = null;
  // Preserve a conflicting manual count for explicit review, just as on a fresh selection.
  const canFix = item => Boolean(item?.per_day && (!perDay.value || Number(perDay.value) === item.per_day));
  let fixed = canFix(selected);
  if (fixed) perDay.value = String(selected.per_day);
  let linkedCount = null;
  const usage = rxEnter(rxControl("usage", dir ? first.usage : "", "用法", {role: "combobox", "aria-autocomplete": "list",
    "aria-expanded": "false", placeholder: "用法・かな・番号"}));
  const chosenForRow = row => chosenFor?.has(row) && usage.value === selected.name && selected.forms?.includes(form.value);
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
  let dropPick = null;
  const clearPick = () => {
    picked = null;
    dropPick?.();
    dropPick = null;
  };
  const capturePickContext = () => {
    clearPick();
    const rp = usage.closest(".rx-rp"), host = usage.closest("form"), src = host?.grid?.viewSource?.() || host?.grid?.record;
    const review = host?.reviewPatient ? host.reviewPatient() : null;
    if (host?.reviewPatient && !review) return null;
    const info = host?.readUsageInfo, read = rp && info?.contextOf(rp);
    if (read?.isRead && !read.corresponds) return null;
    const watched = ["received_at"].map(n => host?.querySelector?.(`[name="${n}"]`)).filter(Boolean);
    const onChange = () => clearPick();
    for (const field of watched) {field.addEventListener("input", onChange); field.addEventListener("change", onChange);}
    dropPick = () => {for (const field of watched) {field.removeEventListener("input", onChange); field.removeEventListener("change", onChange);}};
    return {host, scope: host?.grid?.changeScope?.() || host?.usageSearchScope?.() || null, form: form.value,
      receivedAt: host?.querySelector?.('[name="received_at"]')?.value ?? "",
      readId: info?.readId ?? null, origin: read?.origins?.[0], instructionTargets: read?.instructionTargets,
      recordId: src?.prescription_id ?? null, recordVersion: src?.version ?? null,
      masterGen: host?.dataset?.rxMasterGen || "0", review: review ? JSON.stringify(review) : null};
  };
  const pickContextValid = (ctx, read) => {
    const host = usage.closest("form"), src = host?.grid?.viewSource?.() || host?.grid?.record;
    const review = host?.reviewPatient ? host.reviewPatient() : null;
    // Incoming rows can temporarily prevent reuse. Only check the original pick's
    // identity here; the live rows decide whether it can be offered below.
    const sameOrigin = !ctx.origin || read?.origins?.some(o => !o.reason &&
      o.srcRpNo === ctx.origin.srcRpNo && o.matchKey === ctx.origin.matchKey);
    return Boolean(sameOrigin && host && ctx.host === host && host.isConnected && (!ctx.scope || ctx.scope()) &&
      ctx.form === form.value && (host.querySelector?.('[name="received_at"]')?.value ?? "") === ctx.receivedAt &&
      (host.readUsageInfo?.readId ?? null) === ctx.readId &&
      (src?.prescription_id ?? null) === ctx.recordId &&
      (src?.version ?? null) === ctx.recordVersion && (host.dataset?.rxMasterGen || "0") === ctx.masterGen &&
      (!host.reviewPatient || (review && JSON.stringify(review) === ctx.review)));
  };
  const rpRows = (grid, rp) => {
    if (grid?.rowsOf) return grid.rowsOf(rp);
    const list = [...(rp?.querySelectorAll?.(".rx-drug") || [])];
    return list;
  };
  const entryFitsRp = (item, rp, grid, read) => {
    if (!rp || read?.hasSpecial || rp.hasSpacing?.() || rp.inputs?.interval_days?.value?.trim()) return false;
    const rows = rpRows(grid, rp), onlyDrug = rows.length === 1 ? rows[0] : null;
    const count = item.per_day ?? null, details = rp.values();
    if (rxUsageTimingConflict(details, count, item)) return false;
    if (details.direction.supplements.some(({kind, text}) => !["2", "4"].includes(kind) ||
        rxUsageHasSchedule(text, count, item, {row: onlyDrug}))) return false;
    const conflicts = (rule, row) => rxUsagePreparationConflict(rule, row, count, item);
    for (const group of grid.prep.groups) {
      const member = rows.find(row => group.keys.includes(row.dataset.key));
      if (member && conflicts(group, group.keys.length === 1 ? member : null)) return false;
    }
    for (const mix of grid.prep.mixes) {
      if (rows.some(row => row.line.mix_no === mix.mix_no) && conflicts(mix, null)) return false;
    }
    for (const {instruction, targets, groups} of grid.instructionsForRp(rp)) {
      if (rxUsageInstructionConflict(instruction, targets, groups, count, item)) return false;
    }
    const {route} = details;
    if (route && ((item.routes?.length && !item.routes.includes(route)) || item.forbidden_routes?.includes(route))) return false;
    for (const row of rows) {
      if (row.line.pack_exclusion_note && conflicts({note: row.line.pack_exclusion_note}, row)) return false;
      if (!row.more.single.value.trim() && !row.portions.some(part => part.value.trim())) continue;
      if (!item.per_day || !rxDoseUnits(row.inputs.amount.value.trim()) || row.doseProblems(item.per_day).length) return false;
    }
    return true;
  };
  const isReusableEntry = (item, ofForm) => Boolean(
    item && ofForm && ofForm !== "2" && item.edition === RX_EP_EDITION &&
    /^[0-9A-Z]{16}$/.test(item.code) && item.code !== RX_EP_DUMMY && item.name?.trim() &&
    item.active !== false && item.active !== 0 && !item.abolished && !item.retired && !item.deprecated &&
    (!item.end || item.end === "99999999") &&
    Array.isArray(item.forms) && item.forms.includes(ofForm) && !item.as_needed && item.code[2] !== "5" &&
    !item.variable && !rxExtraLabels(item).length && !(item.site >= 2));
  const reusableCandidate = () => {
    const rp = usage.closest(".rx-rp"), host = usage.closest("form"), grid = host?.grid;
    if (!picked) return null;
    const readCtx = rp && host?.readUsageInfo?.contextOf(rp, selected);
    if (!pickContextValid(picked, readCtx)) {clearPick(); return null;}
    const rows = rpRows(grid, rp);
    if (!selected || !rp?.isConnected || rp.pendingInstructions?.() ||
        (readCtx?.isRead && (!picked.origin || !readCtx.eligible)) ||
        !rows.some(r => chosenForRow(r) && r.inputs?.drug_name?.value?.trim()) || countConflict() ||
        !isReusableEntry(selected, form.value) || !entryFitsRp(selected, rp, grid, readCtx)) return null;
    return {...selected};
  };
  const sameChoices = () => {
    const rp = usage.closest(".rx-rp"), host = usage.closest("form"), grid = host?.grid, ofForm = form.value;
    if (!rp?.isConnected || !host?.isConnected || !grid?.rps || !ofForm || ofForm === "2" ||
        selected || usage.value.trim()) return [];
    const targetPerDay = perDay.value.trim(), readInfo = host.readUsageInfo;
    const targetRead = readInfo ? readInfo.contextOf(rp) : null;
    if (targetRead?.isRead && (!targetRead.eligible || targetRead.decidedByMapping || targetRead.form !== ofForm ||
        !Number.isInteger(targetRead.perDay) || targetRead.perDay <= 0)) return [];
    const nameCodes = new Map(), byCode = new Map(), qrCodes = new Set();
    for (const other of grid.rps()) {
      const otherSel = other.directions?.selected?.();
      if (!otherSel?.name?.trim() || !otherSel.code) continue;
      const key = rxUsageKey(otherSel.name);
      if (!nameCodes.has(key)) nameCodes.set(key, new Set());
      nameCodes.get(key).add(otherSel.code);
    }
    for (const other of grid.rps()) {
      if (other === rp || !other.isConnected) continue;
      const srcRead = readInfo ? readInfo.contextOf(other) : null;
      const sameQr = targetRead?.matchKey && srcRead?.origins?.some(origin => origin.matchKey === targetRead.matchKey);
      const otherSel = other.directions?.selected?.();
      if (other.inputs?.form?.value !== ofForm) {
        if (sameQr && (otherSel || other.inputs?.usage?.value?.trim())) return [];
        continue;
      }
      const candidate = other.directions?.reusableCandidate?.();
      if (!candidate) {
        if (sameQr && (otherSel || other.inputs?.usage?.value?.trim())) {
          const otherPerDay = other.inputs?.per_day?.value?.trim();
          if (otherSel && other.inputs?.usage?.value === otherSel.name &&
              isReusableEntry(otherSel, ofForm) &&
              otherSel.per_day === targetRead.perDay &&
              (!otherPerDay || Number(otherPerDay) === otherSel.per_day) &&
              (!targetRead.code || otherSel.code === targetRead.code)) qrCodes.add(otherSel.code);
          else return [];
        }
        continue;
      }
      if (!isReusableEntry(candidate, ofForm) || (nameCodes.get(rxUsageKey(candidate.name))?.size || 0) > 1 ||
          !entryFitsRp(candidate, rp, grid, targetRead) ||
          (targetPerDay && (!candidate.per_day || Number(targetPerDay) !== candidate.per_day))) {
        if (sameQr) return [];
        continue;
      }
      if (readInfo) {
        if (targetRead.isRead) {
          if (!sameQr || !srcRead.eligible) continue;
          if (candidate.per_day !== targetRead.perDay || !readInfo.contextOf(rp, candidate).eligible) return [];
          if (targetRead.code && candidate.code !== targetRead.code) return [];
          qrCodes.add(candidate.code);
        } else if (srcRead.isRead) continue;
      }
      const existing = byCode.get(candidate.code);
      if (existing) {if (other.number && !existing.rps.includes(other.number)) existing.rps.push(other.number);}
      else byCode.set(candidate.code, {entry: candidate, rps: other.number ? [other.number] : []});
    }
    const list = [...byCode.values()];
    if (targetRead?.isRead && (list.length !== 1 || qrCodes.size !== 1 || !qrCodes.has(list[0].entry.code))) return [];
    return list.length > 5 ? list.slice(-5) : list;
  };
  const clear = () => {
    if (!selected) return;
    linkedCount = null;
    selected = null;
    shortcut.textContent = "";
    chosenFor = null;
    clearPick();
    if (fixed) perDay.value = "";
    fixed = false;
    hint();
  };
  const choose = (entry, number, ambiguous = false) => {
    cleared = null;
    shortcut.textContent = number ? "番号 " + number : "";
    const hadFixed = fixed;
    selected = {...entry, edition: RX_EP_EDITION};
    selectedForm = form.value;
    chosenFor = entry.code === RX_EP_DUMMY ? null : new WeakSet(usage.closest(".rx-rp")?.querySelectorAll(".rx-drug"));
    if (entry.code === RX_EP_DUMMY || ambiguous) clearPick();
    else picked = capturePickContext();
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
  const picker = rxUsageSearch(usage, form, choose, status, id, sameChoices);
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
    clearPick();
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
    composing: () => composing, choosing: picker.choosing, countConflict, countProblem, conflictingSupplements, checkForm,
    reusableCandidate, forgetRemovedTarget: row => {if (picked?.instructionTargets?.has(row)) clearPick();},
    chosenFor: chosenForRow,
    save: () => ({selected, fixed, selectedForm, cleared}), restore: state => {
      chosenFor = null;
      clearPick();
      shortcut.textContent = "";
      selected = state.selected;
      fixed = state.fixed;
      selectedForm = state.selectedForm ?? form.value;
      cleared = state.cleared ?? null;
      checkForm();
      hint();
    }};
}
