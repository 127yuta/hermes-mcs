"use strict";
// #930. Day totals describe confirmed administrations, never prescriptions, reports or a dose limit.
const SYMPTOM_KIND = {observation: "観察", instruction: "頓用の指示", use: "実使用", assessment: "再評価", mention: "薬の記載"};
const SYMPTOM_REASON = {stale: "提案・処方を再確認", instruction: "指示のみ・実使用未確認", quote: "引用", reported: "伝聞", unused: "未使用", unknown: "実使用未確認",
  undated: "使用日不明", unidentified: "薬剤不明", not_prn: "頓用以外", mention: "使用を確認できない記載"};
const SYMPTOM_SOURCE = {post: "投稿", prescription: "処方", record: "確定訪問記録", outcome: "提案後の記録"};
const SYMPTOM_ITEM = {pain: "痛み", sleep: "睡眠", excretion: "排泄", condition_change: "状態変化", observation: "症状・観察",
  adherence: "服薬状況", medication: "薬の記載"};
const symptomKind = row => row.kind === "use" && row.excluded ? "使用の記載" : SYMPTOM_KIND[row.kind];
function symptomWhen(row) {
  if (!row.observed_at) return (row.source === "record" ? "訪問日 " : "記録日 ") + row.day + "（事象日不明）";
  return row.observed_at.replace("T", " ") + (row.precision === "day" && row.kind !== "instruction" ? "（時刻不明）" : "");
}
const symptomMeasure = row => [SYMPTOM_ITEM[row.item] || row.item, row.scale, row.value, row.unit,
  ...(row.values || []).map(v => [v.value, v.unit].filter(Boolean).join(" "))].filter(v => v != null && v !== "").join(" ");

function symptomCoverage(data) {
  const c = data.coverage, count = n => n == null ? "不明" : n + "件";
  const state = {missing: "投稿は未取得", partial: "一部に未取得・未解析あり", ok: "取得範囲内"}[c.state];
  return el("p", [data.from + " 〜 " + data.to, state, "投稿の最終取得 " + (c.as_of ? fmt(c.as_of) : "不明"),
    "未解析の投稿 " + count(c.pending), "未解析の添付 " + count(c.attachments)].join("　"), "hc-quiet");
}

function symptomSummary(data, rows, day) {
  const actual = rows.filter(r => r.kind === "use" && !r.excluded), days = new Map(), reasons = new Map();
  for (const row of actual) days.set(row.day, (days.get(row.day) || 0) + 1);
  for (const {excluded, review_needed} of rows) {
    if (excluded && !review_needed) reasons.set(excluded, (reasons.get(excluded) || 0) + 1);
  }
  const counts = [...days].map(([when, n]) => when + "　" + n + "回");
  const excluded = [...reasons].map(([key, n]) => SYMPTOM_REASON[key] + " " + n + "件");
  const timed = actual.filter(r => r.precision === "minute").length;
  const datesOnly = actual.filter(r => r.precision === "day").length;
  // A direct non-use is evidence for that observation only, never the entire day or period.
  const total = !data.uses_available ? "実使用の記録は未取得" :
    actual.length ? "確認した頓用の実使用 " + actual.length + "回" : "頓用の実使用は未確認";
  const heading = (day ? day + "　" : "期間全体　") + total;
  return el("div", null, "symptom-summary", {role: "status"},
    el("div", null, "symptom-summary-head", el("strong", heading),
      datesOnly ? el("span", "時刻まで確認 " + timed + "回 ・ 日付のみ " + datesOnly + "回", "hc-quiet") : null),
    !day && counts.length ? el("p", counts.join(" ／ ")) : null,
    excluded.length ? el("p", "回数に含めない記録　" + excluded.join("、"), "hc-quiet") : null);
}

function symptomLink(row, uses, data) {
  if (row.excluded === "stale") return row.use_id ? "元の使用記録 " + row.use_id + "・要再確認" : "";
  if (row.invalid_use) return "元の使用は訂正済み・再確認が必要";
  if (!row.use_id) return row.kind === "assessment" ? "対象の使用回は不明" : "";
  const link = uses.get(row.use_id);
  const observed = link?.observed_at || row.use_observed_at;
  const when = observed ? symptomWhen({observed_at: observed, precision: link?.precision || row.use_precision}) : "日時不明";
  const day = observed?.slice(0, 10), version = link?.version || row.use_version;
  const outside = day && (day < data.from || day > data.to);
  const words = ["使用記録 " + row.use_id, version && "第" + version + "版", outside && "期間外・回数外"];
  return "対象の使用 " + when + "（" + words.filter(Boolean).join(" ・ ") + "）";
}

function symptomEvents(data, rows, read) {
  const {table, body} = rowTable(["事象日時・区分", "内容と根拠"], {label: "観察、指示、実使用、再評価"});
  const uses = new Map(data.items.filter(r => r.kind === "use" && !r.excluded).map(r => [r.outcome_id, r]));
  for (const row of rows) {
    const detail = el("div", null, "previsit-lines");
    const tied = symptomLink(row, uses, data);
    const heading = [row.drug_name, row.route, symptomMeasure(row), (row.kind === "assessment" || row.excluded === "stale") && outcomeResult(row),
      row.kind === "assessment" && !row.value && "値の記録なし",
      row.kind === "use" && !row.excluded && "使用記録 " + row.outcome_id, tied].filter(Boolean);
    if (heading.length) detail.append(el("strong", heading.join(" ・ ")));
    detail.append(el("p", row.text || "用法を読み取れません"));
    if (row.excluded === "stale") detail.append(el("p", outcomeOldBasis(row), "state-note"));
    const origin = [SYMPTOM_SOURCE[row.source], row.excluded === "stale" && "記録 " + row.outcome_id, row.informant, row.version && "第" + row.version + "版",
      row.recorded_at && "記録 " + fmt(row.recorded_at), row.observed_from && row.observed_from + "から",
      row.certainty === "inferred" && "推定", row.state_label, row.source_label];
    detail.append(el("p", origin.filter(Boolean).join(" ・ "), "hc-quiet"),
      el("div", null, "symptom-row-actions",
        pharmacyEvidence("元の記録", () => read.original(row), read.reload),
        uses.has(row.outcome_id) && canConfirmClinical() && rxProfession() ?
          proposalOutcomes({patient_id: data.patient_id, inquiry_id: row.inquiry_id, version: row.inquiry_version}, row, read.valid, read.saved) : null));
    const reason = row.review_needed && row.excluded === "quote" ? "引用元の使用回を未特定" : SYMPTOM_REASON[row.excluded];
    const nonuse = row.kind === "use" && row.excluded === "unused" && row.source_kind === "direct" &&
      row.line_kind === "prn" && row.observed_at && row.drug_name && !row.review_needed;
    const title = el("div", null, "previsit-lines", el("span", symptomWhen(row)),
      el("strong", nonuse ? "この記録で未使用を確認" : symptomKind(row)),
      row.excluded ? el("span", nonuse ? "回数外" : reason + "・回数外", "hc-quiet") : null);
    body.append(plainRow([title, detail], {rowHeader: true}));
  }
  return rows.length ? table : el("p", "この範囲で表示できる記録はありません。", "hc-quiet");
}

// Reuse the prescription axis, bands and bars. This view only needs their non-interactive marks.
// The full text of every mark is available below the graph, including marks too narrow for labels.
function symptomAxis(view) {
  const span = dtDays(view.from, view.to);
  if (span > 14) return dtMonths(view);
  const axis = el("div", null, "dt-track dt-months");
  for (let i = 0; i < span; i++) {
    const day = shiftDay(view.from, i);
    const tick = el("span", day.slice(5).replace("-", "/"), "dt-month");
    dtPlace(tick, view, day, day);
    axis.append(tick);
  }
  return axis;
}

function symptomPlot(data, rows, key) {
  const view = {data: data.timeline, from: data.from, to: data.to, printing: true,
    byId: new Map(data.timeline.prescriptions.map(rx => [rx.prescription_id, rx]))};
  const grid = el("table", null, "dt-grid", {"aria-hidden": "true"});
  grid.style.setProperty("--days", String(dtDays(view.from, view.to)));
  const body = el("tbody");
  grid.append(el("thead", null, "", el("tr", null, "", el("th", "処方と経過"), el("th", null, "", symptomAxis(view)))), body);
  const track = (title, lanes = 1, named = false) => {
    const axis = el("div", null, "dt-track");
    axis.style.setProperty("--lanes", String(lanes));
    dtBands(view, axis, {named});
    body.append(el("tr", null, named ? "dt-context" : "dt-row", el("th", title), el("td", null, "", axis)));
    return axis;
  };
  const table = rowTable(["薬・不在", "処方上の期間と空白"], {label: "年表の処方と不在"});
  const text = (name, label) => table.body.append(plainRow([name, label], {rowHeader: true}));
  if (view.data.absences.length) track("不在", 1, true);
  for (const a of view.data.absences) text(ABSENCE_KINDS[a.kind] || a.kind, a.started_on + " 〜 " + (a.ended_on || "終了日不明"));
  for (const course of view.data.rows) {
    if (key && key !== course.key) continue;
    const axis = track(course.name, course.lanes);
    for (const bar of course.items) {
      axis.append(...dtBar(view, course, bar));
      text(course.name, dtItemName(view, course, bar));
    }
    for (const gap of course.gaps) {
      axis.append(...dtGap(view, course, gap));
      text(course.name, dtGapLabel(gap));
    }
  }
  const series = new Map();
  for (const row of rows) {
    if (row.excluded || !row.observed_at) continue;
    const units = (row.values || []).flatMap(v => [v.unit, v.key === "scale" && v.value]);
    const label = [symptomKind(row), row.drug_name, row.route, SYMPTOM_ITEM[row.item] || row.item,
      row.scale, row.unit, ...units].filter(Boolean).join(" ・ ");
    if (!series.has(label)) series.set(label, new Map());
    const days = series.get(label);
    days.set(row.day, (days.get(row.day) || 0) + 1);
  }
  for (const [label, days] of series) {
    const axis = track(label);
    for (const [day, count] of days) {
      const mark = el("span", String(count), "dt-fill dt-bar dt-point");
      dtPlace(mark, view, day, day);
      axis.append(mark);
    }
  }
  return el("details", null, "hc-details", {open: !!globalThis.matchMedia?.("(min-width: 900px)")?.matches},
    el("summary", "薬の年表と症状を見比べる"),
    el("p", "棒は処方上の期間です。実使用と観察、再評価の印は各日の記録数を示します。", "hc-quiet"),
    el("div", null, "dt-scroll", {role: "region", tabIndex: 0, "aria-label": "年表。下の表に同じ内容があります"}, grid),
    table.body.children.length ? table.table : null);
}

function pharmacySymptoms(patient, current) {
  let period = {}, drug = "", day = "", same = careScopeGuard(), resume = null;
  const panel = pharmacyReadPanel(patient, "症状と頓用", async (reload, valid, summary, readOriginal) => {
    const targetResume = resume;
    resume = null;
    if (!same()) {period = {}; drug = day = ""; same = careScopeGuard();}
    const saved = outcomeTimelineSave(patient, summary, valid, reload);
    const query = {patient, ...period}, data = await api("hc/pharmacy/symptoms", query);
    if (!valid() || data.patient_id !== patient || !data.timeline || !Array.isArray(data.items) ||
      (period.from && (period.from !== data.from || period.to !== data.to)) ||
      data.items.some(r => r.patient_id != null && r.patient_id !== patient)) throw new Error(WRITE_GUARD_MOVED);
    saved.compare(data.outcome_revision);
    if (!valid()) return;
    period = {from: data.from, to: data.to};
    const box = el("section", null, "previsit-lines symptom-comparison"), result = el("div", null, "previsit-lines");
    const original = async row => {
      const value = await readOriginal("hc/pharmacy/symptoms", {...period, detail: row.reference});
      if (!valid() || value.patient_id !== patient || value.reference !== row.reference) return null;
      return el("p", value.text || "用法を読み取れません");
    };
    const source = {original, reload, valid, saved};
    const drugs = new Map(data.timeline.rows.map(r => [r.key, r.name]));
    for (const r of data.items) if (r.drug_key && !drugs.has(r.drug_key)) drugs.set(r.drug_key, r.drug_name);
    if (!drugs.has(drug)) drug = "";
    const dates = [...new Set(data.items.map(r => r.day))];
    if (!dates.includes(day)) day = "";
    const from = el("input", null, "", {type: "date", value: data.from, required: true});
    const to = el("input", null, "", {type: "date", value: data.to, required: true});
    const pick = el("select", null, "", new Option("すべての薬", ""), ...[...drugs].map(([k, name]) => new Option(name, k)));
    const date = el("select", null, "", new Option("期間全体", ""), ...dates.map(d => new Option(d, d)));
    pick.value = drug; date.value = day;
    const field = (title, input) => el("label", null, "hc-field", el("span", title), input);
    const error = el("p", "", "state-note", {role: "status"});
    const clearError = () => {error.textContent = ""; error.replaceChildren();};
    const showBlocked = () => {
      const back = el("button", "未保存の入力に戻る", "text-button", {type: "button",
        onclick: () => {if (valid()) focusChangedEditor(editingControls(box));}});
      error.textContent = "";
      error.replaceChildren("未保存の入力があります。保存するか、入力を取り消してから条件を変更してください。", " ", back);
    };
    const submitPeriod = el("button", "この期間を表示", "button", {type: "submit"});
    submitPeriod.dataset.symptomControl = "period";
    const form = el("form", null, "symptom-period", {autocomplete: "off"}, field("開始日", from), field("終了日", to), submitPeriod);
    from.addEventListener("input", clearError);
    to.addEventListener("input", clearError);
    form.onsubmit = event => {
      event.preventDefault();
      if (!valid()) return;
      if (hasEditors(box)) {showBlocked(); return;}
      if (!from.value || !to.value || to.value < from.value || dtDays(from.value, to.value) > 731) {
        error.textContent = "開始日から終了日までを731日以内で指定してください。"; from.focus(); return;
      }
      clearError();
      if (panel.contains(document.activeElement)) summary.focus({preventScroll: true});
      period = {from: from.value, to: to.value};
      resume = "period";
      reload();
    };
    const clearFilter = el("button", "絞り込みを解除", "text-button", {type: "button", hidden: true});
    const draw = () => {
      if (!valid()) return;
      if (hasEditors(box)) {pick.value = drug; date.value = day; showBlocked(); return;}
      clearError();
      drug = pick.value; day = date.value;
      clearFilter.hidden = !drug && !day;
      const rows = data.items.filter(r => !drug || r.drug_key === drug || (!r.drug_key && r.kind === "observation"));
      const plot = symptomPlot(data, rows, drug);
      const selected = rows.filter(r => !day || r.day === day);
      const review = selected.filter(r => r.review_needed);
      const dated = selected.filter(r => !r.review_needed && r.observed_at);
      const unknown = selected.filter(r => !r.review_needed && !r.observed_at);
      const events = el("div", null, "previsit-lines");
      if (dated.length || !selected.length) events.append(symptomEvents(data, dated, source));
      if (unknown.length) events.append(el("h4", "事象日が不明の記録"), symptomEvents(data, unknown, source));
      result.replaceChildren(symptomSummary(data, selected, day));
      if (drug && data.items.some(r => r.excluded === "stale" && (!day || r.day === day))) {
        result.append(el("p", "今の処方に対応しない記録があります。「すべての薬」で確認してください。", "state-note"));
      }
      if (review.length) result.append(el("details", null, "hc-details symptom-review", el("summary", "要確認 " + review.length + "件・回数外"),
        symptomEvents(data, review, source)));
      result.append(...(plot.open ? [plot, events] : [events, plot]));
    };
    clearFilter.onclick = () => {
      if (!valid()) return;
      if (hasEditors(box)) {showBlocked(); return;}
      pick.value = ""; date.value = "";
      draw();
      pick.focus?.();
    };
    pick.onchange = date.onchange = draw;
    box.append(el("header", null, "symptom-head", rxPatientHeading(patient), symptomCoverage(data)),
      el("div", null, "symptom-controls", form,
        el("div", null, "symptom-filters", field("対象薬", pick), field("集計と明細の日付", date), clearFilter)),
      error,
      el("p", "事象日時順（日本時間）。事象日不明は記録日か訪問日に併記します。年表は期間全体を示します。", "hc-quiet"), result);
    draw();
    box.afterMount = () => {
      if (!valid() || !box.isConnected || !targetResume) return;
      const follow = panel.contains(document.activeElement) || document.activeElement === document.body;
      if (!follow) return;
      if (targetResume === "period") {
        (box.querySelector('[data-symptom-control="period"]') || summary).focus?.({preventScroll: true});
      }
    };
    return box;
  }, {current, className: "hc-details"});
  const resetActor = panel.refreshActorRead;
  panel.refreshActorRead = panel.refreshActor = () => {
    resume = null;
    resetActor();
  };
  return panel;
}
