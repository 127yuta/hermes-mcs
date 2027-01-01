"use strict";
// A date range applies to the comparisons only. The ledger and MCS continue to show their own named time bases.

// A count that opens the list behind it. Only an observed count above zero links: an unread one stays plain text.
function countLink(value, unit, place, open) {
  const text = observedCount(value, unit);
  if (!(Number.isSafeInteger(value) && value > 0)) return text;
  return el("button", text, "text-button", {type: "button", "aria-label": `${place}（${text}）`, onclick: open});
}
const statsMonday = day => shiftDay(day, -(dayOf(day).getUTCDay() + 6) % 7);

function visitsOverview(visits) {
  const states = ["done", "planned", "cancelled"];
  const {table, body} = rowTable(["期間", ...states.map(key => VISIT_STATUS[key])], {label: "期間別の訪問件数", className: "overview-table"});
  for (const [period, row] of [["今日", visits.today], ["今週（月〜日）", visits.week], ["今月", visits.month]]) {
    const cells = states.map(key => el("td", observedCount(row?.[key], "")));
    body.append(el("tr", null, "", el("th", period, "", {scope: "row"}), ...cells));
  }
  const day = visits.today || {}, month = visits.month || {};
  const guide = el("div", null, "stats-notes");
  for (const [key, label] of [["timeless", "今日の時刻未定"], ["unassigned", "今日の担当なし"]]) {
    if (day[key] !== 0) guide.append(el("p", `${label}　${observedCount(day[key])}`, day[key] > 0 ? "hc-caution" : "hc-quiet"));
  }
  const kinds = Object.entries(month.by_kind || {}).map(([kind, n]) =>
    [visitKindName(kind) || "訪問の種類を確認できません", observedCount(n)]);
  const sample = Number.isInteger(month.done) && Number.isInteger(month.cancelled) ? month.done + month.cancelled : null;
  const rate = sample === 0 ? "対象なし" : sample > 0 && Number.isFinite(month.cancel_share)
    ? Math.round(month.cancel_share * 1000) / 10 + "%" : acquisitionLabel("not_fetched");
  const overview = el("details", null, "stats-extra", el("summary", "今月の実施と中止の内訳"),
    kv([...kinds, ["実施のうち緊急", observedCount(month.emergency_done)], ["中止の割合", rate]]),
    el("p", "中止の割合は、実施と中止を合わせた件数をもとに計算します。", "hc-quiet"));
  const jump = el("button", "今日の訪問を見る", "text-button", {type: "button", onclick: () => setScreen("visits", {date: siteToday()})});
  return card("訪問の数", [table, guide, overview], {actions: [jump]});
}

function staffOverview(load, date) {
  // The table compares each person with their own weekly guide only. The fixed 40-a-week check counts
  // a narrower set of visits, so it is listed under the table with its own basis, never in the same column.
  const {table, body} = rowTable(["職員", "今週の訪問", "週の目安"], {label: "職員別の実施と予定", className: "overview-table"});
  for (const row of load.items || []) {
    const name = el("th", row.name, "", {scope: "row"}, el("small", `職員ID ${row.staff_id}`));
    const total = el("td", observedCount(row.week_count));
    if (Number.isSafeInteger(row.week_count) && Number.isSafeInteger(row.week_target) && row.week_count > row.week_target) {
      total.append(el("small", "目安超", "hc-caution"));
    }
    body.append(el("tr", null, "", name, total, el("td", observedCount(row.week_target))));
  }
  const monday = date && Number.isFinite(dayOf(date).valueOf()) ? statsMonday(date) : null;
  const period = monday ? `${dayLabel(monday)}〜${dayLabel(shiftDay(monday, 6))}` : "今週（月曜〜日曜）";
  const parts = [el("p", `${period}の実施と予定を訪問日で数えます。過ぎた日の予定も含みます。`, "hc-quiet"),
    load.items?.length ? table : el("p", Array.isArray(load.items) ? "有効な職員の登録はありません。" : "職員別の件数は未取得です。", "hc-quiet"),
    el("p", "「目安超」は今週の訪問が週の目安（勤務日数×1日の目安）を超えた職員です。施設巡回は1件に数え、同行した訪問も含みます。", "hc-quiet")];
  const over = load.over_weekly_guide;
  const guide = el("div", null, "stats-staff-guide", el("h4", "週40件の確認"));
  if (Array.isArray(over)) {
    const labels = Array.isArray(load.weekly_guide_kinds) && load.weekly_guide_kinds.map(visitKindName);
    const target = labels && labels.every(Boolean) ? labels.map(name => `「${name}」`).join("、") || "すべての訪問" : null;
    // The fee rules set the week of this check, so its days can differ from the table's.
    const periods = load.weekly_guide_periods;
    const weeks = Array.isArray(periods) && periods.every(pair => Array.isArray(pair) && pair.length === 2
      && Number.isFinite(dayOf(pair[0]).valueOf()) && shiftDay(pair[0], 0) === pair[0] && shiftDay(pair[0], 6) === pair[1])
      ? periods.map(([from, to]) => `${dayLabel(from)}〜${dayLabel(to)}`).join("、") : "";
    if (over.length) guide.append(el("p", "週40件を超えた職員　" +
      over.map(person => `${person.name}（職員ID ${person.staff_id}）${observedCount(person.week_count)}`).join("、"), "hc-caution"));
    else if (target && weeks && load.items?.length) guide.append(el("p", "40件を超えた職員はいません。"));
    const scope = target ? `週40件の確認は${target}が対象です。` : "週40件の確認対象は未取得です。";
    const dates = weeks ? `${weeks}の実施と予定を数えます。` : "確認期間は未取得です。";
    guide.append(el("p", scope + dates + "予定チェックとは数え方が異なる場合があります。", "hc-quiet"));
    parts.push(guide);
  } else if (load.items?.length) {
    guide.append(el("p", "週40件の確認結果は未取得です。", "hc-quiet"));
    parts.push(guide);
  }
  return card("職員の負荷", parts);
}

function collabOverview(collab) {
  const tasks = collab?.tasks, messages = collab?.messages;
  const rate = tasks && Number.isFinite(tasks.completion_rate)
    ? Math.round(tasks.completion_rate * 1000) / 10 + "%"
    : tasks && tasks.completion_rate === null ? "対象なし" : acquisitionLabel("not_fetched");
  const taskRows = [
    ["未着手", observedCount(tasks?.open)],
    ["進行中", observedCount(tasks?.in_progress)],
    ["完了", observedCount(tasks?.done)],
    ["期限超過", countLink(tasks?.overdue, "件", "期限超過のタスクを開く", () => openTaskView("overdue"))],
    ["完了率", rate],
  ];
  const msgRows = [
    ["メンション未確認", observedCount(messages?.unconfirmed)],
    ["未解決", observedCount(messages?.unresolved)],
  ];
  const body = [el("h4", "タスク"), kv(taskRows), el("h4", "事業所内の連絡"), kv(msgRows)];
  if (tasks?.by_assignee?.length) {
    const {table, body: tbody} = rowTable(["担当", "未着手", "進行中", "完了", "期限超過"],
      {label: "担当別のタスク件数", className: "overview-table"});
    for (const row of tasks.by_assignee) {
      const who = row.staff_id != null
        ? el("th", row.name, "", {scope: "row"}, el("small", `職員ID ${row.staff_id}`))
        : el("th", row.name || "未割当", "", {scope: "row"});
      tbody.append(el("tr", null, "", who,
        el("td", observedCount(row.open, "")),
        el("td", observedCount(row.in_progress, "")),
        el("td", observedCount(row.done, "")),
        el("td", observedCount(row.overdue, ""), row.overdue > 0 ? "hc-caution" : "")));
    }
    body.push(el("details", null, "stats-extra", el("summary", "担当別のタスク数"), table));
  }
  return card("事業所内の連絡・タスク", body);
}

const STATS_PATIENT_RESOLUTION = {
  no_next: "次の訪問予定が登録されたか、利用状態が変わった",
  no_team: "担当が登録されたか、利用状態または担当者の状態が変わった",
  stale: "訪問記録または利用状態が変わった",
};

function statsPatientSource(data, category, total) {
  const patients = data.patients || {}, page = patients.patient_lists?.[category] || {};
  return {category, day: data.date || "", revision: patients.patient_list_revision,
    total: Number.isSafeInteger(page.total) ? page.total : total,
    nextCursor: typeof page.next_cursor === "string" && page.next_cursor ? page.next_cursor : null};
}

// The patients behind a count, each opening that patient's page. The server sends at most 20 of them;
// an explicit continuation reads the same conditions without repeating the rows already shown.
function statsPatientList(summary, rows, total, note = "", detail = () => "", tone = () => "hc-quiet", source = null) {
  const box = el("details", null, "stats-extra", el("summary", summary));
  box.dataset.statsCategory = source?.category || "";
  if (!Array.isArray(rows)) box.append(el("p", "一覧は未取得です。", "hc-quiet"));
  else {
    let items = rows.map(row => ({...row})), cursor = source?.nextCursor || null;
    let totalCount = Number.isSafeInteger(source?.total) ? source.total : total;
    let unavailable = false, restoring = false;
    const noteLine = el("p", null, "hc-quiet"), list = el("div", null, "stats-patient-items");
    const feedback = el("div", null, "stats-patient-feedback");
    const more = el("button", "続きを表示", "text-button", {type: "button"});
    const {view, actor} = hc, reader = careOperatorReadGuard(), openedOn = siteToday();
    const valid = () => box.isConnected && hc.view === view && reader() && hc.officeWide &&
      hc.mode === "office" && hc.officeSection === "stats" && !box.closest(".ledger-statistics")?.hidden;
    const copyRows = values => values.map(row => ({...row}));
    const capture = () => ({category: source?.category || "", day: source?.day || "", revision: source?.revision,
      total: totalCount, rows: copyRows(items), nextCursor: cursor, expanded: box.open});
    const syncMore = () => {more.hidden = restoring || !cursor || unavailable || Boolean(feedback.firstChild);};
    const updateCount = () => {
      let shown = "";
      if (Number.isSafeInteger(totalCount)) {
        if (totalCount > items.length) shown = `${totalCount}人のうち${items.length}人を表示しています。`;
        else if (totalCount > 20 || items.length > 20) shown = `全${totalCount}人を表示しています。`;
      } else shown = items.length ? `${items.length}人を表示しています。総数は未取得です。` : "総数は未取得です。";
      noteLine.textContent = [note, shown].filter(Boolean).join("");
      noteLine.hidden = !noteLine.textContent;
    };
    const returnNote = (text, follow, {replacesEmpty = false} = {}) => {
      box.querySelector(".stats-return-note")?.remove();
      if (replacesEmpty && !items.length) list.replaceChildren();
      const noteNode = el("p", text, "state-note stats-return-note", {tabIndex: -1, role: "status"});
      box.insertBefore(noteNode, list);
      if (follow) {
        noteNode.focus({preventScroll: true});
        noteNode.scrollIntoView?.({block: "nearest"});
      }
      return noteNode;
    };
    const openStatsPatient = row => {
      if (!valid()) return;
      const statsReturn = {...capture(), patientId: row.patient_id};
      openPatient(row.patient_id, {back: {screen: "office", section: "stats", label: "統計の一覧に戻る",
        category: statsReturn.category, stats: statsReturn,
        returnOptions: {section: "stats", statsReturn}}});
    };
    const patientButton = row => {
      const name = patientRef(row)[1];
      if (!Number.isSafeInteger(row.patient_id) || row.patient_id <= 0) return name;
      const button = el("button", name, "text-button", {type: "button",
        "aria-label": `${name}を開く`, onclick: () => openStatsPatient(row)});
      button.dataset.statsPatient = String(row.patient_id);
      return button;
    };
    const rowNode = row => el("p", null, tone(row), patientButton(row), detail(row));
    const drawRows = (from = 0) => items.slice(from).forEach(row => list.append(rowNode(row)));
    const findPatient = patientId => list.querySelector(`[data-stats-patient="${patientId}"]`);
    const showProblem = (problem, follow) => {
      feedback.replaceChildren(problem);
      syncMore();
      if (!follow) return;
      const retry = problem.querySelector("button");
      retry.focus({preventScroll: true});
      retry.scrollIntoView?.({block: "nearest"});
    };
    const changedRead = follow => {
      unavailable = true;
      showProblem(readProblem("表示中に統計が変わりました。統計を読み込み直してください。", null,
        () => setScreen("office", {section: "stats"}), valid), follow);
    };
    const readMore = async (follow, retryReturn = null) => {
      if (!cursor || unavailable) return false;
      if (siteToday() !== openedOn) {changedRead(follow()); return false;}
      const marker = cursor, before = items.length;
      let page;
      try {
        page = await api("hc/stats-patients", {actor, cursor: marker, category: source?.category || "", day: source?.day || ""});
      } catch (error) {
        if (!valid() || marker !== cursor) return false;
        if (error?.code === "stale_client" || error?.status === 409) changedRead(follow());
        else {
          const label = retryReturn ? "戻る前の患者を確認する続きを読み込めませんでした。" : "続きの患者を読み込めませんでした。";
          showProblem(readProblem(label, error, retryReturn || manualRead, valid), follow());
        }
        return false;
      }
      if (!valid() || marker !== cursor) return false;
      if (siteToday() !== openedOn || page?.category !== (source?.category || "") || page?.day !== (source?.day || "") ||
          page?.revision !== source?.revision || !Array.isArray(page.items) || !page.items.length ||
          page.next_cursor === marker || (Number.isSafeInteger(totalCount) && page.total !== totalCount)) {
        changedRead(follow());
        return false;
      }
      feedback.replaceChildren();
      items.push(...copyRows(page.items));
      cursor = typeof page.next_cursor === "string" && page.next_cursor ? page.next_cursor : null;
      if (Number.isSafeInteger(page.total)) totalCount = page.total;
      drawRows(before);
      updateCount();
      syncMore();
      if (!retryReturn && follow()) {
        const target = findPatient(page.items[0]?.patient_id) || (cursor ? more : list.lastElementChild);
        target?.focus?.({preventScroll: true});
        target?.scrollIntoView?.({block: "nearest"});
      }
      return true;
    };
    const manualRead = async () => {
      const follow = watchActionFocus(document.activeElement, {reading: true});
      try {await readMore(follow);} finally {follow();}
    };
    const readUntilPatient = async (patientId, retry, follow) => {
      // The automatic scan owns the cursor until it stops, including between successive pages.
      restoring = true;
      syncMore();
      try {
        while (!findPatient(patientId) && cursor && !unavailable && valid() && box.open) {
          if (!await readMore(follow, retry)) break;
        }
      } finally {
        restoring = false;
        syncMore();
      }
    };
    bindReadButton(more, manualRead, valid);
    syncMore();
    updateCount();
    drawRows();
    if (!items.length && totalCount === 0) list.append(el("p", "該当する患者はいません。", "hc-quiet"));
    box.append(noteLine, list, feedback);
    if (items.length) box.append(el("p", null, "stats-patient-more", more));
    box.statsList = {
      capture, returnNote, readUntilPatient, patientButton: findPatient,
      total: () => totalCount, complete: () => !cursor && totalCount === items.length, valid,
      restore(snapshot) {
        if (!Array.isArray(snapshot?.rows)) return false;
        items = copyRows(snapshot.rows);
        cursor = typeof snapshot.nextCursor === "string" && snapshot.nextCursor ? snapshot.nextCursor : null;
        totalCount = Number.isSafeInteger(snapshot.total) ? snapshot.total : totalCount;
        list.replaceChildren();
        drawRows();
        updateCount();
        syncMore();
        box.open = snapshot.expanded !== false;
        return true;
      },
    };
  }
  return box;
}

function statsResolutionReason(category, data, day, activeStaff) {
  if (!data || data.clinical_restricted) return null;
  const inactive = data.patient?.status && data.patient.status !== "active" ? "利用状態が変わった" : "";
  if (category === "no_next") return inactive || (data.next_visits?.length ? "次の訪問予定が登録された" : null);
  if (category === "no_team") {
    // The sheet can also list an inactive staff member. The overview counts only active staff.
    const assigned = data.team?.some(member => activeStaff?.some(staff => staff.staff_id === member.staff_id));
    return inactive || (assigned ? "担当職員がいる" : null);
  }
  if (category === "stale") {
    const since = shiftDay(day, -13);
    return inactive || (data.recent_visits?.some(row => row.status === "done" && row.visit_date >= since)
      ? "前回の訪問から14日未満になった" : null);
  }
  return null;
}

async function restoreStatsPatientReturn(grid, data, returning, current, follow) {
  if (!returning || !Number.isSafeInteger(returning.patientId) || returning.patientId <= 0) return;
  const box = grid.querySelector(`[data-stats-category="${returning.category}"]`), list = box?.statsList;
  if (!list || !list.valid()) return;
  box.open = true;
  if (returning.day !== data.date) {
    list.returnNote("集計日が変わりました。開いていた一覧には戻らず、現在の集計を表示しています。", follow());
    return;
  }
  const unchanged = Number.isSafeInteger(returning.revision) && returning.revision === data.patients?.patient_list_revision;
  if (unchanged) list.restore(returning);
  else {
    const retry = async () => {
      const again = watchActionFocus(document.activeElement, {reading: true});
      try {await restoreStatsPatientReturn(grid, data, returning, current, again);} finally {again();}
    };
    await list.readUntilPatient(returning.patientId, retry, follow);
  }
  if (!current() || !list.valid() || !box.open) return;
  // Check the actual rows, even if a continuation stopped early.
  const target = list.patientButton(returning.patientId);
  if (target) {
    if (follow()) {
      target.focus({preventScroll: true});
      target.scrollIntoView?.({block: "nearest"});
    }
    return;
  }
  if (box.querySelector(".read-problem")) return;
  if (unchanged || !list.complete()) {
    list.returnNote(unchanged ? "開いていた患者を現在の一覧で確認できませんでした。統計を読み込み直してください。" :
      "一覧を最後まで取得できないため、開いていた患者が現在も対象か確認できません。", follow());
    return;
  }
  const before = returning.rows?.find(row => row.patient_id === returning.patientId);
  const name = before ? patientRef(before)[1] : `患者ID ${returning.patientId}`;
  let reason = null;
  try {
    const sheetData = await api("hc/sheet", scopeParams({patient: returning.patientId}));
    if (!sheetData.clinical_restricted && sheetData.patient?.patient_id === returning.patientId) {
      reason = statsResolutionReason(returning.category, sheetData, returning.day, data.staff_load?.items)
        || STATS_PATIENT_RESOLUTION[returning.category];
    }
  } catch {}
  if (!current() || !list.valid() || !box.open || list.patientButton(returning.patientId)) return;
  const result = reason ? `${name}は${reason}ため、この一覧から外れました。` :
    "開いていた患者はこの一覧から外れました。理由は確認できませんでした。";
  list.returnNote(`${result}現在は${observedCount(list.total(), "人")}です。`, follow(), {replacesEmpty: true});
}

function overviewCards(data) {
  const patients = data.patients || {}, records = data.records || {}, output = data.outputs || {}, notices = data.notices || {};
  const noNext = statsPatientList("次の訪問予定がない患者の一覧", patients.no_next_patients, patients.no_next,
    "", () => "", () => "hc-quiet", statsPatientSource(data, "no_next", patients.no_next));
  const noTeam = statsPatientList("担当職員がいない患者の一覧", patients.no_team_patients, patients.no_team,
    "", () => "", () => "hc-quiet", statsPatientSource(data, "no_team", patients.no_team));
  const reveal = list => () => {list.open = true; list.querySelector("summary").focus();};
  const fields = [["利用中の患者", observedCount(patients.active, "人")], ["入院中", observedCount(patients.hospitalized, "人")],
    ["次の訪問予定がない患者", countLink(patients.no_next, "人", "次の訪問予定がない患者の一覧を開く", reveal(noNext))],
    ["担当職員がいない患者", countLink(patients.no_team, "人", "担当職員がいない患者の一覧を開く", reveal(noTeam))],
    ["位置情報の登録なし", observedCount(patients.no_location, "人")]];
  if (patients.no_coverage != null) fields.push(["保険の登録なし", observedCount(patients.no_coverage, "人")]);
  const stale = statsPatientList("前回の訪問から14日以上の患者", patients.stale, patients.stale_total, "訪問から日数が経った順に表示します。",
    row => ` ・ ${row.days_since}日 ・ ${row.has_planned ? "予定あり" : "予定なし"}`, row => row.has_planned ? "hc-quiet" : "hc-caution",
    statsPatientSource(data, "stale", patients.stale_total));
  const docs = [["実施した訪問", observedCount(records.month_done)], ["訪問メモあり", observedCount(records.memo_written)],
    ["訪問メモの記録なし", observedCount(records.memo_missing)]];
  if (records.rx_records_confirmed_month != null) docs.push(["確定した訪問記録", observedCount(records.rx_records_confirmed_month)]);
  const drafts = [["訪問記録", "rx_records_draft"], ["報告書", "rx_reports_draft"], ["計画書", "care_plans_draft"]]
    .filter(([, key]) => key in records).map(([name, key]) => [name, observedCount(records[key])]);
  const documents = [kv(docs)];
  if (drafts.length) documents.push(el("h4", "現在の下書き（全期間）"), kv(drafts));
  const issued = [["予定表の発行先", observedCount(output.schedules_issued_month)], ["渡した記録", observedCount(output.handovers_month)],
    ["渡した記録がない発行先", observedCount(output.issued_without_handover)]];
  const count = [["未確認", countLink(notices.open, "件", "今日の画面でお知らせを確認する", () => setScreen("today", {focusNotices: true}))],
    ["うち重要", observedCount(notices.high)], ["確認記録あり", observedCount(notices.acked)]];
  if (notices.unavailable) count.push(["取得できなかったモジュール", observedCount(notices.unavailable)]);
  // 「今日」 names a visit in its list of open contacts only there, so its own count of notices can be smaller.
  const contacts = notices.open > 0 && contactsEnabled() ?
    [el("p", "「未確認」には、「今日」の「連絡が未確定の訪問」に出る分も含みます。", "hc-quiet")] : [];
  return [visitsOverview(data.visits || {}), card("患者と登録状況", [kv(fields), noNext, noTeam, stale]),
    card("記録と文書（今月）", documents), card("出力とお知らせ", [el("h4", "今月の予定表"), kv(issued),
      el("h4", notices.unavailable ? "現在のお知らせ（取得分のみ）" : "現在のお知らせ"), kv(count), ...contacts]), staffOverview(data.staff_load || {}, data.date),
    collabOverview(data.collaboration),
    ...(hc.officeWide && data.date
      ? hc.enabledModules().flatMap(mod => {
        if (mod.statisticsGuard && !mod.statisticsGuard(data)) return [];
        const extra = mod.statisticsCards?.(data) ?? mod.statisticsCard?.(data);
        return Array.isArray(extra) ? extra : extra ? [extra] : [];
      }) : [])];
}

function statsLookup(title, sections) {
  // Choosing only selects: arrow keys walk the list without the focus jumping away. The button moves.
  const cards = [...sections].map(section => ({section, heading: section.querySelector("h3")}));
  const select = pickList([["", "見たい分類を選ぶ"], ...cards.map(({heading}, i) => [String(i), heading.textContent])]);
  select.id = `stats-lookup-${++recordControlId}`;
  const go = el("button", "移動", "button", {type: "button", onclick: () => {
    const item = select.value && cards[Number(select.value)];
    if (!item) {select.focus(); return;}
    const {section, heading} = item;
    heading.tabIndex = -1;
    heading.focus({preventScroll: true});
    section.scrollIntoView?.({block: "start"});
  }});
  const menu = el("div", null, "stats-lookup", el("label", title, "", {htmlFor: select.id}), select, go);
  cards.forEach(({section, heading}, index) => {
    const back = el("button", null, "text-button stats-back no-print", {type: "button",
      "aria-label": `${heading.textContent}から${title}へ戻る`, onclick: () => {
        select.value = String(index);
        select.focus({preventScroll: true});
        menu.scrollIntoView?.({block: "start"});
      }}, icon("list"), el("span", "分類へ"));
    section.querySelector(".card-head").append(back);
  });
  return menu;
}

async function showStats(options = {}) {
  const current = hcScreen(); closeDetail(); markPatient(null);
  shell.heading("統計", "在宅台帳とMCSの集計を確認し、期間を指定して比較する");
  const nav = el("div", null, "record-subnav stats-nav", {role: "group", "aria-label": "統計の種類"});
  const ledger = el("div", null, "ledger-statistics"), chat = el("div", null, "chat-statistics");
  const period = periodReport(current);
  const root = el("div", null, "stats-office", nav);
  if (hc.scope && hc.scope !== "all") {
    root.append(el("p", "統計は事業所全体の数値です。期間比較では集計対象を別に選べます。", "state-note"));
  }
  const pages = [["台帳", ledger], ["MCS", chat], ["期間比較・月報", period]];
  const buttons = [];
  const opened = [];
  const activate = index => {
    hc.statsView = index;
    pages.forEach(([, section], n) => {section.hidden = n !== index; buttons[n].setAttribute("aria-pressed", String(n === index));});
    if (index === 2) return period.startReport();
    // Keep both the in-flight read and the user's table selection when switching tabs.
    return opened[index] ??= readers[index]();
  };
  for (const [name, panel] of pages) {
    const i = buttons.length;
    const button = el("button", name, "button", {type: "button", onclick: () => activate(i)});
    buttons.push(button);
    nav.append(button);
    root.append(panel);
  }
  hcMain(officePage("stats", root));
  const load = (panel, route, label, build) => {
    panel.replaceChildren(el("p", `${label}の統計を読み込んでいます…`, "hc-quiet", {role: "status"}));
    let problem = null, partial = "";
    const read = async () => {
      const reader = panel === ledger ? careOperatorReadGuard() : null;
      const follow = panel === ledger && options.statsReturn ? watchActionFocus(document.activeElement, {reading: true}) : null;
      try {
        const data = await api(route, panel === ledger ? {actor: hc.actor} : {});
        if (!current() || (reader && !reader())) return;
        const {caption, grid, missing = "", afterDraw = null} = build(data);
        // A partial-read warning belongs above the index. Only actual tables are destinations.
        const lookup = statsLookup(label + "の分類", grid.querySelectorAll(".card"));
        const before = panel.querySelector(".stats-lookup")?.querySelector("select");
        const selected = before && [...before.options].find(option => option.value === before.value)?.textContent;
        const select = lookup.querySelector("select");
        const match = [...select.options].find(option => option.textContent === selected);
        if (match) select.value = match.value;
        const focus = document.activeElement;
        const onRetry = problem?.contains(focus);
        partial = missing;
        problem = missing ? readProblem(missing, null, read) : null;
        panel.replaceChildren(el("p", caption, "hc-quiet"), ...[problem, lookup, grid].filter(Boolean));
        if (!follow && !panel.hidden && (onRetry || before === focus)) {
          const target = onRetry && problem ? problem.querySelector("button") : select;
          target.focus({preventScroll: true});
          target.scrollIntoView?.({block: "nearest"});
        }
        if (afterDraw) await afterDraw(follow);
      } catch (error) {
        if (!current() || (reader && !reader())) return;
        if (error?.status === 403) {
          // The reader may have lost access since a partial result. Do not leave the old table visible.
          panel.replaceChildren(readProblem(`${label}の統計は現在の接続では表示できません。閲覧できる範囲を確認してください。`, null, null));
          return;
        }
        if (partial && problem) {
          problem.problemLabel.textContent = partial + " 再取得に失敗したため、前回の集計を表示しています。";
          return;
        }
        const restore = problem?.contains(document.activeElement);
        problem = readProblem(`${label}の統計を読み込めませんでした。閲覧範囲と公開状況を確認してください。`, error, read);
        panel.replaceChildren(problem);
        if (restore && !panel.hidden && (!follow || follow())) problem.querySelector("button").focus();
      } finally {follow?.();}
    };
    return read();
  };
  const readers = [() => load(ledger, "hc/stats", "台帳", data => {
    const grid = el("div", null, "stats-grid", ...overviewCards(data));
    return {caption: `事業所全体 ・ ${data.date ? longDay(data.date) : "集計日未取得"}`, grid,
      afterDraw: follow => restoreStatsPatientReturn(grid, data, options.statsReturn, current, follow)};
  }), () => load(chat, "ops/statistics", "MCS", data => {
    const unreadable = Array.isArray(data.counts.unavailable_modules) ? data.counts.unavailable_modules : [];
    const missing = data.homecare_stats_unavailable ? "台帳から取得する集計を読み込めませんでした。"
      : unreadable.length ? `${unreadable.map(row => row.label || row.module).join("、")}の集計を読み込めませんでした。` : "";
    return {caption: "MCS集計時点　" + postTime(data.snapshot.generated_at) + "（日本時間）。記録の有無だけでは対応状況を判断できません。",
      grid: mcsStatsCards(data), missing};
  })];
  await activate(options.statsReturn ? 0 : pages[hc.statsView] ? hc.statsView : 0);
}

function mcsStatsCards(data) {
  const c = data.counts;
  const section = (title, note, rows, missing = "集計不可") => {
    const {table, body} = rowTable(["項目", "集計"], {label: title, className: "mcs-stats-table"});
    for (const [label, key, unit = "件"] of rows) {
      const line = el("tr"), value = c[key];
      let text = missing;
      if (Number.isFinite(value)) {
        const n = unit === "%" ? Math.round(value * 1000) / 10 : unit === "分" ? Math.round(value / 6) / 10 : value;
        text = n.toLocaleString("ja-JP") + unit;
      } else if (value === null) text = "対象なし";
      line.append(el("th", label, null, {scope: "row"}), el("td", text));
      body.append(line);
    }
    return card(title, [el("p", note, "hc-quiet"), table]);
  };
  const stamps = [["viewed", "見ました"], ["accepted", "承知"], ["thanked", "感謝"], ["good", "いいね"], ["completed", "完了"]];
  const grid = el("div", null, "cards hc-statistics");
  grid.append(
    section("依頼と期限", "台帳で未着手・進行中の依頼。集計日が期限のものは期限超過に含みません。", [
      ["未着手・進行中", "open"], ["期限超過", "overdue"], ["うち8日以上超過", "over_week"],
      ["集計日が期限", "today"], ["期限の指定なし", "undated"], ["期限を読み取れない", "invalid"]]),
    section("見直しの候補（シグナル）", "集計時点で見直しを終えていないシグナル（事業所全体）。職員別には数えません。", [
      ["開いている候補", "signals_open"]], c.signals_open_unreadable ? "集計不可（読めない記録あり）" : acquisitionLabel("not_fetched")),
    section("投稿の確認", "直近30日間。時間は最初の確認時刻を特定できた投稿のみで集計します。", [
      ["確認記録なし・投稿から24時間以上", "unconfirmed_over_24h"], ["確認記録なし（全体）", "posts_without_confirmation"],
      ["確認記録あり", "posts_with_any_confirmation"], ["確認の有無を判定できない", "uncountable_confirmation_posts"],
      ["時間を計測できた投稿", "observed"], ["確認までの中央値", "median", "分"], ["90%が確認された時間", "p90", "分"]]),
    section("チャット処理時間", "直近30日間の投稿。90%が確認された時間は計測できた投稿の約9割が収まる時間です。通知処理は配送完了とは異なります。", [
      ["対象投稿", "chat_posts"], ["初回取得まで計測できた投稿", "capture_measured"],
      ["投稿から初回取得・中央値", "capture_median", "秒"], ["同・90%が確認された時間", "capture_p90", "秒"],
      ["初回取得まで計測不可", "capture_missing"], ["通知処理まで計測できた投稿", "notification_measured"],
      ["初回取得から通知処理・中央値", "notification_median", "秒"], ["同・90%が確認された時間", "notification_p90", "秒"],
      ["古い投稿のため通知対象外", "age_excluded"], ["その他・通知処理まで計測不可", "notification_missing"]]),
    section("スタンプの受信", "直近30日間の投稿を対象に、ログイン中のMCSアカウントの投稿に他の人が付けたスタンプを数えます。", [
      ["観測できた本人の投稿", "stamp_own_posts"], ["受信合計", "stamp_received"],
      ...stamps.map(([key, label]) => [label, "received_" + key])]),
    section("スタンプの送信", "同じ期間の投稿に本人が付けたスタンプ。送受信とも最終観測時に残っている数で、取消済みは含みません。", [
      ["送信合計", "stamp_sent"], ...stamps.map(([key, label]) => [label, "sent_" + key])]),
    section("スタンプの取得状況", "直近30日間の投稿。未取得・取得失敗はスタンプなしに含めません。", [
      ["観測済み", "stamp_observed"], ["スタンプあり", "stamp_reacted"], ["スタンプなし", "stamp_zero"],
      ["未取得・期間外の観測", "stamp_missing"], ["取得失敗・形式不正", "stamp_failed"], ["観測済み・投稿者を特定できない投稿", "stamp_unknown_sender"]]),
    ...(data.coop_labels ? [
    section(data.coop_labels.enrollment, "coop_total" in c ? "現在の登録状況。契約・説明・交付は利用中と準備中の記録を確認します。" : data.coop_labels.unavailable, [
      ["登録患者", "coop_total", "人"], ["利用中", "coop_active", "人"], ["準備中", "coop_preparing", "人"],
      ["休止中", "coop_suspended", "人"], ["終了", "coop_ended", "人"], ["契約の記録なし", "coop_contract", "人"],
      ["患者への説明記録なし", "coop_patient", "人"], ["関係職種への説明記録なし", "coop_team", "人"], [data.coop_labels.doc_missing || "初回文書の交付記録なし", "coop_doc", "人"]]),
    section(data.coop_labels.settlement, "全期間の案件を現在の状態で集計。精算の内訳は報告済み・精算済みの案件が対象です。", [
      ["案件合計", "cases_total"], ["対象患者（実人数）", "cases_people", "人"], ["依頼中", "cases_requested"], ["受諾済み", "cases_accepted"],
      ["依頼中・受諾済みのうち緊急度が高い案件", "cases_urgent"], ["辞退", "cases_declined"], ["報告済み", "cases_reported"],
      ["精算済み", "cases_settled"], ["取消", "cases_cancelled"], ["精算未確認", "cases_unconfirmed"],
      ["請求済み", "cases_invoiced"], ["支払済み", "cases_paid"]])] : []),
    section("投稿量と偏り", "直近30日間。週の比較は集計日を除く7日間ずつ。部屋数と患者数は一致しない場合があります。", [
      ["集計日前の7日間", "week"], ["その前の7日間", "previous"], ["30日間の投稿", "posts"],
      ["1日の最多投稿", "peak"], ["平日8〜20時以外", "outside"], ["依頼を抽出した投稿", "requests"],
      ["投稿のある部屋", "rooms", "室"], ["投稿数上位1割の部屋が占める割合", "concentrated", "%"],
      ["取得済みで投稿ゼロの部屋", "quiet", "室"], ["取得が不完全な部屋", "incomplete", "室"], ["本文の状態により除外した投稿", "excluded"]]),
    section("薬の変更と期限", "変更は言及のある部屋数。終了日は投稿から抽出した候補です。", [
      ["変更あり・7日間", "last_7d", "室"], ["変更あり・14日間", "last_14d", "室"], ["変更あり・30日間", "last_30d", "室"],
      ["集計日から14日後までに終了する期間", "periods"], ["該当する部屋", "expiring", "室"],
      ["変更後の確認期間", "window", "日"], ["確認期間を経過した変更投稿（全期間）", "changes"],
      ["うち依頼登録も期間内の後続投稿も見つからない", "no_follow"]]),
    section("曜日別の投稿", "直近30日間の合計。曜日によって集計日数が異なります。",
      [..."月火水木金土日"].map((day, i) => [day + "曜日", "weekday_" + i])),
    section("緊急度の記録", "直近30日間の投稿。未抽出の投稿は通常に含めません。", [
      ["緊急度が高い", "urgency_high"], ["通常", "urgency_normal"], ["判定不明", "urgency_unknown"], ["未抽出", "urgency_unextracted"]]),
    section("通知の配送", "直近30日間。送信結果と職員の確認記録は別に数えます。", [
      ["通知カード", "cards"], ["うち確認記録あり", "card_confirmed"], ["新規送信", "create"], ["更新", "update"],
      ["送信なし", "not_sent"], ["送信結果不明", "unknown"]]),
    section("保存している記録", "MCSの全期間。保管済みの部屋や本文を取得できなかった投稿も含みます。", [
      ["部屋", "rooms_total", "室"], ["投稿のある部屋", "rooms_with_posts_in_scope", "室"], ["投稿", "posts_in_scope"],
      ["投稿者IDの種類", "distinct_senders_in_scope", "種類"], ["組織名の種類", "distinct_organizations_in_scope", "種類"],
      ["通知を分けて送った部分（合計）", "total_parts"], ["すべて配送済みの通知", "renders_complete"], ["配送待ち・一部未配送の通知", "renders_incomplete"]]),
    section("締めと引き継ぎ", "最後に締めた日までの365日間。各日の最新版を集計し、読取不能な記録は内訳から除きます。", [
      ["締めた日", "days", "日"], ["確認済み", "confirmed"], ["担当あり", "assigned"], ["保留", "deferred"],
      ["外部で対応", "external_done"], ["未確認", "unconfirmed"], ["集計対象外の部屋がある日", "excluded_days", "日"],
      ["読取不能な記録", "malformed"]]));
  return grid;
}

function periodReport(current) {
  const panel = el("section", null, "hc-period"), controls = el("div", null, "period-inputs");
  const output = el("div"), today = siteToday(), month = today.slice(0, 8) + "01";
  const monday = statsMonday(today);
  const fiscal = String(Number(today.slice(0, 4)) - (today.slice(5, 7) < "04" ? 1 : 0)) + "-04-01";
  const ranges = [["今月", month, today], ["先月", shiftDay(month, -1).slice(0, 8) + "01", shiftDay(month, -1)],
    ["今日", today, today], ["昨日", shiftDay(today, -1), shiftDay(today, -1)], ["今週", monday, today],
    ["先週", shiftDay(monday, -7), shiftDay(monday, -1)], ["今年度", fiscal, today], ["指定期間"]];
  const preset = pickList(ranges.map(([name], i) => [i, name]));
  const date = day => el("input", null, "", {type: "date", value: day, required: true, min: "2001-01-01", max: "2098-12-31"});
  const start = date(month), end = date(today);
  const compare = pickList([["previous", "直前の同日数"], ["week", "1週間前"], ["month", "1か月前"], ["year", "1年前"]]);
  const filter = pickList([["", "事業所全体"], ["staff", "担当職員"], ["patient", "患者"], ["facility", "施設"],
    ["profession", "投稿者の職種"], ["organization", "投稿者の組織"]]);
  const value = pickList([]);
  const choice = reviewField("絞り込み", value);
  choice.hidden = true;
  const candidates = el("div", null, "period-candidates");
  const dateIssue = el("p", "", "field-problem", {role: "alert", hidden: true});
  dateIssue.id = `period-issue-${++recordControlId}`;
  function checkDates() {
    const incomplete = [start, end].find(day => !day.value || day.validity?.badInput);
    const outside = [start, end].find(day => day.value.length !== 10 || day.value < day.min || day.value > day.max);
    const reversed = end.value < start.value;
    const tooLong = dayOf(end.value) - dayOf(start.value) > 365 * 86400000;
    const invalid = incomplete || outside || ((reversed || tooLong) && end);
    const label = invalid === start ? "開始日" : "終了日";
    dateIssue.textContent = incomplete ? `${label}の年月日をすべて入力してください。` :
      outside ? `${label}は2001年から2098年の範囲で指定してください。` :
        reversed ? "終了日は開始日と同じ日か、それより後の日付にしてください。" :
          tooLong ? "開始日を含めて366日以内の期間を指定してください。" : "";
    dateIssue.hidden = !invalid;
    for (const input of [start, end]) {
      if (input === invalid) {
        input.setAttribute("aria-invalid", "true");
        input.setAttribute("aria-describedby", dateIssue.id);
      } else {
        input.removeAttribute("aria-invalid");
        input.removeAttribute("aria-describedby");
      }
    }
    return invalid;
  }
  const run = el("button", "集計する", "button button-primary", {type: "button"});
  let choices = {}, seq = 0, options = 0, indexed = null, initialized = false;
  const ready = () => {
    run.removeAttribute("aria-busy");
    run.removeAttribute("aria-disabled");
    run.disabled = Boolean(filter.value && !value.value);
  };
  const invalidate = () => {
    seq++; output.replaceChildren(); ready();
    if (!dateIssue.hidden) checkDates();
  };
  preset.onchange = () => {
    const [, a, b] = ranges[Number(preset.value)];
    if (a) {start.value = a; end.value = b;}
    else start.focus();
    invalidate();
  };
  start.onchange = end.onchange = start.oninput = end.oninput = () => {invalidate(); preset.value = String(ranges.length - 1);};
  compare.onchange = value.onchange = invalidate;
  const changeFilter = async () => {
    const kind = filter.value, token = ++options;
    // A period edit invalidates the report, but not the subject choices or their retry action.
    if (!candidates.contains(document.activeElement)) candidates.replaceChildren();
    choice.hidden = !kind; value.replaceChildren(); value.value = "";
    invalidate();
    if (!kind) return;
    value.append(el("option", "候補を取得中…", "", {value: ""}));
    value.disabled = true;
    try {
      let rows;
      if (kind === "staff") rows = hc.staff;
      else if (kind === "patient") rows = (await api("hc/patients")).items;
      else if (kind === "facility") rows = (await api("hc/facilities")).items;
      else {
        if (!choices[kind] && indexed) await indexed;
        if (!current() || token !== options) return;
        if (!choices[kind]) {
          const result = await api("ops/statistics.period", {start: today, end: today, compare: "previous"});
          if (!current() || token !== options) return;
          choices = result.choices || {};
        }
        rows = choices[kind];
      }
      if (!current() || token !== options) return;
      if (!Array.isArray(rows)) throw new Error();
      value.replaceChildren(el("option", rows.length ? "選んでください" : "候補なし", "", {value: ""}));
      rows.forEach(row => {
        const name = kind === "staff" ? staffOptionLabel(row) : kind === "patient" ? patientRef(row)[1] :
          kind === "facility" ? `${row.name}（施設ID ${row.facility_id}）` : String(row);
        const optVal = typeof row === "string" ? row : row[kind + "_id"];
        if (typeof row !== "string" && (!Number.isSafeInteger(optVal) || optVal <= 0)) throw new Error();
        value.append(el("option", name, "", {value: String(optVal)}));
      });
      value.disabled = !rows.length;
      const restore = candidates.contains(document.activeElement);
      candidates.replaceChildren();
      if (!rows.length) candidates.append(el("p", "選択できる項目がありません。対象を変更してください。", "hc-quiet", {role: "status"}));
      if (restore && !panel.hidden) (rows.length ? value : filter).focus();
    } catch (error) {
      if (current() && token === options) {
        value.replaceChildren(el("option", acquisitionLabel("not_fetched"), "", {value: ""}));
        const restore = candidates.contains(document.activeElement);
        const problem = readProblem("集計対象を取得できませんでした。", error, changeFilter);
        candidates.replaceChildren(problem);
        if (restore && !panel.hidden) problem.querySelector("button").focus();
      }
    }
  };
  filter.onchange = changeFilter;
  run.onclick = async () => {
    if (run.getAttribute("aria-busy") === "true" || run.disabled) return;
    const from = start.value, until = end.value, kind = filter.value, id = value.value;
    const invalid = checkDates();
    if (invalid) {
      invalid.focus({preventScroll: true});
      invalid.scrollIntoView?.({block: "center"});
      return;
    }
    if (kind && !id) {value.focus(); return;}
    const token = ++seq;
    if (output.contains(document.activeElement)) run.focus({preventScroll: true});
    run.setAttribute("aria-busy", "true");
    run.setAttribute("aria-disabled", "true");
    output.replaceChildren(el("p", "集計しています…", "hc-quiet", {role: "status"}));
    try {
      const data = await api("ops/statistics.period", {start: from, end: until, compare: compare.value, filter: kind, value: id});
      if (!current()) return;
      if (data.choices && (seq === token || !Object.keys(choices).length)) choices = {...choices, ...data.choices};
      if (seq !== token) return;
      const detail = kind ? value.selectedOptions?.[0]?.textContent : "";
      renderPeriod(output, data, kind, detail);
      if (!panel.hidden && document.activeElement === run) {
        const heading = output.querySelector(".period-heading");
        heading.tabIndex = -1;
        heading.focus({preventScroll: true});
        heading.scrollIntoView?.({block: "start"});
      }
    } catch (error) {
      if (current() && token === seq) output.replaceChildren(readProblem("集計できません。期間と閲覧範囲を確認してください。", error, () => run.onclick()));
    } finally {if (token === seq) ready();}
  };
  controls.append(reviewField("対象期間", preset), reviewField("比較期間", compare), reviewField("開始日", start),
    reviewField("終了日", end), dateIssue, reviewField("集計対象", filter), choice, candidates, run);
  panel.append(el("h2", "期間比較・月報・CSV"), controls, output);
  panel.startReport = () => {
    if (initialized) return;
    initialized = true;
    indexed = run.onclick();
  };
  return panel;
}

function renderPeriod(output, data, filter, detail = "") {
  const {selected, previous, current} = data, dates = r => r.start + " 〜 " + r.end;
  const tools = el("div", null, "hc-period-controls"), tables = el("div");
  const scope = ({staff: "担当職員", patient: "患者", facility: "施設", profession: "投稿者の職種", organization: "投稿者の組織"})[filter];
  const selection = scope ? scope + "別に絞り込み" : "事業所全体";
  const feedback = el("p", "", "hc-quiet", {role: "status"});
  const csv = [["集計期間", "比較期間", "分類", "項目", "単位", "対象", "比較", "差"]];
  const download = el("button", "集計CSV", "button", {type: "button"});
  const copyCsv = el("button", "CSVをコピー", "button", {type: "button"});
  const print = el("button", "月報を印刷", "button", {type: "button"});
  // Favorites live in the office ledger, never on the terminal: any device shows the same pinned sections first.
  const saved = new Set(data.favorites || []);
  const favoriteActors = data.favorite_actors || {};
  const groups = [];
  const pin = () => {
    for (const group of groups) {
      const order = [...group.cards].sort((a, b) => saved.has(b[0]) - saved.has(a[0]));
      for (const [, node] of order) group.box.append(node);
    }
  };
  print.onclick = () => {
    const copy = el("div", null, "hc-period");
    for (const node of [...tables.children]) {
      if (node.classList?.contains("no-print")) continue;
      const cloned = node.cloneNode(true);
      // Favorites also show the registering staff member's name beside the button.
      for (const actions of cloned.querySelectorAll(".card-actions")) actions.remove();
      for (const hidden of cloned.querySelectorAll(".no-print")) hidden.remove();
      for (const button of cloned.querySelectorAll("button")) button.remove();
      copy.append(cloned);
    }
    showPrintSheet("印刷用の月報", print, el("h1", "業務月報　" + dates(selected)),
      el("p", selection + " ／ 比較 " + dates(previous) + " ／ MCS集計 " + postTime(data.snapshot.generated_at) + " ／ 集計値だけを含み、個人の名前は出ません。", "hc-quiet"), copy);
  };
  const csvContent = () => buildCsv(csv);
  download.onclick = () => {
    downloadBlob(new Blob([csvContent()], {type: "text/csv;charset=utf-8"}), "office-" + selected.start + "-" + selected.end + ".csv");
  };
  copyCsv.onclick = async () => {
    try {
      if (!navigator.clipboard?.writeText) throw new Error();
      await navigator.clipboard.writeText(csvContent());
      feedback.textContent = "集計CSVをクリップボードにコピーしました。";
    } catch {
      feedback.textContent = "クリップボードにコピーできませんでした。集計CSVのダウンロードをご利用ください。";
    }
  };
  tools.append(download, copyCsv, print, feedback);
  const summary = el("p", detail ? selection + " ・ " + detail : selection, "period-subject");
  const guide = el("details", null, "period-guide", el("summary", "集計の範囲と差の読み方"),
    el("p", "差は対象から比較を引いた値です。割合の差はポイントで示します。訪問は現在の台帳の状態、返信は期間内の後続投稿、スタンプは公開時点の記録で集計します。", "hc-quiet"),
    el("p", "お気に入りは個人ごとではなく事業所で共有され、登録した集計が先頭に並びます。登録した職員の名前は登録済みのお気に入りの横に表示します。印刷とCSVには集計対象の個人名を含めません。", "hc-quiet"));
  output.replaceChildren(el("h3", "業務月報　" + dates(selected), "period-heading", {role: "status"}), summary,
    el("p", "比較　" + dates(previous) + " ／ MCS集計　" + postTime(data.snapshot.generated_at), "hc-quiet"), tools, guide);
  if (filter) tables.append(el("p", "絞り込みに対応する集計のみ表示しています。CSVに対象者名は含みません。"));
  for (const [label, report] of [["対象",selected],["比較",previous],["現在",current]]) {
    if (report.missing.length) tables.append(el("p", label + "の集計不可　" + report.missing.join("、"), "hc-quiet"));
  }
  for (const report of [selected, current]) {
    const live = report === current;
    const unread = (source, title) => new Set(source.unavailable?.[title] || []);
    const group = {box: el("div", null, "period-group"), cards: []};
    groups.push(group);
    if (live && Object.keys(report.sections).length) tables.append(el("h3", "現在の状況と今後の予定　" + current.start));
    tables.append(group.box);
    for (const [title, rows] of Object.entries(report.sections)) {
      const columns = live ? ["現在"] : ["対象", "比較", "差"];
      const {table, body} = rowTable(["項目", ...columns],
        {label: title + (live ? "・現在の値" : "・期間比較"), className: "period-table"});
      const before = new Map(previous.sections[title] || []);
      const unreadHere = unread(report, title), unreadBefore = unread(previous, title);
      for (const [label, n, unit = "件"] of rows) {
        const p = live ? null : before.get(label);
        const delta = Number.isFinite(n) && Number.isFinite(p) ? Number((n - p).toFixed(unit === "USD" ? 6 : 3)) : null;
        // null is a figure with nothing to measure; a row named unread, or one the comparison lacks, could not be read.
        // The CSV says the same words; a number stays a plain number there.
        const shown = (num, missing) => Number.isFinite(num) ? String(num) : missing ? "取得できない" : "対象なし";
        const target = shown(n, unreadHere.has(label));
        const compared = live ? "" : shown(p, unreadBefore.has(label) || !before.has(label));
        csv.push([dates(report), live ? "" : dates(previous), title, label, unit,
          Number.isFinite(n) ? n : target, live ? "" : Number.isFinite(p) ? p : compared, live ? "" : delta ?? "計算できない"]);
        const tr = el("tr", null, "", {role: "row"});
        tr.append(el("th", label + "（" + unit + "）", null, {scope: "row", role: "rowheader"}));
        const values = live ? [target] : [target, compared,
          delta == null ? "計算できない" : delta > 0 ? "+" + delta : delta < 0 ? "−" + String(-delta) : "±0"];
        if (values.some(num => num.length > 6)) table.classList.add("period-large");
        values.forEach((value, i) => tr.append(el("td", value, "", {role: "cell", "data-label": columns[i]})));
        body.append(tr);
      }
      const star = el("button", "", "text-button", {type: "button", "aria-label": title + "を事業所のお気に入りに登録"});
      const actorNote = el("span", "", "hc-quiet");
      const actors = favoriteActors;
      const mark = () => {
        const isSaved = saved.has(title);
        star.textContent = isSaved ? "★ 登録済み" : "☆ お気に入り";
        star.setAttribute("aria-pressed", String(isSaved));
        const who = actors[title];
        star.title = isSaved ? "事業所のお気に入り" + (who ? `（登録: ${who}）` : "") : "事業所のお気に入りに登録";
        star.setAttribute("aria-label", title + (isSaved ?
          "を事業所のお気に入りから外す" + (who ? `（登録: ${who}）` : "") : "を事業所のお気に入りに登録"));
        actorNote.textContent = isSaved && who ? `登録: ${who}` : "";
        actorNote.hidden = !(isSaved && who);
      };
      star.onclick = async () => {
        if (!hc.actor) {feedback.textContent = HC_ERRORS.actor_required; focusOperator(); return;}
        star.disabled = true;
        try {
          await hcPost("statistics.favorite", {section: title, favorite: !saved.has(title)}, {quiet: true});
          if (saved.has(title)) {
            saved.delete(title);
            delete actors[title];
          } else {
            saved.add(title);
            const me = (hc.staff || []).find(person => person.staff_id === hc.actor);
            actors[title] = me?.name || "";
          }
          mark(); pin();
          feedback.textContent = title + (saved.has(title) ? "を事業所のお気に入りに登録しました。" : "をお気に入りから外しました。");
        } catch (error) {feedback.textContent = error.message; fail(error);}
        finally {
          star.disabled = false;
          if (star.isConnected && [document.body, star].includes(document.activeElement)) star.focus();
        }
      };
      mark();
      const box = card(title, [table], {wide: true, actions: [star, actorNote]});
      group.cards.push([title, box]); group.box.append(box);
    }
  }
  pin();
  const staffRows = selected.tables?.staff_load || [];
  if (staffRows.length) {
    const staffNames = new Map((hc.staff || []).map(person => [person.staff_id, person.name]));
    const columns = ["訪問件数", "緊急対応", "記録確定", "タスク完了"];
    const {table, body} = rowTable(["職員", ...columns], {label: "期間内の職員別負荷", className: "period-table"});
    for (const row of staffRows) {
      const label = row.staff_id == null ? "担当未定"
        : (staffNames.get(row.staff_id) || `職員ID ${row.staff_id}`);
      const th = el("th", label, "", {scope: "row", role: "rowheader"});
      if (row.staff_id != null && staffNames.has(row.staff_id)) th.append(el("small", `職員ID ${row.staff_id}`));
      // A blank here has nothing to count: no visit-record or task ledger in use, or tasks under a facility filter.
      const fmt = v => Number.isFinite(v) ? String(v) : "対象なし";
      const tr = el("tr", null, "", {role: "row"}, th);
      const values = [row.visits, row.emergency, row.records_confirmed, row.tasks_done];
      values.forEach((value, i) => tr.append(el("td", fmt(value), "", {role: "cell", "data-label": columns[i]})));
      body.append(tr);
    }
    const staffBox = card("職員別の負荷（期間内）", [
      el("p", "同一の施設巡回は1件にまとめて数えています。印刷とCSVには含めません。", "hc-quiet"),
      table,
    ], {wide: true});
    staffBox.classList.add("no-print");
    tables.append(staffBox);
  }
  // Use the rendered order (including pinned sections) and keep links bound to the same cards after reordering.
  const sections = tables.querySelectorAll(".card");
  if (sections.length) output.append(statsLookup("月報の分類", sections));
  output.append(periodTrends(selected.series || {}, current.series || {}, {start: selected.start, end: selected.end}, selected.series_coverage || {}), tables,
    el("p", "「対象なし」は数える対象がない値（割合の分母が0件など）、「取得できない」は記録を読めなかった値です。差はどちらかが数値でないときは「計算できない」です。服薬拒否・飲み忘れ・副作用の発生、スタンプの初回送信時刻、削減時間は記録から確定できません。", "hc-quiet"));
}

// Calendar keys of every week/month/quarter bin touching [start, end]; the caller bounds the range to 366 days.
function trendBinKeys(start, end, unit) {
  const keys = [];
  if (unit === "週") {
    for (let day = statsMonday(start); day <= end && keys.length < 60; day = shiftDay(day, 7)) keys.push(day);
  } else if (unit === "月") {
    let cursor = start.slice(0,7);
    const last = end.slice(0,7);
    while (cursor <= last && keys.length < 15) {
      keys.push(cursor);
      const year = Number(cursor.slice(0,4)), month = Number(cursor.slice(5,7));
      cursor = (month === 12 ? String(year + 1) : year) + "-" + String(month === 12 ? 1 : month + 1).padStart(2, "0");
    }
  } else {
    let year = Number(start.slice(0,4)), quarter = Math.ceil(Number(start.slice(5,7))/3);
    const lastYear = Number(end.slice(0,4)), lastQuarter = Math.ceil(Number(end.slice(5,7))/3);
    while ((year < lastYear || (year === lastYear && quarter <= lastQuarter)) && keys.length < 8) {
      keys.push(year + " Q" + quarter);
      quarter += 1;
      if (quarter > 4) {quarter = 1; year += 1;}
    }
  }
  return keys;
}

function periodTrends(selectedSeries, currentSeries, period, seriesCoverage = {}) {
  // 週・月・四半期では、取得範囲を確かめられた系列に限って記録のない区分を補う。補った区分は観測した件数と
  // 見た目も文言も分け、取得範囲より後の区分は0件と扱わない。対象期間の系列は期間の内側、現在の状況の系列
  // （翌月の予定など）は記録のある範囲だけを補う。
  const entries = {};
  for (const [title, counts] of Object.entries(selectedSeries)) entries[title] = {counts, fill: [period.start, period.end], coveredThrough: seriesCoverage[title] || null};
  for (const [title, counts] of Object.entries(currentSeries)) {
    let key = entries[title] ? `${title}（現在）` : title;
    while (entries[key]) key += "（現在）";
    entries[key] = {counts, fill: null, coveredThrough: seriesCoverage[title] || null};
  }
  if (!Object.keys(entries).length) return el("p", "この条件では推移を表示できる項目がありません。", "hc-quiet");
  const box = el("details", null, "stats-trends"), controls = el("div", null, "hc-period-controls");
  const metric = el("select", null, null, {"aria-label": "推移の項目"}), unit = el("select", null, null, {"aria-label": "集計単位"});
  for (const title of Object.keys(entries)) metric.append(el("option", title));
  for (const label of ["日","週","月","四半期"]) unit.append(el("option", label));
  const spanDays = period?.start && period?.end ? (dayOf(period.end) - dayOf(period.start)) / 86400000 : 0;
  unit.value = spanDays > 120 ? "月" : spanDays > 31 ? "週" : "日";
  const list = el("div", null, "hc-period-trend", {tabIndex: 0, role: "region", "aria-label": "期間別の件数"});
  const monthDay = day => `${Number(day.slice(5, 7))}/${Number(day.slice(8, 10))}`;
  const draw = () => {
    const entry = entries[metric.value] || {counts: {}};
    const keyOf = day => unit.value === "週" ? statsMonday(day) :
      unit.value === "月" ? day.slice(0,7) : unit.value === "四半期" ? day.slice(0,4) + " Q" + Math.ceil(Number(day.slice(5,7))/3) : day;
    // The first and last calendar day of a bin.
    const spanOf = key => {
      if (unit.value === "週") return [key, shiftDay(key, 6)];
      if (unit.value === "月") return [key + "-01", new Date(Date.UTC(Number(key.slice(0,4)), Number(key.slice(5,7)), 0)).toISOString().slice(0,10)];
      if (unit.value === "四半期") {
        const year = Number(key.slice(0,4)), endMonth = Number(key.slice(6,7)) * 3;
        return [`${year}-${String(endMonth - 2).padStart(2, "0")}-01`, new Date(Date.UTC(year, endMonth, 0)).toISOString().slice(0,10)];
      }
      return [key, key];
    };
    const bins = new Map(), filled = new Set();
    const days = Object.keys(entry.counts).sort();
    for (const [day, count] of Object.entries(entry.counts)) {
      const key = keyOf(day);
      bins.set(key, (bins.get(key) || 0) + count);
    }
    // 日別は行数が増えすぎるため補わない。取得範囲の分からない系列は補わない。
    if (unit.value !== "日" && entry.coveredThrough) {
      const range = entry.fill || (days.length ? [days[0], days.at(-1)] : null);
      for (const key of range ? trendBinKeys(range[0], range[1], unit.value) : []) {
        if (!bins.has(key)) {bins.set(key, 0); filled.add(key);}
      }
    }
    list.replaceChildren();
    if (unit.value !== "日" && !entry.coveredThrough && bins.size) {
      list.append(el("p", "この項目は取得範囲を確認できないため、記録のある区分だけを示します。記録のない区分は表示しません。", "hc-quiet"));
    }
    if (!bins.size) list.append(el("p", "該当する記録がありません。"));
    const max = Math.max(1,...bins.values());
    for (const [day, count] of [...bins].sort()) {
      const [first, last] = spanOf(day);
      // A bin the period only partly covers names the days it holds, and only those days are checked against the range.
      let name = day, from = first, until = last;
      if (entry.fill && unit.value !== "日") {
        if (first < entry.fill[0]) from = entry.fill[0];
        if (last > entry.fill[1]) until = entry.fill[1];
        if (from !== first || until !== last) name += `（${monthDay(from)}〜${monthDay(until)}のみ）`;
      }
      const line = el("div"), label = el("span", name);
      if (unit.value === "日" && /訪問|翌月/.test(metric.value)) {
        const open = el("button", day, "text-button", {type: "button"});
        open.onclick = () => setScreen("visits", {date: day}); label.replaceChildren(open);
      }
      const beyond = entry.coveredThrough && until > entry.coveredThrough;
      if (filled.has(day)) {
        // No record in this bin: never drawn as a measured zero, and never zero at all past the verified range.
        const text = entry.coveredThrough && from > entry.coveredThrough ? "未取得（取得範囲より後の期間です）"
          : "記録なし（0件として扱っています）" + (beyond ? "・一部は未取得の可能性" : "");
        line.append(label, el("span", text, "hc-quiet"));
      } else {
        const countText = el("span", count + "件");
        if (beyond) countText.append(el("span", "（未取得の可能性）", "hc-quiet"));
        line.append(label, el("meter", null, null, {min: 0, max, value: count, "aria-label": name + "の" + metric.value, "aria-valuetext": count + "件"}), countText);
      }
      list.append(line);
    }
  };
  metric.onchange = unit.onchange = draw;
  controls.append(reviewField("推移の項目", metric), reviewField("集計単位", unit));
  draw();
  box.append(el("summary", "期間の推移・訪問一覧"), controls,
    el("p", "週・月・四半期では、取得範囲を確認できた項目に限り、記録のない区分を「記録なし（0件として扱っています）」と示します。期間の一部だけを含む区分には、含む日付を添えます。長い期間は月や四半期に切り替えると複数月の傾向を追えます。", "hc-quiet"), list);
  return box;
}
officeScreens.register("stats", {label: "統計", order: 60, show: options => showStats(options), available: () => Boolean(hc.officeWide), fallback: "outputs"});
