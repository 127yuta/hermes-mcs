"use strict";
Object.assign(HC_ERRORS, {
  order_exists: "この処方・種別の指図は作成済みです。調剤ボードで既存の指図を開いてください。",
  same_person_audit: "入力や一包化を担当していない薬剤師が監査してください。",
  audit_incomplete: "監査が完了していません。監査を終えてからセットに進んでください。"
});

// The board returns its section directly. Visit and report reads also identify the selected prescription.
function rxWorkInstructionNotice(row, section) {
  const summary = row.instruction_summary ?? row.instruction_changes;
  const detail = summary?.[section] ?? summary;
  const items = detail?.items || [];
  const blocked = row.blocked_reasons ?? (section === "dispensing_board" ? detail?.blocking_reasons :
    summary?.unconfirmed_items ?? summary?.dispensing_board?.blocking_reasons) ?? [];
  // A blocking reason and an item often describe the very same target. Prefer the labelled item.
  const extra = blocked.filter(reason => !items.some(item => item.unconfirmed && item.kind === reason.kind &&
    JSON.stringify(item.targets) === JSON.stringify(reason.targets)));
  return {summary, items: [...items, ...extra], blocked: blocked.length > 0,
    missingTarget: blocked.some(item => item?.reason === "missing_target"),
    unconfirmed: blocked.length > 0 || items.some(item => item.unconfirmed) || summary?.has_unconfirmed,
    changed: detail?.changed ?? summary?.has_changes ?? items.length > 0};
}

// The visit date selects a prescription for review, not a dispensing order linked to that visit.
function rxInstructionSourceTarget(summary, target, previous) {
  if (!target || !summary?.prescription_id) return null;
  return {...target, sourceOnly: Boolean(target.visit),
    prescription: previous ? summary.previous_prescription_id : summary.prescription_id,
    prescriptionVersion: previous ? summary.previous_prescription_version : summary.prescription_version};
}

function rxInstructionLink(target, line = null, previous = false, allowed = null) {
  const {patient, prescription, prescriptionVersion: version} = target || {};
  if (![patient, prescription, version].every(value => Number.isSafeInteger(value) && value > 0)) return null;
  const current = careScopeGuard(), view = hc.view;
  const source = "処方ID " + prescription + " 第" + version + "版";
  const label = line ? (previous ? "比較元の" : "") + line + "行目を開く" : source + "を確認";
  const link = el("button", label, "text-button", {type: "button", onclick: () =>
    link.isConnected && (!allowed || allowed()) && current() && view === hc.view && settledScopeRequest === scopeRequest && !explainPatientScope(link.parentNode, patient) &&
    pharmacyOpenRegister(target, "prescriptions", line)});
  if (line) link.setAttribute("aria-label", label + "（" + source + "）");
  return link;
}

function rxWorkInstructionList({summary, items}, target, boardRx = null) {
  return el("ul", null, "rx-ix-changes-list", items.map(item => {
    if (typeof item === "string") return el("li", item, "hc-caution");
    const label = item.label || "追加指示";
    const previous = item.reason === "prescribed_only";
    const where = (Array.isArray(item.targets) ? item.targets : []).map(ref => {
      const {scope, number} = ref || {};
      if (scope === "prescription") return chip(previous ? "比較元 処方全体" : "処方全体", "warn");
      if (!Number.isSafeInteger(number) || number < 1 || (scope === "line" && number > RX_MAX_LINES)) {
        return chip("対象番号を確認してください", "warn");
      }
      if (scope === "line") {
        // A board comparison's old line belongs to the working edition, never to today's row at that index.
        const work = boardRx ? !previous && boardRx.lines[number - 1] && target :
          rxInstructionSourceTarget(summary, target, previous);
        const link = rxInstructionLink(work, number, previous);
        if (link) return link;
      }
      const name = {line: number + "行目", rp: "剤" + number, group: "調製グループ" + number, mix: "混合" + number}[scope];
      return name ? chip((previous ? "比較元 " : "") + name, "warn") : null;
    });
    const reason = {prescribed_only: "比較元の処方にのみ記載", dispensed_only: "今回の処方にのみ記載",
      processing_unconfirmed: "薬剤師未確認", narcotic_pca_unconfirmed: "薬剤師未確認",
      status_conflict: "指示の矛盾を確認してください", status_unknown: "指示の内容を確認してください",
      status_omitted: "記載を確認してください", status_none: "指示なし", status_not_applicable: "対象外"}[item.reason];
    const changes = rxInstructionAxes(item.changed_axes);
    const text = reason ? label + "：" + reason : changes.length ?
      label + "：" + changes + "に変更あり" : item.summary || label + "：要確認";
    return el("li", null, "", where, el("span", text));
  }));
}

function rxWorkInstructionSource({summary, items}, target) {
  if (!summary?.prescription_id) return null;
  const source = previous => {
    const work = rxInstructionSourceTarget(summary, target, previous);
    const id = work?.prescription;
    const label = Number.isSafeInteger(id) && id > 0 ? "処方ID " + id : "処方";
    return rxInstructionLink(work) || el("span", label + "の版を確認できません。表示を更新してください。", "hc-caution");
  };
  const compare = summary.previous_prescription_id && items.some(item => item.status === "different" ||
    item.reason === "prescribed_only" || item.reason === "dispensed_only" || item.reason === "missing_previous_target");
  const issued = summary.issued_on;
  return el("div", "訪問日までの直近" + (issued ? "・" + dayLabel(issued) + "交付" : "") + " ", "", source(false),
    compare ? el("div", "比較元 ", "", source(true)) : null);
}

// Only a fresh detail can carry the pharmacist's evidence. A list row or a write receipt cannot.
const rxOrderPositive = n => Number.isSafeInteger(n) && n > 0;

// A fresh read belongs to this open order only. Keep the board, its filters and any draft mounted.
async function rxOrderReadEvidence(order) {
  const {order_id: id, patient_id: patient, prescription_id: prescription, version, current_version: edition} = order;
  const {record, prescription: rx, handoff} = await api("hc/pharmacy/dispensing.order",
    {id, patient, prescription, version, prescription_version: edition, actor: hc.actor, part: "handoff"});
  const diff = handoff?.diff, now = diff?.versions?.current;
  if (!handoff?.has_order || handoff.role !== "pharmacist") throw Object.assign(new Error(), {code: "pharmacist_required"});
  if (!["order_id", "patient_id", "prescription_id", "step", "status"].every(k =>
    record?.[k] === order[k] && handoff.order?.[k] === order[k] && diff?.[k] === order[k]) ||
      record.version !== version || diff.order_version !== version || record.current_version !== edition ||
      record.current_digest !== order.current_digest || record.voided || record.visit_status === "cancelled" ||
      rx?.patient_id !== patient || rx.prescription_id !== prescription || rx.version !== edition || rx.voided_at ||
      now?.prescription_id !== prescription || now.prescription_version !== edition || now.digest !== order.current_digest ||
      now.voided || now.superseded_by || diff.transition_mode === "anomalous" || !Array.isArray(handoff.links)) return null;
  return {rx, diff, links: handoff.reference_state === "verified" ? handoff.links : []};
}

// No instruction can be represented by null or an omitted field in the two projections.
function rxOrderPacket(rx, diff, link) {
  const {packet, target_key: key, target} = link;
  if (!packet || target?.patient !== rx.patient_id || target.prescription !== rx.prescription_id ||
      target.prescriptionVersion !== rx.version || link.destination !== "pack_review" ||
      !rxDoseValidDay(packet.day) || link.dated_on !== packet.day || !rxTimings([packet.timing])) return null;
  const old = packet.target, change = rx.medication_changes?.[packet.number - 1];
  const sameOld = line => line && ["prescription_id", "prescription_version", "position", "instruction_version"]
    .every(k => (line[k] ?? null) === (old[k] ?? null));
  if (![packet.number, old?.prescription_id, old?.prescription_version, old?.position, change?.previous?.position]
    .every(rxOrderPositive) || old.instruction_version != null && !rxOrderPositive(old.instruction_version) ||
      change.confirmation !== "confirmed" || old.prescription_id !== (change.previous.prescription_id ?? rx.prescription_id) ||
      key !== (["stop", "hold"].includes(change.relation) ? "change:" + packet.number : "line:" + change.position)) return null;
  const targets = diff.targets.filter(row => row.target_key === key);
  const scope = targets.length === 1 && targets[0].old_pack_scope;
  if (scope?.origin !== "packet_impact" || scope.prescription_id !== rx.prescription_id ||
      scope.prescription_version !== rx.version || scope.incomplete_history !== false ||
      scope.indefinite_unconfirmed?.length || !Array.isArray(scope.slots)) return null;
  const slots = scope.slots.filter(s => s.change?.number === packet.number && s.change.relation === change.relation &&
    s.day === packet.day && s.timing === packet.timing && sameOld(s.target));
  if (slots.length !== 1 || !slots[0].drug_name) return null;
  const {drug_name: drug, evidence} = slots[0];
  const label = ["旧包", drug, packet.day, rxTimings([packet.timing]), "変更" + packet.number].join("　");
  const stock = (evidence?.linked_stock || []).filter(r => sameOld(r.target) && r.day === packet.day &&
    r.timing === packet.timing && r.place && r.place_kind && r.unit &&
    [r.item_key, r.item_version, r.observation_id, r.observation_version].every(rxOrderPositive) &&
    (packet.state === "confirmed" ? r.observation_id === packet.observation_id &&
      r.observation_version === packet.observation_version && r.place === packet.place && r.place_kind === packet.place_kind :
      evidence.unconfirmed?.some(u => u.reason === "stale_observation" && u.place === r.place && u.place_kind === r.place_kind &&
        u.observations?.some(o => o.observation_id === r.observation_id && o.version === r.observation_version))));
  if (packet.state === "unconfirmed" && ["unknown", "unconfirmed"].includes(evidence?.state) &&
      !evidence.candidates?.length && packet.observation_id == null) return {label: label + "　現物未確認", old, stock};
  if (packet.state !== "confirmed" || evidence?.state !== "confirmed" || evidence.unconfirmed?.length ||
      !packet.place || !packet.place_kind || ![packet.observation_id, packet.observation_version].every(rxOrderPositive)) return null;
  const matches = evidence.candidates?.filter(row => row.observation_id === packet.observation_id);
  const found = matches?.length === 1 && matches[0];
  if (!found || found.version !== packet.observation_version || found.day !== packet.day || found.timing !== packet.timing ||
      found.place !== packet.place || found.place_kind !== packet.place_kind || !rxOrderPositive(found.packets) ||
      found.matched_targets?.filter(sameOld).length !== 1) return null;
  return {label: label + "　" + found.place + "　現物確認済み（記録" + found.observation_id + "）", old, found, stock};
}

function rxOrderPacketPanel(order, rx, diff, link, current) {
  const initial = rxOrderPacket(rx, diff, link);
  if (!initial) return null;
  const key = link.packet;
  const panel = pharmacyReadPanel(rx.patient_id, initial.label, async (reload, valid, summary) => {
    const live = await rxOrderReadEvidence(order);
    if (!valid()) return null;
    const sameSlot = live?.links.filter(ref => ref.kind === "same_pack" && ref.target_key === link.target_key &&
      ref.packet?.number === key.number && ref.packet.day === key.day && ref.packet.timing === key.timing &&
      rxEqual(ref.packet.target, key.target) && (key.state === "unconfirmed" || ref.packet.state === "unconfirmed" ||
        ref.packet.observation_id === key.observation_id && ref.packet.place === key.place && ref.packet.place_kind === key.place_kind));
    const match = sameSlot?.length === 1 && rxOrderPacket(live.rx, live.diff, sameSlot[0]);
    if (!match) {
      summary.textContent = "旧包　" + key.day + "　" + rxTimings([key.timing]) + "　再確認が必要です";
      return readProblem("同じ変更と現物を照合できません。指図の版と保管場所を確認してください。", null, reload);
    }
    const {found, old, label, stock} = match;
    const selected = stock.filter(r => key.state === "unconfirmed" || r.observation_id === key.observation_id &&
      r.place === key.place && r.place_kind === key.place_kind);
    summary.textContent = label;
    const names = found?.copacked_lines?.map(line => line.drug_name).filter(Boolean);
    return el("div", null, "", el("p", "元の処方 " + old.prescription_id + "・第" + old.prescription_version + "版　保存位置 " + old.position +
      (old.instruction_version ? "　追加指示 第" + old.instruction_version + "版" : "")),
    found ? el("p", "現物記録 " + found.observation_id + "・第" + found.version + "版　" + found.packets + "包") :
      el("p", "この服用時点の現物は未確認です。", "hc-caution"),
    names?.length ? el("p", "同じ包の薬　" + names.join("、")) : null,
    ...selected.map(r => el("p", ["現物記録" + r.observation_id + "（" + r.place + "）で選んだ残薬" +
      r.item_key + "・第" + r.item_version + "版", r.planned && !r.taken_at && "回収予定",
      r.taken_at && r.taken_quantity > 0 && "持ち帰り " + r.taken_quantity + r.unit + " " + r.taken_at.replace("T", " "),
      r.recounted_on && "再計数 " + r.recounted_on, r.used_quantity > 0 && "活用済み " + r.used_quantity + r.unit]
      .filter(Boolean).join("　"))),
    el("p", "回収・再セット・残薬の活用はそれぞれ別の記録です。", "hc-quiet"));
  }, {current, loading: "旧包を照合しています…", failure: "旧包を読み込めませんでした。"});
  bindDisclosureEscape(panel);
  return panel;
}

function rxOrderDeliveryLabel(delivery) {
  const days = (prefix, count) => rxOrderPositive(count) && prefix + count + "日";
  const book = {missing: "手帳に明細なし", unlinked: "手帳の関連付けなし", unverified: "手帳の明細を要確認",
    unavailable: "交付記録を取得できません"}[delivery.state];
  const entries = delivery.state === "recorded" ? (delivery.records || []).filter(r => !r.recheck_required && !r.unmatched_reason)
    .map(r => days("手帳", r.days)) : [];
  const allocation = residualAllocationText(delivery.allocation, delivery.delivery_unit);
  const stock = allocation || (delivery.full_stock ? "全量を手持ちから充当" : rxOrderPositive(delivery.use_id) ? "活用済み" :
    delivery.course?.status === "selected" && delivery.course.action === "residual_first" ? "手持ちを使用予定" : "");
  const plan = delivery.course;
  const periods = plan?.status === "selected" && residualCourseFits(plan.action, plan, delivery.effective_days) &&
    plan.course.started_on === delivery.started_on && plan.course.ended_on === delivery.ended_on ?
    ["服用開始 " + plan.course.started_on + "〜" + plan.course.ended_on, "交付分の開始 " + plan.supply.started_on] : [];
  return [days("有効", delivery.effective_days), book, ...entries,
    delivery.non_delivery_records?.length && "非交付の記録あり", stock, ...periods, delivery.conflict && "交付記録が一致しません"]
    .filter(Boolean).join("　");
}

function rxOrderDeliveryPanel(order, number, line, delivery, current) {
  const patient = order.patient_id, prescription = order.prescription_id;
  const action = delivery.allocation?.reason ? "手持ちを確認" : delivery.use_id ? "使用記録を見る" :
    delivery.provision_changes?.length ? "提供した報告を見る" :
    delivery.conflict || delivery.records?.length || delivery.non_delivery_records?.length || delivery.state === "missing"
      ? "交付の内訳を確認" : "手持ちを確認";
  const label = [line.drug_name, rxTimings(line.timings), rxOrderDeliveryLabel(delivery), action].filter(Boolean).join("　");
  const panel = pharmacyReadPanel(patient, label, async (reload, valid, summary) => {
    const live = await rxOrderReadEvidence(order);
    if (!valid()) return null;
    const targets = live?.diff.targets.filter(t => t.target_key === "line:" + number);
    const latest = targets?.length === 1 && targets[0].delivery;
    const changed = () => {
      summary.textContent = line.drug_name + "　手持ちと交付を再確認";
      return readProblem("使用記録か交付の内容が変わりました。指図を開き直してください。", null, reload);
    };
    if (!latest || !delivery.revision || latest.revision !== delivery.revision ||
        !rxEqual(live.rx.lines[number - 1], line)) return changed();
    const data = await api("hc/pharmacy/residuals", {patient, prescription, part: "evidence"});
    if (!valid()) return null;
    const review = data.reconciliation, original = review?.basis?.original_prescription;
    const lines = original?.lines.filter(row => row.ordinal === number);
    const source = lines?.length === 1 && lines[0];
    if (!source || ![data, review.basis].every(d => d.patient_id === patient && d.prescription_id === prescription) ||
        data.version !== order.current_version || original.version !== data.version || original.prescription_id !== prescription ||
        original.voided !== false || original.content_digest !== order.current_digest || !rxOrderPositive(source.position) ||
        source.line_key !== `rx:${prescription}:pos:${source.position}` ||
        !["drug_name", "drug_code", "code_system", "rp_no"].every(k => source[k] === line[k]) ||
        !review.lines.some(row => row.line_key === source.line_key && (row.use_id ?? null) === (latest.use_id ?? null) &&
          row.effective_days === latest.effective_days && !row.delivery_preview &&
          row.allocation?.revision === latest.allocation?.revision &&
          rxEqual(row.provision_changes || [], latest.provision_changes || []) &&
          rxEqual(row.non_delivery_records || [], latest.non_delivery_records || []))) return changed();
    const books = review.basis.dispensing_records.filter(row => row.line_key === source.line_key);
    if (books.length !== latest.records.length || !latest.records.every(ref => books.some(row =>
      ["read_source_id", "version", "read_at", "linked_version", "prescription_version", "dispensed_on", "source_position", "recheck_required", "unmatched_reason"]
        .every(k => (row[k] ?? null) === (ref[k] ?? null)) && (ref.recheck_required || (row.days ?? null) === (ref.days ?? null))))) return changed();
    const facts = residualCorrectionFacts(data, source, null, {current: valid, reload, fromOrder: true, onDenied: reload.onDenied});
    return el("div", null, "", ...facts.items);
  }, {current, loading: "手持ちと交付を照合しています…", failure: "手持ちと交付を読み込めませんでした。"});
  bindDisclosureEscape(panel);
  return panel;
}

function rxOrderFollowupPanel(order, rx, candidate, link, current) {
  const panel = rxFollowupReference(rx, candidate, current);
  if (!panel.ontoggle) return panel;
  const open = panel.ontoggle, notice = el("div");
  panel.append(notice);
  const reads = sectionRuntime({turn: 0}, "turn");
  panel.ontoggle = async () => {
    reads.cancel();
    notice.replaceChildren();
    if (!panel.open) return open();
    const scope = careOperatorReadGuard();
    const read = reads.begin(() => current() && scope() && panel.open && panel.isConnected);
    if (!read.current()) return;
    notice.append(el("p", "指図と残薬調整を照合しています…", "hc-quiet", {role: "status"}));
    try {
      const live = await rxOrderReadEvidence(order);
      if (!read.current()) return;
      const refs = live?.links.filter(row => row.kind === "not_dispensed" && row.revision === candidate.revision);
      const items = live?.diff.followups?.filter(row => row.revision === candidate.revision);
      if (refs?.length !== 1 || !rxEqual(refs[0], link) || items?.length !== 1 || !rxEqual(items[0], candidate)) {
        notice.replaceChildren(el("p", "指図か調整の根拠が変わりました。指図を開き直してください。", "hc-caution"));
        return;
      }
      notice.replaceChildren();
      await open();
    } catch (error) {
      if (!read.current()) return;
      if (pharmacyReferenceDenied(error)) return panel.onReferenceInvalid?.(error);
      notice.replaceChildren(readProblem("指図と残薬調整を読み込めませんでした。", error, panel.ontoggle));
    }
  };
  return panel;
}

function rxOrderOrigins(target, points) {
  const date = {manual: "手入力", manual_retype_auto: "自動入力後に手で変更", auto: "自動入力",
    batch_reference: "前回終了日の翌日を選択", cleared: "入力を削除", unknown_draft: "由来不明"};
  const origin = target.date_origin?.origin ?? target.date_origin;
  const items = Object.hasOwn(date, origin) ? ["開始日　" + date[origin]] : [];
  const status = {unchanged: "変更なし", changed: "変更あり・要確認", unavailable: "照合できません",
    manual: "手入力", not_recorded: "記録なし", conflict: "登録時の記録が一致しません"};
  if (points.includes("previous_delivery_changed")) items.push("前回の交付記録が変わりました");
  for (const [key, label] of [["dates", "開始日の根拠"], ["packaging", "包装の根拠"]]) {
    const value = points.includes(key + "_source_changed") ? "changed" :
      points.includes(key + "_source_unavailable") ? "unavailable" : target.evidence_recheck?.[key];
    if (Object.hasOwn(status, value)) items.push(label + "　" + status[value]);
  }
  return items;
}

function rxOrderReview(order, rx, diff, work, current, links, verified) {
  if (!diff || !current() || order.status === "cancelled" || order.voided || rx.voided_at) return null;
  const box = el("section", null, "dispensing-diff rx-instruction-changes actor-restricted",
    {"aria-label": "薬剤師の確認点"}, el("h3", "薬剤師の確認点"));
  box.refreshActor = box.refreshActorRead = () => {if (!current()) box.remove();};
  const version = diff.versions?.current, start = diff.versions?.work_started;
  const unavailable = () => {
    box.append(el("p", "差分を照合できません。指図を開き直してください。", "hc-caution"));
    return box;
  };
  if (diff.order_id !== order.order_id || diff.order_version !== order.version || diff.patient_id !== order.patient_id ||
      diff.prescription_id !== order.prescription_id || diff.step !== order.step || diff.status !== order.status ||
      rx.patient_id !== order.patient_id || rx.prescription_id !== order.prescription_id ||
      version?.prescription_id !== rx.prescription_id || !Number.isSafeInteger(rx.version) || rx.version < 1 ||
      version.prescription_version !== rx.version || order.current_version !== rx.version ||
      !order.current_digest || version.digest !== order.current_digest || version.voided || version.superseded_by ||
      !start || start.content_version !== order.content_version || start.content_digest !== order.content_digest ||
      diff.transition_mode === "anomalous" || !Array.isArray(diff.unavailable_sources) ||
      ![diff.inquiries, diff.residual_uses, diff.targets].every(items => Array.isArray(items) && items.every(Boolean)))
    return unavailable();
  const labels = {unanswered: "未回答", answered_pending_decision: "回答あり・反映未判定",
    partially_reflected: "一部反映", withdrawn: "取下げ"};
  const rows = [], panels = [], deliveryKeys = new Set();
  const addPanel = panel => {
    panel.onReferenceInvalid = error => {
      if (pharmacyReferenceDenied(error)) box.replaceChildren(el("p", "閲覧権限を確認してください。", "hc-caution"));
    };
    panels.push(panel);
  };
  const matchingLine = (number, key, linked = false) => {
    const line = Number.isSafeInteger(number) && number > 0 && rx.lines[number - 1];
    const targets = diff.targets.filter(t => t.target_key === key);
    if (!line || typeof key !== "string" || !key || targets.length !== 1) return null;
    // Only the server's destination=line binds an opaque key to a displayed row.
    const drug = targets[0].effective_instruction;
    if (!drug && !linked) return null;
    if (drug) {
      // The diff projection omits empty arrays, including unspecified dose times.
      const {timings = []} = drug;
      if (!["drug_name", "drug_code", "code_system", "rp_no"].every(k => rxEqual(line[k], drug[k])) ||
          !rxEqual(line.timings === undefined ? [] : line.timings, timings)) return null;
    }
    return {line, target: targets[0]};
  };
  const inquiry = item => "照会 " + item.inquiry_id;
  for (const item of diff.inquiries) {
    if (item.unresolved || item.status_kind === "withdrawn") rows.push([inquiry(item), labels[item.status_kind] || "要確認"]);
  }
  for (const use of diff.residual_uses) {
    if (!use.needs_recheck && !use.unresolved && !use.cancelled) continue;
    const match = matchingLine(use.line_no, "line:" + use.line_no);
    const matched = match?.target.residual_links?.some(link => link.use_id === use.use_id && link.line_no === use.line_no);
    const action = use.cancelled ? "使用取消" : "使用を再確認";
    const reason = use.inquiry_id && !use.cancelled ? inquiry(use) + " " + (labels[use.status_kind] || "要確認") : "";
    rows.push(["残薬使用 " + use.use_id, [matched ? match.line.drug_name : "対象薬未確認",
      matched && rxTimings(match.line.timings), action, reason].filter(Boolean).join("　")]);
  }
  for (const target of diff.targets) {
    const {target_key: key, original_diff: original} = target;
    const number = typeof key === "string" && /^line:[1-9][0-9]*$/.test(key) && Number(key.slice(5));
    const match = number && matchingLine(number, key), delivery = target.delivery;
    if (match && delivery && (!["recorded", "unlinked"].includes(delivery.state) || delivery.conflict ||
        delivery.use_id || delivery.course || delivery.allocation || delivery.records?.length || delivery.non_delivery_records?.length || delivery.provision_changes?.length)) {
      deliveryKeys.add(key);
      if (delivery.state === "unavailable" || !delivery.revision) rows.push([match.line.drug_name, "交付記録を取得できません"]);
      else addPanel(rxOrderDeliveryPanel(order, number, match.line, delivery, current));
    }
    const points = Array.isArray(target.recheck_points) ? target.recheck_points : [];
    const origins = number ? rxOrderOrigins(target, points) : [];
    if (!original && !points.length && !origins.length) continue;
    const changes = match ? origins : [];
    if (!match || points.includes("original_line_unmatched")) {
      changes.push(match ? "原指示の対応行が不明" : "対象の行を照合できません");
    } else if (original) {
      const fields = Array.isArray(original.fields) && original.fields.map(field =>
        typeof field === "string" && Object.hasOwn(RX_PAPER_FIELD_NAMES, field) ? RX_PAPER_FIELD_NAMES[field] : "その他の項目");
      changes.push(fields?.length && Number.isSafeInteger(original.original_version) && original.original_version > 0 &&
        original.original_version <= rx.version ?
        "原指示 第" + original.original_version + "版と異なる項目　" + [...new Set(fields)].join("・") : "原指示との比較が必要です");
    }
    if (match && points.includes("residual_use_added")) changes.push("残薬使用の追加");
    if (match && points.includes("residual_use_cancelled") && !target.residual_links?.some(use => use.cancelled))
      changes.push("残薬使用の取消");
    if (changes.length) rows.push([match ? [match.line.drug_name, rxTimings(match.line.timings)].filter(Boolean).join("　") :
      "対象薬未確認", changes.join("　")]);
  }
  // Stops and holds have a change number, not a line in the new prescription.
  // Older servers returned only a change number. Never guess among multiple slots.
  const orderChange = ref => {
    const matches = diff.targets.filter(t => t.target_key === ref.target_key);
    if (matches.length !== 1 || !Array.isArray(rx.medication_changes)) return null;
    const index = rx.medication_changes.findIndex((_, i) => ref.target_key === "change:" + (i + 1));
    const item = rx.medication_changes[index], number = index + 1;
    if (item?.confirmation !== "confirmed" || !["stop", "hold"].includes(item.relation) || item.position != null) return null;
    if (ref.kind === "change_first") {
      return rxDoseValidDay(ref.dated_on) && item.starts_on === ref.dated_on ? {number, day: ref.dated_on} : null;
    }
    const scope = matches[0].old_pack_scope;
    if (scope?.origin !== "packet_impact" || scope.prescription_id !== rx.prescription_id ||
        scope.prescription_version !== rx.version || scope.incomplete_history !== false || scope.indefinite_unconfirmed?.length ||
        !Array.isArray(scope.slots) || !Array.isArray(scope.pending ?? [])) return null;
    // A legacy reference without a packet key is unambiguous only for a single slot.
    if (scope.slots.length !== 1) return null;
    for (const slot of scope.slots) {
      if (slot?.change?.number !== number || slot.change.relation !== item.relation ||
          slot.evidence?.state !== "confirmed" || slot.evidence.unconfirmed?.length ||
          !Array.isArray(slot.evidence.candidates) || slot.evidence.candidates.length !== 1) continue;
      const {day, timing, target} = slot, packet = slot.evidence.candidates[0], old = item.previous;
      if (!rxDoseValidDay(day) || !rxTimings([timing]) || packet?.day !== day || packet.timing !== timing ||
          scope.pending?.some(p => !rxDoseValidDay(p?.day) || p.day === day && (!rxTimings([p.timing]) || p.timing === timing)) ||
          ![packet.observation_id, packet.version, packet.packets, target?.prescription_id, target?.prescription_version,
            target?.position, old?.position].every(n => Number.isSafeInteger(n) && n > 0) ||
          !Array.isArray(packet.matched_targets) || packet.matched_targets.filter(t => rxEqual(t, target)).length !== 1 ||
          target.prescription_id !== (old.prescription_id ?? rx.prescription_id)) continue;
      // A verified same_pack link can cover transfer-only editions. The destination
      // still checks the actual observation, its edition and the original change.
      if ((old.prescription_id == null) !== (old.version == null)) continue;
      if (old.version != null && (!Number.isSafeInteger(old.version) || old.version < 1 ||
          target.prescription_version !== old.version && !verified)) continue;
      return {number, day, timing, observation: packet.observation_id, observationVersion: packet.version,
        origin: target.prescription_id, originVersion: target.prescription_version};
    }
    return null;
  };
  const destinations = {on_hand: ["手持ちと交付", "residual"], change_first: ["変更初回", "change_history"],
    same_pack: ["同包", "pack_review"], not_dispensed: ["前回非交付", "followup"],
    period_unknown: ["期間未確定", "period_confirmation"], inquiry: ["照会", "inquiry"]};
  for (const ref of Array.isArray(links) ? links : []) {
    if (!ref || !Object.hasOwn(destinations, ref.kind)) continue;
    const [name, destination] = destinations[ref.kind], target = ref.target;
    const same = target?.patient === work.patient && target.prescription === work.prescription &&
      target.prescriptionVersion === rx.version;
    if (ref.kind === "on_hand" && deliveryKeys.has(ref.target_key) &&
        (same || ref.use_id && diff.targets.some(row => row.target_key === ref.target_key && row.delivery?.use_id === ref.use_id))) continue;
    if (ref.kind === "same_pack" && (ref.packet || !/^change:[1-9][0-9]*$/.test(ref.target_key))) {
      const panel = same && verified && rxOrderPacketPanel(order, rx, diff, ref, current);
      if (panel) addPanel(panel);
      else rows.push(["旧包", "服用時点と現物を照合できません。指図を開き直してください。"]);
      continue;
    }
    const other = verified && target?.patient === work.patient && target.prescription !== work.prescription &&
      [target.prescription, target.prescriptionVersion].every(n => Number.isSafeInteger(n) && n > 0);
    if (ref.kind === "not_dispensed") {
      const candidates = (diff.followups || []).filter(item => other && ref.destination === "followup" &&
        ref.line == null && item.patient_id === rx.patient_id && item.prescription_id === rx.prescription_id &&
        item.prescription_version === rx.version && item.source_prescription_id === target.prescription &&
        item.source_prescription_version === target.prescriptionVersion && rxOrderPositive(item.source_position) &&
        item.source_position === ref.source_position && item.revision && item.revision === ref.revision &&
        item.state === ref.state && Array.isArray(item.evidence) && item.evidence.length &&
        item.evidence.length === ref.evidence?.length && item.evidence.every((e, i) =>
          [e.adjustment_id, e.version, e.prescription_id, e.prescription_version].every(rxOrderPositive) &&
          ["adjustment_id", "version", "prescription_id", "prescription_version", "outcome", "inquiry_id", "inquiry_version"]
            .every(k => (e[k] ?? null) === (ref.evidence[i]?.[k] ?? null))));
      if (candidates.length === 1) addPanel(rxOrderFollowupPanel(order, rx, candidates[0], ref, current));
      else rows.push(["今回記載なし", "元の処方と残薬調整を照合できません。指図を開き直してください。"]);
      continue;
    }
    const inquiry = ref.kind === "inquiry" && Number.isSafeInteger(ref.inquiry_id) && ref.inquiry_id > 0 &&
      [...diff.inquiries, ...diff.residual_uses].some(row => row.inquiry_id === ref.inquiry_id);
    if (ref.kind === "inquiry" && !inquiry) continue;
    const match = same && ref.destination === "line" && matchingLine(ref.line, ref.target_key, true);
    const specific = same && destination === ref.destination && ["change_first", "same_pack"].includes(ref.kind) &&
      !(typeof ref.target_key === "string" && ref.target_key.startsWith("line:"));
    const change = specific && orderChange(ref);
    const date = change?.timing ? change.day + rxTimings([change.timing]) : ref.dated_on;
    const label = [name, inquiry && ref.inquiry_id, date, match && match.line.drug_name,
      match && rxTimings(match.line.timings)].filter(Boolean).join(" ");
    let link;
    if (match) {
      link = rxInstructionLink(work, ref.line, false, current);
    } else if ((same || other) && destination === ref.destination && (!specific || change)) {
      const orderReference = {destination, ...(change && {change}), inquiry: inquiry ? ref.inquiry_id : null, current: careScopeGuard(),
        prescription: target.prescription, version: target.prescriptionVersion};
      link = rxInstructionLink({...work, orderReference}, null, false, current);
      if (change) link.textContent = "変更" + change.number + (change.timing ? "の旧包を開く" : "を開く");
      else link.textContent = other ? "処方ID " + target.prescription + " 第" + target.prescriptionVersion + "版を開く" : "確認先を開く";
    }
    if (link) link.setAttribute("aria-label", label + "　" + link.textContent);
    const existing = inquiry && rows.find(row => row[0] === "照会 " + ref.inquiry_id);
    const action = link || (specific ? "変更と確認先を照合できません" : "参照先の版を確認できません");
    if (existing) {
      existing[0] = label;
      existing[1] = el("div", null, "hc-inline", el("span", existing[1]), action);
    } else if (change) {
      const when = el("time", null, "", {dateTime: change.day}, date.slice(0, 5), el("wbr"), date.slice(5));
      rows.push([el("span", name + " ", "", when), action]);
    } else rows.push([label, action]);
  }
  const flags = new Set(diff.status_flags || []);
  if (flags.has("remand")) rows.push(["差し戻し", "要確認"]);
  if (flags.has("late_evidence")) rows.push(["指図作成後", "照会・残薬の更新を確認"]);
  if (flags.has("evidence_corrected")) rows.push(["根拠の訂正", "要確認"]);
  if (diff.changed) rows.unshift(["処方変更", "作業開始後に調剤内容が変更"]);
  if (!panels.length && !rows.length && diff.review_status === "review_required") rows.push(["指図", "確認が必要です"]);
  if (!panels.length && !rows.length && diff.review_status === "no_review_needed" && !diff.unavailable_sources.length) return null;
  const missing = acquisitionLabel("not_fetched");
  const edition = n => Number.isSafeInteger(n) && n > 0 ? "第" + n + "版" : missing;
  box.append(el("div", null, "dispensing-line hc-quiet",
    ["交付日 " + (rx.issued_on || missing), "登録 " + edition(diff.versions.registered?.prescription_version),
      "現在 " + edition(rx.version), "作業開始 " + (start.locked ? edition(start.content_version) : "未固定")].map(text => el("span", text))));
  if (rows.length) {
    const {table, body} = rowTable(["対象", "変更・未確認"], {label: "指図の変更と未確認事項"});
    for (const row of rows) body.append(plainRow(row));
    box.append(table, el("div", null, "hc-inline", rxInstructionLink(work, null, false, current)));
  }
  box.append(...panels);
  const sources = {dispensing_records: "交付記録", unmatched_dispensing_records: "手帳の対応行", packaging_origin: "包装の由来", old_pack_review: "旧包",
    original_diff: diff.targets.some(t => t.original_diff) ? "原指示との差の一部" : "原指示との差",
    evidence_recheck: "採用時の根拠との照合", zero_dispense_confirmations: "非交付", registered_prescription: "登録版", period_origins: "日付の由来"};
  if (diff.review_status === "partial_unavailable" || diff.unavailable_sources.length) {
    const missing = new Set(diff.unavailable_sources.map(key => sources[key] || "その他の根拠"));
    box.append(el("p", "未取得　" + ([...missing].join("・") || "一部の根拠"), "hc-quiet"));
  }
  return box;
}

// The return trip checks the original order and prescription editions again.
function showDispensingBoard(options = {}) {
  const current = hcScreen();
  const readOnly = !canWriteNonclinical();
  const steps = {input: "入力", packaging: "一包化（ピッキング含む）", audit: "監査", stapling: "ホチキス止め", set: "セット"};
  const kinds = {regular: "定期", temporary: "臨時", partial: "一部"};
  const priorities = {normal: "通常", high: "優先", urgent: "至急"};
  const actions = {start: "開始", done: "完了", not_applicable: "対象外", remand: "差し戻し", removal: "抜薬", restart: "訂正した処方で再開", cancel: "取消し"};
  const checks = {prescription: "処方内容との照合", drug: "薬剤名・数量・用法", packaging: "一包化の中身",
    label: "薬袋・ラベル", patient: "患者の確認"};
  const disposition = {store: "保管", return: "返納", consult: "廃棄の相談"};
  const button = (text, onclick, primary = false) => el("button", text, primary ? "button button-primary" : "button", {type: "button", onclick});
  const field = (label, control) => el("label", label, "hc-field", control);
  const input = (type = "text") => el("input", null, "", {type, autocomplete: "off"});
  const choose = (pairs, value = "") => {
    const select = pickList(pairs);
    select.value = String(value);
    return select;
  };
  const states = {"": "進行中", ...steps, ready: "完了", cancelled: "取消済み"};
  const filter = choose(Object.entries(states));
  const dueOn = input("date"), list = el("div"), detail = el("section", null, "dispensing-detail", {"aria-label": "指図の詳細"});
  const status = el("p", null, "hc-quiet", {role: "status"});
  const byVisit = options.visit != null;
  let target = options.workTarget || (byVisit ? {patient: options.patient, visit: options.visit} : null);
  const visitFilter = byVisit ? target : null;
  // Only the visit this screen was opened from is a source. One learned from another order must not follow the reader.
  const arrivedVisit = target?.visit;
  const clear = () => setScreen("pharmacy.dispensing");
  if (target && (!Number.isSafeInteger(target.patient) || target.patient < 1 || target.patient !== options.patient ||
      !scopeAllowsPatient(target.patient) || (options.workTarget && !options.workTarget.current()) ||
      (byVisit && (!Number.isSafeInteger(options.visit) || options.visit < 1 || target.visit !== options.visit)))) {
    shell.heading("調剤ボード");
    return hcMain(el("div", null, "dispensing-board", el("p", "訪問と患者の表示範囲を確認してください。", "state-note"),
      button("絞り込み解除", clear)));
  }
  // Keep other work reachable while a filtered list is loading or unavailable.
  let menu = target && pharmacyFlow("dispensing", target, current);
  const byPatient = target && !byVisit;
  // A visit keeps its own actions beside the source. Patient lists share the queue's filters and pagination.
  const pageTools = byPatient || (!target && options.patient == null && options.prescription == null && options.order == null);
  const releaseVisit = byVisit && button("絞り込み解除", clear);
  if (byVisit) releaseVisit.setAttribute("aria-label", "訪問の絞り込み解除");
  const linked = row => pharmacyMatchesVisit(target, row) && row.status !== "cancelled" && row.visit_status !== "cancelled";
  function selectTarget(next) {
    target = next;
    const updated = pharmacyFlow("dispensing", target, current);
    menu.after(updated);
    menu.remove();
    menu = updated;
  }
  function workSelection(row, prescriptionVersion = row.current_version) {
    const patient = row.patient_id, prescription = row.prescription_id;
    const visit = row.visit_id && row.visit_status !== "cancelled" ? row.visit_id : null;
    const sameVisit = row.visit_id && target && pharmacyMatchesVisit(target, row);
    if (sameVisit && row.visit_created_at != null) pharmacyUpdateReturn(target.back, row, Boolean(visit));
    const carried = !target?.visit || target.visit === arrivedVisit;
    const source = target?.patient === patient && (row.visit_id ? visit && sameVisit : carried) ? target : null;
    const context = visit ? {visit, date: row.visit_date, time: row.start_time, created: row.visit_created_at} : {};
    const order = row.status !== "cancelled" && row.visit_status !== "cancelled" && row.order_id;
    // A voided prescription still has an order history and can require removal.
    const work = {...source, ...context, patient, prescription, prescriptionVersion, order, orderVersion: row.version, registeredOrder: null,
      orderKind: order && row.kind, sourceOnly: !visit && Boolean(source?.visit)};
    return row.voided ? pharmacyWithoutPrescription(work) : work;
  }
  function workflow(selection) {
    // Visit-filtered details have already passed the linked() check in show().
    if (target) selectTarget(selection);
    return pharmacyFlow("dispensing", selection, current);
  }
  const entries = new Map(), pendingSchedules = new Map();
  const filters = byVisit ? null : boardTools("絞り込み", field("工程・状態", filter), field("配達予定日", dueOn));
  filters?.classList.add("dispensing-filters");
  const applied = pageTools ? el("span", null, "dispensing-applied", {"aria-hidden": "true"}) : null;
  const condition = filters && el("span", null, "dispensing-condition");
  if (condition) filters.querySelector(".board-tools-label").append(condition);
  const listFocus = () => byVisit ? releaseVisit : filters.open ? filter : filters.firstElementChild;
  let generation = 0, selection = 0, offset = 0, origin = null, shown = null;
  let pendingLeave = null, choicePrescription = null, listedPatient = null;
  const leave = async (proceed, closing = false) => {
    const turn = selection, scope = careScopeGuard();
    const decision = leaveEditors(detail, proceed, {closing, current: () => current() && turn === selection && scope()});
    pendingLeave = decision;
    try {return await decision;}
    finally {if (pendingLeave === decision) pendingLeave = null;}
  };
  const state = row => row.status === "cancelled" ? "取消済み" : row.voided ? "処方が取り消されました" :
    row.changed ? "処方の内容が変わりました" :
    row.status === "ready" ? "セット完了" : steps[row.step] + (row.started ? "・作業中" : "");
  const subject = row => row.patient_name + "（患者ID " + row.patient_id + "）";
  // The board and the detail lead with the person and what needs attention; caption() keeps every fact in one printed line.
  const flags = {urgent: "urgent", high: "warn"};
  const flag = row => flags[row.priority] ? chip(priorities[row.priority], flags[row.priority]) : null;
  const tone = row => row.status === "cancelled" ? "muted" : row.voided || row.changed ? "warn" :
    row.status === "ready" ? "done" : row.started ? "info" : "";
  const line = (cls, ...parts) => parts.some(Boolean) ? el("span", null, cls, ...parts.filter(Boolean)) : null;
  const facts = (...values) => line("dispensing-line dispensing-facts", ...values.filter(Boolean).map(text => el("span", text)));
  const due = (row, label = "") => {
    const today = siteToday(), open = row.status === "open";
    return line("dispensing-line", row.due_on && label + dayLabel(row.due_on), open && row.due_on && row.due_on < today &&
      chip("予定日を過ぎています", "warn"), open && row.due_on === today && chip("今日", "info"));
  };
  function candidateTarget(row) {
    return {patient: row.patient_id, visit: row.visit_id, created: row.visit_created_at, orderKind: row.kind,
      orderVersion: row.version, prescriptionVersion: row.current_version,
      cancelled: row.status === "cancelled", visitCancelled: row.visit_status === "cancelled"};
  }
  function entry(row, inList = true, fromRegistration = null) {
    const ix = rxWorkInstructionNotice(row, "dispensing_board");
    const ixChip = ix.missingTarget ? chip(RX_MISSING_TARGET_LABEL, "warn") :
      ix.unconfirmed ? chip("追加指示の確認待ち", "warn") : ix.changed ?
      chip("追加指示の変更あり", "warn") : ix.items.length ? chip("追加指示を確認", "warn") : null;
    const patient = fromRegistration ? ledgerIdentity(row.patient_name || fromRegistration.name, row.patient_id) :
      "患者ID " + row.patient_id;
    const open = el("button", null, "button dispensing-entry", {type: "button", onclick: () => leave(() => {
      if (fromRegistration && (!fromRegistration.live() || !open.isConnected)) return;
      origin = open;
      return show(row.order_id, row.patient_id, row.prescription_id, {...candidateTarget(row), fromRegistration});
    })},
      line("dispensing-line", el("strong", inList ? row.patient_name : kinds[row.kind]), flag(row), ixChip),
      line("dispensing-line", !inList ? chip(state(row), tone(row) || "info") :
        tone(row) && chip(tone(row) === "info" ? "作業中" : state(row), tone(row)),
        row.assignee && staffLabel(row.assignee)),
      due(row, "配達 "),
      facts(inList ? kinds[row.kind] : !fromRegistration && row.patient_name, dayLabel(row.issued_on) + " 交付", row.institution, row.department),
      facts(patient, "処方ID " + row.prescription_id,
        "指図 " + row.order_id, row.visit_date && "訪問 " + visitWhen(row),
        row.visit_id ? "訪問ID " + row.visit_id : "関連訪問なし", row.visit_status === "cancelled" && "訪問取消済み"));
    if (inList) {
      open.dataset.readingRow = "true";
      entries.set(row.order_id, open);
    }
    return open;
  }
  function mark() {
    for (const [id, node] of entries) {
      if (id === shown) node.setAttribute("aria-current", "true"); else node.removeAttribute("aria-current");
    }
  }
  const caption = row => [subject(row), row.issued_on + " 交付", kinds[row.kind], priorities[row.priority],
    row.visit_id && "訪問ID " + row.visit_id, row.due_on && "配達 " + row.due_on,
    state(row), row.assignee && "担当 " + staffLabel(row.assignee),
    "指図 " + row.order_id].filter(Boolean).join(" ・ ");
  function close() {
    const back = origin?.isConnected ? origin : entries.get(shown) || listFocus();
    ++selection;
    shown = null;
    mark();
    detail.replaceChildren();
    back.focus();
  }
  function drawPanel(title, ...nodes) {
    const heading = el("h2", null, "", {tabIndex: -1}, title);
    const back = button("一覧に戻る", () => leave(close, true));
    detail.replaceChildren(el("div", null, "dispensing-detail-head", heading, back), ...nodes);
    return heading;
  }
  function panel(...content) {drawPanel(...content).focus();}
  function jump(label, controls) {
    controls.tabIndex = -1;
    return el("button", label, "text-button dispensing-jump", {type: "button", onclick: () => {
      controls.focus({preventScroll: true});
      controls.scrollIntoView({block: "start"});
    }});
  }
  function stopCancelledVisit(rows) {
    if (!byVisit || !rows.length || !rows.every(row => row.visit_status === "cancelled" &&
        row.visit_created_at != null && pharmacyMatchesVisit(visitFilter, row))) return false;
    const active = document.activeElement;
    const inside = [menu, toolbar, list, detail].some(node => node?.contains(active));
    // A late list or detail must not reopen this visit or offer a new order for it.
    ++generation;
    ++selection;
    pharmacyUpdateReturn(visitFilter.back, rows[0], false);
    const voided = rows.some(row => row.voided && row.prescription_id === target.prescription);
    selectTarget({patient: target.patient, prescription: voided ? null : target.prescription,
      prescriptionVersion: voided ? null : target.prescriptionVersion});
    entries.clear();
    list.replaceChildren();
    if (hasEditors(detail)) {
      detail.querySelector(".dispensing-diff")?.remove();
      detail.querySelector(".pharmacy-flow")?.remove();
    } else detail.replaceChildren();
    toolbar.replaceChildren(releaseVisit);
    status.textContent = "訪問取消済みです。絞り込みを解除して他の指図を確認できます。";
    // A narrow screen hides these two beside an open detail. This notice and its way out must stay visible.
    for (const node of [toolbar, status]) node.classList.add("dispensing-ended");
    if (inside && (active === releaseVisit || !detail.contains(active))) releaseVisit.focus();
    return true;
  }
  async function readOrders(params) {
    if (!byVisit) return api("hc/pharmacy/dispensing.board", params);
    // A visit includes completed orders and can have more than one prescription.
    const {visits} = await api("hc/pharmacy/dispensing.by-visits", {visit_ids: String(options.visit)});
    const items = visits?.[options.visit];
    if (!Array.isArray(items)) throw new Error("visit_mismatch");
    return {items};
  }
  async function load(focus) {
    if (byVisit && !target.visit) return;
    const turn = ++generation, scope = careScopeGuard(), key = filter.value, date = dueOn.value;
    const previous = target;
    // A cancelled leave keeps the previous query. Announce only the conditions
    // actually used by the list, even if the disclosure is already closed.
    if (filters) {
      const value = states[key] + (date ? "・配達 " + date : "");
      condition.textContent = value;
      filters.firstElementChild.setAttribute("aria-label", "絞り込み　" + value);
      if (applied) {
        // Keep the applied value visible while the list is loading, empty or unavailable.
        applied.textContent = value;
        status.before(applied);
      }
    }
    filter.onchange = dueOn.onchange = () => {
      const next = filter.value, day = dueOn.value;
      filter.value = key;
      dueOn.value = date;
      return leave(() => {filter.value = next; dueOn.value = day; reset();});
    };
    const params = {status: Object.hasOwn(steps, key) ? "open" : key || "open", offset};
    if (byPatient) params.patient = target.patient;
    if (Object.hasOwn(steps, key)) params.step = key;
    if (date) params.due_on = date;
    if (focus && scopeAllowsPatient(focus.patient)) {
      params.focus_patient = focus.patient;
      params.focus_prescription = focus.prescription;
    }
    const active = document.activeElement;
    const back = [...entries].find(([, node]) => node === active)?.[0];
    list.replaceChildren();
    entries.clear();
    listedPatient = null;
    if (target && !scopeAllowsPatient(target.patient)) {
      status.textContent = "訪問と患者の表示範囲を確認してください。";
      return;
    }
    status.textContent = "指図を読み込んでいます…";
    try {
      const data = await readOrders(params);
      if (!current() || turn !== generation) return;
      if (!scope() || (target && !scopeAllowsPatient(target.patient))) {
        status.textContent = "表示範囲を確認してください。";
        return;
      }
      if (byVisit && !data.items.every(linked)) {
        if (stopCancelledVisit(data.items)) {
          // Emptying the list before this read already dropped the focus of its entry.
          if (back != null && (!document.activeElement || document.activeElement === document.body)) releaseVisit.focus();
          return;
        }
        throw new Error("visit_mismatch");
      }
      const rows = data.items.filter(row => (!target || row.patient_id === target.patient) && scopeAllowsPatient(row.patient_id));
      if (byPatient) listedPatient = rows.find(row => row.patient_name);
      const columns = el("div", null, "dispensing-columns");
      const pageCount = (offset || data.more ? "このページに" : "全") + rows.length + "件";
      // On a narrow board share the first visible heading. Empty columns are hidden there.
      let showCount = pageTools;
      for (const [step, name] of Object.entries(steps)) {
        const items = rows.filter(row => row.step === step);
        if (!items.length && (key || !rows.length || byVisit)) continue;
        const count = showCount && items.length ? el("span", null, "hc-quiet dispensing-page-count",
          applied, el("span", pageCount), {"aria-hidden": "true"}) : null;
        if (count) showCount = false;
        columns.append(el("section", null, "", el("h3", name, "", el("span", items.length + "件", "hc-quiet"), count),
          el("div", null, "cards", items.map(row => entry(row)))));
      }
      const page = el("div", null, "hc-inline");
      const move = delta => {offset += delta; listFocus().focus(); load();};
      if (offset) page.append(button("前の50件", () => move(-50)));
      if (data.more) page.append(button("次の50件", () => move(50)));
      status.textContent = rows.length ? pageCount : "該当する指図はありません。";
      list.append(columns, page);
      mark();
      if (back && !document.hidden && (document.activeElement === active || document.activeElement === document.body)) {
        (entries.get(back) || listFocus()).focus({preventScroll: true});
      }
      const initialOrder = byVisit && selection === 0 && options.order != null;
      if (initialOrder) {
        const matches = rows.filter(row => row.order_id === options.order);
        if (matches.length === 1) {
          const [order] = matches;
          return show(order.order_id, options.patient, order.prescription_id, candidateTarget(order));
        }
      }
      // The visit list is complete. A patient list may only contain one filtered page.
      const removed = byVisit && previous === target && target.order && !rows.some(row =>
        row.order_id === target.order && row.prescription_id === target.prescription && matchesSelection(target, row));
      if (removed) selectTarget(visitFilter);
      else if (previous === target && target?.prescription && rows.some(row =>
        row.prescription_id === target.prescription && row.voided)) selectTarget(pharmacyWithoutPrescription(target));
      if (initialOrder || removed) {
        status.textContent = "訪問に関連する指図が変わりました。" + (rows.length ? "現在の一覧から選んでください。" : "現在は該当する指図がありません。");
      }
      return data.focus_order_id;
    } catch {
      if (current() && turn === generation) status.replaceChildren("一覧を取得できませんでした。", button("再読込", () => load()));
    }
  }
  const reset = () => {offset = 0; ++selection; shown = null; detail.replaceChildren(); pageRead = load();};

  const activeEpisode = item => item.phase !== "cancelled" && item.visit_status !== "cancelled";
  async function draftEpisodes(patient, valid) {
    const {items, more} = await api("hc/pharmacy/episodes", {patient});
    const visit = target?.visit;
    if (!visit || !more || !valid() || items.some(item => item.visit_id === visit)) return items;
    // Older appointments can be outside the first page. Fetch just the chosen one.
    const {episode} = await api("hc/pharmacy/episodes", {patient, visit});
    if (!episode) return items;
    if (episode.patient_id !== patient || episode.visit_id !== visit || !Number.isSafeInteger(episode.episode_id) ||
        episode.episode_id <= 0 || items.some(item => item.episode_id === episode.episode_id)) throw new Error("visit_mismatch");
    return [episode, ...items];
  }
  function visitPicker(episodes, selected = "") {
    return choose([["", "結び付けない"], ...episodes.filter(activeEpisode)
      .map(e => [e.episode_id, [e.visit_date && visitWhen(e), "訪問ID " + e.visit_id, "エピソード " + e.episode_id]
        .filter(Boolean).join(" ・ ")])], selected);
  }
  function offerVisit(editor, episodes, visit, changes, valid) {
    if (!target?.visit) return;
    const matches = episodes.filter(item => pharmacyMatchesVisit(target, item) && activeEpisode(item));
    if (matches.length !== 1 || visit.value === String(matches[0].episode_id)) return;
    editor.append(button("訪問ID " + target.visit + " を関連訪問に選ぶ", () => {
      if (!valid() || !editor.isConnected || editor.getAttribute("aria-busy") === "true") return;
      visit.value = String(matches[0].episode_id);
      changes.compare();
      visit.focus();
    }));
  }
  function draft(patient, rx, episodes, valid) {
    const kind = choose(Object.entries(kinds), rx.prescription_kind || "regular");
    const priority = choose(Object.entries(priorities), "normal"), delivery = input("date");
    const visit = visitPicker(episodes);
    const imported = ["import", "read"].includes(rx.entry_method);
    const done = choose([["", "入力から"], ["done", "入力済みとして記録"]]);
    const reopen = selected => leave(() => begin(patient, rx.prescription_id, {kind: selected}));
    const action = recordActions("調剤の指図", () => reopen());
    action.controls.append(field("種別", kind), field("優先度", priority), field("配達予定日", delivery), field("関連訪問", visit));
    if (imported) action.controls.append(field("取込・読み取り後の作業", done));
    const changes = guardForm(action.controls, "調剤の指図");
    done.dataset.noDraft = "true";
    bindEditorDraft(action.controls, ["dispensingOrder", patient, rx.prescription_id, rx.version, "create"]);
    offerVisit(action.controls, episodes, visit, changes, valid);
    function controlsForExisting() {
      if (!action.controls.querySelector(".existing-order")) {
        const existing = button("作成済みの指図を開く", () => reopen(kind.value));
        existing.classList.add("existing-order");
        action.controls.append(existing);
      }
    }
    action.controls.append(button("指図を作成", () => {
      if (action.controls.getAttribute("aria-busy") === "true") return;
      const body = {patient, prescription: rx.prescription_id, expected_version: rx.version, kind: kind.value,
        priority: priority.value, due_on: delivery.value || null, episode_id: Number(visit.value) || null,
        input_done: imported && done.value === "done"};
      const clear = changes.captureSubmitted();
      action.controls.setAttribute("aria-busy", "true");
      // An order with all default values is a real write, even with no edited fields.
      trackEditor(action.controls, true, "調剤の指図");
      return action.submit({op: "pharmacy/dispensing.create", body, failure: error => {
        if (error.code === "order_exists") {
          controlsForExisting();
        }
        return error.message;
      }, review: {title: "調剤の指図を確認", accept: "作成する",
        fields: [...rxIdentity(rx), ["種別", kinds[body.kind]], ["優先度", priorities[body.priority]],
          ["配達予定", body.due_on || "未定"], ["関連訪問", visit.selectedOptions[0].textContent],
          ["開始工程", body.input_done ? "入力済み。一包化から" : steps.input]]},
        onResult: async ({record}) => {
          clear();
          if (pendingLeave) await pendingLeave;
          if (valid() && action.box.isConnected) return leave(() => {
            reset();
            return showSaved(record, patient, rx.prescription_id, body.kind);
          });
        }}, {guard: valid}).finally(() => {
          action.controls.removeAttribute("aria-busy");
          if (action.controls.isConnected) changes.compare();
          else trackEditor(action.controls, false);
        });
    }, true));
    return el("div", null, "", workflow(workSelection(rx, rx.version)), jump("指図の入力欄へ", action.controls), rxReadView(rx), action.box);
  }

  function receiptLink(guidance, work) {
    if (guidance?.action !== "link_receipt" || guidance.optional !== true || guidance.patient_id !== work.patient ||
        guidance.prescription_id !== work.prescription || !Array.isArray(guidance.receipt_ids) ||
        !guidance.receipt_ids.some(id => Number.isSafeInteger(id) && id > 0) || readOnly) return [];
    const scope = careScopeGuard(), patient = work.patient, turn = selection;
    const open = button("処方箋の受取を関連付ける（任意）", () => {
      if (!open.isConnected || !current() || !scope() || turn !== selection || !scopeAllowsPatient(patient)) return;
      return setScreen("patients", {patient, tab: "edit", section: "receipts",
        workTarget: {...work, current: scope}});
    });
    return [open];
  }

  // Without a resident session, only an unfiltered, complete page can identify the candidates.
  async function registrationOrders(patient, prescription, version, local) {
    if (!local) {
      const {handoff} = await api("hc/pharmacy/prescriptions", {part: "dispensing-handoff", patient,
        id: prescription, version, actor: hc.actor});
      if (handoff === null) return {state: "denied"};
      if (handoff?.create_new !== false) throw new Error();
      return handoff;
    }
    const {items, more} = await readOrders({patient, prescription});
    if (more !== false) return {state: "incomplete"};
    if (!Array.isArray(items) || !items.every(row => row.patient_id === patient && row.prescription_id === prescription))
      return {state: "read_failed"};
    if (items.some(row => row.voided)) return {state: "voided"};
    const candidates = items.filter(row => row.status !== "cancelled");
    if (!candidates.length) return {state: items.length ? "cancelled" : "not_found"};
    if (candidates.some(row => !Number.isSafeInteger(row.current_version) || row.current_version < 1)) return {state: "read_failed"};
    if (candidates.some(row => row.current_version !== version)) return {state: "changed"};
    return candidates.length === 1 ? {state: "resolved", target: candidates[0]} : {state: "choose", candidates};
  }

  const denied = "職員のログインと閲覧範囲を確認してください";
  function changedEdition(present, {recheck, savedOrder} = {}) {
    const scope = careScopeGuard(), {resident} = hc;
    const live = () => current() && scope() && hc.resident === resident;
    const refresh = button("一覧を更新", async () => {
      if (!refresh.isConnected || !live()) return;
      reset();
      if (recheck) return recheck();
      const anchor = listFocus(), turn = selection, page = generation;
      anchor.focus();
      if (!savedOrder) return;
      await pageRead;
      // Return to the saved order only if it is still listed and the user hasn't moved on.
      if (live() && turn === selection && page === generation && !document.hidden && document.activeElement === anchor)
        entries.get(savedOrder)?.focus();
    }, Boolean(savedOrder));
    const saved = savedOrder ? "指図 " + savedOrder + " を保存しました。" : "";
    present(saved + "指図または処方の版が変わりました", refresh);
  }

  // A registration is already complete. Absence or ambiguity must never open the creation form.
  async function registeredOrder(patient, prescription, version, reselect = null) {
    const turn = ++selection, scope = careScopeGuard();
    const {resident} = hc, local = resident === false;
    const live = () => current() && turn === selection && scope() && hc.resident === resident && scopeAllowsPatient(patient);
    shown = null;
    choicePrescription = null;
    mark();
    const retry = button("指図を再読込", () => {
      if (live() && retry.isConnected) return registeredOrder(patient, prescription, version, reselect);
    });
    if (!live() || !Number.isSafeInteger(version) || version < 1)
      return panel("登録した処方の版を確認できません", button("一覧を更新", reset));
    panel("登録した処方の指図を照合中…");
    try {
      const handoff = await registrationOrders(patient, prescription, version, local);
      if (!live()) return;
      if (handoff.state === "denied") return panel(denied);
      if (handoff.state === "changed") return changedEdition(panel);
      const candidate = row => row?.patient_id === patient && row.prescription_id === prescription &&
        Number.isSafeInteger(row.order_id) && row.order_id > 0 && Number.isSafeInteger(row.version) && row.version > 0 &&
        ["open", "ready"].includes(row.status) && !row.voided && Object.hasOwn(kinds, row.kind);
      const {state, target: order, candidates, receipt_guidance: receipt} = handoff;
      const fromRegistration = {version, receipt, live, local};
      if (state === "resolved" && candidate(order))
        return show(order.order_id, patient, prescription, {...candidateTarget(order), fromRegistration});
      if (state === "choose" && Array.isArray(candidates) && candidates.length > 1 && candidates.every(candidate) &&
          new Set(candidates.map(row => row.order_id)).size === candidates.length) {
        // The resident projection omits names. Use only this patient's already requested list or ledger.
        if (!local && !ledgerPatient(patient)?.name) await pageRead;
        if (!live()) return;
        const name = listedPatient?.patient_id === patient ? listedPatient.patient_name : ledgerPatient(patient)?.name;
        return showChoices(candidates, reselect, {...fromRegistration, name});
      }
      const message = {not_found: "登録した処方の指図が見つかりません", cancelled: "指図は取消済みです",
        voided: "処方は取消済みです", incomplete: "指図の一覧をすべて取得できませんでした"}[state];
      panel(message || "登録した処方の指図を照合できませんでした", ...(local ? [] : [retry]),
        ...receiptLink(receipt, {patient, prescription, prescriptionVersion: version, registeredOrder: prescription}));
    } catch (error) {
      if (!live()) return;
      if (error?.code === "version_conflict") return changedEdition(panel);
      if (patientReadDenied(error)) return panel(denied);
      panel("登録した処方の指図を取得できませんでした", retry);
    }
  }

  function showChoices(candidates, reselect, fromRegistration = null) {
    const previous = candidates.findIndex(row => row.order_id === reselect && matchesSelection(target, row));
    if (candidates.some(row => row.voided && row.prescription_id === target.prescription)) {
      selectTarget(pharmacyWithoutPrescription(target));
    } else if (reselect && previous < 0) {
      selectTarget({...target, order: null, orderKind: null, orderVersion: null});
    }
    if (!candidates.length) return panel("この処方に有効な指図はありません", button("一覧を更新", reset));
    choicePrescription = candidates.length > 1 ? candidates[0].prescription_id : null;
    const choices = candidates.map(row => entry(row, false, fromRegistration));
    panel("調剤指図を選んでください", pharmacyFlow("dispensing", target, current),
      el("p", "種別と関連訪問を確認してください。", "hc-quiet"), ...choices);
    if (previous >= 0) choices[previous].focus();
  }

  async function begin(patient, prescription, {kind, initialPage, reselect} = {}) {
    const turn = ++selection, scope = careScopeGuard();
    shown = null;
    mark();
    if (!patient) {
      const picker = scheduledPatientPicker("患者", {changed: id => {if (id) begin(id);}});
      panel("処方から起こす", el("div", null, "dispensing-patient-picker", ...picker.fields, picker.note));
      picker.load();
      return;
    }
    if (!scopeAllowsPatient(patient)) return panel("表示範囲を確認してください");
    panel("処方を読み込んでいます…");
    try {
      const params = {patient};
      if (prescription) {
        let id = initialPage ? await initialPage : undefined;
        let expected = null;
        if (!current() || turn !== selection) return;
        if (!scope() || !scopeAllowsPatient(patient)) return panel("表示範囲を確認してください");
        // null means the lookup completed without a match. Older servers and failed list reads
        // have no result, and retries after order_exists must recheck the selected kind.
        if (id === undefined || (target && id !== null)) {
          const active = await api("hc/pharmacy/dispensing.board", {patient, prescription, active: "1"});
          if (!current() || turn !== selection) return;
          if (!scope() || !scopeAllowsPatient(patient)) return panel("表示範囲を確認してください");
          const candidates = active.items.filter(row => row.patient_id === patient && row.prescription_id === prescription &&
            row.status !== "cancelled" && (!kind || row.kind === kind));
          const single = candidates.length === 1 && candidates[0];
          const otherVisit = single && single.visit_id && (single.visit_status === "cancelled" || (target?.visit && !linked(single)));
          if (target && (reselect || candidates.length > 1 || otherVisit)) return showChoices(candidates, reselect);
          id = candidates[0]?.order_id;
          if (target && id != null) expected = candidateTarget(candidates[0]);
        }
        if (id != null) {
          if (!Number.isSafeInteger(id) || id < 1) throw new Error("order_mismatch");
          return show(id, patient, prescription, expected);
        }
        params.id = prescription;
      }
      if (readOnly || !canWriteNonclinical()) return panel("閲覧のみのため、新しい指図は作成できません。");
      const valid = () => current() && turn === selection && scope() && scopeAllowsPatient(patient) && canWriteNonclinical();
      const [rxs, episodes] = await Promise.all([api("hc/pharmacy/prescriptions", params), draftEpisodes(patient, valid)]);
      if (!current() || turn !== selection) return;
      if (!valid()) return panel("表示範囲を確認してください");
      prescriptionPicker(patient, prescription, rxs, episodes, valid);
    } catch {
      if (current() && turn === selection) panel("処方を取得できませんでした",
        button("再読込", () => begin(patient, prescription, {kind, reselect})));
    }
  }

  function prescriptionPicker(patient, prescription, first, episodes, valid) {
    const rows = new Map(), box = el("div"), select = choose([["", "処方を選択"]]);
    const picker = field("処方（患者ID " + patient + "）", select), notice = el("p", "", "hc-quiet", {role: "status"});
    const feedback = el("div"), more = el("button", "以前の処方を表示", "load-more", {type: "button"});
    let selected = "", offset = 0;
    function pick(value) {
      const rx = rows.get(Number(value));
      selected = select.value = rx ? value : "";
      if (!rx && target !== beforePick) selectTarget(beforePick);
      box.replaceChildren(...(rx ? [draft(patient, rx, episodes, () => valid() && selected === value)] : []));
      if (emptyFlow) emptyFlow.hidden = Boolean(rx);
    }
    select.onchange = () => {
      const next = select.value;
      select.value = selected;
      if (valid() && next !== selected) return leave(() => pick(next));
    };
    function append(page) {
      if (!Array.isArray(page?.items) || (page.more && !page.items.length) || page.items.some(rx =>
        rx.patient_id !== patient || !Number.isSafeInteger(rx.prescription_id) || rx.prescription_id < 1 ||
        (prescription && rx.prescription_id !== prescription) || !Array.isArray(rx.lines))) {
        throw new Error("患者と処方を照合できませんでした。");
      }
      if (page.history_revision !== first.history_revision) {
        more.remove();
        notice.textContent = "";
        feedback.replaceChildren(readProblem("処方歴が変わりました。先頭から表示を更新してください。", null, () => leave(() => begin(patient))));
        return feedback.querySelector("button");
      }
      const count = rows.size;
      for (const rx of page.items) {
        if (rows.has(rx.prescription_id) || rx.voided_at != null || !rxCanReusePrescription(rx)) continue;
        rows.set(rx.prescription_id, rx);
        const label = [rx.issued_on, kinds[rx.prescription_kind], "処方ID " + rx.prescription_id, rx.institution, rx.department];
        select.append(el("option", label.filter(Boolean).join(" ・ "), "", {value: String(rx.prescription_id)}));
      }
      // The server's offset includes all prescriptions, even those excluded from the picker.
      offset += page.items.length;
      picker.hidden = !rows.size;
      if (!page.more) more.remove();
      const summary = rows.size ? `起票できる処方は${rows.size}件です。` : "読み込んだ処方に起票できるものはありません。";
      notice.textContent = page.more ? summary + "以前の処方は未取得です。" :
        rows.size ? summary : "起票できる処方がありません。";
      return rows.size > count ? select : page.more ? more : notice;
    }
    const choosePatient = byPatient ? button("絞り込み解除", clear) :
      button("患者を選び直す", () => leave(() => begin()));
    append(first);
    if (prescription && first.items.some(rx => rx.voided_at != null)) {
      if (target?.prescription === prescription) selectTarget(pharmacyWithoutPrescription(target));
      notice.textContent = "処方が取り消されました。";
    } else if (prescription && first.items.some(rx => rx.unreadable_targets)) {
      notice.className = "hc-caution";
      notice.textContent = "処方ID " + prescription + " は起票できません。" + RX_MISSING_TARGET_NOTICE;
    }
    const beforePick = target;
    const emptyFlow = beforePick && pharmacyFlow("dispensing", beforePick, current);
    panel("処方から起こす", choosePatient, ...(emptyFlow ? [emptyFlow] : []), picker, notice, feedback, ...(first.more ? [more] : []), box);
    pick(prescription ? String(prescription) : "");
    if (first.more) listContinuation({more, feedback, valid}, () => api("hc/pharmacy/prescriptions", {patient, offset}),
      append, "以前の処方を読み込めませんでした。もう一度お試しください。");
  }

  function eventText(event) {
    const item = event.removal;
    return [fmt(event.at), steps[event.step], actions[event.action], staffLabel(event.actor_staff_id), event.reason,
      event.same_person && "同一者監査・再確認 " + event.recheck_at,
      item && [item.drug, item.quantity + item.unit, disposition[item.disposition], item.related].filter(Boolean).join(" ・ "),
      ...Object.entries(event.checks).map(([key, result]) => [checks[key], result.result === "done" ? "済" : "該当しない",
        result.reason, staffLabel(result.staff_id)].filter(Boolean).join(" "))].filter(Boolean).join(" ／ ");
  }

  function auditFields(data, controls) {
    const rows = [], same = data.record.workers.includes(Number(hc.actor));
    const blocked = same && !data.allow_exception;
    const issues = formProblems(controls);
    controls.append(issues.summary);
    if (blocked) controls.append(el("p", HC_ERRORS.same_person_audit, "hc-caution"));
    const staff = hc.staff.filter(person => person.active).map(person => [person.staff_id, staffLabel(person.staff_id)]);
    for (const [key, label] of Object.entries(checks)) {
      const result = choose([["", "未確認"], ["done", "済"], ["not_applicable", "該当しない"]]);
      const person = choose([["", "実施者を選択"], ...staff]), reason = input();
      const why = field("該当しない理由", reason);
      result.onchange = () => {
        why.hidden = result.value !== "not_applicable";
        if (why.hidden) issues.unmark(reason);
      };
      result.onchange();
      controls.append(el("fieldset", null, "cards", {disabled: blocked}, el("legend", label),
        field("確認結果", result), field("実施者", person), why));
      rows.push({key, result, person, reason});
    }
    if (blocked) return null;
    const reason = input(), recheck = input("datetime-local");
    if (same) {
      controls.append(el("p", "入力または一包化と同じ人が監査しています。", "hc-caution"),
        field("例外の理由（必須）", reason), field("再確認の時刻（必須）", recheck));
    }
    return () => {
      const values = {}, fields = [], problems = [];
      for (const {key, result, person, reason} of rows) {
        const why = result.value === "not_applicable" ? reason.value.trim() : "";
        const prefix = checks[key] + "　";
        if (!result.value) problems.push({input: result, prefix, text: "確認結果を選んでください。"});
        if (!person.value) problems.push({input: person, prefix, text: "実施者を選んでください。"});
        if (result.value === "not_applicable" && !why) problems.push({input: reason, prefix, text: "該当しない理由を入力してください。"});
        values[key] = {staff_id: Number(person.value), result: result.value, reason: why};
        fields.push([checks[key], [why ? "該当しない" : "済", why, staffLabel(Number(person.value))].filter(Boolean).join(" ・ ")]);
      }
      const body = {checks: values};
      if (same) {
        if (!reason.value.trim()) problems.push({input: reason, text: "例外の理由を入力してください。"});
        if (!recheck.value) problems.push({input: recheck, text: "再確認の時刻を入力してください。"});
        Object.assign(body, {same_person: true, reason: reason.value, recheck_at: recheck.value});
        fields.push(["同一者監査", reason.value + " 再確認 " + recheck.value]);
      }
      return issues.show(problems) ? null : {body, fields};
    };
  }

  function render(data, {audit = null, present = panel, review = null, registration = null} = {}) {
    const row = data.record, id = row.order_id;
    const ix = rxWorkInstructionNotice(row.instruction_summary ? row : {...data, ...row}, "dispensing_board");
    const missingTarget = ix.missingTarget || Boolean(data.prescription.unreadable_targets);
    // Unlike a pending pharmacist check, an unknown target also blocks input and output.
    const canProceed = !row.stale && !missingTarget;
    const canRestart = row.changed && !row.voided && !missingTarget;
    const sameScope = careRangeGuard();
    const writable = () => current() && sameScope() && (!byVisit || target.visit) &&
      scopeAllowsPatient(row.patient_id) && canWriteNonclinical();
    const needsPharmacist = row.step === "audit" || (row.changed && ["stapling", "set"].includes(row.step));
    let schedule;
    const reopen = () => leave(() => show(id, row.patient_id, row.prescription_id));
    function clearMovedOrder({record}) {
      // The receipt can outlive this detail and the next list read can fail.
      if (!byVisit || target.order !== id || record?.order_id !== id || linked(record)) return;
      if (!stopCancelledVisit([record])) selectTarget(visitFilter);
    }
    const refresh = async ({record}) => {
      const turn = selection, page = generation;
      // A receipt must not move the selection or change a filter under an open leave prompt.
      if (pendingLeave) await pendingLeave;
      if (!current() || !sameScope()) return;
      clearMovedOrder({record});
      if (page === generation) load();
      if (turn === selection) {
        if (byVisit && record?.order_id === id && !linked(record)) return leave(close, true);
        // Starting work or saving a schedule returns this order with a new version, but saves no audit checks.
        if (audit && hasEditors(audit.editor) && !hasEditors(schedule) && writable() && canConfirmClinical() && rxProfession() &&
            record?.order_id === id && record.patient_id === row.patient_id && record.prescription_id === row.prescription_id &&
            record.step === "audit" && record.status === "open" && !record.stale && record.version === row.version + 1 &&
            record.current_digest === row.current_digest) return render({...data, record}, {audit});
        return leave(() => showSaved(record, row.patient_id, row.prescription_id, row.kind, id));
      }
    };
    // A submitted schedule can commit after this detail has been closed or replaced.
    const action = recordActions("工程を記録", reopen, async () => {
      if (!current() || !sameScope()) return true;
      if (action.box.isConnected) return false;
      await load();
      return true;
    }), controls = action.controls;
    const common = {id, expected_version: row.version, expected_digest: row.current_digest};
    const identity = [["患者", subject(row)], ["処方", row.issued_on + " 交付 ・ 処方 " + row.prescription_id],
      ["指図", id + " ・ " + kinds[row.kind] + " ・ " + state(row)]];
    const resumeSchedule = el("button", "予定の変更に戻る", "text-button",
      {type: "button", onclick: () => focusChangedEditor(editingControls(schedule))});
    function scheduleSaved() {
      if (!hasEditors(schedule)) return true;
      action.message.replaceChildren(el("span", "関連訪問と配達予定の変更を先に保存するか、元に戻してください。"), resumeSchedule);
      resumeSchedule.focus();
      return false;
    }
    function save(label, body, fields = [], review = {}) {
      if (!scheduleSaved()) return;
      const cancel = body.action === "cancel";
      const clear = audit && body.action !== "start" ? audit.changes.captureSubmitted() : null;
      const clinical = !cancel && (needsPharmacist || ["remand", "removal"].includes(body.action));
      const guard = () => writable() && (!clinical || (canConfirmClinical() && rxProfession()));
      if (audit && body.action !== "done" && hasEditors(audit.editor)) {
        review = {...review, description: body.action === "start" ?
          "監査の開始を記録します。入力中の確認結果と実施者は画面に残ります。「完了」で記録してください。" :
          "入力中の監査結果は記録されません。戻ると入力を続けられます。"};
      }
      return action.submit({op: cancel ? "pharmacy/dispensing.cancel" : "pharmacy/dispensing.step",
        body: choice => ({...common, step: row.step, ...body, ...(review.reason ? {reason: choice} : review.collect ? choice : {})}),
        review: {title: label, accept: label, fields: [...identity, ...fields], ...review},
        onResult: result => {clear?.(); return refresh(result);}}, {guard, onDetached: clearMovedOrder});
    }
    const required = {reason: {label: "理由（必須）", limit: 500}};
    if (row.status !== "cancelled" && !readOnly) {
      // The jump to the controls can scroll the patient and current step out of view.
      controls.append(el("div", null, "dispensing-action-subject", el("strong", subject(row)),
        el("span", [state(row), "処方ID " + row.prescription_id, "指図 " + id].join(" ・ "))));
      // Only some steps need a signed-in pharmacist. Scheduling and ordinary work stay available.
      const pharmacist = canConfirmClinical() && rxProfession();
      if (!pharmacist && (needsPharmacist || row.step === "set")) {
        const operations = canRestart ? "訂正後の再開と差し戻し" :
          row.step === "set" ? "抜薬の確認と差し戻し" : missingTarget ? "差し戻し" : "監査と差し戻し";
        controls.append(el("p", operations + (canConfirmClinical() ? "は薬剤師が行います。" :
          "は、薬剤師が常駐モードでログインして行います。"), "hc-caution"));
      }
      if (!row.voided) {
        schedule = pharmacyEvidence("関連訪問と配達予定を変更", readSchedule);
        controls.append(schedule);
      }
      async function readSchedule() {
        const episodes = [];
        for (;;) {
          const page = await api("hc/pharmacy/episodes", {patient: row.patient_id, offset: episodes.length});
          if (!writable() || !controls.isConnected) return null;
          episodes.push(...page.items);
          if (!page.more || !page.items.length) break;
        }
        const visit = visitPicker(episodes, row.episode_id || ""), delivery = input("date");
        delivery.value = row.due_on || "";
        const editor = el("div", null, "hc-inline", field("関連訪問", visit), field("配達予定日", delivery));
        const draft = guardForm(editor, "関連訪問と配達予定", changed => {
          if (!changed && action.message.contains(resumeSchedule)) action.message.replaceChildren();
        });
        bindEditorDraft(editor, ["dispensingSchedule", row.patient_id, row.prescription_id, id, row.version, row.current_digest]);
        if (!row.visit_id) offerVisit(editor, episodes, visit, draft, writable);
        const saveSchedule = button("予定を保存", () => {
          if (pendingSchedules.has(id)) return;
          if (!visit.selectedOptions.length || !delivery.validity.valid) {
            action.message.textContent = "関連訪問と配達予定日を確認してください。";
            return;
          }
          const clearDraft = draft.captureSubmitted();
          editor.setAttribute("aria-busy", "true");
          const saving = action.submit({op: "pharmacy/dispensing.schedule",
            body: {...common, episode_id: Number(visit.value) || null, due_on: delivery.value || null},
            review: {title: "関連訪問と配達予定を変更", accept: "予定を保存",
              fields: [...identity, ["関連訪問", visit.selectedOptions[0].textContent], ["配達予定日", delivery.value || "未定"]]},
            onResult: result => {
              // A successful save reopens this same order. Do not wait for our own refresh.
              pendingSchedules.delete(id);
              clearDraft();
              return refresh(result);
            }}, {guard: writable, onDetached: clearMovedOrder}).finally(() => {
              if (pendingSchedules.get(id) === saving) pendingSchedules.delete(id);
              editor.removeAttribute("aria-busy");
            });
          pendingSchedules.set(id, saving);
          return saving;
        });
        editor.append(saveSchedule);
        return editor;
      }
      if (canRestart && (!needsPharmacist || pharmacist)) {
        controls.append(button("新しい内容で続ける", () => save("新しい内容で続ける", {action: "restart"},
          data.prescription.lines.map((line, i) => ["訂正後", rxLineLabel(line, i, data.prescription)]),
          {description: "これまでの履歴を残し、入力からやり直します。監査も再度必要です。"})));
      }
      if (row.status === "open" && canProceed && (!ix.blocked || row.step === "input") && (row.step !== "audit" || pharmacist)) {
        if (!row.started) controls.append(button("始める", () => save("始める", {action: "start"})));
        if (row.step === "audit") {
          if (!audit) {
            const editor = el("div", null, "cards");
            audit = {editor, collect: auditFields(data, editor), changes: guardForm(editor, "監査の確認結果と実施者")};
          }
          controls.append(audit.editor);
        }
        const collect = audit ? audit.collect : () => ({body: {}, fields: []});
        if (collect) controls.append(button("完了", () => {
          const result = collect();
          if (!result) return;
          return save(steps[row.step] + "を完了", {action: "done", ...result.body}, result.fields);
        }, true));
        if (row.step === "packaging") controls.append(button("一包化なし・対象外", () =>
          save("対象外として記録", {action: "not_applicable"}, [], required)));
      }
      if (!row.voided && pharmacist) {
        const targets = Object.entries(steps).slice(0, Math.min(3, Object.keys(steps).indexOf(row.step) + 1));
        const target = choose(targets, targets.at(-1)[0]);
        const remand = button("差し戻す", () =>
          save("差し戻す", {action: "remand", step: target.value}, [["戻す工程", steps[target.value]]], required));
        controls.append(el("div", null, "dispensing-remand", field("差し戻し先", target), remand));
      }
      if (row.step === "set" && pharmacist) {
        const drug = input(), quantity = input("number"), unit = input(), related = input();
        const next = choose([["", "選択してください"], ...Object.entries(disposition)]);
        quantity.min = "0.000001"; quantity.step = "any";
        const reason = input();
        for (const control of [drug, quantity, unit, next, reason]) control.required = true;
        controls.append(button("取り外しを記録", async () => {
          const [residual, proposal] = await Promise.all(removalChoices(row.patient_id));
          if (!current() || !controls.isConnected) return;
          return save("薬剤師が抜薬を確認して再監査に戻す", {action: "removal"}, [], {
          controls: [field("対象薬剤", drug), field("数量", quantity), field("単位", unit), field("理由", reason),
            residual, proposal, field("関連する記録のメモ", related), field("取り外し後", next)],
          collect: () => ({reason: reason.value, removal: {drug: drug.value, quantity: Number(quantity.value),
            unit: unit.value, disposition: next.value, related: related.value,
            item_key: Number(residual.querySelector("select").value) || null,
            inquiry_id: Number(proposal.querySelector("select").value) || null}})});
        }));
      }
      if (canProceed) for (const [sheet, title] of [["work", "作業確認表"], ["set", "セット確認表"]]) {
        const print = button(title, () => scheduleSaved() && action.submit({op: "pharmacy/dispensing.issue", body: {...common, sheet},
          review: {title, fields: [...identity, ["関連訪問", row.visit_id ? "訪問ID " + row.visit_id : "なし"],
            ["配達予定日", row.due_on || "未定"]], description: "印刷を取り消しても出力記録は残ります。", accept: "記録して印刷画面へ"},
          onResult: ({record, prescription}) => {
            const lines = prescription.lines.map((line, i) => el("li", "□ " + rxLineLabel(line, i, prescription)));
            const history = record.events.map(event => el("li", eventText(event)));
            showPrintPreview(title, print, el("h1", title), el("p", caption(record)),
              el("p", sheet === "work" ? "□ 入力　□ ピッキング　□ 一包化　□ 監査" : "□ ホチキス止め　□ セット　□ 配達予定の確認"),
              el("ol", null, "", lines), el("h2", "工程の記録"), el("ol", null, "", history));
          }}, {guard: writable}));
        controls.append(print);
      }
    }
    if (readOnly) controls.append(el("p", "閲覧のみです。指図の内容と工程の記録を確認できます。", "hc-quiet"));
    else if (row.status !== "cancelled") controls.append(button("調剤しない（指図を取り消す）", () => save("指図を取り消す", {action: "cancel"}, [], required)));
    const progress = el("ol", null, "dispensing-steps", {"aria-label": "調剤の工程"});
    if (row.status === "open" && canProceed) {
      for (const [key, name] of Object.entries(steps)) {
        const item = el("li", name.split("（")[0]);
        if (key === row.step) item.setAttribute("aria-current", "step");
        progress.append(item);
      }
    }
    const go = !readOnly && row.status !== "cancelled" ? [jump("指図の操作へ", controls)] : [];
    if (choicePrescription === row.prescription_id) {
      go.push(button("同じ処方の指図を選び直す", () =>
        leave(() => registration ? registeredOrder(row.patient_id, row.prescription_id, registration.version, id) :
          begin(row.patient_id, row.prescription_id, {reselect: id}))));
    }
    const work = workSelection(row, row.current_version ?? data.prescription.version);
    let ixSection = null;
    if (missingTarget || ix.items.length) {
      const rx = data.prescription;
      const matched = !rx.voided_at && work.patient === rx.patient_id && work.prescription === rx.prescription_id &&
        row.current_version === rx.version && (ix.summary?.prescription_id == null || ix.summary.prescription_id === work.prescription) &&
        (ix.summary?.prescription_version == null || ix.summary.prescription_version === rx.version);
      const edition = Number.isSafeInteger(row.current_version) && row.current_version > 0 ?
        "（処方ID " + row.prescription_id + " 第" + row.current_version + "版）" : "";
      ixSection = el("section", null, "rx-instruction-changes", {"aria-label": "追加指示の変更と確認待ち"},
        el("h3", "追加指示の確認" + edition),
        missingTarget ? el("p", RX_MISSING_TARGET_NOTICE, "hc-caution", {role: "status"}) : [
          row.changed && row.content_version ? el("p", "作業時の第" + row.content_version + "版と比較", "hc-quiet") : null,
          rxWorkInstructionList(ix, matched ? work : null, rx),
          ix.blocked ? el("p", `薬剤師確認が完了するまで、一包化（ピッキング含む）以降は進められません。「${pharmacyPrescriptionLabel()}」で確認してください。`,
            "hc-caution", {role: "status"}) : null]);
    }
    const evidence = review && rxOrderReview(row, data.prescription, review.diff, work, review.current, review.links, review.verified);
    present([subject(row), el("span", state(row), "dispensing-state" + (row.voided || row.changed ? " state-note" : ""))],
      workflow(work), ...receiptLink(registration?.receipt, work),
      el("div", null, "dispensing-progress", progress, ...go), ...(ixSection ? [ixSection] : []),
      ...(evidence ? [evidence] : []),
      kv([["優先度", flag(row) || priorities[row.priority]], ["配達予定", due(row) || "未定"],
        ["担当", row.assignee && staffLabel(row.assignee)], ["種別", kinds[row.kind]], ["交付日", dayLabel(row.issued_on)],
        ["関連訪問", row.visit_id && "訪問ID " + row.visit_id], ["指図", row.order_id]]),
      el("details", null, "", {open: Boolean(row.changed)}, el("summary", "処方の内容"),
        rxReadView(data.prescription, {targetWarningShown: missingTarget})), action.box,
      el("h3", "工程の記録"), el("ol", null, "", row.events.map(event => el("li", eventText(event), "", ...removalTargets(row.patient_id, event.removal)))));
  }
  function showSaved(record, patient, prescription, kind, id = record?.order_id) {
    if (!Number.isSafeInteger(id) || id < 1 || record?.order_id !== id || record.patient_id !== patient ||
        record.prescription_id !== prescription || record.kind !== kind || !Number.isSafeInteger(record.version)) {
      return panel("保存した指図を照合できませんでした", button("一覧を更新", reset));
    }
    // The write succeeded even if the detail cannot be fetched. Carry the receipt across read-only retries.
    if (target) selectTarget(workSelection(record));
    return show(id, patient, prescription, {...candidateTarget(record), savedVersion: record.version});
  }
  function matchesSelection(expected, row) {
    if ((row.status === "cancelled") !== Boolean(expected.cancelled)) return false;
    if (expected.orderKind && expected.orderKind !== row.kind) return false;
    if (!row.visit_id) return !expected.visit || expected.sourceOnly;
    return (row.visit_status === "cancelled") === Boolean(expected.visitCancelled) && pharmacyMatchesVisit(expected, row);
  }
  async function show(id, patient, prescription, expected = null) {
    const turn = ++selection, scope = careScopeGuard(), {resident} = hc;
    const sameScope = () => scope() && resident === hc.resident;
    const registration = expected?.fromRegistration;
    const changed = () => {
      if (target?.order === id) selectTarget(visitFilter || {...target, order: null, orderKind: null, orderVersion: null});
      return changedEdition(present, {
        savedOrder: expected?.savedVersion != null ? id : null,
        recheck: registration && (() => registeredOrder(patient, prescription, registration.version, id)),
      });
    };
    let heading, focusedStep;
    const result = el("span", "", "sr-only", {role: "status"});
    // Keep the loading heading and back button mounted, including while the tab is hidden.
    function present(title, ...nodes) {
      if (!heading) {
        heading = drawPanel(title, result, ...nodes);
        return heading.focus();
      }
      heading.replaceChildren(...[title].flat());
      detail.append(...nodes);
      result.textContent = typeof title === "string" ? title : "指図を読み込みました。";
      if (focusedStep) {
        const selector = `[data-pharmacy-step="${focusedStep}"]`;
        return (detail.querySelector(selector) || menu.querySelector(selector) || heading).focus({preventScroll: document.hidden});
      }
      if (!document.hidden && document.activeElement === document.body && list.getClientRects?.().length === 0) {
        heading.focus({preventScroll: true});
      }
    }
    shown = id;
    mark();
    if ((patient && !scopeAllowsPatient(patient)) || (registration && registration.local !== (resident === false)))
      return present("表示範囲を確認してください");
    let handoffRead = false;
    try {
      const pending = pendingSchedules.get(id);
      if (pending) {
        present("予定の保存結果を確認しています…");
        await pending;
        if (!current() || turn !== selection) return;
        if (!sameScope() || (patient && !scopeAllowsPatient(patient))) return present("表示範囲を確認してください");
      }
      present("指図を読み込んでいます…");
      const pharmacist = () => hc.resident && rxProfession() && scopeRequest === settledScopeRequest;
      const requested = pharmacist();
      const rawEdition = registration?.version ?? expected?.prescriptionVersion;
      const edition = Number.isSafeInteger(rawEdition) && rawEdition > 0 ? rawEdition : null;
      const expectedOrderVersion = Number.isSafeInteger(expected?.orderVersion) && expected.orderVersion > 0 ? expected.orderVersion : null;
      handoffRead = Boolean(registration || requested && expectedOrderVersion && edition && patient && prescription);
      const params = handoffRead ? {id, patient, prescription, ...(!registration?.local && {actor: hc.actor}), part: "handoff",
        version: expectedOrderVersion, prescription_version: edition} :
        requested ? {id, patient, prescription, actor: hc.actor, part: "pharmacist-diff"} : {id};
      const {handoff, record: reply, ...rest} = await api("hc/pharmacy/dispensing.order", params);
      const {pharmacist_diff, ...record} = reply;
      const data = {...rest, record};
      if (!current() || turn !== selection) return;
      if (!sameScope()) return present("表示範囲を確認してください");
      // A filtered board swaps its top menu for the same actions within the order.
      if (menu?.contains(document.activeElement)) focusedStep = document.activeElement.dataset.pharmacyStep;
      if (patient && (data.record.order_id !== id || data.record.patient_id !== patient ||
          data.record.prescription_id !== prescription || data.prescription.patient_id !== patient ||
          data.prescription.prescription_id !== prescription)) {
        if (registration) return present("登録した処方の指図を照合できませんでした");
        throw new Error("order_mismatch");
      }
      if (!scopeAllowsPatient(data.record.patient_id)) return present("表示範囲を確認してください");
      if (byVisit && !linked(data.record)) {
        if (stopCancelledVisit([data.record])) return;
        if (target.order === id) selectTarget(visitFilter);
        return present("この訪問の指図か確認できませんでした", button("一覧を更新", reset));
      }
      const matches = !expected || matchesSelection(expected, record);
      if (!matches || (expected?.savedVersion != null && expected.savedVersion !== record.version)) {
        // A plain detail read can return the newer order instead of a version_conflict.
        if (matches && Number.isSafeInteger(record.version) && record.version > expected.savedVersion &&
            Number.isSafeInteger(edition) && record.current_version === edition && data.prescription.version === edition &&
            !record.voided && !data.prescription.voided_at) return changed();
        if (target?.order === id) {
          const cancelled = data.record.visit_status === "cancelled" && data.record.visit_created_at != null &&
            pharmacyMatchesVisit(target, data.record);
          const next = cancelled ? workSelection(data.record) : visitFilter || {...target, order: null, orderKind: null, orderVersion: null};
          selectTarget(data.record.voided ? pharmacyWithoutPrescription(next) : next);
        }
        const notice = expected.savedVersion != null ? "保存した指図を照合できませんでした" : "指図の状態または関連訪問が変わりました";
        return present(notice, button("一覧を更新", reset));
      }
      const live = () => current() && turn === selection && sameScope() && pharmacist() && scopeAllowsPatient(record.patient_id);
      // A resumed order keeps its edition across the day board, even when the original back link is gone.
      const verifyEdition = handoffRead || expected?.order === id;
      if (verifyEdition && ((expectedOrderVersion != null && record.version !== expectedOrderVersion) ||
          (edition != null && (record.current_version !== edition || data.prescription.version !== edition)) ||
          (registration && (record.voided || data.prescription.voided_at))))
        return changed();
      const summary = handoff?.order;
      const bound = handoffRead && handoff?.has_order === true && summary &&
        ["order_id", "patient_id", "prescription_id", "status", "step", "voided"].every(k => summary?.[k] === record[k]);
      if (registration && !bound && !(registration.local && handoff === null))
        return present(handoff === null ? denied : "指図を照合できませんでした");
      const diff = handoffRead ? bound && handoff.role === "pharmacist" && handoff.diff : pharmacist_diff;
      render(data, {present, registration, review: requested && diff && {diff, current: live,
        links: bound && handoff.links, verified: bound && handoff.reference_state === "verified"}});
    } catch (error) {
      if (!current() || turn !== selection) return;
      if (!sameScope()) return present("表示範囲を確認してください");
      if (error?.code === "version_conflict") return changed();
      if ((registration || handoffRead) && patientReadDenied(error)) return present(denied);
      if (registration && error?.code === "not_found") return present("登録した処方の指図が見つかりません");
      const notice = expected?.savedVersion != null ? "指図 " + id + " を保存しました。詳細を取得できませんでした。" :
        "指図を取得できませんでした";
      present(notice, button("再読込", () => show(id, patient, prescription, expected)));
    }
  }
  const create = readOnly ? null : button("処方から起こす", () => leave(() => {
    origin = create;
    return begin(target?.patient);
  }));
  if (byPatient && create) {
    create.dataset.shortLabel = "指図作成";
    create.title = create.textContent;
    create.setAttribute("aria-label", create.title + "（" + create.dataset.shortLabel + "）");
  }
  const tools = byVisit ? [el("strong", "訪問ID " + options.visit + " の指図"), releaseVisit] :
    [filters, create];
  const releasePatient = byPatient ? button("絞り込み解除", clear) : null;
  releasePatient?.classList.add("dispensing-release");
  if (byVisit && !readOnly && options.workTarget) {
    tools.push(button("処方を選んで指図を作成", () => setScreen("pharmacy.dispensing", {
      patient: visitFilter.patient, workTarget: visitFilter, create: true,
    })));
  }
  const refreshList = button("一覧を更新", () => leave(reset));
  refreshList.setAttribute("aria-label", "調剤指図の一覧を更新");
  refreshList.title = "調剤指図の一覧を更新";
  const toolbar = el("div", null, byVisit ? "hc-inline dispensing-visit-tools" : "hc-inline dispensing-toolbar", ...tools, refreshList);
  shell.heading("調剤ボード", "", [], pageTools ? [toolbar] : []);
  if (byPatient) $("patient-name").replaceChildren("調剤", el("span", "ボード", "dispensing-title-tail"));
  hcMain(el("div", null, "dispensing-board", menu, releasePatient, pageTools ? null : toolbar, status, el("div", null, "dispensing-layout", list, detail)));
  const focus = !byVisit && options.patient && options.prescription ? options : null;
  const resume = focus && target?.prescription === focus.prescription && target.order;
  const registered = focus && target?.registeredOrder === focus.prescription && target.prescription === focus.prescription;
  let pageRead = load(resume || registered ? null : focus);
  if (registered) registeredOrder(focus.patient, focus.prescription, target.prescriptionVersion);
  else if (resume) {
    choicePrescription = focus.prescription;
    show(resume, focus.patient, focus.prescription, target);
  } else if (focus) begin(focus.patient, focus.prescription, {initialPage: pageRead});
  else if (byPatient && options.create && !readOnly) begin(target.patient);
}
hcScreens.register("pharmacy.dispensing", {
  label: "調剤ボード", order: 67.5, navGroup: "medicine", show: showDispensingBoard,
  available: () => hc.enabled && Boolean(hc.meta?.modules?.some(module => module.name === "pharmacy"))
});

function removalChoices(patient) {
  const choice = async (key, label, route, describe) => {
    const choices = await rxPagedChoices(patient, "hc/pharmacy/" + route, (options, row) => {
      if (!row.removed && row.status !== "withdrawn") options[row[key]] = describe(row) + " ・ 番号 " + row[key];
    }, label + "を読み込む", true);
    return rxPaperField([key, label, "select", choices], "");
  };
  return [choice("item_key", "関連する残薬", "residuals",
    row => [row.visit_date, row.drug_name, row.quantity == null ? "未計数" : row.quantity + row.unit].filter(Boolean).join(" ・ ")),
    choice("inquiry_id", "関連する提案・照会", "inquiries",
      row => [row.visit_date, INQUIRY_KIND[row.kind], row.target_drug, row.content].filter(Boolean).join(" ・ "))];
}

function removalTargets(patient, item) {
  const targets = [];
  for (const [key, route, label] of [["item_key", "residuals", "残薬"], ["inquiry_id", "inquiries", "提案・照会"]]) {
    const id = item?.[key];
    if (!id) continue;
    targets.push(rxPaperAction(label + "を開く（番号 " + id + "）", async () => {
      const {items} = await api("hc/pharmacy/" + route, {patient, id});
      if (!items.length) return el("p", "関連する記録が見つかりません。");
      const row = items[0];
      if (row.patient_id !== patient || row[key] !== id) throw new Error();
      if (key === "item_key") return residualDescription(row);
      return el("div", null, "", el("strong", INQUIRY_KIND[row.kind] + " ・ " + inquiryState(row)),
        el("p", [row.visit_date, row.target_drug, row.content, row.rationale, row.answer].filter(Boolean).join(" ・ ")));
    }));
  }
  return targets;
}

function removalHistory(row) {
  return (row.removals || []).map(link => rxPaperAction("この薬を取り外した記録（指図 " + link.order_id +
    " ・ 第" + link.order_version + "版）", async () => {
    const {record} = await api("hc/pharmacy/dispensing.order", {id: link.order_id});
    const event = record.events.find(e => e.order_version === link.order_version && e.action === "removal");
    const item = event?.removal;
    const key = row.item_key ? "item_key" : "inquiry_id";
    if (record.patient_id !== row.patient_id || record.order_id !== link.order_id || item?.[key] !== row[key]) throw new Error();
    return el("div", null, "", el("p", [fmt(event.at), staffLabel(event.actor_staff_id), "処方 " + record.prescription_id,
      item.drug, item.quantity + item.unit, event.reason, {store: "保管", return: "返納", consult: "廃棄の相談"}[item.disposition],
      item.related, record.status === "cancelled" && "指図は取消済み"].filter(Boolean).join(" ・ ")));
  }));
}
