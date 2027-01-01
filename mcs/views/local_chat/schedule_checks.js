"use strict";
// Period, evidence and review state always travel together.
const CHECK_RULES = {
  staff_time_overlap: "職員の訪問時間が重なる", patient_same_day: "同じ日の同じ種類の訪問が複数",
  during_absence: "患者の不在期間と重なる", staff_event_overlap: "訪問・巡回が職員の別の予定と重なる",
  staff_meeting_overlap: "職員の会議と重なる",
  availability_outside_working_day: "勤務曜日以外の訪問", availability_outside_working_hours: "勤務時間外の開始",
  availability_over_daily_target: "1日の目安を超える予定", unassigned: "担当が未定",
  availability_outside_preferred_day: "希望曜日以外の訪問", availability_before_preferred_hours: "希望時間より早い訪問",
  availability_after_preferred_hours: "希望時間より遅い訪問",
  no_visits_in_period: "期間内に訪問予定なし", no_start_time: "開始時刻が未定",
  workflow_overdue: "工程の期限を過ぎている", workflow_soon: "工程の期限が近い", workflow_missing: "月ごとの工程の記録が見つからない",
  visit_contact: "訪問前の連絡の確定が記録されていない",
  duty_gap: "当番の決まっていない日がある", duty_consecutive: "同じ職員の当番が続きすぎる",
  duty_overlaps_leave: "当番が休みと重なる",
  shift_off_visit: "休みの割当の日の訪問", shift_no_cover: "必要な資格の出勤者がいない日の訪問"
};

// An occupation module's finding kinds are labelled by its declaration (meta.check_rules) and explained by its own script.
function checkRuleLabel(rule) {return CHECK_RULES[rule] || hc.meta?.check_rules?.[rule];}
function checkLabel(item) {return checkRuleLabel(item.rule) || item.detail.label || "訪問予定の確認";}
// The filter's choices: each kind present with its count, named like the findings themselves.
function checkRuleChoices(items) {
  const totals = new Map();
  for (const item of items) totals.set(item.rule, (totals.get(item.rule) || 0) + 1);
  return [...totals].map(([key, n]) => [key, `${checkRuleLabel(key) || "その他"}（${n}）`]);
}
function moduleCheckExplanation(item, data) {
  for (const module of hc.enabledModules()) {
    const text = module.checkExplanation?.(item, data);
    if (text) return text;
  }
  return "";
}
// A limit a module only declares (visit_limits) is explained from its own unit and label.
function countExplanation(d) {
  const unit = {days: "日", visits: "回"}[d.unit];
  if (!unit) return "";
  const span = d.period === "month" ? monthLabel(d.from.slice(0, 7)) : `${dayLabel(d.from)}からの週`;
  return `${span}に期間内で${d.label} ${d.count}${unit} ・ 目安 ${d.limit}${unit}`;
}
function commitmentTimes(item) {
  const d = item.detail, meeting = item.rule === "staff_meeting_overlap";
  if (!d.times) return `職員の不在・業務予定が${d.events.length}件あります。`;
  const times = d.times.map(([start, end], index) => {
    const day = d.dates?.[index] ? dayLabel(d.dates[index]) + " " : "";
    if (!start || !end) return day + (meeting ? "時刻未定" : "終日");
    const [before, after] = d.travel?.[index] || [0, 0];
    const travel = [before && `前${before}分`, after && `後${after}分`].filter(Boolean);
    return `${day}${start}〜${end}${travel.length ? "（移動 " + travel.join("・") + "）" : ""}`;
  });
  return `${meeting ? "会議" : "職員の予定"} ${times.join("、")}`;
}
// A finding about someone who goes along names them: the visits below carry only their own staff member.
function checkCompanion({detail, visits}, data) {
  const id = detail.staff_id;
  return id && visits.some(key => data.visits[key].staff_id !== id) ? staffLabel(id) : "";
}
function checkExplanation(item, data) {
  const d = item.detail;
  switch (item.rule) {
    case "staff_time_overlap": {
      const who = checkCompanion(item, data);
      return who ? `${who}の訪問時間が、同行を含めて重なっています。` : "同じ担当者の訪問時間が重なっています。";
    }
    case "staff_meeting_overlap":
    case "staff_event_overlap": {
      const who = checkCompanion(item, data);
      return (who ? `同行 ${who}　` : "") + commitmentTimes(item);
    }
    case "during_absence": return `不在の理由　${absentLabel(d.kind)}`;
    case "availability_over_daily_target": return `この日の予定 ${d.count}件 ・ 目安 ${d.target}件（巡回はまとめて1件）`;
    case "workflow_overdue":
    case "workflow_soon":
    case "workflow_missing":
    case "visit_contact": return d.text;
    case "no_start_time": return "訪問時間の重なりを判定できません。";
    case "duty_gap": return `${d.label || d.kind}の当番が決まっていません。`;
    case "duty_consecutive": return `${d.days}日続いています（事業所の上限 ${d.limit}日）。`;
    case "duty_overlaps_leave": return "この日は休みの予定が入っています。";
    case "shift_off_visit": return "この日は勤務の表で休みの割当です。";
    case "shift_no_cover": return `この資格の出勤者がいません: ${(d.codes || []).join("、")}`;
    default: return moduleCheckExplanation(item, data) || countExplanation(item.detail);
  }
}

function checkVisits(rows, details = false) {
  const list = el("ul", null, "check-visits", {"aria-label": "対象の訪問"});
  for (const row of rows) {
    const name = patientRef({patient_id: row.patient_id, name: row.patient_name})[1];
    const date = el("span", null, "check-time", el("span", dayLabel(row.visit_date)), el("b", row.start_time || "時刻未定"));
    const assignment = [kindLabel(row.kind), staffLabel(row.staff_id), VISIT_STATUS[row.status]].join(" ・ ");
    list.append(el("li", null, "", date, el("span", null, "check-person", el("b", name), el("small", assignment))));
  }
  if (details && rows.length > 4) return el("details", null, "check-more", el("summary", `対象の訪問 ${rows.length}件を確認`), list);
  return list;
}

// Review versions exclude creation time. Keep the visible visit identities too, including for partial and untimed rows.
function checkPlace(item, data) {
  return JSON.stringify([item.rule, item.review_version, item.hidden, item.visits.map(id => {
    const row = data.visits[id];
    return [id, row.patient_id, row.created_at, row.version, row.visit_date];
  })]);
}
function checkFinding(item, data, reload, saved, filters) {
  const visits = item.visits.map(id => data.visits[id]);
  const title = checkLabel(item), description = checkExplanation(item, data);
  const box = el("article", null, "check-item");
  const patient = item.detail.patient_name ? {patient_id: item.detail.patient_id, name: item.detail.patient_name} : null;
  const subject = patient ? patientRef(patient) : null;
  const fields = subject ? [subject] : [];
  fields.push(["確認する項目", title], ["期間", `${dayLabel(data.start)} 〜 ${dayLabel(data.end)}`]);
  box.append(el("h3", title));
  if (subject) box.append(el("strong", subject[1], "check-subject"));
  if (description && item.detail.stop_window) {
    const [begin, finish] = item.detail.stop_window;
    const end = finish <= 1440 ? "〜" + dutyTime(finish) :
      finish <= 2880 ? "〜翌日 " + dutyTime(finish - 1440) : `から計${finish - begin}分`;
    box.append(el("p", null, "hc-quiet check-time", el("span", `訪問 ${dutyTime(begin)}${end}`), el("span", description)));
  } else if (description) box.append(el("p", description, "hc-quiet"));
  if (visits.length) box.append(checkVisits(visits, true));
  if (item.hidden) box.append(el("p", `選択範囲外の訪問がほかに${item.hidden}件あります。患者の範囲を「全体」にすると、一緒に確認できます。`, "state-note"));
  const decision = item.decision;
  if (decision) {
    const by = `${staffLabel(decision.actor)} ・ ${fmt(decision.created_at, {year: "numeric", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit"})}`;
    const note = decision.note || "メモなし";
    box.append(el("p", `確認済み　${by}　${note}`, "check-note"));
    fields.push(["確認した職員", by], ["確認メモ", note]);
  }
  const task = recordActions(`${title}の操作`, reload);
  task.controls.classList.add("decision-actions");
  if (item.review_version && !item.hidden) {
    const action = el("button", decision ? "確認を取り消す" : "内容を確認", "button", {type: "button"});
    action.onclick = () => {
      const controls = visits.length ? [checkVisits(visits)] : [];
      const note = el("textarea", null, "", {rows: 2, maxLength: 200, autocomplete: "off"});
      if (!decision) controls.push(reviewField("確認メモ（任意・200文字まで）", note));
      const body = {rule: item.rule, target_key: item.target_key, fingerprint: item.fingerprint,
        review_version: item.review_version, start: data.start, end: data.end};
      const op = decision ? "check.restore" : "check.dismiss";
      const workflow = item.rule.startsWith("workflow_");
      const unchanged = workflow ? "工程の記録は変わりません。" : "訪問予定は変わりません。";
      task.submit({op, body: () => scopeParams({...body, note: note.value.trim()}), review: {
        title: decision ? "確認待ちに戻しますか" : workflow ? "この工程を確認済みにしますか" : "予定をこのままにしますか", fields, controls,
        description: [description, decision ? "確認済みの印とメモを外します。" + unchanged :
          unchanged + (workflow ? "工程の状態か期限" : "対象の予定") + "が変わると、再び確認待ちに表示されます。"].filter(Boolean).join(" "),
        accept: decision ? "確認待ちに戻す" : "確認済みにする"},
        onResult: () => saved(item, box)});
    };
    task.controls.append(action);
  }
  if (patient) task.controls.append(el("button", "患者情報を開く", "text-button", {type: "button", onclick: () => openPatient(patient.patient_id)}));
  const days = [...new Set(visits.map(row => row.visit_date))];
  if (days.every(Boolean) && (days.length === 1 || (item.rule === "staff_time_overlap" && days.length === 2))) {
    const current = careScopeGuard();
    const openDay = (date, checkTarget) => {
      if (!current()) return;
      const checkReturn = {current, filters: {...filters}, place: checkPlace(item, data), label: "予定チェックに戻る",
        open: () => setScreen("office", {section: "checks", checkReturn})};
      return setScreen("visits", {date, checkTarget, checkReturn});
    };
    for (const day of days) {
      const label = days.length === 1 ? "この日の訪問を見る" : dayLabel(day) + "の訪問を見る";
      const rows = visits.filter(row => row.visit_date === day);
      const planned = rows.find(row => row.status === "planned");
      const next = planned && Number.isFinite(planned.created_at) && Number.isSafeInteger(planned.version) ? dayVisitRef(planned) : null;
      const checkTarget = {source: "checks", date: day, current, next, allStaff: rows.some(row => row.staff_id !== rows[0].staff_id)};
      task.controls.append(el("button", label, "text-button", {type: "button",
        onclick: () => openDay(day, checkTarget)}));
    }
  }
  if (task.controls.childElementCount) box.append(task.box);
  return box;
}

function checkResults(target, data, filters, reload, receipt, nextIndex, place) {
  const untimed = data.undecidable.visits.map(id => ({rule: "no_start_time", visits: [id], detail: {}}));
  const groups = {findings: data.findings, undecidable: untimed, dismissed: data.dismissed};
  const nav = el("div", null, "check-nav");
  const labels = {findings: "確認待ち", undecidable: "時刻未定", dismissed: "確認済み"};
  const buttons = [];
  const toolbar = el("div", null, "check-filter");
  const search = el("input", null, "", {type: "search", value: filters.query, "aria-label": "患者・職員を探す",
    placeholder: "患者名・患者ID・職員名", autocomplete: "off"});
  const count = el("p", null, "hc-quiet check-count", {role: "status"});
  const message = el("p", receipt, "decision-receipt", {role: "status", tabIndex: -1});
  const list = el("div", null, "check-list", {id: "check-list"});
  const more = el("button", "続きを表示", "button", {type: "button"});
  let rule, matches;
  const present = (from, focus = false) => {
    const end = Math.min(filters.limit, matches.length);
    let first;
    for (const item of matches.slice(from, end)) {
      const node = checkFinding(item, data, reload, (row, box) => {
        const index = [...list.children].indexOf(box);
        return reload(row.decision ? "確認待ちに戻しました。" : "確認済みにしました。", index);
      }, filters);
      list.append(node);
      first ||= node;
    }
    if (focus && first) {first.tabIndex = -1; first.focus();}
    more.hidden = end >= matches.length;
    more.textContent = `さらに${Math.min(30, matches.length - end)}件を表示`;
    const reason = filters.tab === "undecidable" ? "　時刻が決まるまで時間の重なりは判定できません。" : "";
    const total = groups[filters.tab].length;
    count.textContent = !total ? `${labels[filters.tab]}の項目はありません。` : matches.length ?
      `${labels[filters.tab]} ${total}件中 ${end}件を表示${reason}` : "条件に合う項目はありません。";
  };
  const filter = () => {
    filters.query = search.value; filters.rule = rule.value;
    const keyword = directoryKey(filters.query);
    matches = groups[filters.tab].filter(item => {
      if (filters.rule && item.rule !== filters.rule) return false;
      if (!keyword) return true;
      const lines = item.visits.map(id => {
        const row = data.visits[id];
        return `${row.patient_name} ${row.patient_id} ${staffLabel(row.staff_id)}`;
      });
      if (item.detail.patient_name) lines.push(`${item.detail.patient_name} ${item.detail.patient_id}`);
      return lines.some(text => directoryKey(text).includes(keyword));
    });
    list.replaceChildren(); present(0);
  };
  const paint = () => {
    buttons.forEach(([key, button]) => button.setAttribute("aria-pressed", String(filters.tab === key)));
    const choices = checkRuleChoices(groups[filters.tab]);
    if (!choices.some(([key]) => key === filters.rule)) filters.rule = "";
    rule = pickList([["", "すべての項目"], ...choices]);
    rule.setAttribute("aria-label", "確認する項目");
    rule.value = filters.rule;
    rule.onchange = search.oninput = () => {filters.limit = 30; filter();};
    rule.hidden = choices.length < 2;
    toolbar.replaceChildren(search, rule);
    toolbar.hidden = !groups[filters.tab].length;
    filter();
  };
  for (const [key, title] of Object.entries(labels)) {
    const button = el("button", null, "button", {type: "button", "aria-controls": list.id},
      el("span", title), el("b", String(groups[key].length)));
    button.onclick = () => {filters.tab = key; filters.rule = ""; filters.limit = 30; message.textContent = ""; paint();};
    buttons.push([key, button]); nav.append(button);
  }
  more.onclick = () => {const from = filters.limit; filters.limit += 30; present(from, true);};
  const foot = el("details", null, "check-help", el("summary", "判定の範囲と目安"),
    el("p", `訪問の重なりは予定の所要時間で見ます。未入力なら1件${data.overlap_minutes}分が目安です。${visitDefault().facility ? "施設は固定の時間と人数分で計算します。" : "同じ巡回では全員分の時間を合計します。"}時刻未定の予定も担当や曜日を確認できます。`),
    el("p", "「期間内に訪問予定なし」は、利用中で予定状態の訪問も、期間に重なる繰り返し予定もない患者です。実施と中止だけの患者も含みます。"));
  for (const module of hc.enabledModuleDeclarations()) {
    const help = hc.modules[module.name]?.checkHelp?.(module);
    if (help) foot.append(el("p", help));
  }
  target.replaceChildren(nav, toolbar, count, message, list, more, foot);
  paint();
  if (place) {
    const found = matches.filter(item => checkPlace(item, data) === place);
    if (found.length !== 1) {
      message.textContent = "元の項目を現在の一覧で確認できません。予定や絞り込みを確認してください。";
      return message.focus();
    }
    nextIndex = matches.indexOf(found[0]);
    if (nextIndex >= filters.limit) {
      const from = filters.limit;
      filters.limit = (Math.floor(nextIndex / 30) + 1) * 30;
      present(from);
    }
  }
  if (receipt || place) {
    const next = list.children[Math.max(0, Math.min(nextIndex, list.childElementCount - 1))];
    if (next) {next.tabIndex = -1; next.focus();} else message.focus();
  }
}

async function showScheduleChecks(checkReturn) {
  const current = hcScreen(); closeDetail(); markPatient(null);
  shell.heading("予定チェック", "重なりや担当の未定を、訪問前に確認する");
  const returning = checkReturn?.current() ? checkReturn : null;
  const filters = {tab: "findings", rule: "", query: "", limit: 30, ...returning?.filters};
  const heading = el("h2", null, "check-range");
  const content = el("section", null, "check-content", {"aria-label": "期間の確認結果"});
  const reads = panelReads(current.signal);
  let maxDays = 93, range = hc.checkPeriod || monthDates(siteToday(), 1);
  const start = reviewDate("開始日", range.start), end = reviewDate("終了日", range.end);
  const apply = el("button", "指定期間を表示", "button button-primary", {type: "submit"});
  const note = el("p", null, "state-note", {role: "alert"});
  const form = el("form", null, "check-period-form", start.node, end.node, apply, note);
  const trigger = el("button", "期間を指定", "button", {type: "button", "aria-controls": "check-period-form", "aria-expanded": "false"});
  const buttons = el("div", null, "check-presets");
  const presets = ["今月", "来月"].map((label, index) => {
    const button = el("button", label, "button", {type: "button", onclick: () => choose(monthDates(siteToday(), index))});
    return button;
  });
  const panel = el("div", null, "check-period", heading, buttons);
  buttons.append(...presets, trigger);
  form.id = "check-period-form"; form.hidden = true;
  function editing(open) {
    trigger.setAttribute("aria-expanded", String(open));
    form.hidden = !open;
    if (open) {
      start.input.value = range.start; end.input.value = range.end; note.textContent = "";
      start.input.focus();
    }
  }
  trigger.onclick = () => editing(form.hidden);
  function choose(period) {
    editing(false);
    if (period.start === range.start && period.end === range.end && content.getAttribute("aria-busy") === "true") return;
    range = period;
    filters.rule = ""; filters.limit = 30;
    return load();
  }
  form.onsubmit = event => {
    event.preventDefault();
    const from = start.input.value, to = end.input.value;
    const days = (dayOf(to) - dayOf(from)) / 86400000 + 1;
    if (!Number.isInteger(days) || days < 1 || days > maxDays) {
      note.textContent = days < 1 ? "終了日は開始日以降にしてください。" : `期間は最大${maxDays}日です。終了日を調整してください。`;
      end.input.focus(); return;
    }
    trigger.focus(); choose({start: from, end: to});
  };
  form.oninput = () => {note.textContent = "";};
  const load = async (receipt = "", next = 0, place = null) => {
    if (!current()) return;
    const request = reads.begin(current);
    content.setAttribute("aria-busy", "true");
    heading.textContent = `${dayLabel(range.start)} 〜 ${dayLabel(range.end)}`;
    presets.forEach((button, i) => {
      const dates = monthDates(siteToday(), i);
      const selected = range.start === dates.start && range.end === dates.end;
      button.setAttribute("aria-pressed", String(selected));
      button.setAttribute("aria-disabled", String(selected));
    });
    content.replaceChildren(el("p", "訪問予定を確認しています…", "hc-quiet", {role: "status"}));
    try {
      const {check} = await api("hc/schedule-checks", scopeParams({...range}), {signal: request.signal});
      if (!request.current()) return;
      if (check?.start !== range.start || check.end !== range.end || !Array.isArray(check.findings)) throw new Error();
      hc.checkPeriod = {...range}; maxDays = check.max_days;
      checkResults(content, check, filters, load, receipt, next, place);
    } catch (error) {
      if (!request.current()) return;
      const retry = () => load(receipt, next, place);
      content.replaceChildren(readProblem(`${receipt}予定チェックの結果を読み込めませんでした。`, error, retry));
    } finally {
      if (request.current()) {
        content.removeAttribute("aria-busy");
        presets.forEach(button => button.removeAttribute("aria-disabled"));
      }
    }
  };
  hcMain(officePage("checks", panel, form, content));
  await load("", 0, returning?.place);
}
officeScreens.register("checks", {label: "予定チェック", order: 30, show: ({checkReturn} = {}) => showScheduleChecks(checkReturn)});
