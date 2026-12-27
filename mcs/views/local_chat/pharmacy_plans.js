"use strict";
// The plan, its confirmed snapshots, and today's supporting records have different time bases.
const PLAN_GROUPS = [
  ["管理と指導", [["management", "薬剤の管理方法"], ["guidance", "指導の内容"], ["frequency", "訪問頻度"], ["valid_from", "開始日"]]],
  ["病名と方針", [["disease", "計画の病名"], ["policy", "薬学的管理の方針"]]],
  ["医師の指示", [["instructed_by", "指示した医師"], ["instructed_on", "指示日"], ["instruction_note", "指示の内容"]]],
  ["同意と説明", [["consent_on", "同意日"], ["consent_note", "同意の記録"],
    ["first_explanation_on", "初回説明日"], ["emergency_doc_on", "緊急時の文書の日付"]]],
];
const PLAN_FIELDS = PLAN_GROUPS.flatMap(([, fields]) => fields);
const PLAN_PRINT_HINT = "計画から書面に載るのは管理方法、指導の内容、訪問頻度、指示した医師です。病名は台帳の病名を使います。";
function planInfo(plan) {
  const fields = PLAN_FIELDS.map(([key, title]) => [title, plan[key]]).filter(([, text]) => text?.trim());
  return el("div", null, "pharmacy-record-text", fields.length ? kv(fields) : el("p", "記入された項目はありません。", "hc-quiet"));
}
function planDiff(from, to, before, after) {
  const changes = PLAN_FIELDS.filter(([key]) => (from[key] || "") !== (to[key] || ""));
  if (!changes.length) return el("p", "記載内容は同じです。", "hc-quiet");
  const rows = changes.map(([key, title]) => el("div", null, "plan-change",
    el("b", title), kv([[before, from[key] || "未入力"], [after, to[key] || "未入力"]])));
  return el("div", null, "pharmacy-record-text", rows);
}
function planQuery(plan) {
  return {id: plan.plan_id, version: plan.version, patient_id: plan.patient_id};
}
function planHistory(plan) {
  const box = el("div", null, "plan-history");
  const read = async () => {
    box.replaceChildren(el("p", "確定した版を読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const {revisions} = await api("hc/pharmacy/care-plan-revisions", planQuery(plan));
      if (!box.isConnected) return;
      box.replaceChildren();
      if (!revisions.length) box.append(el("p", "まだ確定した版はありません。", "hc-quiet"));
      for (const revision of revisions.slice().reverse()) {
        const person = hc.staff.find(s => s.staff_id === revision.actor);
        const by = person ? staffRef(person)[1] : "職員ID " + revision.actor;
        const same = plan.version === revision.version;
        const title = `第${revision.version}版`;
        const label = `${title}　${postTime(revision.created_at)}　${by}`;
        if (same) {
          box.append(el("p", label + "（表示中の版）", "hc-quiet"));
          continue;
        }
        box.append(pharmacyEvidence(label, async () => {
          const result = await api("hc/pharmacy/care-plan-revisions", {...planQuery(plan), revision_id: revision.revision_id});
          const prior = result.revision;
          if (prior.revision_id !== revision.revision_id || prior.version !== revision.version) throw new Error("確定した版を確認できません。");
          return el("div", null, "plan-compare", el("h4", `${title}から第${plan.version}版への変更`),
            planDiff(prior.fields, plan, title, `第${plan.version}版`),
            el("details", null, "review-evidence", el("summary", `${title}の記載内容`), planInfo(prior.fields)));
        }));
      }
    } catch (error) {
      box.replaceChildren(readProblem("確定履歴を読み込めませんでした。", error, read));
    }
  };
  read();
  return box;
}
function planSources(plan) {
  return pharmacyEvidence("処方の違いと訪問記録を参照", async () => {
    const data = await api("hc/pharmacy/care-plan-review", planQuery(plan));
    if (data.base.plan_id !== plan.plan_id || data.base.version !== plan.version || data.base.patient_id !== plan.patient_id)
      throw new Error("計画が変わりました。画面を読み直してください。");
    const view = el("div", null, "plan-compare", el("h4", "直近の処方と前回の処方"),
      data.prescription && kv([["直近", rxComparisonLabel(data.prescription)],
        ["比較元", rxComparisonLabel(data.previous)]]),
      el("p", data.prescription_diff, "hc-note"), el("h4", "計画の更新後に作成した訪問記録"),
      el("p", `${postTime(plan.updated_at)} より後に入力した服薬・体調・残薬・指導の要点です。`, "hc-quiet"));
    if (!data.record_highlights.length) view.append(el("p", "該当する訪問記録はありません。", "hc-quiet"));
    for (const record of data.record_highlights) {
      view.append(el("b", `${visitWhen(record)} ・ 記録ID ${record.record_id} ・ ${record.status === "draft" ? "下書き" : "確定"}`),
        el("p", record.summary, "hc-note"));
    }
    return view;
  });
}
function planMaterials(patientId, readPart = api) {
  const area = el("div", null, "plan-materials");
  const read = async () => {
    area.replaceChildren(el("p", "台帳の登録状況を確認しています…", "hc-quiet", {role: "status"}));
    try {
      const {available, materials} = await readPart("hc/pharmacy/care-plan-materials", {patient: patientId, summary: "1"});
      if (!area.isConnected) return;
      // Older servers return the full materials even when only the registration status was requested.
      const flags = available ?? {conditions: !!materials.conditions.length, prescriptions: !!materials.prescriptions.length,
        coverage: !!materials.coverage, pharmacists: !!materials.pharmacists.length};
      const labels = {conditions: "病名", prescriptions: "処方", coverage: "保険", pharmacists: "担当の薬剤師"};
      const missing = [];
      for (const [key, label] of Object.entries(labels)) {
        if (typeof flags[key] !== "boolean") throw new Error("取得できなかった項目があります。");
        if (!flags[key]) missing.push(label);
      }
      area.replaceChildren();
      if (missing.length) area.append(el("p", `登録内容に未登録の項目　${missing.join("、")}。計画書には「未登録」と表示します。`, "hc-quiet"));
    } catch (error) {
      area.replaceChildren(readProblem("計画書に使う台帳の登録状況を確認できませんでした。", error, read));
    }
  };
  read();
  return area;
}
function planPrepChanges(patientId, input) {
  return pharmacyEvidence("調剤方法の変更（日付・理由）", async () => {
    const {items, unreadable, more} = await api("hc/pharmacy/prep-changes", {patient_id: patientId});
    const box = el("div"), message = el("p", "", "hc-quiet", {role: "status"});
    if (unreadable) box.append(rxPrepWarning(unreadable));
    else if (!items.length) box.append(el("p", "変更の記録はありません。"));
    if (more) box.append(el("p", "新しい変更を20件まで表示しています。", "hc-quiet"));
    for (const item of items) {
      const source = item.kind === "default" ? "いつもの調剤方法" : "処方";
      const line = item.date + " " + source + " " + item.text + "（理由 " + item.reason + "）";
      if (!input) {box.append(el("p", line)); continue;}
      const copy = el("button", "管理方法に追記", "button", {type: "button"});
      copy.onclick = () => {
        if (input.value.split("\n").includes(line)) {
          message.textContent = "同じ内容がすでにあります。";
          return;
        }
        const next = input.value ? input.value + "\n" + line : line;
        if (next.length > input.maxLength) {
          message.textContent = "「薬剤の管理方法」の字数を超えるため、追記できません。";
          return;
        }
        input.value = next;
        input.dispatchEvent(new Event("input", {bubbles: true}));
        message.textContent = "「薬剤の管理方法」に追記しました。保存前に内容を確認してください。";
        input.focus();
      };
      box.append(el("div", null, "hc-inline", el("p", line), copy));
    }
    box.append(message);
    return box;
  });
}
function carePlanForm(patientId, plan, limits, reload) {
  const revise = plan?.status === "confirmed";
  const title = revise ? "確定した計画を見直す" : plan ? "計画の下書きを編集" : "計画の新規作成";
  const form = el("form", null, "pharmacy-note-form plan-form", {noValidate: true});
  const issues = formProblems(form);
  const actions = recordActions(title, () => leaveEditors(form, reload));
  form.append(el("h4", title), rxPatientHeading(patientId));
  if (plan) form.append(el("p", planRef(plan), "visit-context"), planSources(plan));
  if (revise) form.append(el("p", "見直しを保存すると、この計画は下書きに戻ります。確定した内容は履歴に残ります。", "hc-caution"));
  form.append(el("p", PLAN_PRINT_HINT, "hc-quiet"), issues.summary);
  const inputs = new Map();
  for (const [heading, items] of PLAN_GROUPS) {
    const group = el("fieldset", null, "note-group", el("legend", heading));
    for (const [key, title] of items) {
      const limit = limits[key];
      const wrap = field([key, title, limit ? "textarea" : "date"], plan?.[key], "care-plan");
      const input = wrap.querySelector("[name]");
      if (limit) {
        input.rows = limit > 200 ? 3 : 2;
        input.maxLength = limit;
        wrap.append(el("small", `${limit}字まで`, "hc-quiet"));
      } else {
        input.max = "9999-12-31";
      }
      inputs.set(key, input);
      group.append(wrap);
      if (key === "management") group.append(planPrepChanges(patientId, input));
    }
    actions.controls.append(group);
  }
  actions.controls.append(el("button", plan ? "変更内容を確認" : "下書きを確認", "button button-primary", {type: "submit"}));
  form.append(actions.box);
  const reset = guardForm(form, title);
  form.onsubmit = event => {
    event.preventDefault();
    const values = {}, problems = [];
    for (const [key, title] of PLAN_FIELDS) {
      const input = inputs.get(key);
      values[key] = input.value;
      if (!limits[key] && !input.validity.valid) problems.push({input, text: `${title}を正しい日付で入力してください。`});
    }
    if (issues.show(problems)) return;
    if (plan && PLAN_FIELDS.every(([key]) => (plan[key] || "") === values[key])) {
      actions.message.textContent = "変更された項目がありません。";
      return;
    }
    const fields = [rxPatient(patientId)];
    if (plan) fields.push(["変更する計画", planRef(plan)]);
    const next = plan ? planDiff(plan, values, "保存済み", "変更後") : planInfo(values);
    const body = plan ? {id: plan.plan_id, expected_version: plan.version, values} : {values: {...values, patient_id: patientId}};
    return actions.submit({op: `pharmacy/care-plan.${revise ? "revise" : plan ? "update" : "create"}`, body,
      review: {title: revise ? "見直した計画を下書きに戻しますか？" : "計画の下書きを保存しますか？",
        fields, controls: [next],
        description: revise ? "変更した項目を表示しています。この計画は再確定まで下書きです。元の確定版は履歴で確認できます。" :
          plan ? "変更した項目だけを表示しています。下書きのまま保存します。" : "この操作では計画を確定しません。",
        accept: "下書きを保存"},
      saved: "計画の下書きを保存しました。", clearDraft: reset});
  };
  return form;
}
function planReading(plan, reload, editable) {
  const box = el("div", null, "note-confirm", planInfo(plan), el("p", PLAN_PRINT_HINT, "hc-quiet"));
  // When the edit tab is unavailable, keep its read-only references with the saved plan.
  if (!editable) box.append(planSources(plan), planPrepChanges(plan.patient_id));
  const draft = plan.status === "draft";
  const movable = canChange("pharmacy.care_plan", plan.status, draft ? "confirmed" : "draft");
  if (movable && draft && canConfirmClinical()) {
    const decide = recordActions("計画の確定", reload);
    const confirm = el("button", "計画を確定する", "button", {type: "button"});
    confirm.onclick = () => {
      if (!canConfirmClinical() || !rxProfession()) return;
      return decide.submit({op: "pharmacy/care-plan.confirm", body: {id: plan.plan_id, expected_version: plan.version},
        review: {title: "計画を確定しますか？", fields: [rxPatient(plan.patient_id), ["対象", planRef(plan)]],
          controls: [planInfo(plan)], description: "この内容を確定履歴に残します。書面の発行は別の操作です。",
          accept: "計画を確定"}, saved: "計画を確定しました。"});
    };
    decide.controls.append(restrictToActor(confirm, rxProfession));
    box.append(restrictToActor(el("p", "計画の確定は薬剤師が行います。", "hc-quiet"), () => !rxProfession()), decide.box);
  } else if (movable && canWriteNonclinical() && !canConfirmClinical()) {
    box.append(el("p", draft ? "計画の確定は、薬剤師が常駐モードでログインして行います。" :
      "確定した計画を見直すには、常駐モードでログインしてください。", "hc-quiet"));
  }
  box.append(planDocumentAction(plan.patient_id, plan, reload));
  return box;
}
function planEntry(plan, latest, limits, reload) {
  const draft = plan.status === "draft";
  const entry = el("details", null, "pharmacy-entry plan-entry");
  const header = el("summary", null, "pharmacy-entry-head",
    el("b", `計画 ${plan.plan_id} ・ 第${plan.version}版`),
    el("span", plan.valid_from ? `${plan.valid_from}から` : "開始日未入力"),
    el("span", plan.disease || "計画の病名は未入力", "hc-quiet"),
    el("strong", draft ? "下書き" : latest ? "直近の確定" : "確定", draft ? "hc-caution" : "hc-quiet"));
  const body = el("div", null, "pharmacy-entry-body");
  entry.append(header, body);
  entry.ontoggle = () => {
    if (!entry.open || body.childElementCount) return;
    const by = hc.staff.find(s => s.staff_id === plan.confirmed_by);
    const confirmed = !draft && plan.confirmed_at;
    body.append(el("p", confirmed ? `確定　${postTime(plan.confirmed_at)}　${by ? staffRef(by)[1] : "職員ID " + plan.confirmed_by}` :
      `更新　${postTime(plan.updated_at)}`, "hc-quiet"));
    const editable = draft ? canDraftClinical() : canConfirmClinical() && canChange("pharmacy.care_plan", plan.status, "draft");
    const panels = new Map([["read", ["計画の内容", () => planReading(plan, reload, editable)]]]);
    if (editable) {
      panels.set("edit", [draft ? "下書きを編集" : "見直す", () => carePlanForm(plan.patient_id, plan, limits, reload)]);
    }
    panels.set("history", ["確定履歴", () => planHistory(plan)]);
    recordTasks(body, `計画 ${plan.plan_id}`, "pharmacy-note", panels, "read", reload);
  };
  return registerRecord(entry, plan, "plan_id");
}
function pharmacyPlans(patientId, current, readPart = api) {
  const title = "薬学的管理指導計画";
  const read = () => readPart("hc/pharmacy/care-plans", {patient_id: patientId});
  const part = pharmacyPart(title, current, read, (data, reload) => {
    const review = data.review;
    const latest = data.current;
    const region = el("div", null, "pharmacy-notes-wrap");
    if (canDraftClinical()) {
      const add = adder("＋ 計画を作る", () => carePlanForm(patientId, null, data.limits, reload));
      region.append(add.button, add.area);
    } else {
      region.append(el("p", canWriteNonclinical() ? "計画の下書きを作成・編集するには、常駐モードでログインしてください。" :
        "閲覧のみです。保存済みの計画と確定履歴を確認できます。", "hc-quiet"));
    }
    const list = el("div", null, "pharmacy-notes");
    if (!data.plans.length) list.append(el("p", "この患者の計画はまだありません。下書きを作成後、薬剤師が確定します。", "hc-quiet"));
    if (latest && review.deadline) {
      const due = ["overdue", "due_soon"].includes(review.state);
      const timing = review.days < 0 ? `期限を${-review.days}日経過` : review.days === 0 ? "本日が期限" : `あと${review.days}日`;
      region.append(el("p", `計画 ${latest.plan_id} の見直し期限　${review.deadline}（${timing}）`, due ? "hc-caution" : "hc-quiet"));
    } else if (data.plans.length) region.append(el("p", "現在の計画はすべて下書きです。", "hc-quiet"));
    region.append(planMaterials(patientId, readPart), list);
    for (const plan of data.plans) list.append(planEntry(plan, plan.plan_id === latest?.plan_id, data.limits, reload));
    return region;
  });
  return registerCard(title, [part.box], part.ready);
}
