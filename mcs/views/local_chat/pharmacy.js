"use strict";
// Pharmacy module screens: prescription history in the patient register and on the visit sheet.
// Uses the core's el, api, hcPost and hc from homecare.js; routes live under api/hc/pharmacy/.
// Occupation-specific error wording lives here, not in the core screen.
Object.assign(HC_ERRORS, {
  already_ended: "この期間はすでに終わっています。",
  pharmacist_required: "この確定は薬剤師が行います。薬剤師の資格のある職員でやり直してください。",
  prescription_voided: "取り消し済みの処方は直せません。先に取消しを戻してください。",
  copy_not_allowed: "この処方から別の患者へは写せません。取り消した理由を確認してください。",
  not_voided: "この処方の取消しはすでに戻されています。最新の処方を確認してください。",
  source_merged: "この処方元はすでに別の処方元にまとめられています。まとめ先を選んでください。",
});
function carePlanForm(patientId, record, onSaved, revise = false) {
  const form = el("form", null, "hc-form");
  // 見直しの横並び（#795）: 前の版の内容と、処方の違い・前の版の後に入った訪問の記録の要点を隣に出す
  if (revise && record) {
    const panel = el("div", null, "hc-quiet careplan-review");
    api("hc/pharmacy/care-plan-review", {id: record.plan_id}).then(data => {
      if (!data) return;
      const bits = [];
      const diff = (data.prescription_diff || "").trim();
      const diffHead = el("p"); diffHead.append(el("b", "処方の違い")); bits.push(diffHead);
      for (const line of diff.split("\n").filter(Boolean)) bits.push(el("p", line));
      const notes = (data.record_highlights || []);
      const recHead = el("p"); recHead.append(el("b", "前の版の後に入った訪問の記録")); bits.push(recHead);
      if (!notes.length) bits.push(el("p", "まだありません。"));
      for (const note of notes) bits.push(el("p", `${note.summary}${note.status === "draft" ? "（下書き）" : ""}`));
      panel.replaceChildren(...bits);
    }).catch(() => {});
    const wrap = el("details", null, "card");
    wrap.append(el("summary", "前の版との違い"), panel);
    form.append(wrap);
  }
  const FIELDS = [["disease", "病名", 200], ["policy", "薬学的管理の方針", 500], ["instructed_by", "指示した医師", 100],
    ["instructed_on", "指示の日", "date"], ["instruction_note", "指示の内容", 500], ["consent_on", "同意の日", "date"],
    ["consent_note", "同意の記録", 200], ["first_explanation_on", "最初の説明の日", "date"],
    ["emergency_doc_on", "緊急時の文書の日", "date"], ["management", "管理の内容", 500], ["guidance", "指導の内容", 1000],
    ["frequency", "頻度", 100], ["valid_from", "有効な期間の始まり", "date"]];
  const inputs = {};
  for (const [key, label, kind] of FIELDS) {
    const wrap = el("label", null, "hc-field");
    wrap.append(el("span", label));
    let input;
    if (kind === "date") {input = el("input"); input.type = "date";}
    else {input = el("textarea"); input.rows = 2; input.maxLength = kind;}
    if (record && record[key]) input.value = record[key];
    inputs[key] = input;
    wrap.append(input);
    form.append(wrap);
  }
  const save = el("button", revise ? "見直しの版として保存する" : "保存する", "btn primary"); save.type = "button";
  const state = el("span", "", "hc-quiet");
  save.onclick = async () => {
    const values = Object.fromEntries(FIELDS.map(([key]) => [key, inputs[key].value || ""]));
    try {
      if (revise) {
        await hcPost("pharmacy/care-plan.revise", {id: record.plan_id, values, expected_version: record.version});
      } else if (record) {
        await hcPost("pharmacy/care-plan.update", {id: record.plan_id, values, expected_version: record.version});
      } else {
        await hcPost("pharmacy/care-plan.create", {values: {...values, patient_id: patientId}});
      }
      await onSaved();
    } catch (error) {state.textContent = error.message;}
  };
  form.append(el("div", null, "hc-actions", save, state));
  return form;
}

function visitRecordForm(patientId, record, onSaved, correct = false) {
  const LABELS = [["adherence", "服用の状況"], ["storage", "保管の状況"], ["leftover", "残薬"], ["concurrent", "併用している薬・食品"],
    ["condition_change", "体調の変化"], ["interactions", "相互作用の確かめ"], ["support", "服用の支援"], ["guidance", "指導の内容"],
    ["consultation", "相談・連絡"], ["points", "留意点"], ["patient_specific", "患者個別の確認結果（確定に必須）"]];
  const form = el("form", null, "hc-form");
  const inputs = {};
  if (!record) {
    const visitRow = el("div", null, "hc-inline"), picker = el("select");
    picker.append(el("option", "どの訪問の記録か選ぶ", null, {value: ""}));
    api("hc/visits", {patient: patientId}).then(data => {
      for (const visit of (data.items || []).filter(v => (v.kind || "").startsWith("pharmacy."))) {
        const node = el("option", `${dayLabel(visit.visit_date)}${visit.start_time ? ` ${visit.start_time}` : ""}（${visit.status}）`);
        node.value = String(visit.visit_id); picker.append(node);
      }
    }).catch(() => {});
    visitRow.append(picker);
    inputs.__visit = picker;
    form.append(visitRow);
  }
  for (const [key, label] of LABELS) {
    const wrap = el("label", null, "hc-field");
    wrap.append(el("span", label));
    const input = el("textarea"); input.rows = 2; input.maxLength = 1000;
    if (record) input.value = record[key] || "";
    inputs[key] = input;
    wrap.append(input);
    form.append(wrap);
  }
  const leftoverNone = el("input"); leftoverNone.type = "checkbox";
  if (record && record.leftover_none) leftoverNone.checked = true;
  const noneWrap = el("label", null, "hc-inline"); noneWrap.append(leftoverNone, el("span", "残薬はなかった"));
  form.append(noneWrap);
  let reasonInput = null;
  if (correct) {
    reasonInput = el("input"); reasonInput.placeholder = "訂正の理由（必須）"; reasonInput.maxLength = 200;
    form.append(el("div", null, "hc-inline", reasonInput));
  }
  const save = el("button", correct ? "訂正として保存する" : "保存する", "btn primary"); save.type = "button";
  const state = el("span", "", "hc-quiet");
  save.onclick = async () => {
    const values = Object.fromEntries(LABELS.map(([key]) => [key, inputs[key].value]));
    values.leftover_none = leftoverNone.checked ? 1 : 0;
    try {
      if (correct) {
        if (!reasonInput.value.trim()) {state.textContent = "訂正の理由を入れてください。"; return;}
        await hcPost("pharmacy/visit-record.correct", {id: record.record_id, values, reason: reasonInput.value.trim(),
          expected_version: record.version});
      } else if (record) {
        await hcPost("pharmacy/visit-record.update", {id: record.record_id, values, expected_version: record.version});
      } else {
        if (!inputs.__visit.value) {state.textContent = "どの訪問の記録か選んでください。"; return;}
        await hcPost("pharmacy/visit-record.create", {values: {...values, visit_id: parseInt(inputs.__visit.value, 10), patient_id: patientId}});
      }
      await onSaved();
    } catch (error) {state.textContent = error.message;}
  };
  form.append(el("div", null, "hc-actions", save, state));
  return form;
}


hcScreens.register("pharmacy.episode", {
  label: "訪問記録", order: 45, nav: true, available: () => hc.enabled,
  listKind: "hc", usesPatientSheet: true,
  show(options) {
    const patientId = options.patient ?? options.id ?? hc.patient;
    if (patientId != null) return showHcPatient(patientId, "sheet");
    shell.heading("訪問記録", "患者を選んでください");
    const open = el("button", "患者の一覧を開く", "button hc-phone-only"); open.type = "button"; open.onclick = () => shell.openList(true);
    const hint = el("div", null, "hc-start"); hint.append(el("p", "患者の一覧から選ぶと、訪問時の情報を表示します。", "hc-quiet"), open);
    hcMain(hint);
  }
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
  accompany: "pharmacy/external-visit.accompany",
  // The register section: prescriptions as rows that open to their edit form, newest first.
  patient(patientId, current) {
    const previsit = registerSection("訪問前の1枚", async (box, reload) => {
      const data = await api("hc/pharmacy/previsit-sheet", {patient: patientId}).catch(() => null);
      if (!current()) return;
      if (!data) {box.replaceChildren(el("p", "訪問前の1枚を読み込めませんでした。", "state-note")); return;}
      const sheet = data.sheet, nodes = [];
      const diff = sheet.prescription_diff || {};
      const diffStates = {none: "処方の記録がまだありません", first_only: "最初の処方だけがあります。前回との違いはまだ出ません",
                          no_change: "前回の処方から変わりはありません", ok: ""};
      nodes.push(el("h4", "前回の処方との違い"));
      if (diff.state !== "ok") nodes.push(el("p", diffStates[diff.state] || "", "hc-quiet"));
      for (const item of diff.items || [])
        nodes.push(el("p", typeof item === "string" ? item : JSON.stringify(item), "hc-quiet"));
      nodes.push(el("h4", "次の予定の目安"));
      nodes.push(el("p", sheet.expected_next ? `${sheet.expected_next}` : "目安はまだ出ません", "hc-quiet"));
      nodes.push(el("h4", "前回からの持ち越し"));
      const carry = sheet.carryover || {};
      if (!carry.items || !carry.items.length) nodes.push(el("p", carry.state === "none" ? "確定した訪問の記録がまだありません" : "該当なし", "hc-quiet"));
      for (const item of carry.items || []) nodes.push(el("p", `${item.label}: ${item.text}`, "hc-quiet"));
      if (sheet.note) nodes.push(el("p", sheet.note, "hc-quiet"));
      box.replaceChildren(...nodes);
    });
    const prescriptions = rxHistory(patientId, current);
    const requirements = pharmacyRequirements(patientId, current);
    const coverage = coveragePeriods(patientId, current, requirements.refresh);
    const RECORD_LABELS = {adherence: "服用の状況", storage: "保管の状況", leftover: "残薬", concurrent: "併用している薬・食品",
      condition_change: "体調の変化", interactions: "相互作用の確かめ", support: "服用の支援", guidance: "指導の内容",
      consultation: "相談・連絡", points: "留意点", patient_specific: "患者個別の確認結果（確定に必須）"};
    // Both sections need the same initial snapshot. A re-read after a write always gets fresh records.
    const readRecords = () => api("hc/pharmacy/visit-records", {patient_id: patientId}).catch(() => null);
    const initialRecords = readRecords();
    const visitRecords = registerSection("訪問の記録", async (box, reload, initial) => {
      const data = await (initial ? initialRecords : readRecords());
      if (!current()) return;
      if (!data) {box.replaceChildren(el("p", "訪問の記録を読み込めませんでした。", "state-note")); return;}
      const rows = [];
      for (const record of data.records) {
        const entry = el("div", null, "hc-absence");
        const head = el("div", null, "hc-inline");
        head.append(el("span", `${dayLabel((record.visit_date || "").slice(0, 10)) || `記録 ${record.record_id}`}`),
                    el("span", record.status === "confirmed" ? "確定" : "下書き", record.status === "confirmed" ? "hc-quiet" : "hc-caution"));
        entry.append(head);
        const bits = Object.entries(RECORD_LABELS).filter(([key]) => record[key]).map(([key, label]) => `${label}: ${record[key]}`);
        if (record.leftover_none) bits.push("残薬: なし");
        if (bits.length) entry.append(el("p", bits.join("。"), "hc-quiet"));
        const actions = el("div", null, "hc-actions");
        if (record.status === "draft") {
          const confirmButton = el("button", "確定する（薬剤師）", "btn"); confirmButton.type = "button";
          confirmButton.onclick = async () => {
            if (!record.patient_specific) {fail(new Error("患者個別の確認結果を入れてから確定してください。")); return;}
            if (!confirm("この記録を確定します。確定した記録は書き換わらず、あとの修正は訂正として残ります。よろしいですか？")) return;
            try {
              await hcPost("pharmacy/visit-record.confirm", {id: record.record_id, expected_version: record.version});
              await reload();
            } catch (error) {fail(error);}
          };
          const editButton = el("button", "直す", "text-button"); editButton.type = "button";
          editButton.onclick = () => entry.append(visitRecordForm(patientId, record, reload));
          actions.append(confirmButton, editButton);
        } else {
          const correctButton = el("button", "訂正する", "text-button"); correctButton.type = "button";
          correctButton.onclick = () => entry.append(visitRecordForm(patientId, record, reload, true));
          actions.append(correctButton);
        }
        entry.append(actions);
        rows.push(entry);
      }
      if (!rows.length) rows.push(el("p", "訪問の記録はまだありません。確定は薬剤師だけができ、確定した記録は訂正でしか変わりません。", "state-note"));
      box.replaceChildren(...rows);
    }, {label: "＋ 訪問の記録を書く", form: added => visitRecordForm(patientId, null, added)});
    const reports = registerSection("医師・ケアマネジャーへの報告", async (box, reload, initial) => {
      const [data, recordsData] = await Promise.all([
        api("hc/pharmacy/reports", {patient_id: patientId}).catch(() => null),
        initial ? initialRecords : readRecords()]);
      if (!current()) return;
      if (!data) {box.replaceChildren(el("p", "報告の記録を読み込めませんでした。", "state-note")); return;}
      const METHOD_LABELS = {hand: "手渡し", fax: "FAX", mail: "郵送", electronic: "電磁的方法", other: "その他"};
      const rows = [];
      const confirmedRecords = (recordsData?.records || []).filter(record => record.status === "confirmed");
      for (const report of data.reports) {
        const entry = el("div", null, "hc-absence"), head = el("div", null, "hc-inline");
        head.append(el("span", `${report.recipient_kind === "physician" ? "医師" : "ケアマネジャー"}${report.recipient ? `: ${report.recipient}` : ""}`),
                    el("span", report.provided_on ? `${dayLabel(report.provided_on)}に提供（${METHOD_LABELS[report.provided_method] || report.provided_method}）`
                      : report.status === "confirmed" ? "確定・未提供" : "下書き", "hc-quiet"));
        entry.append(head);
        const actions = el("div", null, "hc-actions"), state = el("span", "", "hc-quiet");
        if (report.status === "draft") {
          const confirmButton = el("button", "確定する（薬剤師）", "btn"); confirmButton.type = "button";
          confirmButton.onclick = async () => {
            try {
              await hcPost("pharmacy/report.confirm", {id: report.report_id, expected_version: report.version});
              await reload();
            } catch (error) {state.textContent = error.message;}
          };
          actions.append(confirmButton);
        } else if (!report.provided_on) {
          const print = el("button", "書面を開く", "text-button"); print.type = "button";
          print.onclick = async () => {
            const doc = await api("hc/pharmacy/report-document", {id: report.report_id}).catch(() => null);
            if (!doc) {state.textContent = "書面を読み込めませんでした。"; return;}
            const win = window.open("", "_blank");
            if (win) {win.document.write(doc.document.html || doc.document); win.document.close();}
          };
          const provided = el("button", "提供したことを記録", "text-button"); provided.type = "button";
          provided.onclick = async () => {
            const method = prompt("方法を選んでください（1: 手渡し、2: FAX、3: 郵送、4: 電磁的方法、5: その他）", "2");
            const methods = {1: "hand", 2: "fax", 3: "mail", 4: "electronic", 5: "other"};
            if (!methods[method]) return;
            const day = prompt("提供した日（YYYY-MM-DD）", siteToday());
            if (!day) return;
            try {
              await hcPost("pharmacy/report.provided", {id: report.report_id, expected_version: report.version,
                values: {provided_method: methods[method], provided_on: day}});
              await reload();
            } catch (error) {state.textContent = error.message;}
          };
          actions.append(print, provided);
        }
        entry.append(actions, state);
        rows.push(entry);
      }
      if (confirmedRecords.length) {
        const draftRow = el("div", null, "hc-inline");
        const recordPicker = el("select");
        recordPicker.append(el("option", "どの記録から作るか選ぶ", null, {value: ""}));
        for (const record of confirmedRecords) {
          const node = el("option", `記録 ${record.record_id}（${dayLabel((record.visit_date || "").slice(0, 10)) || ""}）`);
          node.value = String(record.record_id); recordPicker.append(node);
        }
        const kindPicker = el("select");
        kindPicker.append(el("option", "医師", null, {value: "physician"}), el("option", "ケアマネジャー", null, {value: "caremanager"}));
        const recipientInput = el("input"); recipientInput.placeholder = "相手の名前・施設（100字まで）"; recipientInput.maxLength = 100;
        const draftButton = el("button", "報告の下書きを作る", "btn"); draftButton.type = "button";
        const state = el("span", "", "hc-quiet");
        draftButton.onclick = async () => {
          if (!recordPicker.value) {state.textContent = "記録を選んでください。"; return;}
          try {
            await hcPost("pharmacy/report.draft", {record_id: parseInt(recordPicker.value, 10), recipient_kind: kindPicker.value,
              recipient: recipientInput.value});
            await reload();
          } catch (error) {state.textContent = error.message;}
        };
        draftRow.append(recordPicker, kindPicker, recipientInput, draftButton, state);
        rows.push(el("h4", "新しい報告"), draftRow);
      }
      if (!rows.length) rows.push(el("p", "確定した訪問の記録から報告を作れます。提供の事実だけを記録し、送信は人が行います。", "state-note"));
      box.replaceChildren(...rows);
    });
    const carePlans = registerSection("薬学的管理指導計画", async (box, reload) => {
      const data = await api("hc/pharmacy/care-plans", {patient_id: patientId}).catch(() => null);
      if (!current()) return;
      if (!data) {box.replaceChildren(el("p", "計画の記録を読み込めませんでした。", "state-note")); return;}
      const rows = [];
      const materials = await api("hc/pharmacy/care-plan-materials", {patient: patientId}).catch(() => null);
      if (materials && materials.materials) {
        const bits = [];
        if (!materials.materials.conditions.length) bits.push("病名: 未登録");
        if (!materials.materials.prescriptions.length) bits.push("処方: 未登録");
        if (!materials.materials.coverage) bits.push("保険: 未登録");
        if (!materials.materials.pharmacists.length) bits.push("担当の薬剤師: 未登録");
        if (bits.length) rows.push(el("p", `台帳にない材料があります（${bits.join("・")}）。空のままにし、推測では埋めません。`, "hc-quiet"));
      }
      for (const plan of data.plans || []) {
        const entry = el("div", null, "hc-absence"), head = el("div", null, "hc-inline");
        head.append(el("span", `${plan.valid_from ? dayLabel(plan.valid_from) : "期間の始まり 未入力"}から`),
                    el("span", plan.status === "confirmed" ? "確定" : "下書き", plan.status === "confirmed" ? "hc-quiet" : "hc-caution"));
        if (plan.disease) head.append(el("span", plan.disease, "hc-quiet"));
        entry.append(head);
        const bits = [["policy", "方針"], ["management", "管理"], ["guidance", "指導"], ["frequency", "頻度"]]
          .filter(([key]) => plan[key]).map(([key, label]) => `${label}: ${plan[key]}`);
        if (bits.length) entry.append(el("p", bits.join("。"), "hc-quiet"));
        const actions = el("div", null, "hc-actions"), state = el("span", "", "hc-quiet");
        if (plan.status === "draft") {
          const editButton = el("button", "直す", "text-button"); editButton.type = "button";
          editButton.onclick = () => entry.append(carePlanForm(patientId, plan, reload));
          const confirmButton = el("button", "確定する（薬剤師）", "btn"); confirmButton.type = "button";
          confirmButton.onclick = async () => {
            if (!confirm("この計画を確定します。確定した版だけが書類として出せます。よろしいですか？")) return;
            try {
              await hcPost("pharmacy/care-plan.confirm", {id: plan.plan_id, expected_version: plan.version});
              await reload();
            } catch (error) {state.textContent = error.message;}
          };
          actions.append(editButton, confirmButton);
        } else {
          const reviseButton = el("button", "見直す", "text-button"); reviseButton.type = "button";
          reviseButton.onclick = () => entry.append(carePlanForm(patientId, plan, reload, true));
          actions.append(reviseButton);
        }
        const print = el("button", plan.status === "confirmed" ? "書面を出す" : "下書きの書面を出す", "text-button"); print.type = "button";
        print.onclick = async () => {
          try {
            const doc = await hcPost("pharmacy/care-plan-document.issue", {patient: patientId, draft: plan.status !== "confirmed"});
            const win = window.open("", "_blank");
            if (win) {win.document.write(doc.document.html || doc.document); win.document.close();}
          } catch (error) {state.textContent = error.message;}
        };
        actions.append(print);
        entry.append(actions, state);
        rows.push(entry);
      }
      if (!data.plans || !data.plans.length) rows.push(el("p", "計画はまだありません。確定は薬剤師だけができます。", "state-note"));
      box.replaceChildren(...rows);
    }, {label: "＋ 計画を作る", form: added => carePlanForm(patientId, null, added)});
    return [previsit, prescriptions, coverage, requirements.node, visitRecords, reports, carePlans];
  },
  // The visit-sheet card: today's insurance first (unregistered stays unregistered), then the latest prescriptions.
  sheet(part) {
    const kindNames = {medical: "医療保険", care: "介護保険"};
    const nodes = [];
    if ("coverage" in part) {
      const coverage = part.coverage;
      const level = coverage && coverage.care_level ? `（${coverage.care_level}）` : "";
      nodes.push(el("p", coverage ? `保険: ${kindNames[coverage.kind] || coverage.kind}${level}` : "保険: 未登録", "hc-quiet"));
      if (part.count_exception) nodes.push(el("p", "回数の例外: あり", "hc-caution"));
    }
    nodes.push(...part.prescriptions.map(rxSummary));
    return card(part.label, nodes.length ? nodes : [el("p", "処方の記録はまだありません。", "hc-quiet")]);
  },
};
