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
function planHistory(plan, proposal = null) {
  const box = el("div", null, "plan-history");
  const read = async () => {
    const current = rxPaperReadGuard();
    box.replaceChildren(el("p", "確定した版を読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const {revisions} = await api("hc/pharmacy/care-plan-revisions", planQuery(plan));
      if (!box.isConnected) return;
      if (!current()) throw new Error("閲覧範囲か操作する職員が変わりました。");
      box.replaceChildren();
      if (!revisions.length) box.append(el("p", "まだ確定した版はありません。", "hc-quiet"));
      for (const revision of revisions.slice().reverse()) {
        const person = hc.staff.find(s => s.staff_id === revision.actor);
        const by = person ? staffRef(person)[1] : "職員ID " + revision.actor;
        const same = plan.version === revision.version;
        const title = `第${revision.version}版`;
        const label = `${title}　${postTime(revision.created_at)}　${by}`;
        box.append(pharmacyEvidence(label + (same ? "（表示中の版）" : ""), async () => {
          if (!current()) return null;
          const {revision: prior, outputs} = await api("hc/pharmacy/care-plan-revisions",
            {...planQuery(plan), revision_id: revision.revision_id});
          if (!current() || prior.revision_id !== revision.revision_id || prior.version !== revision.version ||
              prior.patient_id !== plan.patient_id || prior.plan_id !== plan.plan_id) return null;
          const target = proposal ? "入力中の案" : `第${plan.version}版（${plan.status === "draft" ? "下書き" : "確定"}）`;
          const view = el("div", null, "plan-compare");
          if (proposal || !same) {
            const comparison = el("div", null, "plan-comparison");
            comparison.updateProposal = () => comparison.replaceChildren(
              planDiff(prior.fields, proposal ? proposal() : plan, title, target));
            comparison.updateProposal();
            view.append(el("h4", `${title}から${target}への変更`), comparison);
          }
          view.append(el("details", null, "review-evidence", {open: same && !proposal},
            el("summary", `${title}の記載内容`), planInfo(prior.fields)));
          const paper = el("div", null, "hc-quiet", el("p", "当時の書面を再現できません。発行記録は印刷や提供の完了を示しません。"));
          for (const output of outputs) paper.append(el("p",
            `発行記録 ${output.output_id} ・ ${postTime(output.at)} ・ 職員ID ${output.actor_staff_id}`));
          view.append(paper);
          if (!proposal) view.append(planCurrentMaterials(plan.patient_id),
            wishGoals(plan.patient_id, {revision: prior.revision_id, version: prior.version}, planInfo, proposalOutcomes));
          return view;
        }));
      }
    } catch (error) {
      box.replaceChildren(readProblem("確定履歴を読み込めませんでした。", error, read));
    }
  };
  read();
  return box;
}
function planCurrentMaterials(patientId) {
  return pharmacyEvidence("現在の資料と訪問日を確認", async () => {
    const current = rxPaperReadGuard();
    const {materials: data} = await api("hc/pharmacy/care-plan-materials", {patient: patientId, summary: "review"});
    if (!current() || data?.patient_id !== patientId || !isDayValue(data.as_of)) return null;
    const {dates, conditions, prescriptions, pharmacists, coverage_label: coverage, plan_id: currentId} = data;
    const illness = conditions.map(row => row.name + (row.ended_on ? "（終了）" : ""));
    const view = el("div", null, "plan-compare", el("h4", `台帳の情報 ・ 基準日 ${data.as_of}`),
      kv([["依頼受付日", dates.received || "未登録"], ["初回訪問日", dates.first_visit || "記録なし"],
        [currentId ? `見直し期限（計画 ${currentId}）` : "見直し期限", dates.review || "確定した計画なし"],
        ["次回訪問日", dates.next_visit || "予定なし"], ["病歴", illness.join("、") || "未登録"],
        ["保険", coverage || "未登録"], ["担当の薬剤師", pharmacists.map(row => row.name).join("、") || "未登録"]]),
      el("h4", "直近の処方（最大5件）"));
    if (!prescriptions.length) view.append(el("p", "未登録", "hc-quiet"));
    for (const rx of prescriptions) {
      view.append(el("b", rxComparisonLabel(rx) || `処方 ${rx.prescription_id}`),
        el("p", rx.lines.map(line => line.drug_name).join("、") || "未登録", "hc-note"));
    }
    return view;
  });
}
function planReviewMaterials(patientId) {
  const actor = hc.actor;
  const problems = pharmacyEvidence("薬学的課題を参照（見直し材料）", async () => {
    const current = rxPaperReadGuard();
    const data = await api("hc/pharmacy/problems", {patient: patientId, status: "tracking"});
    if (!current() || !Array.isArray(data?.items)) return null;
    const view = el("div", null, "plan-compare",
      el("p", "見直し材料としての参照のみです。課題の確認だけで計画は変更・確定されません。", "hc-quiet"));
    if (!data.items.length) view.append(el("p", "追跡中の薬学的課題はありません。", "hc-quiet"));
    for (const item of data.items) {
      if (item.patient_id != null && item.patient_id !== patientId) return null;
      const open = el("button", "課題を開く", "text-button", {type: "button", onclick: () => {
        if (!current()) return;
        setScreen("patients", {patient: patientId, tab: "edit", section: "problems", onShown: tab => {
          if (tab !== "edit" || hc.actor !== actor || hc.patient !== patientId) return;
          hc.page?.querySelector('[data-register-section="problems"]')?.openProblem?.(item.problem_id, item.version);
        }});
      }});
      view.append(el("div", null, "hc-inline",
        el("b", item.title),
        item.started_on ? el("span", "開始　" + item.started_on, "hc-quiet") : null, open));
    }
    view.append(el("button", "薬学的課題の一覧を開く", "text-button", {type: "button", onclick: () => {
      if (current()) setScreen("patients", {patient: patientId, tab: "edit", section: "problems"});
    }}));
    return view;
  });
  const outcomes = pharmacyEvidence("未評価の介入・再評価を参照（見直し材料）", async () => {
    const current = rxPaperReadGuard();
    const data = await api("hc/pharmacy/outcomes", {patient: patientId, filter: "pending", offset: 0});
    if (!current() || !Array.isArray(data?.items) || data.items.some(row => row.patient_id !== patientId)) return null;
    const view = el("div", null, "plan-compare",
      el("p", `未評価の介入 ${data.count ?? data.items.length}件。見直し材料としての参照のみです。確認だけで計画の変更・予約・報告は行いません。`, "hc-quiet"));
    if (!data.items.length) view.append(el("p", "未評価の介入はありません。", "hc-quiet"));
    for (const row of data.items) {
      view.append(proposalOutcomes({patient_id: patientId, inquiry_id: row.inquiry_id,
        version: row.inquiry_version, fromProblem: true}, null, current));
    }
    view.append(el("button", "提案・照会と再評価を開く", "text-button", {type: "button", onclick: () => {
      if (current()) setScreen("patients", {patient: patientId, tab: "edit", section: "inquiries"});
    }}));
    return view;
  });
  return el("div", null, "plan-review-materials", problems, outcomes);
}
function planSources(plan) {
  return pharmacyEvidence("処方の違いと訪問記録を参照", async () => {
    const current = rxPaperReadGuard();
    const data = await api("hc/pharmacy/care-plan-review", planQuery(plan));
    if (!current() || data.base.plan_id !== plan.plan_id || data.base.version !== plan.version || data.base.patient_id !== plan.patient_id)
      throw new Error("計画が変わりました。画面を更新してください。");
    const view = el("div", null, "plan-compare", el("h4", "直近の処方と前回の処方"));
    if (data.prescription) {
      const fields = [["直近", rxComparisonLabel(data.prescription)]];
      // The comparison text identifies which prescription could not be read.
      if (!["unreadable_targets", "unreadable_direction"].includes(data.comparison_state)) {
        fields.push(["比較元", rxComparisonLabel(data.previous, data.comparison_state)]);
      }
      view.append(kv(fields));
    }
    view.append(el("p", data.prescription_diff, "hc-note"), el("h4", "計画の更新後に作成した訪問記録"),
      el("p", `${postTime(plan.updated_at)} より後に新しく作成した記録です。以前の訪問の後日入力を含み、訂正だけの記録は含みません。`, "hc-quiet"));
    if (!data.record_highlights.length) view.append(el("p", "該当する訪問記録はありません。", "hc-quiet"));
    for (const record of data.record_highlights) {
      view.append(el("b", `${visitWhen(record)} ・ 記録ID ${record.record_id} ・ ${record.status === "draft" ? "下書き" : "確定"}`));
      if (record.created_at) view.append(el("p", `作成　${postTime(record.created_at)}`, "hc-quiet"));
      view.append(el("p", record.summary, "hc-note"));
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
        if (input.readOnly) {
          message.textContent = "先に比較欄で残す管理方法を選んでください。";
          return;
        }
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
// Refresh the baseline separately from the proposal. Omitted fields follow the latest checked row.
function planConflicts(area, inputs, original, latest) {
  const unresolved = new Map();
  area.replaceChildren(el("h4", `台帳の最新の計画 ・ ${planRef(latest)}`));
  for (const [key, title] of PLAN_FIELDS) {
    const input = inputs.get(key), from = original[key] || "", saved = latest[key] || "";
    if (from === saved || input.value === saved) continue;
    if (input.value === from) {
      input.value = saved;
      continue;
    }
    const row = el("div", null, "plan-change", el("b", title),
      kv([["台帳の最新の内容", saved || "未入力"], ["入力した内容", input.value || "未入力"]]));
    const use = (label, replace) => {
      const button = el("button", label, "button", {type: "button", "aria-label": title + "　" + label});
      button.onclick = () => {
        if (replace) input.value = saved;
        input.readOnly = false;
        unresolved.delete(key);
        row.replaceChildren(el("p", `${title}　${label}を選択しました。`, "hc-quiet"));
        input.dispatchEvent(new Event("input", {bubbles: true}));
        if (unresolved.size) unresolved.values().next().value.focus();
        else input.focus();
      };
      return button;
    };
    input.readOnly = true;
    const keep = use("入力を残す", false);
    unresolved.set(key, keep);
    row.append(el("div", null, "hc-inline", keep, use("台帳の内容を使う", true)));
    area.append(row);
  }
  area.append(el("details", null, "review-evidence", el("summary", "編集を始めてから台帳で変わった項目"),
    planDiff(original, latest, "編集開始時", "台帳の最新の内容")));
  return unresolved;
}
function carePlanForm(patientId, plan, limits, reload, screen) {
  const revise = plan?.status === "confirmed";
  const title = revise ? "確定した計画を見直す" : plan ? "計画の下書きを編集" : "計画の新規作成";
  const form = el("form", null, "pharmacy-note-form plan-form", {noValidate: true});
  const issues = formProblems(form);
  let savedId = plan?.plan_id;
  const actions = recordActions(title, () => leaveEditors(form, () => reload(savedId)));
  form.append(el("h4", title), rxPatientHeading(patientId));
  const inputs = new Map(), here = hc.actor ? careScopeGuard() : careRangeGuard();
  const patient = ledgerPatient(patientId);
  if (patient?.name && typeof patientEvidenceSearch === "function") {
    const owner = patientWriteGuard(patientId);
    form.append(patientEvidenceSearch(patient, () => screen() && owner() && form.isConnected, screen.signal));
  }
  const reference = el("div", null, "plan-reference");
  const proposal = () => Object.fromEntries([...inputs].map(([key, input]) => [key, input.value]));
  const references = () => {
    reference.replaceChildren();
    if (plan) {
      const history = el("details", null, "review-evidence", el("summary", "確定履歴と入力中の案を比較"));
      history.ontoggle = () => {
        if (history.open && history.childElementCount === 1) history.append(planHistory(plan, proposal));
      };
      reference.append(el("p", planRef(plan), "visit-context"), history, planSources(plan));
      if (plan.hearing_review?.length) reference.append(planHearingReview(plan, inputs));
    }
    reference.append(planCurrentMaterials(patientId), planReviewMaterials(patientId));
    if (plan?.status === "confirmed") reference.append(el("p",
      "見直しを保存すると、この計画は下書きに戻ります。確定した内容は履歴に残ります。", "hc-caution"));
  };
  references();
  form.append(reference);
  form.addEventListener("input", () => {
    for (const view of reference.querySelectorAll(".plan-comparison")) view.updateProposal();
  });
  form.append(el("p", PLAN_PRINT_HINT, "hc-quiet"), issues.summary);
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
  const conflicts = el("div", null, "plan-conflicts");
  let unresolved = new Map();
  actions.controls.append(conflicts, el("button", plan ? "変更内容を確認" : "下書きを確認", "button button-primary", {type: "submit"}));
  form.append(actions.box);
  const reset = guardForm(form, title);
  const bindPlan = () => bindEditorDraft(form, ["carePlan", patientId, plan?.plan_id ?? null, plan?.version ?? 0, plan?.status ?? "create"]);
  bindPlan();
  const latestPlan = async current => {
    const failed = "最新の計画を確認できませんでした。入力は残っています。もう一度、変更内容を確認してください。";
    try {
      const {plans} = await api("hc/pharmacy/care-plans", {patient_id: patientId});
      const latest = plans.find(row => row.patient_id === patientId && row.plan_id === plan.plan_id);
      if (!current() || !form.isConnected || !latest || latest.version <= plan.version ||
          !(latest.status === "draft" ? canDraftClinical() : latest.status === "confirmed" && canConfirmClinical()))
        return failed;
      const values = proposal(), original = plan;
      plan = latest;
      form.querySelector("h4").textContent = plan.status === "confirmed" ? "確定した計画を見直す" : "計画の下書きを編集";
      // Capture the server values for the leave guard before restoring local edits.
      for (const [key, input] of inputs) input.value = latest[key] || "";
      reset();
      bindPlan();
      for (const [key, input] of inputs) input.value = values[key];
      unresolved = planConflicts(conflicts, inputs, original, latest);
      reset.compare();
      references();
      if (unresolved.size) requestAnimationFrame(() => {
        if (current() && document.activeElement === actions.message) unresolved.values().next().value?.focus();
      });
      return unresolved.size ? "同じ項目が台帳でも変わりました。比較欄で残す内容を選んでください。" :
        "ほかの変更を反映しました。入力を確認してから、もう一度保存してください。";
    } catch {return failed;}
  };
  form.onsubmit = event => {
    event.preventDefault();
    if (!here()) {actions.message.textContent = WRITE_GUARD_MOVED; return;}
    if (unresolved.size) {unresolved.values().next().value.focus(); return;}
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
    const current = patientWriteGuard(patientId);
    const revising = plan?.status === "confirmed";
    // Older releases replace every value. Keep a complete row on the wire when switching back.
    const body = plan ? {id: plan.plan_id, patient: patientId, expected_version: plan.version, values,
      reviewed_fields: Object.keys(values).filter(key => values[key] !== (plan[key] || ""))} :
      {values: {...values, patient_id: patientId}};
    return actions.submit({op: `pharmacy/care-plan.${revising ? "revise" : plan ? "update" : "create"}`, body,
      review: {title: revising ? "見直した計画を下書きに戻しますか？" : "計画の下書きを保存しますか？",
        fields, controls: [next],
        description: revising ? "変更した項目を表示しています。この計画は再確定まで下書きです。元の確定版は履歴で確認できます。" :
          plan ? "変更した項目だけを表示しています。下書きのまま保存します。" : "この操作では計画を確定しません。",
        accept: "下書きを保存"},
      verify: ({record}) => {
        if (record?.patient_id !== patientId || !record.plan_id || record.status !== "draft" ||
            (plan && record.plan_id !== plan.plan_id) || record.version !== (plan ? plan.version + 1 : 1)) return false;
        savedId = record.plan_id;
        return true;
      },
      onReviewChanged: plan ? () => latestPlan(current) : null,
      saved: "計画の下書きを保存しました。", clearDraft: reset}, {guard: current});
  };
  return form;
}
function planHearingReview(plan, inputs = null) {
  const box = el("div", null, "plan-compare", el("h4", "聞き取りを使った欄の見直し"),
    el("p", "発言の内容・利用の許可・引用範囲を確認できません。該当する引用を外して下書きを保存してください。", "hc-caution"));
  const same = careScopeGuard(), patient = plan.patient_id;
  const current = () => box.isConnected && same() && hc.patient === patient && scopeAllowsPatient(patient);
  for (const item of plan.hearing_review) {
    const {field, offset, length} = item;
    const title = PLAN_FIELDS.find(([key]) => key === field)?.[1] || "対象の欄";
    const original = el("button", "元の訪問を確認", "text-button", {type: "button", onclick: () => {
      if (current()) setScreen("patients", {patient, tab: "visits", section: {visit: item.visit_id, date: item.visit_date}});
    }});
    box.append(el("b", title), el("p", item.visit_date + " ・ 記録 " + item.fact_id + " 第" + item.fact_version +
      "版 ・ 計画の第" + item.target_version + "版で使用", "hc-quiet"), original);
    if (!inputs) continue;
    const message = el("p", "", "hc-quiet", {role: "status"});
    const known = Number.isSafeInteger(offset) && length > 0;
    if (!known) box.append(el("p", "引用箇所を特定できません。該当欄を空にして保存し、必要な内容だけを書き直してください。", "hc-quiet"));
    const focus = el("button", known ? "引用箇所を選択" : "該当欄を確認", "button", {type: "button", onclick: () => {
      const input = inputs.get(field);
      if (!current() || !input) return;
      input.focus();
      if (!known || input.value !== plan[field]) {
        message.textContent = "引用箇所を特定できません。入力を残しました。元の訪問と比べてください。";
        return;
      }
      const text = [...input.value];
      input.setSelectionRange(text.slice(0, offset).join("").length, text.slice(0, offset + length).join("").length);
    }});
    box.append(focus, message);
  }
  return box;
}
function planReading(plan, reload, editable) {
  const box = el("div", null, "note-confirm", planInfo(plan), el("p", PLAN_PRINT_HINT, "hc-quiet"));
  // When the edit tab is unavailable, keep its read-only references with the saved plan.
  box.append(planCurrentMaterials(plan.patient_id), planReviewMaterials(plan.patient_id));
  if (!editable) box.append(planSources(plan), planPrepChanges(plan.patient_id));
  const draft = plan.status === "draft";
  const movable = canChange("pharmacy.care_plan", plan.status, draft ? "confirmed" : "draft");
  if (plan.hearing_review?.length) {
    box.append(planHearingReview(plan));
    if (draft) box.append(el("p", "見直しが終わるまで計画を確定できません。", "hc-caution"));
  } else if (movable && draft && canConfirmClinical()) {
    const decide = recordActions("計画の確定", reload);
    const confirm = el("button", "計画を確定する", "button", {type: "button"});
    confirm.onclick = () => {
      if (!canConfirmClinical() || !rxProfession()) return;
      return decide.submit({op: "pharmacy/care-plan.confirm", body: {id: plan.plan_id, patient: plan.patient_id, expected_version: plan.version},
        review: {title: "計画を確定しますか？", fields: [rxPatient(plan.patient_id), ["対象", planRef(plan)]],
          controls: [planInfo(plan)], description: "この内容を確定履歴に残します。書面の発行は別の操作です。",
          accept: "計画を確定"}, saved: "計画を確定しました。"}, {guard: patientWriteGuard(plan.patient_id)});
    };
    decide.controls.append(restrictToActor(confirm, rxProfession));
    box.append(restrictToActor(el("p", "計画の確定は薬剤師が行います。", "hc-quiet"), () => !rxProfession()), decide.box);
  } else if (movable && canWriteNonclinical() && !canConfirmClinical()) {
    box.append(el("p", draft ? "計画の確定は、薬剤師が常駐モードでログインして行います。" :
      "確定した計画を見直すには、常駐モードでログインしてください。", "hc-quiet"));
  }
  if (plan.hearing_review?.some(item => ["management", "guidance"].includes(item.field)))
    box.append(el("p", "書面に載る欄を見直してから、現在の資料で再作成してください。", "hc-caution"));
  else box.append(planDocumentAction(plan.patient_id, plan, reload));
  return box;
}
function planEntry(plan, latest, limits, reload, current) {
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
      panels.set("edit", [draft ? "下書きを編集" : "見直す", () => carePlanForm(plan.patient_id, plan, limits, reload, current)]);
    }
    panels.set("history", ["確定履歴", () => planHistory(plan)]);
    recordTasks(body, `計画 ${plan.plan_id}`, "pharmacy-note", panels, "read", reload);
  };
  return registerRecord(entry, plan, "plan_id");
}
function planContactDeliveryStatus(patientId, doc, reload) {
  if (!doc) return null;
  const holder = el("div", null, "plan-contact-delivery");
  const {version: templateVersion, label: summary, caution} = contactDocDisplay(doc);
  holder.append(el("p", summary, caution ? "hc-caution" : "hc-quiet"));
  if (canWriteNonclinical()) {
    const actions = recordActions("連絡先文書の交付を記録", reload);
    const label = doc.status === "redelivery_candidate" ? "連絡先文書の渡し直しを記録" : "連絡先文書の交付を記録";
    const recordBtn = el("button", label, "text-button", {type: "button"});
    recordBtn.disabled = !templateVersion;
    recordBtn.onclick = () => !recordBtn.disabled && actions.submit(() => {
      const today = siteToday();
      const dayWrap = field(["delivered_on", "渡した日（必須）", "date"], today, "plan-delivered");
      const dayInput = dayWrap.querySelector("[name]");
      const methodWrap = field(["method", "渡し方", "select", {hand: "手渡し", bag: "薬袋に記載", mail: "郵送", other: "その他"}], "hand", "plan-delivered");
      const methodInput = methodWrap.querySelector("[name]");
      const recipientWrap = field(["recipient", "渡した相手（任意）", "text"], "", "plan-delivered");
      const recipientInput = recipientWrap.querySelector("[name]");
      recipientInput.maxLength = 100;
      return {
        op: "delivered-document.record",
        body: ans => ({values: {patient_id: patientId, doc_kind: doc.doc_kind || "pharmacy.emergency_contact_doc",
          template_version: templateVersion, delivered_on: ans.delivered_on, method: ans.method, recipient: ans.recipient, note: ""}}),
        review: {title: label, fields: [rxPatient(patientId), ["記録される版", `第${templateVersion}版`]],
          controls: [dayWrap, methodWrap, recipientWrap],
          collect: () => dayInput.value && /^\d{4}-\d{2}-\d{2}$/.test(dayInput.value)
            ? {delivered_on: dayInput.value, method: methodInput.value || "hand", recipient: recipientInput.value.trim()} : null,
          accept: "交付を記録"},
        saved: "連絡先文書の交付を記録しました。",
      };
    }, {guard: patientWriteGuard(patientId)});
    actions.controls.append(recordBtn);
    holder.append(actions.box);
  }
  return holder;
}
function pharmacyPlans(patientId, current, readPart = api) {
  const title = "薬学的管理指導計画";
  let selected = null;
  const read = () => readPart("hc/pharmacy/care-plans", {patient_id: patientId});
  const part = pharmacyPart(title, current, read, (data, reload) => {
    const review = data.review;
    const latest = data.current;
    const selectedId = selected?.current() ? selected.id : null;
    selected = null;
    const reopen = id => {
      if (id) selected = {id, current: patientWriteGuard(patientId)};
      return reload();
    };
    const region = el("div", null, "pharmacy-notes-wrap");
    if (canDraftClinical()) {
      const add = adder("＋ 計画を作る", () => carePlanForm(patientId, null, data.limits, reopen, current));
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
    const contactDelivery = planContactDeliveryStatus(patientId, data.contact_document, reload);
    region.append(planMaterials(patientId, readPart), ...(contactDelivery ? [contactDelivery] : []), list);
    for (const plan of data.plans) {
      const entry = planEntry(plan, plan.plan_id === latest?.plan_id, data.limits, () => reopen(plan.plan_id), current);
      if (plan.plan_id === selectedId && plan.patient_id === patientId) {
        entry.open = true;
        list.append(el("div", null, "pharmacy-selected", el("strong", "選択中の計画"), entry));
      } else list.append(entry);
    }
    return region;
  });
  return registerCard(title, [part.box], part.ready);
}
