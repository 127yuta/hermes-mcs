"use strict";
const slotMinute = text => typeof text === "string" && /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(text) ?
  Number(text.slice(0, 2)) * 60 + Number(text.slice(3)) : NaN;
const slotClock = min => String(Math.floor(min / 60)).padStart(2, "0") + ":" + String(min % 60).padStart(2, "0");

// Only the server knows every booking. Intersect its ordered windows instead of inferring free time from visible cards.
function daySlotWindows(reply, date, days, minimum) {
  const slots = reply?.slots, rows = slots?.staff;
  if ((reply?.days ?? 1) !== days || slots?.day !== date || slots.minutes !== minimum ||
      !rows || typeof rows !== "object" || Array.isArray(rows)) {
    throw new Error("schedule_changed");
  }
  const open = new Map(Array.from({length: days}, (_, i) => [shiftDay(date, i), new Map()]));
  for (const [key, records] of Object.entries(rows)) {
    const id = Number(key);
    if (!Number.isSafeInteger(id) || id <= 0 || String(id) !== key || !Array.isArray(records)) {
      throw new Error("staff_changed");
    }
    for (const staff of open.values()) staff.set(id, []);
    for (const row of records) {
      const windows = open.get(row.date)?.get(id);
      const start = slotMinute(row.start), end = slotMinute(row.end);
      if (!windows || !(start >= (windows.at(-1)?.[1] ?? 0) && end - start >= minimum) || row.minutes !== end - start) {
        throw new Error("bad_window");
      }
      const item = [start, end];
      item.detail = row;
      windows.push(item);
    }
  }
  return open;
}

// A lower bound typed by the user applies to every day. The clock only clips today's window.
function slotTimeFilter() {
  const input = el("input", null, "slot-from-now", {type: "checkbox", checked: true});
  const label = el("label", null, "hc-check", {hidden: true}, input, el("span", "今日は今から探す"));
  let firstDay = "", now;
  const update = open => {
    now = siteDateTime();
    const today = now.slice(0, 10);
    if (!open) firstDay = "";
    else firstDay ||= today;
    label.hidden = !open || !(open.has(today) || open.has(firstDay));
  };
  const limit = (day, at = now) => {
    if (!input.checked || !firstDay || day < firstDay || day > at.slice(0, 10)) return 0;
    // An open panel may cross midnight. A slot that expired must not reappear as an earlier day.
    return day < at.slice(0, 10) ? 1440 : slotMinute(at.slice(11));
  };
  const expired = (day, start, render, status) => {
    if (start >= limit(day, siteDateTime())) return false;
    render();
    status.textContent = "開始時刻を過ぎたため候補を更新しました。" + status.textContent;
    focusReadingStart(status);
    return true;
  };
  return {label, input, update, limit, expired};
}

function sharedDaySlots(open, ids, minutes, after, lunch) {
  if (!ids.length) return [];
  let common = lunch ? [[0, 720], [780, 1440]] : [[0, 1440]];
  for (const id of ids) {
    const next = [], windows = open.get(id);
    let i = 0, j = 0;
    while (i < common.length && j < windows.length) {
      const start = Math.max(common[i][0], windows[j][0], after);
      const end = Math.min(common[i][1], windows[j][1]);
      if (end - start >= minutes) {
        const slot = [start, end];
        if (windows[j].detail) slot.detail = windows[j].detail;
        next.push(slot);
      }
      if (common[i][1] <= windows[j][1]) i++;
      else j++;
    }
    common = next;
    if (!common.length) break;
  }
  return common;
}

// One Tab stop per week. Browsing dates must not change the draft or fetch a new schedule.
function bindWeekDayKeys(buttons) {
  buttons.forEach((button, index) => {
    button.tabIndex = button.getAttribute("aria-current") === "date" ? 0 : -1;
    button.onkeydown = event => {
      if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey ||
          event.shiftKey || event.isComposing || event.keyCode === 229) return;
      const next = {ArrowRight: index + 1, ArrowDown: index + 1, ArrowLeft: index - 1,
        ArrowUp: index - 1, Home: 0, End: buttons.length - 1}[event.key];
      if (!Number.isInteger(next) || !buttons[next]) return;
      event.preventDefault();
      for (const item of buttons) item.tabIndex = item === buttons[next] ? 0 : -1;
      buttons[next].focus();
    };
  });
}

// Native disabled drops keyboard focus as soon as a read outlasts the current frame.
function slotButtonsBusy(buttons, on) {
  for (const button of buttons) {
    if (on) button.setAttribute("aria-disabled", "true");
    else button.removeAttribute("aria-disabled");
  }
}

function daySlotWeek(week, date, slotsByDay, choose, action = "") {
  let available = 0;
  for (const [day, options] of slotsByDay) {
    if (options.length) available++;
    const first = options.length ? slotClock(options[0][0]) + "〜" : "候補なし";
    const link = el("button", null, "button", {type: "button", "aria-current": day === date ? "date" : "false",
      "aria-label": longDay(day) + " " + (options.length ? options.length + "件、最初は" + first : first) +
        "、" + (action || (day === date ? "表示中の候補へ" : "この日の予定を開く"))},
      el("span", dayLabel(day)), el("b", first));
    if (!options.length) link.classList.add("no-opening");
    link.onclick = () => link.isConnected && choose(day);
    week.append(link);
  }
  bindWeekDayKeys(Array.from(week.children));
  return available;
}

// Follow the day tab until the user has picked the people for a meeting.
function slotStaffPicker(roster, selected, render) {
  const box = el("div", null, "day-slot-roster");
  const list = el("div", null, "day-slot-labels");
  const people = el("fieldset", null, "day-slot-people", el("legend", "予定を合わせる職員"), list);
  const fields = new Map(), names = new Map();
  const rows = roster.map(person => {
    const id = person.staff_id, name = staffOptionLabel(person);
    const field = el("input", null, "", {type: "checkbox", value: String(id)});
    const card = el("label", null, "", field, el("span", name));
    fields.set(id, field); names.set(id, name);
    list.append(card);
    return {card, matches: () => true, key: directoryKey(`${person.name} ${person.kana || ""} ${id}`)};
  });
  const search = el("input", null, "day-slot-search", {type: "search", autocomplete: "off",
    placeholder: "氏名・フリガナ・職員ID", "aria-label": "空き時間を調べる職員を絞り込む"});
  const chosen = el("span", null, "day-slot-chosen", {role: "status", "aria-atomic": "true"});
  const reset = el("button", null, "text-button", {type: "button"});
  const review = el("div", null, "day-slot-selection", chosen, reset);
  const preferred = () => selected() === "all" ? hc.actor : selected();
  const ids = () => [...fields].filter(([, input]) => input.checked).map(([id]) => id);
  let manual = false;
  const describe = () => {
    const picked = ids(), name = names.get(preferred());
    review.hidden = !manual && !search.value;
    chosen.textContent = picked.length ? `選択中の${picked.length}人　` + picked.map(id => names.get(id)).join("、") : "選択なし";
    reset.hidden = !manual || !name;
    reset.textContent = name ? picked.length === 1 && picked[0] === preferred() ? "職員タブに合わせる" : name + "だけにする" : "";
  };
  if (roster.length > 8) box.append(search, directoryResults(search, [], rows, {label: "職員", unit: "人", sync: describe}));
  box.append(people, review);
  const follow = filters => {
    const id = preferred();
    manual = !!filters && (filters.manual === true || filters.ids.length !== 1 || filters.ids[0] !== id);
    for (const [key, field] of fields) field.checked = filters ? filters.ids.includes(key) : key === id;
    if (search.value) {search.value = ""; search.oninput();} else describe();
    // Scroll only the choices, keeping the active staff tab and the outer page in place.
    const current = fields.get(filters ? filters.ids[0] : id)?.parentNode;
    if (current && list.scrollHeight > list.clientHeight) {
      const row = current.getBoundingClientRect(), bounds = list.getBoundingClientRect();
      if (row.top < bounds.top || row.bottom > bounds.bottom) list.scrollTop += row.top - bounds.top;
    }
  };
  people.addEventListener("change", () => {manual = true; describe();});
  reset.onclick = () => {
    follow(); render();
    fields.get(preferred())?.focus();
  };
  const pick = () => {
    if (manual) return describe();
    follow(); render();
  };
  return {box, ids, pick, follow, has: id => fields.has(id), manual: () => manual};
}

// A week is opt-in. Changing staff, the earliest time or the duration uses the current snapshot.
// openDay(day, options) moves the visit screen to another day; the caller owns that screen.
function dayAvailability(date, selected, draft, signal, openDay) {
  const roster = hc.staff.filter(person => person.active);
  const button = el("button", "空き時間", "button day-openings-toggle", {type: "button", "aria-expanded": "false",
    "aria-controls": "day-openings", hidden: !roster.length});
  const panel = el("section", null, "day-openings", {id: "day-openings", hidden: true, tabIndex: -1,
    "aria-label": "共通の空き時間を探す"});
  const refresh = el("button", "再取得", "text-button", {type: "button"});
  const close = el("button", "閉じる", "text-button", {type: "button"});
  const more = el("button", "7日間で探す", "button day-slot-range", {type: "button", hidden: date > "9999-12-25",
    "aria-controls": "day-slot-week", "aria-expanded": "false"});
  const week = el("div", null, "day-slot-week", {id: "day-slot-week", role: "group", "aria-label": "空き時間を比べる7日間"});
  const people = slotStaffPicker(roster, selected, () => render());
  const duration = pickList([15, 30, 45, 60, 90, 120].map(n => [String(n), n + "分"]));
  duration.value = "30";
  const after = el("input", null, "", {type: "time"}), clock = slotTimeFilter();
  const lunch = el("input", null, "", {type: "checkbox", checked: true});
  const info = el("p", null, "day-slot-status", {role: "status", tabIndex: -1, "aria-atomic": "true"});
  const choices = el("div", null, "day-slot-choices", {tabIndex: -1});
  panel.append(el("div", null, "day-slot-heading", el("h3", dayLabel(date) + "の空き時間"), refresh, close),
    people.box, el("div", null, "day-slot-params", el("label", "所要時間", "hc-field", duration),
      el("label", "開始はこの時刻以降", "hc-field", after),
      el("label", null, "hc-check", lunch, el("span", "12:00〜13:00を除く")), clock.label),
    el("div", null, "day-slot-summary", info, more), week, choices,
    el("p", "稼働時間内で、選んだ全員に共通する時間です。時刻未定の訪問や訪問の移動時間は含みません。", "hc-quiet"));
  const reads = panelReads(signal);
  const view = hc.view, actor = hc.actor, user = hc.user, scope = hc.scope;
  let inScope;
  const current = () => !signal?.aborted && panel.isConnected && !panel.hidden && hc.view === view && inScope();
  let open = null, compare = false;
  const toggleWeek = on => {
    compare = on;
    more.textContent = on ? "1日分に戻す" : "7日間で探す";
    more.setAttribute("aria-expanded", String(on));
  };
  const clear = () => {choices.replaceChildren(); week.replaceChildren();};
  const render = () => {
    if (!open) return;
    clock.update(open);
    clear();
    const ids = people.ids();
    if (!ids.length) {info.textContent = "職員を1人以上選んでください。"; return;}
    const earliest = after.value ? slotMinute(after.value) : 0, minutes = Number(duration.value);
    if (after.validity?.badInput || !Number.isInteger(earliest)) {info.textContent = "開始時刻を分まで入力してください。"; return;}
    const find = day => sharedDaySlots(open.get(day), ids, minutes, Math.max(earliest, clock.limit(day)), lunch.checked);
    const slots = find(date);
    const who = ids.length > 1 ? ids.length + "人に共通の" : staffLabel(ids[0]) + "の";
    const summary = slots.length ? "　" + slots.length + "件" : "はこの条件では見つかりませんでした。";
    if (compare) {
      const availability = {actor, user, scope, ids, manual: people.manual(), minutes, after: after.value, lunch: lunch.checked, fromNow: clock.input.checked};
      const rows = Array.from(open.keys(), day => [day, day === date ? slots : find(day)]);
      const count = daySlotWeek(week, date, rows, day => {
        if (!current()) return;
        if (day === date) return focusReadingStart(choices);
        return openDay(day, {availability});
      });
      info.textContent = who + "候補　7日中" + count + "日。別の日を選ぶと予定と空き時間の表示を更新します。";
      choices.append(el("h4", dayLabel(date) + "の候補" + summary));
    } else info.textContent = who + "空き時間" + summary;
    for (const [start, end] of slots) {
      const times = el("div", null, "day-slot-times", el("strong", slotClock(start) + "〜" + slotClock(start + minutes)));
      if (end > start + minutes) times.append(el("span", slotClock(end) + "まで空き（計" + (end - start) + "分）", "hc-quiet"));
      const row = el("div", null, "day-slot", times);
      const offer = (label, meeting) => {
        const action = el("button", label + "に入力", "button", {type: "button", "aria-label":
          slotClock(start) + "から" + minutes + "分で" + label + "に入力"});
        action.onclick = () => {
          if (!current() || !row.isConnected || hc.readOnly) return;
          if (clock.expired(date, start, render, info)) return;
          const result = draft(meeting, ids, slotClock(start), slotClock(start + minutes));
          if (result.error) {
            info.textContent = result.error;
            focusReadingStart(info);
          } else {
            hide(false);
            focusReadingStart(result.target, result.details);
          }
        };
        row.append(action);
      };
      if (!hc.readOnly) {
        if (ids.length === 1 && Object.keys(hc.meta.event_kinds || {}).length) offer("職員の予定", false);
        if (Object.keys(hc.meta.meeting_kinds || {}).length) offer("患者の会議", true);
      }
      choices.append(row);
    }
  };
  const load = async () => {
    if (!current()) return;
    const read = reads.begin(current);
    open = null; clear();
    slotButtonsBusy([refresh, more], true);
    info.textContent = "空き時間を調べています…";
    try {
      const days = compare ? 7 : 1;
      const reply = await api("hc/free-slots", {day: date, minutes: 5, compare: "1", days}, {signal: read.signal});
      if (!read.current()) return;
      const windows = daySlotWindows(reply, date, days, 5), staff = windows.get(date);
      if (reply.compare !== true || staff.size !== roster.length || roster.some(row => !staff.has(row.staff_id))) {
        throw new Error("staff_changed");
      }
      open = windows;
      render();
    } catch {
      if (read.current()) info.textContent = "空き時間を確認できませんでした。再取得するか、訪問予定を更新してください。";
    } finally {
      if (read.current()) slotButtonsBusy([refresh, more], false);
    }
  };
  const hide = restore => {
    reads.cancel(); open = null; clock.update(null);
    slotButtonsBusy([refresh, more], false);
    panel.hidden = true; button.setAttribute("aria-expanded", "false");
    clear();
    if (restore) button.focus();
  };
  const show = filters => {
    if (hc.actor !== actor || hc.user !== user || hc.scope !== scope || hc.view !== view || signal?.aborted) return;
    if (filters && (filters.actor !== actor || filters.user !== user || filters.scope !== scope)) return;
    inScope = careScopeGuard();
    toggleWeek(false);
    panel.hidden = false; button.setAttribute("aria-expanded", "true");
    people.follow(filters);
    focusReadingStart(panel, button);
    if (filters) {
      duration.value = String(filters.minutes); after.value = filters.after; lunch.checked = filters.lunch;
      clock.input.checked = filters.fromNow !== false;
      if (filters.ids.some(id => !people.has(id))) {
        info.textContent = "在籍状況が変わりました。職員を選び直して再取得してください。";
        return;
      }
    }
    return load();
  };
  button.onclick = () => panel.hidden ? show() : hide(true);
  more.onclick = () => {
    if (!current() || more.getAttribute("aria-disabled") === "true") return;
    toggleWeek(!compare);
    if (!open || compare && open.size < 7) return load();
    render();
  };
  panel.addEventListener("change", event => {if (event.target !== after && event.target.type !== "search") render();});
  after.oninput = render;
  refresh.onclick = () => {if (refresh.getAttribute("aria-disabled") !== "true") return load();};
  close.onclick = () => hide(true);
  panel.onkeydown = event => {
    if (event.key === "Escape" && !event.defaultPrevented && !event.isComposing && event.keyCode !== 229 &&
        !event.target.closest("select, input")) {
      event.preventDefault(); event.stopPropagation(); hide(true);
    }
  };
  return {button, panel, show, pick: () => {if (current()) people.pick();}};
}

// Show alternatives in the visit editor. Inspecting a day never changes the draft.
function visitSlotPicker(visit, box, date, time, staff, feedback, resetContact) {
  let minutes, minimum;
  const note = el("p", null, "hc-quiet"), scope = "変更する訪問の旧枠は除きます。開始時刻が未定なら空欄にできます。";
  // The reply names the minutes for the searched day, which a facility stay can change.
  const assume = found => {
    minutes = found.minutes; minimum = Math.max(5, minutes);
    note.textContent = (minutes < minimum ? `予定は${minutes}分です。検索は5分以上の空きが対象です。` :
      `1件${minutes}分${{provisional: "（目安）", office: "（事業所の既定）", facility: "（施設の設定）"}[found.source] || ""}で探します。`) + scope;
  };
  // Before the reply, only the visit's own day tells whether the facility's setting applies.
  const describe = () => {
    assume(visit.planned_minutes ? {minutes: visit.planned_minutes, source: "individual"} : visitDefault());
    if (visit.planned_minutes || !visitDefault().facility) return;
    if (visit.manual_destination || date.value !== visit.visit_date) note.textContent = "所要時間は検索すると表示します。" + scope;
    else if (visit.current_residency) note.textContent = "施設の設定の時間で探します。" + scope;
  };
  const search = el("button", "空き時間を探す", "button", {type: "button"});
  const seven = el("button", "7日間で探す", "button", {type: "button"});
  const lunch = el("input", null, "", {type: "checkbox", checked: true});
  const assigned = el("input", null, "", {type: "checkbox"});
  const fixed = el("input", null, "", {type: "checkbox"}), clock = slotTimeFilter();
  const filters = el("div", null, "day-slot-params",
    el("label", null, "hc-check", assigned, el("span", "選んだ担当だけ")),
    el("label", null, "hc-check", fixed, el("span", "同じ開始時刻だけ")),
    el("label", null, "hc-check", lunch, el("span", "12:00〜13:00を除く")), clock.label);
  const week = el("div", null, "day-slot-week", {role: "group", "aria-label": "訪問を変更できる日"});
  const status = el("p", null, "hc-quiet", {role: "status", tabIndex: -1});
  const other = el("button", null, "button visit-slot-other", {type: "button", hidden: true});
  const slots = el("div", null, "visit-move-slots");
  const excludedBox = el("div", null, "visit-slot-excluded");
  box.append(el("div", null, "visit-slot-tools", search, seven),
    note, filters, week, status, other, slots, excludedBox);
  const inScope = careScopeGuard(), view = hc.view;
  const reads = sectionRuntime({request: 0}, "request");
  let open = null, selected = "", taken = [], excluded = {}, patientDays = {};
  // Saving warns about the same overlap. The time stays on offer, because who goes along can still be changed.
  const joint = (day, start) => taken.some(([date, from, to]) => date === day && from < start + minutes && start < to) ?
    "同行の職員と重なります" : "";
  const busy = on => slotButtonsBusy([search, seven], on);
  const clear = () => {
    reads.cancel();
    open = null; selected = ""; clock.update(null);
    slots.replaceChildren(); excludedBox.replaceChildren(); week.replaceChildren(); status.textContent = "";
    other.hidden = true; other.onclick = null;
    busy(false); describe();
    seven.hidden = date.value > "9999-12-25";
  };
  const current = () => box.isConnected && inScope() && view === hc.view && !hc.readOnly;
  const travelPart = (side, minutesValue, seconds, metres) => {
    if (minutesValue == null) return side + "は目安なし";
    const detailText = Number.isInteger(seconds) && Number.isInteger(metres) ? `（${metres}m・${seconds}秒）` : "";
    return side + minutesValue + "分" + detailText;
  };
  const choose = (day, option) => {
    const [start, end, person] = option, detail = option.detail;
    const name = staffOptionLabel(person), when = slotClock(start), clash = joint(day, start);
    const pick = el("button", null, "button", {type: "button"},
      el("span", name), el("span", when + "〜" + slotClock(start + minutes), "slot-range"));
    const spoken = [];
    if (end > start + minutes) pick.append(el("span", slotClock(end) + "まで空き", "hc-quiet"));
    if (detail?.time_only) {
      const timeOnly = "患者の位置が未確定のため時間のみ空き";
      pick.append(el("span", timeOnly, "hc-caution"));
      spoken.push(timeOnly);
      if (detail.patient_unknown?.length) {
        pick.append(el("span", detail.patient_unknown.join("。"), "hc-caution"));
        spoken.push(...detail.patient_unknown);
      }
    } else if (detail && ("travel_before" in detail || "travel_after" in detail)) {
      const uncertain = detail.provisional?.length || detail.patient_unknown?.length;
      const selectable = uncertain ? "暫定で選べます" : "前後の移動を入れて置けます";
      pick.append(el("span", selectable, uncertain ? "hc-caution" : "hc-quiet"));
      const parts = [travelPart("前", detail.travel_before, detail.travel_before_seconds, detail.distance_before_m),
        travelPart("後", detail.travel_after, detail.travel_after_seconds, detail.distance_after_m)];
      const estimate = "移動目安 " + parts.join("・");
      const headroom = detail.headroom_minutes == null ? "次の固定予定なし" :
        `次の固定予定まで余裕${detail.headroom_minutes}分`;
      pick.append(el("span", estimate, uncertain ? "hc-caution" : "hc-quiet"));
      spoken.push(selectable, estimate);
      if (detail.patient_unknown?.length) {
        pick.append(el("span", detail.patient_unknown.join("。"), "hc-caution"));
        spoken.push(...detail.patient_unknown);
      }
      pick.append(el("span", headroom, "hc-quiet"));
      spoken.push(headroom);
    }
    if (clash) {
      pick.append(el("span", clash, "hc-caution"));
      spoken.push(clash);
    }
    pick.setAttribute("aria-label", longDay(day) + " " + name + " " + when + "から" + minutes + "分で入力" +
      (spoken.length ? "。" + spoken.join("。") : ""));
    pick.onclick = () => {
      if (!current() || !pick.isConnected || !open || day !== selected) return;
      if (clock.expired(day, start, render, status)) return;
      staff.value = String(person.staff_id);
      // The confirmation belongs to the date and time currently in the editor.
      if (date.value !== day || time.value !== when) {
        date.value = day; time.value = when; resetContact();
        feedback.textContent = `${dayLabel(day)}、${name}の空き時間から、開始時刻を${when}にしました。`;
      } else {
        feedback.textContent = `日時は変えずに、担当欄に${name}を入力しました。`;
      }
      clear(); render();
      time.focus({preventScroll: true});
      feedback.scrollIntoView({block: "start", inline: "nearest"});
    };
    return pick;
  };
  const showExcluded = (day, choices) => {
    const rows = [];
    for (const [id, list] of Object.entries(excluded)) {
      if (assigned.checked && id !== staff.value || companionIds(visit).includes(Number(id))) continue;
      const person = hc.staff.find(row => row.staff_id === Number(id));
      if (!person) continue;
      for (const row of list || []) {
        if (row?.date === day && row.original_start && row.original_end) rows.push([row, person]);
      }
    }
    if (!rows.length) {
      excludedBox.replaceChildren();
      return;
    }
    const body = el("div");
    for (const [row, person] of rows) {
      body.append(el("p", `${row.original_start}〜${row.original_end} ${staffOptionLabel(person)}: ` +
        (row.reasons || []).join("。"), "hc-quiet"));
    }
    excludedBox.replaceChildren(el("details", null, "hc-details",
      el("summary", `移動が入らない時間帯と理由（${rows.length}件）`), body));
  };
  const show = (day, choices, focus = false) => {
    if (!current()) return;
    selected = day;
    const options = choices.get(day);
    slots.replaceChildren(...options.map(option => choose(day, option)));
    showExcluded(day, choices);
    const available = options.length ? [] : [...choices.keys()].filter(key => choices.get(key).length);
    const alternative = available.find(key => key > day) || available.at(-1);
    other.hidden = !alternative;
    other.onclick = null;
    const patientCondition = patientDays[day];
    const conditionText = patientCondition ?
      " 患者側: " + [...(patientCondition.reasons || []), ...(patientCondition.unknown || [])].join("。") : "";
    if (options.length) {
      status.textContent = `${dayLabel(day)}　${options.length}件。選ぶと日時と担当が入ります。` + conditionText;
    } else if (alternative) {
      status.textContent = dayLabel(day) + "は条件に合う候補がありません。" + conditionText;
      other.textContent = dayLabel(alternative) + " " + slotClock(choices.get(alternative)[0][0]) + "〜の候補を見る";
      other.onclick = () => show(alternative, choices, true);
    } else {
      status.textContent = (choices.size > 1 ? "この7日間" : dayLabel(day)) + "に条件に合う変更先がありません。" + conditionText;
    }
    for (const [i, key] of [...choices.keys()].entries()) {
      const button = week.children[i];
      if (!button) continue;
      button.setAttribute("aria-current", key === day ? "date" : "false");
      button.tabIndex = key === day ? 0 : -1;
    }
    if (focus) focusReadingStart(status);
  };
  const render = () => {
    assigned.disabled = !Number(staff.value);
    if (assigned.disabled) assigned.checked = false;
    const atTime = slotMinute(time.value);
    fixed.disabled = !Number.isInteger(atTime);
    if (fixed.disabled) fixed.checked = false;
    if (!open?.has(date.value) || !current()) return;
    clock.update(open);
    const people = new Map(hc.staff.filter(p => p.active).map(p => [p.staff_id, p]));
    if (![...open.get(date.value).keys()].every(id => people.has(id))) {
      clear();
      status.textContent = "職員情報を確認できない候補があります。予定を更新してください。";
      return;
    }
    const choices = new Map();
    for (const [day, windows] of open) {
      const options = [], earliest = Math.max(clock.limit(day), fixed.checked ? atTime : 0);
      for (const id of windows.keys()) {
        // Someone who goes along cannot take the visit over as well.
        if (assigned.checked && id !== Number(staff.value) || companionIds(visit).includes(id)) continue;
        for (const slot of sharedDaySlots(windows, [id], minimum, earliest, lunch.checked)) {
          const [start, end] = slot;
          if (fixed.checked && start !== atTime) continue;
          let at = start;
          if (day === visit.visit_date && id === visit.staff_id && slotClock(at) === visit.start_time) {
            // Do not offer to save the very same appointment.
            if (fixed.checked || end - start <= minimum) continue;
            at += Math.min(5, end - start - minimum);
          }
          const option = [at, end, people.get(id)];
          if (slot.detail) {
            option.detail = {...slot.detail};
            if (at !== start && option.detail.headroom_minutes != null) {
              option.detail.headroom_minutes = Math.max(0, option.detail.headroom_minutes - (at - start));
            }
          }
          options.push(option);
        }
      }
      choices.set(day, options.sort((a, b) => a[0] - b[0] || a[2].staff_id - b[2].staff_id));
    }
    const first = [...choices].find(([, rows]) => rows.length)?.[0];
    const day = choices.has(selected) ? selected : first || date.value;
    week.replaceChildren();
    if (choices.size > 1) daySlotWeek(week, day, choices, key => show(key, choices, true), "この日の候補を見る");
    show(day, choices);
  };
  const load = async (button, days) => {
    if (button.getAttribute("aria-disabled") === "true" || !current() || !date.reportValidity()) return;
    clear();
    const day = date.value, read = reads.begin(() => current() && date.value === day);
    button.focus({preventScroll: true});
    busy(true); feedback.textContent = "";
    status.textContent = "空き時間を調べています…";
    try {
      const reply = await api("hc/visit-move-slots", {day, days, id: visit.visit_id}, {signal: read.signal});
      if (!read.current()) return;
      if (reply.visit_id !== visit.visit_id || !Number.isInteger(reply.version) || reply.version !== visit.version) {
        status.textContent = "訪問予定が変わりました。予定を更新してください。";
        return;
      }
      if (companionIds(visit).length && !Array.isArray(reply.companion_busy)) throw new Error("companions_unknown");
      taken = reply.companion_busy || [];
      if (reply.visit_minutes) assume(reply.visit_minutes);
      if (reply.slots?.travel?.note) {
        const coefficient = reply.slots.travel.coefficient_seconds_per_meter;
        note.textContent += " " + reply.slots.travel.note +
          (typeof coefficient === "number" ? `係数は直線1mあたり${coefficient}秒です。` : "");
      }
      excluded = reply.slots?.excluded || {};
      patientDays = reply.slots?.patient?.days || {};
      open = daySlotWindows(reply, day, days, minimum);
      render();
    } catch {
      if (read.current()) status.textContent = "空き時間を取得できませんでした。日付と訪問予定を確認し、もう一度お試しください。";
    } finally {
      if (read.current()) {
        busy(false);
        if (document.activeElement === button) {
          const currentDay = Array.from(week.children).find(item => item.tabIndex === 0);
          (currentDay || slots.firstChild || status).focus({preventScroll: true});
          (week.firstChild || status).scrollIntoView({block: "start", inline: "nearest"});
          currentDay?.scrollIntoView({block: "nearest", inline: "nearest"});
        }
      }
    }
  };
  search.onclick = () => load(search, 1);
  seven.onclick = () => load(seven, 7);
  date.oninput = clear;
  staff.addEventListener("change", render);
  time.addEventListener("input", render);
  filters.addEventListener("change", render);
  clear(); render();
  return clear;
}
