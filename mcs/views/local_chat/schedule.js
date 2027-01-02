"use strict";
// Day, week and month schedules, staff events, visit rounds and daily output.
// The shared home-care shell owns session, permissions, scope and printing.

// ---------- 訪問予定 ----------
// Only a complete breakdown can turn an absent staff member into a zero.
function validVisitWeek(rows, dates) {
  if (!Array.isArray(rows) || rows.length !== dates.length ||
      !dates.every((day, i) => day.date === rows[i]?.date)) return false;
  if (rows.every(day => day.by_staff === undefined)) return rows.every(day =>
    [day.planned, day.done, day.cancelled].every(n => Number.isSafeInteger(n) && n >= 0));
  return rows.every(day => {
    if (!day.by_staff || typeof day.by_staff !== "object" || Array.isArray(day.by_staff)) return false;
    const totals = {planned: 0, done: 0, cancelled: 0};
    for (const [id, counts] of Object.entries(day.by_staff)) {
      if (id !== "none" && !/^[1-9]\d*$/.test(id) ||
          !counts || typeof counts !== "object" || Array.isArray(counts)) return false;
      const entries = Object.entries(counts);
      if (!entries.length) return false;
      for (const [status, n] of entries) {
        if (!Object.hasOwn(totals, status) || !Number.isSafeInteger(n) || n <= 0) return false;
        totals[status] += n;
      }
    }
    return Object.keys(totals).every(status => day[status] === totals[status]);
  });
}

// Validate each feed before filtering by patient or presenting an empty day. A round
// may retain members from other dates, but the header must belong to the day requested.
function scheduleDayRows(rows, type, date) {
  if (!Array.isArray(rows)) return null;
  const seen = new Set(), id = value => Number.isSafeInteger(value) && value > 0;
  for (const row of rows) {
    const key = row?.[type + "_id"];
    if (!id(key) || seen.has(key) || (date && row[type + "_date"] !== date)) return null;
    seen.add(key);
    if (row.start_time != null && row.start_time !== "" &&
        (typeof row.start_time !== "string" || !/^([01]\d|2[0-3]):[0-5]\d$/.test(row.start_time))) return null;
    if (row.staff_id != null && !id(row.staff_id)) return null;
    if ((type === "visit" || type === "meeting") && !id(row.patient_id)) return null;
    if ((type === "visit" || type === "round") && !Object.hasOwn(VISIT_STATUS, row.status)) return null;
    if (type === "visit" && !validCompanions(row)) return null;
    if (type === "round" && !scheduleDayRows(row.visits, "visit", null)) return null;
    if (type === "meeting" && (!Array.isArray(row.staff_ids) || !row.staff_ids.every(id))) return null;
    if (type === "event" && !id(row.staff_id)) return null;
  }
  return rows;
}

// Only public display choices travel in the address. A named colleague stays in this tab.
function readVisitPeriod(params) {
  const mode = params.get("period"), owner = params.get("owner"), kind = params.get("kind");
  const from = params.get("from");
  return {mode: mode === "month" || mode === "week" ? mode : "day",
    owner: ["mine", "none", "all"].includes(owner) ? owner : "",
    kind: /^[a-z][a-z0-9_.]*$/.test(kind || "") ? kind : "",
    hideCancelled: params.get("cancelled") === "hide",
    from: mode === "week" && /^\d{4}-\d{2}-\d{2}$/.test(from || "") && from >= "0001-01-01" && Number.isFinite(dayOf(from).valueOf()) &&
      shiftDay(from, 0) === from ? from : ""};
}
function writeVisitPeriod(params) {
  const period = hc.visitPeriod;
  if (!period || period.date !== hc.day) return;
  if (period.mode !== "day") params.set("period", period.mode);
  if (period.mode === "week" && period.from && period.from !== hc.day) params.set("from", period.from);
  if (period.kind) params.set("kind", period.kind);
  if (period.hideCancelled) params.set("cancelled", "hide");
  if (period.owner) params.set("owner", period.owner);
}
function heldVisitStaff() {
  return hc.dayStaff?.actor === hc.actor ? hc.dayStaff.key : undefined;
}
function visitStaffOptions(held) {
  // A remembered ID alone is not a roster entry. Each view adds its own recorded assignments below.
  return hc.staff.filter(person => person.active || person.staff_id === held)
    .map(person => [person.staff_id, staffOptionLabel(person)]);
}
function visitOwnerKey(key) {
  return key === "all" || key === "none" ? key : key === hc.actor ? "mine" : "";
}
function chooseVisitOwner(period, key) {
  hc.dayStaff = {actor: hc.actor, key};
  period.owner = visitOwnerKey(key);
  if (hc.mode === "visits") writeScreenHash();
}
function visitPeriodFilters(period, change) {
  const kind = pickList([["", "すべての種類"], ...Object.entries(hc.meta.visit_kinds || {})]);
  const cancelled = pickList([["show", "中止を含む"], ["hide", "中止を除く"]]);
  const sync = () => {kind.value = period.kind; cancelled.value = period.hideCancelled ? "hide" : "show";};
  sync();
  const choices = [period.kind && kindLabel(period.kind), period.hideCancelled && "中止を除く"].filter(Boolean);
  const filters = boardTools(choices.join("・") || "絞り込み",
    el("label", "訪問の種類", "hc-field", kind), el("label", "中止の表示", "hc-field", cancelled));
  kind.onchange = cancelled.onchange = async () => {
    if (await change({...period, kind: kind.value, hideCancelled: cancelled.value === "hide"}) === false) sync();
  };
  return filters;
}
function periodVisitDays(days, period) {
  if (!period.hideCancelled) return days;
  return days.map(day => {
    if (!day.by_staff) return {...day, cancelled: 0};
    const visible = Object.entries(day.by_staff).filter(([, counts]) => counts.planned || counts.done);
    return {...day, cancelled: 0, by_staff: Object.fromEntries(visible.map(([key, counts]) => [key, {...counts, cancelled: 0}]))};
  });
}
function offerScheduleReturn(nav, current, checkReturn) {
  if (!checkReturn?.current()) return;
  // Only this visit screen carries the filters. Never put the query in the URL or persistent settings.
  hc.page.checkReturn = checkReturn;
  // The list marks its return only once the open edits are settled, so a refused move leaves no mark behind.
  const open = () => {
    if (!current() || !checkReturn.current()) return;
    return hasEditors(hc.page) ? leaveEditors(hc.page, open, {current}) : checkReturn.open();
  };
  const back = (cls = "text-button") => el("button", checkReturn.label, cls, {type: "button", onclick: open});
  hc.page.returnFromEntry = back;
  nav.append(back());
}
async function showVisitMonth(date, period, current, focus, change, checkReturn) {
  const month = calendarMonthOf(date), from = calendarStart(month);
  const days = Array.from({length: Number(calendarEnd(month).slice(-2))}, (_, i) => ({date: shiftDay(from, i)}));
  shell.heading("訪問予定", "", [], [], calendarTitle(month));
  const held = heldVisitStaff(), roster = visitStaffOptions(held);
  const owner = pickList([["all", "全員"], ...roster, ["none", "担当未定"]]);
  // The month can default to all staff while the day would otherwise open on the operator.
  const selectedStaff = () => ["all", "none"].includes(owner.value) ? owner.value : Number(owner.value);
  const open = (next, key) => change(next, {...period, mode: "day", from: next,
    owner: owner.disabled ? period.owner : visitOwnerKey(selectedStaff())}, key);
  const move = (next, key) => change(next, period, key);
  const step = (label, offset) => {
    const next = sameDayOfMonth(date, offset);
    return el("button", label, "button", {type: "button", disabled: !CALENDAR_MONTH.test(calendarMonthOf(next)),
      onclick: () => move(next, "month-day")});
  };
  owner.setAttribute("aria-label", "月の訪問件数を担当で絞る");
  const nav = el("div", null, "calendar-moves", step("前の月", -1),
    el("button", "今月", "button", {type: "button", onclick: () => move(siteToday(), "month-day")}), step("次の月", 1),
    el("button", dayLabel(date) + "の予定", "button", {type: "button", onclick: () => open(date, "day-date")}),
    visitPeriodFilters(period, next => change(date, next, "period-filter")));
  const status = el("p", "月の件数を読み込んでいます。", "week-summary", {role: "status", "aria-atomic": "true"});
  const body = el("div");
  owner.disabled = true;
  nav.append(el("div", null, "day-staff", owner));
  hcMain(nav, status, body);
  offerScheduleReturn(nav, current, checkReturn);
  if (focus === "period-filter") nav.querySelector("summary").focus();
  const params = scopeParams({from, view: "month"});
  if (period.kind) params.kind = period.kind;
  const answer = await api("hc/days", params, {signal: current.signal}).catch(() => null);
  if (!current()) return;
  if (!validVisitWeek(answer?.days, days) || !answer.days[0].by_staff) {
    status.textContent = "";
    body.append(readProblem("この月の訪問件数を取得できませんでした。", null, () => move(date, "month-day")));
    return;
  }
  const rows = periodVisitDays(answer.days, period);
  const keys = new Set(roster.map(([id]) => String(id)));
  const seen = new Set(rows.flatMap(day => Object.keys(day.by_staff)));
  for (const key of seen) {
    if (key === "none" || keys.has(key)) continue;
    keys.add(key);
    owner.append(new Option(assignedName(Number(key)), key));
  }
  const initial = held ?? (globalThis.matchMedia?.("(max-width: 699px)").matches ? hc.actor : undefined);
  owner.value = initial === "none" || keys.has(String(initial)) ? String(initial) : "all";
  owner.disabled = false;
  const draw = keep => {
    const marks = [], sums = {planned: 0, done: 0, cancelled: 0};
    for (const row of rows) {
      const counts = owner.value === "all" ? row : row.by_staff[owner.value] || {};
      for (const [key, label] of Object.entries(VISIT_STATUS)) {
        if (!counts[key]) continue;
        sums[key] += counts[key];
        marks.push({date: row.date, kind: "core.visit." + key, sign: label[0], label, count: counts[key]});
      }
    }
    const grid = monthCalendar({month, months: 1, today: siteToday(), marks, selected: date,
      pick: next => open(next, "day-date"), show: (_, next) => move(next, "month-day")});
    const who = selectedStaff();
    const label = who === "all" ? "全員" : who === "none" ? "担当未定" : staffLabel(who);
    status.replaceChildren(el("strong", label + "の月計"),
      ...Object.entries(sums).filter(([key]) => !period.hideCancelled || key !== "cancelled")
        .map(([key, n]) => el("span", VISIT_STATUS[key] + " " + n + "件", "week-" + key)),
      el("span", "日付を選ぶと予定を開きます。", "sr-only"));
    body.replaceChildren(grid);
    if (keep) grid.focusDay(date);
  };
  owner.onchange = () => {
    if (!current()) return;
    chooseVisitOwner(period, selectedStaff());
    draw(false);
  };
  draw(focus === "month-day" && document.activeElement === document.body);
}

// Replacing the day or refreshing a saved visit must protect unrelated event and round drafts.
function changeScheduleDay(date, options) {
  const checkReturn = hc.page?.checkReturn;
  const period = options?.period || (hc.visitPeriod?.current?.() ? hc.visitPeriod : null);
  return leaveEditors(hc.page, () => showDay(typeof date === "function" ? date() : date, {...options, period, checkReturn}),
    {current: options?.savedTarget?.current || period?.current});
}
// Keep only the fields used to recheck identity, never the patient card or its editor.
function dayVisitRef({visit_id, patient_id, start_time, created_at, version}) {
  return {visit_id, patient_id, start_time, created_at, version};
}
const isCalendarDay = date => /^\d{4}-\d{2}-\d{2}$/.test(date || "") && date >= "0001-01-01" &&
  Number.isFinite(dayOf(date).valueOf()) && shiftDay(date, 0) === date;
// One appointment as it stands now, whatever its status. Null when the ledger no longer gives exactly that one.
// The board of the last seven days knows a visit by its number and day only, so without a patient that day is read.
async function readDayVisit(patient, visit, date) {
  const {items} = await api("hc/visits", patient ? {patient, visit} : scopeParams({date}));
  const rows = Array.isArray(items) ? patient ? items : items.filter(item => item.visit_id === visit) : [];
  const [row] = rows;
  return rows.length === 1 && row.visit_id === visit && (patient ? row.patient_id === patient : row.patient_id) &&
    isCalendarDay(row.visit_date) ? row : null;
}
// A list outlives the appointments it names. Read the visit again before leaving, so a moved or missing one is
// explained beside its link. ``wholeRound`` opens the round that the visit belongs to now. A list that knows the edition
// but not the day gives ``version`` instead of ``date``.
async function openDayVisit(button, {patient, visit, date, version = null, label, wholeRound = false, checkReturn = null}) {
  if (patient && explainPatientScope(button.parentElement, patient, button)) return;
  const page = hc.page;
  page.visitLinkNote?.remove();
  const note = el("p", "訪問を確認しています…", "state-note", {role: "status"});
  const current = careScopeGuard();
  // Only the last link pressed may leave its list.
  page.visitLinkNote = note;
  const valid = () => page.visitLinkNote === note && button.isConnected && current();
  button.after(note);
  let row;
  try {row = await readDayVisit(patient, visit, date);}
  catch {
    if (valid()) note.textContent = "訪問を確認できませんでした。通信状態を確かめて、もう一度押してください。";
    return;
  }
  if (!valid()) return;
  if (!row) {note.textContent = "この訪問を確認できません。一覧を更新してください。"; return;}
  if (version !== null && row.version !== version) {note.textContent = "訪問の記録が変わりました。一覧を更新してください。"; return;}
  const target = wholeRound && row.round_id ? {roundTarget: {date: row.visit_date, roundId: row.round_id, visits: [visit], label, current}} :
    {chartTarget: {patientId: row.patient_id, visitId: visit, date: row.visit_date, created: row.created_at,
      visitVersion: version, staff: "all", label, current}};
  const open = () => valid() && setScreen("visits", {date: row.visit_date, ...target, checkReturn});
  if (row.visit_date === date || !date && version !== null) return open();
  note.replaceChildren(`訪問日が${longDay(row.visit_date)}に変わっています。`,
    el("button", "変更後の訪問を開く", "text-button", {type: "button", onclick: open}));
}
function savedScheduleAction(record) {
  const {visit_id, event_id, visit_date, event_date, created_at, version} = record;
  const date = visit_date || event_date;
  if (!date || !Number.isSafeInteger(visit_id || event_id) || !Number.isFinite(created_at) || !Number.isSafeInteger(version)) return null;
  const current = careScopeGuard();
  const savedTarget = {current, date, visit: visit_id ? dayVisitRef(record) : null,
    event: event_id ? {id: event_id, created: created_at, version} : null};
  return {label: visit_id ? "変更した訪問を見る" : "保存した予定を見る", current,
    run: () => changeScheduleDay(date, {savedTarget})};
}
// Native reflow preserves focus but can leave a focused day or visit below the fold.
// Track only the active schedule. A reader scrolling away has chosen a different place.
function watchScheduleRotation(signal) {
  if (!signal || !globalThis.addEventListener) return;
  let width = globalThis.innerWidth, landscape = width > globalThis.innerHeight, focused = null;
  const options = {signal, passive: true, capture: true};
  const release = () => {focused = null;};
  globalThis.addEventListener("focusin", ({target}) => {
    focused = target.matches("button:focus-visible, summary:focus-visible") && !target.closest("form") &&
      target.closest(".day-nav, .day-week-content, .calendar-moves, .calendar-day, .day-staff, .visit-wrap, .time-grid-scroll") ? target : null;
  }, options);
  for (const type of ["wheel", "pointerdown", "touchstart", "compositionstart"]) globalThis.addEventListener(type, release, options);
  globalThis.addEventListener("keydown", event => {
    if (event.isComposing || ["PageUp", "PageDown", "Home", "End", "ArrowUp", "ArrowDown"].includes(event.key)) release();
  }, options);
  globalThis.addEventListener("resize", () => {
    if (width === globalThis.innerWidth) return;
    width = globalThis.innerWidth;
    const next = width > globalThis.innerHeight;
    if (landscape === next) return;
    landscape = next;
    const target = focused;
    if (!target || target !== document.activeElement || !hc.page?.contains(target) || !target.matches(":focus-visible")) return;
    const grid = target.closest(".time-grid-scroll");
    if (grid) {
      const cell = target.getBoundingClientRect(), header = grid.querySelector(".time-grid-hour").getBoundingClientRect();
      if (cell.top < header.bottom || cell.bottom > grid.getBoundingClientRect().bottom) revealTimeCell(target);
    }
    const area = scroller(), rect = target.getBoundingClientRect();
    const bottom = area === $("timeline-panel") ? area.getBoundingClientRect().bottom : area.clientHeight;
    const start = postStart(area, target);
    const end = rect.bottom - bottom + (parseFloat(getComputedStyle(area).scrollPaddingBottom) || 0);
    if (!rect.height) return;
    if (start < 0) area.scrollTop += start;
    else if (end > 0) area.scrollTop += Math.min(start, end);
  }, options);
}

async function showDay(date, {period = null, from = date, focus = "", weekOpen = false, range = null, searchTarget = null,
  visitTarget: shortcut = null, availability = null, savedTarget = null, checkReturn = null, chartTarget = null,
  roundTarget = null} = {}) {
  const current = hcScreen();
  const {signal} = current;
  closeDetail(); markPatient(null);
  // Calendar days only. Invalid deep links must not silently show another day's patients.
  if (!isCalendarDay(date)) {
    shell.heading("訪問予定");
    hcMain(readProblem("指定された日付を確認できません。日付を選び直してください。"), dayNav(""));
    return;
  }
  hc.day = date;
  watchScheduleRotation(signal);
  if (savedTarget && hc.notice) hc.notice.action = null;
  if (chartTarget?.current() && chartTarget.date === date) period = chartTarget.period;
  if (searchTarget || shortcut || roundTarget) period = null;
  // A direct jump to a saved appointment may need a different filter, but keep the comparison week.
  if (savedTarget && !savedTarget.source) period = {mode: period?.mode === "week" ? "week" : "day", from: period?.from};
  const change = (next, choice, key) => current() && changeScheduleDay(next, {period: choice, focus: key});
  if (period?.owner === "mine" && hc.actor) hc.dayStaff = {actor: hc.actor, key: hc.actor};
  else if (["none", "all"].includes(period?.owner)) hc.dayStaff = {actor: hc.actor, key: period.owner};
  if (period?.mode === "week") weekOpen = true;
  if (period?.from && from === date) from = period.from;
  const monthly = period?.mode === "month" && CALENDAR_MONTH.test(calendarMonthOf(date));
  period = hc.visitPeriod = {date, current, mode: monthly ? "month" : weekOpen ? "week" : "day",
    owner: period?.owner || "", kind: Object.hasOwn(hc.meta.visit_kinds || {}, period?.kind) ? period.kind : "",
    hideCancelled: Boolean(period?.hideCancelled)};
  if (monthly) {
    if (hc.mode === "visits") writeScreenHash();
    return showVisitMonth(date, period, current, focus, change, checkReturn);
  }
  shell.heading("訪問予定", "", [], [], longDay(date) + (date === siteToday() ? "・今日" : ""));
  // Keep all seven targets in place while comparing dates inside the same strip.
  if (from > "9999-12-25" || date < from || date > shiftDay(from, 6)) from = date > "9999-12-25" ? "9999-12-25" : date;
  period.from = from;
  if (hc.mode === "visits") writeScreenHash();
  // A sequence of date selections may share an unfinished count, never a settled result.
  // Opening a new screen, changing scope or reloading after a write starts a new range.
  const comparing = focus === "week-day" && range?.from === from;
  const weekRange = shareBadge => ({from, kind: period.kind, canShare: boardReadScope(), pending: null, hasCancelled: false, shareBadge});
  if (range?.from !== from || range.kind !== period.kind || !range.canShare()) range = weekRange(true);
  const toggle = el("button", "7日分", "button day-week", {type: "button", "aria-controls": "day-week", "aria-expanded": String(weekOpen)});
  const expanded = () => toggle.getAttribute("aria-expanded") === "true";
  toggle.onclick = () => {
    toggle.setAttribute("aria-expanded", String(!expanded()));
    period.mode = expanded() ? "week" : "day";
    if (hc.mode === "visits") writeScreenHash();
  };
  const navigate = (next, key) => current() && changeScheduleDay(next, {from, range, focus: key,
    weekOpen: key === "week-day" || expanded()});
  // Keep the dates the reader is comparing, but start a fresh count on a retry. A record that could not be looked up
  // yet is still the one the reader came for.
  const asked = {chartTarget, roundTarget};
  const retryDay = () => current() && changeScheduleDay(date, {from, weekOpen: expanded(), range: weekRange(false),
    ...(board?.unread ? asked : board?.roundsUnread ? {roundTarget: asked.roundTarget} : {})});
  const nav = dayNav(date, navigate), week = el("div", null, "day-week-content", {id: "day-week"}), body = el("div");
  nav.append(toggle);
  if (CALENDAR_MONTH.test(calendarMonthOf(date))) nav.querySelector(".day-date").before(el("button", "月表示", "button day-month",
    {type: "button", onclick: () => {
      const key = board?.querySelector(".day-visits")?.selectedStaff?.();
      return change(date, {...period, mode: "month", owner: visitOwnerKey(key) || period.owner}, "month-day");
    }}));
  nav.append(visitPeriodFilters(period, next => change(date, next, "period-filter")));
  const loading = el("p", `${longDay(date)}の予定を読み込んでいます。`, "empty is-loading", {role: "status"});
  body.append(loading);
  const dates = Array.from({length: 7}, (_, i) => ({date: shiftDay(from, i)}));
  const strip = weekStrip(date, dates, navigate, {loading: true, hasCancelled: range.hasCancelled});
  week.append(strip);
  hcMain(nav, week, body);
  offerScheduleReturn(nav, current, checkReturn);
  const target = focus === "period-filter" ? nav.querySelector("summary") : focus ? nav.querySelector(`.${focus}`) : null;
  if (target && !target.disabled) target.focus();
  if (focus === "week-day" || (target && target.disabled)) {
    toggle.setAttribute("aria-expanded", "true");
    if (comparing) strip.querySelector(".week-selected").focus({preventScroll: true});
    else {week.tabIndex = -1; week.focus();}
  }
  let board = null, dayMeetings = null, unassignedThisWeek = false;
  // The day and its weekly counts can arrive in either order. Only add a tab, never redraw a draft.
  const placeUnassigned = () => {if (unassignedThisWeek) board?.offerUnassigned?.();};
  const readWeek = async () => {
    if (!current()) return;
    // The visits below the strip may already be readable, even on the first request.
    const problem = week.querySelector(".read-problem"), retry = problem?.querySelector("button");
    const selected = strip.querySelector(".week-selected");
    const reader = trackEarlierPage(scroller(), retry || (comparing ? selected : week), body);
    // A badge already sent for one day is never used as a whole week.
    const shared = !period.kind && !retry && range.shareBadge && !range.pending && pendingBadges?.canShare() && from === pendingBadges.from &&
      pendingBadges.visitView !== "badge" && pendingBadges.visits;
    if (shared) pendingBadges.visitView = "staff";
    const pending = range.pending ||= shared || sharedBoardRead(signal => period.kind ?
      api("hc/days", scopeParams({from, view: "staff", kind: period.kind}), {signal}) : readVisitCounts(from, "staff", signal));
    const result = await pending(signal).catch(() => null);
    if (!current()) return;
    if (range.pending === pending) range.pending = null;
    const ok = validVisitWeek(result?.days, dates);
    const reading = reader();
    const restore = !reading && week.contains(document.activeElement);
    if (!ok || restore) toggle.setAttribute("aria-expanded", "true");
    if (ok) {
      const shown = periodVisitDays(result.days, period);
      range.hasCancelled = shown.some(day => day.cancelled);
      strip.showCounts(shown);
      unassignedThisWeek = shown.some(day => day.by_staff?.none);
      placeUnassigned();
      problem?.remove();
    } else if (!problem) {
      strip.showCounts(dates);
      week.append(readProblem("7日分の件数を読み込めませんでした。日付は選べます。", null, readWeek));
    }
    if (reading) reading();
    else if (restore && (ok || !retry)) selected.focus();
  };
  const meetings = el("div", null, "day-meetings",
    el("p", "会議を読込中…", "hc-quiet is-loading", {role: "status"}));
  // Visits can be opened before the separate meeting read finishes. Only a meeting needs to wait.
  const restoreChartPlace = () => {
    if (!board || !chartTarget || (chartTarget.meetingId && !dayMeetings && !meetings.querySelector(".read-problem"))) return;
    const target = chartTarget;
    chartTarget = null;
    if (awaitingChartReturn(target)) focusDayChartPlace(board, target);
  };
  const meetingJump = el("button", null, "day-jump day-meeting-jump", {type: "button", hidden: true});
  meetingJump.onclick = () => {
    const retry = meetings.querySelector("button");
    const first = board?.querySelector(".meeting-card");
    if (retry) focusReadingStart(retry, meetings);
    else if (first) focusReadingStart(first);
  };
  // The day and its meetings are separate reads. Whichever lands second joins them.
  const placeMeetings = () => {
    if (!board) return;
    if (dayMeetings) board.showMeetings(dayMeetings);
    // Without its meetings the list is incomplete: say so above it, not below the last visit.
    else if (meetings.querySelector(".read-problem")) board.querySelector(".day-entries")?.before(meetings);
  };
  const readDay = async () => {
    const [schedule, rounds] = await Promise.all([
      api("hc/schedule", scopeParams({date, actor: hc.actor}), {signal}).catch(() => null),
      api("hc/rounds", scopeParams({date}), {signal}).catch(() => null),
    ]);
    if (!current()) return;
    const data = {items: scheduleDayRows(schedule?.visits, "visit", date), events: scheduleDayRows(schedule?.events, "event", date)};
    const groups = scheduleDayRows(rounds?.items, "round", date);
    const saved = savedTarget?.current() && canFocusCareTarget() && savedTarget.date === date ? savedTarget : null;
    const eventTarget = searchTarget?.active() ? searchTarget : saved?.event;
    const hits = eventTarget && data.events ?
      data.events.filter(event => event.event_date === date && event.event_id === eventTarget.id &&
        event.created_at === eventTarget.created && (eventTarget.version == null || event.version === eventTarget.version)) : [];
    const found = hits.length === 1 ? hits[0] : null;
    const fromList = shortcut?.current() && canFocusCareTarget() && shortcut.date === date ? shortcut : null;
    const visitTarget = saved?.visit ? {next: saved.visit, source: saved.source || "saved"} : fromList;
    if (chartTarget && (chartTarget.date !== date || !awaitingChartReturn(chartTarget))) chartTarget = null;
    const wanted = roundTarget?.current() && canFocusCareTarget() && roundTarget.date === date ? roundTarget : null;
    board = dayBoard(date, data, groups && {items: groups}, meetingJump, {searchedEvent: found, visitTarget, roundTarget: wanted,
      returnStaff: chartTarget?.staff, signal, week: strip, retry: retryDay, period});
    board.querySelector(".day-visits").append(meetings);
    placeUnassigned();
    placeMeetings();
    body.replaceChildren(board);
    board.showSelectedStaff?.();
    if (availability) board.showAvailability?.(availability);
    board.focusVisit?.();
    restoreChartPlace();
    if ((searchTarget || saved?.event) && board.querySelector(".day-entries")) {
      const row = found && board.querySelector('.event-card[data-search-match="1"]');
      const list = board.querySelector(".day-visits");
      if (searchTarget) searchTarget.show(list, row, row?.querySelector(".visit-body"));
      else focusScheduleEntry(list, row, "保存した職員の予定");
    }
  };
  const readMeetings = async () => {
    const retry = meetings.querySelector("button");
    const result = await api("hc/meetings-on", scopeParams({day: date}), {signal}).catch(() => null);
    if (!current()) return;
    const restore = retry && document.activeElement === retry;
    dayMeetings = scheduleDayRows(result?.items, "meeting", date);
    preserveFollowing(scroller(), body.querySelector(".day-entries"), () => {
      meetings.replaceChildren(...(dayMeetings ? [] :
        [readProblem("この日のカンファレンス・会議を読み込めませんでした。", null, readMeetings)]));
      meetings.hidden = Boolean(dayMeetings);
      meetingJump.classList.toggle("day-jump-error", !dayMeetings);
      if (!dayMeetings) {
        meetingJump.hidden = false;
        if (meetingJump.parentNode) meetingJump.parentNode.hidden = false;
        meetingJump.textContent = "会議 " + acquisitionLabel("not_fetched");
        meetingJump.setAttribute("aria-label", meetingJump.textContent + "、再読み込みへ");
      }
      placeMeetings();
    });
    restoreChartPlace();
    if (restore) {
      if (meetingJump.hidden) focusReadingStart(nav.querySelector(".day-today"));
      else meetingJump.onclick();
    }
  };
  await Promise.all([readDay(), readMeetings(), readWeek()]);
}
function dayNav(date, navigate = next => changeScheduleDay(next)) {
  const bar = el("div", null, "day-nav", {role: "group", "aria-label": "訪問日を選択"});
  const step = (label, target, cls) => {
    const button = el("button", label, `button ${cls}`, {type: "button", disabled: !target});
    button.onclick = () => navigate(target, cls);
    return button;
  };
  const input = el("input", null, "day-date", {type: "date", value: date, min: "0001-01-01", max: "9999-12-31", "aria-label": "表示する日"});
  let typing = false;
  const change = () => {
    if (input.value && input.validity?.valid !== false && input.value !== date) {
      const next = input.value;
      Promise.resolve(navigate(next, "day-date")).then(moved => {if (moved === false) input.value = date;});
    } else input.value = date;
  };
  // Some browsers send a change after each digit of the year.
  input.onkeydown = event => {
    if (event.key === "Enter") {event.preventDefault(); typing = false; change();}
    else if (event.key === "Escape") {typing = false; input.value = date;}
    else if (/^\d$/.test(event.key)) typing = true;
  };
  input.onpointerdown = () => {typing = false;};
  input.onchange = () => {if (!typing && input.value) change();};
  input.onblur = () => {if (typing || !input.value) {typing = false; change();}};
  bar.append(step("前日", date && date > input.min ? shiftDay(date, -1) : "", "day-prev"),
    step("今日", siteToday, "day-today"), step("翌日", date && date < input.max ? shiftDay(date, 1) : "", "day-next"), input);
  return bar;
}
function weekStrip(date, days, navigate, {loading = false, hasCancelled = false} = {}) {
  const strip = el("div", null, "week-strip", {role: "group", "aria-label": "全職員の訪問件数・7日間"}), today = siteToday();
  const summary = el("div", null, "week-summary", {role: "status", "aria-atomic": "true"});
  const labels = el("span", null, "week-key", {"aria-hidden": "true"});
  strip.append(summary, labels);
  // Only a drag started on this board can suggest a new date. Never put any visit data on the clipboard.
  let moving = null;
  strip.bindMove = (handle, open) => {
    handle.draggable = true;
    handle.title = "押して日時・担当を変更、または7日分の日付にドラッグして変更内容を確認";
    handle.ondragstart = event => {
      if (!handle.isConnected || handle.disabled) return event.preventDefault();
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("application/x-visit-day", "move");
      moving = {handle, open, current: careScopeGuard()};
    };
    handle.ondragend = () => {moving = null;};
  };
  const canMove = () => moving?.handle.isConnected && !moving.handle.disabled && moving.current();
  const buttons = days.map(day => {
    const selected = day.date === date, when = dayOf(day.date), month = when.getUTCMonth() + 1;
    const button = el("button", null, "week-day" + (day.date === today ? " today" : "") + (selected ? " week-selected" : ""),
      {type: "button", "aria-current": selected ? "date" : "false"});
    const compact = el("span", null, "week-compact");
    const prefix = el("span", `${month}/`, when.getUTCDate() === 1 ? "" : "week-month");
    compact.append(el("span", null, "week-md", prefix, String(when.getUTCDate())), el("span", WEEKDAYS[when.getUTCDay()], "week-wd"));
    button.append(el("span", dayLabel(day.date), "week-date"), compact);
    button.onclick = () => {if (!selected) return navigate(day.date, "week-day");};
    if (!selected) {
      button.ondragover = event => {
        if (!canMove()) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = "move";
      };
      button.ondrop = event => {
        if (!canMove()) return;
        event.preventDefault();
        const {open} = moving;
        moving = null;
        return open(day.date);
      };
    }
    return button;
  });
  bindWeekDayKeys(buttons);
  strip.append(...buttons);
  // Change only the count cells. Replacing a focused or pressed day would
  // drop a keyboard selection or turn a tap into a click on the row below.
  const cells = days.map(() => []);
  let rows = days, busy = loading, who = "all", name = "全員";
  const draw = () => {
    const detailed = who !== "all" && rows[0]?.by_staff != null;
    const scoped = detailed || (who !== "all" && rows[0]?.planned == null);
    const owner = scoped ? (who === "none" ? "担当未定" : name) : "全員";
    const caption = owner + "の訪問件数・7日間";
    strip.setAttribute("aria-label", caption);
    const counts = ["planned", "done"].map(status => [status, VISIT_STATUS[status]]);
    if (busy ? hasCancelled : rows.some(day => day.cancelled)) counts.push(["cancelled", VISIT_STATUS.cancelled]);
    const keyLabel = scoped ? (who === "none" ? "未定" : who === hc.actor ? "自分" : "担当") : "全員";
    labels.replaceChildren(el("span", keyLabel), ...counts.map(([, word]) => el("span", word)));
    const sums = counts.map(() => 0);
    rows.forEach((day, index) => {
      const button = buttons[index], totals = [];
      for (const [i, [key, label]] of counts.entries()) {
        const value = detailed ? (day.by_staff[who]?.[key] ?? 0) : day[key], cell = cells[index][i] ||= el("span");
        sums[i] += Number.isSafeInteger(value) ? value : NaN;
        cell.textContent = busy ? "…" : String(value ?? "—");
        cell.className = value ? `week-${key}` : "week-zero";
        if (!cell.parentNode) button.append(cell);
        totals.push(label + (value == null ? acquisitionLabel("not_fetched") : `${value}件`));
      }
      cells[index][counts.length]?.remove();
      const when = longDay(day.date) + (day.date === today ? "（今日）" : "");
      button.setAttribute("aria-label", `${when} ${owner} ${busy ? "件数を読込中" : totals.join(" ")}`);
    });
    if (busy) summary.textContent = "7日分の件数を読み込んでいます。";
    else if (!sums.every(Number.isSafeInteger)) summary.textContent = owner + "の7日分の件数は未取得です。";
    else summary.replaceChildren(el("strong", owner + "の7日間"),
      ...counts.map(([key, word], i) => el("span", word + " " + sums[i] + "件", "week-" + key)));
    strip.setAttribute("aria-busy", String(busy));
  };
  strip.showCounts = records => {rows = records; busy = false; draw();};
  strip.pickStaff = (key, label) => {
    who = key; name = label;
    draw();
  };
  draw();
  return strip;
}
function visitReviewList(rows, label) {
  const list = el("ul", null, "visit-review-list", {"aria-label": label});
  for (const row of rows) {
    const line = el("li", null, "", el("b", dayLabel(row.date || row.visit_date)));
    if (row.visit_id) line.append(el("span", [row.start_time || "時刻未定", kindLabel(row.kind), staffLabel(row.staff_id),
      `訪問番号 ${row.visit_id}`].join("　")));
    if (row.existing) line.append(chip(`同日ほか${row.existing}件`, "warn"));
    if (row.leaves_round) line.append(chip("巡回から外して個別に復元", "warn"));
    if (row.absence_kind) line.append(chip(absentLabel(row.absence_kind), "warn"));
    list.append(line);
  }
  return list;
}
// A change to many visits at once leaves those already under way; each can still be changed on its own.
function underWayVisits(rows) {
  return rows?.length ? [el("h3", `進行の記録があるため残す予定　${rows.length}件`), visitReviewList(rows, "進行の記録があるため残す訪問予定")] : [];
}

function visitActionLabel(action, visit) {
  const when = visit.visit_date ? visitWhen(visit) : visit.start_time;
  return [action, visitIdentity(visit), when, visit.duplicate_patient && `訪問番号 ${visit.visit_id}`].filter(Boolean).join("　");
}
// A visit belongs to the module named by its kind. Shared kinds have no implicit owner.
function visitWorkModules() {
  return hc.enabledModules().filter(mod => mod.visitWork);
}
function visitWork(kind) {
  if (!kind?.includes(".")) return null;
  if (!kind.startsWith("core.")) return hc.visitModules(kind)[0]?.visitWork;
  const matches = visitWorkModules().filter(mod => mod.visitWork.sharedKinds?.includes(kind));
  return matches.length === 1 ? matches[0].visitWork : null;
}
// Keep the name in the schedule snapshot, with the same disambiguation as the staff picker.
function scheduledStaffName({staff_id, staff_name}) {
  if (!staff_name || !staff_id) return staff_name || assignedName(staff_id);
  const person = hc.staff.find(row => row.staff_id === staff_id);
  if (person && person.name !== staff_name) return `${staff_name}（職員ID ${staff_id}）`;
  return staffOptionLabel(person || {staff_id, name: staff_name, active: true});
}
function matchDayVisit(rows, date, next) {
  if (!Number.isSafeInteger(next.visit_id) || next.visit_id < 1) return null;
  const matches = rows.filter(row => row.visit_id === next.visit_id);
  const visit = matches[0];
  return matches.length === 1 && visit.status === "planned" && visit.visit_date === date &&
    visit.patient_id === next.patient_id && visit.start_time === next.start_time &&
    visit.created_at === next.created_at && visit.version === next.version ? visit : null;
}
function sameDayRecord(record, target) {
  return record && record.patientId === target.patientId && record.visitId === target.visitId &&
    record.meetingId === target.meetingId && record.created === target.created;
}
// Keep only the selected appointment's context for this trip. Returning reads the current schedule.
function dayChartTarget(button, day) {
  const back = {screen: "visits", ...button.dayRecord, date: hc.day, staff: day.selectedStaff?.(), gridKey: button.gridKey};
  if (hc.visitPeriod?.current?.()) {
    const {mode, from, kind, hideCancelled} = hc.visitPeriod;
    back.period = {mode, from, kind, hideCancelled, owner: visitOwnerKey(back.staff)};
  }
  const saved = day.returnWork;
  if (back.workVisit && saved?.current() && saved.date === back.date && sameDayRecord(back, saved)) back.work = saved.work;
  if (button.gridKey) back.compact = day.querySelector(".time-grid-filter").querySelector("input").checked;
  if (hc.page?.checkReturn) back.checkReturn = hc.page.checkReturn;
  return back;
}
function dayChartLink(button, row) {
  const {visit_id, meeting_id, patient_id, created_at} = row;
  button.classList.add("day-chart-link");
  button.dayRecord = {visitId: visit_id, meetingId: meeting_id, patientId: patient_id, created: created_at};
  if (visit_id) button.visitVersion = row.version;
  if (visit_id && visitWork(row.kind)?.supportsFlow?.(row)) {
    button.dayRecord.workVisit = true;
    button.dayRecord.time = row.start_time;
  }
  button.onclick = () => {
    const day = button.closest(".day-visits");
    if (!day?.isConnected || hc.mode !== "visits") return;
    // A time-grid cell can hold several visits, so the reason follows the pressed one.
    if (explainPatientScope(button.parentElement, patient_id, button.gridKey ? button : null)) return;
    return openPatient(patient_id, {back: dayChartTarget(button, day)});
  };
  return button;
}
function focusDayChartPlace(board, target) {
  const entries = board.querySelector(".day-entries");
  const matches = [...board.querySelectorAll("button")].filter(button =>
    button.gridKey === target.gridKey && sameDayRecord(button.dayRecord, target));
  const link = matches.length === 1 ? matches[0] : null;
  if (link && target.visitVersion != null && link.visitVersion !== target.visitVersion)
    return focusScheduleEntry(entries, null, target.label || "元の訪問", "の記録が変わりました。一覧を更新してください。");
  // The grid and list can both be rebuilt while this day stays on screen.
  if (link?.dayRecord.workVisit && target.work && target.current() && target.date === hc.day) {
    link.closest(".day-visits").returnWork = target;
    if (link.dayFlow) link.dayFlow.open = true;
  }
  if (!link || !target.gridKey) return focusScheduleEntry(entries, link, target.label || (target.meetingId ? "元の会議" : "元の訪問"));
  board.querySelector(".day-filters").querySelector(".board-options").open = true;
  const grid = link.closest(".day-grid");
  grid.revealField();
  const compact = grid.querySelector(".time-grid-filter").querySelector("input");
  compact.checked = target.compact;
  compact.onchange();
  focusReadingStart(link.closest(".time-grid-scroll"));
  link.focus({preventScroll: true});
  revealTimeCell(link);
}
function dayVisitButton(visit, cls, planned) {
  const button = el("button", null, planned ? cls + " day-planned-target" : cls, {type: "button"});
  if (planned) button.dataset.visitId = String(visit.visit_id);
  // Tab can center a tall visit or round member's notes behind the pinned day heading.
  button.onfocus = () => {
    if (button.matches(":focus-visible") && postStart(scroller(), button) < 0)
      button.scrollIntoView({block: "start", inline: "nearest"});
  };
  return dayChartLink(button, visit);
}
function focusDayVisit(target) {
  focusReadingStart(target, target?.closest(".round-card, .meeting-card") || target);
}
function focusScheduleEntry(list, row, label, missing = "を現在の一覧で確認できません。日時や担当を確認してください。") {
  if (row) {
    if (row.tagName.toLowerCase() !== "button") row.tabIndex = -1;
    // The return above the day can be a long scroll away, so the record that was asked for carries one too.
    const wrap = row.closest(".visit-wrap");
    const place = wrap ? wrap.querySelector(".visit-shortcuts") || wrap : row.closest(".round-card, .event-card")?.querySelector(".visit-top");
    const back = place && hc.page?.returnFromEntry?.("text-button entry-return");
    if (back) {
      hc.page.querySelector(".entry-return")?.remove();
      place.append(back);
    }
    return focusDayVisit(row);
  }
  const note = el("p", label + missing, "state-note", {role: "status", tabIndex: -1});
  list.prepend(note);
  focusReadingStart(note);
}
// Only what was recorded: a visit without a record is never called "not started". A later day has nothing to record yet.
const VISIT_PROGRESS = {departed: ["移動中", "info"], onsite: ["訪問中", "info"], blocked: ["中断", "warn"]};
// Only the visit's own card and its line on the today board ask for the missing record too; a round's row and the time grid show what was recorded.
function visitProgress(visit, missing = false) {
  if (visit.status !== "planned" || visit.progress === undefined) return null;
  const phase = visit.progress ? visit.progress.phase : "planned";
  if (phase === "planned") return missing && visit.visit_date <= siteToday() ? ["進行の記録なし", "muted"] : null;
  return Object.hasOwn(VISIT_PROGRESS, phase) ? VISIT_PROGRESS[phase] : ["進み不明", "warn"];
}
function appendVisitProgress(container, visit, missing) {
  const progress = visitProgress(visit, missing);
  if (progress) container.append(chip(...progress));
}
function visitCard(visit) {
  const box = dayVisitButton(visit, `visit-card visit-${visit.status}`, visit.status === "planned");
  const body = el("span", null, "visit-body"), top = el("span", null, "visit-top");
  top.append(el("b", visit.patient_name || "氏名未取得", "visit-name"), el("span", `患者ID ${visit.patient_id}`, "visit-id"), visitChip(visit));
  appendVisitProgress(top, visit, true);
  appendConfirmedTime(top, visit);
  const plan = el("span", null, "visit-top visit-plan", el("span", kindLabel(visit.kind), "visit-kind"),
    el("span", `担当 ${scheduledStaffName(visit)}`, "visit-line"));
  if (companionText(visit)) plan.append(el("span", companionText(visit), "visit-line"));
  if (visit.planned_minutes) plan.append(el("span", `予定の所要時間 ${visit.planned_minutes}分`, "visit-line"));
  const actual = visitActualText(visit);
  if (actual) plan.append(el("span", actual, "visit-line visit-actual-time"));
  body.append(top, plan);
  const marks = visitWork(visit.kind)?.marks?.(visit);
  if (marks) body.append(marks);
  const tags = tagChips(visit.tags);
  if (tags) body.append(tags);
  if (visit.manual_destination) body.append(el("span", "訪問先は個別に確認", "visit-caution"));
  const place = visit.current_residency?.label || [visit.address, visit.residence].filter(Boolean).join("　");
  const details = el("span", null, "visit-top visit-background");
  if (place) details.append(el("span", place, "visit-line visit-place"));
  if (visit.primary_condition) details.append(el("span", `主な病名 ${visit.primary_condition}`, "visit-line"));
  if (details.firstChild) body.append(details);
  const allergy = allergyNotice(visit.allergies, "visit-caution", "visit-line");
  if (allergy) body.append(allergy);
  if (visit.absence_kind) body.append(el("span", {hospital: "入院中", overnight: "外泊中", short_stay: "短期入所中", pause: "休止中"}[visit.absence_kind] || "不在期間", "visit-caution"));
  if (visit.caution_note) body.append(el("span", `⚠ ${visit.caution_note}`, "visit-caution"));
  if (visit.note) body.append(el("span", visit.note.split("\n")[0], "visit-note"));
  const clock = el("span", null, visit.start_time ? "visit-time" : "visit-time visit-time-none");
  if (actual) clock.append(el("span", "予定", "visit-time-none"), el("br"));
  clock.append(visit.start_time || "時刻未定");
  box.append(clock, body);
  return box;
}

const OUTPUT_FIELDSETS = {standard: "基本", address: "住所あり", contact: "連絡先あり"};
// Capture both filters for the request and its label. A late result must never be printed for a new selection.
function dayOutputForm(date, selectAll = null) {
  const form = el("form", null, "output-form"), target = el("p", null, "output-target");
  let staff, busy = false;
  const fieldset = el("select"), encoding = el("select");
  // The visit list is the core's. A module's own reports are chosen beside it, and only where one is declared.
  const reports = {"daily-visits": {label: "訪問一覧", formats: ["print", "csv"], fieldsets: OUTPUT_FIELDSETS,
    expects_visits: true},
    "weekly-visits": {label: "週の訪問一覧", formats: ["print", "csv"], fieldsets: OUTPUT_FIELDSETS},
    "monthly-visits": {label: "月の訪問一覧", formats: ["print", "csv"], fieldsets: OUTPUT_FIELDSETS},
    ...hc.meta?.reports};
  const contributed = Object.keys(reports).length > 1;
  const report = el("select"), own = () => !contributed || report.value === "daily-visits";
  for (const [value, {label}] of Object.entries(reports)) report.append(new Option(label, value));
  for (const [value, label] of [["utf-8-sig", "UTF-8"], ["cp932", "Shift_JIS系"]]) encoding.append(new Option(label, value));
  const print = el("button", "印刷する", "button"), csv = el("button", "CSVを出力", "button");
  const message = el("p", null, "state-note"); message.setAttribute("role", "status");
  const none = "担当未定の訪問だけを出力することはできません。";
  const all = el("button", "担当を全員に切り替える", "button", {type: "button"});
  all.onclick = async () => {
    if (!selectAll || staff.key !== "none") return;
    await selectAll();
    if (staff.key === "all" && form.isConnected) {
      options.open = true;
      fieldset.focus();
    }
  };
  const reload = el("button", "訪問一覧を更新する", "button", {type: "button"});
  reload.onclick = () => changeScheduleDay(date);
  const encodingField = el("label", "CSVの文字コード", null, encoding);
  report.onchange = () => {
    const {formats, fieldsets} = reports[report.value];
    fieldset.replaceChildren(...Object.entries(fieldsets).map(([value, columns]) =>
      new Option(OUTPUT_FIELDSETS[value] || columns.join("・"), value)));
    print.hidden = !formats.includes("print");
    csv.hidden = encodingField.hidden = !formats.includes("csv");
    message.textContent = "";
  };
  report.value = "daily-visits";
  report.onchange();
  const run = async (format, checkPayload = null) => {
    if (busy || !reload.hidden) return;
    if (staff.key === "none") {message.textContent = none; return;}
    const selected = staff, scope = hc.scope, actor = hc.actor, label = scopeLabel();
    const current = () => form.isConnected && staff === selected && scope === hc.scope && actor === hc.actor;
    const visits = own(), code = report.value;
    const baseBody = {report: code, format, fieldset: fieldset.value, ...(reports[code].expects_visits ? {expected_visits: selected.visits} : {}),
      scope: {date, staff_id: selected.key === "all" ? null : selected.key, ...patientFilter()}};
    const body = checkPayload ? {...baseBody, expected_check: checkPayload.expected_check, checked: checkPayload.checked} : baseBody;
    busy = print.disabled = csv.disabled = report.disabled = fieldset.disabled = encoding.disabled = true;
    message.textContent = format === "print" ? "印刷用の一覧を準備しています…" : "CSVを準備しています…";
    try {
      if (format === "print") {
        const result = await hcPost("output", body, {quiet: true});
        if (current()) {
          checks.replaceChildren();
          message.textContent = "";
          options.open = true;
          printSheet(result, selected.name, label, print, visits ? undefined : "この条件に該当する項目はありません。");
        }
      } else {
        const result = await hcOutput({...body, encoding: encoding.value});
        if (current()) {
          checks.replaceChildren();
          const found = /filename="([^"]+)"/.exec(result.disposition);
          downloadBlob(result.blob, found?.[1] || `${code}-${date}.csv`);
          message.textContent = "CSVのダウンロードを開始しました。";
        }
      }
      if (!current() && form.isConnected) message.textContent = "対象が変わったため、先ほどの一覧は開きません。出力の記録は残ります。";
    } catch (error) {
      if (!current()) return;
      if (error.code === "check_required") {
        try {
          const pre = await hcPost("output", {...baseBody, preview: true}, {quiet: true});
          if (!current()) return;
          const review = pre?.review;
          if (!review || typeof review.digest !== "string" || !/^[a-f0-9]{64}$/.test(review.digest) ||
              !Array.isArray(review.issues) || !Array.isArray(review.notices)) {
            message.textContent = "出力前の照合結果を読み込めませんでした。出力していません。";
            return;
          }
          const answers = [];
          const problem = el("p", "", "state-note", {role: "status"});
          const proceed = el("button", format === "print" ? "確かめて印刷へ" : "確かめてCSVを出力", "button button-primary", {type: "button"});
          proceed.onclick = () => {
            if (busy || !current()) return;
            const missing = answers.filter(({input, row}) => row ? !input.value : !input.checked);
            if (missing.length) {
              problem.textContent = "確かめた項目に印を付けてください。";
              missing[0].input.focus();
              return;
            }
            problem.textContent = "";
            proceed.disabled = true;
            const checked = {
              kinds: answers.filter(a => a.kind).map(a => a.kind),
              rows: Object.fromEntries(answers.filter(a => a.row).map(a => [a.row, a.input.value])),
            };
            run(format, {expected_check: review.digest, checked}).finally(() => {proceed.disabled = false;});
          };
          checks.replaceChildren(
            el("h4", "出力の前に確かめてください"),
            ...documentReview.details({}, review, answers),
            problem,
            proceed,
          );
          options.open = true;
          message.textContent = "出力前の照合で確認が必要な項目があります。内容を確認し、印を付けてから出力してください。";
        } catch {
          if (current()) message.textContent = "出力前の照合結果を読み込めませんでした。出力していません。";
        }
      } else if (error.code === "version_conflict") {
        checks.replaceChildren();
        message.textContent = "訪問一覧が変わったため、出力を中止しました。";
        options.hidden = true;
        reload.hidden = false;
        reload.focus();
      } else if (error.code === "payload_too_large") {
        message.textContent = "訪問が多すぎます。担当か患者の範囲を絞ってください。";
      } else message.textContent = error.message;
    } finally {
      busy = print.disabled = csv.disabled = report.disabled = fieldset.disabled = encoding.disabled = false;
    }
  };
  print.type = csv.type = "button";
  print.onclick = () => run("print"); csv.onclick = () => run("csv");
  if (contributed) form.append(el("label", "帳票", "output-report", report));
  form.append(el("label", "出力する項目", null, fieldset), encodingField, print, csv);
  const box = el("div", null, "output-box"), warning = el("p", null, "state-note output-warning", {role: "status"});
  const checks = el("div", null, "document-checks", {"aria-live": "polite"});
  const notes = el("div", null, "output-notes");
  const options = el("details", null, "day-output", el("summary", contributed ? "帳票の印刷・CSV" : "訪問一覧の印刷・CSV", "button"), form, checks, notes);
  const pick = (key, name, shown = []) => {
    staff = {key, name, visits: shown.map(({visit_id, version}) => ({visit_id, version}))};
    checks.replaceChildren();
    reload.hidden = true;
    target.replaceChildren(el("span", `担当　${name}`), el("span", `患者の範囲　${scopeLabel()}`));
    message.textContent = key === "none" ? none : "";
    all.hidden = key !== "none" || !selectAll;
    options.hidden = key === "none";
    const patientIds = new Map();
    const ambiguous = key !== "none" && shown.some(visit => {
      const patientName = directoryKey(visit.patient_name);
      if (patientIds.has(patientName)) return patientIds.get(patientName) !== visit.patient_id;
      patientIds.set(patientName, visit.patient_id);
      return false;
    });
    warning.hidden = !ambiguous;
    warning.textContent = ambiguous ? "同じ氏名の患者がいます。印刷・CSVに患者IDは入りません。出力前に画面で患者IDと訪問先を確かめてください。" : "";
  };
  pick("all", "全員");
  box.append(target, warning, options, message, all, reload);
  notes.append(el("p", (contributed ? "訪問一覧の" : "") + "基本の項目に住所・電話番号は含みません。出力者、対象、形式、項目、件数が台帳に記録されます。", "hc-quiet"),
    el("p", "個人情報を含みます。紙やファイルの置き忘れに注意し、使用後は回収・廃棄してください。", "hc-quiet"));
  return {box, pick};
}

// ---------- Facility rounds: the day card and its writes ----------
const absentLabel = kind => `${ABSENCE_KINDS[kind] || "不在"}中`;
const ROUND_MISMATCH = "巡回と予定が異なる訪問があります。患者ごとの訪問予定を確かめるか、「巡回を編集」で予定をそろえてください。";
const ROUND_ISSUES = {
  residency_mismatch: "巡回先と当日の入居先が一致しません。患者の入居記録と訪問予定を確認してください。",
  duplicate_patient: "同じ患者の訪問が巡回内で重複しています。患者の訪問番号と記録を確認してください。",
};
function roundMemberLabel(visit, name) {
  const hasId = name === visitIdentity(visit);
  return [visit.residency_mismatch ? "入居先が不一致" : visit.room_label,
    visit.duplicate_patient ? `重複・訪問番号 ${visit.visit_id}` : null, hasId ? null : `患者ID ${visit.patient_id}`, kindLabel(visit.kind)]
    .filter(Boolean).join("・");
}
// Completed and cancelled visits keep their own appointment when the round is rescheduled.
function roundVisitDifferences(round, visit) {
  const parts = [];
  if (visit.visit_date && visit.visit_date !== round.round_date) parts.push(dayLabel(visit.visit_date));
  if (Object.hasOwn(visit, "start_time") && visit.start_time !== round.start_time) parts.push(`予定 ${visit.start_time || "時刻未定"}`);
  if (Object.hasOwn(visit, "staff_id") && visit.staff_id !== round.staff_id) parts.push(`担当 ${scheduledStaffName(visit)}`);
  return parts.join("・");
}
// Same-name residents carry their birth date, so two people with one name are told apart.
function residentNamer(rows) {
  const count = new Map();
  for (const row of rows) count.set(row.name, (count.get(row.name) || 0) + 1);
  return row => count.get(row.name) > 1 ? `${row.name}（${row.birth_date ? row.birth_date.replaceAll("-", "/") : "生年月日未登録"}）` : row.name;
}
// A refusal names the residents it is about as "patient:<id>" fields; the screen shows who.
function roundFailure(error, names) {
  if (error.code === "invalid_fields" && error.fields.includes("staff_id")) return "担当を決めてから実施済みにしてください。「巡回を編集」で担当を選べます。";
  const who = (error.fields || []).filter(name => name.startsWith("patient:")).map(name => names.get(Number(name.slice(8))) || "台帳にない患者");
  const issue = Object.keys(ROUND_ISSUES).find(key => error.fields?.includes(key));
  const mistimed = error.code === "invalid_fields" && error.fields.some(name => name.startsWith("actual_"));
  const joined = error.fields?.includes("staff_companion") ? "選んだ担当は、次の方の訪問に同行しています。先に訪問の同行から外すか、ほかの担当を選んでください。" : "";
  const message = joined || ROUND_ISSUES[issue] || (mistimed ? "実際の時刻を確かめてください。どの訪問も実施済みにしていません。" : "") || (error.code === "invalid_fields" && error.fields.includes("round_id") ? ROUND_MISMATCH : error.message);
  return who.length ? `${message}（${who.join("、")}）` : message;
}
// What a round write left for a person to check: absent residents left out or included, other visits that day, staff events.
function roundNotes(data) {
  const record = data.record || {}, warnings = data.warnings || [], notes = [];
  const list = rows => rows.map(row => `${ledgerIdentity(row.name, row.patient_id)}・${ABSENCE_KINDS[row.absence_kind] || "不在"}`).join("、");
  // A resident is left out for an absence or because the patient's service is suspended or ended.
  const away = (record.skipped || []).filter(row => row.absence_kind), inactive = (record.skipped || []).filter(row => !row.absence_kind);
  if (away.length) notes.push(`入院・外泊・休止中の${away.length}名は含めていません（${list(away)}）。`);
  if (inactive.length) notes.push(`利用が休止・終了の${inactive.length}名は含めていません（${inactive.map(row => `${ledgerIdentity(row.name, row.patient_id)}・${PATIENT_STATUS[row.patient_status] || row.patient_status}`).join("、")}）。`);
  if (record.absent?.length) notes.push(`入院・外泊・休止中の入居者を含めています（${list(record.absent)}）。訪問できるか確かめてください。`);
  const busy = [...new Set(warnings.filter(row => row.code === "patient_has_visit").map(visitIdentity))];
  if (busy.length) notes.push(`${busy.join("、")}には、この日にほかの訪問も登録されています。`);
  const events = warnings.filter(row => row.code === "staff_unavailable");
  const overlaps = warnings.filter(row => row.code !== "staff_unavailable" && row.code !== "patient_has_visit").map(visitWarning).filter(Boolean);
  if (overlaps.length) notes.push(`${overlaps.join("。")}。`);
  if (events.length) notes.push(`担当には${events.map(conflictingEvent).join("・")}があるため、`);
  if (events.length || overlaps.length) notes.push("時間を確かめてください。");
  return notes.join("");
}
// Actual times typed for a round's completion, per operator. The review closes before the write is answered and a
// refusal can redraw the whole day, so they are kept here until the round is saved or no longer planned.
const roundActualDrafts = new Map();
const roundActualKey = round => `${hc.actor}:${round.round_id}`;
function keepRoundActuals(round, times, key = roundActualKey(round)) {
  const draft = roundActualDrafts.get(key) || new Map();
  draft.clear();
  for (const [visitId, held] of times) draft.set(visitId, held);
  if (draft.size) roundActualDrafts.set(key, draft);
  else roundActualDrafts.delete(key);
  trackPageDraft(draft, draft.size > 0, `${roundPlace(round)}の巡回の実際の時刻`);
}
// One resident's optional actual times, folded so that a long round stays a short list on a phone.
function roundActualEntry(visit, name, held) {
  const group = visitActualGroup(VISIT_ACTUAL_SPEC.map(item => {
    const wrap = field(item, held?.values[item[0]], "round-actual"), partial = held?.partial.find(input => input.name === item[0]);
    if (partial) {
      // No script can read or set a half-typed time: only the control itself carries it into the next review.
      const fresh = wrap.querySelector(`[name="${item[0]}"]`);
      partial.id = fresh.id; partial.setAttribute("aria-labelledby", fresh.getAttribute("aria-labelledby"));
      for (const mark of ["aria-invalid", "aria-describedby"]) partial.removeAttribute(mark);
      fresh.before(partial); fresh.remove();
    }
    return wrap;
  }));
  group.setAttribute("aria-label", `${name}の実際の時刻`);
  const summary = el("summary"), node = el("details", null, "round-actual", summary, group);
  const read = () => {
    const values = visitActualRead(group), problems = visitActualProblems(values, group), partial = [];
    for (const [key] of VISIT_ACTUAL_SPEC) {
      const input = group.querySelector(`[name="${key}"]`);
      if (input.validity?.badInput) partial.push(input);
      input.setCustomValidity?.(problems.includes(key) ? `${name}：${visitActualIssue(key, values, input)}` : "");
    }
    summary.textContent = problems.length ? "実際の時刻を確かめてください" : visitActualText(values) || "実際の時刻を入れる（任意）";
    return {visit_id: visit.visit_id, values, partial, problems};
  };
  read();
  return {node, group, read};
}
function roundActualEditor(round, planned, named) {
  const held = roundActualDrafts.get(roundActualKey(round));
  const entries = new Map(planned.map(visit => [visit.visit_id, roundActualEntry(visit, named(visit), held?.get(visit.visit_id))]));
  const read = () => [...entries.values()].map(entry => entry.read());
  const keep = () => keepRoundActuals(round, read()
    .filter(({values, partial}) => partial.length || Object.values(values).some(Boolean))
    .map(({visit_id, values, partial}) => [visit_id, {values, partial}]));
  // A half-typed time may raise no input event, so leaving the field checks it as well.
  for (const {group} of entries.values()) for (const type of ["input", "change", "focusout"]) group.addEventListener(type, keep);
  return {
    node: visit => entries.get(visit.visit_id).node,
    collect: () => {
      const rows = read();
      if (rows.some(({problems}) => problems.length)) return null;
      return rows.filter(({values}) => values.actual_start_time).map(({visit_id, values}) => ({visit_id, ...values}));
    },
  };
}
const roundPlace = round => [round.facility_name, round.unit_name].filter(Boolean).join(" / ");
function roundDecision(round, op, values, candidate) {
  const planned = round.visits.filter(v => v.status === "planned");
  const details = [["施設", roundPlace(round)], ["巡回", `${longDay(round.round_date)} ${round.start_time || "時刻未定"}`],
    ["担当", scheduledStaffName(round)]];
  if (op === "round.add") {
    details.push(["追加する方", candidate], ["訪問種別", kindLabel(values.kind)]);
    return {title: "この巡回に追加しますか", fields: details, accept: "1件を追加"};
  }
  const edit = op === "round.update", complete = op === "round.complete";
  if (edit) details.push(["変更後", `${values.start_time || "時刻未定"}　担当 ${assignedName(values.staff_id)}`],
    ["巡回メモ", values.note || "なし"]);
  const untouched = round.visits.length - planned.length;
  details.push(["予定の訪問", `${planned.length}件`]);
  if (untouched) details.push(["変更対象外", `実施済み・中止 ${untouched}件`]);
  const controls = [];
  let actuals = null;
  const absent = planned.filter(visit => visit.absence_kind).length;
  if (absent) controls.push(el("p", `対象のうち${absent}名に不在の記録があります。一覧で状況を確認してください。`, "round-alert"));
  if (planned.length) {
    const list = el("ol", null, "round-confirm"), named = sameNameLabels(round.visits, visit => visit.patient_name);
    if (complete) actuals = roundActualEditor(round, planned, named);
    for (const visit of planned) {
      const name = named(visit);
      const entry = el("li", null, null, el("strong", name), el("span", roundMemberLabel(visit, name)));
      const difference = roundVisitDifferences(round, visit);
      if (difference) entry.append(el("span", difference, "visit-caution"));
      if (visit.absence_kind) entry.append(el("span", absentLabel(visit.absence_kind), "visit-caution"));
      if (actuals) entry.append(actuals.node(visit));
      list.append(entry);
    }
    controls.push(list);
  }
  const title = edit ? "巡回の変更を保存しますか" : complete ? "巡回を実施済みにしますか" : "巡回を取り消しますか";
  const accept = edit ? "変更を保存" : complete ? "実施済みにする" : "巡回を取り消す";
  const description = edit ? "予定のままの訪問も、変更後の時刻と担当にそろえます。" :
    complete ? "実施した訪問だけが対象になっていることを確認してください。実際の時刻は、空欄のままでも実施済みにできます。" : "巡回と、予定のままの訪問を中止にします。";
  return {title, fields: details, description, accept, controls, collect: actuals?.collect};
}
function roundCard(round, date = round.round_date) {
  const box = el("article", null, `visit-card visit-${round.status} round-card`);
  const head = el("div", null, "visit-body"), title = el("div", null, "visit-top");
  title.append(el("b", roundPlace(round), "visit-name"), el("span", "巡回", "visit-kind"), visitChip(round));
  head.append(title, el("span", `担当 ${scheduledStaffName(round)}`, "visit-line"));
  if (round.note) head.append(el("span", round.note, "visit-note"));
  const named = sameNameLabels(round.visits, visit => visit.patient_name);
  const rows = el("ol", null, "round-visits"), names = new Map(round.visits.map(visit => [visit.patient_id, named(visit)]));
  let mismatched = false;
  for (const visit of round.visits) {
    const planned = visit.status === "planned" && (!visit.visit_date || visit.visit_date === date);
    const item = el("li"), link = dayVisitButton(visit, "round-patient", planned);
    const difference = roundVisitDifferences(round, visit);
    if (difference && visit.status === "planned") mismatched = true;
    const name = named(visit), where = [roundMemberLabel(visit, name), difference].filter(Boolean);
    const person = el("span", null, "round-person", el("b", name), el("small", where.join("・")));
    if (companionText(visit)) person.append(el("small", companionText(visit)));
    appendVisitProgress(person, visit);
    appendConfirmedTime(person, visit);
    const actual = visitActualText(visit);
    if (actual) person.append(el("small", actual, "visit-actual-time"));
    link.append(person);
    if (visit.absence_kind) link.append(el("span", absentLabel(visit.absence_kind), "visit-caution"));
    link.append(visitChip(visit));
    item.append(link);
    const marks = visitWork(visit.kind)?.marks?.(visit);
    if (marks) person.append(marks);
    const appointment = {...visit, visit_date: visit.visit_date || round.round_date};
    const tasks = visitWork(visit.kind)?.control?.(appointment, () => changeScheduleDay(round.round_date));
    if (tasks) item.append(tasks);
    appendVisitShortcuts(item, appointment, link);
    rows.append(item);
  }
  box.append(el("span", round.start_time || "時刻未定", round.start_time ? "visit-time" : "visit-time visit-time-none"), head, rows);
  if (round.status !== "planned") {keepRoundActuals(round, []); return box;}
  // A partially visible round is read-only: batch operations confirm every visit, including the hidden ones.
  if (round.partial) {
    box.append(el("p", "閲覧範囲外の訪問を含むため、この巡回の一括操作はできません。操作には事業所全体の起動が必要です。", "hc-quiet"));
    return box;
  }
  const actions = recordActions("巡回の操作", () => changeScheduleDay(round.round_date));
  const send = (op, values, candidate, candidates) => {
    if (!round.visits_digest) {actions.message.textContent = "巡回の対象を確認できません。画面を更新してください。"; return;}
    const body = {id: round.round_id, expected_version: round.version, expected_digest: round.visits_digest};
    if (values) body.values = values;
    if (op === "round.add") body.expected_candidates = candidates;
    const saved = {"round.complete": "巡回を実施済みにしました。", "round.cancel": "巡回を取り消しました。",
      "round.update": "巡回を変更しました。", "round.add": "巡回に追加しました。"}[op];
    // The operator can change before the answer; only the sender's times are cleared.
    const completing = op === "round.complete", sentKey = roundActualKey(round);
    return actions.submit({op, review: roundDecision(round, op, values, candidate), saved,
      body: completing ? times => times.length ? {...body, actuals: times} : body : body,
      clearPageDraft: completing ? () => keepRoundActuals(round, [], sentKey) : null,
      warning: roundNotes, failure: error => roundFailure(error, names)});
  };
  const complete = el("button", "巡回を実施済みにする", "button", {type: "button", "aria-haspopup": "dialog"});
  // The server completes only the planned visits, using the round's staff member when the visit has none.
  const qualified = () => round.visits.every(visit => visit.status !== "planned" ||
    canChangeDoneVisit(visit.kind, hc.staff.find(person => person.staff_id === (visit.staff_id || round.staff_id))));
  restrictToActor(complete, qualified);
  const unavailable = restrictToActor(el("span", "実施の資格とログインを確認", "state-note"), () => !qualified());
  const kept = el("p", "入力した実際の時刻が残っています。「巡回を実施済みにする」を押すと、続きから入力できます。", "hc-quiet actor-restricted");
  const showKept = () => {kept.hidden = !qualified() || !roundActualDrafts.has(roundActualKey(round));};
  showKept();
  kept.refreshActor = showKept;
  complete.onclick = async () => {await send("round.complete"); showKept();};
  for (const [issue, message] of Object.entries(ROUND_ISSUES)) {
    if (round.visits.some(v => v[issue] && (issue === "duplicate_patient" || v.status === "planned"))) {
      complete.disabled = true;
      actions.controls.append(el("p", message, "round-alert"));
    }
  }
  if (mismatched) {
    complete.disabled = true;
    actions.controls.append(el("p", ROUND_MISMATCH, "round-alert"));
  }
  const cancel = el("button", "巡回を取り消す", "text-button", {type: "button", "aria-haspopup": "dialog"});
  cancel.onclick = () => send("round.cancel");
  if (!round.visits.some(v => v.status !== "cancelled")) {
    complete.disabled = true;
    actions.controls.append(el("p", "実施できる訪問がありません。", "hc-quiet"));
  }
  if (round.visits.some(v => v.status === "done")) {
    cancel.disabled = true;
    actions.controls.append(el("p", "実施済みの訪問があるため、巡回を取り消せません。", "hc-quiet"));
  }
  const edit = el("details", null, "round-edit"), form = el("form", null, "round-fields");
  const spec = [["staff_id", "担当", "staff"], ["start_time", "開始時刻", "time"], ["note", "巡回メモ", "textarea"]];
  for (const item of spec) form.append(field(item, round[item[0]], `round-edit-${round.round_id}`));
  form.querySelector("textarea").maxLength = 500;
  const save = el("button", "巡回を保存", "button", {type: "submit", "aria-haspopup": "dialog"});
  form.append(save);
  const resetEdit = guardForm(form, "巡回の編集");
  bindEditorDraft(form, ["roundEdit", round.facility_id, round.unit_id, round.round_id, round.version, round.visits_digest]);
  form.onsubmit = async event => {
    event.preventDefault();
    const values = formValues(form, spec);
    const result = await send("round.update", {...values, start_time: values.start_time || null});
    if (result) resetEdit();
    return result;
  };
  edit.append(el("summary", "巡回を編集（担当・時刻・メモ）"), form, el("p", "予定のままの入居者の訪問も、同じ担当と時刻に変わります。", "hc-quiet"));
  const contact = round.visits_digest && visitContactAdder({round}, {label: "施設への連絡を記録", current: () => box.isConnected,
    saved: () => changeScheduleDay(round.round_date), onSaved: row => {
      contact.close();
      return visitContactSaved({...round.visits.find(visit => visit.visit_id === row.visit_id), visit_date: round.round_date}, row);
    }});
  // The round changes its planned visits together, so its buttons follow the visits' table.
  actions.controls.append(el("div", null, "schedule-buttons", canChange("core.visit", "planned", "done") ? [complete, unavailable] : null,
    canChange("core.visit", "planned", "cancelled") ? cancel : null), kept, edit, roundAdder(round, send));
  if (contact) box.append(el("div", null, "round-contact", contact.button, contact.area));
  box.append(actions.box, roundReturns(round, rows));
  return box;
}

// Before leaving the facility: the residents to look over once more, in the round's room order (#1954).
// Each row returns to the same input position as the patient link above it, so no separate navigation
// or batch completion is added; a resolved row disappears when the day reloads and the focus moves on.
const RETURN_REASONS = {save_unknown: "保存の結果を確認", unrecorded: "記録がまだ保存されていません",
  absent: "不在・再訪の判断待ち", unvisited: "まだ訪問していません"};
function roundReturns(round, rows) {
  const tail = el("section", null, "round-returns"), data = round.returns;
  if (!data || !data.items || !data.items.length) return tail;
  const people = new Set(data.items.map(item => item.patient_id));
  tail.append(el("b", `戻る部屋 ${people.size}人`, "round-returns-title"));
  if (data.incomplete) tail.append(el("p", "記録の状態を全部は確認できていません。戻る対象が増えることがあります。", "hc-quiet"));
  const list = el("ul", null, "round-returns-list");
  data.items.forEach(item => {
    const index = round.visits.findIndex(visit => visit.visit_id === item.visit_id);
    const target = index >= 0 ? rows.children[index]?.querySelector(".round-patient") : null;
    const back = el("button", `${item.room_label ? item.room_label + " " : ""}${item.patient_name}　${RETURN_REASONS[item.reason] || item.reason}`,
      "text-button round-return", {type: "button"});
    back.onclick = () => {if (target) target.click();};
    if (!target) back.disabled = true;
    list.append(el("li", null, null, back));
  });
  tail.append(list);
  if (data.followups) tail.append(el("p", `記録済みで引継ぎのある人が${data.followups}人います。再訪とは別に引き継ぎます。`, "hc-quiet"));
  return tail;
}
// A late resident joins a planned round as one more visit; the list is that day's residents not yet in it.
function roundAdder(round, send) {
  const area = el("details", null, "round-add"), form = el("form", null, "round-fields");
  const who = el("select", null, null, {required: true, "aria-label": "追加する入居者"});
  const status = el("div", null, "hc-quiet", {role: "status"});
  const add = el("button", "巡回に追加", "button", {type: "submit", disabled: true, "aria-haspopup": "dialog"});
  const kinds = plannedVisitKinds();
  const suggested = Object.hasOwn(kinds, round.suggested_kind) ? round.suggested_kind : "";
  const kindField = field(["kind", "訪問種別", "select", {"": "選択してください", ...kinds}], suggested, "round-add");
  const kind = kindField.querySelector("select");
  kind.required = true;
  form.append(el("label", "追加する入居者", "hc-field", who), kindField, add);
  const resetAdd = guardForm(form, "巡回への入居者追加");
  bindEditorDraft(form, ["roundAddResident", round.facility_id, round.unit_id, round.round_id, round.version, round.visits_digest]);
  area.append(el("summary", "入居者を巡回に追加"), status, form);
  let turn = 0, digest = "", draft = null, listedScope;
  const load = async () => {
    const request = ++turn, scope = hc.scope;
    if (digest) draft = {digest, patient: who.value, kind: kind.value};
    digest = "";
    if (!area.open) return;
    status.textContent = "入居者を読み込んでいます…";
    who.disabled = kind.disabled = add.disabled = true;
    kind.value = suggested;
    who.replaceChildren(new Option("入居者を選択", ""));
    const data = await api("hc/round-candidates",
      scopeParams({facility: round.facility_id, unit: round.unit_id ?? "", date: round.round_date})).catch(() => null);
    if (turn !== request || !area.isConnected || scope !== hc.scope) return;
    if (!data?.digest || data.facility_id !== round.facility_id || data.unit_id !== (round.unit_id ?? null) ||
        data.round_date !== round.round_date) {status.replaceChildren(readProblem("この日の入居者を読み込めませんでした。", null, load)); return;}
    digest = data.digest; listedScope = scope;
    const inRound = new Set(round.visits.filter(visit => visit.status !== "cancelled").map(visit => visit.patient_id));
    const left = data.items.filter(row => !inRound.has(row.patient_id)), name = residentNamer(left);
    for (const row of left) {
      const label = [name(row), row.room_label, `患者ID ${row.patient_id}`];
      if (row.absence_kind) label.push(absentLabel(row.absence_kind));
      if (row.patient_status && row.patient_status !== "active") label.push(`利用${PATIENT_STATUS[row.patient_status] || row.patient_status}`);
      who.append(new Option(label.filter(Boolean).join("・"), String(row.patient_id)));
    }
    status.textContent = left.length ? "" : "この範囲で追加できる入居者はいません。";
    who.disabled = kind.disabled = !left.length;
    who.value = "";
    resetAdd();
    // Closing the disclosure is not a request to discard edits. Revalidate the
    // candidate set before restoring the resident, including the current scope.
    if (draft && left.length) {
      if (draft.digest === digest && (!draft.patient || left.some(row => String(row.patient_id) === draft.patient))) {
        who.value = draft.patient;
        kind.value = draft.kind;
        add.disabled = !who.value || !kind.value;
        resetAdd.compare();
      } else if (draft.patient) status.textContent = "候補が変わりました。入居者を選び直してください。";
    }
    draft = null;
  };
  area.addEventListener("toggle", load);
  who.oninput = kind.oninput = who.onchange = kind.onchange = () => {add.disabled = !who.value || !kind.value;};
  form.onsubmit = async event => {
    event.preventDefault();
    if (!area.open || add.disabled || !digest || !who.value || !Object.hasOwn(kinds, kind.value) || listedScope !== hc.scope) return;
    const result = await send("round.add", {patient_id: Number(who.value), kind: kind.value},
      who.options[who.selectedIndex].textContent, digest);
    if (result) resetAdd();
    return result;
  };
  return area;
}

function staffEventForm(date, record, saved) {
  const kinds = hc.meta.event_kinds || {};
  const spec = [["staff_id", "職員（必須）", "staff"], ["kind", "種類（必須）", "select", kinds], ["event_date", "日付（必須）", "date"],
                ["all_day", "終日", "checkbox"], ["start_time", "開始", "time"], ["end_time", "終了", "time"],
                ["title", "予定名（必須）", "text"], ["note", "メモ", "textarea"]];
  const view = hc.view;
  const form = recordForm("staff-event", spec, record, row => {
    if (!form.isConnected || hc.view !== view) return;
    const time = row.all_day ? "終日" : `${row.start_time}〜${row.end_time}`;
    const summary = `${dayLabel(row.event_date)} ${time}、${scheduledStaffName(row)}の予定を保存しました。`;
    const warning = hc.notice?.tone === "warn" && hc.notice.text;
    showNotice(warning || summary, warning ? "warn" : "done", savedScheduleAction(row));
    return saved(row);
  }, {idField: "event_id", defaults: {event_date: date}});
  const title = form.querySelector('[name="title"]'), note = form.querySelector('[name="note"]');
  if (!record) {
    const kind = form.querySelector('[name="kind"]');
    let suggested = "";
    kind.addEventListener("change", () => {
      if (title.value.trim() && title.value !== suggested) return;
      suggested = title.value = kinds[kind.value] || "";
    });
  }
  // A kind whose module is switched off stays on its row, shown and kept, so the rest of the row can still be saved.
  if (record && !(record.kind in kinds)) {
    const select = form.querySelector('[name="kind"]'), held = el("option", `${record.kind}（今は使えない種類）`);
    held.value = record.kind; held.disabled = true; select.append(held); select.value = record.kind;
  }
  // 終日 has no times: the time inputs are cleared and locked while it is checked.
  const allDay = form.querySelector('[name="all_day"]'), times = ["start_time", "end_time"].map(name => form.querySelector(`[name="${name}"]`));
  const sync = () => {
    for (const input of times) {
      input.disabled = allDay.checked; requiredField(input, !allDay.checked);
      if (allDay.checked) input.value = "";
    }
  };
  allDay.setAttribute("data-draft-choice", "");
  allDay.setAttribute("data-draft-change", "");
  allDay.onchange = sync; sync();
  if (!record) form.fillSlot = ([id], start, end) => {
    const staff = form.querySelector('[name="staff_id"]');
    if (![...staff.options].some(option => option.value === String(id))) return null;
    staff.value = String(id);
    allDay.checked = false;
    sync();
    times[0].value = start; times[1].value = end;
    form.dispatchEvent(new Event("input", {bubbles: true}));
    return form.querySelector('[name="kind"]');
  };
  const privacy = el("p", "職員だけの予定です。予定名とメモに患者の氏名や個人情報を入れないでください。",
    "hc-quiet form-wide", {id: title.id + "-privacy"});
  title.closest(".hc-field").before(privacy);
  for (const input of [title, note]) input.setAttribute("aria-describedby", privacy.id);
  return form;
}
function eventCard(event, date, match = false) {
  const box = el("article", null, "visit-card event-card");
  if (match) box.dataset.searchMatch = "1";
  const body = el("div", null, "visit-body"), top = el("span", null, "visit-top");
  const kind = (hc.meta.event_kinds || {})[event.kind] || event.kind;
  const time = event.all_day ? "終日" : `${event.start_time}〜${event.end_time}`;
  top.append(el("b", event.title, "visit-name"), el("span", kind, "visit-kind"));
  body.append(top, el("span", `${scheduledStaffName(event)}・${time}`, "visit-line"));
  if (event.note) body.append(el("span", event.note, "visit-note"));
  const actions = recordActions("職員の予定の操作", () => changeScheduleDay(date));
  const id = `event-form-${event.event_id}`;
  const edit = el("button", "予定を編集", "text-button", {type: "button", "aria-expanded": "false", "aria-controls": id});
  const remove = el("button", "予定を削除", "text-button", {type: "button", "aria-haspopup": "dialog"});
  const holder = el("div", null, "event-editor", {hidden: true, id});
  edit.onclick = () => {
    holder.hidden = !holder.hidden;
    edit.setAttribute("aria-expanded", String(!holder.hidden));
    edit.textContent = holder.hidden ? "予定を編集" : "編集欄を閉じる";
  };
  remove.onclick = () => actions.submit({
    op: "staff-event.delete", body: {id: event.event_id, expected_version: event.version},
    review: {title: "この予定を削除しますか", fields: [["予定", event.title], ["種類", kind],
      ["日時", `${longDay(event.event_date || date)} ${time}`], ["職員", scheduledStaffName(event)]],
    description: "職員の予定表からこの1件を削除します。", accept: "予定を削除"},
    saved: "職員の予定を削除しました。"
  });
  holder.append(staffEventForm(date, event, () => changeScheduleDay(date)));
  actions.controls.append(el("div", null, "schedule-buttons", edit, remove), holder);
  box.append(el("span", event.all_day ? "終日" : event.start_time, "visit-time"), body, actions.box);
  return box;
}
// A preview describes the proposed appointment only. Lookups never update the visit.
const moveFields = [["visit_date", "変更後の日付（必須）", "date"], ["start_time", "開始時刻", "time"], ["staff_id", "担当", "staff"]];
const visitTimeSpec = ["time_confirmed", "この日時を患者に連絡済み（ルートで時刻を固定）", "checkbox", false];
function bindVisitTime(box) {
  const select = key => box.querySelector(`[name="${key}"]`);
  const contact = select("time_confirmed"), time = select("start_time"), date = select("visit_date");
  contact.setAttribute("data-no-draft", "");
  const reset = () => {contact.checked = false; contact.disabled = !time.value || !date.value;};
  time.addEventListener("input", reset);
  date.addEventListener("input", reset);
  contact.disabled = !time.value || !date.value;
  return reset;
}
const moveValues = box => {
  const values = formValues(box, moveFields);
  values.start_time ||= null;
  return values;
};
const sameMove = (a, b) => moveFields.every(([key]) => a[key] === b[key]);
const assignedName = id => id ? staffLabel(id) : "未定";
const moveWhen = data => `${longDay(data.visit_date)} ${data.start_time || "時刻未定"}`;
const moveSummary = data => `${moveWhen(data)}\n担当 ${scheduledStaffName(data)}`;

function moveEditor(visit, suggestedDate) {
  const box = el("div", null, "visit-move");
  for (const spec of moveFields) box.append(field(spec, visit[spec[0]], `move-${visit.visit_id}`));
  const date = box.querySelector('[name="visit_date"]'), time = box.querySelector('[name="start_time"]');
  const staff = box.querySelector("select");
  box.append(field(visitTimeSpec, visit.time_confirmed, `move-${visit.visit_id}`));
  const resetContact = bindVisitTime(box);
  if (suggestedDate && suggestedDate !== visit.visit_date) {
    date.value = suggestedDate;
    resetContact();
  }
  date.required = true;
  const feedback = el("p", null, "visit-move-feedback", {role: "status", tabIndex: -1});
  box.prepend(feedback);
  box.addEventListener("input", () => {feedback.textContent = "";});
  const underWay = Boolean(visitProgress(visit));
  if (underWay) {
    date.readOnly = true;
    time.readOnly = Boolean(visit.start_time);
    staff.disabled = Boolean(visit.staff_id);
    box.prepend(el("p", "進行の記録があります。開始時刻と担当のうち、未定の項目を補記できます。", "state-note"));
  }
  const clearSlots = underWay ? () => {} : visitSlotPicker(visit, box, date, time, staff, feedback, resetContact);
  return {box, clearSlots, feedback, collect() {
    const values = moveValues(box);
    if (companionIds(visit).includes(values.staff_id)) {
      feedback.textContent = COMPANION_BUSY;
      feedback.focus();
      return null;
    }
    const confirmed = box.querySelector('[name="time_confirmed"]').checked;
    if (confirmed || visit.time_confirmed) values.time_confirmed = confirmed;
    if (!sameMove(values, visit) || confirmed !== Boolean(visit.time_confirmed)) {
      clearSlots(); feedback.textContent = "";
      return values;
    }
    feedback.textContent = "日付、開始時刻、担当、連絡済みの印のいずれかを変更してください。";
    feedback.focus();
    return null;
  }};
}

async function visitPreview(visit, patientId, values) {
  const target = visit ? {id: visit.visit_id} : {patient: patientId};
  if (Object.hasOwn(values, "companions")) target.companions = companionIds(values).join() || "none";
  if (Object.hasOwn(values, "planned_minutes")) target.planned_minutes = values.planned_minutes ?? "none";
  if (visit && visit.status !== "planned" && (values.status === "planned" || values.status === "done")) target.as_planned = "1";
  const expectedKind = values.kind ?? visit?.kind;
  const result = await api("hc/visit-move-preview", {...target,
    visit_date: values.visit_date, staff_id: values.staff_id ?? "none", start_time: values.start_time || "none",
    kind: expectedKind || ""});
  const {preview, warnings} = result;
  if (!preview || preview.visit_id !== (visit?.visit_id ?? null) || preview.patient_id !== patientId
      || preview.version !== (visit?.version ?? null) || preview.kind !== expectedKind
      || !sameMove(preview, values) || !Array.isArray(warnings)) {
    throw Object.assign(new Error(HC_ERRORS.version_conflict), {code: "version_conflict"});
  }
  return result;
}

function visitReviewTokens(plan, planned) {
  // Restoring a cancelled round member as done previews the stop but does not book a planned visit.
  const tokens = {expected_day_token: plan.day_token};
  if (planned && plan.warning_token !== undefined) tokens.expected_warning_token = plan.warning_token;
  return tokens;
}

function visitChecks({warnings, same_day: others, absence_kind: absence, preview, leaves_round: detached}, leavesRound) {
  const controls = [];
  if (leavesRound || detached) controls.push(el("p", "この訪問は施設の巡回から外れます。", "state-note"));
  if (absence) controls.push(el("p", `この日は台帳で${absentLabel(absence)}です。訪問日を確認してください。`, "state-note"));
  if (others?.length) controls.push(el("h3", `同じ日のほかの訪問 ${others.length}件`),
    visitReviewList(others.map(row => ({...row, visit_date: preview.visit_date})), "同じ患者の訪問予定・実績"));
  if (warnings.length) {
    const list = el("ul", null, "move-warnings");
    for (const row of warnings) list.append(el("li", visitWarning(row) || "内容を特定できない注意事項があります。予定表を確認してください。"));
    controls.push(list);
  } else if (!absence && !others?.length) controls.push(el("p", "職員の会議・稼働条件、患者の希望に関する警告はありません。", "hc-quiet"));
  if (warnings.some(row => row.code === "staff_visit_overlap")) {
    controls.push(el("p", "日時や担当を調整するには「戻る」を押してください。"));
  }
  controls.push(el("p", !preview?.start_time || !preview.staff_id ?
    "担当と開始時刻が決まると、ほかの訪問との重なりを確認できます。" :
    "時刻未定の訪問と移動に必要な時間は、予定表で確認してください。", "hc-quiet"));
  return controls;
}

// The staff's own mark as the write leaves it. The state of the contact is worked out again after the save.
function visitTimeReview(visit, values) {
  if (!visit?.time_confirmed && !values.time_confirmed) return [];
  return [["時刻の連絡", (values.time_confirmed ?? visit.time_confirmed) ? "連絡済み・時刻を固定" : "連絡済みの印を外します"]];
}
function visitReview(visit, values, plan) {
  const fields = [["患者", visitIdentity(visit)], ["変更前", moveSummary(visit)], ["変更後", moveSummary(values)],
    ...visitTimeReview(visit, values)];
  return reviewAction({title: "訪問予定を変更しますか", fields, controls: visitChecks(plan, visit.round_id && !sameMove(visit, values)), accept: "変更を保存"});
}

Object.assign(visitContactPlan, {preview: visitPreview, tokens: visitReviewTokens, checks: visitChecks});

async function changeVisit(visit, button, status, reload, suggestedDate) {
  if (button.disabled) return;
  if (!hc.actor) {
    status.textContent = HC_ERRORS.actor_required;
    focusOperator();
    return;
  }
  const {box, collect, clearSlots, feedback} = moveEditor(visit, suggestedDate);
  const actor = hc.actor, turn = hc.view, inScope = careScopeGuard();
  const onDay = () => hc.view === turn && inScope();
  const current = () => button.isConnected && onDay();
  button.disabled = true;
  let locked = false;
  try {
    while (current()) {
      status.textContent = "";
      const values = await reviewAction({title: "訪問予定を変更", fields: [
        ["患者", visitIdentity(visit)],
        ["現在の予定", moveSummary(visit)]],
        controls: [box], accept: "変更内容を確認", collect});
      if (!values || !current()) return;
      status.textContent = "変更後の予定を確認しています…";
      const plan = await visitPreview(visit, visit.patient_id, values);
      if (!current()) return;
      const accepted = await visitReview(visit, values, plan);
      if (!current()) return;
      if (!accepted) continue;
      status.textContent = "変更を保存しています…";
      let response;
      try {
        const body = {id: visit.visit_id, expected_version: plan.preview.version, values, ...visitReviewTokens(plan, true)};
        const confirmed = values.time_confirmed ?? false;
        response = await saveRecord("visit.update", body, "visit_id", visit, visit.patient_id, row =>
          row.status === "planned" && sameMove(row, values) && row.version === visit.version + 1 &&
          (row.time_confirmed === confirmed || row.time_confirmed === Number(confirmed)));
      } catch (error) {
        if (error.code !== "visit_warnings_changed" || !current()) throw error;
        feedback.replaceChildren(el("span", HC_ERRORS.visit_warnings_changed, "state-note"));
        continue;
      }
      locked = true;
      // A staff switch replaces the button. The submitted change still affects the entire day and week.
      if (!onDay()) return;
      const note = warningText(response.record, response.warnings || []);
      showNotice(note || `訪問予定を変更しました。${moveSummary(values)}`, note ? "warn" : "done",
        savedScheduleAction(response.record));
      await refreshAfterWrite(reload);
      return;
    }
  } catch (error) {
    if (!onDay()) return;
    locked = error.code === "outcome_unknown" || error.code === "version_conflict";
    const message = error.code === "version_conflict" ? "確認中に予定が変わった可能性があります。変更は保存していません。「予定を更新する」を押して確かめてください。" :
      error.fields?.includes("companions") ? COMPANION_BUSY : error.message;
    if (!button.isConnected) {
      showNotice(message, "warn", {label: "予定を更新する", current: onDay, run: reload});
      return;
    }
    status.textContent = message;
    if (locked) status.append(el("button", "予定を更新する", "text-button", {type: "button", onclick: reload}));
  } finally {
    clearSlots();
    button.disabled = locked;
    if (button.isConnected && actor !== hc.actor) {
      status.textContent = locked ? "操作者が変わりました。予定を更新して結果を確認してください。" :
        "操作者が変わったため、変更を中止しました。もう一度確認してください。";
    }
    if (button.isConnected && document.activeElement === document.body) {
      if (locked) status.querySelector("button")?.focus();
      else button.focus();
    }
  }
}
// The day is drawn again after a contact is saved: go back to that visit while it is still planned on this day.
function visitContactSaved(visit, row) {
  showNotice("訪問前の連絡を記録しました。", "done");
  const date = visit.visit_date, stays = row.status === "planned" && row.visit_date === date;
  return changeScheduleDay(date, stays ? {savedTarget: {current: careScopeGuard(), date, source: "contact", visit: dayVisitRef({...visit, ...row})}} : {});
}
function appendVisitShortcuts(parent, visit, link, start = null) {
  const back = () => dayChartTarget(link, link.closest(".day-visits"));
  for (const mod of hc.visitModules(visit.kind)) mod.appendScheduleWork?.(parent, visit, back);
  const effort = visitWork(visit.kind)?.effort?.(visit);
  if (effort) {
    link.visitEffort = effort;
    parent.append(effort);
  }
  const task = notifEnabled(), chat = typeof chatOpenButton === "function" && chatFlowAvailable();
  const flow = visitWork(visit.kind)?.dayFlow?.(visit, back);
  const contact = visitContactAdder({visit}, {current: () => link.isConnected, saved: () => changeScheduleDay(visit.visit_date),
    onSaved: row => {contact.close(); return visitContactSaved(visit, row);}});
  // The registration is version 1. Only a visit written again has a change to explain, so an unchanged card stays short.
  const history = visit.version > 1 ? hcNav.visitHistory?.(visit.visit_id, () => link.isConnected, "変更履歴", "visit-history details-disclosure") : null;
  if (!start && !task && !chat && !flow && !contact && !history) return;
  const tools = el("div", null, "visit-shortcuts");
  parent.append(tools);
  if (start) tools.append(start);
  if (contact) {
    tools.append(contact.button);
    parent.append(contact.area);
  }
  // Quick task creation keeps the visit's patient, day and time as context; it never navigates away.
  if (task) tools.append(visitQuickTaskButton(visit));
  if (chat) tools.append(chatOpenButton(visit.patient_id, visit.patient_name, parent));
  if (flow) {
    link.dayFlow = flow;
    if (flow.preparation) tools.append(flow.preparation);
    tools.append(flow);
  }
  if (history) {
    history.querySelector("summary").setAttribute("aria-label", `変更履歴　${visitIdentity(visit)}`);
    tools.append(history);
  }
}
function visitMoveWrap(visit, reload, {allowMove = true, week} = {}) {
  const link = visitCard(visit);
  const wrap = el("div", null, "visit-wrap", link);
  // The visit was recorded as done while its editor stays open. The card and its links stay mounted, and so do drafts nearby.
  const recorded = record => {
    const card = visitCard(Object.assign(visit, record));
    link.className = card.className;
    delete link.dataset.visitId;
    link.replaceChildren(...card.children);
    wrap.querySelector(".visit-move-toggle")?.remove();
    link.dayFlow?.preparation?.remove();
    link.visitEffort?.remove();
  };
  const tasks = visitWork(visit.kind)?.control?.(visit, reload);
  if (tasks) wrap.append(tasks);
  const underWay = Boolean(visitProgress(visit));
  const movable = allowMove && visit.status === "planned" && !hc.readOnly && (!underWay || !visit.start_time || !visit.staff_id);
  if (movable) {
    const button = el("button", underWay ? "補記" : "変更", "button visit-move-toggle", {type: "button"});
    button.setAttribute("aria-label", underWay ? `未定の項目を補記　${visitIdentity(visit)}` :
      `変更　${visitIdentity(visit)}　${visit.start_time || "時刻未定"}の訪問日時・担当`);
    button.setAttribute("aria-haspopup", "dialog");
    const status = el("div", null, "visit-result", {role: "status"});
    button.onclick = () => changeVisit(visit, button, status, reload);
    if (!underWay) week?.bindMove?.(button, day => changeVisit(visit, button, status, reload, day));
    wrap.append(button, status);
  }
  // The same row stays in place when only its recorded progress changed.
  const date = visit.visit_date;
  appendVisitShortcuts(wrap, visit, link, visitRunButton(visit, unchanged => !unchanged ? reload() :
    changeScheduleDay(date, {savedTarget: {current: careScopeGuard(), date, source: "progress", visit: dayVisitRef(visit)}}), null, recorded));
  return wrap;
}
// A meeting without any attendees belongs to 未定 in the staff picker, list and time grid.
function meetingStaffSlots(row) {
  return row.staff_ids?.length ? row.staff_ids : [null];
}
// Rounds and staff events already have an editable card on this day. Jump to
// that exact card even when several entries have the same title or start time.
function gridCardButton(card, label, name) {
  const subject = label + "　担当 " + name;
  const link = el("button", null, "time-grid-event time-grid-jump",
    {type: "button", "aria-label": subject + "　一覧で詳細を見る"});
  // Meetings can arrive late and replace the table while this card stays open.
  card.gridButton = link;
  link.onclick = () => {
    if (!card.isConnected || !link.isConnected || card.gridButton !== link) return;
    const list = card.closest(".day-visits");
    list.querySelector(".time-grid-back")?.remove();
    const back = el("button", "時間表に戻る", "text-button time-grid-back", {type: "button"});
    back.onclick = () => {
      const target = card.gridButton;
      if (!target?.isConnected) return;
      target.closest(".day-grid").revealField();
      target.focus({preventScroll: true});
      revealTimeCell(target, "center");
      back.remove();
    };
    card.querySelector(".visit-top").append(back);
    card.tabIndex = -1;
    card.setAttribute("aria-label", subject);
    focusReadingStart(card);
  };
  return link;
}
function gridVisitTime(item) {
  const start = slotMinute(item.start_time);
  if (!Number.isInteger(start) || item.status !== "planned" ||
      !Number.isInteger(item.planned_minutes) || item.planned_minutes <= 0) return item.start_time;
  const end = start + item.planned_minutes;
  return item.start_time + "〜" + (end >= 1440 ? "翌 " : "") + slotClock(end % 1440);
}
// Native tab navigation can leave a sliver of the button visible behind a frozen row or column.
function revealTimeCell(button, block = "nearest") {
  const scroll = button.closest(".time-grid-scroll");
  const corner = scroll.querySelector(".time-grid-hour");
  scroll.style.scrollPadding = `${corner.offsetHeight}px 0 0 ${corner.offsetWidth}px`;
  if (button.offsetHeight + 8 > scroll.clientHeight - corner.offsetHeight) block = "start";
  button.scrollIntoView({block, inline: "nearest"});
}
// 予定と実績の時間区間。予定は予定のまま比較し、実績や表示上の00:00に変換しない（#1843）。
// 終端は含めない: 13:30 に終わる予定と 13:30 に始まる予定は重ならない。分精度で比較する。
function gridInterval(item) {
  const start = slotMinute(item.start_time);
  if (!Number.isInteger(start)) return null;
  if (item.visit_id) {
    // 訪問は確定した所要時間がある予定だけ。実績・取消・所要不明は重なりに数えない。
    if (item.status !== "planned" || !Number.isInteger(item.planned_minutes) || item.planned_minutes <= 0) return null;
    return {start, end: start + item.planned_minutes};
  }
  const end = slotMinute(item.end_time);
  if (!Number.isInteger(end) || end <= start) {
    // 日をまたぐ明示の終了だけを翌日として読む。終了と開始が同じ区間は重なりを生じない。
    if (!Number.isInteger(end) || !item.end_next_day || end >= start) return null;
    return {start, end: end + 1440};
  }
  return {start, end};
}
// 職員別の重なり判定。区間・枠への配置と分け、終端を含めない判定を共用する。
function gridOverlaps(entries) {
  const byColumn = new Map();
  for (const item of entries) {
    const column = item.staff_id ?? "none";
    if (!byColumn.has(column)) byColumn.set(column, []);
    byColumn.get(column).push(item);
  }
  const partners = new Map();
  for (const list of byColumn.values()) {
    const timed = list.map(item => [item, gridInterval(item)]).filter(([, span]) => span);
    for (let i = 0; i < timed.length; i++) {
      for (let j = i + 1; j < timed.length; j++) {
        const [a, as] = timed[i], [b, bs] = timed[j];
        if (as.start < bs.end && bs.start < as.end) {
          if (!partners.has(a.gridKey)) partners.set(a.gridKey, []);
          if (!partners.has(b.gridKey)) partners.set(b.gridKey, []);
          partners.get(a.gridKey).push(b);
          partners.get(b.gridKey).push(a);
        }
      }
    }
  }
  return partners;
}

// Preserve the actual start time within each half-hour row, including early and late appointments.
// A meeting takes the time of everyone attending, so it appears once in each attendee's column. Null meetings are unread.
function timeGrid(date, visits, rounds, events, meetings = [], cards = new Map(), scheduleReady = true) {
  const entries = [
    ...visits.map(v => ({...v, gridKey: "visit:" + v.visit_id + (v.joined ? ":" + v.staff_id : ""),
      gridTime: gridVisitTime(v), actual: visitActualText(v), label: visitIdentity(v),
      gridState: [VISIT_STATUS[v.status] || v.status, v.joined && "同行", visitProgress(v)?.[0], confirmedTimeLabel(v)].filter(Boolean)})),
    ...rounds.map(r => ({...r, gridKey: "round:" + r.round_id, card: cards.get(r),
      label: `巡回 ${roundPlace(r)}（${VISIT_STATUS[r.status] || acquisitionLabel("not_fetched")}）`})),
    ...events.map(e => ({...e, gridKey: "event:" + e.event_id, card: cards.get(e), label: e.title})),
    // The meeting has multiple attendees. Resolve each name once, just as for a visit without a snapshot name.
    ...(meetings || []).flatMap(m => meetingStaffSlots(m).map(id => ({...m, staff_id: id, staff_name: null,
      gridKey: "meeting:" + m.meeting_id + ":" + id,
      label: [meetingKindName(m.kind), ledgerIdentity(m.patient_name, m.patient_id),
        meetingTravelTotal(m)].filter(Boolean).join("　")})))];
  if (!entries.length) {
    const note = !scheduleReady ? "まだすべての予定を確認できていません。" :
      meetings ? "表示中の範囲には予定がありません。" : "表示中の範囲に訪問と職員の予定はありません。会議はまだ確認できていません。";
    return el("p", note, "hc-quiet");
  }
  const staff = new Map();
  for (const item of entries) {
    const id = item.staff_id ?? "none";
    if (!staff.has(id) || item.staff_name) staff.set(id, scheduledStaffName(item));
  }
  const table = el("table", null, "time-grid"), head = el("thead"), body = el("tbody");
  const row = el("tr", null, null, el("th", "時刻", "time-grid-hour", {scope: "col"}));
  const columns = el("colgroup", null, null, el("col"));
  for (const [id, name] of staff) {
    columns.append(el("col"));
    row.append(el("th", name, "time-grid-staff", {scope: "col", "data-staff": String(id)}));
  }
  head.append(row);
  table.append(el("caption", `${longDay(date)}の予定・開始時刻順`, "sr-only"), columns, head, body);
  const slots = new Map();
  for (let hour = 7; hour <= 19; hour++) {
    for (const half of ["00", "30"]) slots.set(`${String(hour).padStart(2, "0")}:${half}`, []);
  }
  entries.sort((a, b) => (a.start_time || "").localeCompare(b.start_time || ""));
  const overlaps = gridOverlaps(entries);
  for (const item of entries) {
    const time = item.start_time;
    const key = item.all_day ? "" : !time ? "未定" : time.slice(0, 3) + (time.slice(3) < "30" ? "00" : "30");
    if (!slots.has(key)) slots.set(key, []);
    slots.get(key).push(item);
  }
  for (const key of [...slots.keys()].sort()) {
    const tr = el("tr", null, slots.get(key).length ? "" : "time-grid-empty",
      el("th", key || "終日", "time-grid-hour", {scope: "row"}));
    const cells = new Map();
    for (const id of staff.keys()) {
      const cell = el("td");
      cells.set(id, cell); tr.append(cell);
    }
    for (const item of slots.get(key)) {
      const time = item.gridTime || [item.start_time, item.end_time].filter(Boolean).join("〜");
      const column = item.staff_id ?? "none";
      let link;
      if (item.card) {
        const label = [time || (item.all_day ? "終日" : "時刻未定"), item.label].join(" ");
        link = gridCardButton(item.card, label, staff.get(column));
      } else if (item.patient_id) {
        link = el("button", null, "time-grid-visit" + (item.status ? ` visit-${item.status}` : ""), {type: "button"});
        dayChartLink(link, item);
      } else link = el("span", null, "time-grid-event");
      link.gridKey = item.gridKey;
      link.dataset.gridKey = item.gridKey;
      if (item.actual) link.append(el("b", "予定 " + (time || "時刻未定"), "time-grid-range"),
        el("span", item.actual, "visit-actual-time"));
      else if (time) link.append(el("b", time, "time-grid-range"));
      link.append(el("span", item.label));
      if (item.gridState?.length) link.append(el("span", null, "time-grid-state",
        item.gridState.map(text => el("span", text))));
      cells.get(column).append(link);
      // 所要不明は空白を空き時間と読ませないよう示す。時刻未定・取消は重なりに数えず状態で区別する。
      if (!item.all_day && Number.isInteger(slotMinute(item.start_time)) && !item.actual && !gridInterval(item) &&
          (item.visit_id ? item.status === "planned" : !item.end_time)) {
        link.append(el("span", item.visit_id ? "所要時間は未定" : "終了は未定", "time-grid-open-end"));
      }
      const others = overlaps.get(item.gridKey);
      if (others?.length) {
        // 重なった相手へ文字一覧とタップで到達する。開く操作そのものは各行の予定に任せ、誤発火しないよう伝播を止める。
        const list = el("span", null, "time-grid-overlap", el("span", "重なり:"));
        for (const other of others) {
          const when = other.gridTime || [other.start_time, other.end_time].filter(Boolean).join("〜") ||
            (other.all_day ? "終日" : "時刻未定");
          const jump = el("button", `${when} ${other.label}`, "time-grid-overlap-link", {type: "button"});
          jump.onclick = event => {
            event.stopPropagation();
            event.preventDefault();
            const target = table.querySelector(`[data-grid-key="${other.gridKey}"]`);
            if (!target) return;
            target.scrollIntoView({block: "nearest"});
            target.focus({preventScroll: true});
          };
          list.append(jump);
        }
        cells.get(column).append(list);
      }
    }
    body.append(tr);
  }
  const scroll = el("div", null, "time-grid-scroll", {role: "region", tabIndex: 0, "aria-label": "職員別の時間表"}, table);
  scroll.addEventListener("focusin", ({target}) => {
    if (target.matches("button:focus-visible")) revealTimeCell(target);
  });
  return scroll;
}

// Moving within the table must not change the day filter, active operator or print selection.
function timeGridPicker() {
  const picker = el("select", null, "time-grid-picker", {hidden: true, "aria-label": "担当の列に移動"});
  let marked = null;
  const update = scroll => {
    const headers = [...(scroll?.querySelectorAll(".time-grid-staff") || [])];
    picker.hidden = headers.length < 2;
    picker.replaceChildren();
    picker.onchange = null;
    if (picker.hidden) {marked = null; return;}
    const ids = headers.map(th => th.getAttribute("data-staff"));
    const cols = scroll.querySelectorAll("col");
    const mark = id => {
      marked = ids.includes(id) ? id : null;
      headers.forEach((th, i) => {
        th.classList.toggle("is-target", ids[i] === marked);
        cols[i + 1].classList.toggle("is-target", ids[i] === marked);
      });
    };
    mark(marked);
    picker.append(new Option(`担当の列へ（${ids.length}列）`, ""),
      ...headers.map((th, i) => new Option(th.textContent, ids[i])));
    picker.onchange = () => {
      const header = headers[ids.indexOf(picker.value)];
      if (!header) return;
      mark(picker.value);
      // Keep the same time in view, including when a frozen header covers the destination.
      scroll.scrollLeft += header.getBoundingClientRect().left - scroll.querySelector(".time-grid-hour").getBoundingClientRect().right;
      picker.value = "";
    };
  };
  return {picker, update};
}

// Two different records share the panel: a patient's meeting and a staff member's own time. Only one form is open at a time.
function dayEntryForms(date, reload) {
  const kinds = hc.meta.event_kinds || {}, blocking = hc.meta.unavailable_events;
  const free = blocking ? Object.keys(kinds).filter(code => !blocking.includes(code)).map(code => kinds[code]) : [];
  const conference = Object.keys(hc.meta.meeting_kinds || {}).length ? scheduleConference(date, null, reload) : null;
  const own = el("details", null, "map-times day-staff-event", el("summary", "職員の予定を追加"), staffEventForm(date, null, reload));
  own.open = !conference;
  const forms = [conference, own].filter(Boolean);
  for (const box of forms) box.addEventListener("toggle", () => {
    if (box.open) for (const other of forms) if (other !== box) other.open = false;
  });
  return [
    ...(conference ? [el("h4", "患者ごとの会議"), el("p", "会議の時間は、出席する職員の訪問可能な時間から除きます。", "hc-quiet"), conference] : []),
    el("h4", "職員だけの予定"), el("p", "休み・研修などの時間は、この職員の訪問可能な時間から除きます" +
      (free.length ? `（種類が${free.map(name => `「${name}」`).join("")}のときは除きません）。` : "。"), "hc-quiet"), own];
}

function dayTools(date) {
  const box = el("div", null, "day-tools"), panels = [];
  const addPanel = (label, id, cls, open = null) => {
    const button = el("button", label, "button", {type: "button", "aria-controls": id, "aria-expanded": "false"});
    const contents = el("div", null, "day-panel-content");
    const back = el("button", null, "text-button day-panel-return", {type: "button"},
      icon("chevron"), el("span", "予定の操作に戻る"));
    const panel = el("div", null, cls, {id, hidden: true, role: "region", tabIndex: -1,
      "aria-label": label.replace(/^＋ /, "")}, contents, back);
    const show = visible => {
      panel.hidden = !visible;
      button.setAttribute("aria-expanded", String(visible));
    };
    // Cancelling a day change must uncover the edited field without reloading the picker.
    panel.revealField = () => show(true);
    button.onclick = () => {
      show(panel.hidden);
      if (panel.hidden) return;
      open?.();
      const scroll = panel.querySelector(".time-grid-scroll");
      focusReadingStart(scroll || panel, box);
      // A tall table may hide its controls. Leave room for the frozen header and at least one entry.
      if (scroll?.clientHeight) {
        const area = scroller(), offset = postStart(area, contents);
        const room = scroll.clientHeight - scroll.querySelector("thead").offsetHeight - 44;
        if (offset < 0 && -offset <= Math.min(room, scroll.clientHeight / 2)) area.scrollTop += offset;
      }
    };
    back.onclick = () => {
      const menu = box.closest(".board-options");
      if (menu) menu.open = true;
      button.focus({preventScroll: true});
      button.scrollIntoView({block: "nearest"});
    };
    panel.onkeydown = event => {
      if (event.key !== "Escape" || event.defaultPrevented || event.isComposing || event.keyCode === 229 ||
          event.target.closest("input, select, textarea, details")) return;
      event.preventDefault(); event.stopPropagation();
      back.click();
    };
    box.append(button);
    panels.push(panel);
    return contents;
  };
  const grid = addPanel("時間表", "day-grid", "day-grid");
  const compact = el("input", null, "", {type: "checkbox"});
  const rows = el("div");
  const filter = el("label", null, "hc-check time-grid-filter", compact, el("span", "開始予定のない行を隠す"));
  const columns = timeGridPicker();
  grid.append(el("div", null, "time-grid-actions", filter, columns.picker), rows);
  const trim = () => {
    for (const row of rows.querySelectorAll(".time-grid-empty")) row.hidden = compact.checked;
  };
  compact.onchange = trim;
  const drawGrid = table => {
    const before = rows.querySelector(".time-grid-scroll");
    const scroll = before && {left: before.scrollLeft, top: before.scrollTop, focused: document.activeElement === before,
      key: before.contains(document.activeElement) && document.activeElement.gridKey};
    rows.replaceChildren(table);
    filter.hidden = !rows.querySelector(".time-grid-empty");
    trim();
    const after = rows.querySelector(".time-grid-scroll");
    columns.update(after);
    if (scroll && after) {
      after.scrollLeft = scroll.left; after.scrollTop = scroll.top;
      if (scroll.focused) after.focus({preventScroll: true});
      else if (scroll.key) {
        const same = [...after.querySelectorAll("button")].find(link => link.gridKey === scroll.key);
        if (same) {
          same.focus({preventScroll: true});
          revealTimeCell(same);
        }
      }
    }
  };
  const form = addPanel("＋ 会議・研修・休み", "day-event", "card event-add");
  form.append(...dayEntryForms(date, () => changeScheduleDay(date)));
  for (const {visitWork: work} of visitWorkModules()) {
    if (!work.collection || hc.readOnly) continue;
    const entry = work.collection(date, saved => {
      hc.dayStaff = {actor: hc.actor, key: saved.staff_id ?? "none"};
      return changeScheduleDay(saved.visit_date);
    });
    addPanel("＋ 集金のみ", "day-collection", "card collection-add", entry.load).append(entry.box);
  }
  // A time suggestion only fills an untouched form. Use the same review and save as a manual entry.
  const draft = (meeting, ids, start, end) => {
    const details = form.querySelector(meeting ? ".day-conference" : ".day-staff-event");
    const entry = meeting ? details : details?.querySelector("form");
    if (!entry || hc.readOnly) return {error: "入力欄を開けません。訪問予定を更新してください。"};
    if (hasEditors(form) || form.querySelector('[aria-busy="true"]')) {
      return {error: "入力中の予定があります。「時間表・予定追加」から内容を確認してください。"};
    }
    const target = entry.fillSlot(ids, start, end);
    if (!target) return {error: "職員を確認できませんでした。訪問予定を更新してください。"};
    form.closest(".event-add").revealField();
    details.open = true;
    return {target, details};
  };
  return {box, drawGrid, panels, draft};
}

// A meeting stays named even when the module that offers its kind is switched off.
const meetingKindName = kind => hc.meta?.meeting_kinds?.[kind] || {
  "core.discharge_conference": "退院前カンファレンス",
  "core.care_team_meeting": "サービス担当者会議",
  "core.death_conference": "デスカンファレンス",
}[kind] || kind || "会議";
function meetingCard(row) {
  const attendance = hc.meta?.meeting_attendance || {attend: "出席", absent_with_reply: "欠席して照会に回答", absent: "欠席"};
  const who = el("button", ledgerIdentity(row.patient_name, row.patient_id), "text-button", {type: "button"});
  dayChartLink(who, row);
  const top = el("span", null, "visit-top", el("b", meetingKindName(row.kind), "visit-name"), el("span", "会議", "visit-kind"));
  if (row.attendance && attendance[row.attendance]) top.append(chip(attendance[row.attendance]));
  const span = [row.start_time, row.end_time].filter(Boolean).join("〜");
  const lines = [[`出席 ${(row.staff_ids || []).map(assignedName).join("・") || "未定"}`, span].filter(Boolean).join("・"), row.place,
    meetingTravelText(row) && `${meetingTravelTotal(row)}（${meetingTravelText(row)}）`].filter(Boolean);
  const body = el("div", null, "visit-body", top, el("span", null, "visit-top", who), lines.map(line => el("span", line, "visit-line")));
  if (row.note) body.append(el("span", row.note, "visit-note"));
  return el("article", null, "visit-card event-card meeting-card",
    el("span", row.start_time || "時刻未定", row.start_time ? "visit-time" : "visit-time visit-time-none"), body);
}

// The day and the rounds are separate reads. Only a displayed round replaces
// individual cards. Check both directions before hiding any card or offering a batch action.
function dayRoundsMatch(date, visits, rounds) {
  const ids = new Set(rounds.map(round => round.round_id));
  const remaining = new Map(visits.filter(visit => ids.has(visit.round_id)).map(visit => [visit.visit_id, visit]));
  for (const round of rounds) {
    if (!Array.isArray(round.visits) || (round.round_date && round.round_date !== date)) return false;
    for (const member of round.visits) {
      // Older rounds can retain a member from another day. Its own date is shown on the round.
      if (member.visit_date && member.visit_date !== date) continue;
      const visit = remaining.get(member.visit_id);
      if (!visit || visit.round_id !== round.round_id || visit.version !== member.version ||
          visit.patient_id !== member.patient_id || visit.status !== member.status) return false;
      remaining.delete(member.visit_id);
    }
  }
  return remaining.size === 0;
}

// A list elsewhere names its round by number. Never stand in the day's first round or patient for it.
function matchDayRound(rounds, {roundId, facilityId, created, visits}) {
  const matches = rounds.filter(round => round.round_id === roundId), round = matches[0];
  return matches.length === 1 && (facilityId == null || round.facility_id === facilityId) &&
    (created == null || round.created_at === created) &&
    (!visits || round.visits.some(visit => visits.includes(visit.visit_id))) ? round : null;
}

// The tab list, native picker and shortcuts all select the same filter. The board
// owns changes to that filter and checks for unsaved edits before switching.
function dayStaffControls(staff, selected, selectStaff, entriesBox) {
  const operator = hc.actor;
  const people = el("div", null, "day-staff");
  const strip = tabs([["all", "全員"]], selected(), selectStaff, {label: "予定を見る職員", controls: entriesBox.id});
  const buttons = new Map([["all", strip.firstElementChild]]);
  const select = el("select", null, null, {"aria-label": "職員一覧から予定を見る"});
  const picker = el("label", null, "day-staff-picker", {title: "職員一覧から予定を見る"},
    icon("patients"), el("span", "職員一覧"), icon("chevron"), select);
  select.append(new Option("全員", "all"));
  select.onchange = async () => {
    const key = [...buttons.keys()][select.selectedIndex];
    if (key === undefined || await selectStaff(key) === false) select.value = String(selected());
  };
  people.append(strip, picker);
  // While browsing the other tabs, keep the owner of the displayed schedule unambiguous.
  const owner = el("strong", null, "day-staff-owner", {hidden: true});
  strip.updateSelectionLabel = () => {
    const tab = buttons.get(selected());
    if (!tab || !strip.isConnected || people.hidden) return;
    const left = tab.offsetLeft - strip.scrollLeft;
    const visible = left >= -1 && left + tab.offsetWidth <= strip.clientWidth + 1;
    if (owner.hidden !== visible) owner.hidden = visible;
  };
  strip.addEventListener("scroll", strip.updateSelectionLabel, {passive: true});
  const reveal = () => {
    const tab = buttons.get(selected());
    if (tab && strip.isConnected && !people.hidden) revealTab(strip, tab, 4);
    strip.updateSelectionLabel();
  };
  const shortcuts = el("div", null, "day-staff-shortcuts");
  const staffShortcut = (key, label, description, cls) => {
    const button = el("button", label, "button " + cls, {type: "button", "aria-label": description});
    button.onclick = async () => {
      const focused = document.activeElement === button;
      if (await selectStaff(key) === false || !focused || !strip.isConnected) return;
      buttons.get(key)?.focus({preventScroll: true});
    };
    return button;
  };
  let displayed;
  const sync = () => {
    const who = selected();
    for (const [key, name] of staff) {
      if (buttons.has(key)) continue;
      const pick = strip.appendTab(key, name);
      if (key === operator) {
        pick.classList.add("day-staff-self");
        pick.setAttribute("aria-label", name + "（自分）");
      }
      buttons.set(key, pick);
      select.append(new Option(key === operator ? name + "（自分）" : name, String(key)));
    }
    people.hidden = !staff.size;
    picker.hidden = staff.size <= 3;
    const changed = displayed !== who;
    const name = staff.get(who) || "全員";
    owner.textContent = name + "の予定";
    if (select.value !== String(who)) select.value = String(who);
    for (const [key, pick] of buttons) {
      pick.setAttribute("aria-selected", String(who === key));
      pick.tabIndex = who === key ? 0 : -1;
    }
    if (!people.hidden) {
      entriesBox.setAttribute("role", "tabpanel");
      entriesBox.setAttribute("aria-label", owner.textContent);
      if (changed || !strip.contains(document.activeElement) || document.activeElement === buttons.get(who)) reveal();
      else strip.updateSelectionLabel();
    }
    // A late meeting can add a tab. Keep the shortcut under the user's finger.
    if (!changed) return;
    displayed = who;
    shortcuts.replaceChildren();
    if (who !== operator && staff.has(operator)) shortcuts.append(
      staffShortcut(operator, "自分の予定", `自分の予定を見る（${staff.get(operator)}）`, "day-staff-mine"));
    if (who !== "all") shortcuts.append(staffShortcut("all", "全員に戻す",
      `担当 ${staff.get(who)} の絞り込みを解除して全員に戻す`, "day-staff-clear"));
  };
  return {people, owner, shortcuts, sync, reveal};
}

function dayBoard(date, data, roundsData, meetingJump, {searchedEvent, visitTarget, roundTarget, returnStaff, signal, week, period,
  retry = () => changeScheduleDay(date)} = {}) {
  const wantedRound = roundTarget && roundsData ? matchDayRound(roundsData.items || [], roundTarget) : null;
  // Never present a batch action as applying only to the visible part of a round: a split one is listed visit by visit.
  if (roundsData) roundsData = {...roundsData, items: (roundsData.items || []).filter(round => !round.split)};
  const board = el("div", null, "day-board"), list = el("section", null, "day-visits");
  const entriesBox = el("div", null, "day-entries", {id: "day-entries"});
  const targetLabel = visitTarget?.source === "saved" ? "変更した訪問" :
    visitTarget?.source === "chat" ? "チャットで選んだ訪問" :
    visitTarget?.source === "run" ? "元の訪問" :
    visitTarget?.source === "progress" ? "閉じた訪問" :
    visitTarget?.source === "contact" ? "連絡を記録した訪問" :
    visitTarget?.source === "checks" ? "「予定チェック」で選んだ訪問" :
    visitTarget?.source === "next" ? "次の訪問" : "「今日の対応」で選んだ訪問予定";
  list.setAttribute("aria-label", "この日の訪問・会議と職員の予定");
  // Meetings do not depend on the visits below: a day whose visits cannot be shown still lists them.
  board.showMeetings = rows => list.append(...rows.map(meetingCard));
  if (!data?.items || (roundsData && !dayRoundsMatch(date, data.items, roundsData.items))) {
    const problem = data?.items ? "訪問と巡回の内容が一致しません。" :
      data?.events ? "この日の訪問を読み込めませんでした。" : "この日の訪問と職員の予定を読み込めませんでした。";
    const notice = readProblem(problem, null, retry);
    board.unread = true;
    list.append(notice, entriesBox);
    for (const event of data?.events || []) entriesBox.append(eventCard(event, date, event === searchedEvent));
    // Closing a visit asked for no search: a day that could not be read says only that, never that the visit is not in it.
    if (visitTarget?.next) board.focusVisit = () => visitTarget.source === "progress" ?
      focusReadingStart(notice.querySelector("button"), notice) : focusScheduleEntry(entriesBox, null, targetLabel);
    else if (roundTarget) board.focusVisit = () => focusReadingStart(notice.querySelector("button"), notice);
    board.append(list);
    return board;
  }
  const route = routeCard(date), output = dayOutputForm(date, () => selectStaff("all"));
  const filtered = period?.kind || period?.hideCancelled;
  if (filtered) {
    const matches = row => (!period.kind || row.kind === period.kind) && (!period.hideCancelled || row.status !== "cancelled");
    data = {...data, items: data.items.filter(matches)};
    if (roundsData) roundsData = {...roundsData, items: roundsData.items.filter(round =>
      round.visits.length && round.visits.every(row => row.visit_date === date && matches(row)))};
    route.card.append(el("p", "種類と中止の絞り込みは地図・ルートには反映されません。訪問一覧を出力するには絞り込みを解除してください。", "state-note"));
  } else route.card.append(output.box);
  const outstanding = visitWorkModules().map(mod => mod.visitWork.outstanding?.(date)).filter(Boolean);
  for (const panel of outstanding) route.card.append(panel.box);
  if (route.panel) board.append(route.panel);
  board.append(list, route.card);
  // A failed rounds read still leaves individual visits visible.
  const events = data.events || [], roundsFailed = !roundsData, tools = dayTools(date);
  board.roundsUnread = roundsFailed;
  const failures = [];
  if (data.events === null) failures.push("職員の予定を読み込めませんでした。");
  if (roundsFailed) failures.push("巡回を読み込めませんでした。巡回の訪問は1件ずつ表示しています。");
  const bar = el("div", null, "day-filters"), counts = el("span", null, "chips", {role: "status", "aria-atomic": "true"});
  const booked = new Map([...visitGridRows(data.items, data.items, "all"), ...(roundsData?.items || []), ...events]
    .map(item => [item.staff_id ?? "none", scheduledStaffName(item)]));
  // Keep the roster in the same order on every date. Also retain a selected colleague on days with no bookings.
  const held = returnStaff ?? heldVisitStaff();
  const staff = new Map(visitStaffOptions(held));
  for (const [key, name] of booked) staff.set(key, name);
  if (held === "none") staff.set("none", assignedName(null));
  let who = dayStaffStart(staff, booked, returnStaff);
  // A round is one card only for the staff member who makes all of its visits.
  const roundShown = round => who === "all" || ((round.staff_id ?? "none") === who &&
    round.visits?.every(visit => (visit.staff_id ?? "none") === who));
  list.selectedStaff = () => who;
  // Follow a shortcut for this day only. A count without a specific visit covers all staff.
  if (visitTarget) {
    const {source, next, allStaff} = visitTarget;
    const explicitDate = ["saved", "checks", "chat", "progress", "contact", "run"].includes(source);
    const visit = next && (explicitDate || date === siteToday()) && matchDayVisit(data.items, date, next);
    // Closing a visit is no request to see another list, so a row that is gone leaves the filter alone.
    if (who !== "all" && (visit || source !== "progress")) {
      who = !visit || allStaff ? "all" : visitIncludes(visit, who) ? who : visit.staff_id ?? "none";
    }
    if (visitTarget.next) board.focusVisit = () => {
      const row = visit && entriesBox.querySelector(`.day-planned-target[data-visit-id="${visit.visit_id}"]`);
      if (source === "run" && row && visitTarget.current() && scopeAllowsPatient(visit.patient_id)) {
        const start = row.closest(".visit-wrap")?.querySelector(".visit-run-start");
        if (start?.resumeRun && !start.disabled) return start.resumeRun(visitTarget.place).catch(fail);
      }
      focusScheduleEntry(entriesBox, row, targetLabel);
    };
  }
  if (searchedEvent && who !== "all") who = searchedEvent.staff_id;
  if (roundTarget) {
    const {label} = roundTarget, shown = wantedRound && !wantedRound.split;
    // Meetings that arrive later must not bring back the colleague chosen before, whose list lacks this round.
    returnStaff = who = shown && roundShown(wantedRound) ? who : "all";
    const reason = roundsFailed ? "を読み込めませんでした。" : wantedRound ?
      "は、一部の患者だけが表示範囲にあるため、訪問ごとに並べています。" : "を現在の一覧で確認できません。";
    board.focusVisit = () => focusScheduleEntry(entriesBox, shown && placed.find(entry =>
      entry.source?.round_id === wantedRound.round_id).card, label, `${reason}${longDay(date)}のすべての訪問を表示しています。`);
  }
  const operator = hc.actor, turn = hc.view;
  const selectStaff = key => {
    const current = () => hc.actor === operator && hc.view === turn;
    if (!current()) return false;
    const remember = () => {
      searchedEvent = visitTarget = returnStaff = null;
      if (period) chooseVisitOwner(period, key);
      else hc.dayStaff = {actor: hc.actor, key};
    };
    if (who === key) {remember(); return;}
    return leaveEditors(entriesBox, () => {
      remember();
      who = key; route.pick(key); draw();
    }, {also: route.panel, current});
  };
  const controls = boardTools("時間表・予定追加", tools.box);
  const openings = dayAvailability(date, () => who, tools.draft, signal, (day, options) => changeScheduleDay(day, options));
  board.showAvailability = openings.show;
  const {people, owner, shortcuts, sync: markStaff, reveal} = dayStaffControls(staff, () => who, selectStaff, entriesBox);
  board.showSelectedStaff = reveal;
  bar.append(el("div", null, "day-overview", owner, shortcuts, counts), openings.button, controls);
  // Closing the filters must not conceal an active form, a pending save or its result.
  list.append(people, bar);
  if (failures.length) list.append(readProblem(failures.join(""), null, retry));
  list.append(openings.panel, ...tools.panels, entriesBox);
  // One order for everything on the day: all-day first (""), then by time, untimed last.
  const orderOf = entry => entry.time ?? "99:99";
  let meetings = null, placed = [], gridRows = [];
  const meetingCount = meetingJump || el("span", null, "chip");
  const scheduleReady = !failures.length;
  const empty = el("p", null, "empty");
  const shownMeetings = () => (meetings || []).filter(row => who === "all" ||
    meetingStaffSlots(row).some(id => (id ?? "none") === who));
  const meetingEntries = () => shownMeetings().map(row => ({time: row.start_time || null, card: meetingCard(row)}));
  const drawMeetingTotals = () => {
    const rows = shownMeetings();
    counts.hidden = !(booked.size || meetings?.length || (meetingJump && !meetingJump.hidden));
    if (meetings) {
      meetingCount.hidden = !rows.length;
      meetingCount.textContent = "会議 " + rows.length + "件";
      if (meetingJump) meetingJump.setAttribute("aria-label", meetingCount.textContent + "、表示中の最初の会議へ");
    }
    const cards = new Map(placed.filter(entry => entry.source).map(entry => [entry.source, entry.card]));
    tools.drawGrid(timeGrid(date, ...gridRows, meetings &&
      rows.map(row => who === "all" ? row : {...row, staff_ids: row.staff_ids?.filter(id => id === who)}), cards, scheduleReady));
    const complete = scheduleReady && meetings !== null;
    if (!placed.length && (complete || who !== "all")) {
      empty.className = complete ? "empty" : "hc-quiet";
      empty.textContent = !complete ? `${staff.get(who)}の予定をすべて確認できていません。` :
        who === "all" ? "表示中の範囲に訪問・会議と職員の予定は登録されていません。" :
        `${staff.get(who)}の予定は表示中の範囲にはありません。`;
      entriesBox.append(empty);
    } else empty.remove();
  };
  const addStaff = ids => {
    const before = staff.size;
    for (const id of ids) if (!staff.has(id ?? "none")) staff.set(id ?? "none", assignedName(id));
    return before !== staff.size;
  };
  board.offerUnassigned = () => {if (addStaff([null])) markStaff();};
  // The visits may already be in use when the meetings arrive. Their cards, open forms and focus stay mounted.
  board.showMeetings = rows => {
    meetings = rows;
    // Someone may have nothing but a meeting that day. They can be chosen too, and an earlier choice of them applies.
    const joining = addStaff(rows.flatMap(meetingStaffSlots));
    if (joining) {
      const chosen = (hc.dayStaff || returnStaff) && !searchedEvent && !visitTarget ? dayStaffStart(staff, booked, returnStaff) : who;
      // Redrawing the day would throw away a form being typed in, so the choice then waits.
      const typing = editingControls(entriesBox).length || editingControls(route.panel).length;
      if (chosen !== who && !typing) {who = chosen; route.pick(who); draw(); return;}
    }
    if (joining) markStaff();
    for (const entry of meetingEntries()) {
      const at = placed.findIndex(other => orderOf(other) > orderOf(entry));
      if (at < 0) {entriesBox.append(entry.card); placed.push(entry);}
      else {placed[at].card.before(entry.card); placed.splice(at, 0, entry);}
    }
    drawMeetingTotals();
  };
  const shownVisits = () => data.items.filter(visit => who === "all" || visitIncludes(visit, who));
  const drawEntries = () => {
    const shown = shownVisits();
    // A joint visit counts once, for its own staff member. A companion's list shows it beside their count.
    const own = shown.filter(visit => who === "all" || (visit.staff_id ?? "none") === who);
    const joined = shown.filter(visit => !own.includes(visit) && visit.status !== "cancelled").length;
    counts.replaceChildren(el("span", `${longDay(date)}、${staff.get(who) || "全員"}の訪問`, "sr-only"));
    for (const status of Object.keys(VISIT_STATUS)) {
      const count = own.filter(visit => visit.status === status).length;
      const label = `${VISIT_STATUS[status]} ${count}`;
      if (count && status === "planned") {
        const jump = el("button", label, "day-jump day-planned-jump", {type: "button",
          "aria-label": label + "件、表示中の最初の訪問予定へ"});
        jump.onclick = () => focusDayVisit(entriesBox.querySelector(".day-planned-target"));
        counts.append(jump);
      } else if (count || status !== "cancelled") counts.append(chip(label, status));
    }
    if (joined) counts.append(chip(`同行 ${joined}`));
    counts.append(meetingCount);
    const rounds = roundsData?.items?.filter(roundShown) || [];
    const shownEvents = events.filter(event => who === "all" || event.staff_id === who);
    const roundIds = new Set(rounds.map(round => round.round_id));
    const separate = shown.filter(visit => !visit.round_id || !roundIds.has(visit.round_id));
    const partial = !roundsFailed && separate.some(visit => visit.round_id);
    const byId = new Map(shown.map(visit => [visit.visit_id, visit]));
    placed = [
      ...rounds.map(round => ({time: round.start_time, source: round, card: roundCard({...round, visits: round.visits.map(visit =>
        ({...visit, visit_tasks: byId.get(visit.visit_id)?.visit_tasks, progress: byId.get(visit.visit_id)?.progress,
          companions: byId.get(visit.visit_id)?.companions,
          preparation: byId.get(visit.visit_id)?.preparation,
          visit_history: byId.get(visit.visit_id)?.visit_history,
          contact: byId.get(visit.visit_id)?.contact}))}, date)})),
      ...separate.map(visit => ({time: visit.start_time, card: visitMoveWrap(visit, () => changeScheduleDay(date), {allowMove: !(visit.round_id && partial), week})})),
      ...shownEvents.map(event => ({time: event.all_day ? "" : event.start_time, source: event,
        card: eventCard(event, date, event === searchedEvent)})),
      ...meetingEntries()];
    placed.sort((a, b) => orderOf(a).localeCompare(orderOf(b)));
    const cards = placed.map(entry => entry.card);
    const summaries = visitWorkModules().map(({visitWork: work}) =>
      work.summary?.(shown.filter(visit => visitWork(visit.kind) === work))).filter(Boolean);
    cards.unshift(...summaries);
    gridRows = [visitGridRows(shown, separate, who), rounds, shownEvents];
    const split = partial ? [el("p", "一部の患者だけが該当する巡回は、訪問ごとに表示します。一括操作には全員が見える範囲を選んでください。", "state-note")] : [];
    entriesBox.replaceChildren(...split, ...cards);
    drawMeetingTotals();
  };
  // The output and the uncollected list follow the staff filter. Meetings arriving later leave them as the reader set them.
  const draw = () => {
    markStaff();
    openings.pick();
    week?.pickStaff(who, staff.get(who) || "全員");
    output.pick(who, staff.get(who) || "全員", shownVisits());
    for (const panel of outstanding) panel.pick(who, staff.get(who) || "全員");
    drawEntries();
  };
  if (who !== "all") route.pick(who);
  draw();
  return board;
}
// Follow an explicit choice even on an empty day. Initially show one's own entries only when present.
function dayStaffStart(staff, booked, returnStaff) {
  const chosen = returnStaff ?? heldVisitStaff();
  if (chosen !== undefined) return chosen === "all" || staff.has(chosen) ? chosen : "all";
  return hc.actor != null && (booked.has(hc.actor) || (staff.has(hc.actor) && globalThis.matchMedia?.("(max-width: 699px)").matches))
    ? hc.actor : "all";
}
hcScreens.register("visits", {label: "訪問", order: 50,
  show: options => showDay(options.date || hc.day || siteToday(), {period: options.period, searchTarget: options.searchTarget,
    visitTarget: options.checkTarget || options.todayTarget || options.chatVisitTarget,
    checkReturn: options.checkReturn || options.chartTarget?.checkReturn, chartTarget: options.chartTarget,
    roundTarget: options.roundTarget}),
  available: () => hc.enabled, listKind: "hc"});
hcNav.openDayVisit = (...args) => openDayVisit(...args);
hcNav.readVisitPeriod = (...args) => readVisitPeriod(...args);
hcNav.writeVisitPeriod = (...args) => writeVisitPeriod(...args);
