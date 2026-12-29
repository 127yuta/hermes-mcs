"use strict";
// The current prescription's 111 and 181 records. A search term, even a local
// shortcut, never becomes a direction until the user selects an official entry.
const RX_EP_DUMMY = "0X0XXXXXXXXX0000";
const RX_EP_EDITION = "20251101";
const rxUsageKey = value => value.normalize("NFKC").toUpperCase().replace(/\s+/g, "");
const rxUsageNumber = value => /^[0-9０-９]{1,3}$/.test(value) ? Number(rxUsageKey(value)) : 0;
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

// Compare the 111 and its 181/281 notes with the explicit QR count, and editable
// supplements with each proposed master count. Never infer a count for the form.
const rxUsageHasSchedule = (() => {
  const timing = /(?:[毎朝昼夕晩夜]?食直?[前後間]|[朝昼夕晩夜]|起床時?|就寝前|眠前|\d{1,2}(?::\d{2}|時(?!間)(?:\d{1,2}分)?))/;
  const action = /服用|投与|内服|使用|貼付|塗布|点眼|吸入|注射|飲む/;
  const byWeekday = /曜日(?:ごと|毎|別)(?:に|で)?/;
  const dayGroup = /(?:平|休|祝祭?|祭|営業|奇数|偶数)日|週末/;
  const printedDay = new RegExp("^(?:" + dayGroup.source + "|[日月火水木金土曜]+)$");
  // A short day can introduce a timing or belong to a list. 毎日、水 and 1日、水 are not 日水.
  const weekday = new RegExp(byWeekday.source + "|" + dayGroup.source + "|" +
    /日(?:のみ|だけ|限定|に限|を除|以外)|曜日指定|[日月火水木金土]曜|(?:^|[^\d一二三四五六七八九十毎年])[日月火水木金土]{2}/.source +
    "|(?:^|[、,。:;はの])[日月火水木金土](?=[はの、,]?" + timing.source + ")");

  // Fold spelling and ranges for comparison only. Keep clocks separate from elapsed
  // hours, and preserve the boundary between a count and the following dose.
  const time = new RegExp(timing.source, "g");
  const units = [...RX_COUNTED_UNITS, "滴", "単位", "吸入", "MG", "ΜG", "G", "ML", "L"];
  const dose = new RegExp("(?:[\\d数]+(?:/[\\d数]+)?|半)(?:" + units.join("|") + ")(?!化)", "g");
  const number = n => {
    if (/^\d+$/.test(n)) return n.replace(/^0+(?=\d)/, "");
    if (n.length !== 1) return "数";
    return "一二三四五六七八九十".indexOf(n) + 1 || "数";
  };
  const normalizeRate = text => text
    .replace(time, "<時点>")
    .replace(/[\d〇零一二三四五六七八九十百]+(?:\.\d+)?/g, number)
    .replace(/[\d数]+(?:[回度]?(?:[~\p{Dash}]|から|ないし)|[、,・])[\d数]+/gu, "数")
    .replace(dose, "<用量>")
    .replace(/に(?:つき|付き)|あたり|当た?り|の(?:うち|内)/g, "に");
  const period = /曜日|([\d数]+|毎)?(日|週|[かカケヶ箇]?月|時間)(間(?!隔))?/g;
  const gap = /^(?:[お置]き|ごと|毎(?!日|<時点>|食)|間隔|(?:分|以上|ほど|程度)?(?:の?間)?を?(?:[あ空開]け|[お置]いて|休んで))/;
  const dailyRegimen = /^(?:1|毎)日[にで]?(?:[\d数]+[回度]|<用量>|<時点>)/;
  const administration = new RegExp("^(?:<時点>|<用量>|" + action.source + ")");
  // A count is safe only when its denominator is a day. A duration, a
  // non-daily rate or an unrecognised link must not silently supply that unit.
  const perDayPrefix = /(?:^|[^\d数])(?:1|毎)日(?:間)?[、,]?[にでは]?[、,]?(?:<時点>に?[、,]?)*$/;
  const countConflict = (rate, perDay) => {
    for (const match of rate.matchAll(/([\d数○?]+)[回度]/g)) {
      const before = rate.slice(0, match.index), after = rate.slice(match.index + match[0].length);
      const daily = perDayPrefix.test(before);
      // In １日２回、１回１錠 the second number describes a single dose.
      if (!daily && match[0] === "1回" && /^(?:量|分|<用量>)/.test(after)) continue;
      if (!daily && !/^\/1?日/.test(after)) return true;
      const count = Number(match[1]);
      if (!count || count > 99 || /^(?:程度|前後|以内|まで|以上|以下)/.test(after)) return true;
      if (perDay !== undefined && count !== perDay) return true;
    }
    return false;
  };
  const rateConflict = (text, perDay) => {
    if (/休薬|おきに|隔[日週月]|漸減|毎週|毎[日月火水木金土]曜/.test(text)) return true;
    const rate = normalizeRate(text);
    if (countConflict(rate, perDay)) return true;
    for (const match of rate.matchAll(period)) {
      const [span, count, unit, duration] = match;
      if (!unit) continue; // The 日 in 曜日 belongs to the weekday/print rule.
      const before = rate.slice(0, match.index);
      const tail = rate.slice(match.index + span.length).replace(/^[、,]/, "");
      if (gap.test(tail) || (unit === "日" && count && /(?:^|[、,。:は])中$/.test(before))) return true;
      if ((unit === "日" && (!count || count === "1" || count === "毎")) || (unit === "時間" && !count)) continue;
      if (/(?:[回度日]|<用量>)\/$/.test(before)) return true;
      const detail = tail.replace(/^[にで][、,]?/, "");
      const linked = detail !== tail;
      // A duration can precede an ordinary daily regimen (７日間１日１回).
      // With a rate marker, a dose, time or action can stand in for the count.
      if (linked && administration.test(detail)) return true;
      const times = detail.replace(/^(?:<時点>に?[、,]?)+/, "");
      if (!linked && dailyRegimen.test(times)) continue;
      if (/^[\d数]+[回度日]/.test(times) || (!duration && times.startsWith("<用量>"))) return true;
    }
    return false;
  };

  const trimPrintStyle = text => text
    .replace(/(?:文字の?)?色(?:を(?:変え|替え|分け|変更し)て?|分け(?:して?)?)/g, "")
    .replace(/^(?:して?)?[、,]/, "")
    .replace(/(^|[をとにへ])([^をとにへ・/]+[くで])(?=[、,]|$)/g, (tail, particle, style) =>
      weekday.test(style) || action.test(style) ? tail : particle);
  const printedFieldsOnly = clause => {
    // Grouping and colour can modify the print verb. Do not discard a dosing
    // instruction between the grouping and the bag, or a weekday before them.
    const [lead, byDay, more] = clause.split(byWeekday);
    const grouped = byDay !== undefined;
    if (more !== undefined || (grouped && weekday.test(lead))) return false;
    // Check values before trimming style. A printed field name such as 服用量
    // is different from a concrete dose, even when both precede a colour.
    if (grouped && /<(?:用量|時点)>|[\d数][回度日]/.test(normalizeRate(byDay))) return false;
    const [before, after, extra] = (byDay ?? lead).split(/(?:薬?袋|分包紙?|ラベル)[にへ][はも]?/).map(trimPrintStyle);
    if (extra !== undefined || (after && (grouped ? before : weekday.test(before)))) return false;
    if (grouped && !after && !before) return true;
    const labels = (after || before).replace(/と$/, "").split(/[・、,/と]/);
    return labels.every(field => {
      // A bare action is not a field name. Compounds such as 服用量 and 服用時刻 are.
      const label = field.replace(/[をの]$/, ""), verb = label.match(action)?.[0];
      if (verb && label.endsWith(verb)) return false;
      if (!/^(?:[\p{Script=Han}\p{Script=Katakana}ー\dA-Zの]|する(?=\p{Script=Han}))+$/u.test(label)) return false;
      if (after || !weekday.test(label)) return true;
      return printedDay.test(label) || (verb && label.includes("の" + verb));
    });
  };

  return (read, perDay) => {
    // NFKC turns ㈪ into (月) but strips the circle from ㊊. Retain both day markers.
    const text = rxUsageKey(read.replace(/[㊊-㊐]/g, "($&)"))
      .replace(/\p{Ps}([日月火水木金土])\p{Pe}/gu, "$1曜")
      .replace(/[\p{Ps}\p{Pe}]/gu, "")
      .replace(/([日月火水木金土](?:曜日?)?)(?:[・、,/と~\p{Dash}]|から)(?=[日月火水木金土])/gu, "$1");
    if (rateConflict(text, perDay)) return true;
    if (!weekday.test(text)) return false;
    // JAHIS uses 、 both inside lists and between instructions. An exemption
    // applies only to fields governed by the immediately following print verb.
    const parts = text.split(/(印[字刷]|[。.;]|(?:一包化|粉砕):)/);
    return parts.some((part, index) => weekday.test(part) &&
      (!/^印[字刷]$/.test(parts[index + 1]) || !printedFieldsOnly(part)));
  };
})();

function rxDirectionFields(first, {form, perDay, id, next, periodChanged}) {
  const dir = first.direction;
  const entry = first.direction_master;
  const official = dir?.edition === RX_EP_EDITION && entry?.code === dir.code && entry?.name === first.usage;
  let selected = dir?.code ? {...(official ? entry : {}), code: dir.code, name: first.usage, edition: dir.edition} : null;
  // Only a pick in this list applies to these rows. A copied direction carries no such choice.
  let chosenFor = null, picked = null;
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
  const countConflict = () => perDay.value && (selected?.per_day && Number(perDay.value) !== selected.per_day ||
    selected?.variable || selected?.as_needed);
  const hint = () => {
    const item = selected;
    const conflict = item?.forms?.length && form.value && !item.forms.includes(form.value);
    const text = !item ? "" : item.code === RX_EP_DUMMY ? "マスタ外" : item.code;
    usage.dataset.code = item?.code || "";
    code.textContent = text;
    if (shortcut.textContent) usage.setAttribute("aria-description", shortcut.textContent);
    else usage.removeAttribute("aria-description");
    warn.textContent = conflict ? "用法と剤形が一致しません。用法か剤形を選び直してください。" :
      countConflict() ? "1日の回数を確認してください。" : "";
    status.textContent = "";
    perDay.readOnly = fixed;
  };
  let dropPick = null;
  const clearPick = () => {
    picked = null;
    dropPick?.();
    dropPick = null;
  };
  const readSignature = (host, rp) => {
    const info = host?.readUsageInfo;
    if (!info) return "none";
    const ctx = rp ? info.contextOf(rp) : null;
    if (!ctx?.isRead) return "manual:" + (info.readId || "");
    if (!ctx.eligible) return "read-ineligible:" + (info.readId || "");
    return JSON.stringify([info.readId || "", ctx.srcRpNo, ctx.read, ctx.form, ctx.perDay, ctx.code || ""]);
  };
  const capturePickContext = () => {
    clearPick();
    const rp = usage.closest(".rx-rp"), host = usage.closest("form"), src = host?.grid?.viewSource?.() || host?.grid?.record;
    const review = host?.reviewPatient ? host.reviewPatient() : null;
    if (host?.reviewPatient && !review) return null;
    const watched = ["received_at"].map(n => host?.querySelector?.(`[name="${n}"]`)).filter(Boolean);
    const onChange = () => clearPick();
    for (const field of watched) {field.addEventListener("input", onChange); field.addEventListener("change", onChange);}
    dropPick = () => {for (const field of watched) {field.removeEventListener("input", onChange); field.removeEventListener("change", onChange);}};
    return {host, scope: host?.grid?.changeScope?.() || host?.usageSearchScope?.() || null, form: form.value,
      receivedAt: host?.querySelector?.('[name="received_at"]')?.value ?? "",
      readId: host?.readUsageInfo?.readId ?? null, readSig: readSignature(host, rp),
      recordId: src?.prescription_id ?? null, recordVersion: src?.version ?? null,
      masterGen: host?.dataset?.rxMasterGen || "0", review: review ? JSON.stringify(review) : null};
  };
  const pickContextValid = ctx => {
    const rp = usage.closest(".rx-rp"), host = usage.closest("form"), src = host?.grid?.viewSource?.() || host?.grid?.record;
    const review = host?.reviewPatient ? host.reviewPatient() : null;
    return Boolean(ctx && host && ctx.host === host && host.isConnected && (!ctx.scope || ctx.scope()) &&
      ctx.form === form.value && (host.querySelector?.('[name="received_at"]')?.value ?? "") === ctx.receivedAt &&
      (host.readUsageInfo?.readId ?? null) === ctx.readId && readSignature(host, rp) === ctx.readSig &&
      (src?.prescription_id ?? null) === ctx.recordId &&
      (src?.version ?? null) === ctx.recordVersion && (host.dataset?.rxMasterGen || "0") === ctx.masterGen &&
      (!host.reviewPatient || (review && JSON.stringify(review) === ctx.review)));
  };
  const rpRows = (grid, rp) => {
    if (grid?.rowsOf) return grid.rowsOf(rp);
    const list = [...(rp?.querySelectorAll?.(".rx-drug") || [])];
    return list;
  };
  const hasSpecialDependency = (grid, rp, read) => {
    if (!rp || read?.hasSpecial || rp.hasSpacing?.() || rp.inputs?.interval_days?.value?.trim()) return true;
    const rows = rpRows(grid, rp);
    const keys = new Set(rows.map(r => r.dataset?.key).filter(Boolean));
    const mixNos = new Set(rows.map(r => r.line?.mix_no).filter(Boolean));
    const safeKinds = new Set(["packing", "processing", "mixing", "powder_liquid_mix"]);
    return (grid?.instructions || []).some(item => item && !safeKinds.has(item.kind) && (
      item._scope === "prescription" || (item._scope === "rp" && item._rps?.includes(rp)) ||
      (item._scope === "line" && item._keys?.some(k => keys.has(k))) ||
      (item._scope === "group" && item._preps?.some(g => g?.keys?.some(k => keys.has(k)))) ||
      (item._scope === "mix" && item._preps?.some(m => m && mixNos.has(m.mix_no))) ||
      (!item._scope && (item.targets || []).some(t => t.scope === "prescription" || (t.scope === "rp" && t.number === rp.number)))));
  };
  const entryFitsRp = (item, rp, grid) => {
    // Only packing and crushing can be independent of the chosen usage.
    if (supplements.values().some(({kind, text}) => !["2", "4"].includes(kind) ||
        !text || rxUsageHasSchedule(text, item.per_day ?? null))) return false;
    const route = rp.inputs?.route?.value;
    if (route && ((item.routes?.length && !item.routes.includes(route)) || item.forbidden_routes?.includes(route))) return false;
    const checkedTimings = (rp.timingBoxes || []).filter(box => box.checked).map(box => box.name.slice(7));
    if (checkedTimings.length) {
      if (item.timings?.length) {
        if (checkedTimings.length !== item.timings.length || checkedTimings.some(t => !item.timings.includes(t))) return false;
      } else if (!item.per_day || checkedTimings.length > item.per_day) return false;
    }
    for (const row of rpRows(grid, rp)) {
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
    if (!pickContextValid(picked)) {clearPick(); return null;}
    const rows = rpRows(grid, rp), readCtx = host?.readUsageInfo?.contextOf?.(rp);
    if (!selected || !rp?.isConnected || rp.pendingInstructions?.() ||
        (readCtx?.isRead && !readCtx.eligible) ||
        !rows.some(r => chosenForRow(r) && r.inputs?.drug_name?.value?.trim()) || countConflict() ||
        !isReusableEntry(selected, form.value) || hasSpecialDependency(grid, rp, readCtx) || !entryFitsRp(selected, rp, grid)) return null;
    return {...selected};
  };
  const sameChoices = () => {
    const rp = usage.closest(".rx-rp"), host = usage.closest("form"), grid = host?.grid, ofForm = form.value;
    if (!rp?.isConnected || !host?.isConnected || !grid?.rps || !ofForm || ofForm === "2" ||
        selected || usage.value.trim()) return [];
    const targetPerDay = perDay.value.trim(), readInfo = host.readUsageInfo;
    const targetRead = readInfo ? readInfo.contextOf(rp) : null;
    if (hasSpecialDependency(grid, rp, targetRead)) return [];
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
      const sameQr = Boolean(targetRead?.isRead && srcRead?.isRead && srcRead.readId &&
        srcRead.readId === targetRead.readId && srcRead.read === targetRead.read &&
        srcRead.form === targetRead.form && Number.isInteger(targetRead.perDay) && targetRead.perDay > 0 &&
        srcRead.perDay === targetRead.perDay && (srcRead.code || "") === (targetRead.code || ""));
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
          !entryFitsRp(candidate, rp, grid) ||
          (targetPerDay && (!candidate.per_day || Number(targetPerDay) !== candidate.per_day))) {
        if (sameQr) return [];
        continue;
      }
      if (readInfo) {
        if (targetRead.isRead) {
          if (!sameQr || !srcRead.eligible) continue;
          if (candidate.per_day !== targetRead.perDay) return [];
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
    shortcut.textContent = number ? "番号 " + number : "";
    const hadFixed = fixed;
    selected = {...entry, edition: RX_EP_EDITION};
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
    if (!form.value || entry.forms?.length && !entry.forms.includes(form.value)) form.focus();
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
  form.addEventListener("input", () => {
    clearPick();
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
    composing: () => composing, choosing: picker.choosing, countConflict, reusableCandidate,
    chosenFor: chosenForRow, specialScheduleText: rxUsageHasSchedule,
    save: () => ({selected, fixed}), restore: state => {chosenFor = null; clearPick(); shortcut.textContent = ""; selected = state.selected; fixed = state.fixed; hint();}};
}
