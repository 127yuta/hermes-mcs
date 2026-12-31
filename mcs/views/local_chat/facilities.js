"use strict";
// A directory is cheap to open. Only the selected facility and task get controls or start requests.
function facilityResidentCount(count) {
  return Number.isSafeInteger(count) && count >= 0 ? `${count}人` : "人数未取得";
}

function availableFacility(facility) {
  if (hc.scope === "all") return facility;
  const stays = scopedRows(facility.residencies, "patient");
  const unit = facility.units.find(row => hc.scope === `unit:${row.unit_id}`);
  if (!stays.length && !unit && hc.scope !== `facility:${facility.facility_id}`) return null;
  const here = stays.filter(stay => stay.started_on <= siteToday());
  return {...facility, residencies: stays, residents: here.length, absent: here.filter(row => row.absence_kind).length};
}

// In a restricted scope both board reads include the operator. Refresh just those reads,
// even if the operator changes twice before the previous response comes back.
function facilityReader(host, read) {
  const {scope, scopeResolved, user} = hc;
  let turn = 0;
  const refresh = () => {
    const request = ++turn, {actor} = hc;
    const current = () => request === turn && !closingSession && user === hc.user &&
      scope === hc.scope && scopeResolved === hc.scopeResolved && (scope === "all" || actor === hc.actor);
    if (current()) return read(() => current() && host.isConnected);
  };
  if (scope !== "all") {
    host.classList.add("actor-restricted");
    host.refreshActor = refresh;
  }
  return refresh;
}

async function showFacilities(selected = null, section = "") {
  const reload = () => showFacilities(selected, section);
  if (preserveEditors(hc.page, reload, "施設の一覧")) return;
  // Without an explicit choice, the facility and panel left open before come back. Only the return button on the
  // resident's chart also brings back the scroll position and focus (once); arriving by the navigation does not.
  const place = facilityPlace(), back = selected == null && place.returning ? place.back : null;
  place.back = null; place.returning = false;
  const opening = selected ?? place.id, openSection = selected != null ? section : place.panel;
  shell.heading("施設");
  const change = scopeRequest;
  const host = el("div", "施設を読み込んでいます…", "facility-directory is-loading", {"aria-busy": "true"});
  hcMain(host);
  // Discard edits under their original operator, then reopen the current facility and tab from facilityPlace.
  hc.page.reloadForActor = () => showFacilities();
  try {
    const data = await api("hc/facilities");
    if (!host.isConnected) return;
    // The just-saved site or unit must also be available in the global scope selector.
    const select = $("hc-scope");
    if (change === scopeRequest && select.value === hc.scope) {
      const options = scopeChoices(data.items);
      if (options.some(option => option.value === hc.scope)) {
        ++facilityOptionsRevision;
        select.replaceChildren(...options);
        select.value = hc.scope;
        syncScopeName(hc.scope);
      }
      if (selected && hc.scope !== "all" && !await applyScope(hc.scope)) {
        if (host.isConnected) host.replaceChildren(readProblem("変更後の患者の範囲を確認できませんでした。", null, reload));
        return;
      }
    }
    if (!host.isConnected) return;
    const facilities = data.items.map(availableFacility).filter(Boolean);
    // Share one register per directory, starting only when a residents panel opens.
    let register;
    const patients = () => register ??= api("hc/patients").then(data => {
      if (!Array.isArray(data.items)) throw new Error("患者一覧の形式を確認できませんでした。");
      return scopedRows(data.items, "patient").filter(row => row.in_launch_scope !== false);
    }).catch(error => { register = null; throw error; });
    const tools = el("div", null, "facility-tools");
    const search = el("input", null, "", {type: "search", autocomplete: "off", placeholder: "施設名・ID・住所・ユニット",
      "aria-label": "施設名・施設ID・住所・ユニットで探す", "aria-keyshortcuts": "ArrowDown"});
    const count = el("span", "", "hc-quiet", {role: "status", tabIndex: -1});
    const clear = el("button", "検索を解除", "text-button", {type: "button", hidden: true});
    const problem = el("div", null, "facility-count-problem");
    const list = el("div", null, "hc-card-list facility-list");
    const sortPick = pickList(FACILITY_SORTS.map(([key, label]) => [key, label]));
    sortPick.setAttribute("aria-label", "施設の並び");
    sortPick.value = FACILITY_SORTS.some(([key]) => key === hc.facilitySort) ? hc.facilitySort : "name";
    tools.append(search);
    host.replaceChildren(tools);
    const add = adder("施設を登録", () => facilityForm(null, record => showFacilities(record.facility_id)));
    const group = hc.scope === "all" ? adder("同じ住所の患者から登録", facilitySuggestions) : null;
    const options = group ? boardTools("並べ替え・登録", sortPick, group.button) : boardTools("並べ替え", sortPick);
    if (group) {
      tools.append(add.button);
      host.append(add.area, group.area);
    } else {
      host.append(el("p", "選択した範囲の患者と入居先を表示しています。施設の新規登録や施設全体の変更は、範囲の「全体」から行えます。", "hc-quiet"));
    }
    tools.append(options);
    host.append(el("div", null, "facility-results", count, clear), problem, list);
    const rows = facilities.map((facility, index) => {
      const current = opening === facility.facility_id || (opening == null && facilities.length === 1);
      const returning = current && back?.facility_id === facility.facility_id ? back : null;
      const card = facilityCard(facility, patients, current ? openSection || "board" : "", "pending", returning);
      list.append(card);
      const key = directoryKey([facility.name, facility.address, facility.facility_id, ...facility.units.map(row => row.name)].join(" "));
      return {card, key, active: facility.active, id: facility.facility_id, index, facility, waiting: "pending"};
    });
    const arrange = () => {
      hc.facilitySort = sortPick.value;
      setBoardToolsActive(options, sortPick.value !== "name");
      const ranked = sortFacilityRows(rows, sortPick.value);
      if (ranked.every((row, i) => list.children[i] === row.card)) return;
      // Moving a card must not drop the reader's place in it.
      const active = document.activeElement;
      list.append(...ranked.map(row => row.card));
      if (active && active !== document.activeElement && list.contains?.(active)) active.focus({preventScroll: true});
    };
    sortPick.onchange = arrange;
    arrange();
    const filter = () => {
      const key = directoryKey(search.value);
      let shown = 0, editing = 0;
      for (const {key: name, card} of rows) {
        const matches = name.includes(key);
        card.hidden = !matches && !hasEditors(card);
        if (!matches && !card.hidden) editing++;
        if (!card.hidden) shown++;
      }
      clear.hidden = !key;
      count.textContent = !rows.length ? "表示できる施設はありません。" : key ?
        shown ? `${shown - editing} / ${rows.length}施設が該当` + (editing ? `（ほかに編集中の${editing}施設を表示）` : "") :
          "該当する施設はありません。入力を短くしてお試しください。" :
        `${rows.filter(row => row.active).length}施設を利用中` + (rows.some(row => !row.active) ? `　利用終了 ${rows.filter(row => !row.active).length}施設` : "");
    };
    search.oninput = filter;
    clear.onclick = () => {search.value = ""; filter(); search.focus();};
    bindDirectoryArrows(host, (current, down) => {
      const sibling = down ? "nextElementSibling" : "previousElementSibling";
      let card;
      if (current === search && down) card = list.firstElementChild;
      else if (current.matches(".facility-heading") && current.parentNode?.parentNode === list) card = current.parentNode[sibling];
      else return;
      while (card?.hidden) card = card[sibling];
      return card ? card.firstElementChild : !down ? search : null;
    });
    filter();
    // Retry just the aggregate read: keep the directory, its current search and every open editor.
    const readWaiting = facilityReader(host, async current => {
      if (!current()) return;
      for (const row of rows) if (row.waiting !== "pending") {
        row.waiting = "pending";
        row.card.showWaiting(row.waiting);
      }
      const waiting = await api("facility-board", scopeParams()).catch(() => null);
      if (!current()) return;
      const valid = Array.isArray(waiting?.items) && waiting.items.every(item => Number.isSafeInteger(item?.facility_id) &&
        [item.residents, item.waiting, item.waiting_people, item.uncounted].every(n => Number.isSafeInteger(n) && n >= 0));
      const counts = valid ? new Map(waiting.items.map(item => [item.facility_id, item])) : null;
      for (const row of rows) {
        row.waiting = counts ? counts.get(row.id) || {residents: 0} : null;
        row.card.showWaiting(row.waiting);
      }
      if (!counts && !problem.firstChild) {
        problem.append(readProblem("施設ごとの確認項目を取得できませんでした。", null, readWaiting));
      } else if (counts && problem.firstChild) {
        const focused = problem.contains(document.activeElement);
        problem.replaceChildren();
        if (focused) count.focus({preventScroll: true});
      }
      arrange();
    });
    readWaiting();
    // The board and the 申し送り項目 sheet restore their place when they have drawn; any other panel is already drawn.
    const returned = back && rows.find(row => row.id === back.facility_id)?.card;
    if (returned && !returned.querySelector(".facility-board, .facility-sheet")) restoreFacilityPlace(returned, back);
    if (selected) {
      const current = rows.find(row => row.card.open)?.card;
      current?.querySelector("summary")?.focus({preventScroll: true});
      current?.scrollIntoView({block: "nearest"});
    }
  } catch (error) {
    if (host.isConnected) host.replaceChildren(readProblem("施設を読み込めませんでした。", error, reload));
  } finally {
    host.classList.remove("is-loading");
    host.setAttribute("aria-busy", "false");
  }
}

// The directory's orders. Each keeps the ended facilities last; ties keep the server's name order.
const FACILITY_SORTS = [["name", "名前順"], ["waiting", "確認項目の多い順"], ["next", "次の訪問が近い順"]];
function sortFacilityRows(rows, key) {
  // A facility whose waiting count is not known yet (still reading, failed, or only uncounted residents) goes last.
  const waiting = row => {
    const summary = row.waiting;
    if (!summary || summary === "pending" || !summary.waiting_people && summary.uncounted) return null;
    return [summary.waiting_people || 0, summary.waiting || 0];
  };
  const next = row => row.facility.next_round ? `${row.facility.next_round.round_date} ${row.facility.next_round.start_time || "99:99"}` : null;
  const compare = (a, b) => {
    if (a.active !== b.active) return a.active ? -1 : 1;
    if (key === "waiting") {
      const [x, y] = [waiting(a), waiting(b)];
      if (!x !== !y) return x ? -1 : 1;
      if (x && (x[0] !== y[0] || x[1] !== y[1])) return y[0] - x[0] || y[1] - x[1];
    } else if (key === "next") {
      const [x, y] = [next(a), next(b)];
      if (!x !== !y) return x ? -1 : 1;
      if (x && x !== y) return x < y ? -1 : 1;
    }
    return a.index - b.index;
  };
  return [...rows].sort(compare);
}

// ``waiting``: the facility's row of api/facility-board, null when that read failed, "pending" while it runs
// (``showWaiting`` fills it in later), undefined when not asked. ``back``: the place to restore on the board after the
// return from a resident's chart.
function facilityCard(facility, patients, initial = "people", waiting = undefined, back = null) {
  const box = el("details", null, "card facility-card");
  const identifier = `施設ID ${facility.facility_id}`;
  const label = el("div", null, "facility-name", el("strong", facility.name), el("span", identifier, "hc-quiet"));
  if (!facility.active) label.append(chip("利用終了"));
  const away = facility.residencies.filter(stay => stay.absence_kind && stay.started_on <= siteToday());
  const head = el("summary", null, "facility-heading", label);
  if (facility.address) head.append(el("span", facility.address, "facility-address"));
  const counts = el("div", null, "facility-counts", el("span", `入居中 ${facilityResidentCount(facility.residents)}`));
  if (facility.absent) counts.append(chip(`今日不在 ${facility.absent}人`, "warn"));
  const future = facility.residencies.filter(stay => stay.started_on > siteToday()).length;
  if (future) counts.append(chip(`入居予定 ${future}件`));
  // Keep the visible identity in the spoken name when the waiting count changes.
  const named = text => head.setAttribute("aria-label", [facility.name, identifier, facility.active ? "" : "利用終了", text].filter(Boolean).join("　"));
  named("");
  if (waiting !== undefined) {
    const slot = el("span", null, "facility-waiting");
    box.showWaiting = summary => {
      const node = facilityWaitingChip(summary);
      slot.replaceChildren(...(node ? [node] : []));
      named(node?.textContent || "");
    };
    box.showWaiting(waiting);
    counts.append(slot);
  }
  if (facility.next_round !== undefined && facility.active) counts.append(el("span", nextRoundLabel(facility.next_round), "facility-next"));
  head.append(counts);
  const content = el("div", null, "facility-content");
  box.append(head, content);
  function mount() {
    if (content.firstChild) return;
    const names = residentNamer(facility.residencies);
    const facilitiesOnly = hc.scope === "all" || hc.scope === `facility:${facility.facility_id}`;
    const panels = new Map();
    if (facility.active) {
      panels.set("board", ["ボード", () => {const returning = back; back = null; return facilityBoard(facility, returning);}]);
      panels.set("people", ["入居者", reload => {
        const people = residentsPanel(facility, patients, reload);
        if (away.length) people.prepend(el("p", `今日不在　${away.map(row => `${names(row)}（${absentLabel(row.absence_kind)}）`).join("、")}`, "visit-caution"));
        return people;
      }]);
      panels.set("sheet", ["申し送り項目", () => {
        const returning = back; back = null;
        return facilitySheet(facility, (id, sheet) => openFacilityResident(facility, id, "", sheet), returning?.sheet,
          host => restoreFacilityPlace(host, returning));
      }]);
      if (facilitiesOnly || hc.scope.startsWith("unit:")) panels.set("plan", ["巡回を登録", reload => roundForm(facility, reload)]);
      panels.set("contacts", ["連絡先", reload => contactList(facility, reload)]);
      if (hc.scope === "all") panels.set("units", ["ユニット", reload => unitList(facility, reload)]);
    }
    if (hc.scope === "all") panels.set("communications", ["伝達と確認", () =>
      recipientCommunications({recipient_type: "facility", recipient_id: facility.facility_id})]);
    panels.set("info", ["施設情報", reload => facilityInfo(facility, reload)]);
    // The panel shown is remembered, so the return from a chart or the menu comes back to it.
    for (const [key, [label, make]] of panels) panels.set(key, [label, reload => {
      box.panel = key;
      Object.assign(facilityPlace(), {id: facility.facility_id, panel: key});
      return make(reload);
    }]);
    const tabs = recordTasks(content, facility.name, "facility", panels, initial, key => showFacilities(facility.facility_id, key));
    if (tabs.has("contacts")) content.prepend(facilityWindows(facility.contacts || [], () => {
      const tab = tabs.get("contacts");
      tab.focus();
      return tab.onclick();
    }));
  }
  box.ontoggle = () => {
    const place = facilityPlace();
    if (box.open) {mount(); Object.assign(place, {id: facility.facility_id, panel: box.panel || ""});}
    else if (place.id === facility.facility_id) place.id = null;
  };
  if (initial) {box.open = true; mount();}
  return box;
}

// Whom to call, above the tabs: the windows in use with their hours and number. The rest is on the 連絡先 tab.
const FACILITY_WINDOWS_SHOWN = 3;
function facilityWindows(contacts, openContacts) {
  const box = el("div", null, "facility-windows", {role: "group", "aria-label": "施設の窓口"});
  if (!contacts.length) box.append(el("span", "窓口の登録がありません", "hc-quiet"));
  for (const contact of contacts.slice(0, FACILITY_WINDOWS_SHOWN)) {
    box.append(withPhone([contact.role, contact.time_band].filter(Boolean).join("　"), contact.phone));
  }
  const rest = contacts.length - FACILITY_WINDOWS_SHOWN;
  box.append(el("button", rest > 0 ? `連絡先を開く（ほか${rest}件）` : "連絡先を開く", "text-button", {type: "button", onclick: openContacts}));
  return box;
}

function nextRoundLabel(round) {
  if (!round) return "次の施設訪問　予定なし";
  return `次の施設訪問　${dayLabel(round.round_date)}` + (round.start_time ? ` ${round.start_time}` : "") + (round.unit_name ? `　${round.unit_name}` : "");
}
// A count that could not be read is never shown as zero.
function facilityWaitingChip(summary) {
  if (summary === "pending") return chip("確認項目 読み込み中", "muted");
  if (!summary) return chip(`確認項目 ${acquisitionLabel("not_fetched")}`, "muted");
  if (!summary.residents) return null;
  const known = summary.waiting_people ? `確認項目あり ${summary.waiting_people}人（${summary.waiting}件）` : summary.uncounted ? "" : "確認項目なし";
  const parts = [known, summary.incomplete ? "取得不足あり" : "", summary.uncounted ? `未集計 ${summary.uncounted}人` : ""].filter(Boolean);
  return chip(parts.join("・"), summary.waiting_people ? "warn" : summary.uncounted ? "muted" : "");
}

// Where the facility screen was left, kept for this page only (never in the URL): the open facility and panel, the
// board's unit and filter, and while a resident opened from the board or the sheet is shown, the resident and scroll to
// return to, with the sheet's day and unit.
function facilityPlace() {return hc.facilityView || (hc.facilityView = {id: null, panel: "", board: null, back: null, returning: false});}
// Opens a resident's chart from the board, or from the sheet with its day and unit. Only this trip puts a way back on
// the patient heading.
function openFacilityResident(facility, patientId, tab = "", sheet = null) {
  // An editor left open asks first; the way back is recorded only for the move that actually happens.
  if (hasEditors(hc.page)) return leaveEditors(hc.page, () => openFacilityResident(facility, patientId, tab, sheet));
  facilityPlace().back = {facility_id: facility.facility_id, patient_id: patientId, scroll: scroller().scrollTop, ...(sheet ? {sheet} : {})};
  const opened = setScreen("patients", {patient: patientId, fromPatient: true, ...(tab ? {tab} : {})});
  // Any later screen change moves the request counter on, so the way back lasts only while this chart is shown.
  hc.facilityReturn = {facility_id: facility.facility_id, name: `${facility.name}の${sheet ? "申し送り項目" : "ボード"}`, patient_id: patientId, request: state.patientRequest};
  return opened;
}
function facilityReturnAction(patientId) {
  const from = hc.facilityReturn;
  if (!from || from.patient_id !== patientId || from.request !== state.patientRequest) return [];
  // The screen change moves the request counter on before the board draws, so the return is marked here, while this
  // chart is still the one the way back belongs to.
  const back = () => {
    if (hasEditors(hc.page)) return leaveEditors(hc.page, back);
    facilityPlace().returning = hc.facilityReturn === from && from.request === state.patientRequest;
    return setScreen("facilities");
  };
  return [el("button", `${from.name}へ戻る`, "button facility-return", {type: "button", onclick: back})];
}
// Opens one round of this facility on its own day, where it is looked up again. ``panel`` is the part to come back to.
function openFacilityRound(facility, {round_id, round_date, created_at, visits}, panel = "board") {
  const current = careScopeGuard(), id = facility.facility_id, board = panel === "board";
  const back = board ? {facility_id: id, round: true, scroll: scroller().scrollTop} : null;
  const open = () => {
    Object.assign(facilityPlace(), {id, panel, back, returning: board});
    return setScreen("facilities");
  };
  return setScreen("visits", {date: round_date, checkReturn: {current, open, label: facility.name + (board ? "のボードへ戻る" : "の巡回の登録へ戻る")},
    roundTarget: {date: round_date, roundId: round_id, facilityId: id, created: created_at,
      visits: visits?.map(visit => visit.visit_id), label: `${facility.name}の巡回`, current}});
}
// After the return from a chart: the scroll position, and focus on the resident who was opened.
function restoreFacilityPlace(host, back) {
  if (!back || !host.isConnected) return;
  if (back.scroll != null) scroller().scrollTop = back.scroll;
  // The round may be over or cancelled by now. Its line still says what comes next.
  if (back.round) {
    const line = host.querySelector(".facility-next-round") || host.querySelector(".facility-board-summary");
    if (line?.matches("p")) line.tabIndex = -1;
    line?.focus({preventScroll: true});
    return;
  }
  const person = `[data-patient-id="${back.patient_id}"]`;
  host.querySelector(`.board-person${person}, .resident-name${person}`)?.focus({preventScroll: true});
}

// Mirrors facility_board._known: a zero from an incomplete fetch is not a known count.
function facilityCountKnown(row) {
  return row.waiting != null && (row.complete || row.waiting > 0);
}
const facilityUrgent = row => (row.open?.urgent || 0) > 0;
// "No urgent item" is known only from a complete fetch of the item table.
const facilityUrgentKnown = row => row.open != null && (row.complete || facilityUrgent(row));
// The facility board: residents unit by unit with their open items and the last seven days.
const FACILITY_ROW_REASONS = {unlinked: "MCSの部屋が未連携", on_hold: "MCSの部屋を確認中", missing: "MCSの部屋を読み込めません"};
// A linked room without a count (no item table) is only 未集計: the board says why once, above the units.
function facilityRowWaiting(row) {
  if (row.waiting == null) return FACILITY_ROW_REASONS[row.state] ? `確認項目 未集計（${FACILITY_ROW_REASONS[row.state]}）` : "確認項目 未集計";
  if (!row.complete) return row.waiting ? `確認項目 ${row.waiting}件（取得不足あり）` : "確認項目 未確定（取得不足）";
  return row.waiting ? `確認項目 ${row.waiting}件` : "確認項目なし";
}
// The open items by kind, urgent first and emphasised, in the inbox's words: 「緊急 1」「依頼 2・宛先確認 1」.
function facilityOpenKinds(open) {
  const counts = Object.entries(open || {}).filter(([, count]) => count > 0);
  const order = Object.keys(ITEM_KIND_LABELS);
  const rank = kind => order.includes(kind) ? order.indexOf(kind) : order.length;
  counts.sort(([a], [b]) => rank(a) - rank(b));
  const nodes = [];
  const urgent = counts.find(([kind]) => kind === "urgent");
  if (urgent) nodes.push(chip(`${itemKindLabel("urgent")} ${urgent[1]}`, "urgent"));
  // Kinds this screen does not know share one label, so they are added up under it rather than listed twice.
  const rest = new Map();
  for (const [kind, count] of counts) {
    if (kind !== "urgent") rest.set(itemKindLabel(kind), (rest.get(itemKindLabel(kind)) || 0) + count);
  }
  if (rest.size) nodes.push(el("span", [...rest].map(([label, count]) => `${label} ${count}`).join("・"), "facility-kinds"));
  return nodes;
}
function facilityUnitSummary(unit, computed) {
  const parts = [`入居 ${facilityResidentCount(unit.residents)}`];
  if (computed === false) parts.push("確認項目 未集計");
  // Like the directory: no "なし" while someone in the unit could not be counted.
  else if (unit.waiting_people) parts.push(`確認項目あり ${unit.waiting_people}人（${unit.waiting}件）`);
  else if (!unit.uncounted) parts.push("確認項目なし");
  if (unit.absent) parts.push(`不在 ${unit.absent}人`);
  if (unit.uncounted && computed !== false) parts.push(`未集計 ${unit.uncounted}人`);
  return parts.join("・");
}
// The whole facility in one line: waiting people and items, how many of them urgent, absent residents, next round.
function facilityBoardSummary(data, nextRound, facility = null) {
  const totals = data.totals || {}, rows = data.items || [];
  const line = el("p", null, "facility-board-summary");
  let parts = 0;
  const part = (...nodes) => line.append(...(parts++ ? ["　"] : []), ...nodes);
  if (data.open_computed === false) part(el("span", "確認項目 未集計", "board-missing"));
  else {
    if (totals.waiting_people) part(el("strong", `確認項目あり ${totals.waiting_people}人（${totals.waiting}件）`));
    else if (!totals.uncounted) part(el("span", "確認項目なし"));
    const urgent = rows.filter(facilityUrgent).length;
    if (urgent) part(chip(`うち${itemKindLabel("urgent")} ${urgent}人`, "urgent"));
    if (totals.incomplete) part(el("span", "取得不足あり"));
    if (totals.uncounted) part(el("span", `未集計 ${totals.uncounted}人`, "board-missing"));
  }
  if (totals.absent) part(el("span", `不在 ${totals.absent}人`));
  if (nextRound === null) part(el("span", nextRoundLabel(null), "hc-quiet"));
  else if (nextRound) {
    const go = el("button", nextRoundLabel(nextRound), "text-button facility-next-round", {type: "button"});
    go.setAttribute("aria-label", `${nextRoundLabel(nextRound)}　この巡回を開く`);
    go.onclick = () => openFacilityRound(facility, nextRound);
    part(go);
  }
  return line;
}
// The meaning of 取得不足・未確認・未集計, only for the words this board actually shows.
function facilityBoardHelp(data) {
  const states = new Set((data.items || []).flatMap(row => (row.days || []).map(day => day.state)));
  const notes = [];
  if (states.has("incomplete")) notes.push("「取得不足」は一部または全部が未取得です。");
  if (states.has("unverified")) notes.push("「未確認」はその日の終わりまで取得できたか不明です。");
  if (data.open_computed !== false && data.totals?.uncounted) notes.push("未集計の方は確認項目の件数に含みません。");
  return notes.length ? el("details", null, "board-help", el("summary", "集計について"),
    el("p", notes.join(""), "hc-quiet")) : null;
}
function facilityRowGuide(row, facility) {
  const cell = el("td", null, "board-day facility-row-guide");
  cell.colSpan = 7; cell.setAttribute("role", "cell");
  const reason = FACILITY_ROW_REASONS[row.state];
  // The next step lives in the chart's 登録内容, where the MCS room is matched to the patient.
  const guide = {unlinked: "患者情報の「登録内容」でMCSの部屋を対応付けると、確認項目を数えられます。",
                 on_hold: "患者情報の「登録内容」で対応付けを確認できます。"}[row.state];
  if (!reason) cell.append(el("span", acquisitionLabel("not_fetched"), "board-missing"));
  if (guide && facility) {
    const go = el("button", "登録内容を開く", "text-button", {type: "button", title: guide});
    go.setAttribute("aria-label", `${row.display_name || row.name}（患者ID ${row.patient_id}）の登録内容を開く`);
    go.onclick = () => openFacilityResident(facility, row.patient_id, "edit");
    cell.append(go);
  }
  if (!cell.firstChild) cell.classList.add("board-day-empty");
  return cell;
}
function facilityBoardRow(row, facility = null, ambiguous = false) {
  const tr = el("tr"), name = el("th");
  tr.setAttribute("role", "row"); name.scope = "row"; name.setAttribute("role", "rowheader");
  const title = row.display_name || row.name;
  const person = el("button", null, "board-person", el("b", title));
  if (title === row.name) person.append(el("span", row.room_label ? `居室 ${row.room_label}` : "居室未登録"));
  if (ambiguous) person.append(el("span", `患者ID ${row.patient_id}`));
  person.type = "button";
  person.dataset.patientId = String(row.patient_id);
  person.setAttribute("aria-label", `${row.display_name || row.name}（患者ID ${row.patient_id}）の患者情報を開く`);
  person.onclick = () => facility ? openFacilityResident(facility, row.patient_id) : openPatient(row.patient_id);
  name.append(person);
  if (row.absence_kind) name.append(chip(absentLabel(row.absence_kind), "warn"));
  const waiting = el("div", facilityRowWaiting(row), row.waiting ? "board-status facility-waiting-count" : "board-status");
  const kinds = facilityOpenKinds(row.open);
  if (kinds.length) waiting.append(el("span", null, "facility-kind-list", ...kinds));
  name.append(waiting);
  if (row.next_visit) name.append(el("div", `次回訪問 ${dayLabel(row.next_visit)}`, "board-status"));
  tr.append(name);
  if (row.days?.length) {
    const {missing, incomplete} = boardStatus(row);
    appendBoardCoverage(name, missing);
    if (incomplete && row.waiting == null) name.append(el("p", "取得不足", "board-coverage board-compact"));
    const subject = {...row, patient_name: ambiguous ? `${title}（患者ID ${row.patient_id}）` : title};
    tr.append(...row.days.map(day => boardDay(subject, day)));
  } else tr.append(facilityRowGuide(row, facility));
  return tr;
}
// ``facility``: the directory's facility (name and next_round); without it the rows open charts the plain way.
function facilityBoardView(data, facility = null) {
  const box = el("div", null, "facility-board-body");
  const units = data.units || [], rows = data.items || [];
  const computed = data.open_computed !== false;
  const place = facilityPlace(), id = data.facility?.facility_id;
  const kept = place.board?.facility_id === id ? place.board : null;
  const unitPick = pickList([["", `すべてのユニット　${rows.length}人`], ...units.map(unit => [String(unit.unit_id ?? "none"), `${unit.name}　${facilityResidentCount(unit.residents)}`])]);
  unitPick.setAttribute("aria-label", "表示するユニット");
  const waitingPick = pickList([["all", "全員"], ["waiting", "確認項目あり"], ["urgent", `${itemKindLabel("urgent")}あり`]]);
  waitingPick.setAttribute("aria-label", "確認項目で絞り込み");
  // A unit or filter kept from before the chart was opened applies only while it still exists.
  if (kept && [...unitPick.options].some(option => option.value === kept.unit)) unitPick.value = kept.unit;
  if (kept && [...waitingPick.options].some(option => option.value === kept.filter)) waitingPick.value = kept.filter;
  const range = el("strong", `${dayLabel(data.days[0])} 〜 ${dayLabel(data.days[data.days.length - 1])}`);
  const taken = data.snapshot?.generated_at;
  const tools = el("div", null, "board-tools", range);
  if (taken != null) tools.append(el("span", `MCS集計 ${postTime(taken)}時点`, "hc-quiet facility-board-taken"));
  tools.append(unitPick, waitingPick);
  box.append(tools, facilityBoardSummary(data, facility && facility.active ? facility.next_round : undefined, facility));
  const notes = el("div", null, "facility-board-notes");
  if (!computed) notes.append(el("p", "確認項目の件数はまだ集計されていません。0件ではありません。", "visit-caution"));
  if (data.outside) notes.append(el("p", `MCS表示範囲外　${data.outside}人`, "hc-quiet"));
  if (data.not_selected) notes.append(el("p", `選択中の範囲の外の入居者　${data.not_selected}人`, "hc-quiet"));
  const help = facilityBoardHelp(data);
  if (help) notes.append(help);
  if (notes.firstChild) box.append(notes);
  const status = el("p", "", "hc-quiet", {role: "status"});
  const identity = row => JSON.stringify([row.name, row.room_label || ""]).normalize("NFKC").replace(/\s/g, "");
  const identities = new Map();
  for (const row of rows) {
    const key = identity(row);
    identities.set(key, (identities.get(key) || 0) + 1);
  }
  const sections = units.map(unit => {
    const members = rows.filter(row => (unit.patient_ids || []).includes(row.patient_id));
    const table = el("table", null, "patient-board facility-board-table");
    table.setAttribute("role", "table"); table.setAttribute("aria-label", `${unit.name}の入居者と直近7日の変化`);
    const body = el("tbody");
    body.setAttribute("role", "rowgroup");
    const items = members.map(row => ({row, node: facilityBoardRow(row, facility, identities.get(identity(row)) > 1)}));
    body.append(...items.map(item => item.node));
    table.append(boardHeader(data.days, "入居者", "居室・確認項目"), body);
    const section = el("section", null, "facility-board-unit", el("h4", unit.name), el("p", facilityUnitSummary(unit, data.open_computed), "facility-board-unit-summary"),
      members.length ? table : el("p", "このユニットの入居者はいません。", "hc-quiet"));
    return {unit, section, items};
  });
  const apply = () => {
    const filter = waitingPick.value;
    place.board = {facility_id: id, unit: unitPick.value, filter};
    const wanted = {waiting: row => row.waiting > 0, urgent: facilityUrgent}[filter];
    const known = {waiting: facilityCountKnown, urgent: facilityUrgentKnown}[filter];
    let shown = 0, skipped = 0, waitingHere = 0, urgentHere = 0;
    for (const {unit, section, items} of sections) {
      const inUnit = !unitPick.value || unitPick.value === String(unit.unit_id ?? "none");
      let visible = 0;
      for (const item of items) {
        item.node.hidden = !inUnit || !!wanted && !wanted(item.row);
        if (!item.node.hidden) visible++;
        if (!inUnit) continue;
        if (item.row.waiting > 0) waitingHere++;
        if (facilityUrgent(item.row)) urgentHere++;
        if (wanted && !wanted(item.row) && !known(item.row)) skipped++;
      }
      section.hidden = !inUnit || !!wanted && !visible;
      shown += visible;
    }
    // The choices count the selected unit; a board without the item table has no count to offer.
    waitingPick.options[1].textContent = computed ? `確認項目あり　${waitingHere}人` : "確認項目あり　未集計";
    waitingPick.options[2].textContent = computed ? `${itemKindLabel("urgent")}あり　${urgentHere}人` : `${itemKindLabel("urgent")}あり　未集計`;
    const label = {waiting: "確認項目あり", urgent: `${itemKindLabel("urgent")}あり`}[filter];
    status.textContent = (label ? `${label}　${shown}人を表示` : `${shown}人を表示`) +
      (skipped ? `　確認項目が未集計の${skipped}人は含みません。「全員」で確認できます。` : "");
  };
  unitPick.onchange = waitingPick.onchange = apply;
  box.append(status, ...sections.map(item => item.section));
  if (!rows.length) box.append(el("p", "表示できる入居者はいません。", "hc-quiet"));
  apply();
  return box;
}
function facilityBoard(facility, back = null) {
  const host = el("div", null, "board-panel facility-board", {"aria-busy": "true"});
  const read = facilityReader(host, async current => {
    host.setAttribute("aria-busy", "true");
    host.replaceChildren(el("p", "施設ボードを読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const data = await api("facility-board", scopeParams({facility: facility.facility_id}));
      if (!current()) return;
      host.replaceChildren(facilityBoardView(data, facility));
      restoreFacilityPlace(host, back);
    } catch (error) {
      if (current()) host.replaceChildren(readProblem("施設ボードを読み込めませんでした。", error, read));
    } finally {
      if (current()) {host.setAttribute("aria-busy", "false"); back = null;}
    }
  });
  read();
  return host;
}

// The facility-kind choices come from api/hc/meta. The free text is the detail of "other" and the
// designated-facility answer belongs to the two housing kinds only; the wiring hides and clears both elsewhere.
function facilitySpec() {
  return [["name", "施設名（必須）"],
          ["kind_code", "種別", "select", {"": "（未登録）", ...hc.meta.facility_kinds}],
          ["kind", "種別の内容（その他のときだけ）"],
          ["specified", "特定施設の指定", "select", {"": "（未回答）", ...hc.meta.specified_labels}],
          ["postal_code", "郵便番号"], ["address", "住所"], ["visit_cycle", "訪問周期"],
          ["night_nursing", "夜間の看護体制", "select", {"": "（未登録）", ...hc.meta.night_nursing_labels}],
          ["mcs_organization", "MCS上の所属名（個人名は入力しない）"], ["note", "メモ", "textarea"]];
}
function wireFacilityKind(form) {
  const code = form.querySelector('[name="kind_code"]'), text = form.querySelector('[name="kind"]'), answer = form.querySelector('[name="specified"]');
  if (!code || !text || !answer) return;
  const apply = () => {
    const other = code.value === "other", housing = (hc.meta.specified_kinds || []).includes(code.value);
    text.closest(".hc-field").hidden = !other; if (!other) text.value = "";
    answer.closest(".hc-field").hidden = !housing; if (!housing) answer.value = "";
  };
  code.addEventListener("change", apply); apply();
}
const CONTACT_FORM = [["role", "役割（必須）"], ["name", "連絡先名"], ["phone", "電話番号（必須）", "tel"], ["time_band", "時間帯"],
  ["note", "メモ"], ["active", "この連絡先を使う（外すと一覧から消えます）", "checkbox", true]];

function facilityForm(facility, saved) {
  const form = recordForm("facility", facilitySpec(), facility, saved, {createLabel: "施設を登録",
    review: values => reviewAction({title: facility ? "施設情報の変更を確認" : "施設の登録を確認",
      fields: [...(facility ? [facilityRef(facility)] : []), [facility ? "変更後の名称" : "施設名", values.name],
        ["住所", [values.postal_code, values.address].filter(Boolean).join(" ") || "未登録"],
        ["種別", values.kind || hc.meta.facility_kinds?.[values.kind_code] || "未登録"],
        ["特定施設の指定", hc.meta.specified_labels?.[values.specified] || "未回答"],
        ["訪問周期", values.visit_cycle || "未登録"],
        ["夜間の看護体制", hc.meta.night_nursing_labels?.[values.night_nursing] || "未登録"],
        ["MCS上の所属名", values.mcs_organization || "未登録"], ["メモ", values.note || "なし"]],
      accept: facility ? "施設情報を保存" : "施設を登録"})});
  wireFacilityKind(form);
  limitFacilityFields(form, {name: 100, kind: 30, postal_code: 8, address: 200, visit_cycle: 100, mcs_organization: 100, note: 500});
  return form;
}

function limitFacilityFields(form, limits) {
  for (const [key, limit] of Object.entries(limits)) {
    const input = form.querySelector(`[name="${key}"]`);
    input.maxLength = limit;
    if (input.getAttribute("aria-required") === "true") input.required = true;
  }
}

function facilityInfo(facility, reload) {
  const kind = facility.kind_code === "other" ? facility.kind || "その他" : hc.meta.facility_kinds?.[facility.kind_code];
  const info = el("div", null, "facility-info");
  const facts = el("dl", null, "facility-facts");
  for (const [label, value] of [["種別", kind], ["特定施設の指定", hc.meta.specified_labels?.[facility.specified]],
    ["住所", [facility.postal_code, facility.address].filter(Boolean).join(" ")], ["訪問周期", facility.visit_cycle],
    ["夜間の看護体制", hc.meta.night_nursing_labels?.[facility.night_nursing]],
    ["MCS上の所属名", facility.mcs_organization], ["メモ", facility.note]]) {
    if (value) facts.append(el("dt", label), el("dd", value));
  }
  info.append(facts.childElementCount ? facts : el("p", "詳しい施設情報は未登録です。", "hc-quiet"));
  if (hc.scope === "all") {
    const edit = adder("施設の情報を編集", () => facilityForm(facility, reload));
    info.append(edit.button, edit.area, changeFacilityStatus(facility, null, reload));
  }
  return info;
}

function changeFacilityStatus(facility, unit, reload) {
  const target = unit || facility;
  const label = unit ? unit.active ? "ユニットを終える" : "ユニットを再開する" :
    facility.active ? "施設の利用を終える" : "施設の利用を再開する";
  const actions = recordActions(label, reload);
  const toggle = el("button", label, "text-button", {type: "button"});
  actions.controls.append(toggle);
  toggle.onclick = () => {
    const values = {active: target.active ? 0 : 1};
    const fields = [facilityRef(facility)];
    if (unit) fields.push(["ユニット", `${unit.name}（ID ${unit.unit_id}）`]);
    const name = unit ? "ユニット" : "施設";
    fields.push(["変更後", target.active ? "利用終了" : "利用中"]);
    return actions.submit({op: unit ? "unit.update" : "facility.update", saved: `${name}の利用状況を変更しました。`,
      body: unit ? {id: unit.unit_id, expected: unit, values} : {id: facility.facility_id, expected_version: facility.version, values},
      review: {title: `${name}の利用状況を確認`, fields, accept: label,
        description: target.active ? "入居中の方や入居予定がある間は終了できません。終了すると、新しい入居先や巡回先から外れます。" : "新しい入居先や巡回先として使えるようになります。"}});
  };
  return actions.box;
}

function contactList(facility, reload) {
  const contactForm = contact => {
    const spec = contact ? CONTACT_FORM : CONTACT_FORM.filter(([key]) => key !== "active");
    const form = recordForm("facility-contact", spec, contact, reload, {idField: "contact_id", fixed: {facility_id: facility.facility_id},
      createLabel: "連絡先を登録", review: values => {
        const hiding = values.active === false;
        const fields = [facilityRef(facility)];
        if (contact) fields.push(["変更する連絡先", [contact.role, contact.name, contact.phone].filter(Boolean).join("　")]);
        fields.push(["役割・氏名", [values.role, values.name].filter(Boolean).join("　")], ["電話番号", values.phone],
          ["時間帯", values.time_band || "未指定"], ["メモ", values.note || "なし"]);
        return reviewAction({title: hiding ? "連絡先を一覧から外しますか" : "施設の連絡先を確認", fields,
          accept: hiding ? "連絡先を一覧から外す" : contact ? "連絡先を保存" : "連絡先を登録"});
      }});
    limitFacilityFields(form, {role: 40, name: 60, phone: 20, time_band: 60, note: 200});
    return form;
  };
  const panel = el("div", null, "facility-contacts");
  if (hc.scope === "all") {
    const add = adder("連絡先を登録", () => contactForm(null));
    panel.append(add.button, add.area);
  }
  const list = el("ul", null, "facility-rows");
  for (const contact of facility.contacts || []) {
    const info = el("div", null, "resident-info", el("strong", [contact.role, contact.name].filter(Boolean).join("　")),
      el("p", contact.phone, "facility-phone"), el("p", contact.time_band || "時間帯の指定なし", "hc-quiet"));
    if (contact.note) info.append(el("p", contact.note, "hc-note"));
    const row = el("li", null, "resident-entry", info);
    if (hc.scope === "all") {
      const edit = adder("連絡先を編集", () => contactForm(contact));
      row.append(edit.button, edit.area);
    }
    list.append(row);
  }
  panel.append(list.firstChild ? list : el("p", "連絡先は未登録です。", "hc-quiet"));
  return panel;
}

function unitForm(facility, unit, reload) {
  const form = el("form", null, "unit-form");
  const nameField = field(["name", "ユニット名（必須）"], unit?.name, "unit");
  const orderField = field(["sort_order", "表示順", "number"], unit?.sort_order, "unit");
  const name = nameField.querySelector("input"), order = orderField.querySelector("input");
  name.maxLength = 100; name.required = true; order.min = "1"; order.max = "9999";
  const label = unit ? "ユニットの変更を確認" : "ユニットの登録を確認";
  const save = recordActions(label, reload);
  save.controls.append(el("div", null, "hc-form", nameField, orderField), el("button", label, "button button-primary", {type: "submit"}));
  form.append(save.box);
  const clearDraft = guardForm(form, "ユニット");
  bindEditorDraft(form, ["facilityUnit", facility.facility_id, facility.version,
    unit ? "edit" : "new", unit?.unit_id, unit?.version, unit?.active]);
  form.onsubmit = event => {
    event.preventDefault();
    const values = {name: name.value.trim(), sort_order: order.value ? Number(order.value) : null};
    const fields = [facilityRef(facility)];
    if (unit) fields.push(["変更前", `${unit.name}　表示順 ${unit.sort_order || "未指定"}`]);
    fields.push(["ユニット名", values.name], ["表示順", values.sort_order || "未指定"]);
    return save.submit({op: unit ? "unit.update" : "facility-unit.create", clearDraft,
      body: unit ? {id: unit.unit_id, expected: unit, values} : {values: {...values, facility_id: facility.facility_id}},
      saved: unit ? "ユニットを変更しました。" : "ユニットを登録しました。",
      review: {title: label, fields, accept: unit ? "ユニットを保存" : "ユニットを登録"}});
  };
  return form;
}

function unitList(facility, reload) {
  const add = adder("ユニットを登録", () => unitForm(facility, null, reload));
  const box = el("div", null, "facility-units", el("div", null, "facility-tools", el("h4", "ユニット・棟・フロア"), add.button), add.area);
  const list = el("ul", null, "facility-rows");
  const occupancy = new Map(), today = siteToday();
  for (const stay of facility.residencies) {
    const counts = occupancy.get(stay.unit_id) || {current: 0, future: 0};
    if (stay.started_on > today) counts.future++;
    else counts.current++;
    occupancy.set(stay.unit_id, counts);
  }
  for (const unit of facility.units) {
    const edit = adder("ユニットを編集", () => unitForm(facility, unit, reload));
    const info = el("div", null, "resident-info", el("strong", unit.name), el("p", `表示順 ${unit.sort_order || "未指定"}　ID ${unit.unit_id}`, "hc-quiet"));
    const counts = occupancy.get(unit.unit_id);
    if (unit.active) info.append(el("p", residencySummary(counts?.current || 0, counts?.future || 0)));
    else info.append(chip("利用終了"));
    list.append(el("li", null, "resident-entry", info, el("div", null, "resident-actions",
      edit.button, changeFacilityStatus(facility, unit, reload)), edit.area));
  }
  box.append(list.firstChild ? list : el("p", "ユニットは未登録です。", "hc-quiet"));
  return box;
}

function facilitySuggestions() {
  const list = el("div", null, "hc-card-list facility-suggestions");
  const read = async () => {
    list.replaceChildren(el("p", "同じ住所の患者を確認しています…", "hc-quiet", {role: "status"}));
    try {
      const groups = (await api("hc/facility-candidates")).items;
      if (!list.isConnected) return;
      list.replaceChildren();
      if (!groups.length) list.append(el("p", "同じ住所で入居記録のない患者の組み合わせはありません。", "hc-quiet"));
      for (const group of groups) {
        const fold = el("details", null, "card", el("summary", `${group.address}　${group.patients.length}人`));
        fold.ontoggle = () => {if (fold.open && !fold.querySelector("form")) fold.append(facilityCandidateCard(group));};
        list.append(fold);
      }
    } catch (error) {list.replaceChildren(readProblem("同じ住所の候補を読み込めませんでした。", error, read));}
  };
  read();
  return list;
}

function facilityCandidateCard(group) {
  const form = el("form", null, "candidate-form");
  const place = field(["name", "施設名（必須）"], group.residence_prefix || "", "candidate");
  const wing = field(["unit_name", "ユニット名"], "", "candidate");
  const start = field(["started_on", "入居開始日（必須）", "date"], siteToday(), "candidate");
  const name = place.querySelector("input"), unit = wing.querySelector("input"), first = start.querySelector("input");
  name.required = true; name.maxLength = 100; unit.maxLength = 100; first.required = true;
  const list = el("ul", null, "facility-rows");
  const count = el("p", "", "hc-quiet", {role: "status"});
  const picks = group.patients.map(patient => {
    const check = el("input", null, "", {type: "checkbox", checked: false});
    check.setAttribute("data-draft-choice", "");
    check.setAttribute("data-draft-change", "");
    const who = patientRef(patient)[1];
    const label = el("label", null, "candidate-pick", check, el("span", who));
    const info = el("div", null, "resident-info", label, el("p", patient.residence || "建物・部屋の記入なし", "hc-quiet"));
    const roomField = field(["room_label", "居室"], patient.room_label || "", "candidate");
    const room = roomField.querySelector("input");
    room.disabled = true; room.maxLength = 30; room.setAttribute("aria-label", `${who}の居室`);
    check.onchange = () => {room.disabled = !check.checked; counted();};
    list.append(el("li", null, "resident-entry", info, roomField));
    return {patient, check, room};
  });
  const save = recordActions("同じ住所からの登録", () => showFacilities());
  const submit = el("button", "施設と入居者を確認", "button button-primary", {type: "submit"});
  function counted() {
    const n = picks.filter(item => item.check.checked).length;
    count.textContent = `${n} / ${picks.length}人を選択` + (n > 200 ? "　1回の登録は200人までです。" : "");
    submit.disabled = !n || n > 200;
  }
  save.controls.append(el("p", "同じ住所でも、同じ施設に入居しているとは限りません。入居する方だけにチェックを入れてください。", "visit-caution"),
    el("div", null, "hc-form", place, wing, start), list, count, submit);
  form.append(save.box);
  const clearDraft = guardForm(form, "施設と入居者の登録");
  bindEditorDraft(form, ["facilityImport", "new", group.patients.map(row => [row.patient_id, row.version])]);
  counted();
  form.onsubmit = event => {
    event.preventDefault(); counted();
    if (submit.disabled) {picks[0]?.check.focus(); return;}
    const selected = picks.filter(item => item.check.checked);
    const residents = selected.map(({patient, room}) => ({patient_id: patient.patient_id, expected_version: patient.version, room_label: room.value.trim()}));
    const values = {facility: {name: name.value.trim(), address: group.address}, unit_name: unit.value.trim(), started_on: first.value, residents};
    const people = el("ol", null, "round-confirm");
    for (const {patient, room} of selected) people.append(el("li", `${patientRef(patient)[1]}　${room.value.trim() || "居室未登録"}`));
    return save.submit({op: "facility.import", body: {values}, clearDraft, review: {
      title: "施設と入居者を確認", fields: [["施設名", values.facility.name], ["住所", group.address], ["ユニット", values.unit_name || "なし"],
        ["入居開始日", longDay(first.value)], ["入居者", `${residents.length}人`]], controls: [people], accept: "施設と入居を登録"},
      failure: error => {
        const named = selected.find(({patient}) => (error.fields || []).includes(`residents.${patient.patient_id}`));
        return named ? `${patientRef(named.patient)[1]}　${error.message}` : error.message;
      },
      onResult: data => {
        clearDraft(); save.controls.disabled = true;
        showNotice("施設と入居を登録しました。", "done");
        return showFacilities(data.record.facility.facility_id);
      }});
  };
  return form;
}
hcScreens.register("facilities", {label: "施設", order: 60, navGroup: "care", show: ({facility} = {}) => showFacilities(facility), available: () => hc.enabled, listKind: "hc"});
hcNav.facilityReturnAction = (...args) => facilityReturnAction(...args);
