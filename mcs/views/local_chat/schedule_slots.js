"use strict";
// Only the server knows every booking. Intersect its ordered windows instead of inferring free time from visible cards.
function daySlotWindows(reply, date, roster) {
  const slots = reply?.slots, rows = slots?.staff;
  const minute = text => typeof text === "string" && /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(text) ?
    Number(text.slice(0, 2)) * 60 + Number(text.slice(3)) : NaN;
  if (reply?.compare !== true || slots?.day !== date || slots.minutes !== 5 ||
      !rows || typeof rows !== "object" || Array.isArray(rows) || Object.keys(rows).length !== roster.length) {
    throw new Error("schedule_changed");
  }
  const open = new Map();
  for (const {staff_id: id} of roster) {
    if (!Object.hasOwn(rows, id) || !Array.isArray(rows[id])) throw new Error("staff_changed");
    let last = 0;
    open.set(id, rows[id].map(row => {
      const start = minute(row.start), end = minute(row.end);
      if (row.date !== date || !(start >= last && end - start >= 5) || row.minutes !== end - start) {
        throw new Error("bad_window");
      }
      last = end;
      return [start, end];
    }));
  }
  return open;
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
      if (end - start >= minutes) next.push([start, end]);
      if (common[i][1] <= windows[j][1]) i++;
      else j++;
    }
    common = next;
    if (!common.length) break;
  }
  return common;
}

// Read once when opened. Changing staff, the earliest time or the duration uses that one snapshot.
function dayAvailability(date, selected, draft, signal) {
  const roster = hc.staff.filter(person => person.active);
  const button = el("button", "空き時間", "button day-openings-toggle", {type: "button", "aria-expanded": "false",
    "aria-controls": "day-openings", hidden: !roster.length});
  const panel = el("section", null, "day-openings", {id: "day-openings", hidden: true, tabIndex: -1,
    "aria-label": "共通の空き時間を探す"});
  const refresh = el("button", "再取得", "text-button", {type: "button"});
  const close = el("button", "閉じる", "text-button", {type: "button"});
  const people = el("fieldset", null, "day-slot-people", el("legend", "予定を合わせる職員"));
  const fields = new Map(), duration = pickList([15, 30, 45, 60, 90, 120].map(n => [String(n), n + "分"]));
  duration.value = "30";
  const after = el("input", null, "", {type: "time"});
  const lunch = el("input", null, "", {type: "checkbox", checked: true});
  const info = el("p", null, "day-slot-status", {role: "status", tabIndex: -1, "aria-atomic": "true"});
  const choices = el("div", null, "day-slot-choices");
  for (const person of roster) {
    const field = el("input", null, "", {type: "checkbox", value: String(person.staff_id)});
    fields.set(person.staff_id, field);
    people.append(el("label", null, "", field, el("span", staffOptionLabel(person))));
  }
  panel.append(el("div", null, "day-slot-heading", el("h3", "空き時間を探す"), refresh, close),
    people, el("div", null, "day-slot-params", el("label", "所要時間", "hc-field", duration),
      el("label", "開始はこの時刻以降", "hc-field", after),
      el("label", null, "hc-check", lunch, el("span", "12:00〜13:00を除く"))),
    info, choices, el("p", "稼働時間内で、選んだ全員に共通する時間です。時刻未定の訪問や訪問の移動時間は含みません。", "hc-quiet"));
  const reads = sectionRuntime({request: 0}, "request");
  const view = hc.view, actor = hc.actor, user = hc.user;
  const current = () => panel.isConnected && !panel.hidden && hc.view === view && hc.actor === actor && hc.user === user;
  signal?.addEventListener?.("abort", reads.cancel, {once: true});
  const clock = min => String(Math.floor(min / 60)).padStart(2, "0") + ":" + String(min % 60).padStart(2, "0");
  let open = null;
  const render = () => {
    if (!open) return;
    choices.replaceChildren();
    const ids = [...fields].filter(([, input]) => input.checked).map(([id]) => id);
    if (!ids.length) {info.textContent = "職員を1人以上選んでください。"; return;}
    if (after.validity?.badInput) {info.textContent = "開始時刻を最後まで入力してください。"; return;}
    const earliest = after.value ? after.valueAsNumber / 60000 : 0, minutes = Number(duration.value);
    const slots = sharedDaySlots(open, ids, minutes, earliest, lunch.checked);
    const who = ids.length > 1 ? ids.length + "人に共通の" : staffLabel(ids[0]) + "の";
    info.textContent = who + "空き時間" + (slots.length ? "　" + slots.length + "件" : "はこの条件では見つかりませんでした。");
    for (const [start, end] of slots) {
      const times = el("div", null, "day-slot-times", el("strong", clock(start) + "〜" + clock(start + minutes)));
      if (end > start + minutes) times.append(el("span", clock(end) + "まで空き（計" + (end - start) + "分）", "hc-quiet"));
      const row = el("div", null, "day-slot", times);
      const offer = (label, meeting) => {
        const action = el("button", label + "に入力", "button", {type: "button", "aria-label":
          clock(start) + "から" + minutes + "分で" + label + "に入力"});
        action.onclick = () => {
          if (!current() || !row.isConnected || hc.readOnly) return;
          const result = draft(meeting, ids, clock(start), clock(start + minutes));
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
    open = null; choices.replaceChildren();
    refresh.disabled = true;
    info.textContent = "空き時間を調べています…";
    try {
      const reply = await api("hc/free-slots", {day: date, minutes: 5, compare: "1"}, {signal: read.signal});
      if (!read.current()) return;
      open = daySlotWindows(reply, date, roster);
      render();
    } catch {
      if (read.current()) info.textContent = "空き時間を確認できませんでした。再取得するか、訪問予定を読み直してください。";
    } finally {
      if (read.current()) refresh.disabled = false;
    }
  };
  const hide = restore => {
    reads.cancel(); open = null;
    panel.hidden = true; button.setAttribute("aria-expanded", "false");
    choices.replaceChildren();
    if (restore) button.focus();
  };
  button.onclick = () => {
    if (!panel.hidden) return hide(true);
    const chosen = fields.get(selected()) || fields.get(hc.actor);
    for (const input of fields.values()) input.checked = input === chosen;
    panel.hidden = false; button.setAttribute("aria-expanded", "true");
    focusReadingStart(panel, button);
    return load();
  };
  panel.addEventListener("change", render);
  after.oninput = render;
  refresh.onclick = load;
  close.onclick = () => hide(true);
  panel.onkeydown = event => {
    if (event.key === "Escape" && !event.defaultPrevented && !event.isComposing && event.keyCode !== 229 &&
        !event.target.closest("select, input")) {
      event.preventDefault(); event.stopPropagation(); hide(true);
    }
  };
  return {button, panel};
}
