"use strict";

// The split number belongs to a dispensing, the refill limit to the whole paper.
function rxFillLabel(paper) {
  if (!paper) return "";
  const labels = [];
  const positive = n => Number.isSafeInteger(n) && n > 0;
  const known = part => positive(part.current) && positive(part.total) && part.current <= part.total &&
    ["日分", "回分"].includes(part.unit);
  const splitName = split => `分割 全${split.total}回の${split.current}回目`;
  const sameSplit = paper.split && paper.original?.split?.current === paper.split.current &&
    paper.original?.split?.total === paper.split.total;
  if (sameSplit) labels.push(splitName(paper.split));
  const instructions = sheet => {
    const fields = [];
    if (sheet.kind === "split") {
      if (!sheet.split) fields.push("分割の記載あり・今回量は原本で確認");
      else {
        if (!sameSplit) fields.push(splitName(sheet.split));
        const parts = sheet.portions || [];
        const detail = parts.map(part => {
          const target = positive(part.rp_no) ? `剤${part.rp_no} ` : parts.length > 1 ? "剤番号未確認 " : "";
          return target + (known(part) ? `今回${part.current}${part.unit}／全${part.total}${part.unit}` : "今回量は原本で確認");
        });
        fields.push(detail.join("、") || "今回量は原本で確認");
      }
    }
    if (sheet.refill_count) fields.push(`リフィル 総使用${sheet.refill_count}回・何回目かは原本で確認`);
    return fields.join("・");
  };
  const ordinary = "分割・リフィルの記載なし";
  if (paper.original) labels.push("原本 " + (instructions(paper.original) || ordinary));
  const current = instructions(paper);
  const source = paper.basis === "corrected" ? "訂正後の指示 " : paper.split ? "原本 " : "";
  if (current || paper.original) labels.push(source + (current || ordinary));
  if (paper.registered) {
    // Rows may move, disappear or be added. Never pair a registered row with a paper Rp by array index.
    const values = paper.registered.map(line => positive(line.days) && line.times == null ? line.days + "日分" :
      positive(line.times) && line.days == null ? line.times + "回分" : "未確認");
    const parts = paper.portions || [];
    const single = paper.split && parts.length === 1 && known(parts[0]) && values.length === 1;
    if (!single || values[0] !== parts[0].current + parts[0].unit) {
      const detail = values.length > 1 ? values.map((value, i) => `${i + 1}行目 ${value}`).join("、") : values[0];
      labels.push("登録 " + (detail || "未確認"));
    }
  }
  return labels.join("　");
}

// The input date can still be blank on a medication book. Label each candidate's own
// dates and never infer an issue date from a dispensing date or a matching medicine.
function rxMatchSummary(match, issued) {
  const reasons = {
    same_source: "交付日と処方元が同じ",
    same_institution: "交付日と医療機関が同じ（診療科は未確認）",
    legacy_projection_only: "旧方式の照合値が一致" + (isDayValue(issued) && issued !== match.issued_on
      ? `（今回の交付日 ${dayLabel(issued)} とは別日）` : ""),
    recent_source: "同じ処方元の処方（調剤日以前）",
    later_dispensed: "処方せん交付後に同じ処方元の電子お薬手帳QRから登録",
    same_drugs: issued ? "交付日と薬が同じ" : "調剤日と同じ日に交付・薬が同じ",
    same_dispensed_on: "調剤日が同じ",
  };
  const groups = {different: [], unknown: [], same: []};
  for (const [key, label] of [["drug", "薬"], ["usage", "用法"], ["days", "日数"]]) {
    const state = match.differences?.[key];
    groups[Object.hasOwn(groups, state) ? state : "unknown"].push(label);
  }
  const differences = [[groups.different, "は異なる"], [groups.unknown, "は比較できません"], [groups.same, "は同じ"]]
    .filter(([fields]) => fields.length).map(([fields, text]) => fields.join("・") + text);
  const dates = [match.date_basis === "issued" && "交付日 " + dayLabel(match.issued_on),
    match.dispensed_on && "調剤日 " + dayLabel(match.dispensed_on)].filter(Boolean);
  const kind = match.kind === "dispensing" ? "調剤資料" : match.read_source_kind === "techo" ? "電子お薬手帳QRから登録した処方" : "処方";
  const reason = Object.hasOwn(reasons, match.reason) ? reasons[match.reason] : "理由を確認できません";
  return el("span", null, "lookup-name",
    el("strong", dates.join(" ／ ") + "　" + rxSourceName(match)),
    el("span", (match.conflict ? "要確認" : "参考") + "　" + reason),
    el("span", differences.join(" ／ ")),
    el("small", [kind + "ID " + match.id + "・第" + match.version + "版", rxFillLabel(match.fill)].filter(Boolean).join("　")));
}

function rxMatchScope(patientId, trigger, current) {
  const scope = careScopeGuard();
  return () => trigger.isConnected && !document.hidden && current() && scope() &&
    hc.patient === patientId && scopeAllowsPatient(patientId) && hc.staff.some(row => row.staff_id === hc.actor && row.active);
}

function rxMatchButton(patientId, data, current, {sourceVersions, patientCaution} = {}) {
  if (!Array.isArray(data?.matches) || !data.matches.length) return null;
  const trigger = el("button", null, "text-button rx-match-button", {type: "button", "aria-haspopup": "dialog"});
  // An interruption retires the viewer as well as its in-flight detail. A
  // delayed close event must not restore focus into the resumed editor.
  let viewer = null;
  trigger.dismissMatches = () => {
    const dialog = viewer;
    viewer = null;
    if (dialog?.open) dialog.close();
  };
  // A preview may arrive while the operator is reading. Keep the owner and the open
  // comparison intact. Only the next click uses the new candidates and their scope.
  trigger.updateMatches = next => {
    const matches = Array.isArray(next?.matches) ? next.matches : [];
    const comparison = {matches, sourceVersions, patientCaution, more: next?.more_matches, reading: Boolean(next?.record),
      issued: next?.record?.issued_on || next?.header?.issued_on};
    trigger.hidden = !matches.length;
    trigger.textContent = matches.some(match => match?.conflict) ? "候補を確認" : "候補を見る";
    const valid = rxMatchScope(patientId, trigger, current);
    trigger.onclick = () => {
      if (trigger.hidden || viewer?.open || !valid()) return;
      const dialog = rxMatchDialog(patientId, comparison, trigger, () => viewer === dialog && valid());
      viewer = dialog;
      dialog.addEventListener("close", () => {if (viewer === dialog) viewer = null;}, {once: true});
    };
  };
  trigger.updateMatches(data);
  return trigger;
}

// The server projects only current or same_content links. The link keeps the edition
// reviewed in history, while the registered header describes the current prescription.
function rxLinkedPrescriptionMatch(rx, source, reviewedVersion) {
  const header = rx?.three_layer?.layers?.registered?.header;
  const links = rx?.three_layer?.dispensing_sources;
  if (!header || !Array.isArray(links)) return null;
  const found = links.filter(link => link?.read_source_id === source.read_source_id);
  if (found.length !== 1) return null;
  const [link] = found, documentHeader = link.layer?.header, dates = link.fields?.dispensed_on;
  const validDay = day => isDayValue(day) && Number.isFinite(dayOf(day).getTime()) && shiftDay(day, 0) === day;
  if (!dates || !documentHeader || header.prescription_id !== rx.prescription_id ||
      !Number.isSafeInteger(header.version) || header.version < reviewedVersion ||
      (header.patient_id != null && header.patient_id !== rx.patient_id) ||
      link.version !== source.version || link.prescription_id !== rx.prescription_id || link.prescription_version !== reviewedVersion ||
      documentHeader.read_source_id !== source.read_source_id || documentHeader.version !== source.version ||
      !validDay(source.dispensed_on) || dates.source !== source.dispensed_on || documentHeader.dispensed_on !== source.dispensed_on ||
      !validDay(header.issued_on) || header.issued_on > source.dispensed_on ||
      (dates.prescription !== null && (!validDay(dates.prescription) || header.issued_on > dates.prescription))) return null;
  return {version: header.version, issued_on: header.issued_on, dispensed_on: dates.prescription};
}

function rxMatchDialog(patientId, {matches = [], more, reading, issued, target, onMismatch, source, sourceVersions, patientCaution}, trigger, valid) {
  // Registration review and dispensing history already list their targets.
  const title = target ? "既存の処方" : reading ? "読み取り時の内容と比較" : "入力内容と比較";
  const dialog = el("dialog", null, "action-review patient-lookup rx-match-dialog", {"aria-label": title});
  const closeLabel = source ? "履歴に戻る" : target ? "登録確認に戻る" : "閉じる";
  const close = el("button", closeLabel, "text-button", {type: "button", onclick: () => dialog.close()});
  const patient = rxPatient(patientId)[1];
  const head = el("div", null, "lookup-head", el("h2", title), el("p", patient, "state-note"), close);
  const list = el("div", null, "lookup-list", {role: "group", "aria-label": "候補一覧"});
  const detail = el("div", null, "lookup-list", {hidden: true});
  const reads = sectionRuntime({turn: 0}, "turn");
  const active = () => {
    if (!dialog.open) return false;
    if (valid()) return true;
    dialog.close();
    return false;
  };

  const open = (match, row) => {
    if (!active() || list.hidden) return;
    const back = target ? null : el("button", "候補一覧に戻る", "text-button", {type: "button", onclick: () => {
      if (!active()) return;
      reads.cancel();
      detail.hidden = true;
      detail.replaceChildren();
      list.hidden = false;
      row.focus();
    }});
    const label = "処方ID " + match.id;
    const heading = el("h3", null, "lookup-name");
    const view = el("div");
    const load = async () => {
      if (!active() || detail.hidden) return;
      const {signal, current: fresh} = reads.begin(active);
      heading.textContent = source ? label : label + "　" + rxSourceName(match);
      view.replaceChildren(el("p", "処方を読み込んでいます…", "state-note", {role: "status"}));
      try {
        const data = await api("hc/pharmacy/prescriptions", {patient: patientId, id: match.id, actor: hc.actor}, {signal});
        if (!fresh()) return;
        const rx = data?.items?.[0];
        const expected = source ? rxLinkedPrescriptionMatch(rx, source, match.version) : match;
        if (!Array.isArray(data?.items) || data.items.length !== 1 || rx?.patient_id !== patientId ||
            rx.prescription_id !== match.id || rx.voided_at !== null || !expected || rx.version !== expected.version ||
            rx.issued_on !== expected.issued_on || (rx.dispensed_on ?? null) !== (expected.dispensed_on ?? null)) {
          onMismatch?.();
          view.replaceChildren(readProblem(source ? "関連先の処方を照合できません。調剤資料履歴を更新してください。" :
            "候補の処方を照合できません。最新の処方歴を確認してください。"));
          return;
        }
        if (source) {
          heading.textContent = label + "　" + rxSourceName(rx);
          if (rx.version !== match.version) heading.append(el("small",
            `現在の処方は第${rx.version}版（照合時は第${match.version}版）`, "hc-quiet"));
        }
        // A candidate can carry the same books as a prescription opened from dispensing history.
        const details = rxHistoryDetails(rx, {current: fresh, versions: sourceVersions, reload: load});
        view.replaceChildren(rxReadView(rx, {details, cautionNode: patientCaution?.(signal)}));
        if (match.read_source_kind === "techo") view.prepend(el("p",
          "同じ処方なら新規登録は不要です。訂正する場合は入力を閉じ、処方履歴の「直す」を選んでください。", "hc-caution"));
      } catch {
        if (fresh()) view.replaceChildren(readProblem("処方を読み込めませんでした。", null, load, active));
      }
    };
    list.hidden = true;
    detail.hidden = false;
    detail.replaceChildren(el("div", null, "hc-inline", back, heading), view);
    detail.scrollTop = 0;
    (back || close).focus();
    load();
  };

  if (more) list.append(el("p", "候補の一部を表示しています。ほかの処方は処方歴で確認できます。", "state-note"));
  for (const match of matches) {
    if (![match?.id, match?.version].every(n => Number.isSafeInteger(n) && n > 0) ||
        !(match.kind === "prescription" && match.date_basis === "issued" && match.issued_on ||
          match.kind === "dispensing" && match.date_basis === "dispensed" && match.dispensed_on)) {
      list.append(readProblem("候補の情報を確認できません。最新の処方歴を確認してください。"));
      continue;
    }
    const summary = rxMatchSummary(match, issued);
    if (match.kind === "dispensing") {
      list.append(el("div", null, "lookup-row", summary));
    } else {
      const row = el("button", null, "lookup-row", {type: "button"}, summary, el("span", "処方を見る", "lookup-id"));
      row.onclick = () => open(match, row);
      list.append(row);
    }
  }
  dialog.append(head, list, detail);
  dialog.onkeydown = event => {if (event.key === "Escape") event.stopPropagation();};
  document.body.append(dialog);
  dialog.showModal();
  const watch = watchReviewOwner(trigger, dialog, null);
  const stopWatching = sourceVersions?.watchDialog(dialog);
  dialog.onclose = () => {
    watch?.disconnect();
    stopWatching?.();
    reads.cancel();
    dialog.remove();
    if (!valid() || (document.activeElement !== document.body && !dialog.contains(document.activeElement))) return;
    // A preview with no candidates may have hidden the opener while the dialog was open.
    const form = trigger.closest("form");
    restoreFocus(trigger, form?.querySelector('[name="issued_on"]'), form?.querySelector(".rx-next"));
  };
  if (target) open(target, trigger);
  else (list.querySelector("button") || close).focus();
  return dialog;
}

const RX_DISPENSING_STATES = {
  pending: "未照合（保留）",
  linked: "照合済み",
  stale: "要再照合（処方変更あり）",
  voided: "取消済み",
};

const RX_RECONCILE_REASONS = {
  unlink: {wrong_link: "誤って別の処方へ関連付けた"},
  void: {
    entry_error: "読み取り・取り込みの誤り",
    duplicate: "重複して取り込んだ",
    wrong_patient: "別の患者の資料だった",
  },
  restore: {voided_in_error: "誤って取り消した"},
};

const RX_DISPENSING_AUDIT_REASONS = {
  held: "調剤資料として保留",
  patient_confirmed: "原本で本人確認して保留",
  linked: "既存処方へ関連付け",
  relinked: "処方変更後に再照合",
  wrong_link: "誤関連を解除",
  prescription_changed: "関連先の処方が訂正されたため要再照合",
  prescription_voided: "関連先の処方が取り消されたため要再照合",
  entry_error: "読み取り・取り込みの誤りで取消",
  duplicate: "重複取り込みのため取消",
  wrong_patient: "別患者の資料のため取消",
  voided_in_error: "誤取消のため復元",
};

const RX_UNMATCHED_REASONS = {
  unmatched: "対応先なし（未照合）",
  ambiguous: "候補が複数あり（要確認）",
  added: "調剤にのみ記載",
  missing: "処方にのみ記載",
  incomparable: "比較不能（規格・コード未確認）",
  unlisted: "未収載・対象外",
  partial: "一部のみ対応",
};

const RX_COMPARE_FIELDS = {
  ingredient: "成分",
  brand: "製品名",
  strength: "規格",
  form: "剤形",
  route: "経路",
  usage: "用法",
  per_day: "1日回数",
  days: "日数",
  split_number: "今回の分割調剤回",
  times: "頓用回数",
  unit: "単位",
  potency: "力価",
  amount_basis: "用量区分",
  single: "1回量",
  daily: "1日量",
  total: "全量",
};

const RX_COMPARE_REASONS = {
  not_recorded: "片側または両側に記載なし",
  unknown_unit: "単位を換算できません",
  different_dimension: "単位の種別が異なります",
  unknown_potency: "力価区分が未確認",
  different_potency: "力価区分が異なります",
  incomparable_amount: "数値を直接比較できません",
  incomparable_strength: "規格を比較できません",
  unverified_product: "薬品コード未照合",
  inconsistent_product: "コードと製品名が不一致",
  unverified_usage: "用法コード未確認",
  unknown_basis: "用量区分が不明",
  unit_conversion: "単位換算で一致",
  product_code: "薬品コード一致",
  usage_and_code: "用法とコード一致",
  prescribed_only: "処方にのみ記載",
  dispensed_only: "手帳にのみ記載",
  ambiguous_target_mapping: "行の対応を特定できません",
  status_mismatch: "指示の状態が異なります",
  unconfirmed_processing: "加工の薬剤師確認が未完了",
  unconfirmed_narcotic_pca: "麻薬PCAの薬剤師確認が未完了",
  value_mismatch: "記載内容が異なります",
  amount_mismatch: "数量が異なります",
  concentration_mismatch: "濃度が異なります",
  rate_mismatch: "流量が異なります",
  weight_mismatch: "体重が異なります",
  bolus_mismatch: "追加投与量が異なります",
  component_set_mismatch: "構成薬の組み合わせが異なります",
  component_mismatch: "構成薬の内容が異なります",
  step_count_mismatch: "段階の数が異なります",
  different_unit: "単位が異なります",
  different_time_unit: "時間の単位が異なります",
  different_basis: "量の基準が異なります",
  different_rate_basis: "体重あたりの指定が異なります",
  different_meaning: "数量の意味が異なります",
  different_representation: "濃度の表し方が異なります",
  invalid_number: "数値を確認できません",
  invalid_quantity: "数量を確認できません",
  invalid_amount: "量を確認できません",
  invalid_rate: "流量を確認できません",
  invalid_bolus: "追加投与量を確認できません",
  invalid_concentration: "濃度を確認できません",
};

// A reference identifies one document. The server picks the previous prescription;
// the source chosen for a copy and the patient's defaults never fill gaps in it.
function rxComparisonSource(source, book = false) {
  const date = book ? source.dispensed_on : source.issued_on;
  const id = book ? source.read_source_id : source.prescription_id;
  return [(book ? "調剤日 " : "交付日 ") + (isDayValue(date) ? dayLabel(date) : "未確認"),
    source.source_institution || source.institution, source.source_department || source.department,
    Number.isSafeInteger(id) && (book ? "資料ID " : "処方ID ") + id,
    Number.isSafeInteger(source.version) && `第${source.version}版`].filter(Boolean).join(" ");
}

function rxComparisonCounts(counts) {
  return counts.filter(([, count]) => count).map(([label, count]) => label + count + "薬").join(" ・ ");
}

function rxPriorValue({key, label, before, after}) {
  const allowed = ["drug_name", "dose", "daily", "usage", "line_kind", "timings", "per_day", "interval_days", "days",
    "times", "total", "route", "administration", "pack_exclusion", "supplements", "portions", "potency", "conversion"];
  if (key === "drug_code") return "薬剤コードの変更";
  if (key === "usage_code") return "用法コードの変更";
  if (!allowed.includes(key)) return "その他の項目に変更";
  if (!before || !after || before === "（空）" || after === "（空）") return label + "（片側のみ記載）";
  return `${label} ${before} → ${after}`;
}

function rxPriorDrugNotes(data, rows, extra, changes, standalone, missingReview) {
  const {marks, instruction_comparison: instructions} = data;
  const changed = new Set(), uncertain = new Set();
  let added = 0, missing = 0, unresolved = 0;
  const note = (pos, text, different, unknown) => {
    if (!rows[pos - 1]) return;
    if (different) changed.add(pos);
    if (unknown) uncertain.add(pos);
    rows[pos - 1].push(text);
  };
  // Never join repeated names or two edges of a non-unique match.
  const prior = marks.lines.map(mark => mark.previous_position).concat(marks.missing.map(mark => mark.position));
  const current = marks.lines.map(mark => mark.position);
  for (const {position, previous_position: old, state, fields} of marks.lines) {
    if (current.indexOf(position) !== current.lastIndexOf(position)) {
      if (!uncertain.has(position)) note(position, "前回と比較不能（対応不明）", false, true);
    } else if (state === "added") {
      added++;
      note(position, "今回だけ");
    } else if (state !== "changed" || !Number.isSafeInteger(old) || old < 1 || prior.indexOf(old) !== prior.lastIndexOf(old)) {
      note(position, "前回と比較不能（対応不明）", false, true);
    } else {
      changes.set(position, fields);
      note(position, `前回${old}行目から変更　` + fields.map(rxPriorValue).join("、"), true);
    }
  }
  for (const mark of marks.missing) {
    const source = [mark.prescription_id ?? data.previous.prescription_id, mark.version ?? data.previous.version, mark.position];
    if (missingReview?.keys.has(source.join("/"))) continue;
    const only = mark.state === "missing";
    if (only) missing++; else unresolved++;
    extra.push(only ? `前回${mark.position}行目だけ　${mark.text}` : "比較不能　" + mark.text);
  }
  // One preparation change can affect several drugs. Keep the shared description once.
  const start = marks.lines.length + marks.missing.length;
  [...marks.groups, ...marks.mixes].forEach((mark, index) => {
    const unknown = mark.state === "uncertain";
    const label = unknown ? "調製の比較不能" : "調製の変更";
    extra.push([label, data.differences?.[start + index]].filter(Boolean).join("　"));
    for (const pos of mark.positions) {
      // Each detail is listed above. The row needs the shared cue only once.
      if (!rows[pos - 1]?.includes("前回との" + label)) note(pos, "前回との" + label, !unknown, unknown);
    }
  });
  for (const item of instructions?.items || []) {
    if (item.status === "same") continue;
    const {kind} = rxPriorInstructionLabel(item);
    const diff = rxInstructionAxes(item.changed_axes), unknown = rxInstructionAxes(item.uncomparable_axes);
    const from = item.previous_positions.length ? "前回" + item.previous_positions.join("・") + "行目" : "前回の対象行なし";
    const text = [from, kind, diff && diff + "に変更", unknown && unknown + "は比較不能"].filter(Boolean).join("　");
    if (!item.current_positions.length) extra.push(text + "（今回の指示に対応する行なし）");
    for (const pos of item.current_positions) note(pos, text, diff, unknown || item.status === "uncomparable");
  }
  for (const mark of standalone) note(mark.position, mark.text, !mark.uncertain, mark.uncertain);
  const summary = rxComparisonCounts([["変更", changed.size], ["比較不能", uncertain.size], ["今回だけ", added],
    ["前回だけ", missing], ["前回の対応不明", unresolved]]);
  if (summary) return summary;
  if (extra.length || instructions && instructions.status !== "same") return "調製・追加指示を確認してください。";
  if (missingReview && (missingReview.status !== "ok" || missingReview.keys.size || missingReview.held.length)) {
    return "今回記載のある薬は比較した項目に差がありません。";
  }
  return "薬剤・調製欄に変更なし";
}

function rxChangeReferences(data, rows, extra) {
  const labels = {stop: "中止", hold: "休止", switch: "切替", replace: "期間限定置換",
    resume: "再開", add: "併用追加", total: "変更後総量"};
  for (const item of data.medication_changes || []) {
    const old = item.previous;
    if (!old || !Object.hasOwn(labels, item.relation)) continue;
    const other = old.prescription_id != null || old.version != null;
    if (!Number.isSafeInteger(old.position) || old.position < 1 || other &&
        ![old.prescription_id, old.version].every(n => Number.isSafeInteger(n) && n > 0)) {
      extra.push(labels[item.relation] + "指示の参照先を確認できません。");
      continue;
    }
    const ref = other ? `処方ID ${old.prescription_id} 第${old.version}版` : "今回";
    const different = old.prescription_id && old.prescription_id === data.previous?.prescription_id &&
      old.version !== data.previous.version;
    const text = `${labels[item.relation]}指示の参照先　${ref} ${old.position}行目` +
      (different ? "（比較した前回とは別の版）" : "") + (item.confirmation === "confirmed" ? "" : "　要確認");
    if (item.position && rows[item.position - 1]) rows[item.position - 1].push(text);
    else extra.push(text);
  }
}

const RX_PAPER_VALUE_NAMES = {drug_name: "薬品名", amount: "用量", single: "1回量", unit: "単位", days: "日数", times: "回数",
  per_day: "1日の回数", usage: "用法", route: "経路"};
const RX_PAPER_FIELD_NAMES = {...RX_PAPER_VALUE_NAMES, drug_code: "薬剤コード", code_system: "コード体系", code_type: "コード区分", potency: "力価区分",
  portions: "不均等量", portion_codes: "服用時点", standard_unit: "基準単位", conversion: "換算",
  usage_code: "用法コード", form: "剤形", split_current: "今回の分割量", split_total: "分割の総量",
  change_restrictions: "変更制限", brand_preference: "先発医薬品の希望", prep: "調剤方法",
  usage_supplements: "用法補足", supplements: "補足"};

// Use the recorded trace, including removed rows. A new row with a reused
// position (or the same product name) cannot recover a previous paper value.
function rxPaperComparison(view, rows, extra, kinds) {
  const {paper_origin: paper, registered} = view.layers;
  const diff = view.comparisons?.origin_vs_registered;
  const trace = registered?.trace;
  const unknown = () => {
    for (const row of rows) row.push("紙と比較不能（対応不明）");
    return "元の版と行の対応を確認してください。";
  };
  const versions = [paper?.header?.version, registered?.header?.version];
  if (!registered?.present || !diff || !Array.isArray(diff.header_changes) || !versions.every(Number.isSafeInteger) ||
      diff.original_version !== versions[0] || diff.revised_version !== versions[1]) return unknown();
  const reception = {issued_on: "交付日", expires_on: "使用期限", institution: "医療機関", department: "診療科",
    prescriber: "処方医", prescription_kind: "定期・臨時", received_at: "受付日時"};
  const header = diff.header_changes.filter(change => Object.hasOwn(reception, change.field));
  const value = (name, before, after) => before && after ? `${name} ${before} → ${after}` : name + "（片側のみ記載）";
  for (const {field, original, revised} of header) {
    const shown = v => field === "prescription_kind" ? kinds[v] : v;
    extra.push("紙の受付　" + value(reception[field], shown(original), shown(revised)));
  }
  if (!Array.isArray(trace?.row_ids) || !Array.isArray(trace.excluded) || !Array.isArray(diff.line_changes) ||
      trace.row_ids.length !== rows.length || registered.lines?.length !== rows.length || !Array.isArray(paper.lines)) return unknown();
  const ids = [...trace.row_ids.filter(id => id != null), ...trace.excluded];
  if (ids.length !== paper.lines.length || new Set(ids).size !== ids.length ||
      ids.some(id => !Number.isSafeInteger(id) || id < 1 || id > ids.length) ||
      new Set(paper.lines.map(line => line.origin_key)).size !== ids.length) return unknown();
  const names = RX_PAPER_VALUE_NAMES;
  let changed = 0, moved = 0, added = 0, unable = 0;
  for (const change of diff.line_changes) {
    const {original_position: old, revised_position: pos, origin_key: key, status} = change;
    const before = paper.lines[old - 1], after = registered.lines[pos - 1];
    if (status === "removed" && key && trace.excluded.includes(old) && before?.origin_key === key) {
      extra.push(`紙${old}行目だけ　${before.drug_name}（入力から外した薬）`);
    } else if (status === "added" && key && trace.row_ids[pos - 1] === null && after?.origin_key === key) {
      added++;
      rows[pos - 1].push("紙になく今回の入力に追加");
    } else if (before?.position !== old || after?.position !== pos || !before || !after || !key || trace.row_ids[pos - 1] !== old ||
        before.origin_key !== key || after.origin_key !== key || !["moved", "changed"].includes(status)) {
      unable++;
      (rows[pos - 1] || extra).push("紙と比較不能（対応不明）");
    } else if (status === "moved") {
      moved++;
      rows[pos - 1].push(`紙${old}行目から並び・剤を変更`);
    } else {
      changed++;
      const fields = change.fields.map(({field, original, revised}) => {
        if (!Object.hasOwn(names, field)) return (Object.hasOwn(RX_PAPER_FIELD_NAMES, field) ? RX_PAPER_FIELD_NAMES[field] : "その他の項目") + "に変更";
        const quantity = ["amount", "single"].includes(field);
        if (quantity && (!before.unit || !after.unit)) return names[field] + "は単位を確認";
        const suffix = {days: "日分", times: "回分", per_day: "回"}[field] || "";
        return value(names[field], original && rxRecordedQuantity(original, quantity ? before.unit : suffix),
          revised && rxRecordedQuantity(revised, quantity ? after.unit : suffix));
      });
      rows[pos - 1].push(`紙${old}行目から変更　` + [...new Set(fields)].join("、"));
    }
  }
  const drugs = rxComparisonCounts([["変更", changed], ["並び・剤の変更", moved], ["追加", added],
    ["外した薬", trace.excluded.length], ["比較不能", unable]]);
  return [drugs, header.length && `受付${header.length}欄`, diff.header_changes.some(item =>
    item.scope === "header" && !Object.hasOwn(reception, item.field)) && "全体指示に変更"].filter(Boolean).join(" ・ ") ||
    "薬剤・受付欄に変更なし";
}

function rxComparisonList(data, rows, {available, jump, list = {}, sources = [], changeNavigation}, changes) {
  const status = el("span", "", "hc-quiet", {role: "status"});
  const filter = el("button", "", "text-button rx-compare-filter", {type: "button"});
  const hidden = rows.filter(notes => !notes.length).length;
  let all = Boolean(list.all), selected = null;
  list.links = new Map();
  const items = rows.map((notes, i) => {
    const text = `今回${i + 1}行目　${data.lines[i].drug_name}`;
    const button = el("button", text + "の入力へ", "text-button rx-compare-jump", {type: "button",
      onclick: () => {
        if (!available(button) || !jump(i)) return;
        selected?.button.removeAttribute("aria-current");
        list.selected = sources[i];
        selected = {button, text};
        button.setAttribute("aria-current", "true");
        refresh();
      }});
    if (sources[i]) list.links.set(sources[i], button);
    if (sources[i] && sources[i] === list.selected && (all || notes.length)) {
      selected = {button, text};
      button.setAttribute("aria-current", "true");
    }
    return el("li", null, "", button, notes.map(note => el("div", note)));
  });
  const refresh = () => {
    list.all = all;
    items.forEach((item, i) => {item.hidden = !all && !rows[i].length;});
    if (selected?.button.parentNode.hidden) {
      selected.button.removeAttribute("aria-current");
      selected = list.selected = null;
    }
    filter.textContent = all ? "変更だけ" : "全件";
    status.textContent = [(all ? "全件" : "変更だけ") + `　表示対象外 ${all ? 0 : hidden}薬`,
      selected && "選択中　" + selected.text].filter(Boolean).join("　");
  };
  filter.hidden = !hidden;
  filter.onclick = () => {
    if (!available(filter)) return;
    all = !all;
    refresh();
  };
  refresh();
  const reasons = changeNavigation && changeNavigation(sources.map((row, i) => {
    const fields = new Set((changes.get(i + 1) || []).map(({key}) =>
      key === "dose" || key === "daily" ? "amount" : key === "usage_code" ? "usage" : key));
    return {row, fields, timings: data.lines[i].timings};
  }), () => {
    const saved = all;
    return () => {all = saved; refresh();};
  });
  return [...(reasons || []), el("div", null, "rx-read-heading", status, filter), el("ul", null, "rx-differences", ...items)];
}

// checked_edges covers every saved drug, including unmatched drugs and split dispensings.
// The prescription is loaded in stored-key order. Its public lines can omit those sparse keys.
function rxSavedDispensingRows(source, {current, loadedPositions}, lines, rows) {
  const mapped = new Map();
  const saved = current.lines || [];
  const keys = [...new Set(source.pairs.map(pair => pair.prescription_position).filter(pos => pos != null))].sort((a, b) => a - b);
  const complete = keys.length === saved.length && keys.every((key, i) =>
    Number.isSafeInteger(key) && key > 0 && (saved[i].position == null || saved[i].position === key));
  const edge = pair => `${pair.prescription_position}/${pair.source_position}`;
  const compared = new Set(source.comparisons.map(edge));
  const missing = new Set(source.pairs.filter(pair => !pair.unmatched_reason && !compared.has(edge(pair)))
    .map(pair => pair.prescription_position));
  rows.forEach((notes, i) => {
    const pos = loadedPositions?.[i], original = saved[pos - 1], key = keys[pos - 1];
    if (!complete || !Number.isSafeInteger(pos) || !original?.drug_code || !original.code_system ||
        loadedPositions.indexOf(pos) !== loadedPositions.lastIndexOf(pos) ||
        !["drug_name", "code_system", "drug_code", "dosage", "direction", "days", "times"].every(field =>
          rxEqual(original[field], lines[i][field]))) {
      notes.push("手帳と比較不能（元の行を確認）");
    } else {
      if (missing.has(key)) notes.push("手帳と比較不能（照合結果を未取得）");
      mapped.set(key, notes);
    }
  });
  return mapped;
}

function rxRegularComparison(data) {
  const {matches, unresolved} = data.regular_references;
  const shared = new Set(unresolved.map(issue => issue.reason));
  const rows = matches.map(({position, source, reasons}) => {
    const result = source ? `${rxSourceEdition(source)}・元の${source.position}行目` :
      reasons.filter(reason => !shared.has(reason)).map(rxRegularReason).join("・") || "照合を保留";
    return el("li", `${position}行目　${data.lines[position - 1].drug_name}　${result}`);
  });
  return el("details", null, "rx-regular-references", {open: matches.some(row => row.reasons.includes("conflict"))},
    el("summary", "前回の定期との照合（服用日は変えません）"),
    ...rxRegularUnresolved(unresolved), el("ul", null, "rx-differences", ...rows));
}

function rxPrescriptionComparison(data, options) {
  const {reviewing, copy, defaults, current, kinds, standalone = []} = options;
  const {previous, comparison_state: state, three_layer: view, dispensing_link: link} = data;
  const parts = [], extra = [], rows = data.lines.map(() => []), changes = new Map();
  const heading = (label, source) => el("h3", label, "", el("small", "　" + source, "hc-quiet"));
  const list = items => el("ul", null, "rx-differences", items.map(text => el("li", text)));
  if (!reviewing && data.header && (previous || copy || view)) {
    parts.push(el("p", "今回の入力　" + rxComparisonSource(data.header)));
  }
  if (previous) {
    parts.push(heading("前回との違い", "比較元　" + rxComparisonSource(previous)));
    if (!reviewing && data.marks) parts.push(el("p", rxPriorDrugNotes(data, rows, extra, changes, standalone, options.missing)));
    else {
      // Keep the complete server wording in digest order, then show the read-only marks.
      const differences = [...(data.differences || []), ...standalone.map(({position, text}) =>
        `今回${position}行目　${data.lines[position - 1].drug_name}　${text}`)];
      if (differences.length) parts.push(list(differences));
      else if (!data.instruction_comparison) parts.push(el("p", "薬剤・調製欄に変更なし", "hc-quiet"));
    }
  } else if (!reviewing || data.regular_references || ["unreadable_direction", "unreadable_targets"].includes(state)) {
    parts.push(el("h3", "前回との違い"), el("p", data.medication_previous ?
      "臨時の処方です。前回の定期とは同じ薬の指示だけを照合します。" : rxComparisonLabel(null, state), "hc-quiet"));
    if (data.unchosen?.prescription_id) {
      parts.push(el("p", "比較対象外　" + rxComparisonSource(data.unchosen), "hc-quiet"));
    }
  }
  if (copy) {
    const kind = copy.prescription_kind && kinds[copy.prescription_kind] || "区分未確認";
    const differs = previous && (copy.issued_on !== previous.issued_on || copy.department !== previous.department);
    const label = data.regular_copy && copy.prescription_kind === "regular" ? "定期内服の写し元" : copy.label;
    parts.push(el("p", null, "", el("strong", label + "（" + kind + "）"),
      el("small", rxComparisonSource(copy) + (copy.dispensed_on ? "　手帳の調剤日 " + dayLabel(copy.dispensed_on) : ""),
        differs ? "hc-caution" : "hc-quiet")));
  }
  if (data.regular_references) parts.push(rxRegularComparison(data));
  if (reviewing) return parts;
  if (defaults) parts.push(el("p", "患者の初期値　" + defaults));
  if (view?.layers?.paper_origin?.present) {
    parts.push(heading("紙の原指示と今回の入力", rxComparisonSource(view.layers.paper_origin.header || {})),
      el("p", rxPaperComparison(view, rows, extra, kinds)));
  }
  rxChangeReferences(data, rows, extra);
  if (link) {
    parts.push(rxDispensingDifferences(link, new Map(rows.map((row, i) => [i + 1, row]))));
    for (const item of link.instruction_comparison?.items || []) {
      if (item.status === "same" || !item.prescribed) continue;
      for (const pos of rxTargetLines(item.prescribed.targets, data).positions) {
        rows[pos - 1]?.push("手帳との追加指示の比較を確認");
      }
    }
  }
  const books = view?.dispensing_sources || [];
  if (!books.length && (current?.has_linked_dispensing || current?.three_layer?.dispensing_sources?.length)) {
    for (const row of rows) row.push("手帳と比較不能（照合結果を未取得）");
  }
  let unverifiedBook = false;
  for (const source of books) {
    const target = current || view.layers.registered.header;
    const header = source.layer?.header;
    const sameBook = header && header.read_source_id === source.read_source_id && header.version === source.version;
    if (!sameBook || ![source.read_source_id, source.version, source.prescription_id, source.prescription_version].every(
      id => Number.isSafeInteger(id) && id > 0) || !Array.isArray(source.comparisons) || !Array.isArray(source.pairs) ||
        source.prescription_id !== target.prescription_id || source.prescription_version > target.version ||
        view.recheck_dispensing && !source.comparisons.length) {
      unverifiedBook = true;
      const ref = `処方ID ${source.prescription_id} 第${source.prescription_version}版`;
      parts.push(el("p", "手帳の調剤結果　" + rxComparisonSource(sameBook ? header : source, true) +
        `　${ref}との対応を再照合してください。`, "hc-caution"));
      continue;
    }
    const sameEdition = current && source.prescription_version === current.version;
    if (!sameEdition) unverifiedBook = true;
    const mapped = sameEdition ? rxSavedDispensingRows(source, options, data.lines, rows) : new Map();
    parts.push(rxDispensingDifferences({...source, unmatched: source.pairs.filter(pair => pair.unmatched_reason)}, mapped));
  }
  if (extra.length) parts.push(list(extra));
  if (previous && data.marks || view?.layers?.paper_origin?.present || rows.some(notes => notes.length)) {
    if (unverifiedBook) for (const row of rows) row.push("手帳と比較不能（照合先を確認）");
    parts.push(...rxComparisonList(data, rows, options, changes));
  }
  if (data.expected_next) parts.push(el("p", `次回の見込み　${dayLabel(data.expected_next)}`));
  return parts;
}

function rxCanConfirmDispensing(explicit = null) {
  if (typeof explicit === "boolean") return explicit;
  const staff = hc.staff.find(row => row.staff_id === hc.actor);
  return canConfirmClinical() && Boolean(staff?.active && staff.qualifications?.includes("pharmacy.pharmacist"));
}

function rxDispensingLineText(line) {
  if (!line) return "記載なし";
  const amount = line.amount ? `${line.amount}${line.unit || ""}` : "";
  const qty = line.quantity ? `${line.quantity}${line.quantity_unit || ""}` : "";
  const fields = {drug: "薬の特定", drug_name: "薬品名", drug_conflict: "薬品の一致", drug_candidate: "薬品候補",
    material: "材料", usage: RX_COMPARE_FIELDS.usage, form: RX_COMPARE_FIELDS.form, quantity: "数量",
    amount: "用量", amount_basis: RX_COMPARE_FIELDS.amount_basis, comment: "コメント"};
  const reasons = Array.isArray(line.unknown_reasons) ? line.unknown_reasons : [];
  const labels = new Set(reasons.map(reason => Object.hasOwn(fields, reason) ? fields[reason] : "その他の項目"));
  const unknown = labels.size ? `未確認（${[...labels].join("・")}）` : "";
  return [line.drug_name || "薬品名なし", line.strength, amount, line.usage, qty, unknown].filter(Boolean).join(" ／ ");
}

function rxPrescribedLineText(line) {
  if (!line) return "記載なし";
  const dosage = line.dosage || {};
  const amount = dosage.amount ? `${dosage.amount}${dosage.unit || ""}` : "";
  const count = line.days ? `${line.days}日分` : line.times ? `${line.times}回分` : "";
  return [line.drug_name || "薬品名なし", amount, line.usage, count].filter(Boolean).join(" ／ ");
}

function rxFormatFieldValue(value) {
  if (value === null || value === undefined || value === "") return "記載なし";
  if (typeof value === "boolean") return value ? "力価" : "製剤";
  return String(value);
}

// Single and linked reviews share the target positions and reasons. Never render raw instruction payloads.
function rxDispensingInstructionItems(comparison, diffItems, sameItems) {
  if (!comparison) return;
  const before = diffItems.length;
  const target = (side, label) => {
    if (!side) return "";
    const parts = (side.targets || []).map(({scope, number}) => {
      if (scope === "prescription") return "全体";
      if (!Number.isSafeInteger(number) || number < 1) return "対象未確認";
      const names = {line: `${number}行目`, rp: `剤${number}`, group: `調製グループ${number}`, mix: `混合${number}`};
      return Object.hasOwn(names, scope) ? names[scope] : "対象未確認";
    });
    return label + (["rp", "group", "mix"].includes(side.targets?.[0]?.scope) ? " " : "") + parts.join("・");
  };
  const why = reason => {
    if (Object.hasOwn(RX_COMPARE_REASONS, reason)) return RX_COMPARE_REASONS[reason];
    const state = reason?.match(/^unconfirmed_status_(\w+)$/)?.[1];
    return Object.hasOwn(RX_IX_STATES, state) ? RX_IX_STATES[state] : "原本を確認してください";
  };
  for (const item of comparison.items || []) {
    const kind = Object.hasOwn(RX_IX_KINDS, item.kind) ? "　" + RX_IX_KINDS[item.kind].split("（")[0] : "";
    const where = [target(item.prescribed, "処方"), target(item.dispensed, "調剤")].filter(Boolean).join(" ／ ");
    const row = lines => el("li", null, "", el("strong", "追加指示" + kind), where && `（${where}）`,
      lines.map(text => el("div", text)));
    const changed = [], same = [];
    // Presence and ambiguous targets have an item-level reason and no axis payload.
    const keys = new Set([...Object.keys(item.axes || {}), ...(item.changed_axes || []), ...(item.uncomparable_axes || [])]);
    for (const key of keys) {
      const axis = item.axes?.[key];
      const name = rxInstructionAxes([key]);
      const status = axis?.status || (item.changed_axes?.includes(key) ? "different" : "uncomparable");
      if (status === "same") {
        same.push(name);
        continue;
      }
      // The item's reason describes just one axis when several fields differ.
      const reason = axis?.reason || (keys.size === 1 ? item.reason : null);
      changed.push(`${name} ${status === "different" ? "相違" : "比較不能"}（${why(reason)}）`);
    }
    if (!changed.length && item.status !== "same") changed.push(`要確認（${why(item.reason)}）`);
    const interval = rxPrnIntervalComparison(item, "処方", "調剤");
    if (interval) (changed.length ? changed : same).push(interval);
    if (changed.length) diffItems.push(row(changed));
    if (same.length || !changed.length) sameItems.push(row([same.length ? same.join("・") + " 一致" : "一致"]));
  }
  if (comparison.has_unresolved_paper) diffItems.push(el("li", "原本の追加指示に未確認の項目があります。"));
  if (diffItems.length === before && comparison.status !== "same") {
    diffItems.push(el("li", "追加指示の比較結果を原本で確認してください。"));
  }
}

// Q18: 同一薬の朝夕・規格差・未照合・片側のみ・比較不能を差と未照合優先で示し、
// 多対多の行対応を人が明示的に選択・修正できる比較エディタ。
function rxDispensingDifferences(previewData, inputRows = null) {
  const unmatched = Array.isArray(previewData?.unmatched) ? previewData.unmatched : [];
  const comparisons = Array.isArray(previewData?.comparisons) ? previewData.comparisons : [];
  const root = el("div");
  const {prescription, source, proposals, layer} = previewData || {};
  const book = source || (layer && {...previewData, ...layer.header});
  const proposed = !layer && !previewData?.pairs?.length;
  if (book && (!layer || inputRows)) {
    if (!layer) root.append(el("p", prescription ? "登録処方　" + rxComparisonSource(prescription) : "今回の入力"));
    if (layer && previewData.prescription_id) {
      root.append(el("p", `照合先　処方ID ${previewData.prescription_id} 第${previewData.prescription_version}版`));
    }
    root.append(el("p", "手帳の調剤結果　" + rxComparisonSource(book, true)));
    if (book.state === "voided" || prescription?.voided_at ||
        book.dispensed_on && prescription?.issued_on > book.dispensed_on) {
      root.append(el("p", "比較できません。資料の状態と日付を確認してください。", "hc-caution"));
      return root;
    }
    if (!layer) root.append(el("p", proposed ? "照合候補（対応は未確定）" : "選んだ対応の比較", "hc-quiet"));
  }
  const different = new Set(), uncertain = new Set(), left = new Set(), right = new Set();
  const visible = value => ["string", "number", "boolean"].includes(typeof value) && value !== "";

  // 1. 差と未照合を最初に見せ、一致項目は折りたたみにまとめる（色だけで示さない）。
  const diffItems = [], sameItems = [];
  const split = previewData?.fields?.split_number;
  if (split && split.prescription != null) {
    const book = split.source != null ? `手帳は${split.source}回目` : "手帳に回数の記載なし";
    const list = split.status === "same" ? sameItems : diffItems;
    list.push(el("li", `分割調剤　処方は${split.prescription}回目 ／ ${book}`));
  }
  for (const item of comparisons) {
    const label = `処方${item.prescription_position}行目 ↔ 調剤${item.source_position}行目`;
    const fields = item.fields || {};
    const changed = [], same = [];
    const pos = item.prescription_position, other = item.source_position;
    const uncertainField = text => {
      uncertain.add(pos);
      changed.push(text);
    };
    const matches = p => p.prescription_position === pos && p.source_position === other;
    const candidates = proposals?.filter(p => p.prescription_position === pos || p.source_position === other);
    const matched = proposed ? !candidates || candidates.length === 1 && matches(candidates[0]) :
      !previewData.pairs || previewData.pairs.some(matches);
    if (!matched || !Object.keys(fields).length) uncertainField("比較不能（対応・項目を確認）");
    for (const [key, detail] of matched ? Object.entries(fields) : []) {
      const name = Object.hasOwn(RX_COMPARE_FIELDS, key) && RX_COMPARE_FIELDS[key];
      const amount = ["single", "daily", "total"].includes(key);
      const unitKnown = !amount || ["same", "different"].includes(fields.unit?.status) &&
        ["prescription", "source"].every(side => typeof fields.unit[side] === "string" && fields.unit[side].trim());
      const value = side => amount ? rxRecordedQuantity(detail[side], fields.unit[side]) : rxFormatFieldValue(detail[side]);
      if (!name || !visible(detail?.prescription) || !visible(detail?.source) ||
          !["same", "different"].includes(detail.status)) {
        const why = Object.hasOwn(RX_COMPARE_REASONS, detail?.reason) ? RX_COMPARE_REASONS[detail.reason] : "原本を確認";
        uncertainField(`${name || "項目"} 比較不能（${why}）`);
      } else if (detail.status === "different") {
        different.add(pos);
        changed.push(unitKnown ? `${name} 相違（処方: ${value("prescription")} ／ 調剤: ${value("source")}）` :
          name + " 相違（単位を確認）");
      } else {
        same.push(unitKnown ? `${name} 一致（${value("source")}）` : name + " 一致");
      }
    }
    if (changed.length) {
      diffItems.push(el("li", `${matched ? label : "処方" + pos + "行目"}：${changed.join("、")}`));
      const ref = layer ? `手帳 資料ID ${book.read_source_id} 第${book.version}版　` : "手帳の";
      inputRows?.get(pos)?.push(matched ? ref + "調剤" + other + "行目" + (proposed ? "（候補）" : "") + "を確認" :
        "手帳と比較不能（対応不明）");
    }
    if (same.length) sameItems.push(el("li", `${label}：${same.join("、")}`));
  }
  rxDispensingInstructionItems(previewData?.instruction_comparison, diffItems, sameItems);
  for (const row of unmatched) {
    const side = row.source_position != null ? `調剤${row.source_position}行目` : `処方${row.prescription_position}行目`;
    const why = Object.hasOwn(RX_UNMATCHED_REASONS, row.unmatched_reason) ? RX_UNMATCHED_REASONS[row.unmatched_reason] : "対応不明";
    if (row.source_position != null) right.add(row.source_position);
    else {
      left.add(row.prescription_position);
      inputRows?.get(row.prescription_position)?.push("手帳と未照合　" + why);
    }
    diffItems.push(el("li", `${side}：${why}`));
  }
  if (previewData?.more_comparisons) diffItems.push(el("li", "未取得の調剤行があります。"));
  if (diffItems.length) {
    const summary = rxComparisonCounts([["処方の相違", different.size], ["処方の比較不能", uncertain.size],
      ["処方の未照合", left.size], ["調剤の未照合", right.size]]);
    root.append(el("div", null, "rx-reconcile-diffs",
      el("h4", "確認が必要な差分・未照合"), summary ? el("p", summary) : null,
      el("ul", null, "hc-list", ...diffItems)));
  } else if (comparisons.length) {
    root.append(el("p", "確認対象の比較項目に相違はありません。", "hc-quiet"));
  } else {
    root.append(el("p", "比較できる調剤行がありません。", "hc-quiet"));
  }
  if (sameItems.length) {
    root.append(el("details", null, "hc-details",
      el("summary", `一致している項目（${sameItems.length}組）`),
      el("ul", null, "hc-list", ...sameItems)));
  }

  return root;
}

function rxDispensingCompareEditor(previewData, {initialPairs = null, onChange = null} = {}) {
  const rxLines = Array.isArray(previewData?.prescription?.lines) ? previewData.prescription.lines : [];
  const sourceLines = Array.isArray(previewData?.source?.lines) ? previewData.source.lines : [];
  const proposals = Array.isArray(previewData?.proposals) ? previewData.proposals : [];
  const unmatched = Array.isArray(previewData?.unmatched) ? previewData.unmatched : [];
  const differences = el("div", null, "rx-reconcile-results", rxDispensingDifferences(previewData));
  const root = el("div", null, "rx-reconcile-compare", differences);
  // 2. 多対多の行対応選択（左右／狭幅で縦積み）
  const seed = Array.isArray(initialPairs) && initialPairs.length ? initialPairs : [...proposals, ...unmatched];
  const checkedBySource = new Map();
  const sourceUnmatched = new Map();
  const rxUnmatched = new Map();
  for (const line of sourceLines) checkedBySource.set(line.position, new Set());
  for (const row of seed) {
    if (row.source_position != null && row.prescription_position != null) {
      checkedBySource.get(row.source_position)?.add(row.prescription_position);
    } else if (row.source_position != null && row.unmatched_reason) {
      sourceUnmatched.set(row.source_position, row.unmatched_reason);
    } else if (row.prescription_position != null && row.unmatched_reason) {
      rxUnmatched.set(row.prescription_position, row.unmatched_reason);
    }
  }

  const sourceBoxes = new Map();
  const sourceReasonSelects = new Map();
  const rxReasonSelects = new Map();
  const rxStatusLabels = new Map();
  const sourceReasonChoices = [
    ["", "対応先なしの理由を選択"],
    ...["unmatched", "ambiguous", "added", "incomparable", "unlisted", "partial"].map(k => [k, RX_UNMATCHED_REASONS[k]]),
  ];
  const rxReasonChoices = [
    ["", "処方のみの理由を選択"],
    ...["missing", "unmatched", "ambiguous", "incomparable", "unlisted", "partial"].map(k => [k, RX_UNMATCHED_REASONS[k]]),
  ];

  const syncStates = () => {
    const linkedRx = new Map();
    for (const line of rxLines) linkedRx.set(line.position, []);
    for (const line of sourceLines) {
      const pos = line.position;
      const chosen = [...(sourceBoxes.get(pos) || [])].filter(box => box.checked).map(box => Number(box.value));
      for (const rxPos of chosen) linkedRx.get(rxPos)?.push(pos);
      const select = sourceReasonSelects.get(pos);
      if (select) {
        select.disabled = chosen.length > 0;
        if (chosen.length > 0) select.value = "";
      }
    }
    for (const line of rxLines) {
      const pos = line.position;
      const matchedFrom = linkedRx.get(pos) || [];
      const select = rxReasonSelects.get(pos);
      const note = rxStatusLabels.get(pos);
      if (select) {
        select.disabled = matchedFrom.length > 0;
        if (matchedFrom.length > 0) select.value = "";
      }
      if (note) {
        note.textContent = matchedFrom.length ?
          `調剤 ${matchedFrom.join("・")}行目と対応` : "対応する調剤行なし（理由を選択してください）";
      }
    }
  };
  const changePairs = () => {
    syncStates();
    onChange?.();
  };

  const applyProposals = () => {
    const proposedBySource = new Map(sourceLines.map(line => [line.position, new Set()]));
    const propSrcReason = new Map(), propRxReason = new Map();
    for (const p of proposals) proposedBySource.get(p.source_position)?.add(p.prescription_position);
    for (const u of unmatched) {
      if (u.source_position != null) propSrcReason.set(u.source_position, u.unmatched_reason);
      if (u.prescription_position != null) propRxReason.set(u.prescription_position, u.unmatched_reason);
    }
    for (const line of sourceLines) {
      const targets = proposedBySource.get(line.position) || new Set();
      for (const box of sourceBoxes.get(line.position) || []) box.checked = targets.has(Number(box.value));
      const select = sourceReasonSelects.get(line.position);
      if (select) select.value = targets.size ? "" : (propSrcReason.get(line.position) || "");
    }
    for (const line of rxLines) {
      const select = rxReasonSelects.get(line.position);
      if (select) select.value = propRxReason.get(line.position) || "";
    }
    changePairs();
  };

  const guide = el("p", "処方と調剤資料の対応を1行ずつ確認してください。1対多・多対多は複数チェックできます。確定するまで保存しません。", "hc-quiet");
  const columns = el("div", null, "rx-reconcile-columns");

  // 左側：処方行（対応先なしの理由）
  const rxPane = el("section", null, "rx-reconcile-pane", {"aria-label": "処方の行"},
    el("h4", `処方の行（${rxLines.length}行）`));
  for (const line of rxLines) {
    const pos = line.position;
    const status = el("span", "", "hc-quiet");
    const select = pickList(rxReasonChoices);
    select.value = rxUnmatched.get(pos) || "";
    select.name = `rx-unmatched-${pos}`;
    select.setAttribute("aria-label", `処方${pos}行目の対応先なしの理由`);
    select.onchange = () => onChange?.();
    rxStatusLabels.set(pos, status);
    rxReasonSelects.set(pos, select);
    rxPane.append(el("div", null, "rx-reconcile-row",
      el("strong", `処方 ${pos}行目`),
      el("p", rxPrescribedLineText(line)),
      status,
      reviewField("処方のみの理由", select)));
  }

  // 右側：調剤資料行（処方行チェックボックス＋対応先なしの理由）
  const srcPane = el("section", null, "rx-reconcile-pane", {"aria-label": "調剤資料の行"},
    el("h4", `調剤資料の行（${sourceLines.length}行）`));
  for (const line of sourceLines) {
    const pos = line.position;
    const chosen = checkedBySource.get(pos) || new Set();
    const boxes = [];
    const checks = el("div", null, "rx-reconcile-checks", {role: "group", "aria-label": `調剤${pos}行目の対応先処方`});
    for (const rxLine of rxLines) {
      const box = el("input", null, "", {type: "checkbox", value: String(rxLine.position),
        checked: chosen.has(rxLine.position), name: `pair-${pos}-${rxLine.position}`});
      box.onchange = changePairs;
      boxes.push(box);
      checks.append(el("label", null, "rx-reconcile-check", box,
        el("span", `処方${rxLine.position}行目（${rxLine.drug_name || "薬品"}）`)));
    }
    sourceBoxes.set(pos, boxes);
    const select = pickList(sourceReasonChoices);
    select.value = sourceUnmatched.get(pos) || "";
    select.name = `source-unmatched-${pos}`;
    select.setAttribute("aria-label", `調剤${pos}行目の対応先なしの理由`);
    select.onchange = () => onChange?.();
    sourceReasonSelects.set(pos, select);
    srcPane.append(el("div", null, "rx-reconcile-row",
      el("strong", `調剤 ${pos}行目`),
      el("p", rxDispensingLineText(line)),
      checks,
      reviewField("対応先がない場合の理由", select)));
  }

  columns.append(rxPane, srcPane);
  if (proposals.length || unmatched.length) {
    root.append(el("div", null, "hc-inline",
      el("button", "候補の対応を反映", "text-button rx-reconcile-apply-proposals", {type: "button", onclick: applyProposals}),
      guide));
  } else {
    root.append(guide);
  }
  root.append(columns);
  syncStates();

  const collect = () => {
    const pairs = [], errors = [];
    const coveredRx = new Set();
    for (const line of sourceLines) {
      const pos = line.position;
      const chosen = [...(sourceBoxes.get(pos) || [])].filter(b => b.checked).map(b => Number(b.value));
      if (chosen.length) {
        for (const rxPos of chosen) {
          pairs.push({source_position: pos, prescription_position: rxPos});
          coveredRx.add(rxPos);
        }
      } else {
        const reason = sourceReasonSelects.get(pos)?.value || "";
        if (!Object.hasOwn(RX_UNMATCHED_REASONS, reason)) {
          errors.push(`調剤${pos}行目の対応先または対応先なしの理由を選んでください。`);
        } else {
          pairs.push({source_position: pos, unmatched_reason: reason});
        }
      }
    }
    for (const line of rxLines) {
      const pos = line.position;
      if (coveredRx.has(pos)) continue;
      const reason = rxReasonSelects.get(pos)?.value || "";
      if (!Object.hasOwn(RX_UNMATCHED_REASONS, reason)) {
        errors.push(`処方${pos}行目の対応先または処方のみの理由を選んでください。`);
      } else {
        pairs.push({prescription_position: pos, unmatched_reason: reason});
      }
    }
    return {pairs, errors};
  };
  return {node: root, collect, differences};
}

// A link preview pages matched rows, but returns every unmatched reason on the first page.
// The digest covers all pages. Never review a subset or substitute the original proposals.
async function rxReconcileComparison(base, current) {
  const request = body => hcPost("pharmacy/prescription.reconcile-preview", body, {quiet: true});
  const invalid = () => {throw new Error("選んだ対応の比較結果を確認できません。もう一度照合してください。");};
  const preview = await request(base);
  if (!current()) return null;
  if (preview?.action !== "link" || preview.patient_id !== base.patient_id ||
      preview.patient_version !== base.expected_patient_version ||
      preview.prescription?.prescription_id !== base.prescription_id ||
      preview.prescription.version !== base.prescription_version ||
      preview.source?.read_source_id !== (base.read_source_id ?? null) ||
      preview.source.version !== (base.expected_version ?? null) ||
      !Array.isArray(preview.unmatched) || !Array.isArray(preview.comparisons)) invalid();
  if (!base.pairs) return preview;
  if (!/^[0-9a-f]{64}$/.test(preview.digest)) invalid();

  const key = row => JSON.stringify([row.source_position, row.prescription_position, row.unmatched_reason]);
  const remaining = new Set(base.pairs.map(key));
  for (const row of preview.unmatched) {
    if (!row?.unmatched_reason || !remaining.delete(key(row))) invalid();
  }
  const count = remaining.size, comparisons = [];
  let page = preview;
  while (true) {
    if (page?.action !== "link" || page.digest !== preview.digest || page.comparison_count !== count ||
        page.patient_id != null && page.patient_id !== preview.patient_id ||
        page.patient_version != null && page.patient_version !== preview.patient_version ||
        page.prescription && (page.prescription.prescription_id !== base.prescription_id ||
          page.prescription.version !== base.prescription_version) ||
        page.source && (page.source.read_source_id !== preview.source.read_source_id || page.source.version !== preview.source.version) ||
        !Array.isArray(page.comparisons) || (remaining.size && !page.comparisons.length)) invalid();
    for (const row of page.comparisons) {
      const fields = Object.values(row?.fields || {});
      if (!fields.length || fields.some(field => !["same", "different", "unknown"].includes(field?.status)) ||
          !remaining.delete(key(row))) invalid();
      comparisons.push(row);
    }
    if (page.more_comparisons !== (remaining.size > 0)) invalid();
    if (!remaining.size) return {...preview, pairs: base.pairs, comparisons, more_comparisons: false};
    page = await request({...base, offset: comparisons.length, expected_digest: preview.digest});
    if (!current()) return null;
  }
}

// Q18: 既存処方を開く（純粋閲覧）・調剤資料として保留・既存処方へ照合記録・資料履歴からの解除/取消/復元を
// 同じ画面の権限境界の中で実行する。最終確認ダイアログと結果不明時の受付キー保持を必須とする。
function rxReconcileActions({patientId, patientVersion = null, getPatientVersion = null, readId = null,
    patientUnknown = false, source = null, match = null, matches = null, canClinical = null,
    readOnly = false, onDone = null, sourceVersions = null, isCurrent = () => true, owner = null}) {
  const box = el("div", null, "rx-reconcile-actions");
  const controls = el("div", null, "hc-inline rx-reconcile-buttons");
  const workspace = el("div", null, "rx-reconcile-workspace");
  const status = el("p", "", "hc-quiet rx-reconcile-status", {role: "status"});
  const clinicalAllowed = rxCanConfirmDispensing(canClinical);
  const holdAllowed = !readOnly && canWriteNonclinical();
  const scope = careScopeGuard();
  const samePatient = () => scope() && hc.patient === patientId && scopeAllowsPatient(patientId);
  const inScope = () => box.isConnected && !document.hidden && isCurrent() && samePatient();
  const active = () => inScope() && rxShown(box) && !(source && sourceVersions?.newer(source));
  const checks = sectionRuntime({turn: 0}, "turn");

  let busy = false, pending = null, writing = false, reviewNote = null;
  const resendBtn = el("button", "同じ受付番号で再送", "button button-primary rx-reconcile-resend", {type: "button", hidden: true});
  const confirmPatient = patientUnknown ? el("input", null, "", {type: "checkbox", name: "patient_confirmed"}) : null;

  const lockedControls = new Set();
  const setBusy = flag => {
    busy = flag;
    if (busy || pending) {
      for (const ctrl of box.querySelectorAll("button, select, input")) {
        if (!ctrl.disabled) lockedControls.add(ctrl);
        ctrl.disabled = true;
      }
    } else {
      // A matched row's reason selector was already disabled before the request.
      for (const ctrl of lockedControls) ctrl.disabled = false;
      lockedControls.clear();
    }
    resendBtn.disabled = busy;
  };

  const resolvePatientVersion = async () => {
    if (typeof getPatientVersion === "function") return await getPatientVersion();
    if (Number.isSafeInteger(patientVersion) && patientVersion > 0) return patientVersion;
    const data = await api("hc/patient", {patient: patientId});
    const person = data?.patient;
    if (!person || person.patient_id !== patientId || !Number.isSafeInteger(person.version) || person.version < 1) {
      throw new Error("患者情報を確認できません。画面を更新してください。");
    }
    return person.version;
  };

  const basePayload = (action, version, extra = {}) => {
    const body = {patient_id: patientId, expected_patient_version: version, action, ...extra};
    if (readId) {
      body.read_id = readId;
      if (patientUnknown) body.patient_confirmed = true;
    } else if (source) {
      body.read_source_id = source.read_source_id;
      body.expected_version = source.version;
    }
    return body;
  };

  const actionResultMessage = action => action === "hold"
    ? "調剤資料として保留しました（処方 +0 ／ 調剤作業 +0 ／ 調剤資料 +1）。"
    : action === "link"
      ? `既存の処方へ調剤資料を関連付けました（処方 +0 ／ 調剤作業 +0 ／ 調剤資料 ${readId ? "+1" : "+0"}）。`
      : action === "unlink" ? "調剤資料の関連付けを解除しました（処方 +0 ／ 調剤作業 +0）。"
      : action === "void" ? "調剤資料を取り消しました（処方 +0 ／ 調剤作業 +0）。"
      : "調剤資料を復元しました（処方 +0 ／ 調剤作業 +0）。";

  // Leaving the queue cancels the check even if the same selection is visible
  // again when it answers. A submitted write still owns its receipt and key.
  box.pauseCheck = () => {
    if (writing || pending) return;
    checks.cancel();
    const dialog = reviewNote?.closest("dialog");
    if (dialog?.open) dialog.close();
    if (busy) {
      setBusy(false);
      status.textContent = "";
    }
  };
  // Retire the comparison, never the outcome or the original request key of a submitted write.
  box.retire = () => {
    if (!writing && !pending) {
      const reviewing = reviewNote?.closest("dialog")?.open;
      box.pauseCheck();
      return {reviewing};
    }
    box.replaceChildren(resendBtn, status);
    return {write: box};
  };
  const commit = async (action, payload, at) => {
    // The panel's permission was captured when it opened. Check again on both submit and resend.
    if (action === "link" && !rxCanConfirmDispensing()) {
      status.textContent = pending ? "記録結果が不明です。再送には薬剤師の確定権限が必要です。調剤資料履歴を確認してください。" :
        "薬剤師の資格と確定権限を確認できないため、送信していません。操作者を確認してください。";
      return;
    }
    writing = true;
    setBusy(true);
    status.textContent = "記録しています…";
    const change = source && sourceVersions?.beginChange(payload);
    try {
      const saved = await hcPost("pharmacy/prescription.reconcile", payload, {
        quiet: true,
        verify: reply => Boolean(reply?.record && reply.record.patient_id === patientId &&
          Number.isSafeInteger(reply.record.read_source_id) && Number.isSafeInteger(reply.record.version)),
      });
      // The history may have closed while the confirmed write was in flight.
      if (change && samePatient()) change.confirm(saved.record);
      if (!inScope()) return;
      pending = null;
      resendBtn.hidden = true;
      workspace.replaceChildren();
      status.textContent = actionResultMessage(action);
      setBusy(false);
      onDone?.(saved.record, action);
    } catch (error) {
      if (!inScope()) return;
      if (error?.requestKeyUnused) {
        pending = null;
        resendBtn.hidden = true;
        status.textContent = error.message || "内容または状態が変わったため記録していません。確認し直してください。";
        setBusy(false);
        return;
      }
      if (pending || ["outcome_unknown", "storage_unavailable", "access_log_unavailable"].includes(error?.code)) {
        pending = {action, payload, at};
        if (["outcome_unknown", "storage_unavailable", "access_log_unavailable"].includes(error?.code)) {
          resendBtn.hidden = false;
          status.textContent = "記録結果が不明です。新規に送信し直さず、通信回復後に「同じ受付番号で再送」を押すか調剤資料履歴を確認してください。";
        } else {
          resendBtn.hidden = true;
          status.textContent = "記録結果が不明なまま再送できなくなりました。調剤資料履歴で最新の状態を確認してください。";
        }
        setBusy(false);
        return;
      }
      status.textContent = error?.message || "操作を完了できませんでした。最新の状態を確認してください。";
      setBusy(false);
    } finally {
      writing = false;
      change?.finish();
    }
  };

  resendBtn.onclick = async () => {
    if (busy || resendBtn.hidden || !pending || !inScope()) return;
    const elapsed = Date.now() - pending.at;
    if (elapsed < 0 || elapsed > RESEND_WINDOW_MS) {
      resendBtn.hidden = true;
      status.textContent = "再送できる時間を過ぎました。新規に送信せず、調剤資料履歴で最新の状態を確認してください。";
      return;
    }
    return commit(pending.action, pending.payload, pending.at);
  };

  const confirmAndSubmit = async ({action, base, preview, title, fields, description, accept, current, extraControls = []}) => {
    if (!preview?.digest) {
      status.textContent = "確認ダイジェストを取得できませんでした。内容を見直してください。";
      return;
    }
    const note = el("p", description);
    reviewNote = note;
    const accepted = await reviewAction({
      title, fields: [rxPatient(patientId), ...fields], controls: [note, ...extraControls], accept,
      owner: owner || box,
    });
    if (reviewNote === note) reviewNote = null;
    if (!accepted || !current()) return;
    const uuid = newRequestKey();
    if (!uuid) {
      status.textContent = "この端末では安全な受付番号を発行できないため記録できません。";
      return;
    }
    const at = Date.now();
    const payload = {...base, expected_digest: preview.digest, request_key: `${at}-${uuid}`};
    return commit(action, payload, at);
  };

  const startHold = async () => {
    if (busy || pending || !active() || !readId || !holdAllowed) return;
    if (patientUnknown && !confirmPatient?.checked) {
      status.textContent = "患者情報が未照合です。原本で本人を確認したうえでチェックを入れてください。";
      confirmPatient?.focus();
      return;
    }
    const current = checks.follow(active);
    setBusy(true);
    status.textContent = "保留内容を確認しています…";
    try {
      const version = await resolvePatientVersion();
      if (!current()) return;
      const base = basePayload("hold", version);
      const preview = await hcPost("pharmacy/prescription.reconcile-preview", base, {quiet: true});
      if (!current()) return;
      setBusy(false);
      status.textContent = "";
      const src = preview.source || {};
      const lines = Array.isArray(src.lines) ? src.lines : [];
      const lineList = el("ul", null, "hc-list", ...lines.map(ln => el("li", `${ln.position}行目：${rxDispensingLineText(ln)}`)));
      await confirmAndSubmit({
        action: "hold", base, preview, current,
        title: "調剤資料として保留しますか？",
        fields: [
          ["目的", "調剤資料として保留"],
          ["増える件数", "処方 +0 ／ 調剤作業 +0 ／ 調剤資料 +1"],
          ["調剤日", src.dispensed_on ? dayLabel(src.dispensed_on) : "不明"],
          ["処方元", rxSourceName(src)],
          ["本人確認", patientUnknown ? "原本で本人確認済み" : "コードの患者情報と一致"],
          ["薬品数", `${lines.length}行`],
        ],
        description: "処方の新規登録や調剤作業は増えません。あとから既存処方へ照合するか、新規処方と結び付けられます。",
        accept: "調剤資料として保留",
        extraControls: [lineList],
      });
    } catch (error) {
      if (!current()) return;
      status.textContent = error?.message || "保留の確認に失敗しました。";
      setBusy(false);
    }
  };

  // 既存処方への照合（左右比較＋多対多行対応選択 → 確定 preview → 最終確認ダイアログ → 確定送信）
  const prescriptionMatches = (Array.isArray(matches) ? matches : match ? [match] : [])
    .filter(item => item && item.kind === "prescription" && Number.isSafeInteger(item.id) && Number.isSafeInteger(item.version));
  let picker = null;
  const resetLink = () => {
    box.pauseCheck();
    workspace.replaceChildren();
    status.textContent = "";
  };

  // A superseded check owns nothing. A check that still owns the editor but lost
  // its patient edition or authority must release the controls and retire its results.
  const linkCheck = selected => {
    const owns = checks.follow(() => box.isConnected), seen = rxPatientEdition(patientId);
    let version;
    const allowed = () => samePatient() && rxCanConfirmDispensing() && rxEqual(seen, rxPatientEdition(patientId)) &&
      (version === undefined || seen[0] == null || version === seen[0]);
    const current = () => owns() && selected() && allowed();
    const compare = async (target, pairs) => {
      if (!current()) return null;
      version = await resolvePatientVersion();
      if (!current()) return null;
      const base = basePayload("link", version, {prescription_id: target.id, prescription_version: target.version,
        ...(pairs ? {pairs} : {})});
      const preview = await rxReconcileComparison(base, current);
      return preview && {base, preview};
    };
    const finish = () => {
      if (!owns() || pending) return false;
      // After a submitted write, commit owns the outcome message and any resend.
      if (busy && !allowed()) {
        workspace.querySelector(".rx-reconcile-results")?.replaceChildren();
        status.textContent = "薬剤師の資格と確定権限、患者情報を確認して、もう一度照合してください。";
      }
      setBusy(false);
      return selected();
    };
    return {current, compare, finish};
  };

  const openLinkEditor = async target => {
    if (busy || pending || !active() || !clinicalAllowed || !target) return;
    if (readId && patientUnknown && !confirmPatient?.checked) {
      status.textContent = "患者情報が未照合です。原本で本人を確認したうえでチェックを入れてください。";
      confirmPatient?.focus();
      return;
    }
    const selected = () => active() && (!picker || prescriptionMatches[Number(picker.value)] === target) &&
      (!readId || !patientUnknown || confirmPatient.checked);
    const opening = linkCheck(selected);
    setBusy(true);
    status.textContent = "既存処方との比較を読み込んでいます…";
    try {
      const result = await opening.compare(target);
      if (!result || !opening.current()) return;
      status.textContent = "";
      const issueNote = el("p", "", "hc-caution", {role: "alert"});
      const editing = () => selected() && workspace.querySelector(".rx-reconcile-compare") === editor.node;
      const changed = () => {
        if (!editing()) return;
        box.pauseCheck();
        issueNote.textContent = "";
        status.textContent = "";
        editor.differences.replaceChildren(el("p", "対応を変更しました。記録前にもう一度照合します。", "hc-quiet"));
      };
      const editor = rxDispensingCompareEditor(result.preview, {initialPairs: target.pairs, onChange: changed});
      const confirmBtn = el("button", "この対応を確認して記録へ", "button button-primary rx-reconcile-link-confirm", {
        type: "button",
        onclick: async () => {
          if (busy || pending || !editing()) return;
          const {pairs, errors} = editor.collect();
          editor.differences.replaceChildren();
          if (errors.length || !pairs.length) {
            issueNote.textContent = errors[0] || "照合する行を確認してください。";
            return;
          }
          const selection = JSON.stringify(pairs);
          const check = linkCheck(() => editing() && JSON.stringify(editor.collect().pairs) === selection);
          issueNote.textContent = "";
          setBusy(true);
          status.textContent = "確定内容を確認しています…";
          try {
            const result = await check.compare(target, pairs);
            if (!result || !check.current()) return;
            const {base, preview: finalPreview} = result;
            status.textContent = "";
            editor.differences.replaceChildren(rxDispensingDifferences(finalPreview));
            const matched = pairs.filter(p => !p.unmatched_reason);
            const pairSummary = el("ul", null, "hc-list", ...matched.map(p => el("li",
              `調剤${p.source_position}行目 ↔ 処方${p.prescription_position}行目`)));
            await confirmAndSubmit({
              action: "link", base, preview: finalPreview,
              title: "既存処方へ調剤資料を関連付けますか？",
              fields: [
                ["目的", "既存処方へ調剤資料を関連付け"],
                ["増える件数", readId
                  ? "処方 +0 ／ 調剤作業 +0 ／ 調剤資料 +1"
                  : "処方 +0 ／ 調剤作業 +0 ／ 調剤資料 +0（既存資料の版を更新）"],
                ["関連先の処方", `処方ID ${target.id}・第${target.version}版（交付日 ${target.issued_on ? dayLabel(target.issued_on) : "不明"}）`],
                ["対応件数", `${pairs.length}件`],
              ],
              description: "処方の内容や調剤作業は変更・追加しません。関連付け後も履歴から解除・確認できます。",
              accept: "この内容で関連付ける",
              extraControls: [rxDispensingDifferences(finalPreview), ...(matched.length ? [pairSummary] : [])], current: check.current,
            });
          } catch (error) {
            if (!check.current()) return;
            status.textContent = error?.message || "照合の確認に失敗しました。";
          } finally {
            // A longer comparison may have pushed the opener below the viewport.
            if (check.finish() && document.activeElement === document.body) confirmBtn.focus();
          }
        },
      });
      const cancelBtn = el("button", "比較を閉じる", "text-button", {type: "button", onclick: () => {
        if (!busy && !pending) resetLink();
      }});
      workspace.replaceChildren(
        el("div", null, "rx-reconcile-panel",
          el("h3", `処方ID ${target.id}（交付日 ${target.issued_on ? dayLabel(target.issued_on) : "不明"}）との照合`),
          editor.node, issueNote,
          el("div", null, "hc-inline", confirmBtn, cancelBtn)));
      if (target.pairs?.length) changed();
    } catch (error) {
      if (!opening.current()) return;
      status.textContent = error?.message || "比較を読み込めませんでした。";
    } finally {
      opening.finish();
    }
  };

  // 解除・取消・復元（理由選択 UI 必須・ハードコードなし）
  const openReasonAction = (action, label) => {
    if (busy || pending || !active() || !clinicalAllowed || !source) return;
    const reasons = RX_RECONCILE_REASONS[action] || {};
    const select = pickList([["", "理由を選択してください"], ...Object.entries(reasons)]);
    select.name = `reconcile-${action}-reason`;
    select.required = true;
    const warn = el("p", "", "hc-caution", {role: "alert"});
    const go = el("button", `${label}の内容を確認`, "button button-primary rx-reconcile-reason-submit", {
      type: "button",
      onclick: async () => {
        if (busy || pending || !active()) return;
        const reason = select.value;
        if (!Object.hasOwn(reasons, reason)) {
          warn.textContent = "理由を選択してください。";
          select.focus();
          return;
        }
        warn.textContent = "";
        const current = checks.follow(active);
        setBusy(true);
        status.textContent = "確認しています…";
        try {
          const version = await resolvePatientVersion();
          if (!current()) return;
          const base = basePayload(action, version, {reason});
          const preview = await hcPost("pharmacy/prescription.reconcile-preview", base, {quiet: true});
          if (!current()) return;
          setBusy(false);
          status.textContent = "";
          await confirmAndSubmit({
            action, base, preview, current,
            title: `${label}を実行しますか？`,
            fields: [
              ["目的", label],
              ["増える件数", "処方 +0 ／ 調剤作業 +0 ／ 調剤資料 +0（履歴に版を追加）"],
              ["対象資料", `調剤資料ID ${source.read_source_id}・第${source.version}版（調剤日 ${source.dispensed_on ? dayLabel(source.dispensed_on) : "不明"}）`],
              ["理由", reasons[reason]],
            ],
            description: action === "void"
              ? "取り消しても履歴は削除されず、誤って取り消した場合は履歴から復元できます。"
              : action === "unlink"
                ? "関連付けを解除して未照合（保留）に戻します。処方自体は変更されません。"
                : "取り消した調剤資料を未照合（保留）の状態へ戻します。",
            accept: label,
          });
        } catch (error) {
          if (!current()) return;
          status.textContent = error?.message || "確認に失敗しました。";
          setBusy(false);
        }
      },
    });
    const cancel = el("button", "やめる", "text-button", {type: "button", onclick: () => {
      if (!busy && !pending) workspace.replaceChildren();
    }});
    workspace.replaceChildren(
      el("div", null, "rx-reconcile-reason-box",
        reviewField(`${label}の理由（必須）`, select), warn,
        el("div", null, "hc-inline", go, cancel)));
    select.focus();
  };

  if (confirmPatient && (holdAllowed || clinicalAllowed)) {
    confirmPatient.onchange = resetLink;
    box.append(el("label", null, "rx-reconcile-patient-confirm", confirmPatient,
      el("span", "患者情報が未照合のため、原本で本人であることを確認しました")));
  }

  if (readId) {
    if (holdAllowed) {
      controls.append(el("button", "調剤資料として保留", "button rx-reconcile-hold", {type: "button", onclick: startHold}));
    } else {
      status.textContent = "表示限定のため、画面を離れると読み取った内容は消えます（保存されません）。";
    }
  }

  if (clinicalAllowed && prescriptionMatches.length === 1) {
    controls.append(el("button", "この処方と照合して記録", "button rx-reconcile-link", {
      type: "button", onclick: () => openLinkEditor(prescriptionMatches[0]),
    }));
  } else if (clinicalAllowed && prescriptionMatches.length > 1) {
    picker = pickList(prescriptionMatches.map((m, i) => [String(i),
      `処方ID ${m.id}（交付日 ${dayLabel(m.issued_on)}・${rxSourceName(m)}）`]), "0");
    picker.onchange = resetLink;
    picker.setAttribute("aria-label", "照合先の既存処方");
    controls.append(picker, el("button", "選んだ処方と照合して記録", "button rx-reconcile-link", {
      type: "button",
      onclick: () => openLinkEditor(prescriptionMatches[Number(picker.value)] || prescriptionMatches[0]),
    }));
  }

  if (clinicalAllowed && source) {
    if (source.state === "linked") {
      controls.append(el("button", "関連を解除", "text-button rx-reconcile-unlink", {
        type: "button", onclick: () => openReasonAction("unlink", "関連を解除"),
      }));
    }
    if (source.state !== "voided") {
      controls.append(el("button", "資料を取り消す", "text-button rx-reconcile-void", {
        type: "button", onclick: () => openReasonAction("void", "資料を取り消す"),
      }));
    } else {
      controls.append(el("button", "資料を復元", "text-button rx-reconcile-restore", {
        type: "button", onclick: () => openReasonAction("restore", "資料を復元"),
      }));
    }
  } else if (source && !clinicalAllowed) {
    box.append(el("p", "関連付け・解除・取消・復元は薬剤師が常駐モードで行います。", "hc-quiet"));
  }

  if (controls.children.length) box.append(controls);
  box.append(resendBtn, workspace, status);
  return box;
}

// Q18: 患者別の調剤資料履歴パネル（読取停止中でも既存履歴の参照と権限付き解除/取消/復元が可能）。
function rxDispensingSourcesPanel({patientId, patientVersion = null, getPatientVersion = null,
    canClinical = null, isCurrent = () => true, onChanged = null, sourceVersions = null, openPrescription = null}) {
  const root = el("section", null, "rx-dispensing-sources", {"aria-label": "調剤資料履歴"});
  const clinicalAllowed = rxCanConfirmDispensing(canClinical);
  const scope = careScopeGuard();
  const active = () => root.isConnected && !document.hidden && isCurrent() && scope() &&
    hc.patient === patientId && scopeAllowsPatient(patientId);
  const reads = sectionRuntime({turn: 0}, "turn");
  const head = el("div", null, "hc-inline", el("h3", "調剤資料履歴"));
  const reloadBtn = el("button", "履歴を更新", "text-button", {type: "button"});
  head.append(reloadBtn);
  const body = el("div", null, "rx-dispensing-sources-list");
  root.append(head, body);

  let items = [], revision = null, more = false;

  const openDetail = (item, host, trigger, updateSummary) => {
    const detailRuntime = sectionRuntime({turn: 0}, "turn");
    const retire = () => {
      detailRuntime.cancel();
      const focused = host.contains(document.activeElement);
      const {write, reviewing} = host.querySelector(".rx-reconcile-actions")?.retire() || {};
      host.replaceChildren(write || readProblem("調剤資料が更新されました。最新の内容を確認してください。", null, loadDetail, active));
      if ((focused || reviewing) && active()) (write ? trigger : host.querySelector("button")).focus();
    };
    const loadDetail = async () => {
      if (!active()) return;
      const {signal, current: fresh} = detailRuntime.begin(() => active() && host.isConnected && !host.hidden);
      host.replaceChildren(el("p", "調剤資料の詳細を読み込んでいます…", "hc-quiet", {role: "status"}));
      try {
        const detailData = await api("hc/pharmacy/dispensing-sources", {patient: patientId, id: item.read_source_id}, {signal});
        if (!fresh()) return;
        const record = detailData?.record;
        if (!record || record.read_source_id !== item.read_source_id || record.patient_id !== patientId ||
            !Number.isSafeInteger(record.version) || record.version < 1) {
          host.replaceChildren(readProblem("調剤資料の詳細を照合できませんでした。", null, loadDetail, active));
          return;
        }
        if (sourceVersions?.newer(record)) return retire();
        // Update this row first so its own fresh detail is not retired by the broadcast.
        // A corrected prescription can invalidate a link without changing the source's version.
        updateSummary(record);
        sourceVersions?.observe([record]);
        const detail = el("div", null, "rx-dispensing-detail");
        const lines = Array.isArray(record.lines) ? record.lines : [];
        detail.append(
          el("h4", `原本の調剤内容（${lines.length}行）`),
          el("ul", null, "hc-list", ...lines.map(ln => el("li", `${ln.position}行目：${rxDispensingLineText(ln)}`))));

        const versions = Array.isArray(record.versions) ? record.versions : [];
        const historyList = el("ol", null, "hc-list");
        for (const ver of versions) {
          const pastLink = ver.state === "linked" && (record.state !== "linked" || ver.version !== record.version);
          const stateText = pastLink ? "当時の照合先" : RX_DISPENSING_STATES[ver.state] || ver.state;
          const reasonText = RX_DISPENSING_AUDIT_REASONS[ver.reason] || ver.reason || "";
          const rxRef = ver.prescription_id ? `処方ID ${ver.prescription_id}（第${ver.prescription_version}版）` : "";
          const actorName = ver.actor_staff_id ? staffLabel(ver.actor_staff_id) : "";
          const parts = [`第${ver.version}版`, stateText, rxRef, reasonText, actorName].filter(Boolean);
          const li = el("li", parts.join(" ／ "));
          if (ver.state === "linked" && !pastLink && record.dispensed_on === item.dispensed_on &&
              [record.read_source_id, ver.version, ver.prescription_id, ver.prescription_version]
                .every(n => Number.isSafeInteger(n) && n > 0)) {
            const viewBtn = el("button", "関連先の処方を見る", "text-button", {
              type: "button",
              onclick: () => {
                if (!valid()) return;
                if (typeof openPrescription === "function") openPrescription(ver.prescription_id, ver.prescription_version);
                else {
                  const target = {id: ver.prescription_id, version: ver.prescription_version};
                  rxMatchDialog(patientId, {target, source: record, sourceVersions}, viewBtn, valid);
                }
              },
            });
            const valid = rxMatchScope(patientId, viewBtn, fresh);
            li.append(" ", viewBtn);
          }
          historyList.append(li);
        }
        detail.append(el("h4", `版の履歴（${versions.length}件）`), historyList);

        let rxListData;
        if (clinicalAllowed && (record.state === "pending" || record.state === "stale")) {
          rxListData = await api("hc/pharmacy/prescriptions", {patient: patientId}, {signal}).catch(() => null);
          if (!fresh()) return;
          // A linked edition in this list can retire the detail being opened.
          for (const rx of rxListData?.items || []) if (rx) sourceVersions?.observePrescription(rx);
          if (!fresh()) return;
          if (!rxListData) detail.append(readProblem("照合先の処方を読み込めませんでした。", null, loadDetail, fresh));
        }
        const rxCandidates = (rxListData?.items || [])
          .filter(rx => rx && rx.patient_id === patientId && rx.voided_at === null && rx.issued_on <= record.dispensed_on)
          .map(rx => ({kind: "prescription", id: rx.prescription_id, version: rx.version,
            date_basis: "issued", issued_on: rx.issued_on, dispensed_on: rx.dispensed_on ?? null,
            institution: rx.institution || "", department: rx.department || ""}));
        detail.append(rxReconcileActions({
          patientId, patientVersion, getPatientVersion, source: record, sourceVersions,
          matches: rxCandidates,
          canClinical: clinicalAllowed, isCurrent: active, owner: detail,
          onDone: (saved, action) => {
            onChanged?.(saved, action);
            load(0);
          },
        }));
        host.replaceChildren(detail);
      } catch {
        if (fresh()) host.replaceChildren(readProblem("調剤資料の詳細を読み込めませんでした。", null, loadDetail, active));
      }
    };
    loadDetail();
    return {cancel: detailRuntime.cancel, retire};
  };

  const render = () => {
    body.replaceChildren();
    if (!items.length) {
      body.append(el("p", "保存済みの調剤資料はありません。", "hc-quiet"));
      return;
    }
    const list = el("ol", null, "rx-dispensing-items");
    for (const [index, item] of items.entries()) {
      const badge = el("span", null, "", {role: "status"}), summary = el("strong");
      const updateSummary = ({state, version}) => {
        items[index] = {...item, state, version};
        const tone = state === "stale" ? "warn" : state === "linked" ? "done" :
          state === "voided" ? "cancelled" : "info";
        badge.className = `chip chip-${tone}`;
        badge.textContent = RX_DISPENSING_STATES[state] || state;
        summary.textContent = `${dayLabel(item.dispensed_on)}　${rxSourceName({
          institution: item.source_institution, department: item.source_department,
        })}　調剤資料ID ${item.read_source_id}・第${version}版`;
      };
      updateSummary(sourceVersions?.newer(item) || item);
      const detailHost = el("div", null, "rx-dispensing-item-detail", {hidden: true});
      const toggle = el("button", "詳細・履歴を開く", "text-button rx-dispensing-open", {
        type: "button", "aria-expanded": "false",
      });
      let opened;
      toggle.onclick = () => {
        if (!active()) return;
        const opening = detailHost.hidden;
        detailHost.hidden = !opening;
        toggle.setAttribute("aria-expanded", String(opening));
        toggle.textContent = opening ? "詳細・履歴を閉じる" : "詳細・履歴を開く";
        if (opening) opened = openDetail(item, detailHost, toggle, updateSummary);
        else {
          opened?.cancel();
          detailHost.querySelector(".rx-reconcile-actions")?.pauseCheck();
          opened = null;
          detailHost.replaceChildren();
        }
      };
      const row = el("li", null, "rx-dispensing-item", el("div", null, "hc-inline", badge, summary, toggle), detailHost);
      row.refreshDispensing = () => {
        const next = sourceVersions?.newer(items[index]);
        if (!next) return;
        updateSummary(next);
        opened?.retire();
      };
      list.append(row);
    }
    body.append(list);
    if (more) {
      body.append(el("button", "さらに調剤資料を表示", "text-button", {
        type: "button", onclick: () => load(items.length),
      }));
    }
  };

  const load = async (offset = 0) => {
    if (!active()) return;
    const {signal, current: fresh} = reads.begin(active);
    if (offset === 0) body.replaceChildren(el("p", "調剤資料履歴を読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const params = offset > 0 && revision ? {patient: patientId, offset, revision} : {patient: patientId};
      const data = await api("hc/pharmacy/dispensing-sources", params, {signal});
      if (!fresh()) return;
      const next = Array.isArray(data?.items) ? data.items : [];
      sourceVersions?.observe(next);
      items = offset === 0 ? next : [...items, ...next];
      revision = data?.revision || null;
      more = Boolean(data?.more);
      render();
    } catch {
      if (fresh()) body.replaceChildren(readProblem("調剤資料履歴を読み込めませんでした。", null, () => load(0), active));
    }
  };

  reloadBtn.onclick = () => load(0);
  root.reload = () => load(0);
  // The caller mounts this panel synchronously. Wait for its connection before applying the scope guard.
  Promise.resolve().then(root.reload);
  return root;
}
