"use strict";
// Months of days with marks, and the calendar of one patient on the visits tab.
// monthCalendar only draws: the caller owns the reads, the shown month and what a chosen day opens.
const CALENDAR_SIGNS = 3;
const calendarMonthOf = date => date.slice(0, 7);
const calendarStart = month => `${month}-01`;
function shiftMonth(month, count) {
  const day = dayOf(calendarStart(month));
  day.setUTCMonth(day.getUTCMonth() + count);
  return day.toISOString().slice(0, 7);
}
const calendarEnd = month => shiftDay(calendarStart(shiftMonth(month, 1)), -1);
const calendarTitle = month => `${Number(month.slice(0, 4))}年${Number(month.slice(5))}月`;
// The same day of another month, or that month's last day when it is shorter.
function sameDayOfMonth(date, count) {
  const month = shiftMonth(calendarMonthOf(date), count), end = calendarEnd(month), day = `${month}-${date.slice(8)}`;
  return day > end ? end : day;
}
// Marks of one kind and sign are drawn once, with their count.
function calendarGroups(marks) {
  const groups = new Map();
  for (const mark of marks) {
    const key = [mark.kind, mark.sign, mark.label].join("\n");
    if (groups.has(key)) groups.get(key).count += mark.count ?? 1;
    else groups.set(key, {...mark, count: mark.count ?? 1});
  }
  return [...groups.values()];
}
const CALENDAR_VISIT = /^core\.visit\.(planned|done|cancelled)$/;
// The letter names the mark and the shape its nature: round for a visit, square for a recorded day, dashed for a forecast.
function calendarSign({kind, sign, forecast, count = 1}) {
  const visit = CALENDAR_VISIT.exec(kind)?.[1];
  const shape = visit ? `is-visit is-${visit}` : forecast ? "is-forecast" : "is-recorded";
  return el("span", sign + (count > 1 ? count : ""), `calendar-sign ${shape}`);
}

// months grids from ``month`` on. One day is in the tab order; the arrows move between the days, across the months too.
// ``show(month, focus)`` is asked for when a key leaves the shown months.
function monthCalendar({month, months = 2, today, marks = [], selected = "", focus = "", pick, show}) {
  const first = calendarStart(month), last = calendarEnd(shiftMonth(month, months - 1));
  const byDay = new Map();
  for (const mark of marks) byDay.set(mark.date, [...byDay.get(mark.date) || [], mark]);
  const buttons = new Map(), cells = new Map();
  const shown = date => date >= first && date <= last;
  let entry = [focus, selected, today].find(date => date && shown(date)) || first;
  const enter = date => {
    buttons.get(entry).tabIndex = -1;
    entry = date;
    buttons.get(entry).tabIndex = 0;
  };
  const node = el("div", null, "calendar-months");
  node.focusDay = date => {enter(date); buttons.get(date).focus();};
  node.select = date => {
    for (const [day, cell] of cells) cell.setAttribute("aria-selected", String(day === date));
    if (shown(date)) enter(date);
  };
  const dayCell = date => {
    const groups = calendarGroups(byDay.get(date) || []);
    const label = [longDay(date), date === today && "今日", ...groups.map(group => `${group.label} ${group.count}件`)].filter(Boolean).join("、");
    const button = el("button", null, "calendar-day", {type: "button", tabIndex: date === entry ? 0 : -1, "aria-label": label},
      el("span", String(Number(date.slice(8))), "calendar-number"), date === today && el("span", "今日", "calendar-today") || null,
      el("span", null, "calendar-signs", ...groups.slice(0, CALENDAR_SIGNS).map(group => calendarSign(group)),
        groups.length > CALENDAR_SIGNS ? el("span", `+${groups.length - CALENDAR_SIGNS}`, "calendar-more") : null));
    button.dataset.date = date;
    button.onclick = () => pick(date);
    buttons.set(date, button);
    const cell = el("td", null, date === today ? "is-today" : "", {"aria-selected": String(date === selected)}, button);
    if (date === today) button.setAttribute("aria-current", "date");
    cells.set(date, cell);
    return cell;
  };
  for (let index = 0; index < months; ++index) {
    const shownMonth = shiftMonth(month, index), end = calendarEnd(shownMonth), title = calendarTitle(shownMonth);
    const body = el("tbody");
    for (let week = shiftDay(calendarStart(shownMonth), -dayOf(calendarStart(shownMonth)).getUTCDay()); week <= end; week = shiftDay(week, 7)) {
      body.append(el("tr", null, "", Array.from({length: 7}, (_, offset) => {
        const date = shiftDay(week, offset);
        return calendarMonthOf(date) === shownMonth ? dayCell(date) : el("td", null, "is-blank");
      })));
    }
    node.append(el("table", null, "month-grid", {role: "grid", "aria-label": title}, el("caption", title),
      el("thead", null, "", el("tr", null, "", [...WEEKDAYS].map(day => el("th", day, "", {scope: "col"})))), body));
  }
  const steps = {ArrowLeft: date => shiftDay(date, -1), ArrowRight: date => shiftDay(date, 1),
    ArrowUp: date => shiftDay(date, -7), ArrowDown: date => shiftDay(date, 7),
    Home: date => shiftDay(date, -dayOf(date).getUTCDay()), End: date => shiftDay(date, 6 - dayOf(date).getUTCDay()),
    PageUp: date => sameDayOfMonth(date, -1), PageDown: date => sameDayOfMonth(date, 1)};
  node.addEventListener("keydown", event => {
    const date = event.target.closest?.(".calendar-day")?.dataset.date;
    if (!date || !Object.hasOwn(steps, event.key) || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    event.preventDefault();
    const next = steps[event.key](date);
    if (shown(next)) return node.focusDay(next);
    const target = calendarMonthOf(next);
    if (CALENDAR_MONTH.test(target)) show(next < first ? target : shiftMonth(target, 1 - months), next);
  });
  return node;
}

function calendarMark(mark, when = null) {
  return el("li", null, "calendar-entry", when, calendarSign(mark), el("span", [mark.label, mark.detail].filter(Boolean).join("　")));
}

// The calendar of one patient, folded until it is opened. Its month is kept in the address only.
// ``dayActions(date, marks)`` gives the core's own nodes of a chosen day; the occupations add theirs.
function patientCalendar(patientId, current, {open = false, aim = "", dayActions = () => []} = {}) {
  const MONTHS = 2;
  const held = hc.calendarMonth?.patient === patientId ? hc.calendarMonth.month : null;
  let month = held || calendarMonthOf(aim || siteToday()), selected = "", generation = 0, started = false, grid = null, marks = [], missing = [];
  const details = el("details", null, "hc-details patient-calendar", el("summary", "カレンダー"));
  const status = el("p", "", "hc-quiet", {role: "status"}), problem = el("div"), months = el("div"), legend = el("ul", null, "calendar-legend");
  const day = el("section", null, "calendar-chosen", {"aria-label": "選んだ日", tabIndex: -1}), list = el("div");
  const remember = kept => {
    if (!current() || hc.patient !== patientId) return;
    hc.calendarMonth = kept ? {patient: patientId, month: kept} : null;
    if (ledgerPatientScreen()) writeScreenHash();
  };
  const holdsFocus = () => months.contains(document.activeElement);
  const draw = focus => {
    const keep = focus || (holdsFocus() ? document.activeElement.dataset?.date : "");
    grid = monthCalendar({month, months: MONTHS, today: siteToday(), marks, selected, focus: keep, pick: choose, show: move});
    months.replaceChildren(grid);
    if (keep && keep >= calendarStart(month) && keep <= calendarEnd(shiftMonth(month, MONTHS - 1))) grid.focusDay(keep);
  };
  function drawDay() {
    day.hidden = !selected;
    if (!selected) return day.replaceChildren();
    const date = selected, own = marks.filter(mark => mark.date === date);
    const chosen = () => current() && selected === date;
    const modules = (hc.meta.modules || []).map(({name}) => hc.modules[name]?.dayActions?.({patient: patientId, day: date, current: chosen, changed}));
    day.replaceChildren(el("h4", longDay(date)),
      own.length ? el("ul", null, "calendar-list", own.map(mark => calendarMark(mark))) : el("p", missing.length ? "読み込めた印はありません。" : "印はありません。", "hc-quiet"),
      ...[...dayActions(date, own), ...modules].filter(Boolean));
  }
  // A forecast being corrected keeps its input when another day is pressed by mistake.
  function choose(date) {
    return leaveEditors(day, () => {
      selected = date;
      grid.select(date);
      drawDay();
    });
  }
  function drawList() {
    legend.replaceChildren(...calendarGroups(marks).map(mark => calendarMark({...mark, count: 1, detail: ""})));
    const rows = marks.map(mark => calendarMark(mark, el("time", longDay(mark.date), "", {dateTime: mark.date})));
    list.replaceChildren(...rows.length ? [el("details", null, "hc-details", el("summary", `一覧　${rows.length}件`), el("ul", null, "calendar-list", rows))] : []);
    problem.replaceChildren(...missing.length ? [readProblem(`${missing.join("・")}の日付を読み込めませんでした。`, null, refresh)] : []);
    status.textContent = rows.length || missing.length ? "" : "この期間に表示する印はありません。";
  }
  async function load({focus = "", moved = false} = {}) {
    const turn = ++generation, from = calendarStart(month), to = calendarEnd(shiftMonth(month, MONTHS - 1));
    started = true;
    if (moved || !grid) {
      marks = []; missing = [];
      legend.replaceChildren(); list.replaceChildren();
      draw(focus);
    }
    problem.replaceChildren();
    status.textContent = "カレンダーを読み込んでいます…";
    months.setAttribute("aria-busy", "true");
    let data;
    try {
      data = await patientApi("hc/marks", {patient: patientId, from, to}, current.signal);
      if (data?.patient_id !== patientId || data.from !== from || data.to !== to || !Array.isArray(data.marks)) throw new Error();
    } catch (error) {
      if (!current() || turn !== generation) return;
      months.removeAttribute("aria-busy");
      status.textContent = "";
      // The marks of an earlier read would look like the present ones.
      if (!hasEditors(day)) {selected = ""; drawDay();}
      marks = []; missing = []; legend.replaceChildren(); list.replaceChildren(); draw();
      problem.replaceChildren(readProblem("カレンダーを読み込めませんでした。日付の印は出していません。", error, refresh));
      return;
    }
    if (!current() || turn !== generation) return;
    months.removeAttribute("aria-busy");
    marks = data.marks; missing = data.unavailable || [];
    draw();
    drawList();
    if (hasEditors(day)) return;
    const inside = day.contains(document.activeElement);
    drawDay();
    if (inside) day.focus({preventScroll: true});
  }
  function move(next, focus = "") {
    if (!CALENDAR_MONTH.test(next)) return;
    return leaveEditors(day, () => {
      month = next;
      selected = "";
      drawDay();
      syncMoves();
      remember(month);
      return load({focus, moved: true});
    });
  }
  function refresh() {
    // A folded calendar is read again when it is opened.
    if (!details.open) {started = false; return;}
    return load();
  }
  // Saving disables or removes the pressed control, so its focus is lost: the chosen day takes it back.
  async function changed() {
    await refresh();
    const active = document.activeElement;
    const lost = !active || active === document.body || !active.isConnected || active.disabled || active.closest("fieldset")?.disabled;
    if (current() && !day.hidden && lost) day.focus({preventScroll: true});
  }
  const step = (label, target) => {
    const button = el("button", label, "button", {type: "button", onclick: () => move(target())});
    button.sync = () => {button.disabled = !CALENDAR_MONTH.test(target());};
    return button;
  };
  const moves = [step("前の月", () => shiftMonth(month, -1)), step("今日", () => calendarMonthOf(siteToday())), step("次の月", () => shiftMonth(month, 1))];
  const syncMoves = () => {for (const button of moves) button.sync();};
  syncMoves(); drawDay();
  details.append(el("div", null, "calendar-moves", {role: "group", "aria-label": "表示する月"}, moves), status, problem, months, legend, day, list);
  let follow = open || Boolean(held);
  details.open = follow;
  details.ontoggle = () => {
    // The browser reports the scripted opening too; only the reader's own changes the address.
    if (follow && details.open) {follow = false; return;}
    follow = false;
    remember(details.open ? month : null);
    if (details.open && !started) return load();
  };
  if (details.open) details.ready = load();
  details.refresh = refresh;
  return details;
}
