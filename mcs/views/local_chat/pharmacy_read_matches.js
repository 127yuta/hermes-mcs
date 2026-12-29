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
    later_dispensed: "紙の交付後に同じ処方元の手帳から登録",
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
  const kind = match.kind === "dispensing" ? "調剤資料" : match.read_source_kind === "techo" ? "手帳から登録した処方" : "処方";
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

function rxMatchButton(patientId, data, current, patientCaution) {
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
    const comparison = {matches, more: next?.more_matches, reading: Boolean(next?.record), patientCaution,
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

function rxMatchDialog(patientId, {matches = [], more, reading, issued, target, onMismatch, source, patientCaution}, trigger, valid) {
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
    const heading = el("h3", "処方ID " + match.id + (source ? "" : "　" + rxSourceName(match)), "lookup-name");
    const view = el("div");
    const load = async () => {
      if (!active() || detail.hidden) return;
      const {signal, current: fresh} = reads.begin(active);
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
          heading.textContent = "処方ID " + match.id + "　" + rxSourceName(rx);
          if (rx.version !== match.version) heading.append(el("small",
            `現在の処方は第${rx.version}版（照合時は第${match.version}版）`, "hc-quiet"));
        }
        view.replaceChildren(rxReadView(rx, {cautionNode: patientCaution?.(signal)}));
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
  dialog.onclose = () => {
    watch?.disconnect();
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

function rxCanConfirmDispensing(explicit = null) {
  if (typeof explicit === "boolean") return explicit;
  const staff = hc.staff.find(row => row.staff_id === hc.actor);
  return canConfirmClinical() && Boolean(staff?.active && staff.qualifications?.includes("pharmacy.pharmacist"));
}

function rxDispensingLineText(line) {
  if (!line) return "記載なし";
  const amount = line.amount ? `${line.amount}${line.unit || ""}` : "";
  const qty = line.quantity ? `${line.quantity}${line.quantity_unit || ""}` : "";
  const unknown = Array.isArray(line.unknown_reasons) && line.unknown_reasons.length ?
    `未確認(${line.unknown_reasons.join("・")})` : "";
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
function rxDispensingDifferences(previewData) {
  const unmatched = Array.isArray(previewData?.unmatched) ? previewData.unmatched : [];
  const comparisons = Array.isArray(previewData?.comparisons) ? previewData.comparisons : [];
  const root = el("div");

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
    for (const [key, detail] of Object.entries(fields)) {
      const name = RX_COMPARE_FIELDS[key] || key;
      if (detail?.status === "different") {
        changed.push(`${name} 相違（処方: ${rxFormatFieldValue(detail.prescription)} ／ 調剤: ${rxFormatFieldValue(detail.source)}）`);
      } else if (detail?.status === "unknown") {
        const why = RX_COMPARE_REASONS[detail.reason] || detail.reason || "比較不能";
        changed.push(`${name} 比較不能（${why}）`);
      } else if (detail?.status === "same") {
        same.push(`${name} 一致（${rxFormatFieldValue(detail.source)}）`);
      }
    }
    if (changed.length) diffItems.push(el("li", `${label}：${changed.join("、")}`));
    if (same.length) sameItems.push(el("li", `${label}：${same.join("、")}`));
  }
  rxDispensingInstructionItems(previewData?.instruction_comparison, diffItems, sameItems);
  for (const row of unmatched) {
    const side = row.source_position != null ? `調剤${row.source_position}行目` : `処方${row.prescription_position}行目`;
    const why = RX_UNMATCHED_REASONS[row.unmatched_reason] || row.unmatched_reason || "対応先なし";
    diffItems.push(el("li", `${side}：${why}`));
  }
  if (diffItems.length) {
    root.append(el("div", null, "rx-reconcile-diffs",
      el("h4", `確認が必要な差分・未照合（${diffItems.length}件）`),
      el("ul", null, "hc-list", ...diffItems)));
  } else if (comparisons.length) {
    root.append(el("p", "確認対象の比較項目に相違はありません。", "hc-quiet"));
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
  const differences = el("div", null, "", rxDispensingDifferences(previewData));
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
        !Array.isArray(page.comparisons) || (remaining.size && !page.comparisons.length)) invalid();
    for (const row of page.comparisons) {
      const fields = Object.values(row?.fields || {});
      if (!fields.length || fields.some(field => !["same", "different", "unknown"].includes(field?.status)) ||
          !remaining.delete(key(row))) invalid();
      comparisons.push(row);
    }
    if (page.more_comparisons !== (remaining.size > 0)) invalid();
    if (!remaining.size) return {...preview, comparisons, more_comparisons: false};
    page = await request({...base, offset: comparisons.length, expected_digest: preview.digest});
    if (!current()) return null;
  }
}

// Q18: 既存処方を開く（純粋閲覧）・調剤資料として保留・既存処方へ照合記録・資料履歴からの解除/取消/復元を
// 同じ画面の権限境界の中で実行する。最終確認ダイアログと結果不明時の受付キー保持を必須とする。
function rxReconcileActions({patientId, patientVersion = null, getPatientVersion = null, readId = null,
    patientUnknown = false, source = null, match = null, matches = null, canClinical = null,
    readOnly = false, onDone = null, isCurrent = () => true, owner = null}) {
  const box = el("div", null, "rx-reconcile-actions");
  const controls = el("div", null, "hc-inline rx-reconcile-buttons");
  const workspace = el("div", null, "rx-reconcile-workspace");
  const status = el("p", "", "hc-quiet rx-reconcile-status", {role: "status"});
  const clinicalAllowed = rxCanConfirmDispensing(canClinical);
  const holdAllowed = !readOnly && canWriteNonclinical();
  const scope = careScopeGuard();
  const startedActor = hc.actor;
  const active = () => box.isConnected && !document.hidden && isCurrent() && scope() &&
    hc.patient === patientId && hc.actor === startedActor && scopeAllowsPatient(patientId);

  let busy = false, pending = null;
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

  const commit = async (action, payload, at) => {
    setBusy(true);
    status.textContent = "記録しています…";
    try {
      const saved = await hcPost("pharmacy/prescription.reconcile", payload, {
        quiet: true,
        verify: reply => Boolean(reply?.record && reply.record.patient_id === patientId &&
          Number.isSafeInteger(reply.record.read_source_id) && Number.isSafeInteger(reply.record.version)),
      });
      if (!active()) return;
      pending = null;
      resendBtn.hidden = true;
      workspace.replaceChildren();
      status.textContent = actionResultMessage(action);
      setBusy(false);
      onDone?.(saved.record, action);
    } catch (error) {
      if (!active()) return;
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
    }
  };

  resendBtn.onclick = async () => {
    if (busy || resendBtn.hidden || !pending || !active()) return;
    const elapsed = Date.now() - pending.at;
    if (elapsed < 0 || elapsed > RESEND_WINDOW_MS) {
      resendBtn.hidden = true;
      status.textContent = "再送できる時間を過ぎました。新規に送信せず、調剤資料履歴で最新の状態を確認してください。";
      return;
    }
    return commit(pending.action, pending.payload, pending.at);
  };

  const confirmAndSubmit = async ({action, base, preview, title, fields, description, accept, extraControls = [],
      current = active}) => {
    if (!preview?.digest) {
      status.textContent = "確認ダイジェストを取得できませんでした。内容を見直してください。";
      return;
    }
    const accepted = await reviewAction({
      title, fields: [rxPatient(patientId), ...fields], description, controls: extraControls, accept,
      owner: owner || box,
    });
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
    setBusy(true);
    status.textContent = "保留内容を確認しています…";
    try {
      const version = await resolvePatientVersion();
      if (!active()) return;
      const base = basePayload("hold", version);
      const preview = await hcPost("pharmacy/prescription.reconcile-preview", base, {quiet: true});
      if (!active()) return;
      setBusy(false);
      status.textContent = "";
      const src = preview.source || {};
      const lines = Array.isArray(src.lines) ? src.lines : [];
      const lineList = el("ul", null, "hc-list", ...lines.map(ln => el("li", `${ln.position}行目：${rxDispensingLineText(ln)}`)));
      await confirmAndSubmit({
        action: "hold", base, preview,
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
      if (!active()) return;
      status.textContent = error?.message || "保留の確認に失敗しました。";
      setBusy(false);
    }
  };

  // 既存処方への照合（左右比較＋多対多行対応選択 → 確定 preview → 最終確認ダイアログ → 確定送信）
  const prescriptionMatches = (Array.isArray(matches) ? matches : match ? [match] : [])
    .filter(item => item && item.kind === "prescription" && Number.isSafeInteger(item.id) && Number.isSafeInteger(item.version));
  const linkChecks = sectionRuntime({turn: 0}, "turn");
  let picker = null;
  const resetLink = () => {
    linkChecks.cancel();
    workspace.replaceChildren();
    status.textContent = "";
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
    const opening = linkChecks.follow(selected);
    setBusy(true);
    status.textContent = "既存処方との比較を読み込んでいます…";
    try {
      const version = await resolvePatientVersion();
      if (!opening()) return;
      const base = basePayload("link", version, {prescription_id: target.id, prescription_version: target.version});
      const preview = await rxReconcileComparison(base, opening);
      if (!preview || !opening()) return;
      status.textContent = "";
      const issueNote = el("p", "", "hc-caution", {role: "alert"});
      const editing = () => selected() && workspace.querySelector(".rx-reconcile-compare") === editor.node;
      const changed = () => {
        if (!editing()) return;
        linkChecks.cancel();
        issueNote.textContent = "";
        status.textContent = "";
        editor.differences.replaceChildren(el("p", "対応を変更しました。記録前にもう一度照合します。", "hc-quiet"));
      };
      const editor = rxDispensingCompareEditor(preview, {initialPairs: target.pairs, onChange: changed});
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
          const current = linkChecks.follow(() => editing() && JSON.stringify(editor.collect().pairs) === selection);
          issueNote.textContent = "";
          setBusy(true);
          status.textContent = "確定内容を確認しています…";
          try {
            const latestVersion = await resolvePatientVersion();
            if (!current()) return;
            const checkedBase = basePayload("link", latestVersion, {
              prescription_id: target.id, prescription_version: target.version, pairs,
            });
            const finalPreview = await rxReconcileComparison(checkedBase, current);
            if (!finalPreview || !current()) return;
            status.textContent = "";
            editor.differences.replaceChildren(rxDispensingDifferences(finalPreview));
            const matched = pairs.filter(p => !p.unmatched_reason);
            const pairSummary = el("ul", null, "hc-list", ...matched.map(p => el("li",
              `調剤${p.source_position}行目 ↔ 処方${p.prescription_position}行目`)));
            await confirmAndSubmit({
              action: "link", base: checkedBase, preview: finalPreview,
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
              extraControls: [rxDispensingDifferences(finalPreview), ...(matched.length ? [pairSummary] : [])], current,
            });
          } catch (error) {
            if (!current()) return;
            status.textContent = error?.message || "照合の確認に失敗しました。";
          } finally {
            if (active()) {
              setBusy(false);
              // A longer comparison may have pushed the opener below the viewport.
              if (!pending && current() && document.activeElement === document.body) confirmBtn.focus();
            }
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
      if (!opening()) return;
      status.textContent = error?.message || "比較を読み込めませんでした。";
    } finally {
      if (active()) setBusy(false);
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
        setBusy(true);
        status.textContent = "確認しています…";
        try {
          const version = await resolvePatientVersion();
          if (!active()) return;
          const base = basePayload(action, version, {reason});
          const preview = await hcPost("pharmacy/prescription.reconcile-preview", base, {quiet: true});
          if (!active()) return;
          setBusy(false);
          status.textContent = "";
          await confirmAndSubmit({
            action, base, preview,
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
          if (!active()) return;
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
    canClinical = null, isCurrent = () => true, onChanged = null, openPrescription = null}) {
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
    const loadDetail = async () => {
      if (!active()) return;
      const {signal, current: fresh} = detailRuntime.begin(() => active() && host.isConnected && !host.hidden);
      host.replaceChildren(el("p", "調剤資料の詳細を読み込んでいます…", "hc-quiet", {role: "status"}));
      try {
        const detailData = await api("hc/pharmacy/dispensing-sources", {patient: patientId, id: item.read_source_id}, {signal});
        if (!fresh()) return;
        const record = detailData?.record;
        if (!record || record.read_source_id !== item.read_source_id || record.patient_id !== patientId) {
          host.replaceChildren(readProblem("調剤資料の詳細を照合できませんでした。", null, loadDetail, active));
          return;
        }
        // A corrected prescription can invalidate a link without changing the source's version.
        updateSummary(record);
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
                  rxMatchDialog(patientId, {target, source: record}, viewBtn, valid);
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
          if (!rxListData) detail.append(readProblem("照合先の処方を読み込めませんでした。", null, loadDetail, fresh));
        }
        const rxCandidates = (rxListData?.items || [])
          .filter(rx => rx && rx.patient_id === patientId && rx.voided_at === null && rx.issued_on <= record.dispensed_on)
          .map(rx => ({kind: "prescription", id: rx.prescription_id, version: rx.version,
            date_basis: "issued", issued_on: rx.issued_on, dispensed_on: rx.dispensed_on ?? null,
            institution: rx.institution || "", department: rx.department || ""}));
        detail.append(rxReconcileActions({
          patientId, patientVersion, getPatientVersion, source: record,
          matches: rxCandidates,
          canClinical: clinicalAllowed, isCurrent: active, owner: trigger,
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
    return detailRuntime.cancel;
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
      updateSummary(item);
      const detailHost = el("div", null, "rx-dispensing-item-detail", {hidden: true});
      const toggle = el("button", "詳細・履歴を開く", "text-button rx-dispensing-open", {
        type: "button", "aria-expanded": "false",
      });
      let cancelDetail;
      toggle.onclick = () => {
        if (!active()) return;
        const opening = detailHost.hidden;
        detailHost.hidden = !opening;
        toggle.setAttribute("aria-expanded", String(opening));
        toggle.textContent = opening ? "詳細・履歴を閉じる" : "詳細・履歴を開く";
        if (opening) cancelDetail = openDetail(item, detailHost, toggle, updateSummary);
        else {
          cancelDetail?.();
          detailHost.replaceChildren();
        }
      };
      list.append(el("li", null, "rx-dispensing-item",
        el("div", null, "hc-inline", badge, summary, toggle),
        detailHost));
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
