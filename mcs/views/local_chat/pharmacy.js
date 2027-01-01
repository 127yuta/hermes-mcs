"use strict";
// Pharmacy module screens: prescription history in the patient register and on the visit sheet.
// Uses the core's el, api, hcPost and hc from homecare.js; routes live under api/hc/pharmacy/.
// Occupation-specific error wording is registered through hc.registerModule in this file.
function pharmacyFollowupCards(patientId, current, changed, readPart = api, deferHistory = false) {
  const readRecords = recordId => readPart("hc/pharmacy/visit-records",
    recordId == null ? {patient_id: patientId} : {patient_id: patientId, record_id: recordId});
  // A shortcut opens the one working page. Other sections need no document or recipient reads.
  const reports = current.workTarget?.section === "reports"
    ? pharmacyReports(patientId, current, readRecords, readPart, () => visitRecords.refresh())
    : {node: registerCard("報告書", [reportPageButton(patientId, current)]), refresh: () => {}};
  const visitRecords = pharmacyVisitRecords(patientId, current, readRecords, () => {
    changed?.();
    reports.refresh();
  }, deferHistory);
  return [visitRecords, reports.node];
}
// The register can open either section on its own. The episode tab shows both in one chart turn.
function pharmacyFollowup(patientId, current, ...options) {
  const [records, reports] = pharmacyFollowupCards(patientId, current, ...options);
  pharmacyRegisterFlow(records, patientId, current, "records");
  pharmacyRegisterFlow(reports, patientId, current, "reports");
  return [records, reports];
}
const EPISODE_TAB = {
  key: "pharmacy.episode", label: "訪問記録",
  render(patientId, current) {
    const episode = el("div", null, "cards hc-episode", pharmacyFollowupCards(patientId, current));
    pharmacyRegisterFlow(episode, patientId, current, "episode");
    return episode;
  },
};
hcScreens.register(EPISODE_TAB.key, {
  label: EPISODE_TAB.label, order: 65, navGroup: "care",
  available: () => hc.enabled && Boolean(hc.meta?.modules?.some(m => m.name === "pharmacy")),
  listKind: "hc",
  show(options) {
    if (options.invalidTarget) return patientUnavailable("リンクを確認してください", "患者の指定を読み取れません。一覧から選び直してください。");
    const patientId = options.patient ?? options.id ?? hc.patient;
    if (patientId != null) return showHcPatient(patientId);
    shell.heading("訪問記録", "患者を選んでください");
    const open = el("button", "患者の一覧を開く", "button hc-phone-only"); open.type = "button"; open.onclick = () => shell.openList(true, open);
    const hint = el("div", null, "hc-start"); hint.append(el("p", "患者を選ぶと、訪問の記録と医師・ケアマネジャーへの報告を開けます。", "hc-quiet"), open);
    hcMain(hint);
  }
});

// A patient name that opens the register at one section. Rows outside the chosen patient range say so, keep the name
// hidden, and offer switching the range to 全体 before opening, through the same scoped opener as the cooperation screen.
function pharmacyPatientCell(row, section = "prescriptions") {
  const cell = el("td");
  const allowed = row.name !== null && scopeAllowsPatient(row.patient_id);
  const label = (allowed && (ledgerPatient(row.patient_id)?.name || row.name)) || `患者ID ${row.patient_id}`;
  if (row.name === null) cell.textContent = label;
  else cell.append(...coopScopedOpen(label, allowed, pharmacyPatientOpen(row.patient_id, section)));
  return cell;
}
// The next-prescription expectation, drawn the same way on the one-page review and the office lists: the trend-adjusted
// day leads when the patient's history gives one (the office lists select and sort by it), the plain calculation follows.
// The trend's wording stays even when no adjusted day came with it.
function expectedNextNodes(width, computed = width?.expected) {
  const inScope = !width?.patient_id || scopeAllowsPatient(width.patient_id);
  const main = (label, day) => el("p", null, "expected-next-main", el("span", label, "hc-quiet"), " ", el("strong", longDay(day)));
  const derivation = source => {
    if (source.derivation === "entered_end") return "入力された服用終了日";
    if (source.derivation === "issue_day_substituted") return "開始日の入力がないため交付日から計算";
    return source.derivation === "started_days" ? "服用開始日と日数から計算" : RX_SCHEDULE_DERIVATION[source.derivation] || "";
  };
  // The day is never bare: the prescription and the derivation it comes from are named next to it.
  const provenance = () => {
    const basis = width?.basis;
    const lines = [];
    const first = width?.first_runout;
    if (first?.human_adjustment) {
      lines.push(el("p", `薬が切れる見込み（薬剤師が補正） ${longDay(first.date)}`, "rx-expected-basis"));
    } else if (first?.date && first.date < (width?.adjusted || computed)) {
      const other = first.prescription_id && basis?.prescription_id && first.prescription_id !== basis.prescription_id;
      const source = other && (inScope && first.institution && first.institution !== basis.institution ? first.institution : "別の処方");
      const detail = [source, first.position && `${first.position}行目`, inScope && first.drug_name].filter(Boolean).join("・");
      const how = derivation(first);
      const early = el("p", null, "rx-expected-basis rx-early",
        el("span", "先に切れる可能性　" + longDay(first.date)));
      if (detail || how) early.append(el("span", detail + (how ? `（${how}）` : "")));
      lines.push(early);
    }
    if (!basis) return lines;
    if (basis.counted_without_days) {
      lines.push(el("p", `日数・終了日が未入力の${basis.counted_without_days}件は計算外です。`, "hc-caution rx-expected-basis"));
    }
    if (basis.interval_without_end) {
      lines.push(el("p", "間隔指定のある" + basis.interval_without_end + "件は終了日未入力のため計算外です。", "hc-caution rx-expected-basis"));
    }
    if (basis.schedule_unconfirmed) {
      lines.push(el("p", `服用スケジュールが未確定の${basis.schedule_unconfirmed}件は計算外です。`, "hc-caution rx-expected-basis"));
    }
    if (basis.schedule_uncertain) {
      lines.push(el("p", `服用スケジュールから期間を特定できない${basis.schedule_uncertain}件は計算外です。`, "hc-caution rx-expected-basis"));
    }
    const where = [basis.issued_on ? dayLabel(basis.issued_on) : null, inScope && basis.institution].filter(Boolean).join(" ");
    const how = derivation(basis);
    const substitute = basis.derivation === "issue_day_substituted";
    const source = el("details", null, "rx-estimate-source",
      el("summary", substitute ? "計算のもと（交付日を代用）" : "計算のもと"),
      el("p", `${where ? where + "の処方" : "直近の処方"}・服用は${dayLabel(basis.end)}まで${how ? `（${how}）` : ""}`, "hc-quiet rx-expected-basis"));
    if (width.pairs) source.append(el("p", `傾向の補正は、過去${width.pairs}回分の見込みと処方日のずれの中央値です。`, "hc-quiet rx-expected-basis"));
    lines.push(source);
    return lines;
  };
  if (width?.human_adjustment) {
    // A pharmacist's correction is never dressed as a calculation: their date leads under its own
    // name, and the day the calculation would have given stays visible next to the reason.
    const correction = width.human_adjustment;
    const reason = correction.reason ? `・直した理由　${correction.reason}` : "";
    const source = correction.calculated ? "服用期間からの計算日 " + longDay(correction.calculated) : "直近の処方からは計算できません";
    return [main("薬剤師が直した見込み日", computed), el("p", source + reason, "hc-quiet"), ...provenance()];
  }
  if (width?.adjusted) {
    return [main("見込み日（傾向で補正）", width.adjusted),
      el("p", `服用期間からの計算日 ${longDay(width.expected)}${width.label ? `・${width.label}` : ""}`, "hc-quiet"), ...provenance()];
  }
  if (!computed) return width?.first_runout?.human_adjustment
    ? [el("p", "直近の処方からは計算できません", "hc-quiet"), ...provenance()] : [];
  return [main("服用期間からの計算日", computed), ...(width?.label ? [el("p", `これまでの傾向・${width.label}`, "hc-quiet")] : []), ...provenance()];
}

// ---------- 事業所全体の確認 ----------
// Cross-patient reads of the pharmacy module. Rules produce the rows; every action stays with a person
// in the patient's own register. A failed part never turns into an empty list of a sibling.
function officeDayInput(value, label) {
  const input = el("input");
  input.type = "date";
  input.value = value;
  input.setAttribute("aria-label", label);
  return input;
}
// The holiday period chosen last on this screen. The screen's own options (start/end) win, so a return with them
// reopens the same period; otherwise the last read period stays until the page is reloaded.
let pharmacyHolidayPeriod = null;
function holidayPeriod(options = {}) {
  if (isDayValue(options.start) && isDayValue(options.end) && options.start <= options.end) return {start: options.start, end: options.end};
  return pharmacyHolidayPeriod || {start: siteToday(), end: shiftDay(siteToday(), 15)};
}
function uncomputableList(patients) {
  const list = el("details", null, "pharmacy-uncomputable", el("summary", `見込み日を計算できない患者（${patients.length}人）`));
  const rows = rowTable(["患者"], {label: "見込み日を計算できない患者"});
  for (const row of patients) {const line = el("tr"); line.append(pharmacyPatientCell(row)); rows.body.append(line);}
  list.append(el("p", "処方歴で薬の区分・日数・終了日を確認してください。間隔指定のある内服は終了日が必要です。", "hc-quiet"), rows.table);
  return list;
}
function expectedRow(row, tail, label, cls = "") {
  const line = el("tr", null, "rx-estimate-row", {role: "row"});
  const name = pharmacyPatientCell(row);
  name.setAttribute("role", "cell");
  line.append(name, el("td", null, "rx-estimate-date", {role: "cell"}, ...expectedNextNodes(row)),
    el("td", null, "rx-estimate-extra " + cls, {role: "cell"}, el("span", label, "hc-quiet", {"aria-hidden": "true"}), tail));
  return line;
}
// A table of patients with an expected day, followed by those whose day could not be calculated. Those are never
// counted as "none": an empty table only speaks for the patients that could be calculated, and points to the list.
function expectedTable(rows, shown, uncomputable, none, noneAmongComputed, columns) {
  const missing = uncomputable.length;
  // A patient below can also be in the table: another source of theirs may still give a day.
  const notice = `見込み日を計算できない患者が ${missing} 人います（下の「見込み日を計算できない患者」を確認）。`;
  if (!shown) rows.body.append(emptyRow(missing ? noneAmongComputed + notice : none, columns));
  rows.table.classList.add("rx-estimate-table");
  const result = el("div", null, "rx-estimates", rows.table);
  if (missing) {
    if (shown) result.append(el("p", notice, "visit-caution"));
    result.append(uncomputableList(uncomputable));
  }
  return result;
}
// One in-range reason of the holiday row: the kind word and its own day. ``first_date`` is the row's
// ordering key, never a stand-in for the runout or the next-prescription day.
const HOLIDAY_REASON = {next: "次回処方見込み", runout: "薬切れ見込み"};
function holidayReasonLine(reason) {
  const word = HOLIDAY_REASON[reason.kind] || reason.kind;
  const line = el("p", null, "rx-holiday-reason", el("span", word, "hc-quiet"), " ", el("strong", longDay(reason.date)));
  if (reason.corrected) line.append(" ", el("span", "薬剤師が補正", "hc-quiet"));
  return line;
}
// Where a day falls against the holiday band: before it, inside it, or after it.
function holidayBand(day, prep) {
  if (!isDayValue(day)) return "";
  if (day < prep.start) return "休みの前";
  if (day > prep.end) return "休みの後";
  return "休みの期間内";
}
// The row detail compares the holiday band with both days and the planned visits. The next-prescription
// expectation keeps its own provenance; a runout-only row is never forced into that shape.
function holidayRowDetail(row, prep) {
  const detail = el("details", null, "rx-holiday-detail", el("summary", "休みの期間と予定を比較"));
  const lines = [];
  for (const reason of row.reasons) {
    lines.push(el("p", `${HOLIDAY_REASON[reason.kind] || reason.kind} ${longDay(reason.date)}（${holidayBand(reason.date, prep)}）`));
  }
  const nextDay = row.adjusted || row.expected;
  const inRange = row.reasons.some(reason => reason.kind === "next");
  if (nextDay && !inRange) {
    lines.push(el("p", `次回処方見込み ${longDay(nextDay)}（期間外・${holidayBand(nextDay, prep)}）`));
  }
  if (row.expected) {
    const provenance = el("div", null, "rx-holiday-provenance", ...expectedNextNodes(row));
    lines.push(provenance);
  }
  const visits = row.visits_in_period || [];
  if (visits.length) {
    const list = el("ul", null, "rx-holiday-visits");
    for (const visit of visits) {
      list.append(el("li", `訪問予定 ${longDay(visit.visit_date)}${visit.start_time ? " " + visit.start_time : ""}`));
    }
    lines.push(list);
    const runoutBefore = row.reasons.some(reason => reason.kind === "runout" &&
      visits.some(visit => reason.date < visit.visit_date));
    if (runoutBefore) lines.push(el("p", "訪問より前に薬が切れる見込みです。", "visit-caution"));
  } else {
    lines.push(el("p", "期間内の訪問予定はありません。", "hc-quiet"));
  }
  detail.append(...lines);
  return detail;
}
function holidayReasonRow(row, prep) {
  const line = el("tr", null, "rx-estimate-row", {role: "row"});
  const name = pharmacyPatientCell(row);
  name.setAttribute("role", "cell");
  const reasons = el("td", null, "rx-estimate-date", {role: "cell"}, ...row.reasons.map(holidayReasonLine));
  const nextDay = row.adjusted || row.expected;
  if (nextDay && !row.reasons.some(reason => reason.kind === "next")) {
    reasons.append(el("p", null, "rx-holiday-outside", el("span", "次回処方見込み", "hc-quiet"), " ",
      longDay(nextDay), " ", el("span", "（期間外）", "hc-quiet")));
  }
  const visits = (row.visits_in_period || []).map(({visit_date, start_time}) =>
    el("time", [dayLabel(visit_date), start_time].filter(Boolean).join(" "), "",
      {dateTime: [visit_date, start_time].filter(Boolean).join("T")}));
  const tail = el("span", null, "rx-estimate-visits", ...(visits.length ? visits : [el("span", "期間内の訪問予定なし", "hc-quiet")]), holidayRowDetail(row, prep));
  line.append(name, reasons, el("td", null, "rx-estimate-extra", {role: "cell"}, el("span", "訪問 ", "hc-quiet", {"aria-hidden": "true"}), tail));
  return line;
}
function holidayPrepCard(current, options = {}) {
  const box = el("div");
  const period = holidayPeriod(options);
  const start = officeDayInput(period.start, "期間の開始日");
  const end = officeDayInput(period.end, "期間の終了日");
  const show = el("button", "期間を表示", "button", {type: "submit"});
  const form = el("form", null, "hc-inline pharmacy-period");
  form.append(el("span", "休みの期間", "hc-quiet"), start, el("span", "〜", "hc-quiet"), end, show);
  // The live region exists before any read so its text change is announced.
  const status = el("p", "", "hc-quiet", {role: "status"});
  let turn = 0;
  const reset = message => {
    // An edit supersedes the displayed list and any pending read, even before the next submit.
    turn++;
    box.replaceChildren();
    const valid = isDayValue(start.value) && isDayValue(end.value) && start.value <= end.value;
    status.className = valid ? "hc-quiet" : "state-note";
    status.textContent = valid ? message : "期間の開始日と終了日を確かめてください。";
    return valid;
  };
  start.oninput = end.oninput = () => reset("変更した期間の一覧を見るには「期間を表示」を押してください。");
  const load = async () => {
    if (!reset("休日準備を読み込んでいます…")) return;
    const now = turn;
    const done = node => {status.textContent = ""; box.replaceChildren(node);};
    try {
      const {prep} = await api("hc/pharmacy/holiday-prep", {start: start.value, end: end.value, detail: "reasons"});
      if (turn !== now || !current() || !box.isConnected) return;
      if (!prep || prep.start !== start.value || prep.end !== end.value || !Array.isArray(prep.patients) || !Array.isArray(prep.uncomputable)) {
        done(readProblem("休日準備を読み込めませんでした。", null, load));
        return;
      }
      pharmacyHolidayPeriod = {start: prep.start, end: prep.end};
      // Rows of the extended read carry every in-range reason. Without them the answer is the old shape:
      // it cannot say why a patient is listed, and never reads as an all-clear.
      const detailed = prep.patients.every(row => Array.isArray(row.reasons) && typeof row.first_date === "string");
      if (!detailed) {
        const legacy = el("div");
        legacy.append(el("p", "理由つきの休日準備を読み込めませんでした。期間内の候補かどうか、薬切れか次回処方かはここでは分かりません。処方歴で確認してください。", "visit-caution"));
        const rows = rowTable(["患者", "次回処方の見込み", "期間内の予定"], {label: "休日準備"});
        for (const row of prep.patients) {
          rows.body.append(expectedRow(row, el("span", "訪問予定を読み込めていません", "hc-quiet"), "訪問 ", "hc-quiet"));
        }
        legacy.append(expectedTable(rows, prep.patients.length, prep.uncomputable, "この期間に見込み日が来る患者はいません。",
          "この期間に見込み日が来る患者はいません。ただし", 3));
        done(legacy);
        return;
      }
      const rows = rowTable(["患者", "該当する理由", "期間内の予定"], {label: "休日準備"});
      for (const row of prep.patients) {
        rows.body.append(holidayReasonRow(row, prep));
      }
      done(expectedTable(rows, prep.patients.length, prep.uncomputable, "この期間に見込み日が来る患者はいません。",
        "この期間に見込み日が来る患者はいません。ただし", 3));
    } catch (error) {
      if (turn !== now || !current() || !box.isConnected) return;
      done(readProblem("休日準備を読み込めませんでした。", error, load));
    }
  };
  form.onsubmit = event => {event.preventDefault(); load();};
  load();
  return card("休日準備", [form, status, box], {wide: true});
}
// A list reply is drawn only when it says whether it was cut; an unexpected shape is a failed read, not an empty list.
function officeListProblem(data, title, reload) {
  if (Array.isArray(data?.items) && typeof data.truncated === "boolean") return null;
  return readProblem(`${title}を読み込めませんでした。`, null, reload);
}
function officeListCut(data) {
  return data.truncated ? el("p", `新しい順に${data.limit ?? data.items.length}件を表示中。ほかにもあります。`, "visit-caution") : null;
}
function overdueCard(current) {
  const title = "次回処方の見込み日を過ぎた患者";
  const near = "次の処方の見込みが近い患者";
  const upcoming = el("div", "見込み日を読み込んでいます…", "", {role: "status"});
  const entry = row => {
    const tail = el("div", null, "rx-reception-source");
    if (row.days_past) tail.append(el("span", row.days_past + "日"));
    const forecast = row.source, source = row.previous || forecast;
    if (!forecast || forecast.patient_id !== row.patient_id || source.patient_id !== row.patient_id || row.name === null) return tail;
    const allowed = scopeAllowsPatient(row.patient_id);
    const different = source.prescription_id !== forecast.prescription_id;
    const basis = row.basis;
    const calculation = basis?.prescription_id && basis.prescription_id !== source.prescription_id ?
      `計算のもと　処方ID ${basis.prescription_id}${basis.days ? `（${basis.days}日分）` : ""}` : "";
    const choose = !allowed || different || Boolean(calculation);
    if (allowed) {
      if (calculation) tail.append(el("p", calculation));
      const title = [choose && "前回Doの写し元", dayLabel(source.issued_on),
        source.institution || "処方元未登録", source.department, source.prescription_kind === "temporary" && "臨時",
        choose && !source.fill_basis?.same_day_count && `処方ID ${source.prescription_id}`].filter(Boolean).join(" ");
      tail.append(el("p", rxDoLabel(source, title)));
    }
    if (!canWriteNonclinical()) return tail;
    const {actor, user, assignmentRevision} = hc;
    const start = () => {
      if (!current() || !tail.isConnected || hc.actor !== actor || hc.user !== user ||
          hc.assignmentRevision !== assignmentRevision || !rxCanEnter(row.patient_id)) return;
      const scope = careScopeGuard();
      const canEnter = () => scope() && hc.mode === "patients" && hc.patient === row.patient_id &&
        hc.patientIdentity?.patient_id === row.patient_id && rxCanEnter(row.patient_id);
      return setScreen("patients", {patient: row.patient_id, tab: "edit", section: "prescriptions", onShown: tab => {
        if (tab !== "edit" || !canEnter()) return;
        hc.page?.querySelector('[data-register-section="prescriptions"]')?.openPrevious?.(source,
          {current: canEnter, forecast, calculation, choose});
      }});
    };
    tail.append(el("div", null, rxSupportsMobileEntry() ? "" : "rx-create-entry",
      ...coopScopedOpen(choose ? "前回Doの写し元を選ぶ" : "前回の内容で受け付ける", allowed, start)));
    return tail;
  };
  const part = pharmacyPart(title, current,
    async () => {
      upcoming.replaceChildren(el("p", "見込み日を読み込んでいます…", "hc-quiet"));
      try {return await api("hc/pharmacy/expected-overdue");}
      catch (error) {return {error};}
    },
    (data, reload) => {
      const overdue = data?.overdue;
      if (!Array.isArray(overdue?.patients) || !Array.isArray(overdue.uncomputable)) {
        upcoming.replaceChildren(readProblem(near + "を読み込めませんでした。", data?.error, reload));
        return readProblem(title + "を読み込めませんでした。", data?.error, reload);
      }
      if (Array.isArray(overdue.upcoming)) {
        const next = rowTable(["患者", "次回処方の見込み", "前回の処方日・処方元"], {label: near});
        for (const row of overdue.upcoming) next.body.append(expectedRow(row, entry(row), "前回 "));
        upcoming.replaceChildren(expectedTable(next, overdue.upcoming.length, [],
          "今日から14日以内に見込み日が来る患者はいません。", "", 3));
        if (overdue.uncomputable.length) upcoming.append(el("p",
          "見込み日を計算できない患者が " + overdue.uncomputable.length + " 人います。次の表の下で確認できます。", "hc-note"));
      } else upcoming.replaceChildren(readProblem(near + "を読み込めませんでした。", null, reload));
      const rows = rowTable(["患者", "次回処方の見込み", "過ぎた日数・前回の処方"], {label: title});
      const past = overdue.past_by_source || overdue.patients;
      for (const row of past) rows.body.append(expectedRow(row, entry(row), "経過 "));
      return el("div", null, "",
        el("details", null, "rx-estimate-source", el("summary", "見込み日の優先順"),
          el("p", "過ぎた日数は、薬剤師が直した日、傾向で補正した日、服用期間からの計算日の順で優先して数えます。", "hc-note")),
        expectedTable(rows, past.length, overdue.uncomputable, "見込み日を過ぎた患者はいません。",
          "見込み日を計算できた患者の中には、見込み日を過ぎた患者はいません。", 3));
    });
  return [card(near, [upcoming], {wide: true}), card(title, [part.box], {wide: true})];
}
// Only an ordinal from the same read as the edition can identify a displayed line.
// Older responses have a storage position, which is not necessarily the ordinal.
function officePrescriptionCell(row, list) {
  const valid = n => Number.isSafeInteger(n) && n > 0;
  const {patient_id: patient, prescription_id: prescription, version, line_number: number} = row;
  const missing = !valid(prescription) ? "処方" : !valid(version) ? "処方の版" :
    list.byLine && !valid(number) ? "処方の行番号" : "";
  if (missing) {
    // A legacy list can lack the edition on every row. Offer just one refresh for the list.
    list.retry ??= readProblem("直接開けない処方があります。患者名から処方一覧を開けます。", null, list.reload);
    return el("td", null, "", el("span", pharmacyRxLabel(row)), el("p", missing + "を確認できません。", "hc-caution"));
  }
  const line = list.byLine ? number : null;
  const open = () => pharmacyOpenRegister({patient, prescription, prescriptionVersion: version}, "prescriptions", line);
  return el("td", null, "", ...coopScopedOpen(pharmacyRxLabel(row, line), scopeAllowsPatient(patient), open));
}
function missingStartsCard(current) {
  const title = "服用開始の未入力";
  const part = pharmacyPart(title, current,
    () => api("hc/pharmacy/missing-starts"),
    (data, reload) => {
      const problem = officeListProblem(data, title, reload);
      if (problem) return problem;
      const rows = rowTable(["患者", "処方"], {label: title});
      const links = {reload, byLine: false};
      for (const row of data.items) {
        rows.body.append(el("tr", null, "", pharmacyPatientCell(row), officePrescriptionCell(row, links)));
      }
      if (!data.items.length) rows.body.append(emptyRow("服用開始日の未入力はありません。", 2));
      return el("div", null, "", el("p", "服用開始日が入っていない有効な処方です。処方を開いて開始日を確かめてください。", "hc-note"),
        links.retry, officeListCut(data), rows.table);
    });
  return card(title, [part.box], {wide: true});
}
function usageReviewCard(current) {
  const title = "用法の確認";
  const part = pharmacyPart(title, current,
    () => api("hc/pharmacy/usage-review"),
    (data, reload) => {
      const problem = officeListProblem(data, title, reload);
      if (problem) return problem;
      const rows = rowTable(["患者", "処方・行", "剤形未入力の薬剤"], {label: title});
      const links = {reload, byLine: true};
      for (const row of data.items) {
        const line = el("tr");
        const allowed = scopeAllowsPatient(row.patient_id);
        const drug = el("td", allowed && row.drug_name || "—");
        if (allowed && (row.dose || row.usage)) {
          drug.append(el("details", null, "rx-recorded-text", el("summary", "原文"),
            el("div", [row.dose, row.usage].filter(Boolean).join("　"))));
        }
        line.append(pharmacyPatientCell(row), officePrescriptionCell(row, links), drug);
        rows.body.append(line);
      }
      if (!data.items.length) return el("p", "剤形が未入力の薬剤はありません。", "hc-quiet");
      return el("div", null, "", links.retry, officeListCut(data), rows.table);
    });
  return card(title, [part.box], {wide: true});
}
// Unlike its siblings this list is already limited to the chosen patient range, so it names the range it speaks for.
function careHoldsCard(current) {
  const title = "介護保険の確認待ちで保留中の患者";
  const part = pharmacyPart(title, current,
    () => api("hc/pharmacy/care-holds", scopeParams()),
    (data, reload) => {
      if (!Array.isArray(data?.items) || !isDayValue(data.today)) return readProblem(`${title}を読み込めませんでした。`, null, reload);
      const range = hc.scope === "all" ? "" : `「${scopeLabel()}」の患者のうち、`;
      if (!data.items.length) return el("p", `${range}介護保険の確認待ちで保留している患者はいません。`, "hc-quiet");
      const rows = rowTable(["患者", "保留の理由", "申請日・対象日"], {label: title});
      for (const row of data.items) {
        const name = pharmacyPatientCell(row, "coverage");
        if (row.status !== "active") name.append(" ", chip(PATIENT_STATUS[row.status] || row.status, "muted"));
        rows.body.append(el("tr", null, "", name, el("td", careHoldReason(row)),
          el("td", row.applied_on ? `申請日 ${longDay(row.applied_on)}` : `対象日 ${longDay(data.today)}`)));
      }
      return el("div", null, "", el("p", `${range}今日の時点で保険請求と自己負担金の回収を保留している患者です。氏名を押すと保険の記録を開けます。`, "hc-note"),
        rows.table);
    });
  return card(title, [part.box], {wide: true});
}
function rxEntryStatsCard(current) {
  const title = "処方入力の集計";
  const part = pharmacyPart(title, current, () => api("hc/pharmacy/entry-stats", {actor: hc.actor}), data => {
    if (!data.items.length) return el("p", "集計できる記録はありません。", "hc-quiet");
    const rows = rowTable(["始め方", "件数", "時間の中央値", "打鍵数の中央値"], {label: title});
    for (const item of data.items) {
      const row = el("tr", null, "", el("th", item.label, "", {scope: "row"}), el("td", String(item.count)));
      if (item.count < 5) row.append(el("td", "件数が少ないため未集計", "", {colSpan: 2}));
      else row.append(el("td", item.seconds + "秒"), el("td", item.keys + "回"));
      rows.body.append(row);
    }
    return el("div", null, "", el("p", "事業所全体の累計です。確認画面を開くまでの操作を数えます。", "hc-note"), rows.table);
  });
  return card(title, [part.box], {wide: true});
}

function showPharmacyOfficeScreen(options = {}) {
  const current = hcScreen(); markPatient(null);
  shell.heading("薬局の確認", "事業所全体");
  const page = el("div");
  if (hc.scope !== "all") page.append(el("p", "この画面は事業所全体の記録です。選んだ患者の範囲の外の行は「全体に切り替えて開く」から開けます。", "hc-note"));
  page.append(...overdueCard(current), holidayPrepCard(current, options), careHoldsCard(current), pharmacyReceipts(null, current, options),
    missingStartsCard(current), usageReviewCard(current), contactDocRedeliveryCard(current, api, coopScopedOpen));
  if ((hc.resident ? hc.staffAdmin === true : staffCanManage()) && hc.actor && hc.officeWide) page.append(rxEntryStatsCard(current));
  hcMain(page);
}
hcScreens.navGroups.set("medicine", ["薬局・処方", "notes"]);
hcScreens.register("pharmacy.office", {
  label: "薬局の確認", order: 67, navGroup: "medicine",
  available: () => hc.enabled && Boolean(hc.meta?.modules?.some(m => m.name === "pharmacy")),
  listKind: "none", show: options => showPharmacyOfficeScreen(options)
});

// The records the common visit editor can offer as the cause of a prescription-change visit.
async function pharmacyVisitCausePrescriptions(patient, offset = 0) {
  const data = await api("hc/pharmacy/prescriptions", scopeParams({patient, offset, part: "cause-targets"}));
  if (!Array.isArray(data?.items)) throw new Error();
  const items = data.items.map(row => {
    const drug = row.drug_name;
    const where = [row.issued_on ? `${dayLabel(row.issued_on)}交付` : null, row.institution || null, drug]
      .filter(Boolean).join("　");
    return {id: row.prescription_id, version: row.version,
      label: `${where || "処方"}　処方 ${row.prescription_id}（版 ${row.version}）`};
  });
  return {items, more: data.more, nextOffset: offset + data.items.length};
}

hc.registerModule("pharmacy", {
  errors: {
    report_form_replaced: "報告書は新しい様式に切り替わっています。画面を更新してください。",
    read_registered: "同じコードから登録した処方があります。処方の履歴を確かめてください。",
    read_rows: "読み取った薬と入力した行が合いません。外した行も確かめてください。",
    scan_expired: "読み取りの期限が切れました。最初から撮り直してください。",
    already_provided: "提供の記録があります。表示を更新して提供日と方法を確認してください。",
    already_confirmed: "すでに確定済みです。最新の記録を確認してください。",
    not_confirmed: "まだ確定していません。最新の記録を確認してください。",
    already_ended: "この期間はすでに終わっています。",
    bad_transition: "いまの状態からは記録できません。最新の状態を確認してください。",
    episode_closed: "この訪問の進みは終わっています。最新の記録を確認してください。",
    pharmacist_required: "この確定は薬剤師が行います。薬剤師の資格のある職員でやり直してください。",
    prescription_voided: "取り消し済みの処方は直せません。先に取消しを戻してください。",
    copy_not_allowed: "別の患者の処方や、患者の取り違えで取り消した処方からは作れません。",
    stale_client: "画面が古い版です。再読み込みしてからやり直してください。",
    supply_adjustment_exists: "この見込み日はすでに直されています。画面を更新してください。",
    not_voided: "この処方の取消しはすでに戻されています。最新の処方を確認してください。",
    source_merged: "この処方元はすでに別の処方元にまとめられています。まとめ先を選んでください。",
    unconfirmed_instruction: "未確認の追加指示があります。処方内容の確認を終えてから工程を進めてください。",
  },
  deniedCodes: ["pharmacist_required"],
  lookupOps: ["pharmacy/adopted-drug.preview", "pharmacy/usage-preset.preview", "pharmacy/residual.preview"],
  datedOps: ["pharmacy/care-plan-document.issue"],
  legacyTabs: {pharmacy: {screen: "patients", view: "register"}},
  auditFieldsets: {full: "処方の全体", diff: "前回との違い", line: "1行だけ", drug_timeline: "年表", chart: "記入のある欄すべて"},
  auditReports: {
    "care-plan-document": "薬学的管理指導計画書",
    "meeting-answer-document": "照会回答書",
    "pharmacy.prescription.copy-text": "処方",
    "pharmacy.drug-timeline": "薬の年表",
    "pharmacy.visit-record.chart-text": "訪問記録の薬歴への写し",
  },
  auditCopyFormatters: {
    "pharmacy.prescription.copy-text": rows => `処方全体: ${rows}行`,
    "pharmacy.visit-record.chart-text": rows => `写した文: ${rows}行`,
  },
  afterReturnChecks: () => ["持参薬", "処方の変更"],
  sectionSummary: "訪問・処方・書類",
  sheetJumpLabel: "処方",
  evidenceSources: {records: "訪問記録", prescriptions: "処方行"},
  evidenceSearch: {
    placeholder: "薬の名前や中止理由",
    prompt: "確定した訪問記録、取り消していない処方、本人の部屋で閲覧できるMCS投稿が対象です。訪問日、処方の発行日、投稿日で絞ります（最長731日）。空白で区切ると、すべての語を含む記録を探します。",
  },
  outcomeSection: (patientId, current, carryoverIds) => el("div", null, "care-reviews",
    proposalOutcomeList(patientId, current, carryoverIds), recordOutcomeList(patientId, current, carryoverIds)),
  profileExtras: (patient, current) => {
    const life = pharmacyLife(patient.patient_id, current);
    return life ? [{page: "living", label: "曜日別の分担を見る", node: life}] : [];
  },
  statisticsGuard: data => Boolean(data.date),
  statisticsCards: data => [
    facilityStandardsCard(data.date),
    ...(hc.resident && rxProfession() ? [myInterventions(data.date)] : []),
  ],
  routeStaffAllows: staffId => routePharmacists().some(person => person.staff_id === staffId),
  reviewImpactPanel(record, current, removals) {
    if (record.kind !== "pharmacy.visit_report") return [];
    const hasEvidence = Object.values(record.evidence || {}).flat()
      .some(([code]) => ["pharmacy.hearing", "pharmacy.prescription"].includes(code));
    const openDocuments = () => {
      if (!current()) return;
      hc.modules?.pharmacy?.openDocuments?.(record.patient_id);
    };
    if (!hasEvidence) {
      return [el("section", null, "document-check",
        el("strong", "処方・聞き取りとの照合　未判定"),
        el("p", "この文書には処方や聞き取りの根拠が紐付いていないため未判定です。既存の文書検索から元の記録を確認してください。", "hc-quiet"),
        el("button", "この患者の文書を探す", "button", {type: "button", onclick: openDocuments}))];
    }
    if (typeof hearingImpacts === "function" && canConfirmClinical() && rxProfession()) {
      const confirmed = record.status === "confirmed" || "current" in record;
      return [hearingImpacts(record.patient_id, {document: record.document_id, version: record.version,
        ...(confirmed ? {confirmed_version: record.confirmed_version} : {})}, current, removals)];
    }
    return [el("section", null, "document-check",
      el("strong", "処方・聞き取りとの照合（閲覧）"),
      el("p", "この文書には処方または聞き取りの根拠が紐付いています。変更の詳細な照合は薬剤師が確認します。", "hc-quiet"),
      el("button", "この患者の文書を探す", "button", {type: "button", onclick: openDocuments}))];
  },
  editorRemovals(form, record, getInput, canEdit) {
    if (record.kind !== "pharmacy.visit_report" || typeof hearingRemovals !== "function") return null;
    if (!Object.values(record.evidence || {}).flat().some(([code]) => code === "pharmacy.hearing")) return null;
    return hearingRemovals(form, record, getInput, canEdit);
  },
  recordOutcomes: record => pharmacyInquiries.recordOutcomes(record),
  openDocuments: patient => pharmacyOpenRegister({patient}, "documents"),
  contactTopicHandoffs({patient, inquiry, guard, place}) {
    const go = section => {
      if (!guard()) return;
      const options = {patient: patient.patient_id, tab: "edit", section};
      if (section === "inquiries" && inquiry) {
        options.workTarget = {patient: patient.patient_id, current: careScopeGuard(),
          inquiry: {id: inquiry.inquiry_id, version: inquiry.version}};
      }
      return setScreen("patients", options);
    };
    const actions = [];
    if ((inquiry && inquiry.module === "pharmacy") || place === "form") {
      actions.push({label: "提案・照会の画面で記録", open: () => go("inquiries")});
    }
    if (place === "form") {
      actions.push({label: "処方箋の受取画面を開く", open: () => go("receipts")});
    }
    return actions;
  },
  reportOutputs: pharmacyReportOutputs,
  visitRun: {
    ...PHARMACY_VISIT_LAYOUT,
    open: pharmacyVisitRun,
    prepare: (row, current) => previsitReview(row.patient_id, current, api, row).node,
    onsite: (row, current, _reload, voice) => row.kind.startsWith("pharmacy.") ?
      el("div", null, "", pharmacyRunRecord(row, current, inDraft => visitResiduals(row, current, inDraft),
        visitRecordChecklist, voice), hearingPanel(row, current), visitSupplyDays(row, current)) : null,
    handoff: pharmacyVisitHandoff,
    onsiteChecks: pharmacyOnsiteChecks,
  },
  previsit: pharmacyPrevisit,
  visitWork: pharmacyVisitWork,
  causeTargets: {prescription: {
    choices: pharmacyVisitCausePrescriptions,
    fromWorkTarget: (patient, target) => target?.patient === patient &&
      Number.isSafeInteger(target.prescription) && target.prescription > 0 &&
      Number.isSafeInteger(target.prescriptionVersion) && target.prescriptionVersion > 0 ?
      {id: target.prescription, version: target.prescriptionVersion, cause: "core.cause.rx_change"} : null,
  }},
  canReadChangeWork: rxProfession,
  todayChangeWork, appendScheduleWork,
  dayActions: ({patient, day, current, changed}) => supplyDayActions(patient, day, current, changed),
  routeSuggestions: pharmacyRouteSuggestions,
  reviewEvents: rxReviewEvents,
  get patientTab() {return hc.mode === EPISODE_TAB.key ? EPISODE_TAB : null;},
  accompany: "pharmacy/external-visit.accompany",
  // Cards of the office settings page, below the settings themselves.
  officeSettings(settings, current) {
    const cards = [reportChecklistSettings(current)];
    if (hc.officeWide && settings["pharmacy.read.enabled"]?.value === true) cards.push(rxReadMappings(current));
    return cards;
  },
  // The kinds the board's search finds here, in the order of its menu. A record opens in the patient's register
  // "section", keyed by the one numeric field of "records" its row names. "id" keys a row of a list instead:
  // the visit's work, or an office-wide "screen".
  search: {
    prescriptions: {label: "処方", section: "prescriptions", records: {prescription_id: "処方"},
      titleLabel: "処方薬", shortcut: true,
      target: {name: "処方", version: true, lines: true, reload: true}},
    records: {label: "訪問記録", section: "records", records: {record_id: "訪問記録"}},
    reports: {label: "報告書", section: "reports", workspace: true, records: {report_id: "報告書", document_id: "報告書"}},
    plans: {label: "指導計画", section: "plans", records: {plan_id: "指導計画"}},
    work: {label: "訪問業務", section: "visits", id: "work_item_id", visitWork: true},
    cooperation: {label: "連携", section: "cooperation",
      records: {case_id: "連携依頼", contact_id: "直接連絡", incident_id: "インシデント"}},
    coverage: {label: "保険", section: "coverage", records: {coverage_id: "保険"}},
    adopted: {label: "採用薬", screen: "pharmacy.adopted", id: "adopted_id"},
  },
  get searchStatus() {
    return {cooperation: COOP_CASE_STATUS, work: pharmacyVisitWork.statuses,
      adopted: {unlisted: "現在の辞書にない薬", recorded: "採用時の薬名"}};
  },
  // The wording of this module's schedule-check findings; their labels come from the declaration (meta.check_rules).
  checkExplanation(item) {
    const d = item.detail;
    const spacing = rule => {
      if (!Number.isSafeInteger(rule?.value) || rule.value <= 0) return "";
      if (rule.unit === "week") return `週${rule.value}回まで`;
      if (rule.unit === "gap") return `${rule.value}日以上の間隔`;
      return "";
    };
    if (item.rule === "pharmacy_no_coverage") {
      const notice = "訪問日の保険の別を確認してください。登録がないため、訪問間隔を判定できません。";
      const options = d.coverage_options;
      if (!Array.isArray(options) || !options.length) return notice;
      const lines = [];
      for (const option of options) {
        const medical = spacing(option?.medical), care = spacing(option?.care);
        if (!medical || !care) return notice;
        let dates = "訪問間隔";
        if (options.length > 1) {
          if (!isDayValue(option.first) || !isDayValue(option.last) || option.first > option.last) return notice;
          dates = dayLabel(option.first);
          if (option.first !== option.last) dates += `〜${dayLabel(option.last)}`;
        }
        lines.push(`${dates}の目安は医療保険なら${medical}、介護保険なら${care}です。`);
      }
      return "訪問日の保険の別を確認してください。" + lines.join("");
    }
    // A revision may change both the unit and the value without renaming the finding.
    if (item.rule.startsWith("pharmacy_spacing_") && d.criterion != null) {
      const text = spacing(d.criterion);
      return text ? `${text}が目安です。` : "訪問の間隔と回数の目安を確認できません。";
    }
    // Older responses only identify the original spacing rules by name.
    switch (item.rule) {
      case "pharmacy_weekly_limit": return `${dayLabel(d.week)}からの週に期間内で${d.count}件 ・ 目安 ${d.limit}件`;
      case "pharmacy_spacing_medical_weekly": return "週1回までが目安です。";
      case "pharmacy_spacing_exception": return "週2回までが目安です。";
      case "pharmacy_spacing_care_six_days": case "pharmacy_spacing_six_days": return "6日以上の間隔が目安です。";
      default: return "";
    }
  },
  checkHelp(module) {return `${module.label}の回数と間隔は、期間内の予定と実施を対象に、訪問日ごとの保険の別や回数の例外に基づいて確認します。職員の週の回数と、医療保険の患者の週の回数は日曜〜土曜で数えます。保険が医療以外か未登録の患者に週ごとの目安を使うときは、月曜〜日曜で数えます。期間の端にかかる週は、期間内の訪問だけを数えます。月をまたぐ週は、期間を広げて確かめてください。`;},
  // The register section: prescriptions as rows that open to their edit form, newest first.
  registerProfile: true,
  showsCoverages: true,
  registerWork: ["prescriptions", "records", "reports"],
  registerParents: {receipts: "prescriptions", inquiries: "prescriptions"},
  patient(patientId, current, readPart = api, patient = null, readWork = readPart, entry = null) {
    const previsit = previsitReview(patientId, current, readPart);
    const timeline = drugTimeline(patientId, current, readPart);
    function prescriptionCard(read) {
      const defaults = rxDefaultsSection(patientId, current, read, patient);
      const card = rxHistory(patientId, current, () => {previsit.refresh(); timeline.refresh();}, read, defaults.historyChanged);
      card.append(defaults, pharmacyReceipts(patientId, current), pharmacyInquiries(patientId, current), pharmacyResiduals(patientId, current));
      card.dataset.registerSection = "prescriptions";
      return card;
    }
    const later = entry === "records" || entry === "reports";
    const prescriptions = later ? registerCard("処方", []) : prescriptionCard(readWork);
    if (later) {
      prescriptions.dataset.registerSection = "prescriptions";
      prescriptions.registerExpand = () => prescriptionCard(readPart);
    }
    const requirements = pharmacyRequirements(patientId, current, readPart);
    const coverage = coveragePeriods(patientId, current, requirements.refresh, readPart);
    coverage.dataset.registerSection = "coverage";
    const notes = pharmacyFollowup(patientId, current, previsit.refresh, readWork, true);
    const carePlans = pharmacyPlans(patientId, current, readPart);
    notes[0].dataset.registerSection = "records";
    notes[1].dataset.registerSection = "reports";
    carePlans.dataset.registerSection = "plans";
    const cooperation = coopPatientSection(patientId, current, readPart);
    return [previsit.node, prescriptions, timeline, pharmacyWishes(patientId, current),
      pharmacyProblems(patientId, current), cooperation, coverage, requirements.node, ...notes, carePlans];
  },
  stateReview: pharmacyStateReview,
  stateBrief: pharmacyStateBrief,
  deferBriefDigest,
  onsiteChecks: pharmacyOnsiteChecks,
  onsiteAssigned,
  handoff: pharmacyVisitHandoff,
  // The visit-sheet card: today's insurance first (unregistered stays unregistered), then the latest prescriptions.
  sheet(part, go) {
    const kindNames = {medical: "医療保険", care: "介護保険"};
    const nodes = [];
    if ("coverage" in part) {
      const coverage = part.coverage;
      const level = coverage && coverage.care_level ? `（${coverage.care_level}）` : "";
      nodes.push(el("p", coverage ? `保険: ${kindNames[coverage.kind] || coverage.kind}${level}` : "保険: 未登録", "hc-quiet"));
      const cert = coverage && certificationNote(coverage, part.coverage_on);
      if (cert) nodes.push(el("p", cert.text, cert.cls));
      if (part.billing?.no_claim) nodes.push(careHoldNote(part.billing));
      if (part.count_exception) nodes.push(el("p", "回数の例外: あり", "hc-caution"));
    }
    nodes.push(...coopSheetNodes(part));
    if (part.prescriptions.length) {
      const latest = part.prescriptions[0].issued_on;
      nodes.push(el("p", "取消しを除き、処方日の新しい順に3件まで表示します。", "hc-quiet"));
      for (const rx of part.prescriptions) nodes.push(rxSheetEntry(rx, rx.issued_on === latest));
    } else {
      nodes.push(el("p", "取消しを除く処方の登録はありません。", "hc-quiet"));
    }
    return card(part.label, nodes, {wide: true, actions: [go("prescriptions", "処方歴を開く")]});
  },
});
