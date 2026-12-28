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
  const counts = el("dl", null, "round-counts", ["pending", "difficult", "assessed", "closed"].map(key =>
    el("div", null, "", el("dt", ROUND_CATEGORY[key]), el("dd", observedCount(c[key], "回")))));
  const due = c.pending ? el("p", null, "round-due", el("strong", "未評価の内訳"),
    Object.entries(ROUND_DUE).map(([key, label]) => el("span", label + " " + observedCount(c[key], "回"),
      key === "overdue" && c[key] ? "round-late" : ""))) : null;
  return el("div", null, "round-numbers", el("h4", "実施した介入　" + data.total + "回", "", {tabIndex: -1}),
    el("p", "実施日　" + data.start + " 〜 " + data.end, "hc-quiet"),
    el("p", "評価の基準日　" + data.as_of, "hc-quiet"), counts, due,
    el("details", null, "stats-extra", el("summary", "実施範囲・評価時期と集計対象外"),
      el("p", "実施した介入を1回ずつ数えます。評価を複数回記録しても、介入の回数は増えません。", "hc-quiet"),
      el("p", "次の項目には重複があります。", "hc-quiet"),
      list({partial: "部分実施", planned: "確認予定あり", after_period: "期間後に評価", closed_after: "評価後に追跡終了"}),
      el("h5", "集計対象外"), el("p", "実施日がない回は判断の適用日で表示します。", "hc-quiet"), list(ROUND_OUTSIDE)));
}

const roundSubject = row => row.name + "（患者ID " + row.patient_id + "）";

const roundKey = row => (outcomeIsRecord(row) ? "record-" : "") + row.round_id;

function roundReview(row) {
  const ended = row.closed_on || row.category === "closed";
  const timing = ended ? [row.category !== "closed" && "追跡終了", row.closed_on, ROUND_CLOSURES[row.closure]] :
    [row.next_day ? "確認予定日 " + row.next_day : "確認予定日なし", ROUND_DUE[row.due]];
  return el("span", null, "round-review", el("strong", ROUND_CATEGORY[row.category]),
    el("span", timing.filter(Boolean).join(" ・ "), !ended && row.due === "overdue" ? "round-late" : "hc-quiet"));
}

function roundTimeline(row, end, valid, back, asOf) {
  const patient = row.patient_id, events = [];
  const add = (time, label, text) => events.push({time: time || "", label, text});
  const box = el("div", null, "round-detail");
  box.append(el("button", "絞り込んだ一覧に戻る", "text-button", {type: "button", onclick: back}),
    el("h4", roundSubject(row), "", {tabIndex: -1}),
    el("p", row.purpose, "hc-note round-purpose"),
    el("p", null, "hc-quiet round-person", el("span", row.implemented_on + "　" + ROUND_STATES[row.state]),
      el("span", "評価の基準日 " + asOf)),
    roundReview(row));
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
      if (r.respondent === "patient" && !goal.previous) answered = true;
      const label = [GOAL_VOICES[r.respondent], r.respondent_name, "記録者 " + r.author].filter(Boolean).join(" ・ ");
      add(r.observed_on, label, row.goals.length > 1 || goal.previous ? target + "\n" + r.words : r.words);
    }
  }
  if (!answered) box.append(el("p", row.goals.some(g => !g.previous)
    ? "現在の目標について、基準日までに本人の実感の記録はありません。" : "現在の目標はこの介入に結ばれていません。", "hc-quiet"));
  if (!outcomeIsRecord(row)) box.append(kv([["提案", row.proposal], ["提案の根拠", row.rationale]]));
  box.append(el("h5", outcomeIsRecord(row) ? "実施・評価の経過" : "希望・実施・評価の経過"));
  for (const e of events.sort((a, b) => a.time.localeCompare(b.time)))
    box.append(el("div", null, "work-history round-event", el("span", e.time.replace("T", " ") || "時点不明", "hc-quiet"),
      el("div", null, "", el("strong", e.label), el("p", e.text, "hc-note"))));
  box.append(el("h4", "現在の元記録"));
  for (const use of uses) {
    if (outcomeIsRecord(row)) {
      const original = {patient_id: patient, record_id: row.record_id, version: row.record_version, fromProblem: true};
      box.append(el("details", null, "work-history",
        el("summary", "訪問記録" + row.record_id + "　" + outcomeLineName(use) + "　使用" + use.outcome_id),
        proposalOutcomes(original, use, valid)));
      continue;
    }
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
  const box = el("div", null, "round-list");
  const spec = [["filter", "評価・期限", "select", {"": "すべて", ...ROUND_CATEGORY, ...ROUND_DUE}],
    ["closure", "追跡終了の理由", "select", {"": "すべて", ...ROUND_CLOSURES}]];
  const filters = el("form", null, "work-fields", spec.map(entry => field(entry, params[entry[0]], "rounds")),
    el("button", "一覧を絞り込む", "button", {type: "submit"}));
  const period = {from: data.start, to: data.end, as_of: data.as_of};
  filters.onsubmit = event => {event.preventDefault(); return load({...period, ...formValues(filters, spec)});};
  const query = {...period, filter: params.filter || "", closure: params.closure || "", revision: data.revision};
  const summary = el("p", data.count ? data.count + "回のうち " + (data.offset + 1) + "〜" +
    (data.offset + data.items.length) + "回目" : "該当する介入はありません。", "hc-quiet round-range", {role: "status", tabIndex: -1});
  const active = [ROUND_CATEGORY[params.filter] || ROUND_DUE[params.filter], ROUND_CLOSURES[params.closure]].filter(Boolean);
  const filter = el("details", null, "round-filter",
    el("summary", active.length ? "絞り込み　" + active.join(" ・ ") : "評価・期限・終了理由で絞り込む"), filters);
  if (active.length) summary.textContent = "絞り込み結果　" + summary.textContent;
  box.append(filter, summary);
  for (const row of data.items) {
    const open = el("button", null, "text-button round-item", {type: "button", "data-round": roundKey(row),
      onclick: () => load({...query, offset: data.offset, patient: row.patient_id, detail: row.round_id,
        ...(outcomeIsRecord(row) ? {source: "record"} : {})}, null, row)},
      el("span", null, "round-person", el("strong", roundSubject(row)),
        el("span", row.implemented_on + "　" + ROUND_STATES[row.state], "hc-quiet")),
      el("span", (outcomeIsRecord(row) ? "訪問記録" + row.record_id + "　" : "") + row.purpose, "round-purpose hc-note"),
      roundReview(row));
    box.append(open);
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
  section.classList.add("actor-restricted", "no-print", "round-section");
  let turn = 0;
  const allowed = () => hc.resident && hc.officeWide && rxProfession();
  const clear = () => {turn++; body.replaceChildren();};
  section.refreshActor = section.refreshActorRead = () => {clear(); panel.open = false; section.hidden = !allowed();};
  panel.ontoggle = () => {
    clear();
    if (!panel.open || !allowed()) return;
    const scope = careScopeGuard(), actor = hc.actor;
    const spec = [["from", "実施日・開始", "date"], ["to", "実施日・終了", "date"], ["as_of", "評価の基準日", "date"]];
    const defaults = {from: day.slice(0, 7) + "-01", to: day, as_of: day};
    const output = el("div", null, "round-result", {role: "region", "aria-label": "介入の集計"});
    const live = () => section.isConnected && panel.open && body.contains(output) && scope() && allowed();
    const pending = el("p", "集計しています…", "hc-quiet", {role: "status"});
    const submit = el("button", "集計する", "button", {type: "submit"});
    const form = el("form", null, "work-fields", spec.map(entry => field(entry, defaults[entry[0]], "rounds")), submit);
    const reset = () => {turn++; output.replaceChildren();};
    const change = el("button", "実施期間・基準日を変更", "text-button", {type: "button", hidden: true, onclick: () => {
      if (output.contains(pending)) reset();
      form.hidden = false;
      change.hidden = true;
      form.querySelector("input")?.focus();
    }});
    form.oninput = reset;
    const load = async (params, returnTo, selected) => {
      if (!live()) return;
      const request = ++turn, valid = () => request === turn && live();
      const origin = document.activeElement;
      const local = origin === document.body || body.contains(origin);
      const following = () => local && !readerMoved(origin);
      const show = (items, target) => {
        const follow = following();
        if (follow || !form.contains(document.activeElement)) {
          form.hidden = true;
          change.hidden = false;
        }
        output.replaceChildren(...items);
        if (follow) (target || output.querySelector("h4"))?.focus();
      };
      output.replaceChildren(pending);
      try {
        const data = await api("hc/pharmacy/my-interventions", {...params, actor, scope: hc.scope || "all"});
        if (!valid()) return;
        if (data.actor != null && data.actor !== actor || data.start !== params.from ||
            data.end !== params.to || data.as_of !== params.as_of) throw new Error();
        if (data.actor == null) {show([roundNumbers(data)]); return;}
        if (!Number.isSafeInteger(data.revision) || params.revision != null && params.revision !== data.revision) throw new Error();
        if (params.detail) {
          const {detail, patient, source, ...query} = params;
          const row = data.detail;
          const record = source === "record";
          const keys = record ? ["record_id", "record_version"] : ["inquiry_id", "inquiry_version"];
          const matches = item => item.patient_id === patient && outcomeIsRecord(item) === record &&
            keys.every(key => Number.isSafeInteger(selected[key]) && item[key] === selected[key]);
          if (!scopeAllowsPatient(patient) || row?.round_id !== detail || !matches(row) ||
              row.history.some(e => !matches(e))) throw new Error();
          const area = roundTimeline(row, data.end, valid, () => load(query, roundKey(row)), data.as_of);
          for (const source of area.querySelectorAll(".actor-restricted")) source.onReferenceInvalid = () => {
            if (!valid()) return;
            reset();
            output.append(el("p", "閲覧範囲か記録が変わりました。画面を更新してください。", "state-note", {role: "alert"}));
          };
          show([area]);
          return;
        }
        if (!Array.isArray(data.items) || data.items.some(r => !scopeAllowsPatient(r.patient_id)) ||
            data.offset !== (params.offset || 0)) throw new Error();
        const numbers = roundNumbers(data), list = roundList(data, params, load);
        const target = returnTo && list.querySelector('[data-round="' + returnTo + '"]');
        // Start at the total once. Filtering and paging continue at the matching rows.
        const range = params.filter != null || params.offset != null ? list.querySelector(".round-range") : null;
        show([numbers, list], target || range);
      } catch (error) {
        if (!valid()) return;
        // Only a transport failure can resume the exact page and patient at the same revision.
        const {from, to, as_of, filter, closure} = params;
        const resume = error?.status == null && (error?.code === "connection_failed" || error?.name === "TimeoutError");
        const retry = resume ? () => load(params, returnTo, selected) : () => load({from, to, as_of, filter, closure});
        const message = params.detail ? resume ? "介入の詳細を読み込めませんでした。" :
          "介入の詳細を確認できません。一覧を更新して選び直してください。" : "介入の集計を読み込めませんでした。";
        const notice = readProblem(message, error, retry, valid);
        output.replaceChildren(notice);
        if (following()) notice.querySelector("button").focus();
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
    body.append(form, change, output);
  };
  return section;
}

function facilityReference(group) {
  const heading = el("h4", group.label);
  if (group.reference_status === "not_effective") {
    return [heading, el("p", `年単位の新基準は${group.planned_effective_on}施行です。基準日は施行前です。`, "hc-quiet"),
      el("p", group.source, "hc-quiet")];
  }
  if (group.reference_status !== "verified") return [heading, el("p", "この期間の基準は未確認です。", "hc-quiet")];
  const nodes = [heading, el("p", `${group.since}適用 ・ ${group.source}`, "hc-quiet")];
  if (group.group === "homecare_system_2") {
    nodes.push(el("p", "加算1の基準に加え、訪問指導等のア・イのどちらかと、下の3種類の加算のいずれかが必要です。人員などの条件もあります。"));
  } else if (group.group === "regional_cooperation") {
    nodes.push(el("p", "年間の回数です。都道府県知事が定める回数や、認定更新時の経過措置も確認してください。"));
  }
  const {table, body} = rowTable(["項目", "基準の数字"], {label: group.label, className: "overview-table"});
  const details = el("details", null, "", el("summary", "対象と実績期間"));
  const periods = new Map(), notes = new Set(), missing = [];
  for (const item of group.items) {
    const ratio = item.min_ratio_percent;
    const known = item.threshold != null && item.threshold_operator === ">=" && (ratio == null || item.ratio_operator === ">");
    const value = known ? `${item.threshold}${item.unit}以上` + (ratio == null ? "" : ` かつ ${ratio}%超`) : "未確認";
    body.append(plainRow([item.label, value], {rowHeader: true}));
    if (item.status === "not_recorded") missing.push(item.label);
    if (item.reference_period && item.reference_period !== "年間") {
      if (!periods.has(item.reference_period)) periods.set(item.reference_period, []);
      periods.get(item.reference_period).push(item.label);
    }
    if (item.note) notes.add(item.note);
  }
  nodes.push(table);
  if (group.items.some(item => item.status === "unverified")) {
    nodes.push(el("p", "算定区分と割合は未確認です。施設の登録だけでは単一建物の人数は分かりません。", "hc-quiet"));
  }
  if (missing.length) nodes.push(el("p", `${missing.join("・")}は台帳に記録がありません。`, "hc-quiet"));
  for (const [period, labels] of periods) {
    details.append(el("p", (periods.size > 1 ? labels.join("、") + "　" : "") + period, "hc-quiet"));
  }
  for (const note of notes) details.append(el("p", note, "hc-quiet"));
  if (periods.size || notes.size) nodes.push(details);
  return nodes;
}

function facilityStandardsCard(defaultEnd) {
  const body = el("div", null, "facility-standards-body", el("p", "年間実績を集計しています…", "hc-quiet", {role: "status"}));
  const endInput = el("input", null, "", {type: "date", value: defaultEnd || "", name: "standards_end"});
  const run = el("button", "12か月を集計", "button", {type: "button"});
  const controls = el("div", null, "hc-inline", reviewField("基準日（この日までの12か月）", endInput), run);
  let generation = 0;
  const load = async () => {
    const request = ++generation;
    body.replaceChildren(el("p", "年間実績を集計しています…", "hc-quiet", {role: "status"}));
    try {
      const params = endInput.value ? {end: endInput.value} : {};
      const {standards} = await api("hc/pharmacy/facility-standards", {...params, layout: "separate"});
      if (!body.isConnected || request !== generation) return;
      if (!standards) {body.replaceChildren(el("p", "体制基準の集計を取得できませんでした。", "hc-quiet")); return;}
      const ledger = rowTable(["台帳から数えた件数", "集計"], {label: "台帳の記録", className: "overview-table"});
      for (const row of standards.ledger_rows) {
        const value = row.counted == null ? "台帳に記録がありません" : `${row.counted}${row.unit}`;
        ledger.body.append(plainRow([row.label, value], {rowHeader: true}));
      }
      body.replaceChildren(
        el("p", `台帳の集計期間　${standards.period.start} 〜 ${standards.period.end}（12か月）`, "hc-quiet"),
        ledger.table,
        el("p", "訪問は実施記録ごとに数え、配薬のみ・用件を除きます。会議は退院前カンファレンスとサービス担当者会議で、薬剤師の資格は現在の登録を参照します。", "hc-quiet"),
        el("p", standards.note, "hc-quiet"),
        ...standards.groups.flatMap(facilityReference));
    } catch (error) {
      if (body.isConnected && request === generation) body.replaceChildren(readProblem("体制基準に関わる年間実績を読み込めませんでした。", error, load));
    }
  };
  run.onclick = () => load();
  load();
  return card("体制基準に関わる年間実績（目安）", [controls, body], {wide: true});
}
