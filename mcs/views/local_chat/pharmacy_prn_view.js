"use strict";

// Keep the recorded spelling. A blank or invalid limit is never an unrestricted dose.
function rxPrnNumber(value, unit, max) {
  const valid = Number.isInteger(value) && value > 0 && value <= max;
  const missing = value == null || value === "";
  return {text: missing ? "未記載" : valid ? value + unit : value + "（要確認）", valid, missing};
}

function rxPrnLimits(value, unit, condition) {
  const {max_times, max_per_day, min_interval_hours, min_interval_minutes, quantity,
    start_basis, calendar_days, dose_days} = value;
  const interval = min_interval_minutes != null ? {text: "分指定・要確認"} : rxPrnNumber(min_interval_hours, "時間", 720);
  const daily = rxPrnNumber(max_per_day, "回", 24), total = rxPrnNumber(max_times, "回", 999);
  const conflict = daily.valid && interval.valid && (max_per_day - 1) * min_interval_hours >= 24;
  const extra = rxInstructionSchedule({start_basis, calendar_days, dose_days, quantity})[0];
  const different = quantity?.unit && unit && quantity.unit !== unit;
  const warn = [conflict && "最短間隔と1日上限が合いません。", quantity && !quantity.unit && "指示量の単位が未記載です。",
    different && "処方行と指示量の単位が異なります。"].filter(Boolean).join("");
  const check = warn || !condition || [interval, daily, total].some(n => !n.valid && !n.missing);
  return [el("div", null, "rx-head hc-note rx-prn-limits", el("span", "最短間隔 " + interval.text),
    el("span", "1日上限 " + daily.text), el("span", "投与可能回数 " + total.text)),
    extra && el("div", extra),
    check && el("div", warn + "原本を確認し、不明な点は照会してください。", "hc-caution")].filter(Boolean);
}

function rxPrnSource({item, number, positions}, member, jump) {
  const {origin, targets, starts_on, ends_on} = item;
  const source = {manual: "手入力", corrected: "訂正", prescription: "前の処方", dispensing: "調剤記録"}[origin?.kind];
  const edition = origin?.version ? "（第" + origin.version + "版）" : "";
  const rows = [...positions].sort((a, b) => a - b).map(n => n + "行目").join("・");
  const scope = targets[0].scope;
  const target = scope === "prescription" ? "処方全体" :
    scope === "rp" ? targets.map(t => "剤" + t.number).join("・") + "（" + rows + "）" : rows;
  const period = (starts_on || ends_on) && (starts_on || "開始日未記載") + "〜" + (ends_on || "終了日未記載");
  const label = "追加指示" + number;
  // Same contract as the table's own jump buttons: the pressed button, and the target to return to.
  // The medicine keeps this link apart from the list heading and other medicines of the same instruction.
  const ref = {number, rule: true, member};
  const link = jump ? el("button", label, "text-button", {type: "button", onclick: () => jump(ref, link)}) : el("span", label);
  link.rxViewRef = ref;
  return el("div", null, "rx-head rx-prn-source", link,
    el("span", rxInstructionLine(target, rxTimings(item.timings), period, "根拠 " + (source || "不明") + edition)));
}

function rxPrnRecord(model) {
  const state = model.index.state;
  if (state === "unreadable" || model.instructions.some(ref => ref.stale && ref.item.kind === "schedule")) {
    return "対象や期間を特定できない追加指示があります。原本を確認してください。";
  }
  if (state === "unavailable") return "追加指示の有無は不明です。原本を確認してください。";
  return (state === "cleared" ? "追加指示は解除済み。" : "") + "最短間隔・1日上限・投与可能回数の記録なし";
}

function rxPrnDose(row, rules, times, caption, usageWarning) {
  const {line, source} = row;
  const {amount, unit, potency, single, portions} = line.direction && line.dosage || {};
  const count = rxPrnNumber(times, "回分", 999);
  const missing = amount == null || amount === "";
  const value = missing ? "未記載" + (unit ? "（単位 " + unit + "）" : "") : rxRecordedQuantity(amount, unit);
  const dose = "1回量 " + value + (unit ? "" : "（単位未記載）") + (potency === "2" ? "（力価）" : "");
  const facts = el("div", null, "rx-head hc-note rx-prn-dose", el("strong", dose),
    el("strong", "交付 " + count.text));
  // rxDoseParts puts the current dose first, then any regular-only breakdown.
  // Keep the latter together with its warning even after the new dose was checked.
  if (line.direction && line.dosage) caption.firstChild.remove();
  if (single || portions?.length) {
    facts.append(el("div", null, "rx-head hc-caution", el("span", "内服の内訳が残っています（要確認）"),
      single ? caption.firstChild : null, caption.querySelector(".rx-portion-note")));
  }
  if (usageWarning) facts.append(el("span", usageWarning, "hc-caution"));
  if (rules.some(({item}) => item._needsReconfirm)) {
    facts.append(el("span", "前回Do・入力内容を再確認", "hc-caution"));
  }
  if (line.unreadable_direction || !line.usage || !unit || !rxDoseRatio(String(amount))[0] ||
      source?.amountCheck || source?.potencyCleared || line.direction && line.days != null || !count.valid) {
    facts.append(el("span", "用法・1回量・交付回分を原本で確認してください。", "hc-caution"));
  }
  return facts;
}

// Suppress only an exact repeat. Retain supplements, conversions and warnings.
function rxPrnCaption({line, source, retypedUsage}, caption, reason, times, usageLabel) {
  const {usage, direction} = line;
  const spans = caption.querySelectorAll("span"), text = spans[spans.length - 1];
  const period = rxPeriodText(line.started_on, line.ended_on);
  if (retypedUsage) {
    text.textContent = usageLabel + " " + rxInstructionLine(...retypedUsage, period);
    caption.append(el("span", "履歴の用法を読み取れません。"));
  } else if (!line.unreadable_direction) {
    if (text.textContent === rxInstructionLine(usage, times && times + "回分", period)) {
      text.textContent = rxInstructionLine(usageLabel && usage, period);
    }
    if (usageLabel && usage) text.textContent = usageLabel + " " + text.textContent;
    if (!text.textContent) text.remove();
  }
  if (direction?.form_name && !line.unreadable_direction) caption.append(reason);
  if (line.comment) caption.append(el("span", (source?.copiedComment ? "前回のコメント " : "コメント ") + line.comment));
}

// rxViewTiming supplies the original drug link, reason, caption and any preparation marks.
// Use the projected bindings, never the product name or an earlier prescription.
function rxViewPrn(entry, row, model, jump) {
  const {line} = row;
  if (line.direction ? line.direction.form !== "2" : line.line_kind !== "prn") return;
  const [label, reason, caption, ...marks] = entry.children;
  const rules = row.instructions.filter(({item}) => item.kind === "schedule");
  const {dosage, usage, unreadable_direction} = line;
  const times = line.times ?? (line.direction ? null : line.days);
  if (!jump) label.className = "rx-head";
  const blocks = [];
  const unselected = (row.retypedUsage || !unreadable_direction && usage) && line.direction && !line.direction.code;
  const mismatch = !unreadable_direction && line.direction?.code && row.formConflict;
  const usageWarning = mismatch ? "用法と剤形が一致しません。" + (row.source ? "用法か剤形を選び直してください。" : "原本を確認してください。") :
    unselected && (row.source ? "用法を候補から選んでください。" : "用法を原本で確認してください。");
  // No individual period's condition represents the full set of instructions.
  let heading = mismatch ? "頓服・用法要確認" : unselected ? "頓服・用法未選択" :
    rules.length > 1 ? "頓服・指示ごとに確認" : "";
  for (const rule of rules) {
    const {item} = rule;
    const current = item.status === "confirmed" && !item._needsReconfirm && item.value?.pattern === "prn_conditional";
    const block = el("div", null, "rx-prn-rule");
    if (current) {
      const condition = typeof item.value.condition === "string" && item.value.condition.trim();
      const title = "頓服・" + (condition || "条件未記載");
      if (!heading) heading = title;
      else block.append(el("strong", title, "rx-prn-condition"));
      block.append(...rxPrnLimits(item.value, dosage?.unit, condition));
    } else {
      const state = item._needsReconfirm ? "前回の指示を原本で確認してください。" :
        item.status === "confirmed" ? "頓用条件との照合が必要です" : RX_IX_STATES[item.status] || "状態不明（要確認）";
      const review = !item._needsReconfirm && !["omitted", "none", "not_applicable"].includes(item.status);
      block.append(el("div", rxInstructionLine(RX_IX_KINDS.schedule, state,
        review && "原本を確認してください。"), "hc-caution"));
    }
    block.append(rxPrnSource(rule, row, jump));
    blocks.push(block);
  }
  const condition = heading || "頓服・" + (unreadable_direction ? "条件不明" : usage || "用法未記載");
  label.append(el("span", condition, rules.length > 1 ? "" : "rx-prn-condition"));
  // The shared jump button names only the drug; keep the condition in its accessible name.
  if (jump) label.setAttribute("aria-label", label.getAttribute("aria-label") + "　" + condition);
  const facts = rxPrnDose(row, rules, times, caption, usageWarning);
  const usageLabel = usageWarning && row.source ? "入力中の用法" : heading && "用法";
  rxPrnCaption(row, caption, reason, times, usageLabel);
  if (!blocks.length) blocks.push(el("div", rxPrnRecord(model), "rx-prn-limits"));
  entry.className = [entry.className, "rx-prn"].filter(Boolean).join(" ");
  entry.replaceChildren(label, facts, ...blocks, caption, ...marks);
}
