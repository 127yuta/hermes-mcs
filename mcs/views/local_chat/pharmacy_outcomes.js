"use strict";
// The proposal, its prescription lines and the pharmacist's assessments are separate records.
const OUTCOME_LABEL = {scope: "反映範囲", use: "実施確認", assessment: "再評価"};
const OUTCOME_RESULT = {
  scope: {included: "反映", excluded: "未反映", unknown: "反映不明"},
  use: {used: "実施確認", unused: "未実施", unknown: "実施不明"},
  assessment: {better: "改善", same: "不変", worse: "悪化", uncertain: "評価困難"}
};
const OUTCOME_SOURCE = {direct: "直接確認", reported: "伝聞", quote: "引用", unknown: "不明"};
const outcomeLive = event => !event.replaced_by && !event.stale;
const outcomeIsRecord = row => Boolean(row && row.record_id != null && row.inquiry_id == null);
const outcomeLineKey = line => line.prescription_id ? line.prescription_id + ":" + line.position :
  (line.record_id != null && line.drug_name ? "drug:" + line.drug_name : "");
const outcomeLineName = line => [line.drug_name || "対象薬の記載なし",
  line.prescription_id && `処方${line.prescription_id}・${line.position}行目`, line.dose, line.usage].filter(Boolean).join("　");
const outcomeCaption = row => outcomeIsRecord(row) ?
  `訪問記録${row.record_id}・${row.visit_date || ""}${row.summary ? "　" + row.summary : ""}` :
  `提案${row.inquiry_id}・${row.sent_at.replace("T", " ")}　${row.target_drug || row.content}`;

function outcomeResult(event) {
  if (event.result === "used" && event.source_kind !== "direct") return "実施の記載（" + OUTCOME_SOURCE[event.source_kind] + "）";
  return OUTCOME_RESULT[event.kind][event.result];
}

function outcomeOldBasis(row) {
  if (outcomeIsRecord(row)) {
    return ["訪問記録が訂正されました。記録時の内容を確認してください。",
      "訪問記録 " + row.record_id + "・第" + row.record_version + "版",
      row.prescription_id && "処方 " + row.prescription_id + "・" + row.position + "行目"].filter(Boolean).join("　");
  }
  return ["提案または処方が変わりました。記録時の内容を確認してください。",
    "提案 " + row.inquiry_id + "・第" + row.inquiry_version + "版",
    row.prescription_id && "処方 " + row.prescription_id + "・" + row.position + "行目",
    row.target_version && "対象処方 第" + row.target_version + "版",
    row.reflection_version && "反映先 第" + row.reflection_version + "版"].filter(Boolean).join("　");
}

// Register before either GET. A new read retires the in-flight generation even without a rendered row.
function outcomeTimelineSave(patient, summary, valid, reload) {
  const panel = summary.parentNode;
  const peers = () => Array.from(panel.parentNode?.children || []).filter(other => other !== panel && other.refreshOutcome);
  let revision = null;
  const mismatch = "使用・再評価の記録が変わりました。両方の表示を更新してから確認してください。";
  panel.refreshOutcome = (id, action, otherRevision) => {
    if (id !== patient || !reload.ownsPanel()) return;
    if (action === "denied") {panel.refreshActorRead(); return;}
    if (action === "compare") {
      if (!revision || revision === otherRevision) return;
      revision = null;
      reload.hold(mismatch);
      return true;
    }
    revision = null;
    if (preserveEditors(panel.querySelector(".pharmacy-evidence"), reload, summary.textContent) || !valid()) return;
    // Each panel renders or reports its own failure. Never hold a save open for another pending read.
    void reload();
  };
  reload.onAccessLost = () => {
    for (const peer of peers()) peer.refreshOutcome(patient, "denied");
  };
  const saved = () => {
    if (!valid()) return;
    summary.focus();
    for (const owner of [panel, ...peers()]) owner.refreshOutcome(patient);
  };
  saved.compare = value => {
    if (!value || !valid()) return;
    revision = value;
    if (peers().some(peer => peer.refreshOutcome(patient, "compare", value))) {
      revision = null;
      reload.hold(mismatch);
    }
  };
  return Object.assign(saved, {onDenied: reload.onDenied, onReadBack: saved});
}

function proposalOutcomes(row, use = null, current = () => true, saved = null) {
  const panel = proposalOutcomeList(row.patient_id, current, null, {...row, use, saved});
  if (saved?.onDenied) panel.onReferenceInvalid = saved.onDenied;
  return panel;
}

function recordOutcomes(record, current = () => true, saved = null) {
  return proposalOutcomes({patient_id: record.patient_id, record_id: record.record_id, version: record.version,
    source_kind: "visit_record"}, null, current, saved);
}

function recordOutcomeList(patient, current, plans = null) {
  return proposalOutcomeList(patient, current, plans, {source: "record"});
}

function proposalOutcomeList(patient, current, plans = null, original = null) {
  const recordList = original?.source === "record" && original.record_id == null;
  const singleOriginal = original && !recordList ? original : null;
  const isRecord = recordList || outcomeIsRecord(singleOriginal);
  const requested = singleOriginal?.use;
  const title = requested ? "この使用回の再評価" : singleOriginal ?
    (isRecord ? "この訪問記録の介入（実施確認・再評価）" :
      singleOriginal.caption ? singleOriginal.caption + "　実施確認・再評価" : "この提案の実施確認・再評価") :
    recordList ? "訪問記録の介入（実施確認・再評価）" :
      plans ? "提案の再評価（確認予定・申し送り）" : "実施確認・再評価";
  let filter = singleOriginal || plans ? "all" : "pending";
  let returnTo = null;
  const panel = pharmacyReadPanel(patient, title, async (reload, active, summary) => {
    const resume = returnTo;
    returnTo = null;
    const pharmacist = rxProfession(), resident = hc.resident;
    const valid = () => active() && pharmacist === rxProfession() && resident === hc.resident;
    valid.ownsWrite = active.ownsWrite;
    const query = {patient, filter};
    if (recordList) query.source = "record";
    else if (singleOriginal) {
      if (isRecord) query.record = singleOriginal.record_id;
      else query.id = singleOriginal.inquiry_id;
    }
    if (plans) query.planned = "previsit";
    if (plans?.length) query.carryovers = plans.join(",");
    const fetchPage = async offset => {
      const data = await api("hc/pharmacy/outcomes", {...query, offset});
      if (!valid() || !Array.isArray(data.items) || !Array.isArray(data.plans) ||
          data.plans.some(plan => plan.patient_id !== patient) ||
          data.items.some(row => row.patient_id !== patient || !Array.isArray(row.history) ||
            (isRecord ? (row.history.some(event => event.patient_id !== patient || event.record_id !== row.record_id) ||
              (singleOriginal && (singleOriginal.record_id !== row.record_id || singleOriginal.version !== row.record_version))) :
              (row.history.some(event => event.patient_id !== patient || event.inquiry_id !== row.inquiry_id) ||
                (singleOriginal && (singleOriginal.inquiry_id !== row.inquiry_id || singleOriginal.version !== row.inquiry_version)))))) {
        throw new Error(isRecord ? "患者と訪問記録の版を照合できません。訪問記録を開き直してください。" :
          "患者と提案の版を照合できません。提案を開き直してください。");
      }
      return data;
    };
    const data = await fetchPage(0);
    const list = el("div"), box = el("div", null, "care-reviews");
    if (!singleOriginal) {
      const filterChoices = {pending: "未評価",
        ...(!isRecord ? {answered: "回答あり・反映未確認"} : {}),
        worse: "悪化の記録あり", undated: "確認予定日なし",
        ...(!plans ? {unplanned: "未確認の申し送りなし", withdrawn: "取消済み"} : {}), all: "すべて"};
      const filterField = field(["filter", "再評価の絞り込み", "select", filterChoices], filter, "outcomes");
      const select = filterField.querySelector("select");
      select.onchange = () => {
        const next = select.value;
        select.value = filter;
        leaveEditors(panel, async () => {
          filter = next;
          await reload();
          if (panel.isConnected && panel.open) panel.querySelector("select")?.focus();
        }, {current: valid});
      };
      box.append(el("div", null, "work-fields", filterField),
        el("p", `${isRecord ? "確定訪問記録" : "提案"} ${data.count}件`, "hc-quiet", {role: "status"}));
    }
    if (!data.items.length) box.append(el("p", singleOriginal ?
      (isRecord ? "確定済みの訪問記録を照合できません。記録を開き直してください。" : "提案を照合できません。提案を開き直してください。") :
      (isRecord ? "該当する訪問記録の介入はありません。" : "該当する提案はありません。"), "hc-quiet"));
    const refresh = async (record, roundAnchor = null) => {
      if (!valid()) return;
      if (record) await singleOriginal?.saved?.();
      else singleOriginal?.saved?.onReadBack?.();
      if (!valid() || preserveEditors(box, reload, title)) return;
      if (roundAnchor) {
        returnTo = roundAnchor;
        summary.focus();
      }
      await reload();
    };
    const actions = {reload, resume, saved: refresh};
    if (singleOriginal?.saved?.onReadBack) reload.onReadBack = () => refresh();
    const render = row => {
      if (!requested) return outcomeEntry(row, data.plans, valid, actions, !!singleOriginal, null, singleOriginal?.fromProblem);
      const anchorKey = outcomeIsRecord(row) ? "record_id" : "inquiry_id";
      const use = row.history.find(e => outcomeLive(e) && e.kind === "use" && e.result === "used" && e.source_kind === "direct" &&
        ["patient_id", anchorKey, "outcome_id", "version", "prescription_id", "position"].every(key => e[key] === requested[key]));
      if (!use) return el("p", "使用の記録が変わりました。画面を更新して使用回を選び直してください。", "state-note");
      const history = row.history.filter(e => e.kind === "scope"
        ? use.prescription_id && e.prescription_id === use.prescription_id && e.position === use.position
        : e === use || e.use_id === use.outcome_id && outcomeLineKey(e) === outcomeLineKey(use));
      return outcomeEntry({...row, history}, data.plans, valid, actions, true, use, singleOriginal?.fromProblem);
    };
    box.append(list, historyPages(list, data, render, fetchPage, "さらに表示", valid, reload));
    return box;
  }, {current, className: "care-history"});
  return panel;
}

function outcomeProgress(row) {
  const current = row.history.filter(outcomeLive);
  const uses = current.filter(e => e.kind === "use"), reviews = current.filter(e => e.kind === "assessment");
  // Repeated direct uses and PRN doses need an explicit link, even across midnight.
  const separate = new Set(row.lines.filter(line => line.line_kind === "prn").map(outcomeLineKey));
  const direct = uses.filter(e => e.result === "used" && e.source_kind === "direct");
  const seen = new Set(), individual = new Map();
  const byId = new Map(direct.map(use => [use.outcome_id, outcomeLineKey(use)]));
  const matchesUse = event => byId.get(event.use_id) === outcomeLineKey(event);
  for (const use of direct) {
    const key = outcomeLineKey(use);
    if (seen.has(key)) separate.add(key);
    seen.add(key);
  }
  for (const use of direct) {
    if (separate.has(outcomeLineKey(use))) individual.set(use.outcome_id, new Set());
  }
  const linked = reviews.filter(matchesUse);
  for (const review of linked) individual.get(review.use_id)?.add(outcomeResult(review));
  const outstanding = [...individual.values()].filter(results => !results.size).length;
  const groups = new Map();
  for (const event of current) {
    const key = outcomeLineKey(event);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(event);
  }
  const pending = !current.length || [...groups.values()].some(events => !events.some(e => e.kind === "assessment"));
  const useText = [...new Set(uses.map(outcomeResult))].join("・") || "実施の記録なし";
  const unspecified = event => event.kind === "assessment" && !matchesUse(event);
  // Show a result in the headline only when one line and one use identify its subject.
  const roundPending = direct.some(use => use.round_review_on);
  const single = groups.size === 1 && direct.length === 1;
  const results = single ? [...new Set(linked.map(outcomeResult))].join("・") : "";
  const reviewed = new Set(linked.map(review => review.use_id)).size;
  let status;
  if (roundPending) {
    status = ["介入回は未評価", single && (results ? "使用記録の評価　" + results : "使用記録も未評価"),
      !single && direct.length > reviewed && `未評価の使用記録 ${direct.length - reviewed}件`,
      !single && reviewed > 0 && `再評価済みの使用記録 ${reviewed}件`];
  } else {
    status = [outstanding ? `未評価の使用記録 ${outstanding}件` : pending && "未評価",
      individual.size > outstanding && `再評価済み ${individual.size - outstanding}件`,
      !individual.size && (results || (reviewed > 0 && `再評価済みの使用記録 ${reviewed}件`))];
  }
  if (reviews.some(unspecified)) status.push("使用回未特定の再評価あり");
  if (results) status.unshift("評価対象　" + outcomeLineName(direct[0]));
  return {current, groups, individual, matchesUse, useText, status: status.filter(Boolean).join("・"), unspecified};
}

function outcomeEntry(row, plans, valid, actions, single, fixedUse = null, fromProblem = false) {
  const isRecord = outcomeIsRecord(row);
  const {current, groups, individual, matchesUse, useText, status, unspecified} = outcomeProgress(row);
  const state = row.cancelled ? "取消済み" : isRecord ? "確定訪問記録" : inquiryState(row);
  const content = el("div", null, "rx-content outcome-review", el("p", outcomeCaption(row), "hc-note"));
  if (!single && !isRecord) {
    for (const [key, text] of [["提案", row.content], ["根拠", row.rationale], ["回答日時", row.answered_at?.replace("T", " ")],
      ["回答", row.answer], ["回答の根拠", row.answer_source], ["反映範囲", row.reflected_scope]]) {
      if (text) content.append(el("p", key + "　" + text, "hc-note"));
    }
    if (row.channel === "ict" && row.answered_at) content.append(inquiryReplyEvidence({...row, version: row.inquiry_version}));
  }
  const useDetails = new Map();
  if (!groups.size) content.append(el("p", [state, useText, status].join("　")));
  for (const events of groups.values()) {
    const states = (isRecord ? ["use"] : ["scope", "use"]).map((kind, i) =>
      [...new Set(events.filter(e => e.kind === kind).map(outcomeResult))].join("・") ||
        (isRecord ? "実施の記録なし" : ["反映範囲未確認", "実施の記録なし"][i]));
    const attempts = events.filter(e => individual.has(e.outcome_id));
    const pendingRound = events.some(e => e.round_review_on);
    const assessments = events.filter(e => e.kind === "assessment");
    const unlinked = assessments.filter(unspecified);
    const linked = assessments.filter(matchesUse);
    const general = !attempts.length && (linked.length ? [...new Set(linked.map(outcomeResult))].join("・") :
      pendingRound || !unlinked.length ? "未評価" : "");
    const other = events.filter(e => !individual.has(e.outcome_id));
    const days = [...new Set(other.map(e => e.review_on).filter(Boolean))].sort();
    const group = el("div", null, "outcome-line",
      el("strong", events[0].prescription_id || !attempts.length ? outcomeLineName(events[0]) : "使用回ごとの確認"),
      el("p", states.join("　"), "hc-quiet"));
    for (const use of attempts) {
      const answers = [...individual.get(use.outcome_id)];
      const summary = el("summary", null, "outcome-use",
        el("span", [!use.prescription_id && use.drug_name, use.observed_at?.replace("T", " ") || "実施日不明"].filter(Boolean).join("　")),
        el("strong", "使用記録 " + use.outcome_id + "　" + (answers.join("・") || "未評価")),
        el("span", null, "hc-quiet outcome-dates",
          use.review_on ? el("span", "確認予定日　" + use.review_on) : null,
          use.round_review_on ? el("span", "介入回の確認予定日　" + use.round_review_on) : null,
          !answers.length && !use.review_on && !use.round_review_on ? "確認予定日なし" : null));
      const linked = el("details", null, "work-history", summary);
      useDetails.set(use, linked);
      group.append(linked);
    }
    if (pendingRound) group.append(el("strong", "介入回は未評価"));
    if (general) group.append(el("strong", pendingRound ? "使用記録の評価　" + general : general));
    if (unlinked.length) group.append(el("strong", "使用回未特定　" + [...new Set(unlinked.map(outcomeResult))].join("・")));
    for (const day of days) group.append(el("p", "確認予定日　" + day, "hc-quiet"));
    for (const day of new Set(other.map(e => e.round_review_on).filter(Boolean))) {
      group.append(el("p", "介入回の確認予定日　" + day, "hc-quiet"));
    }
    content.append(group);
  }
  if (row.reflected_prescription_id && row.reflected_version !== row.reflection_version) {
    content.append(el("p", "反映当時の処方と現在の版が一致しません。対象薬を再確認してください。", "state-note"));
  }
  if (!fixedUse && row.lines.some(line => line.line_kind === "prn" &&
      groups.get(outcomeLineKey(line))?.some(e => individual.has(e.outcome_id)))) {
    content.append(el("button", "訪問前の1枚で頓用の経過を確認", "text-button", {type: "button", onclick: () => {
      if (valid()) setScreen("patients", {patient: row.patient_id, tab: "edit", section: "previsit"});
    }}));
  }
  if (!fromProblem) for (const problem of row.problems || []) {
    content.append(el("button", "関連する課題　" + problem.title, "text-button", {type: "button", onclick: () => {
      if (!valid()) return;
      const actor = hc.actor;
      setScreen("patients", {patient: row.patient_id, tab: "edit", section: "problems", onShown: tab => {
        if (tab !== "edit" || hc.actor !== actor || hc.patient !== row.patient_id) return;
        hc.page?.querySelector('[data-register-section="problems"]')?.openProblem?.(problem.problem_id, problem.version);
      }});
    }}));
  }
  const writable = () => !fromProblem && valid() && !row.cancelled && hc.resident && !hc.readOnly && rxProfession();
  writable.ownsWrite = valid.ownsWrite;
  const action = (kind, old = null, use = fixedUse) => {
    const label = old ? "記録" + old.outcome_id + "を訂正" : use ? "この使用回を再評価" : OUTCOME_LABEL[kind] + "を記録";
    return rxPaperAction(label, () => outcomeForm(label, kind, row, plans, old, writable, actions, use));
  };
  if (row.history.length > useDetails.size) content.append(el("h5", "記録と根拠"));
  for (const event of [...row.history].reverse()) {
    const linked = matchesUse(event);
    const assessed = individual.get(event.outcome_id);
    const plan = plans.find(p => p.carryover_id === event.carryover_id);
    const detail = useDetails.get(event) || el("details", null, "work-history",
      el("summary", [outcomeLineName(event), ...new Set([OUTCOME_LABEL[event.kind], outcomeResult(event)]),
        event.observed_at.replace("T", " ") || "日付不明", event.replaced_by ? "訂正前" : event.stale ? "要再確認" : "",
        linked && `対象の使用記録 ${event.use_id}`, outcomeLive(event) && unspecified(event) && "使用回未特定",
        event.use_id && !linked && "使用回を再確認"].filter(Boolean).join(" ・ ")));
    detail.append(
      el("p", [`記録${event.outcome_id}`, event.evaluator,
        isRecord ? "訪問記録 第" + event.record_version + "版" : "提案 第" + event.inquiry_version + "版",
        event.target_version && "対象処方 第" + event.target_version + "版",
        event.reflection_version && "反映先 第" + event.reflection_version + "版"].filter(Boolean).join(" ・ "), "hc-quiet"),
      el("p", [event.item, event.value, event.unit, event.scale].filter(Boolean).join(" "), "hc-note"),
      el("p", `情報提供者　${event.informant}（${OUTCOME_SOURCE[event.source_kind]}）`, "hc-note"),
      el("p", "根拠　" + event.evidence, "hc-note"));
    if (!isRecord && event.kind === "use" && event.result === "used" && event.source_kind === "direct" && outcomeLive(event) && !fromProblem)
      detail.append(wishGoals(row.patient_id, {use: event.outcome_id, version: event.version}));
    if (!assessed && event.review_on) detail.append(el("p", "確認予定日　" + event.review_on));
    if (!assessed && event.round_review_on && outcomeLive(event)) detail.append(el("p", "介入回の確認予定日　" + event.round_review_on));
    if (event.use_id) detail.append(el("p", "対象の使用記録　" + event.use_id + (linked ? "" : "（再確認が必要です）")));
    if (event.carryover_id) detail.append(el("p", "申し送り" + event.carryover_id + "　" +
      (plan ? plan.visit_date + "の訪問から　" + plan.body : "未確認の一覧から外れています。"), "hc-note"));
    if (event.supersedes) detail.append(el("p", `記録${event.supersedes}の訂正理由　${event.reason}`, "hc-note"));
    if (assessed && !assessed.size && !fixedUse && writable()) detail.append(action("assessment", null, event));
    if (event.replaced_by) detail.append(el("p", "訂正後の記録　" + event.replaced_by));
    else if (writable() && (!fixedUse || event.kind === "assessment")) detail.append(action(event.kind, event));
    if (!assessed) content.append(detail);
  }
  if (writable()) {
    if (!fixedUse) {
      const rounds = interventionRounds(row, writable, actions.saved);
      rounds.onReferenceInvalid = error => {
        if (!actions.reload.onDenied(error) && error.code === "version_conflict") {
          actions.reload.hold(isRecord ? "介入回か使用・評価の記録が変わりました。訪問記録を読み直してください。" :
            "介入回か使用・評価の記録が変わりました。提案を読み直してください。");
        }
      };
      if (actions.resume === (isRecord ? row.record_id : row.inquiry_id)) rounds.open = true;
      content.append(rounds);
    }
    content.append(el("div", null, "rx-draft", !isRecord && !fixedUse && row.reflected_prescription_id ? action("scope") : null,
      fixedUse ? null : action("use"), action("assessment")));
  }
  if (single) return content;
  const dates = [...new Set(current.map(event => event.review_on).filter(Boolean))].sort();
  const roundDates = [...new Set(current.map(event => event.round_review_on).filter(Boolean))].sort();
  const describe = (name, entries) => entries.length ? name + "　" + entries[0] +
    (entries.length > 1 ? ` ほか${entries.length - 1}日` : "") : "";
  const schedule = [describe("確認予定日", dates), describe("介入回の確認予定日", roundDates)].filter(Boolean).join("　") || "確認予定日なし";
  const entry = el("details", null, "rx-record", el("summary", null, "rx-headline",
    el("strong", outcomeCaption(row), "rx-main-date"),
    el("span", null, "rx-origin previsit-lines", el("span", state), el("span", schedule)),
    el("span", useText), el("span", status)), content);
  if (actions.resume === (isRecord ? row.record_id : row.inquiry_id)) entry.open = true;
  return entry;
}

function outcomeForm(label, kind, row, plans, old, current, {reload, saved}, fixedUse) {
  const isRecord = outcomeIsRecord(row);
  const choices = {"": "選択してください"};
  for (const line of row.lines || []) choices[outcomeLineKey(line)] =
    (line.prescription_id === row.prescription_id ? "対象　" : "反映先　") + outcomeLineName(line);
  const spec = [];
  if (isRecord) spec.push(["drug_name", "対象薬・介入対象（必須）"]);
  else if (row.prescription_id || row.reflected_prescription_id) spec.push(["target", "対象薬と処方行（必須）", "select", choices]);
  spec.push(["result", OUTCOME_LABEL[kind] + "（必須）", "select", {"": "選択してください", ...OUTCOME_RESULT[kind]}]);
  if (kind === "use") spec.push(["precision", "実施日の精度（必須）", "select",
    {"": "選択してください", minute: "時刻まで", day: "日付のみ", unknown: "日付不明"}]);
  spec.push(["observed_at", kind === "use" ? "実施日・時刻" : kind === "scope" ? "確認日時（必須）" : "評価日時（必須）",
    old?.precision === "day" ? "date" : "datetime-local"]);
  if (kind === "assessment") spec.push(["item", "観察項目（必須）"], ["value", "観察値（評価困難なら省略可）"],
    ["unit", "単位"], ["scale", "尺度"]);
  spec.push(["informant", "情報提供者（必須）"], ["source_kind", "情報の種類（必須）", "select",
    {"": "選択してください", ...OUTCOME_SOURCE}], ["evidence", "根拠（必須）", "textarea"]);
  const uses = row.history.filter(e => outcomeLive(e) && e.result === "used" && e.source_kind === "direct" && e !== old);
  if (kind !== "scope" && uses.length) spec.push(["use_id", "関連する使用回", "select", {"": "関連付けない",
    ...Object.fromEntries(uses.map(e => [e.outcome_id, `記録${e.outcome_id}　${outcomeLineName(e)}　${e.observed_at || "日付不明"}`]))}]);
  spec.push(["review_on", "確認予定日（訪問日とは別に記録）", "date"]);
  if (plans.length) spec.push(["carryover_id", "次回の申し送り", "select", {"": "関連付けない",
    ...Object.fromEntries(plans.map(p => [p.carryover_id, `${p.visit_date}の訪問から　${p.body}`]))}]);
  if (old) spec.push(["reason", "訂正理由（必須）"]);
  const defaults = old ? {...old, target: old.stale ? "" : outcomeLineKey(old), reason: "",
    use_id: uses.some(e => e.outcome_id === old.use_id) ? old.use_id : "",
    carryover_id: plans.some(p => p.carryover_id === old.carryover_id) ? old.carryover_id : ""} :
    {observed_at: kind === "use" ? "" : rxReceivedNow()};
  if (fixedUse) Object.assign(defaults, isRecord ? {drug_name: fixedUse.drug_name, use_id: fixedUse.outcome_id} :
    {target: outcomeLineKey(fixedUse), use_id: fixedUse.outcome_id});
  const form = rxPaperForm(label, "outcome.record", spec, defaults, reload, ({target, carryover_id, use_id, ...values}) => {
    if (!current()) return isRecord ? "患者か職員が変わりました。訪問記録を開き直してください。" :
      "患者か職員が変わりました。提案を開き直してください。";
    if (isRecord && !values.drug_name?.trim()) return "対象薬・介入対象を入力してください。";
    if (kind === "assessment" && !values.value.trim() && values.result !== "uncertain") return "観察値を入力してください。";
    if (kind === "use" && values.precision !== "unknown" && !values.observed_at) return "実施日を入力してください。";
    const line = (row.lines || []).find(item => outcomeLineKey(item) === target);
    const use = uses.find(e => e.outcome_id === Number(use_id));
    if (fixedUse && use !== fixedUse) return "使用回を確認できません。画面を更新してください。";
    if (isRecord) {
      if (use && use.drug_name !== values.drug_name.trim()) return "同じ対象の使用回を選んでください。";
      return {patient: row.patient_id, record_id: row.record_id, record_version: row.record_version,
        expected_version: row.version, supersedes: old?.outcome_id ?? null,
        carryover_id: Number(carryover_id) || null, values: {...values, kind, precision: values.precision || "minute",
          use_id: Number(use_id) || null, prescription_id: fixedUse?.prescription_id ?? null, position: fixedUse?.position ?? null}};
    }
    if (use && outcomeLineKey(use) !== (target || "")) return "対象薬と同じ処方行の使用回を選んでください。";
    return {patient: row.patient_id, id: row.inquiry_id, expected_version: row.version, inquiry_version: row.inquiry_version,
      target_version: row.target_version, reflection_version: row.reflection_version, supersedes: old?.outcome_id ?? null,
      carryover_id: Number(carryover_id) || null, values: {...values, kind, precision: values.precision || "minute",
        use_id: Number(use_id) || null, prescription_id: line?.prescription_id ?? null, position: line?.position ?? null}};
  }, isRecord ? [rxPatient(row.patient_id), ["訪問記録", outcomeCaption(row)]] :
    [rxPatient(row.patient_id), ["提案", outcomeCaption(row)], ["内容", row.content]], {
    clock: !old && kind !== "use" ? "observed_at" : null,
    draft: isRecord ? [row.patient_id, "record", row.record_id, row.version, row.record_version, kind,
      old?.outcome_id ?? "create", fixedUse?.outcome_id ?? null] :
      [row.patient_id, row.inquiry_id, row.version, row.inquiry_version, kind, old?.outcome_id ?? "create",
        fixedUse?.outcome_id ?? null, row.target_version ?? null, row.reflection_version ?? null],
    inline: {
    current, once: true, saved, verify: (record, values) => record.patient_id === row.patient_id &&
      (isRecord ? record.record_id === row.record_id && record.record_version === row.record_version :
        record.inquiry_version === row.inquiry_version) && record.actor === hc.actor && record.kind === kind &&
      record.prescription_id === values.prescription_id && record.position === values.position && record.result === values.result &&
      record.use_id === values.use_id && record.review_on === values.review_on
  }});
  if (fixedUse) for (const input of [...form.querySelectorAll("select"), ...form.querySelectorAll("input")]) {
    if (["target", "use_id", "drug_name"].includes(input.name)) input.disabled = true;
  }
  if (spec[0][0] === "target") {
    const select = form.querySelector('[name="target"]'), picked = el("p", null, "hc-note", {role: "status"});
    const show = () => {picked.textContent = select.value ? choices[select.value] : "";};
    select.parentNode.after(picked);
    select.addEventListener("change", show);
    select.dataset.draftChange = "true";
    show();
  }
  if (kind === "use") {
    const input = name => form.querySelector('[name="' + name + '"]');
    const precision = input("precision"), date = input("observed_at"), link = input("use_id");
    const update = () => {
      date.type = precision.value === "day" ? "date" : "datetime-local";
      date.parentNode.hidden = precision.value === "unknown";
      if (date.parentNode.hidden) date.value = "";
      if (link) {
        link.parentNode.hidden = input("result").value !== "used" || !["reported", "quote"].includes(input("source_kind").value);
        if (link.parentNode.hidden) link.value = "";
      }
    };
    form.addEventListener("change", update);
    for (const key of ["precision", "result", "source_kind"]) input(key).dataset.draftChange = "true";
    update();
  }
  return form;
}
