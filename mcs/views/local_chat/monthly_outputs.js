"use strict";
// The month is the common boundary for actual visits, schedules and delivery evidence.
const OUTPUT_RECIPIENTS = {patient: "患者・家族", facility: "施設", organization: "関係する事業所"};
const HAND_METHODS = {hand: "手渡し", mail: "郵送", fax: "FAX", phone: "電話", board: "掲示"};
const MONTH_FLAGS = {still_planned: "日付を過ぎても予定のまま", unassigned: "担当なし", same_day_overlap: "同じ日に同じ種類の訪問が複数"};
const monthLabel = month => `${Number(month.slice(0, 4))}年${Number(month.slice(5))}月`;

function csvCell(value) {
  let text = String(value ?? "");
  if (/^[=+\-@\t\r]/.test(text)) text = "'" + text;
  return '"' + text.replaceAll('"', '""') + '"';
}

function buildCsv(rows) {
  return "\uFEFF" + rows.map(row => row.map(csvCell).join(",")).join("\r\n");
}

const contactRecordLabel = visit => visit.contact_recorded ? "連絡の記録あり" : visit.contact_required === false ? "連絡不要" : "連絡の記録なし";
function monthlyReviewCsvRows(review, contacts = false) {
  const flags = new Map();
  for (const item of review.anomalies || []) {
    if (!flags.has(item.visit_id)) flags.set(item.visit_id, []);
    flags.get(item.visit_id).push(MONTH_FLAGS[item.code] || item.code);
  }
  const rows = [["対象月", "患者ID", "患者名", "訪問日", "開始時刻", "状態", "種類", "担当職員", "確認項目", ...(contacts ? ["訪問前の連絡"] : [])]];
  for (const patient of review.patients || []) {
    for (const visit of patient.visits || []) {
      const who = visit.staff_id ? `${visit.staff}（職員ID ${visit.staff_id}）` : "担当未定";
      rows.push([
        review.month,
        patient.patient_id,
        patient.name,
        visit.date,
        visit.actual_start_time || visit.start_time || "時刻未定",
        VISIT_STATUS[visit.status] || visit.status,
        visit.kind,
        who,
        (flags.get(visit.visit_id) || []).join("／"),
        ...(contacts ? [contactRecordLabel(visit)] : []),
      ]);
    }
  }
  return rows;
}

function outputPeriod(month, change) {
  const step = delta => monthDates(month + "-01", delta).start.slice(0, 7);
  const pick = el("input", null, "", {type: "month", value: month, required: true, min: "0001-01", max: "9999-11",
    pattern: "[0-9]{4}-(0[1-9]|1[0-2])", placeholder: "年-月", "aria-label": "対象月"});
  const move = (name, delta) => el("button", name, "button", {type: "button", onclick: () => change(step(delta)),
    disabled: delta === 1 ? month === "9999-11" : month === "0001-01"});
  const now = el("button", "今月", "button", {type: "button", disabled: month === siteToday().slice(0, 7),
    onclick: () => change(siteToday().slice(0, 7))});
  pick.onchange = () => {
    const next = pick.value;
    pick.value = month;
    if (next !== month && /^[0-9]{4}-(0[1-9]|1[0-2])$/.test(next) && next >= "0001-01" && next <= "9999-11") change(next);
  };
  return el("div", null, "output-period", move("前月", -1), pick, move("翌月", 1), now);
}

function showOutputs({month = hc.outputMonth || siteToday().slice(0, 7), section = hc.outputSection || "", recipient, reportTarget, monthReturn} = {}) {
  const current = hcScreen(); closeDetail(); markPatient(null);
  shell.heading("出力・実績", "月の訪問を確認し、相手別の予定表と渡した記録を管理する");
  hc.outputMonth = month;
  const page = el("div", null, "monthly-office"), scoped = hc.scope !== "all";
  const move = next => leaveEditors(page, () => showOutputs({month: next, section: hc.outputSection})).catch(fail);
  page.append(outputPeriod(month, move));
  const panels = new Map();
  const schedule = target => showOutputs({month, section: "schedule", recipient: target});
  if (hc.officeWide && !scoped) panels.set("review", ["月の実績", reload => {
    hc.outputSection = "review";
    const place = monthReturn;
    monthReturn = null;
    return monthReview(month, reload, place);
  }]);
  panels.set("schedule", ["予定表と記録", () => {
    const initial = recipient;
    recipient = null;
    hc.outputSection = "schedule"; return recipientPicker(month, initial, schedule);
  }]);
  if (!scoped) panels.set("changed", ["変更一覧", reload => {
    hc.outputSection = "changed"; return changedSchedules(month, schedule, reload);
  }]);
  for (const module of hc.meta.modules || []) {
    const reports = hc.modules[module.name]?.reportOutputs;
    if (reports) panels.set("reports", ["報告", () => {
      hc.outputSection = "reports";
      const target = reportTarget;
      reportTarget = null;
      return reports(month, target);
    }]);
  }
  hcMain(officePage("outputs", page));
  if (!hc.officeWide) {
    page.append(el("p", "部屋を指定して起動しています。月の実績と統計は、全患者を対象に起動したときに確認できます。", "hc-quiet"));
  }
  if (scoped) {
    const other = hc.officeWide ? "月の実績・施設・事業所・変更一覧" : "施設・事業所・変更一覧";
    page.append(el("div", null, "monthly-scope", el("p", `${scopeLabel()}の患者向け予定表です。${other}は全体で確認できます。`, "hc-quiet"),
      el("button", "全体に切り替える", "text-button", {type: "button", onclick: async () => {
        if (await applyScope("all") && current()) return setScreen("office", {section: "outputs"});
      }})));
  }
  recordTasks(page, "出力と実績", "monthly", panels, section, key => showOutputs({month, section: key}));
}

// The counters never truncate the result. More rows are inserted next to the button, in keyboard order.
function outputList(items, draw, empty, unit = "件", through = -1) {
  const list = el("div", null, "output-list");
  if (!items.length) {list.append(el("p", empty, "hc-quiet")); return list;}
  const more = el("button", null, "text-button output-more", {type: "button"});
  let position = 0;
  const append = () => {
    // A return from an editor restores pages that had already been expanded.
    const end = position === 0 && through >= 0 ? (1 + Math.floor(through / 20)) * 20 : position + 20;
    const rows = items.slice(position, end).map(draw);
    const advanced = position !== 0;
    position += rows.length;
    more.before(...rows);
    more.hidden = position >= items.length;
    more.textContent = `続きを表示（残り${items.length - position}${unit}）`;
    if (advanced) (rows[0].querySelector("button,summary") || rows[0]).focus();
  };
  list.append(more);
  more.onclick = append; append();
  return list;
}

// ``wanted`` is the filter's own test. Its visits come first and the rest of the month stays below them for comparison.
function monthlyPatient(row, flags, {wanted = null, back = () => null} = {}) {
  const tagged = row.visits.filter(visit => flags.has(visit.visit_id));
  const summary = el("summary", null, "month-person-head",
    el("span", null, "", el("b", row.name), el("small", `患者ID ${row.patient_id}`)),
    el("span", `${VISIT_STATUS.done} ${row.done}　${VISIT_STATUS.planned} ${row.planned}　${VISIT_STATUS.cancelled} ${row.cancelled}`, "hc-quiet"));
  if (tagged.length) summary.append(chip(`要確認の訪問 ${tagged.length}件`, "warn"));
  const details = el("details", null, "month-person", summary);
  details.patientId = row.patient_id;
  const days = new Map();
  for (const visit of row.visits) days.set(visit.date, (days.get(visit.date) || 0) + 1);
  const visitLine = visit => {
    const badge = [VISIT_STATUS[visit.status] || visit.status, visit.status === "cancelled" ? "muted" : visit.status];
    const who = visit.staff_id ? `${visit.staff}（職員ID ${visit.staff_id}）` : "担当未定";
    const actual = visitActualText(visit);
    const time = actual && visit.start_time ? `${actual}（予定 ${visit.start_time}）` : actual || visit.start_time || "時刻未定";
    const number = days.get(visit.date) > 1 ? `訪問番号 ${visit.visit_id}` : "";
    const reasons = (flags.get(visit.visit_id) || []).map(flag => MONTH_FLAGS[flag] || "内容を確認してください。");
    const link = el("button", "この訪問を開く", "text-button", {type: "button", "aria-label": ["この訪問を開く",
      ledgerIdentity(row.name, row.patient_id), `${longDay(visit.date)} ${time}`, badge[0], who, number, ...reasons].filter(Boolean).join("　")});
    link.onclick = () => openDayVisit(link, {patient: row.patient_id, visit: visit.visit_id, date: visit.date,
      label: "月の実績で選んだ訪問", checkReturn: back(row, visit)});
    const line = el("div", null, "month-visit",
      el("div", null, "hc-inline", el("b", `${dayLabel(visit.date)} ${time}`), chip(...badge)),
      el("p", [visit.kind, who, number, visit.contact_recorded == null ? "" : contactRecordLabel(visit)].filter(Boolean).join(" ・ "), "hc-quiet"));
    line.append(...reasons.map(reason => el("p", reason, "hc-caution")), link);
    Object.assign(line, {visitId: visit.visit_id, link});
    return line;
  };
  details.fill = () => {
    if (details.querySelector(".month-visit")) return;
    const first = wanted ? row.visits.filter(wanted) : row.visits, rest = row.visits.filter(visit => !first.includes(visit));
    details.append(...first.map(visitLine), ...(rest.length ? [el("div", null, "month-visit", el("h4", "この月のほかの訪問"))] : []), ...rest.map(visitLine));
  };
  details.ontoggle = () => {if (details.open) details.fill();};
  return details;
}

// Back from one visit: the same filters and rows, then the visit itself. When the correction took it out of the
// filter, say so above the next one to check instead of widening the filter.
function restoreMonthPlace(list, patients, place, wanted) {
  const people = [...list.querySelectorAll(".month-person")];
  const show = person => {person.open = true; person.fill(); return person;};
  for (const person of people) if (place.opened.includes(person.patientId)) show(person);
  if (!awaitingChartReturn(place)) return;
  const own = people.find(person => person.patientId === place.patient);
  const visit = patients.find(row => row.patient_id === place.patient)?.visits.find(row => row.visit_id === place.visit);
  if (own && visit && (place.comparison || !wanted || wanted(visit))) {
    const line = [...show(own).querySelectorAll(".month-visit")].find(row => row.visitId === place.visit);
    return focusReadingStart(line.link, line);
  }
  const next = own || people[Math.min(place.index, people.length - 1)];
  const note = el("p", `先ほどの${place.name}の訪問（${longDay(place.date)}）は、${visit ? "今の条件に当たらなくなりました" : "この月の一覧にありません"}。`,
    "state-note", {tabIndex: -1});
  if (next) next.before(note); else list.prepend(note);
  focusReadingStart(note);
}

function monthlyChecks(report, place = null) {
  const flags = new Map();
  for (const item of report.anomalies) {
    if (!flags.has(item.visit_id)) flags.set(item.visit_id, []);
    flags.get(item.visit_id).push(item.code);
  }
  const filter = pickList([["", "すべての患者"], ["any", "確認項目がある患者"], ...Object.entries(MONTH_FLAGS)]);
  filter.setAttribute("aria-label", "確認項目で絞り込み");
  const search = el("input", null, "", {type: "search", "aria-label": "月の実績の患者名・患者ID", placeholder: "患者名・患者ID"});
  const list = el("div"), count = el("p", "", "hc-quiet", {role: "status"});
  const needsCheck = patient => patient.visits.some(v => flags.has(v.visit_id));
  const patients = [...report.patients].sort((a, b) => Number(needsCheck(b)) - Number(needsCheck(a)));
  let appliedSearch = "";
  const change = () => {
    const key = directoryKey(appliedSearch);
    const wanted = !filter.value ? null : filter.value === "any" ? visit => flags.has(visit.visit_id) :
      visit => Boolean(flags.get(visit.visit_id)?.includes(filter.value));
    const matches = patients.filter(r => (!key || directoryKey(r.name).includes(key) || String(r.patient_id) === key) &&
      (!wanted || r.visits.some(wanted)));
    count.textContent = `${matches.length}人 / 全${patients.length}人　確認項目のある患者から表示` +
      (matches.length < patients.length ? `　CSVと月の確認は全${patients.length}人が対象` : "");
    // Kept in memory for this trip only. The search words never reach the URL or the stored settings.
    const back = (row, visit) => {
      const shown = [...list.querySelectorAll(".month-person")];
      const from = {current: careScopeGuard(), month: report.month, query: appliedSearch, filter: filter.value, patient: row.patient_id,
        name: row.name, visit: visit.visit_id, date: visit.date, index: matches.indexOf(row), shown: shown.length,
        comparison: Boolean(wanted && !wanted(visit)),
        opened: shown.filter(person => person.open).map(person => person.patientId)};
      return {current: from.current, label: "月の実績に戻る",
        open: () => setScreen("office", {section: "outputs", monthReturn: from})};
    };
    const opened = new Set([...list.querySelectorAll(".month-person")].filter(person => person.open).map(person => person.patientId));
    const openThrough = Math.max(-1, ...matches.map((row, index) => opened.has(row.patient_id) ? index : -1));
    const through = Math.max(openThrough, place ? Math.max(place.shown - 1, matches.findIndex(row => row.patient_id === place.patient)) : -1);
    const nextList = outputList(matches, row => monthlyPatient(row, flags, {wanted, back}), "条件に合う患者はいません。", "人", through);
    for (const person of nextList.querySelectorAll(".month-person")) {
      if (!opened.has(person.patientId)) continue;
      person.open = true;
      person.fill();
    }
    list.replaceChildren(nextList);
    return wanted;
  };
  filter.onchange = () => {place = null; change();};
  bindDebouncedSearch(search, () => appliedSearch, next => {
    appliedSearch = next;
    place = null;
    change();
  }, {delay: 0});
  if (place) {search.value = place.query; appliedSearch = place.query; filter.value = place.filter;}
  const wanted = change();
  const box = el("section", null, "month-people",
    el("h3", `患者ごとの実績　要確認の訪問 ${flags.size}件（確認項目 ${report.anomalies.length}件）`),
    el("div", null, "output-filters", search, filter), count, list);
  if (place) box.restore = () => restoreMonthPlace(list, patients, place, wanted);
  return box;
}

function monthReview(month, reload, place = null) {
  const box = el("div", null, "month-review", el("p", "月の実績を読み込んでいます…", "hc-quiet", {role: "status"}));
  const load = async () => {
    try {
      const {review} = await api("hc/monthly-review", {month});
      if (!box.isConnected) return;
      if (!review || review.month !== month || !review.revision || !review.hash) throw new Error();
      let restore = null;
      const sum = key => review.patients.reduce((n, row) => n + row[key], 0);
      const total = `実施 ${sum("done")}件・予定 ${sum("planned")}件・中止 ${sum("cancelled")}件`;
      const status = review.reviewed ? "訪問の記録を確認済み" : review.changed_since_review ? "確認後に訪問の記録が変わりました" : "未確認";
      const split = review.ledger_split;
      const heading = el("div", null, "output-heading", el("h2", `${monthLabel(month)}の実績`), chip(status, review.reviewed ? "done" : "warn"));
      if (review.patients.length) {
        const csvBtn = el("button", "月全体の実績CSV", "button", {type: "button"});
        const contacts = el("input", null, "", {type: "checkbox", checked: false});
        csvBtn.onclick = () => {
          const text = buildCsv(monthlyReviewCsvRows(review, contacts.checked));
          downloadBlob(new Blob([text], {type: "text/csv;charset=utf-8"}), `monthly-review-${month}.csv`);
        };
        heading.append(el("div", null, "hc-inline", el("label", null, "hc-field hc-check", contacts, el("span", "CSVに連絡の記録を含める")), csvBtn));
      }
      const tasks = review.tallies.tasks;
      const errands = tasks.done + tasks.planned + tasks.cancelled ?
        `実施 ${tasks.done}件・予定 ${tasks.planned}件・中止 ${tasks.cancelled}件` : "";
      const facts = el("p", total, "output-totals");
      box.replaceChildren(heading, facts);
      if (errands) box.append(el("p", `集金・契約などの用件　${errands}（訪問の件数には含みません）`, "hc-quiet"));
      if (review.last_review_at) box.append(el("p", `前回の確認　${postTime(review.last_review_at)}`, "hc-quiet"));
      if (!review.patients.length) {
        box.append(el("p", "この月に訪問の登録はありません。", "state-note"));
      } else {
        const detail = el("details", null, "output-breakdown", el("summary", "実施した訪問の内訳"));
        const rows = [["台帳の区分", `個人宅 ${split.home}件・施設 ${split.facility}件`],
          ...Object.entries(review.tallies.by_kind).map(([label, n]) => [label, observedCount(n)])];
        detail.append(kv(rows));
        for (const [date, n] of Object.entries(review.tallies.by_week)) detail.append(el("p", `${dayLabel(date)}からの週　${n}件`, "hc-quiet"));
        const checks = monthlyChecks(review, place);
        box.append(detail, checks);
        restore = checks.restore;
      }
      const action = recordActions("月の実績の確認", reload);
      const mark = el("button", "月全体の内容を確認", "button", {type: "button"});
      mark.onclick = () => action.submit({op: "monthly-review.mark", body: {month, hash: review.hash, expected_preview: review.revision},
        review: {title: "この月の確認を記録しますか", fields: [["対象月", monthLabel(month)], ["対象", `事業所全体・${review.patients.length}人`],
          ["訪問", total], ...(errands ? [["集金・契約などの用件", errands]] : []), ["確認項目", observedCount(review.anomalies.length)]],
        description: "絞り込みにかかわらず、この月の訪問全体に確認記録が残ります。予定や請求の内容は変わりません。", accept: "確認を記録"},
        saved: `${monthLabel(month)}の実績を確認した記録を残しました。`});
      action.controls.append(mark);
      if (!review.reviewed) box.append(action.box);
      place = null;
      restore?.();
    } catch (error) {if (box.isConnected) box.replaceChildren(readProblem("月の実績を読み込めませんでした。", error, load));}
  };
  load();
  return box;
}
officeScreens.register("outputs", {label: "出力・実績", order: 50, show: ({reportTarget, monthReturn} = {}) =>
  showOutputs(monthReturn?.current() ? {month: monthReturn.month, section: "review", monthReturn} : reportTarget?.current() ? {month: reportTarget.month, section: "reports", reportTarget} : {})});
