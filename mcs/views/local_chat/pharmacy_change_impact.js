"use strict";
// A detail request belongs to the open panel, its patient, the operator and the exact edition.
function rxChangePanel(patient, prescription, version, route, title, render) {
  let controller;
  const allowed = () => hc.resident && rxProfession() && scopeAllowsPatient(patient);
  const panel = pharmacyReadPanel(patient, title, async (reload, valid, summary) => {
    controller?.abort();
    controller = new AbortController();
    const {signal} = controller;
    const current = () => valid() && allowed() && !signal.aborted;
    const read = async options => {
      if (!current()) throw new Error(WRITE_GUARD_MOVED);
      let data;
      try {data = await api("hc/pharmacy/" + route, {patient, prescription, version, ...options}, {signal});}
      catch (error) {
        if (current() && patientScopeDenied(error)) panel.refreshActorRead();
        if (error?.code === "version_conflict") throw new Error("処方か参照先が変わりました。画面を更新してください。");
        throw error;
      }
      if (!current() || data.patient_id !== patient || data.prescription_id !== prescription || data.version !== version) {
        throw new Error("患者と処方の版を照合できません。画面を更新してください。");
      }
      return data;
    };
    return render(read, reload, current, summary);
  }, {current: allowed});
  const reset = panel.refreshActorRead, toggle = panel.ontoggle;
  panel.hidden = !allowed();
  panel.refreshActor = panel.refreshActorRead = () => {
    controller?.abort();
    reset();
    panel.hidden = !allowed();
  };
  panel.ontoggle = () => {
    if (!panel.open && !hasEditors(panel)) controller?.abort();
    return toggle();
  };
  return panel;
}

const RX_IMPACT_KIND = {order: "調剤指図", residual: "残薬の活用", inquiry: "提案・照会", cause: "関連する出来事",
  prescription: "関連する処方"};
const RX_IMPACT_WHY = {changed: "処方の内容が変わりました", voided: "処方は取消済み", unrecorded: "当時の内容を照合できません",
  same: "処方の内容は一致", missing: "元の記録を照合できません", cancelled: "取消済み", remand: "差し戻し",
  successor: "差し替え後の処方", predecessor: "差し替え前の処方"};
const RX_IMPACT_STEP = {input: "入力", packaging: "一包化", audit: "監査", stapling: "ホチキス止め", set: "セット"};

function rxImpactLabel(row) {
  const step = row.kind === "order" && (row.status === "ready" ? "セット済み" : RX_IMPACT_STEP[row.step]);
  const target = row.kind === "inquiry" && (row.status === "partial" ? "一部反映" :
    row.roles.includes("reflected") ? "反映先" : "照会元");
  return [RX_IMPACT_KIND[row.kind], step, target, row.reasons.map(reason => RX_IMPACT_WHY[reason]).join("・"),
    row.saved_version && "第" + row.saved_version + "版を参照", row.position && row.position + "行目"].filter(Boolean).join("　");
}

function rxImpactEvidence(result, reload, current, renderRx) {
  const {item, detail, patient_id: patient, prescription_id: prescription} = result;
  const area = el("div", null, "rx-impact-source");
  if (detail.order) {
    const row = detail.order;
    if (row.order_id !== item.id || row.version !== item.version || row.patient_id !== patient ||
        row.prescription_id !== prescription) throw new Error("指図を照合できません。画面を更新してください。");
    const labels = {start: "開始", done: "完了", not_applicable: "対象外", remand: "差し戻し", removal: "抜薬",
      restart: "訂正した処方で再開", cancel: "取消し"};
    area.append(kv(row.events.map(e => [RX_IMPACT_STEP[e.step], [postTime(e.at), labels[e.action],
      staffLabel(e.actor_staff_id), e.reason].filter(Boolean).join("　")])),
      el("button", "調剤ボードでこの指図を開く", "button", {type: "button", onclick: () => current() &&
        pharmacyDispensingTarget({patient, prescription, order: row.order_id, orderKind: row.kind})}));
  }
  if (detail.inquiry?.patient_id === patient) {
    const entry = inquiryEntry(detail.inquiry, reload);
    entry.open = true;
    area.append(entry);
  }
  if (detail.residual?.patient_id === patient) {
    const entry = residualEntry(detail.residual, reload);
    entry.open = true;
    area.append(entry);
  }
  if (detail.visit) area.append(kv([["訪問日", detail.visit.visit_date], ["状態", VISIT_STATUS[detail.visit.status]],
    ["目的", detail.visit.purpose_note]]));
  if (detail.linked?.patient_id === patient) area.append(renderRx(detail.linked));
  const compare = el("div", null, "rx-change-pair");
  for (const [rx, heading] of [[detail.saved, "当時の処方"], [detail.current, "現在の処方"]]) {
    if (!rx) {compare.append(el("p", "当時の処方は確認できません。", "hc-quiet")); continue;}
    if (rx.patient_id !== patient || rx.prescription_id !== prescription ||
        rx.version !== (rx === detail.current ? result.version : item.saved_version)) throw new Error("処方を照合できません。");
    compare.append(el("section", null, "", el("h5", heading + "　第" + rx.version + "版"), renderRx(rx)));
  }
  area.append(compare);
  return area;
}

function rxImpactPanel(patient, prescription, version, renderRx) {
  const label = "処方の変更で見直す箇所";
  return rxChangePanel(patient, prescription, version, "change-impact", label, async (read, reload, current, summary) => {
    const data = await read({});
    const event = {create: "登録", update: "訂正", void: "取消し", restore: "取消しを戻した処方",
      "confirm-periods": "服用期間の確認", metadata: "調剤内容の変更なし", unknown: "変更履歴を照合できません"};
    const area = el("div", null, "rx-impact", kv([rxPatient(patient), ["処方", pharmacyRxLabel(data) + "　第" + version + "版"],
      ["処方の履歴", [postTime(data.origin.at), event[data.origin.kind]].join("　")]]));
    const groups = {};
    const append = rows => {
      for (const row of rows) {
        const names = {review: "見直す箇所", unknown: "比較できない箇所", history: "照合結果・履歴"};
        if (!groups[row.group]) {
          groups[row.group] = el("section", null, "", el("h5", names[row.group]));
          area.append(groups[row.group]);
        }
        const evidence = pharmacyReadPanel(patient, rxImpactLabel(row), async (_reload, valid) => {
          const result = await read({revision: data.revision, detail: row.kind, id: row.id});
          if (!valid() || result.item.id !== row.id || result.item.kind !== row.kind || result.item.version !== row.version) {
            throw new Error("参照先が変わりました。画面を更新してください。");
          }
          return rxImpactEvidence(result, reload, () => valid() && current(), renderRx);
        }, {current, failure: "参照先を確認できませんでした。"});
        groups[row.group].append(evidence);
        if (row.reflected_scope) groups[row.group].append(el("p", "反映範囲　" + row.reflected_scope, "hc-note"));
      }
    };
    append(data.items);
    if (!data.items.length) area.append(el("p", "この処方に結び付く記録は見つかりません。"));
    if (data.more) {
      let offset = data.items.length;
      const more = el("button", "続きを表示", "button", {type: "button"});
      more.onclick = async () => {
        more.disabled = true;
        try {
          const next = await read({revision: data.revision, offset});
          if (!current() || next.revision !== data.revision) return;
          append(next.items);
          offset += next.items.length;
          area.append(more);
          if (next.more) more.disabled = false;
          else {more.remove(); summary.focus();}
        } catch (error) {
          if (current()) more.replaceWith(readProblem("続きを読み込めませんでした。", error, reload));
        }
      };
      area.append(more);
    }
    return area;
  });
}
