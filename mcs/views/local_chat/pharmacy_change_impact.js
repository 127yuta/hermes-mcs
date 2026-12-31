"use strict";
// A detail request belongs to the open panel, its patient, the operator and the exact edition.
function rxChangePanel(patient, prescription, version, route, title, render) {
  let controller;
  const allowed = () => hc.resident && rxProfession() && scopeAllowsPatient(patient);
  const panel = pharmacyReadPanel(patient, title, async (reload, valid, summary) => {
    controller?.abort();
    controller = new AbortController();
    const {signal} = controller;
    // The same prescription and qualification must still own a retained edit.
    // Only a new read or action also requires the comparison to be open.
    const active = () => allowed() && !signal.aborted;
    const current = () => valid() && active();
    current.ownsWrite = () => valid.ownsWrite() && active();
    const invalidate = error => {
      if (!current.ownsWrite()) return;
      panel.refreshActorRead();
      panel.onReferenceInvalid?.(error);
    };
    const read = async (options, followRefresh) => {
      if (!current()) throw new Error(WRITE_GUARD_MOVED);
      let data;
      try {data = await api("hc/pharmacy/" + route, {patient, prescription, version, ...options}, {signal});}
      catch (error) {
        if (!current()) throw new Error(WRITE_GUARD_MOVED);
        if (pharmacyReferenceDenied(error)) {
          invalidate(error);
          // A denied read may originate outside the panel render (pagination or editing).
          // The enclosing reference has already been notified for this request.
          throw new Error(WRITE_GUARD_MOVED);
        }
        if (error?.code === "version_conflict") {
          if (current() && (options.detail || options.offset || options.choices)) {
            if (followRefresh) followRefresh();
            else summary.focus();
            await reload();
          }
          throw new Error("処方か参照先が変わりました。画面を更新してください。");
        }
        throw error;
      }
      if (!current() || data.patient_id !== patient || data.prescription_id !== prescription || data.version !== version) {
        throw new Error("患者と処方の版を照合できません。画面を更新してください。");
      }
      return data;
    };
    return render(read, reload, current, summary, invalidate);
  }, {current: allowed});
  const reset = panel.refreshActorRead, toggle = panel.ontoggle;
  panel.canReadPackets = allowed;
  panel.hidden = !allowed();
  panel.refreshActor = panel.refreshActorRead = () => {
    controller?.abort();
    panel.clearPacketReturn?.();
    reset();
    panel.hidden = !allowed();
  };
  panel.ontoggle = () => {
    if (!panel.open && !hasEditors(panel)) controller?.abort();
    return toggle();
  };
  return panel;
}

// Only losing the patient's scope retires the chart. A pharmacist-only refusal ends at the reference.
function rxChartReference(panel, patient, current, owner) {
  panel.onReferenceInvalid = error => {
    if (!patientScopeDenied(error) || !panel.isConnected || hc.patient !== patient || (current && !current())) return;
    if (hc.page?.contains(panel)) return invalidatePatient();
    owner.replaceChildren(readProblem("表示範囲を確認し、一覧から患者を選び直してください。"));
  };
  return panel;
}

const RX_IMPACT_KIND = {pack_review: "旧包の見直し範囲", order: "調剤指図", residual: "残薬の活用", inquiry: "提案・照会", cause: "関連する出来事",
  prescription: "関連する処方", home: "患者宅の現物", problem: "薬学的課題", intervention: "介入", plan: "計画と目標",
  document: "訪問報告書", draft: "訪問報告書の下書き"};
const RX_IMPACT_WHY = {changed: "処方の内容が変わりました", voided: "処方は取消済み", unrecorded: "当時の内容を照合できません",
  same: "処方の内容は一致", missing: "元の記録を照合できません", cancelled: "取消済み", remand: "差し戻し",
  sent_edition: "伝達後に処方の版が変わりました",
  target_cancelled: "関連する記録は取消済み", basis: "関連する根拠に変更あり", successor: "差し替え後の処方", predecessor: "差し替え前の処方"};
const RX_IMPACT_STEP = {input: "入力", packaging: "一包化", audit: "監査", stapling: "ホチキス止め", set: "セット"};

function rxImpactLabel(row) {
  const step = row.kind === "order" && (row.status === "ready" ?
    (row.ready ? "セット済み" : "変更前にセット") : RX_IMPACT_STEP[row.step]);
  const reflected = row.kind === "inquiry" && row.roles.includes("reflected");
  const target = row.kind === "inquiry" && [row.roles.includes("original") && "照会元",
    reflected && (row.status === "partial" ? "一部反映先" : "反映先")].filter(Boolean).join("・");
  const attached = row.kind === "home" ? homeObservationText(row) :
    row.kind === "intervention" ? OUTCOME_LABEL[row.stage] : row.kind === "plan" ? "計画" + row.plan_id + "・第" + row.plan_version + "版" : "";
  const document = row.document_id && [row.recipient, row.confirmed_version &&
    ("第" + row.confirmed_version + "版" + (row.confirmed_version < row.latest ? "（旧版）" : "")),
    row.output_at && "出力済み", row.provided_on && "提供の記録 " + row.provided_on, row.message,
    row.hearing_fields && "聞き取りの再確認"].filter(Boolean).join("　");
  const cause = row.kind === "cause" && [(row.visit_id ? "訪問" : "照会・提案") + (row.visit_id || row.inquiry_id),
    row.target_version ? "関連付け時は第" + row.target_version + "版" : "関連付け時の版は不明",
    row.live_version && row.target_version !== row.live_version && "現在は第" + row.live_version + "版"].filter(Boolean).join("　");
  const reasons = row.reasons.map(reason =>
    reflected && reason === "same" ? "反映時の処方内容と一致" : RX_IMPACT_WHY[reason]);
  return [RX_IMPACT_KIND[row.kind], step, target, attached, document, cause, reasons.join("・"),
    reflected && row.roles.includes("original") && "sent_prescription_version" in row &&
      (row.sent_prescription_version ? "伝達時は第" + row.sent_prescription_version + "版を参照" : "伝達時の版は未確認"),
    row.saved_version && (row.kind === "inquiry" ? (reflected ? "反映時は" : "伝達時は") : "") + "第" + row.saved_version + "版を参照",
    row.position && row.position + "行目"].filter(Boolean).join("　");
}

function rxImpactDocument(area, item, detail, patient, current, reload) {
  const doc = detail.document, number = item.confirmed_version;
  if (doc.patient_id !== patient || doc.document_id !== item.document_id || doc.version !== item.version ||
      (number && doc.confirmed_version !== number) || doc.recipient?.organization_id !== item.recipient_organization_id ||
      doc.recipient?.contact_id !== item.recipient_contact_id || doc.recipient?.relation !== item.recipient_relation) {
    throw new Error("報告書の宛先と版を照合できません。画面を更新してください。");
  }
  const evidence = item.hearing_fields || {};
  const fields = new Set([...Object.keys(item.fields), ...Object.keys(evidence)]);
  area.append(kv(Array.from(fields, key => {
    const title = item.fields[key] || doc.form.find(entry => entry.item === key)?.label || "聞き取りの欄";
    return [title, [item.fields[key] && RX_IMPACT_WHY[item.reasons[0]], ...(evidence[key] || [])].filter(Boolean).join("・")];
  })));
  for (const entry of detail.provisions) {
    const status = entry.reverses ? "提供記録を打ち消し" : entry.reversed ? "提供記録（打ち消し済み）" : "提供の記録";
    const target = entry.provision_target_date ? "対象の訪問日 " + longDay(entry.provision_target_date) :
      entry.provided_date_state === "unknown" ? "対象の訪問日 確認できません" : "";
    const dateCheck = ["before_visit", "unknown"].includes(entry.provided_date_state) ? "日付の確認が必要" : "";
    area.append(el("p", [status, entry.provided_on, target, dateCheck, documentRecipientText(entry.recipient),
      postTime(entry.created_at)].filter(Boolean).join("　"), dateCheck ? "hc-caution" : ""));
  }
  for (const chart of detail.charts) {
    const status = !chart.mark ? "写した記録が見つかりません" : chart.changed ? "写した後に変更あり" : "写した記録あり";
    area.append(el("p", "訪問記録" + chart.record_id + "・第" + chart.version + "版　薬歴への転記　" + status, "hc-note"));
  }
  area.append(documentPaper(doc));
  if (doc.kind === "pharmacy.visit_report") {
    const allowed = documentIntent(patient);
    area.append(el("button", "この宛先の報告書を開く", "button", {type: "button", onclick: () =>
      area.isConnected && current() && allowed() && openVisitReportPage(patient, doc.visit_id, doc)}));
    return;
  }
  const changed = el("button", "変更後の一覧を確認", "button", {type: "button", hidden: true, onclick: reload});
  const edit = pharmacyReadPanel(patient, "この宛先の現在の文書を開く", () =>
    documentEditor(doc.document_id, {patientId: patient, ...documentTarget(doc), onChanged: () => {
      if (current()) changed.hidden = false;
    }}), {current});
  area.append(edit, changed);
}

function rxImpactClinical(area, item, detail, patient, current) {
  if (detail.home) {
    if (detail.home.patient_id !== patient || detail.home.observation_id !== item.id) throw new Error(WRITE_GUARD_MOVED);
    area.append(homeObservationBasis(detail.home), pharmacyHomeObservations(patient, current, {observation: item.id}));
  }
  if (detail.problem) {
    const p = detail.problem;
    area.append(kv([["課題", p.title], ["薬剤師の評価", p.assessment], ["状態", p.status === "closed" ? "追跡終了" : "追跡中"]]),
      wishGoals(patient, {problem: p.problem_id, version: p.problem_version}));
  }
  if (detail.plan) {
    const {plan, goal, review_on} = detail.plan;
    area.append(kv([["計画", goalPlanLabel(plan)], ["本人の目標", goal], ["見直し予定", review_on]]),
      wishGoals(patient, {revision: plan.revision_id, version: plan.version}));
  }
  if (detail.intervention) {
    const event = detail.intervention;
    if (event.patient_id !== patient || event.outcome_id !== item.id) throw new Error(WRITE_GUARD_MOVED);
    area.append(kv([["記録", outcomeResult(event)], ["確認日時", event.observed_at?.replace("T", " ") || "不明"],
      ["対象", event.drug_name], ["出所", event.informant], ["根拠", event.evidence], ["記録者", event.evaluator]]),
      proposalOutcomes({patient_id: patient, inquiry_id: item.inquiry_id, version: item.inquiry_version}));
  }
}

function rxImpactEvidence(result, reload, current, renderRx) {
  const {item, detail, patient_id: patient, prescription_id: prescription} = result;
  const area = el("div", null, "rx-impact-source");
  if (detail.document) rxImpactDocument(area, item, detail, patient, current, reload);
  rxImpactClinical(area, item, detail, patient, current);
  if (detail.order) {
    const row = detail.order;
    if (row.order_id !== item.id || row.version !== item.version || row.patient_id !== patient ||
        row.prescription_id !== prescription) throw new Error("指図を照合できません。画面を更新してください。");
    const labels = {start: "開始", done: "完了", not_applicable: "対象外", remand: "差し戻し", removal: "抜薬",
      restart: "訂正した処方で再開", cancel: "取消し"};
    area.append(kv(row.events.map(e => [RX_IMPACT_STEP[e.step], [postTime(e.at), labels[e.action],
      staffLabel(e.actor_staff_id), e.reason].filter(Boolean).join("　")])),
      el("button", "調剤ボードでこの指図を開く", "button", {type: "button", onclick: () => current() &&
        pharmacyDispensingTarget({patient, prescription, order: row.order_id, orderKind: row.kind,
          impact: {patient, prescription, version: result.version, kind: item.kind, id: item.id, current: careScopeGuard()}})}));
  }
  if (detail.target_unavailable) area.append(el("p", "関連付けた当時の記録を照合できないため、本文は表示していません。", "hc-caution"));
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
  const separate = item.kind === "inquiry" && item.sent_prescription_version &&
    item.sent_prescription_version !== item.saved_version;
  const editions = [[detail.saved, separate ? "反映時の処方" : "当時の処方", item.saved_version],
    [detail.current, "現在の処方", result.version]];
  const changes = detail.saved && item.saved_version !== result.version && detail.instruction_comparison;
  if (separate) editions.unshift([detail.inquiry?.sent_prescription, "伝達時の処方", item.sent_prescription_version]);
  for (const [rx, heading, version] of editions) {
    if (!rx) {
      compare.append(el("p", detail.document ? "報告書に当時の処方の版番号は残っていません。紙面の記載を確認してください。" :
        heading + "は確認できません。", "hc-quiet"));
      continue;
    }
    if (rx.patient_id !== patient || rx.prescription_id !== prescription ||
        rx.version !== version) throw new Error("処方を照合できません。");
    const title = heading + "　第" + rx.version + "版";
    const comparison = changes && (rx === detail.saved || rx === detail.current)
      ? {previous: detail.saved.instructions, items: rx === detail.current ? changes.items : null} : null;
    const edition = el("section", null, "", el("h5", title), renderRx(rx, comparison));
    edition.setAttribute("aria-label", title);
    compare.append(edition);
  }
  area.append(compare);
  return area;
}

function rxPackReview(row, prescription, locate) {
  const area = el("div", null, "rx-change-entry", el("strong", "旧包の見直し"),
    el("p", "登録済みの変更と現物記録を照合しています。同じ版の予定の比較とは別です。予定上の同包だけでは、実際の中身は分かりません。", "hc-note"));
  const timing = {morning: "朝", noon: "昼", evening: "夕", bedtime: "眠前", waking: "起床時"};
  const relation = {stop: "中止", hold: "一時休止", replace: "期間限定の置換", switch: "恒久切替", total: "変更後の総量", resume: "明示再開"};
  const role = {continue: "継続", new: "新規", temporary: "臨時", bridge: "つなぎ", unknown: "指示不明"};
  const pending = {relation: "旧指示との関係", evidence: "根拠", period: "適用期間", timing: "服用時点", target: "対象薬", conflict: "指示の矛盾"};
  const confirmation = {confirmed: "確認済み", conflict: "矛盾", pending: "未確認"};
  const groups = new Map();
  for (const item of row.pack_review) {
    const {reference: {date, ...ref}, ...facts} = item;
    if (ref.observation?.observation_id !== row.id || ref.observation.version !== row.version ||
        !ref.change || !ref.origin || ![ref.change.prescription_id, ref.origin.prescription_id].includes(prescription) ||
        ref.place !== row.place || ref.place_kind !== row.place_kind || ref.timing !== row.timing) {
      return el("p", "旧包と現物記録を照合できません。", "hc-caution");
    }
    const key = JSON.stringify([ref, facts]);
    if (!groups.has(key)) groups.set(key, {ref, facts, dates: []});
    groups.get(key).dates.push(date || "対象日不明");
  }
  const edition = rx => `処方${rx.prescription_id}・第${rx.version}版`;
  for (const {ref, facts, dates} of groups.values()) {
    const names = drugs => drugs.map(d => `${d.drug_name}（旧処方${d.position}行目）`).join("、");
    const state = facts.group === "history" ? "履歴" : facts.group === "unknown" ? "範囲未確認" : "見直し対象";
    area.append(el("p", [state, homeObservationText(row), "見直す日　" + dates.join("、")].join("　")),
      el("p", "変更指示　" + edition(ref.change) + "　旧包の元　" + edition(ref.origin), "hc-note"));
    for (const change of facts.medication_changes) {
      const start = change.starts_on ? change.starts_on + (timing[change.first_timing] || "") + "から" : "開始日未確認";
      const line = el("p", [change.drug_name || "対象薬未確認", role[change.role], relation[change.relation] || "関係不明",
        confirmation[change.confirmation] || "未確認", pending[change.pending_reason], start,
        change.ends_on && change.ends_on + (timing[change.last_timing] || "") + "まで"].filter(Boolean).join("　"));
      area.append(line);
      if (locate && facts.group !== "history" && facts.observed_set &&
          facts.changed.some(drug => drug.position === change.origin_position)) locate(ref, dates, change, line);
    }
    if (facts.changed.length) area.append(el("p", "変更対象　" + names(facts.changed)));
    if (facts.pending.length) area.append(el("p", "変更・対応が未確認　" + names(facts.pending)));
    if (facts.reasons?.includes("target_unknown")) area.append(el("p", "旧指示との対応が未確認です。", "hc-caution"));
    if (facts.planned_companions.length) area.append(el("p", "予定上の同包　" + names(facts.planned_companions)));
    area.append(el("p", facts.observed_set ? "セット記録あり" : "セット範囲未確認"));
  }
  area.append(el("p", "回収・抜薬・再分包・再セット・受取・服用はこの一覧では未確認です。", "hc-note"));
  return area;
}

function rxImpactPanel(patient, prescription, version, renderRx, place = null, watchFocus, focusStart = node => node.focus()) {
  const returnToEdit = place?.returnToEdit;
  const label = returnToEdit ? "登録済みの処方の影響一覧を開く" : "処方の変更で見直す箇所";
  const restore = () => place?.patient === patient && place.prescription === prescription && place.version === version && place.current();
  // The order identifies a packet across list reloads. Only a detail owns
  // the place to resume when returning from that detail.
  let orderPack = place?.kind === "pack_review" && restore() ? place : null;
  if (orderPack) place = null;
  let keepPosition = false;
  const render = async (read, reload, current, summary, invalidate, pack) => {
    const data = await read({});
    const event = {create: "登録", update: "訂正", void: "取消し", restore: "取消しを戻した処方",
      "confirm-periods": "服用期間の確認", metadata: "調剤内容の変更なし", unknown: "変更履歴を照合できません"};
    const area = el("div", null, "rx-impact", kv([rxPatient(patient), ["処方", pharmacyRxLabel(data) + "　第" + version + "版"],
      ["処方の履歴", [postTime(data.origin.at), event[data.origin.kind]].join("　")]]));
    // The list already contains the dated observation. Opening its detail would start another read.
    const matches = [];
    const locate = (ref, dates, change, line) => {
      if (ref.change.prescription_id === prescription && ref.change.version === version &&
          ref.origin.prescription_id === pack.origin && ref.origin.version === pack.originVersion &&
          ref.observation.observation_id === pack.observation && ref.observation.version === pack.observationVersion &&
          ref.timing === pack.timing && dates.includes(pack.day) && pack.matches(change)) matches.push(line);
    };
    const visible = () => current() && panel.closest(".rx-record")?.open !== false && (!pack || pack.current());
    const watchRead = () => {
      const origin = document.activeElement;
      const follow = watchFocus?.(origin, {reading: true}) || (() => document.activeElement === origin);
      let done = false;
      const finish = () => {
        if (done) return false;
        done = true;
        return follow() && visible();
      };
      const followRefresh = () => {
        // A stale list cannot authorize reopening a row by its old ID.
        place = null;
        keepPosition = !finish();
        // A reader who moved to another row loses it when reload clears the
        // list. Keep the summary, without following the refreshed pack.
        if (!keepPosition || (visible() && !hasEditors(panel) && area.contains(document.activeElement))) focusStart(summary);
      };
      return {finish, followRefresh};
    };
    const groups = {};
    const append = rows => {
      for (const row of rows) {
        const names = {review: "見直す箇所", unknown: "比較できない箇所", history: "照合結果・履歴"};
        if (!groups[row.group]) {
          groups[row.group] = el("section", null, "", el("h5", names[row.group]));
          area.append(groups[row.group]);
        }
        const group = groups[row.group];
        if (row.kind === "home" && row.pack_review?.length) {
          const observed = pack && row.current && !row.stale && row.source === "direct" &&
            row.witnessed && row.result === "set";
          group.append(rxPackReview(row, prescription, observed ? locate : null));
        }
        // Keep detail forms and their write actions outside the prescription editor.
        if (returnToEdit) {
          group.append(el("p", rxImpactLabel(row)));
          if (row.reflected_scope) group.append(el("p", "反映範囲　" + row.reflected_scope));
          continue;
        }
        const evidence = pharmacyReadPanel(patient, rxImpactLabel(row), async (_reload, valid) => {
          const watch = watchRead();
          let result;
          try {result = await read({revision: data.revision, detail: row.kind, id: row.id}, watch.followRefresh);}
          finally {watch.finish();}
          if (!valid() || result.item.id !== row.id || result.item.kind !== row.kind || result.item.version !== row.version) {
            throw new Error("参照先が変わりました。画面を更新してください。");
          }
          const source = rxImpactEvidence(result, reload, valid, renderRx);
          for (const child of source.querySelectorAll(".actor-restricted")) child.onReferenceInvalid = invalidate;
          return source;
        }, {current, failure: "参照先を確認できませんでした。"});
        const toggle = evidence.ontoggle;
        let resume = restore() && place.kind === row.kind && place.id === row.id;
        evidence.ontoggle = () => {
          if (current() && evidence.open) {
            place = {patient, prescription, version, kind: row.kind, id: row.id, current: careScopeGuard()};
            if (resume && evidence.isConnected && visible()) {
              resume = false;
              const target = evidence.querySelector("summary");
              target.focus({preventScroll: true});
              target.scrollIntoView({block: "nearest"});
            }
          } else if (current() && place?.kind === row.kind && place.id === row.id) place = null;
          return toggle();
        };
        groups[row.group].append(evidence);
        if (resume) evidence.open = true;
        if (row.reflected_scope) groups[row.group].append(el("p", "反映範囲　" + row.reflected_scope, "hc-note"));
      }
    };
    // Only the loaded pages of this revision count. A later page can also
    // disprove the uniqueness of a previously marked observation.
    let marker, notice;
    const reconcile = (more, failed = false) => {
      if (!pack?.current()) return;
      if (!data.voided_at && matches.length === 1 && area.contains(matches[0])) {
        if (marker) return;
        notice?.remove();
        marker = el("strong", pack.label + "　");
        matches[0].prepend(marker);
        return matches[0];
      }
      marker?.remove();
      const next = failed ? "「もう一度読み込む」で一覧を更新してください。" :
        more ? "「続きを表示」で残りの記録を確認してください。" : "指図を開き直してください。";
      const text = `変更${pack.number}の旧包をこの一覧で照合できません。` + next;
      if (notice?.textContent === text && area.contains(notice)) return;
      notice?.remove();
      notice = el("p", text, "hc-caution", {role: "alert"});
      area.prepend(notice);
      return notice;
    };
    append(data.items);
    area.orderFocus = reconcile(data.more);
    for (const code of data.unavailable || []) {
      area.append(el("p", code === "document" ?
        RX_IMPACT_KIND[code] + "は根拠を照合できないため未判定です。既存の文書検索から確認してください。" :
        RX_IMPACT_KIND[code] + "の根拠を照合できませんでした。", "hc-caution"));
      if (!returnToEdit && code === "document") area.append(el("button", "この患者の文書を探す", "button", {
        type: "button", onclick: () => current() && pharmacyOpenRegister({patient}, "documents")}));
    }
    if (!data.items.length && !data.unavailable?.length) area.append(el("p", "この処方に結び付く記録は見つかりません。"));
    if (data.more) {
      let offset = data.items.length;
      const more = el("button", "続きを表示", "button", {type: "button"});
      more.onclick = async () => {
        if (!visible() || more.disabled || !more.isConnected) return;
        const watch = watchRead();
        let target;
        more.disabled = true;
        try {
          const next = await read({revision: data.revision, offset}, watch.followRefresh);
          if (!visible()) return;
          if (next.revision !== data.revision || !!next.voided_at !== !!data.voided_at)
            throw new Error("処方か参照先が変わりました。画面を更新してください。");
          append(next.items);
          offset += next.items.length;
          target = reconcile(next.more) || (next.more ? more : summary);
          if (next.more) area.append(more);
          else more.remove();
        } catch (error) {
          if (!visible()) return;
          const problem = readProblem("続きを読み込めませんでした。", error, () => {
            place = null;
            return reload();
          }, visible);
          more.before(problem);
          more.remove();
          reconcile(false, true);
          target = problem.problemLabel;
          target.tabIndex = -1;
        } finally {
          // A folded prescription keeps the same list. A discarded response
          // must leave its unchanged offset available for an explicit retry.
          if (current() && area.contains(more)) more.disabled = false;
          if (watch.finish() && target) {
            if (target === more) more.focus();
            else if (target === summary || !pack) focusStart(target);
            else pack.focus(target);
          }
        }
      };
      area.append(more);
    }
    if (returnToEdit) area.append(el("button", "薬の変更に戻る", "text-button", {type: "button", onclick: () => {panel.open = false; returnToEdit();}}));
    return area;
  };
  const panel = rxChangePanel(patient, prescription, version, "change-impact", label, (read, reload, current, summary, invalidate) => {
    const pack = orderPack;
    const show = () => render(read, reload, current, summary, invalidate, pack);
    const hold = keepPosition;
    keepPosition = false;
    return pack ? pack.read(summary, () => !hold && current(), show) : show();
  });
  const reset = panel.refreshActorRead;
  panel.refreshActor = panel.refreshActorRead = () => {
    orderPack = place = null;
    keepPosition = false;
    reset();
  };
  if (returnToEdit) return rxChartReference(panel, patient, place.current, place.owner);
  // Keep the return action outside the replaceable page, including while loading or retrying.
  let back;
  panel.clearPacketReturn = () => {back?.remove(); back = null;};
  panel.openFromPacket = (target, resume) => {
    if (!panel.isConnected || panel.hidden || !target.isConnected) return;
    panel.clearPacketReturn();
    back = el("button", "旧包の対象時点に戻る", "text-button", {type: "button", onclick: () => {
      if (!target.isConnected || target.closest("[hidden]") || !panel.canReadPackets()) return;
      panel.clearPacketReturn();
      return resume();
    }});
    panel.insertBefore(back, panel.querySelector(".pharmacy-evidence"));
    panel.open = true;
    back.focus();
    back.scrollIntoView?.({block: "start"});
  };
  panel.addEventListener("toggle", () => {
    if (panel.open) return;
    orderPack = null;
    panel.clearPacketReturn();
  });
  if (orderPack || restore()) panel.open = true;
  return panel;
}
