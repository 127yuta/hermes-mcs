"use strict";
// Pharmacy module screens: prescription history in the patient register and on the visit sheet.
// Uses the core's el, api, hcPost and hc from homecare.js; routes live under api/hc/pharmacy/.
// Occupation-specific error wording lives here, not in the core screen.
Object.assign(HC_ERRORS, {
  already_provided: "提供の記録があります。提供日と方法を読み直してください。",
  already_confirmed: "すでに確定済みです。最新の記録を確認してください。",
  not_confirmed: "まだ確定していません。最新の記録を確認してください。",
  already_ended: "この期間はすでに終わっています。",
  pharmacist_required: "この確定は薬剤師が行います。薬剤師の資格のある職員でやり直してください。",
  prescription_voided: "取り消し済みの処方は直せません。先に取消しを戻してください。",
  copy_not_allowed: "この処方から別の患者へは写せません。取り消した理由を確認してください。",
  not_voided: "この処方の取消しはすでに戻されています。最新の処方を確認してください。",
  source_merged: "この処方元はすでに別の処方元にまとめられています。まとめ先を選んでください。",
});
function pharmacyFollowup(patientId, current, changed, readPart = api) {
  const readRecords = () => readPart("hc/pharmacy/visit-records", {patient_id: patientId});
  const reports = pharmacyReports(patientId, current, readRecords, readPart);
  const visitRecords = pharmacyVisitRecords(patientId, current, readRecords, () => {
    changed?.();
    reports.refresh();
  });
  return [visitRecords, reports.node];
}
const EPISODE_TAB = {
  key: "pharmacy.episode", label: "訪問記録",
  render: (patientId, current) => el("div", null, "cards hc-episode", pharmacyFollowup(patientId, current)),
};
hcScreens.register(EPISODE_TAB.key, {
  label: EPISODE_TAB.label, order: 45, nav: true,
  available: () => hc.enabled && Boolean(hc.meta?.modules?.some(m => m.name === "pharmacy")),
  listKind: "hc", usesPatientSheet: true,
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

// A patient name that opens the register at one section. Rows outside the chosen patient range say so
// and offer switching the range to 全体 before opening, through the same scoped opener as the cooperation screen.
function pharmacyPatientOpen(patientId, section) {
  return () => setScreen("patients", {patient: patientId, tab: "edit", section});
}
function pharmacyPatientCell(row, section = "prescriptions") {
  const cell = el("td");
  const label = ledgerPatient(row.patient_id)?.name || row.name || `患者ID ${row.patient_id}`;
  cell.append(...coopScopedOpen(label, scopeAllowsPatient(row.patient_id), pharmacyPatientOpen(row.patient_id, section)));
  return cell;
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
function holidayPrepCard(current) {
  const box = el("div");
  const start = officeDayInput(siteToday(), "期間の開始日");
  const endDay = new Date(Date.now() + 15 * 86400e3).toISOString().slice(0, 10);
  const end = officeDayInput(endDay, "期間の終了日");
  const show = el("button", "期間を表示", "button", {type: "submit"});
  const form = el("form", null, "hc-inline pharmacy-period");
  form.append(el("span", "休みの期間", "hc-quiet"), start, el("span", "〜", "hc-quiet"), end, show);
  let turn = 0;
  const load = async () => {
    if (!start.value || !end.value || start.value > end.value) {
      box.replaceChildren(el("p", "期間の開始日と終了日を確かめてください。", "state-note"));
      return;
    }
    const now = ++turn;
    box.replaceChildren(el("p", "休日準備を読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const {prep} = await api("hc/pharmacy/holiday-prep", {start: start.value, end: end.value});
      if (turn !== now || !current() || !box.isConnected) return;
      if (!prep || prep.start !== start.value || prep.end !== end.value || !Array.isArray(prep.patients)) {
        box.replaceChildren(readProblem("休日準備を読み込めませんでした。", null, load));
        return;
      }
      const rows = rowTable(["患者", "次回処方の見込み", "期間内の予定"], {label: "休日準備"});
      for (const row of prep.patients) {
        const line = el("tr");
        const basis = row.adjusted || row.expected;
        const expected = el("td");
        expected.append(el("span", longDay(basis)),
          row.adjusted ? el("small", `計算 ${dayLabel(row.expected)}${row.label ? `・${row.label}` : ""}`, "hc-quiet") : "");
        const visits = (row.visits_in_period || []).map(visit => `${dayLabel(visit.visit_date)}${visit.start_time ? " " + visit.start_time : ""}`).join("、");
        line.append(pharmacyPatientCell(row), expected, el("td", visits || "期間内の訪問予定なし", visits ? null : "hc-quiet"));
        rows.body.append(line);
      }
      if (!prep.patients.length) rows.body.append(emptyRow("この期間に見込み日が来る患者はいません。", 3));
      box.replaceChildren(rows.table);
    } catch (error) {
      if (turn !== now || !current() || !box.isConnected) return;
      box.replaceChildren(readProblem("休日準備を読み込めませんでした。", error, load));
    }
  };
  form.onsubmit = event => {event.preventDefault(); load();};
  load();
  return card("休日準備", [
    el("p", "休みの間に次回処方の見込み日が来る患者です。見込み日は服用期間からの計算で、予約日とは異なります。前倒しの依頼や訪問の調整は人が行います。", "hc-note"),
    form, box], {wide: true});
}
function missingStartsCard(current) {
  const part = pharmacyPart("服用開始の未入力", current,
    () => api("hc/pharmacy/missing-starts"),
    (data, reload) => {
      const rows = rowTable(["患者", "処方日", "処方"], {label: "服用開始の未入力"});
      for (const row of data.items || []) {
        const line = el("tr");
        const open = el("button", `処方ID ${row.prescription_id}`, "text-button", {type: "button"});
        open.onclick = pharmacyPatientOpen(row.patient_id, "prescriptions");
        line.append(pharmacyPatientCell(row), el("td", row.issued_on ? dayLabel(row.issued_on) : "—"));
        const third = el("td"); third.append(open);
        line.append(third);
        rows.body.append(line);
      }
      if (!(data.items || []).length) rows.body.append(emptyRow("服用開始日の未入力はありません。", 3));
      return el("div", null, "", el("p", "服用開始日が入っていない有効な処方です。処方を開いて開始日を確かめてください。200件まで表示します。", "hc-note"), rows.table);
    });
  return card("服用開始の未入力", [part.box], {wide: true});
}
function usageReviewCard(current) {
  const part = pharmacyPart("用法の確認", current,
    () => api("hc/pharmacy/usage-review"),
    (data, reload) => {
      const rows = rowTable(["患者", "処方・行", "用法の記載", "規則の読み取り"], {label: "用法の確認"});
      for (const row of data.items || []) {
        const line = el("tr");
        const open = el("button", `処方ID ${row.prescription_id}・${row.position}行目`, "text-button", {type: "button"});
        open.onclick = pharmacyPatientOpen(row.patient_id, "prescriptions");
        const place = el("td"); place.append(open);
        const read = row.read || {};
        const bits = [];
        if (read.line_kind) bits.push(RX_LINE_KINDS[read.line_kind] || read.line_kind);
        if (read.per_day) bits.push(`1日${read.per_day}回`);
        if (read.timings?.length) bits.push(read.timings.map(key => RX_TIMINGS[key] || key).join("・"));
        const verdict = el("td");
        verdict.append(el("span", bits.join("・") || "読み取れません", row.readable ? "hc-quiet" : "visit-caution"));
        line.append(pharmacyPatientCell(row), place, el("td", row.usage || "—"), verdict);
        rows.body.append(line);
      }
      if (!(data.items || []).length) rows.body.append(emptyRow("区分が未設定の用法はありません。", 4));
      return el("div", null, "",
        el("p", "区分が未設定のままの用法です。読み取りは決まった規則によるもので、保存はしません。内容は処方の編集で確かめてください。200件まで表示します。", "hc-note"),
        rows.table);
    });
  return card("用法の確認", [part.box], {wide: true});
}
function showPharmacyOfficeScreen() {
  const current = hcScreen(); markPatient(null);
  shell.heading("薬局の確認", "事業所全体");
  const page = el("div");
  if (hc.scope !== "all") page.append(el("p", "この画面は事業所全体の記録です。選んだ患者の範囲の外の行は「全体に切り替えて開く」から開けます。", "hc-note"));
  page.append(holidayPrepCard(current), missingStartsCard(current), usageReviewCard(current));
  hcMain(page);
}
hcScreens.register("pharmacy.office", {
  label: "薬局の確認", order: 47, nav: true,
  available: () => hc.enabled && Boolean(hc.meta?.modules?.some(m => m.name === "pharmacy")),
  listKind: "none", show: () => showPharmacyOfficeScreen()
});

// Independent register reads. An unavailable part must not turn into an empty list or erase a sibling draft.
function pharmacyPart(title, current, read, render) {
  const box = el("div", null, "pharmacy-part");
  let generation = 0;
  async function load(focus) {
    if (preserveEditors(box, reload, title)) return;
    const turn = ++generation;
    box.replaceChildren(el("p", `${title}を読み込んでいます…`, "state-note"));
    try {
      const data = await read();
      if (!current() || turn !== generation) return;
      box.replaceChildren(render(data, reload));
    } catch (error) {
      if (!current() || turn !== generation) return;
      box.replaceChildren(readProblem(`${title}を読み込めませんでした。`, error, reload));
    }
    if (focus && box.isConnected) {
      box.tabIndex = -1;
      box.focus({preventScroll: true});
      box.scrollIntoView({block: "nearest"});
    }
  }
  const reload = () => load(true);
  load(false);
  return {box, refresh: () => load(false)};
}

hc.modules.pharmacy = {
  get patientTab() {return hc.mode === EPISODE_TAB.key ? EPISODE_TAB : null;},
  accompany: "pharmacy/external-visit.accompany",
  // The register section: prescriptions as rows that open to their edit form, newest first.
  patient(patientId, current, readPart = api) {
    const previsit = previsitReview(patientId, current, readPart);
    const prescriptions = rxHistory(patientId, current, previsit.refresh, readPart);
    prescriptions.dataset.registerSection = "prescriptions";
    const requirements = pharmacyRequirements(patientId, current, readPart);
    const coverage = coveragePeriods(patientId, current, requirements.refresh, readPart);
    const notes = pharmacyFollowup(patientId, current, previsit.refresh, readPart);
    const carePlans = pharmacyPlans(patientId, current, readPart);
    const cooperation = coopPatientSection(patientId, current, readPart);
    return [previsit.node, prescriptions, cooperation, coverage, requirements.node, ...notes, carePlans];
  },
  // The visit-sheet card: today's insurance first (unregistered stays unregistered), then the latest prescriptions.
  sheet(part, go) {
    const kindNames = {medical: "医療保険", care: "介護保険"};
    const nodes = [];
    if ("coverage" in part) {
      const coverage = part.coverage;
      const level = coverage && coverage.care_level ? `（${coverage.care_level}）` : "";
      nodes.push(el("p", coverage ? `保険: ${kindNames[coverage.kind] || coverage.kind}${level}` : "保険: 未登録", "hc-quiet"));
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
};
