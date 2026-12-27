"use strict";
// The confirmed plan stays immutable. These links are opened only when a pharmacist asks.
const GOAL_VOICES = {patient: "本人の実感", family: "家族の観察", pharmacist: "薬剤師の評価"};
const goalPlanLabel = p => "計画" + p.plan_id + "・第" + p.version + "版　" + (p.policy || postTime(p.created_at));
const goalUseLabel = u => [u.observed_at?.replace("T", " ") || "実施日不明", u.drug_name || u.target_drug,
  "提案" + u.inquiry_id, "使用" + u.outcome_id].join("　");

function goalFeedback(patient, goal, reload, valid) {
  const spec = [["respondent", "誰の記録か（必須）", "select", {"": "選択してください", ...GOAL_VOICES}],
    ["respondent_name", "どの家族か"], ["observed_on", "聞き取り・評価日（必須）", "date"], ["words", "内容（必須）", "textarea"]];
  const form = clinicalReferenceForm(patient, {label: "経過を記録", op: "goal.report", spec, reload, valid,
    draftKey: [goal.goal_id, goal.version, goal.reports.length, goal.wish_id, goal.use_id],
    verify: record => Number.isSafeInteger(record.report_id) && record.version === goal.reports.length + 1,
    prepare: values => {
      if (values.respondent !== "family") values.respondent_name = "";
      else if (!values.respondent_name.trim()) return "どの家族から聞いたかを入力してください。";
      return {body: {goal_id: goal.goal_id, goal_version: goal.version, expected_version: goal.reports.length, values},
        review: [["目標", goal.goal], ["立場", GOAL_VOICES[values.respondent]], ["家族", values.respondent_name],
          ["日付", values.observed_on], ["内容", values.words]]};
    }});
  const voice = form.querySelector('[name="respondent"]'), name = form.querySelector('[name="respondent_name"]');
  voice.dataset.draftChange = "true";
  const sync = () => {name.parentNode.hidden = voice.value !== "family";};
  voice.addEventListener("change", sync);
  sync();
  return form;
}

async function goalEditor(patient, anchor, data, reload, valid, prior, withdraw = false) {
  const label = withdraw ? "目標を撤回" : prior ? "目標を変更" : "目標を結ぶ";
  const spec = [], defaults = {};
  const config = {label, op: "goal.record", reload, valid, spec, defaults,
    draftKey: [anchor, data.revision, prior?.goal_id, withdraw],
    verify: record => Number.isSafeInteger(record.goal_id) && record.version === (prior?.version || 0) + 1};
  const request = {supersedes: prior?.goal_id ?? null, expected_version: data.revision};
  const reason = ["reason", "変更・撤回の理由（必須）", "textarea"];
  if (withdraw) {
    spec.push(reason);
    return clinicalReferenceForm(patient, {...config, prepare: values => ({
      body: {...request, values: {withdrawn: true, reason: values.reason}}, review: [["目標", prior.goal], ["理由", values.reason]]})});
  }
  const choices = await api("hc/pharmacy/wish-goals", {patient, ...anchor, select: "1"});
  if (!valid() || choices.patient_id !== patient || !choices.editable || choices.revision !== data.revision) throw new Error();
  const {wishes, plans, problems, uses} = choices;
  const missing = !wishes.length ? "計画案に使える本人の直接の発言がありません。" :
    !problems.length ? "追跡中の課題がありません。" : !plans.length ? "現在の確定計画がありません。" : "";
  if (missing) return el("p", missing, "hc-quiet");
  const add = (key, name, rows, text, fixed) => {
    spec.push([key, name, "select", {"": key === "use_id" ? "関連付けない" : "選択してください",
      ...Object.fromEntries(rows.map(row => [row[key], text(row)]))}]);
    defaults[key] = fixed || prior?.[key] || "";
  };
  add("wish_id", "本人の希望（必須）", wishes, w => (w.observed_on || "発言日不明") + "　" + w.quote);
  add("problem_id", "課題（必須）", problems, p => p.title, anchor.problem);
  add("revision_id", "確定計画（必須）", plans, goalPlanLabel, anchor.revision);
  spec.push(["goal", "取り組む目標（必須）", "textarea"], ["review_on", "見直し予定日（必須）", "date"]);
  add("use_id", "実施を確認した使用回", uses, goalUseLabel);
  if (prior) {
    Object.assign(defaults, {goal: prior.goal, review_on: prior.review_on});
    spec.push(reason);
  }
  const form = clinicalReferenceForm(patient, {...config, prepare: values => {
    const find = (rows, key) => rows.find(r => r[key] === Number(values[key]));
    const wish = find(wishes, "wish_id"), problem = find(problems, "problem_id"), plan = find(plans, "revision_id");
    const use = find(uses, "use_id");
    if (!wish || !problem || !plan || values.use_id && !use || anchor.problem && problem.problem_id !== anchor.problem ||
        anchor.revision && plan.revision_id !== anchor.revision) return "希望と課題、確定した計画の版を確認してください。";
    const body = {...request, values: {wish_id: wish.wish_id, wish_version: wish.version, problem_id: problem.problem_id,
      problem_version: problem.version, revision_id: plan.revision_id, plan_version: plan.version, use_id: use?.use_id ?? null,
      use_version: use?.version ?? null, goal: values.goal, review_on: values.review_on, reason: values.reason}};
    return {body, review: [["本人の希望", wish.quote], ["課題", problem.title], ["計画", goalPlanLabel(plan)], ["目標", values.goal],
      ["見直し予定日", values.review_on], ["使用回", use && goalUseLabel(use)], ["理由", values.reason]]};
  }});
  const key = anchor.problem ? "problem_id" : "revision_id";
  form.querySelector('[name="' + key + '"]').disabled = true;
  const wish = form.querySelector('[name="wish_id"]'), words = el("p", "", "hc-note", {role: "status"});
  wish.dataset.draftChange = "true";
  wish.parentNode.after(words);
  const sync = () => {words.textContent = wishes.find(w => w.wish_id === Number(wish.value))?.quote || "";};
  wish.addEventListener("change", sync);
  sync();
  return form;
}

function wishGoals(patient, anchor, openPlan, openUse) {
  return pharmacyReadPanel(patient, "本人の目標と介入後の経過", async (reload, current) => {
    const valid = () => current() && wishAccess();
    if (!valid()) return el("p", "ログインした薬剤師が確認できます。", "hc-quiet");
    const data = await api("hc/pharmacy/wish-goals", {patient, ...anchor});
    if (!valid() || data.patient_id !== patient || data.items.some(row => row.patient_id !== patient)) throw new Error();
    const box = el("div", null, "care-reviews goal-progress");
    if (!data.items.length) box.append(el("p", "この記録に結んだ目標はありません。", "hc-quiet"));
    for (const row of data.items) {
      if (row.unavailable) {
        box.append(el("p", "希望が変更されたか、利用できなくなりました。", "hc-quiet"));
        continue;
      }
      const {plan, use, problem, wish, reports} = row;
      const status = row.withdrawn ? "撤回済み" : row.replaced_by ? "変更前" : row.stale ? "要再確認" :
        row.review_on ? "見直し予定　" + row.review_on : "見直し予定日なし";
      const heard = reports.some(r => r.respondent === "patient");
      const detail = el("details", null, "rx-record", el("summary", null, "goal-summary",
        el("strong", row.goal), el("span", status), heard ? null : el("span", "本人の実感は未聴取です。", "hc-quiet")),
        el("p", null, "goal-wish hc-note", el("strong", "本人の希望　"), wish.quote,
          el("span", "発言日　" + (wish.observed_on || "不明"), "hc-quiet")));
      if (data.editable && !row.withdrawn && !row.replaced_by && !row.stale)
        detail.append(rxPaperAction("経過を記録", () => goalFeedback(patient, row, reload, valid)));
      for (const role of new Set(["patient", "family", "pharmacist", ...reports.map(r => r.respondent)])) {
        for (const r of reports.filter(entry => entry.respondent === role)) {
          detail.append(el("div", null, "goal-voice",
            el("div", null, "goal-attribution", el("strong", [GOAL_VOICES[role] || "出所不明", r.respondent_name].filter(Boolean).join("　")),
              el("span", r.observed_on || "日付不明", "hc-quiet")),
            el("div", null, "", el("p", r.words, "hc-note"),
              el("span", "記録者 " + r.author, "hc-quiet"))));
        }
      }
      detail.append(el("div", null, "goal-links", kv([["課題", problem?.title],
        ["計画", plan && goalPlanLabel(plan)], ["使用回", use && goalUseLabel(use)],
        ["記録", row.author + " ・ " + postTime(row.created_at)], ["理由", row.reason]])));
      if (plan && openPlan && !anchor.revision) detail.append(pharmacyReadPanel(patient, "関連する確定計画を読む", async () => {
        const {revision} = await api("hc/pharmacy/care-plan-revisions",
          {patient_id: patient, id: plan.plan_id, version: plan.current_version, revision_id: plan.revision_id});
        if (!valid() || revision.patient_id !== patient || revision.revision_id !== plan.revision_id ||
            revision.version !== row.plan_version || revision.plan_id !== plan.plan_id) throw new Error();
        return openPlan(revision.fields);
      }, {current: valid}));
      if (use && openUse && !anchor.use) detail.append(openUse({patient_id: patient, inquiry_id: use.inquiry_id,
        version: use.inquiry_version, fromProblem: true}, use));
      if (problem && !anchor.problem) detail.append(el("button", "関連する課題を開く", "text-button", {type: "button", onclick: () => {
        if (!valid()) return;
        const actor = hc.actor;
        setScreen("patients", {patient, tab: "edit", section: "problems", onShown: tab => {
          if (tab === "edit" && hc.actor === actor && hc.patient === patient)
            hc.page?.querySelector('[data-register-section="problems"]')?.openProblem?.(problem.problem_id, problem.version, "");
        }});
      }}));
      if (data.editable && !row.withdrawn && !row.replaced_by) {
        detail.append(el("div", null, "card-actions",
          rxPaperAction("目標を変更", () => goalEditor(patient, anchor, data, reload, valid, row)),
          rxPaperAction("目標を撤回", () => goalEditor(patient, anchor, data, reload, valid, row, true))));
      }
      box.append(detail);
    }
    if (data.editable) box.append(rxPaperAction("目標を結ぶ", () => goalEditor(patient, anchor, data, reload, valid)));
    return box;
  }, {className: "care-history"});
}
