"use strict";
// Active only inside the ledger. A changed actor cannot retain the last operator's period or counts.
const ROUND_CATEGORY = {assessed: "評価あり", difficult: "評価困難のみ", closed: "評価なく追跡終了", pending: "未評価"};
const ROUND_DUE = {overdue: "期限超過", upcoming: "期限前・当日", unknown: "期限不明"};
const ROUND_OUTSIDE = {undated: "実施日不明", unused: "未実施", proposal: "提案のみ", cancelled: "取消", stale: "根拠を再確認"};
function roundNumbers(data) {
  const c = data.counts;
  if (!Number.isSafeInteger(data.total) || data.total < 0 ||
      Object.keys(ROUND_CATEGORY).reduce((n, k) => n + c[k], 0) !== data.total ||
      Object.keys(ROUND_DUE).reduce((n, k) => n + c[k], 0) !== c.pending) throw new Error();
  const list = labels => kv(Object.entries(labels).map(([k, name]) => [name, observedCount(c[k], "回")]));
  return el("div", null, "care-reviews", el("h4", "実施した介入　" + data.total + "回"),
    el("p", data.start + " 〜 " + data.end + " の実施分", "hc-quiet"),
    el("p", "評価の基準日　" + data.as_of, "hc-quiet"),
    list(ROUND_CATEGORY), c.pending ? el("div", null, "", el("h4", "未評価の内訳"), list(ROUND_DUE)) : null,
    el("details", null, "stats-extra", el("summary", "実施範囲・評価時期と集計対象外"),
      list({partial: "部分実施", planned: "確認予定あり", after_period: "期間後に評価", closed_after: "評価後に追跡終了"}),
      el("h4", "集計対象外"), el("p", "実施日がない回は判断の適用日で表示します。", "hc-quiet"), list(ROUND_OUTSIDE)));
}

function roundTimeline(row, end, valid, back) {
  const patient = row.patient_id, events = [];
  const add = (time, label, text) => events.push({time: time || "", label, text});
  const box = el("div", null, "care-reviews");
  box.append(el("button", "絞り込んだ一覧に戻る", "text-button", {type: "button", onclick: back}),
    el("h4", row.name + "　" + row.implemented_on, "", {tabIndex: -1}),
    kv([["目的", row.purpose], ["実施範囲", ROUND_STATES[row.state]], ["提案", row.proposal],
      ["提案の根拠", row.rationale], ["評価", ROUND_CATEGORY[row.category]], ["次の確認日", row.next_day || "予定日なし"]]));
  if (row.reason) add(row.effective_on, "介入記録の変更理由", row.reason);
  if (row.closed_on) add(row.closed_on, "追跡終了", ROUND_CLOSURES[row.closure]);
  for (const reason of row.reasons) {
    const label = "処方" + reason.prescription_id + "・" + reason.position + "行目";
    if (reason.source_quote) add(reason.stated_on, label + "の変更理由・" + reason.speaker, reason.source_quote);
    if (reason.assessment) add(reason.stated_on, label + "に対する薬剤師の見立て", reason.assessment);
  }
  const uses = [];
  for (const e of row.history) {
    if (e.kind === "use") {
      uses.push(e);
      add(e.observed_at, outcomeLineName(e) + "・実施確認", e.evidence);
    } else {
      const label = e.observed_at.slice(0, 10) > end ? "期間後の評価" : "評価";
      add(e.observed_at, [label, staffLabel(e.actor), "使用" + e.use_id, outcomeResult(e)].join(" ・ "),
        [e.item, e.value, e.unit, e.scale, e.evidence].filter(Boolean).join("　"));
    }
  }
  let answered = false;
  const wishes = new Set();
  for (const goal of row.goals) {
    if (!goal.wish_id || !wishes.has(goal.wish_id)) add(goal.stated_on, "本人の希望", goal.quote);
    wishes.add(goal.wish_id);
    const target = (goal.previous ? "変更前の目標" : "目標") + "　" + goal.goal;
    if (!goal.previous) box.append(el("p", target, "hc-note"));
    for (const r of goal.reports) {
      if (r.respondent === "patient") answered = true;
      const label = [GOAL_VOICES[r.respondent], r.respondent_name, "記録者 " + r.author].filter(Boolean).join(" ・ ");
      add(r.observed_on, label, row.goals.length > 1 || goal.previous ? target + "\n" + r.words : r.words);
    }
  }
  if (!answered) box.append(el("p", "基準日までの本人の実感は確認できません。", "hc-quiet"));
  for (const e of events.sort((a, b) => a.time.localeCompare(b.time)))
    box.append(el("div", null, "work-history", el("p", e.time.replace("T", " ") || "時点不明", "hc-quiet"),
      el("strong", e.label), el("p", e.text, "hc-note")));
  box.append(el("h4", "現在の元記録"));
  for (const use of uses) {
    const links = el("details", null, "work-history", el("summary", goalUseLabel(use)),
      proposalOutcomes({patient_id: patient, inquiry_id: row.inquiry_id, version: row.inquiry_version, fromProblem: true}, use),
      wishGoals(patient, {use: use.outcome_id, version: use.version}));
    if (use.prescription_id) links.append(rxChangeReasons(patient, use.prescription_id, use.prescription_version,
      use.position, row.inquiry_id));
    box.append(links);
  }
  const canOpen = () => valid() && scopeAllowsPatient(patient);
  box.append(el("div", null, "card-actions", el("button", "患者の記録を開く", "text-button",
    {type: "button", onclick: () => canOpen() && openPatient(patient)}),
    el("button", "訪問前の申し送りを確認", "text-button", {type: "button",
      onclick: () => canOpen() && pharmacyPatientOpen(patient, "previsit")()})));
  return box;
}

function roundList(data, params, load) {
  const box = el("div", null, "care-reviews");
  const spec = [["filter", "評価・期限", "select", {"": "すべて", ...ROUND_CATEGORY, ...ROUND_DUE}],
    ["closure", "追跡終了の理由", "select", {"": "すべて", ...ROUND_CLOSURES}]];
  const filters = el("form", null, "work-fields", spec.map(entry => field(entry, params[entry[0]], "rounds")),
    el("button", "一覧を絞り込む", "button", {type: "submit"}));
  const period = {from: data.start, to: data.end, as_of: data.as_of};
  filters.onsubmit = event => {event.preventDefault(); return load({...period, ...formValues(filters, spec)});};
  const query = {...period, filter: params.filter || "", closure: params.closure || "", revision: data.revision};
  const summary = el("p", data.count ? data.count + "回のうち " + (data.offset + 1) + "〜" +
    (data.offset + data.items.length) + "回目" : "該当する介入はありません。", "hc-quiet", {role: "status", tabIndex: -1});
  box.append(filters, summary);
  for (const row of data.items) {
    const label = [row.name, row.implemented_on, ROUND_CATEGORY[row.category], ROUND_DUE[row.due],
      ROUND_CLOSURES[row.closure], row.purpose].filter(Boolean).join(" ・ ");
    box.append(el("button", label, "text-button hc-note", {type: "button", "data-round": String(row.round_id),
      onclick: () => load({...query, offset: data.offset, patient: row.patient_id, detail: row.round_id})}));
  }
  const page = (label, offset) => el("button", label, "button", {type: "button", onclick: () => load({...query, offset})});
  if (data.offset || data.more) box.append(el("div", null, "card-actions",
    data.offset ? page("前の20回", Math.max(0, data.offset - 20)) : null, data.more ? page("次の20回", data.offset + 20) : null));
  return box;
}

function myInterventions(day) {
  const body = el("div"), toggle = el("summary", "期間を選んで振り返る");
  const panel = el("details", null, "stats-extra", toggle, body);
  const section = card("自分が実施した介入", [panel]);
  section.classList.add("actor-restricted", "no-print");
  let turn = 0;
  const allowed = () => hc.resident && hc.officeWide && rxProfession();
  const clear = () => {turn++; body.replaceChildren();};
  section.refreshActor = section.refreshActorRead = () => {clear(); panel.open = false; section.hidden = !allowed();};
  panel.ontoggle = () => {
    clear();
    if (!panel.open || !allowed()) return;
    const scope = careScopeGuard(), actor = hc.actor;
    const live = () => section.isConnected && panel.open && scope() && allowed();
    const spec = [["from", "実施日・開始", "date"], ["to", "実施日・終了", "date"], ["as_of", "評価の基準日", "date"]];
    const defaults = {from: day.slice(0, 7) + "-01", to: day, as_of: day};
    const output = el("div", null, "", {role: "region", "aria-label": "介入の集計"});
    const submit = el("button", "集計する", "button", {type: "submit"});
    const form = el("form", null, "work-fields", spec.map(entry => field(entry, defaults[entry[0]], "rounds")), submit);
    const reset = () => {turn++; output.replaceChildren();};
    form.oninput = reset;
    const load = async (params, returnTo) => {
      if (!live()) return;
      const request = ++turn, valid = () => request === turn && live();
      output.replaceChildren(el("p", "集計しています…", "hc-quiet", {role: "status"}));
      try {
        const data = await api("hc/pharmacy/my-interventions", {...params, actor, scope: hc.scope || "all"});
        if (!valid()) return;
        if (data.actor != null && data.actor !== actor || data.start !== params.from ||
            data.end !== params.to || data.as_of !== params.as_of) throw new Error();
        if (data.actor == null) {output.replaceChildren(roundNumbers(data)); return;}
        if (!Number.isSafeInteger(data.revision)) throw new Error();
        if (params.detail) {
          const {detail, patient, ...query} = params;
          const row = data.detail;
          if (!scopeAllowsPatient(patient) || row?.patient_id !== patient || row.round_id !== detail || row.history.some(e =>
            e.patient_id !== patient || e.inquiry_id !== row.inquiry_id || e.inquiry_version !== row.inquiry_version)) throw new Error();
          const area = roundTimeline(row, data.end, valid, () => load(query, detail));
          for (const source of area.querySelectorAll(".actor-restricted")) source.onReferenceInvalid = () => {
            if (!valid()) return;
            reset();
            output.append(el("p", "閲覧範囲か記録が変わりました。画面を更新してください。", "state-note", {role: "alert"}));
          };
          output.replaceChildren(area);
          area.querySelector("h4").focus();
          return;
        }
        if (!Array.isArray(data.items) || data.items.some(r => !scopeAllowsPatient(r.patient_id)) ||
            data.offset !== (params.offset || 0)) throw new Error();
        const numbers = roundNumbers(data), list = roundList(data, params, load);
        output.replaceChildren(numbers, list);
        const target = returnTo && list.querySelector('[data-round="' + returnTo + '"]');
        (target || list.querySelector('[role="status"]'))?.focus();
      } catch (error) {
        if (valid()) output.replaceChildren(readProblem("介入の集計を読み込めませんでした。", error,
          () => load({from: params.from, to: params.to, as_of: params.as_of, filter: params.filter, closure: params.closure})));
      }
    };
    form.onsubmit = event => {
      event.preventDefault();
      reset();
      const values = formValues(form, spec);
      if (!values.from || values.from > values.to || values.to > values.as_of || values.as_of > day) {
        output.append(el("p", "開始日、終了日、基準日の順に、今日までの日付を指定してください。", "state-note", {role: "alert"}));
        return;
      }
      return load(values);
    };
    body.append(form, output);
  };
  return section;
}
