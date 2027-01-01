"use strict";

const RX_BATCH_SCHED_REASONS = {
  every_other_day: "隔日", weekdays: "曜日指定", specific_dates: "指定日",
  alternating: "交互投与", titration: "漸増・漸減", prn_conditional: "条件付き頓用",
};

function rxBatchInstructionFacts(grid) {
  const rps = grid.rps(), byRp = new Map(rps.map(rp => [rp, {schedules: [], daysBlocker: null, continueBlocker: null}]));
  const globalBlockers = [];
  if (!grid.displayRx) return {byRp, globalBlockers, model: null};
  // Match collect() without changing the display positions or the keys kept for undo.
  const named = grid.rows().filter(row => row.inputs.drug_name.value.trim());
  const rpByRowKey = new Map(named.map(row => [row.dataset.key, grid.rpOf(row)]));
  const liveKeys = new Set(rpByRowKey.keys()), liveRps = new Set(rpByRowKey.values());
  const rx = grid.displayRx({groupKeys: liveKeys});
  const model = rxDoseProjection(rx, {paper: grid.paperSource?.()});
  const rpByNumber = new Map(rps.map(rp => [rp.number, rp]));
  const rawRowKeys = raw => {
    if (!raw || raw._missingTarget) return [];
    if (raw._scope === "prescription") return [...liveKeys];
    const keys = raw._scope === "line" ? raw._keys || [] :
      raw._scope === "rp" ? (raw._rps || []).filter(rp => grid.table.contains(rp)).flatMap(rp => grid.rowsOf(rp).map(r => r.dataset.key)) :
      raw._scope === "group" ? (raw._preps || []).filter(g => (grid.prep?.groups || []).includes(g)).flatMap(g => g.keys || []) :
      raw._scope === "mix" ? (raw._preps || []).filter(m => (grid.prep?.mixes || []).includes(m))
        .flatMap(m => grid.rows().filter(r => r.line.mix_no === m.mix_no).map(r => r.dataset.key)) : [];
    return [...new Set(keys.filter(key => liveKeys.has(key)))];
  };
  const overlap = (a, b, slots) => {
    const times = b.timings?.length ? b.timings : slots;
    return rxPeriodsOverlap(a, b) && (!a.timings?.length || !times?.length || a.timings.some(t => times.includes(t)));
  };
  // Pairs are ordered as line marks, groups, then instructions. Two groups
  // or two instructions can conflict even when they specify the same method.
  const packingConflict = (row, a, b) => {
    if (a.kind === b.kind) return overlap(a.rule, b.rule);
    if (a.method === b.method) return false;
    // A group instruction is already represented by its own groups on this
    // row. It cannot extend their timings to those of a different group.
    if (b.rule.targets?.[0]?.scope === "group") return false;
    // Only known dose slots can narrow an untimed instruction against a
    // group. Free text cannot establish that the two scopes are disjoint.
    const byDose = a.kind === "group" && b.kind === "instruction" && b.method !== "excluded";
    return overlap(a.rule, b.rule, byDose ? row.slots : null);
  };
  const ixFix = n => () => grid.instructionTarget?.(n) || grid.instructionPanel?.querySelector("button") || null;
  const grpFix = group => () => {
    const position = grid.prepPositions?.().get(group.source);
    return position ? grid.prepTarget(...position.split(".")) : null;
  };
  const record = (rp, blocker, channel, force = false) => {
    const slot = byRp.get(rp);
    if (slot && (force || !slot[channel])) slot[channel] = blocker;
  };
  const candidateRps = raw => {
    if (!raw || raw._missingTarget) return [];
    if (raw._scope === "prescription") return rps;
    const bound = (raw._binding?.drugs || []).map(d => rpByRowKey.get(d.key)).filter(Boolean);
    if (raw._scope === "rp") return [...new Set([...(raw._rps || []).filter(rp => liveRps.has(rp)), ...bound])];
    const keys = raw._scope === "line" ? raw._keys || [] :
      raw._scope === "group" ? (raw._preps || []).flatMap(p => p?.keys || []) :
      raw._scope === "mix" ? (raw._preps || []).flatMap(p => (p?.members || []).map(m => m?.key)) : [];
    return [...new Set([...keys.map(key => rpByRowKey.get(key)).filter(Boolean), ...bound])];
  };
  const classify = (item, raw, entry) => {
    const value = entry.stale ? raw?.value : item.value, isSched = item.kind === "schedule";
    const hasPeriod = Boolean(item.starts_on || item.ends_on), pattern = isSched ? value?.pattern || "" : "";
    const startBasis = isSched ? value?.start_basis || "" : "";
    const hasDays = isSched && (value?.calendar_days != null || value?.dose_days != null);
    const inactive = ["not_applicable", "omitted", "none"].includes(item.status);
    const unsupported = !Object.hasOwn(RX_IX_KINDS, item.kind) || !Object.hasOwn(RX_IX_STATES, item.status);
    const dateRelated = isSched || hasPeriod, inverted = Boolean(item.starts_on && item.ends_on && item.starts_on > item.ends_on);
    const scopeBad = !rxKnownTimings(item.timings ?? []) || inverted ||
      (["packing", "processing"].includes(item.kind) && item.status === "confirmed" && (raw?._scope === "mix" ||
        (raw?._scope === "group" && (raw._preps || []).some(g => g && g.kind !== value?.method)))) ||
      (raw?._scope === "group" && item.timings?.length && (raw._preps || []).some(g => g?.timings?.length && !item.timings.some(t => g.timings.includes(t))));
    let daysReason = "", continueReason = "";
    if (entry.stale === "target") {
      daysReason = continueReason = isSched ? "日程の対象を再確認" : "対象不明の追加指示";
    } else if (unsupported) daysReason = continueReason = "追加指示を再確認";
    else if (item.status === "conflict") daysReason = continueReason = "範囲衝突";
    else if (scopeBad) daysReason = continueReason = inverted ? "範囲衝突" : "用法・期間を再確認";
    else if (entry.stale === "course") {
      if (dateRelated || item.status === "unknown" || !item.stale) daysReason = continueReason = "用法・期間を再確認";
    } else if (isSched) {
      if (!inactive || hasPeriod || item._needsReconfirm) {
        if (item.status !== "confirmed") daysReason = continueReason = entry.taper ? "漸減の段階を確認" : "日程要確認";
        else if (Object.hasOwn(RX_BATCH_SCHED_REASONS, pattern)) daysReason = continueReason = RX_BATCH_SCHED_REASONS[pattern];
        else if (pattern === "cycle") daysReason = continueReason = value?.phase === "unknown" ? "周期・起点不明" : "服用・休薬周期";
        else if (pattern === "daily") {
          if (startBasis === "unknown" || (startBasis === "specified_date" && !item.starts_on)) daysReason = continueReason = "起点不明";
          else if (item._needsReconfirm) daysReason = continueReason = "日程を再確認";
          else {
            daysReason = hasPeriod ? "期間指定の日程" : hasDays ? "日数指定の日程" : "";
            continueReason = daysReason || (startBasis ? "起点確認" : "");
          }
        } else daysReason = continueReason = item._needsReconfirm ? "日程を再確認" : "日程要確認";
      }
    } else if (item.status === "unknown") daysReason = continueReason = item.kind === "packing" ? "包装要確認" : "追加指示を再確認";
    else if (item.kind === "packing") {
      if (!inactive && hasPeriod) daysReason = continueReason = "期間限定包装";
    } else if (!inactive && hasPeriod) daysReason = continueReason = "期間指定の追加指示";
    return {kind: item.kind, method: value?.method, pattern, startBasis, timings: item.timings || [],
      starts_on: item.starts_on || "", ends_on: item.ends_on || "", daysReason, continueReason};
  };
  if (rx.unreadable_targets) {
    globalBlockers.push({reason: "対象不明の追加指示", source: "追加指示", fix: ixFix(1), fixLabel: "追加指示を確認"});
  }
  const rawList = grid.instructions || [], methodsByKey = new Map();
  const assess = (entry, raw, paper) => {
    const info = classify(entry.item, raw, entry);
    const source = paper ? "紙の原本" : "追加指示" + entry.number;
    const fix = paper ? null : ixFix(entry.number), fixLabel = paper ? "用法を確認" : "追加指示を確認";
    const resolved = [...new Set([...entry.positions].map(pos => rpByNumber.get(model.rows[pos - 1]?.rp)).filter(Boolean))];
    const targets = resolved.length ? resolved : candidateRps(raw);
    if (entry.item.status === "confirmed" && ["packing", "processing"].includes(info.kind)) {
      const instruction = {kind: "instruction", method: info.method, rule: entry.item, source, fix, fixLabel};
      for (const key of entry.stale ? rawRowKeys(raw) : entry.keys) {
        if (!methodsByKey.has(key)) methodsByKey.set(key, {packing: [], processing: []});
        methodsByKey.get(key)[info.kind].push(instruction);
      }
    }
    if (info.kind === "schedule" || info.starts_on || info.ends_on) {
      for (const rp of targets) {
        byRp.get(rp)?.schedules.push({number: entry.number, kind: info.kind, pattern: info.pattern,
          startBasis: info.startBasis, timings: info.timings, starts_on: info.starts_on, ends_on: info.ends_on,
          scope: raw?._scope || entry.item.targets?.[0]?.scope || "", stale: entry.stale});
      }
    }
    if (!info.daysReason && !info.continueReason) return;
    if (!targets.length) {
      globalBlockers.push({reason: info.daysReason || info.continueReason, source, fix, fixLabel, paper});
      return;
    }
    for (const rp of targets) {
      const link = {source, fix: paper ? () => rp.inputs.usage : fix, fixLabel};
      if (info.daysReason) record(rp, {reason: info.daysReason, ...link}, "daysBlocker");
      if (info.continueReason) record(rp, {reason: info.continueReason, ...link}, "continueBlocker");
    }
  };
  model.instructions.forEach((entry, index) => assess(entry, rawList[index], false));
  for (const entry of model.paperSchedules) assess(entry, null, true);
  for (const group of model.groups) {
    if (!group.starts_on && !group.ends_on) continue;
    const reason = group.starts_on && group.ends_on && group.starts_on > group.ends_on ? "範囲衝突" : "期間限定包装";
    const blocker = {reason, source: rxGroupName(group), fix: grpFix(group), fixLabel: "調剤欄を確認"};
    const groupRps = [...new Set((group.positions || []).map(pos => rpByNumber.get(model.rows[pos - 1]?.rp)).filter(Boolean))];
    if (!groupRps.length) {globalBlockers.push(blocker); continue;}
    for (const rp of groupRps) {
      record(rp, blocker, "daysBlocker"); record(rp, blocker, "continueBlocker");
    }
  }
  for (const row of model.rows) {
    const rp = rpByNumber.get(row.rp);
    if (!rp || !liveKeys.has(row.key)) continue;
    const active = row.instructions.filter(({item, stale}) => !stale && !["not_applicable", "omitted", "none"].includes(item.status));
    const scheds = active.filter(({item}) => item.kind === "schedule");
    const {packing = [], processing = []} = methodsByKey.get(row.key) || {};
    const conflict = (source, fix, fixLabel) => {
      const blocker = {reason: "範囲衝突", source, fix, fixLabel};
      record(rp, blocker, "daysBlocker", true); record(rp, blocker, "continueBlocker", true);
    };
    for (let i = 0; i < scheds.length; i++) {
      for (let j = i + 1; j < scheds.length; j++) {
        if (overlap(scheds[i].item, scheds[j].item)) {
          conflict("追加指示" + scheds[i].number, ixFix(scheds[i].number), "追加指示を確認");
        }
      }
    }
    const groups = row.groups.map(g => ({
      kind: "group", method: g.kind, rule: g, source: rxGroupName(g), fix: grpFix(g), fixLabel: "調剤欄を確認"}));
    // An instruction can describe a crush group. Compare groups with groups
    // and instructions with instructions, never count that pair twice.
    const methods = [...processing, ...groups.filter(g => g.method === "crush")];
    for (const [i, a] of methods.entries()) {
      if (methods.some((b, j) => j > i && a.kind === b.kind && a.method === b.method && overlap(a.rule, b.rule))) {
        conflict(a.source, a.fix, a.fixLabel);
        break;
      }
    }
    const packs = [
      ...(row.line.pack_exclusion ? [{kind: "exclusion", method: "excluded", rule: {}, source: "包外", fix: () => row.source?.op || null, fixLabel: "調剤欄を確認"}] : []),
      ...(row.standalonePack ? [{kind: "standalone", method: "one_pack", rule: {}, source: "一包化", fix: () => row.source?.op || null, fixLabel: "調剤欄を確認"}] : []),
      ...groups.filter(g => g.method === "one_pack" || g.method === "separate"),
      ...packing,
    ];
    for (let i = 0; i < packs.length; i++) {
      for (let j = i + 1; j < packs.length; j++) {
        const a = packs[i], b = packs[j];
        if (packingConflict(row, a, b)) {
          const target = a.kind === "standalone" && b.method === "excluded" ? b : a;
          conflict(target.source, target.fix, target.fixLabel);
        }
      }
    }
  }
  return {byRp, globalBlockers, model, candidateRps, rpByRowKey, rawRowKeys};
}

// Only the current unsaved prescription owns this operation. A calculated end arriving
// after the click is not an individual edit. An explicitly entered end is.
function rxBatchInputs(grid, rp, extra = null, {prepUndo = false} = {}) {
  const {endCleared, startFromBand, periodOrigin} = rp.carry();
  const shared = rp.values();
  // Preparation undo can span a recalculation of the automatic Do start.
  // An explicitly cleared start must still differ from an unfilled field.
  if (prepUndo) shared.started_on = [periodOrigin === "auto" ? null : shared.started_on, periodOrigin === "cleared"];
  shared.ended_on = rp.enteredEnd();
  const rows = grid.rowsOf(rp).map(row => [row.dataset.key, rxDrugValues(row), !!rp.directions.chosenFor(row)]);
  const partial = [...Object.values(rp.inputs), ...grid.rowsOf(rp).flatMap(row => Object.values(row.inputs))]
    .filter(input => input.validity?.badInput).map(input => input.name);
  return JSON.stringify([shared, rows, !!startFromBand, endCleared, partial, extra]);
}

function rxBatchState(grid, rp, cachedFacts = null, {forUndo = false} = {}) {
  const facts = cachedFacts || (grid.displayRx ? rxBatchInstructionFacts(grid) : null);
  // The undo button separately guards open editors. Cancelling one is not an edit.
  let extra = forUndo ? [] : [Boolean(grid.instructionInput), Boolean(grid.prepInput)];
  if (facts?.model) {
    const {model, candidateRps, rawRowKeys} = facts;
    const rowKeys = new Set(grid.rowsOf(rp).map(row => row.dataset.key));
    const rawList = grid.instructions || [];
    const items = [];
    for (const {item, positions, taper} of model.paperSchedules) {
      // A lost target blocks a new batch, but does not edit unrelated RPs in the undo snapshot.
      if ((!forUndo && !positions.size) || [...positions].some(pos => model.rows[pos - 1].rp === rp.number)) {
        items.push(["paper", item, taper]);
      }
    }
    model.instructions.forEach((entry, index) => {
      const raw = rawList[index];
      if (forUndo) {
        const allKeys = rawRowKeys(raw), rpKeys = allKeys.filter(key => rowKeys.has(key));
        if (!rpKeys.length && raw && !raw._missingTarget && !candidateRps(raw).includes(rp)) return;
        const scopeTargets = raw?._scope === "line" ? raw._keys || [] :
          raw?._scope === "rp" ? (raw._rps || []).includes(rp) :
          raw?._scope === "group" ? (raw._preps || []).map(g => (grid.prep?.groups || []).includes(g) ? g.group_no : -1) :
          raw?._scope === "mix" ? (raw._preps || []).map(m => (grid.prep?.mixes || []).includes(m) ? m.mix_no : -1) : [];
        const bound = (raw?._binding?.drugs || []).flatMap((drug, i) =>
          rowKeys.has(drug.key) ? [[drug, raw._binding.courses?.[i] || null]] : []);
        items.push([entry.item.kind, entry.item.status, entry.item.timings || [],
          entry.item.starts_on || "", entry.item.ends_on || "", Boolean(entry.item._needsReconfirm),
          raw?._scope || "", Boolean(raw?._missingTarget), scopeTargets, rpKeys, bound, raw?.value ?? null]);
      } else {
        const resolved = [...entry.positions].some(pos => model.rows[pos - 1]?.rp === rp.number);
        const candidates = resolved ? [rp] : candidateRps(raw);
        if (!resolved && candidates.length && !candidates.includes(rp)) return;
        items.push([index, entry.item.kind, entry.item.status, entry.stale, entry.item.timings || [],
          entry.item.starts_on || "", entry.item.ends_on || "", Boolean(entry.item._needsReconfirm),
          raw?._scope || "", entry.item.targets || [], raw?._keys || [], [...entry.positions], raw?.value ?? null]);
      }
    });
    const groups = (grid.prep?.groups || []).filter(g => (g.keys || []).some(key => rowKeys.has(key)))
      .map(g => [g.group_no, g.kind, g.label || "", g.note || "", g.timings || [], g.starts_on || "", g.ends_on || "", g.keys || []]);
    const mixes = (grid.prep?.mixes || []).filter(m => grid.rowsOf(rp).some(row => row.line.mix_no === m.mix_no))
      .map(m => [m.mix_no, m.ratio_text || "", m.note || ""]);
    // Undo already holds the RP node and its row keys. Only the forward plan
    // must be invalidated when a preceding RP disappears and numbers shift.
    extra = [forUndo ? null : rp.number, Boolean(model.rx.unreadable_targets), items, groups, mixes, ...extra];
  }
  return rxBatchInputs(grid, rp, extra);
}

function rxBatchPendingInput(grid) {
  return grid.table.closest("form")?.rxComposing || grid.prepInput || grid.instructionInput || grid.bulkDays || grid.pendingChoice();
}

function rxBatchHistory(grid, home = null) {
  const bar = el("div", null, "rx-undo-bar rx-change-undo", {role: "status", hidden: true});
  const hint = el("span");
  const clear = ({prepEdited = false} = {}) => {
    // Keep the preparation recovery message until another operation replaces it.
    const undo = bar.querySelector("button");
    if (prepEdited && undo?.checkPrepUndo) return undo.checkPrepUndo();
    bar.hidden = true;
    bar.replaceChildren();
  };
  const warn = text => bar.replaceChildren(el("span", text));
  const remember = (summary, operation, groups, apply, blockedHint) => {
    if (home && bar.parentNode !== home) home.append(bar);
    const scope = grid.operationScope();
    const snapshot = () => {
      if (!groups.length) return new Map();
      const facts = rxBatchInstructionFacts(grid);
      return new Map(groups.filter(rp => grid.table.contains(rp)).map(rp =>
        [rp, rxBatchState(grid, rp, facts, {forUndo: true})]));
    };
    const after = snapshot();
    const undo = el("button", operation + "を戻す", "text-button", {type: "button"});
    bar.replaceChildren(el("span", summary), undo);
    bar.hidden = false;
    let running = false;
    undo.onclick = () => {
      if (running || bar.querySelector("button") !== undo) return;
      if (!scope()) {
        const reason = blockedHint?.();
        if (reason) {
          hint.remove();
          bar.append(reason);
          reason.scrollIntoView?.({block: "nearest"});
        }
        return undo.checkPrepUndo?.();
      }
      const pending = rxBatchPendingInput(grid);
      if (pending) {
        hint.textContent = pending === grid.instructionInput ? "追加指示の「やめる」を選び、閉じてから戻してください。" :
          pending === grid.bulkDays ? "「一括入力をやめる」を選んでから戻してください。" :
          pending === grid.table.closest("form")?.rxComposing ? "文字の変換を終えてから戻してください。" :
          "選択中の候補や調剤方法を確定するか、閉じてから戻してください。";
        bar.append(hint);
        return;
      }
      running = true;
      try {
        // Compare all RPs before restoring any of them. A shared instruction may span several RPs.
        const current = snapshot();
        const {focus, note} = apply(rp => current.has(rp) && current.get(rp) === after.get(rp), {after, current});
        if (note) warn(note);
        else clear();
        if (focus) {
          grid.edited();
          revealEditorField(focus);
          focus.focus({preventScroll: true});
        }
      } finally {running = false;}
    };
  };
  const order = (label, groups, focus, restore) => {
    // A read in progress can finish without invalidating undo. A later edit
    // can start a different read even when the day count returns to its old value.
    const after = groups.map(rp => ({rp, read: rp.periodRead, end: rp.inputs.ended_on.value}));
    const reasons = [...grid.mixPlan().changes.values()].map(({mix, reason}) => "元の混合" + mix.mix_no + " " + reason);
    const summary = [label, ...reasons, reasons.length ? "調剤欄で確認してください。" : ""].filter(Boolean).join("　");
    remember(summary, "行の操作", groups, unchanged => {
      if (!groups.every(unchanged)) {
        return {note: "対象の薬や用法が変わったため戻せません。剤の内容を確認し、行の操作から直してください。"};
      }
      const retry = after.find(({rp, read, end}) => rp.periodRead && rp.periodRead !== read &&
        (!rp.inputs.ended_on.value || rp.inputs.ended_on.value !== end));
      if (retry) {
        const {rp} = retry;
        revealEditorField(rp.inputs.days);
        rp.inputs.days.focus();
        return {note: `剤${rp.number}の終了日を計算し直したため、行の操作を戻せません。日数と開始日を確認してください。`};
      }
      restore();
      return {focus};
    });
  };
  return {bar, remember, order, clear, clearHint: () => hint.remove()};
}

function rxBatchRegularReason(rp, rows) {
  const {form, interval_days: interval} = rp.inputs;
  if (!rows.some(row => row.inputs.drug_name.value.trim())) return "薬剤名なし";
  if (form.value !== "1") return RX_EP_FORMS[form.value] || "剤形未入力";
  if (rp.directions.supplements.fields.some(item => item.kind.value === "1")) return "漸減";
  if (rp.hasSpacing()) return "隔日・間隔指定";
  if (interval.validity?.valid === false) return "間隔を確認";
  return "";
}

// Separate days-batch eligibility from previous-continuation start eligibility (#1736 / #1749)
// using the same schedule/period facts without reusing the manual start_all list.
function rxBatchCourseAssessment(grid, {previousMatch = null} = {}) {
  const facts = rxBatchInstructionFacts(grid), globalBlocker = facts.globalBlockers[0] || null;
  const matched = row => typeof previousMatch === "function" ? Boolean(previousMatch(row)) :
    typeof previousMatch?.get === "function" ? Boolean(previousMatch.get(row) || previousMatch.get(row.dataset.key)) :
    typeof previousMatch?.has === "function" ? previousMatch.has(row) || previousMatch.has(row.dataset.key) : false;
  const verdict = blocker => blocker ? {eligible: false, ...blocker} : {eligible: true, reason: "", source: "", fix: null, fixLabel: ""};
  const items = grid.rps().map(rp => {
    const rows = grid.rowsOf(rp), named = rows.filter(row => row.inputs.drug_name.value.trim());
    const slot = facts.byRp.get(rp) || {schedules: [], daysBlocker: null, continueBlocker: null};
    const reg = rxBatchRegularReason(rp, rows), regBlocker = reg ? {reason: reg, source: "", fix: null, fixLabel: ""} : null;
    const days = verdict(regBlocker || slot.daysBlocker || globalBlocker);
    const contBlocker = regBlocker || slot.continueBlocker || globalBlocker ||
      (!previousMatch || !named.length || !named.every(matched) ? {reason: "前回一致なし", source: "", fix: null, fixLabel: ""} : null);
    return {rp, rows, schedules: slot.schedules, days, continueStart: verdict(contBlocker)};
  });
  return {items, globalBlockers: facts.globalBlockers};
}

function rxInvalidateAutoStart(grid, options = {}) {
  const cleared = [];
  for (const {rp, continueStart} of rxBatchCourseAssessment(grid, options).items) {
    const input = rp.inputs.started_on;
    if ((rp.startOrigin !== "continue" && input.dataset?.startOrigin !== "continue") || continueStart.eligible) continue;
    input.value = ""; rp.startOrigin = "";
    if (input.dataset) delete input.dataset.startOrigin;
    rp.refreshPeriod(); cleared.push(rp);
  }
  return cleared;
}

// A date or a day count belongs to an entire rp. A search hit on just one medicine
// cannot select its siblings for a write.
function rxBatchPlan(grid, field, scope = null, range = "search") {
  const facts = field === "days" ? rxBatchInstructionFacts(grid) : null;
  const prescription = field === "started_on" ? grid.viewSource?.() || grid.record : null;
  const plan = grid.rps().map(rp => {
    const all = grid.rowsOf(rp), input = rp.inputs[field];
    // A pending drug shares the RP's date and days even before collect() can name it.
    // Only a spare row may be outside the search without excluding its RP.
    const members = all.filter(row => row.inputs.drug_name.value.trim() || grid.needsName(row));
    const rows = members.length ? members : all;
    let reason = "", source = "", fix = null, fixLabel = "";
    if (scope && !rows.some(row => scope.has(row))) reason = range === "search" ? "絞り込み外" : "選択範囲外";
    else if (scope && !rows.every(row => scope.has(row))) reason = range === "search" ? "同じ剤に非表示の薬あり" : "同じ剤に対象外の薬あり";
    else if (input.validity?.badInput) reason = "入力途中";
    else if (field === "started_on") {
      if (rp.periodOrigin === "cleared") reason = "開始日を消去済み";
      else if (input.value && !rp.startFromBand && !(range === "continuation" && rp.periodOrigin === "auto")) {
        reason = rp.periodOrigin === "auto" ? "前回から開始日を自動入力済み" :
          rp.periodOrigin === "batch_reference" ? "前回終了翌日を選択済み" : "開始日を個別に入力済み";
      }
      // Topical courses and a new Rp awaiting its form can still follow the common start.
      else if (["2", "5"].includes(rp.inputs.form.value)) reason = RX_EP_FORMS[rp.inputs.form.value];
      else if (prescription?.medication_changes?.length) reason = rxDayEvidence(grid, rows, prescription).changeReason;
    } else {
      reason = rxBatchRegularReason(rp, rows);
      if (!reason) {
        const blocker = facts.byRp.get(rp)?.daysBlocker;
        if (blocker) ({reason, source, fix, fixLabel} = blocker);
      }
    }
    return {rp, rows, input, reason, source, fix, fixLabel, before: input.value};
  });
  plan.blocked = facts?.globalBlockers[0] || null;
  plan.facts = facts;
  return plan;
}

function rxBatchStale(grid, field, plan, scope = null, range = "search") {
  // The finder checks the original instructions in selection.current(). A
  // calculated end may change the warning on an excluded Rp, never the set
  // of Rps the user agreed to change. Do has no selection to check its inputs.
  const states = items => {
    if (scope) return items.map(({rp}) => rxBatchInputs(grid, rp));
    const facts = items.facts || (grid.displayRx ? rxBatchInstructionFacts(grid) : null);
    return items.map(({rp}) => rxBatchState(grid, rp, facts));
  };
  const exclusion = reason => scope ? Boolean(reason) : reason;
  const basis = states(plan);
  const blocked = Boolean(plan.blocked);
  return () => {
    const current = rxBatchPlan(grid, field, scope, range);
    if (Boolean(current.blocked) !== blocked || current.length !== plan.length) return true;
    const inputs = states(current);
    return current.some(({rp, reason}, i) =>
      rp !== plan[i].rp || exclusion(reason) !== exclusion(plan[i].reason) || inputs[i] !== basis[i]);
  };
}

// Use the same whole-Rp rules in the finder and at the point of change. The
// unfiltered Do shortcut has no selection and continues to use rxBatchPlan directly.
function rxBatchOperation(grid, field, selection, range) {
  // A finder result shows pending drugs too; a page or table selection cannot include them.
  const candidates = selection.targets(range), scope = new Set(range === "search" ? [...candidates, ...selection.unnamed] : candidates);
  const plan = rxBatchPlan(grid, field, scope, range);
  // Keep the original plan for stale checks. Only eligible courses need to agree on days.
  const days = field === "days";
  const {targets, count, excluded, common} = rxBatchSummary(days ? rxDayCandidates(grid.table.closest("form"), plan).items : plan);
  const reason = selection.reason || selection.pending || plan.blocked?.reason ||
    (!targets.length ? excluded || "対象の剤がありません。" :
      days && !common ? "変更できる剤の日数がそろっていません。" : "");
  // Day counts already follow the entered end in rxBatchState. For a start
  // change keep the periods of the whole Rps that will actually be changed.
  const periodRows = field === "days" ? [] : targets.flatMap(item => item.rows);
  const stale = rxBatchStale(grid, field, plan, scope, range);
  const current = () => selection.current({checkPage: range === "page", periodRows}) && !stale();
  // Only a page or table range depends on the marks left in the table. Editing may move rows to another page.
  const sameSelection = () => range === "search" || selection.sameSelection();
  return {field, origin: null, range, scope, candidates, plan, current, sameSelection, allowed: !reason, reason,
    requiresReview: !!reason || range === "selected" && !!selection.hidden.length,
    targets: reason ? [] : targets, count, excluded};
}

function rxBatchSummary(plan) {
  const targets = plan.filter(item => !item.reason);
  const drugs = targets.reduce((n, item) => n + item.rows.length, 0);
  const reasons = [...new Set(plan.map(item => item.reason).filter(Boolean))];
  const common = targets.every(item => item.before === targets[0].before) ? targets[0]?.before : null;
  return {targets, common, count: targets.length + "剤" + drugs + "薬",
    excluded: reasons.length ? "対象外" + (plan.length - targets.length) + "剤（" + reasons.join("・") + "）" : ""};
}

function rxBatchPeriod(rp, rows = []) {
  const {started_on, days} = rp.inputs;
  const {calculationFailed, warning} = rp.carry();
  return {start: started_on.value, days: days.value, periodOrigin: rp.periodOrigin, startFromBand: rp.startFromBand,
    failure: calculationFailed ? warning : "",
    batchDays: rows.map(row => [row, row.rxBatchDays]),
    edits: {days: days.rxIndividualEdit, started_on: started_on.rxIndividualEdit}};
}

// Only the field changed by this batch belongs to undo. Keep every row and
// instruction in the comparison, including facts added by the schedule check.
function rxDateBasis(state, field) {
  const [course, rows, fromBand, , ...facts] = JSON.parse(state);
  delete course.ended_on;
  delete course[field === "days" ? "started_on" : "days"];
  return JSON.stringify([course, rows, field === "started_on" && fromBand, ...facts]);
}

function rxDosingChanges(source) {
  return (source?.medication_changes || []).filter(change => change.relation !== "care_transfer");
}

// Keep empty slots: moving the same adjustment to another drug changes the proposal.
function rxDayEvidence(grid, rows, source = grid.viewSource?.() || grid.record) {
  const positions = rows.map(row => row.loadedPosition).filter(Boolean);
  const previous = change => !change.previous?.prescription_id && positions.includes(change.previous?.position);
  const changes = rxDosingChanges(source).filter(change => positions.includes(change.position) || previous(change));
  const previousTarget = changes.some(previous);
  let changeReason = "";
  if (changes.some(c => c.role === "temporary")) changeReason = "臨時";
  else if (changes.some(c => c.role === "bridge")) changeReason = "つなぎ";
  else if (changes.some(c => c.evidence === "change_reason")) changeReason = "変更理由のある訂正";
  else if (previousTarget || changes.some(c => c.relation !== "none" || c.confirmation !== "confirmed" ||
      !c.starts_on || c.ends_on || c.first_timing || c.last_timing || c.timings?.length)) changeReason = "薬ごとの変更あり";
  return {positions, changes, previousTarget, changeReason, adjustments: rows.map(row => grid.dayAdjustment?.(row) || null)};
}

function rxRememberDates(grid, targets, summary, action, restoreBand) {
  const evidence = (rp, input) => input.name === "days" ? JSON.stringify(rxDayEvidence(grid, grid.rowsOf(rp))) : null;
  const records = targets.map(({rp, original, input}) => ({rp, original, input, basis: evidence(rp, input)}));
  grid.history.remember(summary, action, targets.map(item => item.rp), (unchanged, {after, current}) => {
    const kept = [], restored = [], reasons = [];
    for (const {rp, original, input, basis} of records) {
      if (!grid.table.contains(rp)) continue;
      if (basis !== evidence(rp, input)) {
        kept.push("剤" + rp.number);
        reasons.push("剤" + rp.number + "は薬ごとの指示や調整内容が変わったため戻していません。");
        continue;
      }
      if (!unchanged(rp)) {
        kept.push("剤" + rp.number);
        const before = after.get(rp), now = current.get(rp);
        if (!now || rxDateBasis(before, input.name) !== rxDateBasis(now, input.name)) {
          reasons.push("剤" + rp.number + "は" + action + "や薬、用法、日程に変更があるため戻していません。");
          continue;
        }
      }
      // A correction can return to the exact displayed number.
      if (input.rxIndividualEdit !== original.edits[input.name]) {
        if (!kept.includes("剤" + rp.number)) kept.push("剤" + rp.number);
        reasons.push("剤" + rp.number + "は" + action + "の再入力を残しました。");
        continue;
      }
      if (kept.includes("剤" + rp.number)) reasons.push("剤" + rp.number + "は" + action + "だけを戻しました。");
      input.value = input.name === "days" ? original.days : original.start;
      for (const [row, value] of original.batchDays) row.rxBatchDays = value;
      rxNotify(input, {byStaff: true});
      if (input.name === "started_on") {
        rp.startFromBand = original.startFromBand;
        rp.periodOrigin = original.periodOrigin;
      }
      if (unchanged(rp) && original.failure) rp.restorePeriodFailure(original.failure);
      restored.push(input);
    }
    if (restored.length) grid.drawInstructions?.();
    const band = restored.length && restoreBand?.();
    const note = kept.length ? (restored.length ? restored.length + "剤の" + action + "を戻しました。" : "") +
      kept.join("・") + "は個別の変更を残しました。" + reasons.join("") : "";
    return {focus: band || restored[0], note};
  });
}

function rxRpCaption(grid, rp, issues, required) {
  const rows = grid.rowsOf(rp), {form, usage, days, times} = rp.inputs;
  const flags = rp.values().direction.supplements.map(rxSupplementText);
  if (rp.hasSpacing()) flags.push("間隔指定");
  if (rp.periodWarning.textContent) flags.push("期間を確認");
  if (rows.some(row => row.line.pack_exclusion)) flags.push("包外あり");
  if (rows.some(row => row.line.mix_no)) flags.push("混合あり");
  const count = issues.filter(issue => rp.contains(issue.input)).length +
    grid.instructionUnconfirmedForRp(rp, required);
  return ["剤" + rp.number + "・" + rows.length + "薬", usage.value.trim() || RX_EP_FORMS[form.value] || "用法未入力",
    days.value && days.value + "日", times.value && times.value + "回分", ...flags, "要入力" + count + "件"].filter(Boolean).join("　");
}

// Search only the navigation list. Neither form controls nor read positions are
// hidden, detached, disabled or renumbered by a filter.
function rxBatchMatches(grid, issues, text, unresolved) {
  const query = rxDrugKey(text);
  const matches = [], shown = new Set(), hits = new Map();
  const required = new Set(issues.map(issue => issue.input));
  for (const rp of grid.rps()) {
    const caption = rxRpCaption(grid, rp, issues, required);
    const shared = rxDrugKey(caption + " " + rxTimings(rp.values().timings)).includes(query);
    const rows = grid.rowsOf(rp);
    for (const row of rows) {
      const {drug_name, drug_code} = row.inputs;
      if (!shared && !rxDrugKey(drug_name.value + " " + drug_code.value).includes(query)) continue;
      const label = row.drugLabel + "　" + (drug_name.value || "薬剤名なし");
      hits.set(row, {row, rp, caption, label});
      if (!unresolved) {shown.add(row); matches.push(hits.get(row));}
    }
  }
  let reception = 0, unbound = 0;
  // A shared target contributes all matching drugs to the filter, but only
  // one destination to the list, even when it spans several RPs.
  if (unresolved) for (const issue of issues) {
    const {input, prefix, text} = issue;
    const row = rxDrugForField(input), rp = grid.rpOf(input);
    const rows = row ? [row] : rp ? grid.rowsOf(rp) : input.rxTargets?.() || [];
    if (!rows.length) {
      if (input.closest(".rx-date, .rx-reception, .rx-note")) {reception++; continue;}
      if (!issue.pharmacistTarget) unbound++;
      const label = prefix + text;
      if (rxDrugKey(label).includes(query)) matches.push({issue, label, caption: "対象の薬を確認"});
      continue;
    }
    const found = rows.filter(item => hits.has(item));
    if (!found.length) continue;
    const add = (row, entry) => {
      const hit = hits.get(row);
      matches.push({...hit, issue: entry, label: hit.label + "　" + (input.rxTargets ? prefix : "") + entry.text});
    };
    // One shared input can have an Rp-wide problem as well as a reason specific to one drug.
    if (!issue.doseSources || issue.sharedText) {
      found.forEach(item => shown.add(item));
      add(found[0], issue.doseSources ? {...issue, text: issue.sharedText} : issue);
    }
    for (const [source, detail] of issue.doseSources || []) {
      if (!found.includes(source)) continue;
      shown.add(source);
      add(source, {...issue, doseRow: source, text: detail});
    }
  }
  for (const hit of matches) if (hit.rp) hit.hidden = grid.rowsOf(hit.rp).filter(row => !shown.has(row)).length;
  return {matches, shown, reception, unbound};
}

// A bounded selection keeps every result reachable on a short screen. Only the
// selected destination is expanded; Enter in search opens that same destination.
// A reviewed change passes accept and cancel; dismiss runs however the dialog closes.
function rxBatchDialog(trigger, title, patientId, valid, build, {accept = null, cancel = null, dismiss = null} = {}) {
  if (!valid()) return;
  const dialog = el("dialog", null, "action-review rx-batch-dialog", {"aria-label": title});
  const content = el("div", null, "rx-batch-body");
  if (accept) {
    const header = el("div", null, "review-header", el("h2", title), el("p", rxPatient(patientId)[1], "review-subject"));
    const details = el("div", null, "review-details", header, content);
    const actions = el("div", null, "review-actions", cancel, accept);
    dialog.append(el("form", null, "", {onsubmit: event => event.preventDefault()}, details, actions));
  } else {
    const close = el("button", "閉じる", "text-button", {type: "button", onclick: () => dialog.close()});
    dialog.append(el("div", null, "lookup-head", el("h2", title), el("p", rxPatient(patientId)[1]), close), content);
  }
  document.body.append(dialog);
  const finish = proceed => {
    if (!dialog.open) return;
    dialog.close();
    if (valid()) proceed();
  };
  const field = build(content, finish);
  dialog.onkeydown = event => {if (event.key === "Escape") event.stopPropagation();};
  dialog.showModal();
  const watch = watchReviewOwner(trigger, dialog, null);
  dialog.onclose = () => {
    watch?.disconnect();
    dialog.remove();
    dismiss?.();
    if (valid() && (document.activeElement === document.body || dialog.contains(document.activeElement))) trigger.focus();
  };
  field.focus();
  return dialog;
}

function rxBatchNavigator(form, patientId, navigation, readFocus, days, starts) {
  const grid = form.grid;
  return function find(trigger, previous) {
    if (!readFocus.ready()) return;
    const valid = navigation.scope();
    let refreshFinder, unwatch;
    const dialog = rxBatchDialog(trigger, "剤・薬を探す", patientId, valid, (body, finish) => {
      const query = el("input", null, "", {type: "search", "aria-label": "薬名・剤番号・用法・日数・時点", placeholder: "薬名・剤番号・用法・日数・時点"});
      const unresolved = el("input", null, "", {type: "checkbox"});
      const filterLabel = el("span");
      const status = el("p", "", "state-note rx-find-status", {role: "status"});
      const count = text => el("span", text, "rx-find-count");
      const choices = el("select", null, "rx-batch-choices", {"aria-label": "移動先"});
      const detail = el("p", null, "rx-batch-caption");
      const open = el("button", "移動", "button button-primary", {type: "button"});
      const bulk = el("button", "該当する剤の日数を変更", "button", {type: "button"});
      const date = el("button", "開始日を変更", "button", {type: "button"});
      const range = el("select", null, "rx-batch-choices rx-batch-range",
        el("option", "範囲を選ぶ", "", {value: ""}), el("option", "このページで選択", "", {value: "page"}),
        el("option", "選択済み全体", "", {value: "selected"}), el("option", "検索結果のすべて", "", {value: "search"}));
      const field = rxLabeled("日数・開始日の変更範囲", range);
      const note = el("p", "", "rx-batch-caption", {role: "status"});
      let result, selection, dayPlan, startPlan, filter, currentRevision, composing = false;
      const assess = () => {
        const scope = field.hidden ? "search" : range.value;
        const blocked = !!grid.bulkDays || unresolved.checked || !scope;
        dayPlan = !blocked && rxBatchOperation(grid, "days", selection, scope);
        startPlan = !blocked && rxBatchOperation(grid, "started_on", selection, scope);
        // With no table selection, the original search actions also take the
        // user to the field or instruction that needs correcting.
        bulk.disabled = blocked || (field.hidden ? !result.matches.length || !!selection.reason : !dayPlan.allowed);
        date.disabled = blocked || !startPlan.allowed;
        const summary = plan => plan.reason || [plan.count, plan.excluded].filter(Boolean).join("　");
        note.textContent = blocked ? "" : field.hidden ? selection.reason || selection.pending :
          summary(dayPlan) === summary(startPlan) ? "日数・開始日 " + summary(dayPlan) :
            "日数 " + summary(dayPlan) + "　開始日 " + summary(startPlan);
        note.hidden = !note.textContent;
      };
      const selected = () => choices.value !== "" && result.matches[Number(choices.value)];
      const describe = () => {
        const current = selected();
        if (!current) return detail.replaceChildren();
        const text = current.label + "　" + current.caption + (current.hidden ? "　この剤で非表示" + current.hidden + "薬" : "");
        // Preserve the separators in the spoken text. Long names and instructions can still wrap within the dialog.
        detail.replaceChildren(...text.split(/(　+)/).map(part => part.startsWith("　") ? part : count(part)));
      };
      let cleared = false;
      const render = (problems, restore, background = false) => {
        const active = document.activeElement;
        const prior = result;
        result = rxBatchMatches(grid, problems, filter, unresolved.checked);
        const {matches, shown, reception, unbound} = result, total = grid.rows().length;
        // A validation response must not renew an expired batch operation.
        const keepPlan = background && shown.size === prior.shown.size && [...shown].every(row => prior.shown.has(row));
        if (!keepPlan) {
          selection = grid.readSelection(shown);
          field.hidden = !selection.selected.length || unresolved.checked;
          range.value = "";
          assess();
        }
        choices.replaceChildren(...matches.map(({label}, i) => el("option", label, "", {value: String(i)})));
        const index = restore ? matches.findIndex(hit => restore.issue ?
          rxSameReference(hit.issue?.ref, restore.issue.ref) && hit.issue.doseRow === restore.issue.doseRow :
          hit.row === restore.row) : 0;
        cleared = restore ? index < 0 : background && cleared;
        choices.value = !cleared && matches[index] ? String(index) : "";
        choices.disabled = !matches.length;
        open.disabled = !selected();
        const parts = [count(`${shown.size}薬 / 全${total}薬`), "　", count(`非表示${total - shown.size}薬`)];
        const counts = readFocus.issueCounts(problems);
        filterLabel.textContent = counts.corrections ? "要入力・薬剤師の訂正のみ" : "要入力のみ";
        if (unresolved.checked) {
          const lines = counts.inputs - reception - unbound;
          const breakdown = counts.inputs || !counts.corrections ? `（明細${lines}件・受付とメモ${reception}件` +
            (unbound ? `・対象未確定${unbound}件` : "") + "）" : "";
          // Keep each label with its count, allowing a wrap before a breakdown or after a separator.
          const groups = (counts.total + breakdown).split(/(?=（)|(?<=・)/);
          parts.push("　", ...groups.map(count), "　", count(`表示${matches.length}件`));
        }
        if (cleared) parts.push("　修正した項目は現在の検索結果にありません。");
        status.replaceChildren(...parts);
        if (selection.selected.length) status.append(el("br"), el("span",
          `このページで選択 ${selection.page.length}薬 ／ 全選択 ${selection.selected.length}薬` +
          (selection.hidden.length ? `（表示外${selection.hidden.length}薬）` : "")));
        describe();
        if (background && (active === choices || active === open) && active.disabled) query.focus();
      };
      const update = (restore = null) => {
        const problems = readFocus.currentIssues({recheck: !result || !currentRevision()});
        currentRevision = grid.displayRevision();
        filter = query.value;
        render(problems, restore);
      };
      open.onclick = () => {
        const current = selected();
        if (!current || composing) return;
        if (!currentRevision()) {
          update();
          status.textContent = "入力が変わりました。対象を選び直してください。";
          choices.value = "";
          cleared = true;
          open.disabled = true;
          describe();
          return;
        }
        finish(() => {
          if (!readFocus.ready() || current.row && (!grid.table.contains(current.row) || grid.rpOf(current.row) !== current.rp)) return;
          const origin = {label: "検索結果", canRestore: readFocus.ready, restore: same => {
            if (!same) return {heading: trigger, reason: "処方の版が変わりました。もう一度検索してください。"};
            find(trigger, {query: query.value, unresolved: unresolved.checked, current});
            return {handled: true};
          }};
          if (!current.issue) return navigation.move({input: current.row.inputs.drug_name}, origin);
          const live = readFocus.currentIssues().find(issue => rxSameReference(issue.ref, current.issue.ref));
          if (live) readFocus.focus(live, null, origin);
          else trigger.focus();
        });
      };
      const begin = (button, operation, run) => {
        if (button.disabled || !operation) return;
        if (filter !== query.value || unresolved.checked || !field.hidden && operation.range !== range.value || !operation.current()) {
          update();
          note.hidden = false;
          note.textContent = "薬や選択範囲が変わりました。対象を確認して選び直してください。";
          return;
        }
        finish(() => run(trigger, operation));
      };
      bulk.onclick = () => begin(bulk, dayPlan, days);
      date.onclick = () => begin(date, startPlan, starts);
      range.addEventListener("change", assess);
      query.addEventListener("compositionstart", () => {composing = true;});
      query.addEventListener("compositionend", () => {composing = false; update();});
      query.addEventListener("input", event => {if (!event?.isComposing && !composing) update();});
      unresolved.addEventListener("change", () => update());
      choices.addEventListener("change", () => {cleared = !selected(); open.disabled = cleared; describe();});
      query.addEventListener("keydown", event => {
        if (event.key === "Enter" && !event.repeat && !rxEditingKey(event)) {
          event.preventDefault();
          if (!open.disabled) open.click();
        }
      });
      body.append(el("div", null, "hc-inline", query, el("label", null, "rx-batch-check", unresolved, filterLabel)),
        status, choices, detail, field, note, el("div", null, "hc-inline", open, bulk, date));
      if (previous) {
        query.value = previous.query;
        unresolved.checked = previous.unresolved;
      }
      update(previous?.current);
      refreshFinder = problems => {
        // Use the last committed filter even while the user is composing a new query.
        if (dialog.open && valid() && (unresolved.checked || currentRevision())) render(problems, selected(), true);
      };
      return previous && selected() ? choices : query;
    }, {dismiss: () => unwatch?.()});
    if (dialog?.open) unwatch = readFocus.watchIssues(refreshFinder);
  };
}

const RX_SCHEDULE_HISTORY_WARNING = "履歴を照合できません。処方履歴を確認してください";

// Display the server's dates and set differences. Days and dispensed quantities are not dose counts.
function rxScheduleResult(lines, sent, {evidence = false} = {}) {
  const warnings = {
    comparison_unresolved: "開始日・日数・用法を確認してください", schedule_excluded: "定期の服用予定の対象外です",
    drug_changed: "薬が変わりました", shared_scope_changed: "同じ日程の薬が変わりました", basis_changed: "根拠が変わりました",
    fixed_end_moved: "入力した終了日が変わります", fixed_end_exceeded: "入力した終了日を超えます",
    earlier_start_adds_dose: "初回の服用が変更前より早くなります", manual_input_conflict: "手入力した期間と一致しません",
    unconfirmed_shortening_basis: "日数を短くする根拠が未確認です", schedule_intersection_new: "別の指示や予定と重なります",
    target_missing_after: "変更後の対象がありません", added_after_selection: "選択後に追加された薬です",
    shared_rp: evidence ? "この薬だけの試算です。処方内容で同じ剤のほかの薬も確認してください" : "同じ剤の薬をすべて選んでください",
    history_unchecked: RX_SCHEDULE_HISTORY_WARNING,
    effective_days_unconfirmed: "照会後の日数が未確認です",
  };
  const dose = (point, year) => {
    const label = RX_TIMINGS[point?.timing];
    if (!label || !/^\d{4}-\d\d-\d\d$/.test(point?.date)) return "時点不明";
    const [y, m, d] = point.date.split("-");
    return (year ? y + "/" : "") + Number(m) + "/" + Number(d) + label;
  };
  const span = (first, last, year) => {
    const a = dose(first, year), b = dose(last, year);
    return a === b ? a : a + "〜" + b;
  };
  const block = el("div", null, "rx-schedule-impact-list");
  // Compare all evidence, including the actual added and removed slots, not just their counts.
  const shared = new Map();
  for (const {position, ...facts} of lines) {
    const {row, rp, drug} = sent[position - 1];
    const key = JSON.stringify([facts.before, facts.after, facts.diff, facts.decision, facts.reasons]);
    const name = row.drugLabel + "　" + drug.drug_name;
    if (!shared.has(key)) shared.set(key, {rps: new Set(), facts, names: []});
    const group = shared.get(key);
    group.names.push(name);
    group.rps.add(rp.number);
  }
  const priority = ({facts: f}) => f.decision !== "eligible" ? 0 :
    f.diff.previous_end_diff_days != null && f.diff.previous_end_diff_days !== 1 ? 1 : f.diff.comparison_status !== "same" ? 2 : 3;
  const entries = [...shared.values()].sort((a, b) => priority(a) - priority(b)).map(({rps, names, facts}) => {
    const {before, after, diff, reasons} = facts;
    const {added_doses: added, removed_doses: removed, previous_end_diff_days: gap} = diff;
    const year = new Set([before, after].flatMap(item => [item.first_dose, item.last_dose])
      .filter(Boolean).map(point => point.date.slice(0, 4))).size > 1;
    const range = item => item.status === "resolved" && Number.isInteger(item.planned_doses) ?
      span(item.first_dose, item.last_dose, year) + "　" + item.planned_doses + "回" +
        (Number.isSafeInteger(item.dosing_days) && item.dosing_days > 0 ? "（服用" + item.dosing_days + "日）" : "") : "未確定";
    const comparable = ["same", "changed"].includes(diff.comparison_status) && before.status === "resolved" && after.status === "resolved";
    const shifts = [];
    if (comparable) {
      if (removed.length) shifts.push("減る " + removed.length + "回");
      if (added.length) shifts.push("増える " + added.length + "回");
      if (!shifts.length) shifts.push(diff.comparison_status === "same" ? "服用予定は同じ" : "服用時点を確認");
    } else shifts.push(diff.comparison_status === "excluded" ? "予定の対象外" : "比較できません");
    if (gap > 1) shifts.push("前回との空白 " + (gap - 1) + "日");
    if (gap === 0) shifts.push("初回が前回の終了日と同日");
    if (gap < 0) shifts.push("初回が前回の終了日より" + -gap + "日前");
    const scope = rps.size === 1 ? "剤" + [...rps][0] : rps.size + "剤";
    const head = names.length === 1 ? names[0] : scope + "・" + names.length + "薬" + (comparable ? "（1薬あたり）" : "");
    const root = el("div", null, "rx-schedule-impact-item", el("strong", head),
      el("span", shifts.join("　"), priority({facts}) < 2 || !comparable ? "hc-caution" : ""));
    if (added.length || removed.length || !comparable && (before.first_dose || after.first_dose)) {
      root.append(el("div", null, "rx-schedule-impact-range", el("span", "変更前　" + range(before)), el("span", "変更後　" + range(after))));
    }
    const issues = new Set(reasons.map(code => code === "comparison_unresolved" && !before.starts_on ?
      "変更前の開始日が未入力です" : Object.hasOwn(warnings, code) ? warnings[code] : "服用期間と用法を確認してください"));
    if (issues.size) root.append(el("p", [...issues].join("。") + "。", "hc-caution"));
    const detail = el("details", null, "", el("summary", names.length > 1 ? "対象の薬と服用時点" : "服用時点"));

    if (comparable) for (const [title, points] of [["減る予定", removed], ["増える予定", added]]) {
      if (!points.length) continue;
      detail.append(el("p", title + "　" + span(points[0], points.at(-1), true)));
      if (points.length > 2) detail.append(el("details", null, "", el("summary", title + "をすべて見る（" + points.length + "回）"),
        el("p", points.map(item => dose(item, year)).join("、"))));
    }
    if (comparable && !added.length && !removed.length) detail.append(el("p", range(after)));
    if (names.length > 1) for (const name of names) detail.append(el("p", name));
    if (detail.children.length > 1) root.append(detail);
    return root;
  });
  const shown = Math.max(1, [...shared.values()].filter(group => priority(group) < 2).length);
  block.append(...entries.slice(0, shown));
  if (entries.length > shown) block.append(el("details", null, "", el("summary", "ほかの服用予定（" + (entries.length - shown) + "件）"), ...entries.slice(shown)));
  return block;
}

// One active read per form. Replacing the selection retires its timer, its answer and any pending recheck.
function rxScheduleImpact(form, capture) {
  const {grid} = form;
  let active, editing;
  function clear(owner) {
    if (!active) return;
    clearTimeout(active.timer);
    active.recheck = null;
    // Only an outside interruption can leave an unfinished input behind.
    active.onState?.("retired", owner === active.box ? undefined : active.state);
    active.box.replaceChildren();
    if (active.direct) active.box.remove();
    active = null;
  }
  function refresh() {
    if (active && !active.live()) clear();
  }
  function targetDetails(result, sent) {
    const labels = {
      operation_mismatch: "変更内容", scope_mismatch: "対象・閲覧範囲", drug_changed: "薬の入れ替え", versions_mismatch: "記録の版",
      usage_mismatch: "薬・用法", change_date_mismatch: "変更日", shared_mismatch: "剤・調剤方法",
      exclusions_mismatch: "対象外の条件", period_mismatch: "服用期間", supply_mismatch: "処方日数・残薬・交付案",
      basis_mismatch: "試算の根拠", basis_changed: "試算の根拠", preview_mismatch: "前回の試算", revision_changed: "試算の版",
    };
    const reasons = result?.validation?.stale_reasons;
    const changes = new Set(Array.isArray(reasons) ? reasons.filter(code => Object.hasOwn(labels, code)).map(code => labels[code]) : []);
    const details = [];
    if (changes.size) details.push(el("p", "変更点　" + [...changes].join("、")));
    // Removed positions refer only to the previous selection. Never look them up in the current grid.
    const removed = result?.removed_target_positions;
    if (Array.isArray(removed)) {
      const rows = removed.filter(n => Number.isSafeInteger(n) && n > 0);
      if (rows.length) details.push(el("p", "選択から外れた行（変更前）　" + rows.map(n => n + "行目").join("、")));
    }
    // These are the server's current candidates, never a replacement for the operator's selection.
    for (const [label, groups] of [["引き続き対象", result?.continued_targets], ["自動反映の対象外", result?.dropped_targets],
      ["新しい候補（未選択）", result?.newly_eligible_lines]]) {
      if (!Array.isArray(groups) || !groups.length) continue;
      const names = new Set();
      for (const group of groups) {
        const positions = Array.isArray(group?.positions) ? group.positions : [group?.position];
        for (const n of positions) {
          const item = Number.isSafeInteger(n) && sent[n - 1];
          if (item) names.add(group.positions ? "剤" + item.rp.number : item.row.drugLabel + "　" + item.drug.drug_name);
        }
      }
      if (!names.size) continue;
      const items = [...names].join("、");
      details.push(names.size > 4 ? el("details", null, "", el("summary", label + "（" + names.size + (groups[0]?.positions ? "剤" : "薬") + "）"),
        el("p", items)) : el("p", label + "　" + items));
    }
    return details;
  }
  function proposal(input, field, valid, {verified, onState, onError} = {}) {
    const evidence = field === "effective_days" || field === "on_hand_days";
    const box = el("section", null, "rx-schedule-impact", {"aria-label": "服用予定の変化"});
    const status = el("p", "", "hc-quiet", {role: "status"});
    const reset = () => {if (active?.box === box) clear(box);};
    function show(targets, value, prior = null, retry = false) {
      clear();
      if (!targets.length || !value && !prior) return;
      const requested = input.value;
      const keys = targets.flatMap(item => item.rows.map(row => [row, row.dataset.key, item.rp]));
      const plan = new Set(keys.map(([row]) => row));
      const sameRows = () => keys.every(([row, key, rp]) => row.dataset.key === key && grid.rpOf(row) === rp);
      const live = () => box.isConnected && input.value === requested && sameRows() && valid() &&
        (!box.closest("dialog") || box.closest("dialog").open);
      const run = active = {input, box, live, onState, direct: Boolean(prior || evidence)};
      const state = value => {run.state = value; onState?.(value);};
      state("waiting");
      const current = () => active === run && run.live();
      function explain(text, details = []) {
        state("blocked");
        run.recheck = null;
        if (verified) {
          reset();
          verified(false, text);
          return;
        }
        status.textContent = text;
        box.replaceChildren(status, ...details);
        if (!run.direct) box.append(el("button", "現在の内容で再試算", "text-button", {type: "button", onclick: () => {
          if (active !== run || !live()) return;
          input.focus();
          show(targets, value, null, true);
        }}));
      }
      async function read(accept) {
        if (!current()) return;
        state("loading");
        status.textContent = accept ? "反映前に服用予定を照合しています…" : "服用予定を計算しています…";
        if (!accept) box.replaceChildren(status);
        try {
          const request = capture();
          if (!request) throw new Error();
          const {sent, lines} = request;
          const positions = [], changes = [], baseline = [...lines];
          sent.forEach(({rp, row}, i) => {
            if (!plan.has(row)) return;
            const position = i + 1;
            if (evidence && row.loadedPosition !== position) throw new Error();
            if (prior) baseline[i] = {...lines[i], ...prior.get(rp)};
            if (rxEqual(baseline[i][field], value)) return;
            positions.push(position);
            changes.push(evidence ? {position, ...value} : {position, [field]: value});
          });
          if (!positions.length) return explain("変更する薬がありません。対象を選び直してください。");
          if (keys.some(([row]) => row.inputs.drug_name.value.trim() && !sent.some(item => item.row === row))) throw new Error();
          const kind = field === "days" || field === "started_on" ? field : "line";
          const operation = {kind, targets: {positions}};
          if (kind === "days" || evidence) operation.days_input = evidence ? field : "prescription_days";
          const query = {operation, changes};
          if (accept) {
            query.expected_revision = run.revision;
            if (run.recheck) query.expected_recheck = run.recheck;
          }
          run.live = () => live() && request.current();
          if (!current()) {reset(); return;}
          const result = await request.read(baseline, query);
          if (!current()) {if (active === run) clear(); return;}
          const validation = result?.validation;
          // A stale projection cannot supply dose comparisons. Keep the reason for the hold.
          const explainChange = text => {
            const unchecked = item => Array.isArray(item?.reasons) && item.reasons.includes("history_unchecked");
            if (Array.isArray(result?.dropped_targets) && result.dropped_targets.some(unchecked) ||
                Array.isArray(result?.lines) && result.lines.some(line => positions.includes(line?.position) && unchecked(line))) {
              text += RX_SCHEDULE_HISTORY_WARNING + "。";
            }
            return explain(text, targetDetails(result, sent));
          };
          if (field === "on_hand_days" && (validation?.stale || !Array.isArray(validation?.unverified_supply_positions) ||
              validation.unverified_supply_positions.length)) {
            return explain("使用記録を確認できません。");
          }
          if (validation?.stale || accept && (result?.revision !== run.revision || run.recheck && !rxEqual(result?.recheck, run.recheck)) ||
              validation?.current_revision !== undefined && validation.current_revision !== result?.revision) {
            return explainChange("根拠が変わりました。変更は反映していません。");
          }
          if (!/^[a-f0-9]{64}$/.test(result?.revision) || !Array.isArray(result.lines) || validation?.partial_allowed !== false ||
              validation.stale !== false || typeof validation.applicable !== "boolean" || result.lines.length !== lines.length ||
              (result.operation && (result.operation.kind !== kind || operation.days_input && result.operation.days_input !== operation.days_input ||
                !rxEqual([...result.operation.targets.positions].sort((a, b) => a - b), positions))) ||
              result.lines.some((line, i) => line?.position !== i + 1 ||
                !positions.includes(i + 1) && line.decision !== "outside_scope")) throw new Error();
          const selected = positions.map(n => result.lines[n - 1]);
          if (selected.some(line => !Array.isArray(line.reasons) || !["eligible", "hold", "excluded"].includes(line.decision) ||
              ![line.before, line.after].every(period => ["resolved", "unresolved", "excluded"].includes(period?.status)) ||
              !["same", "changed", "unresolved", "excluded", "added", "removed"].includes(line.diff?.comparison_status) ||
              !Array.isArray(line.diff?.added_doses) || !Array.isArray(line.diff?.removed_doses))) throw new Error();
          if (evidence) {
            const line = selected[0], days = line.input?.after?.days_inputs;
            if (days?.[field] !== value[field] || (days.dispensing_plan_days ?? null) !== (value.dispensing_plan_days ?? null) ||
                field === "effective_days" && days.effective_days_confirmed !== true) {
              return explain("日数と服用予定を照合できません。残薬調整を再読み込みしてください。");
            }
            state("ready");
            verified?.(true);
            status.textContent = field === "effective_days" ? "照会後の処方日数で試算" :
              value.dispensing_plan_days == null ? "手持ちの使用記録で試算（処方日数は同じ）" :
                `手持ち${value.on_hand_days}日分・交付案${value.dispensing_plan_days}日分で試算（処方日数は同じ）`;
            box.replaceChildren(status, rxScheduleResult(selected, sent, {evidence}));
            return;
          }
          const eligible = line => line.decision === "eligible" && !line.reasons.length &&
            ["same", "changed"].includes(line.diff.comparison_status) && line.before.status === "resolved" && line.after.status === "resolved";
          const applicable = validation.applicable && selected.every(eligible);
          // Only a missing start can leave a row for manual entry. Recheck the
          // whole selection, including dated medicines, against the same revision.
          const undated = selected.filter(line => line.decision === "hold");
          const missingStart = (period, reasons) => period.status === "unresolved" && !period.starts_on &&
            Array.isArray(reasons) && reasons.length && reasons.every(code => ["start_unknown", "start_missing", "issue_day_not_start"].includes(code));
          const manual = !prior && !validation.applicable && undated.length && selected.every(line => eligible(line) ||
            line.decision === "hold" && !baseline[line.position - 1].started_on && line.diff.comparison_status === "unresolved" &&
            line.reasons.length === 1 && line.reasons[0] === "comparison_unresolved" &&
            missingStart(line.before, line.input?.before?.unresolved_reasons) &&
            (field === "started_on" ? line.after.status === "resolved" && line.after.starts_on === value :
              missingStart(line.after, line.input?.after?.unresolved_reasons)));
          const manualPositions = undated.map(line => line.position);
          if (accept) {
            if (!(applicable || manual) || !rxEqual(manualPositions, run.manualPositions))
              return explainChange("服用予定が変わりました。変更は反映していません。");
            clear();
            accept();
            return;
          }
          // Only this proposal can return the opaque evidence. Older servers provide just a revision.
          if (!run.direct && result.recheck !== undefined) {
            if (!result.recheck || typeof result.recheck !== "object" || Array.isArray(result.recheck)) throw new Error();
            if (applicable || manual) run.recheck = result.recheck;
          }
          run.revision = result.revision;
          run.manualPositions = manualPositions;
          state(applicable || manual ? "ready" : "blocked");
          status.textContent = prior ? "服用予定の変化（未保存）" : applicable ? "服用予定の試算" :
            manual && undated.length < selected.length ? "開始日が未入力の薬は服用予定が未確定です。" :
            manual ? "服用予定は未確定。" + (field === "days" ? "日数" : "開始日") + "だけを入力します。" :
              "まとめて反映できません。対象の剤を個別に確認してください。";
          const details = !prior && !applicable && !manual ? targetDetails(result, sent) : [];
          box.replaceChildren(status, ...details, rxScheduleResult(selected, sent));
        } catch (error) {
          // A denial belongs to the owner of the read, even after the proposed value changes.
          if (onError?.(error)) return;
          if (current()) explain("服用予定を確認できません。日数・開始日・用法を確認してください。");
          else if (active === run && evidence) clear();
        }
      }
      run.read = read;
      if (retry) read();
      else run.timer = setTimeout(() => read(), 320);
    }
    function apply(accept) {
      const run = active;
      if (run?.box !== box) {
        status.textContent = "処方が変わりました。対象を選び直してください。";
        box.replaceChildren(status);
        return;
      }
      if (!run.live()) {reset(); return;}
      if (run.state === "ready") return run.read(accept);
      if (run.state === "waiting") {
        clearTimeout(run.timer);
        run.read();
      }
      box.scrollIntoView?.({block: "nearest"});
    }
    return {box, show, apply, reset};
  }

  // Keep the old values only while editing this field. The input itself follows the usual undo and save paths.
  form.addEventListener("focusin", ({target}) => {
    if (editing?.input === target) return;
    const previous = editing;
    editing = null;
    const field = target?.name?.startsWith("timing-") ? "timings" : target?.name;
    if (!["days", "started_on", "ended_on", "timings"].includes(field)) return;
    const rp = grid.rpOf(target);
    if (!rp || field !== "timings" && rp.inputs[field] !== target) return;
    if (field === "timings" && previous?.rp === rp && previous.field === field) {
      editing = {...previous, input: target};
      return;
    }
    const before = rp.values();
    editing = {input: target, rp, field, value: before[field], rows: grid.rowsOf(rp),
      prior: new Map([[rp, {[field]: field === "ended_on" ? rp.enteredEnd() : before[field]}]])};
  });
  form.addEventListener("input", event => {
    const edit = editing;
    if (!edit || event.target !== edit.input || event.rxFilled || event.draftRestored || grid.applyingDays) return;
    const {input, rp, field, rows, prior} = edit;
    clear();
    const value = rp.values()[field];
    if (event.isComposing || !value || rxEqual(value, edit.value) || input.validity?.valid === false) return;
    const current = () => grid.rpOf(input) === rp && rows.every(row => grid.rpOf(row) === rp);
    const panel = proposal(input, field, current);
    const host = input.closest(field === "days" ? ".rx-instructions" : ".rx-detail-group");
    host?.append(panel.box);
    panel.show([edit], value, prior);
  });
  return {proposal, clear, refresh, get direct() {return active?.direct ? active : null;}};
}

// Only manually entered band dates follow onto a new Rp.
function rxBatchStarts(grid, band, input, changed, patientId) {
  const status = el("p", null, "rx-start-plan hc-quiet", {role: "status"});
  band.append(status);
  let prior = input.value;
  const refresh = () => {
    if (grid.bulkStart && !input.validity?.badInput && input.value !== grid.bulkStart.value) dismiss();
    if (!grid.bulkStart && !input.validity?.badInput) prior = input.value;
    const {targets, count, excluded} = rxBatchSummary(rxBatchPlan(grid, "started_on"));
    const dates = [...new Set(targets.map(item => item.before || "未入力"))];
    const text = [count, dates.length === 1 && dates[0], grid.bulkStart && "→ " + grid.bulkStart.value + "（未反映）", excluded].filter(Boolean).join("　");
    if (status.textContent !== text) status.textContent = text;
  };
  const changesStart = (item, value, follow) => item.before !== value || !follow && item.rp.periodOrigin === "auto";
  const write = (targets, value, follow) => {
    const origin = follow ? grid.bandOrigin ?? "unknown_draft" : "manual";
    const changes = targets.filter(item => changesStart(item, value, follow) &&
      !(origin !== "manual" && item.rp.periodOrigin === "cleared"));
    if (origin !== "manual" && changes.length) grid.usedStartReference = true;
    for (const item of changes) {
      item.original = rxBatchPeriod(item.rp);
      item.input.value = value;
      item.rp.periodOrigin = origin;
      item.rp.startFromBand = follow;
      item.rp.refreshPeriod();
    }
    return changes;
  };
  const choose = (trigger, operation) => {
    const valid = grid.operationScope();
    const plan = operation.plan;
    const {targets, count, excluded} = rxBatchSummary(plan);
    let impact;
    rxBatchDialog(trigger, "開始日を変更", patientId, valid, (body, done) => {
      const date = el("input", null, "", {type: "date", "aria-label": "変更後の開始日"});
      const status = el("p", "", "state-note", {role: "status"});
      const before = el("select", null, "", {"aria-label": "変更する剤と現在の開始日"});
      for (const item of targets) before.append(el("option", "剤" + item.rp.number + "　" +
        (item.before || "未入力") + "　" + item.rows.length + "薬"));
      before.hidden = !targets.length;
      const accept = el("button", "開始日を反映", "button button-primary", {type: "button"});
      impact = grid.scheduleImpact.proposal(date, "started_on", () => valid() && operation.current());
      const show = () => {
        const same = date.value && !targets.some(item => changesStart(item, date.value, false));
        accept.disabled = !date.value || same;
        impact.show(targets, accept.disabled ? null : date.value);
        const dates = [...new Set(targets.map(item => item.before || "未入力"))];
        const from = dates.length === 1 ? dates[0] : "剤ごとの開始日";
        status.textContent = !targets.length ? "対象の剤がありません。" : same ? "開始日は同じです。" :
          from + " → " + (date.value || "日付を選ぶ");
      };
      accept.onclick = () => {
        if (accept.disabled) return;
        if (!valid()) {
          status.textContent = "処方の編集権限と受付を確認してください。";
          return;
        }
        if (!operation.current()) {
          status.textContent = "対象の薬や指示が変わりました。閉じて対象を選び直してください。";
          return;
        }
        impact.apply(() => done(() => {
          // A chosen subset must not change the default for newly added medicines.
          const changes = write(targets, date.value, false);
          if (!changes.length) return;
          rxRememberDates(grid, changes, changes.length + "剤の開始日 → " + date.value, "開始日");
          grid.edited();
        }));
      };
      date.addEventListener("input", show);
      body.append(el("p", ["対象 " + count, operation.outside, excluded].filter(Boolean).join("　")), before, status,
        rxLabeled("対象の全剤に入れる開始日", date), impact.box, accept);
      show();
      return targets.length ? date : body.closest("dialog").querySelector("button");
    }, {dismiss: () => impact.reset()});
  };
  // The draft and newly promoted RPs must never inherit an unverified change.
  input.draftInvalid = () => Boolean(grid.bulkStart);
  const dismiss = () => {
    const pending = grid.bulkStart;
    if (!pending) return;
    grid.bulkStart = null;
    pending.impact.reset();
    pending.panel.remove();
    if (pending.undo && grid.history.bar.contains(pending.undo)) grid.history.bar.hidden = false;
  };
  const commit = (targets, value, excluded) => {
    const before = prior, beforeOrigin = grid.bandOrigin;
    dismiss();
    prior = value;
    grid.bandOrigin = value ? "manual" : undefined;
    const changes = value ? write(targets, value, true) : [];
    if (changes.length) {
      const summary = [changes.length + "剤の開始日　" + (before || "未入力") + " → " + value, excluded].filter(Boolean).join("　");
      rxRememberDates(grid, changes, summary, "開始日", () => {
        if (input.value === value) {
          input.value = prior = before;
          grid.bandOrigin = beforeOrigin;
        }
        return input;
      });
      if (!band.closest(".tabbed-panel")?.hidden) band.append(grid.history.bar);
    }
    changed();
  };
  const propose = (retry = false) => {
    dismiss();
    const value = input.value;
    const plan = rxBatchPlan(grid, "started_on");
    const {targets, excluded} = rxBatchSummary(plan);
    const edits = targets.filter(item => item.before !== value);
    // Entering a first date has no earlier schedule to compare. It remains a manual entry.
    if (!retry && (!value || !edits.some(item => item.before && item.rows.some(row => row.inputs.drug_name.value.trim())))) {
      commit(targets, value, excluded);
      return;
    }
    const valid = grid.operationScope(), stale = rxBatchStale(grid, "started_on", plan);
    const apply = el("button", "開始日を反映", "button", {type: "button", disabled: true});
    const cancel = el("button", "変更を取り消す", "text-button", {type: "button"});
    let retired = false;
    const current = () => valid() && !stale() && !input.validity?.badInput && grid.bulkStart?.impact === impact;
    const impact = grid.scheduleImpact.proposal(input, "started_on", current, {onState: state => {
      retired = state === "retired";
      apply.disabled = state !== "ready" && !retired;
      apply.textContent = retired ? "現在の内容で再試算" : "開始日を反映";
    }});
    const panel = el("div", null, "rx-starts", impact.box, apply, cancel);
    const undo = !grid.history.bar.hidden && grid.history.bar.querySelector("button");
    if (undo) grid.history.bar.hidden = true;
    grid.bulkStart = {impact, panel, value, undo};
    band.append(panel);
    apply.onclick = async () => {
      if (apply.disabled || grid.bulkStart?.impact !== impact || !valid() || input.value !== value) return;
      if (!current() || retired) {
        input.focus();
        propose(true);
        return;
      }
      const ownsFocus = () => document.activeElement === apply || document.activeElement === document.body;
      await impact.apply(() => {
        const restore = ownsFocus();
        commit(edits, value, excluded);
        rxNotify(input, {byStaff: true});
        if (restore) input.focus();
      });
      if (grid.bulkStart?.impact === impact && ownsFocus()) impact.box.querySelector("button")?.focus();
    };
    cancel.onclick = () => {
      if (grid.bulkStart?.impact !== impact) return;
      dismiss();
      input.value = prior;
      changed();
      rxNotify(input);
      input.focus();
    };
    if (!edits.length) impact.box.append(el("p", "変更する剤がありません。変更を取り消してください。", "hc-quiet"));
    else if (edits.some(item => item.rows.some(row => !row.inputs.drug_name.value.trim()))) {
      impact.box.append(el("p", "変更を取り消し、処方内容で薬品名を入力してください。", "hc-caution"));
    } else impact.show(edits, value);
    changed();
  };
  const apply = only => {
    if (only) {
      const value = grid.bulkStart ? prior : input.value;
      if (!value || input.validity?.badInput) return;
      const targets = rxBatchPlan(grid, "started_on").filter(item => item.rp === only && !item.reason);
      if (write(targets, value, true).length) changed();
      return;
    }
    if (input.validity?.badInput) {grid.bulkStart?.impact.reset(); return;}
    propose();
  };
  input.addEventListener("input", event => {
    if (event.draftRestored) {
      dismiss();
      prior = input.value;
    } else if (!event.rxFilled) apply();
    // Row restoration can supply the band origin later in the same draft dispatch.
    if (event.draftRestored && prior) Promise.resolve().then(() => {
      if (grid.bandOrigin !== "manual") grid.usedStartReference = true;
    });
  });
  input.addEventListener("change", () => {
    if (input.value !== (grid.bulkStart?.value ?? prior)) apply();
  });
  const continuation = previousMatch => rxBatchCourseAssessment(grid, {previousMatch}).items;
  const changeGroup = (trigger, date, current) => {
    const scope = new Set(grid.rows().filter(row => {
      const rp = grid.rpOf(row);
      return rp.periodOrigin === "auto" && rp.inputs.started_on.value === date;
    }));
    const plan = rxBatchPlan(grid, "started_on", scope, "continuation");
    const stale = rxBatchStale(grid, "started_on", plan, scope, "continuation");
    const outside = rxBatchSummary(plan).targets.filter(item => item.rows.some(row => row.dataset.pageAway)).length;
    choose(trigger, {plan, outside: "うち表示外 " + outside + "剤", current: () => current() && !stale()});
  };
  // The previous end explains the selection. It is never a proposed start.
  const reference = (trigger, initial, current, reveal, refresh) => {
    const valid = grid.operationScope();
    const plan = rxBatchPlan(grid, "started_on");
    const stale = rxBatchStale(grid, "started_on", plan);
    const available = plan.filter(item => initial.candidates.has(item.rp) && !item.reason && !item.before);
    if (!valid() || !current() || available.length !== initial.candidates.size) return;
    const reasons = {
      prn_not_eligible: "頓服", injection_not_eligible: "注射", explicitly_cleared: "日付を消去済み",
      mixed_rp: "対象外の薬を含む剤",
      different_previous_end: "前回の終了日が異なる", residual_conflict: "残薬と不一致", residual_unknown: "残薬が不明",
      schedule_unknown: "服用日が不明", schedule_unconfirmed: "日程が未確定", mid_course_change: "途中変更あり",
      new_or_added_line: "新規・追加薬", duplicate: "重複あり", existing_period_preserved: "期間を入力済み",
      manual_edited: "手入力済み", original_start_specified: "原本指定あり",
    };
    const {source} = initial;
    let impact;
    rxBatchDialog(trigger, "定期の開始日を指定", patientId, valid, (body, done) => {
      const label = source.unconfirmed_reason.has_non_regular_mix ? "頓服などを含む・期間未確定" : "期間未確定";
      const choices = el("div", null, "rx-prep-members", {role: "group", "aria-label": "開始日を入れる剤"});
      const outside = el("p", "", "hc-quiet");
      const date = el("input", null, "", {type: "date"});
      const apply = el("button", "選んだ剤に反映", "button button-primary", {type: "button", disabled: true});
      const status = el("span", "", "hc-quiet", {role: "status"});
      const checks = new Map();
      const selected = () => available.filter(item => checks.get(item)?.checked);
      const live = () => body.closest("dialog")?.open && valid() && current() && !stale();
      let day = source.reference_previous_ended_on, generation = 0, requested = [];
      impact = grid.scheduleImpact.proposal(date, "started_on", () =>
        live() && requested.length === selected().length && selected().every((target, i) => target === requested[i]));
      const update = () => {
        generation++;
        requested = selected();
        status.textContent = requested.length + " / " + checks.size + "剤";
        apply.disabled = !requested.length || !date.value || date.validity?.valid === false;
        impact.show(requested, apply.disabled ? null : date.value);
      };
      const show = ({source, eligible}) => {
        for (const item of available) {
          if (!eligible.has(item.rp)) continue;
          const check = el("input", null, "", {type: "checkbox"});
          checks.set(item, check);
          check.addEventListener("change", update);
          const names = item.rows.map(row => row.inputs.drug_name.value).join("、");
          choices.append(el("label", null, "rx-batch-check", check, el("span", null, "rx-batch-caption",
            el("strong", "剤" + item.rp.number + "　" + names), "　" + item.rp.inputs.days.value + "日分")));
        }
        const excluded = source.excluded_rps.filter(row => day || !available.some(item => item.rp.number === row.rp_no))
          .map(row => {
            const code = Object.keys(reasons).find(key => row.reasons.includes(key));
            return "剤" + row.rp_no + "　" + (reasons[code] || "個別に確認");
          });
        outside.textContent = excluded.length ? "対象外　" + excluded.join(" ／ ") : "";
        date.disabled = !checks.size;
        if (day) update();
        else status.textContent = "前回の終了日を選んでください。";
      };
      // Switching dates retires both the schedule and any delayed preview, even on a round trip.
      const verify = async proceed => {
        const turn = ++generation;
        apply.disabled = true;
        status.textContent = "前回の記録と対象を照合しています…";
        const latest = await refresh(day).catch(() => null);
        if (turn !== generation || !body.closest("dialog")?.open) return;
        if (!latest || !live()) {
          status.textContent = "前回の記録と対象を照合できません。閉じて処方内容を確認してください。";
          return;
        }
        proceed(latest);
      };
      const context = el("p", "処方" + source.reference_prescription_id + "・第" + source.reference_previous_version + "版　" + label, "hc-quiet");
      let first;
      if (source.reference_end_groups) {
        const title = "前回の終了日";
        const dates = el("div", null, "rx-prep-members", {role: "radiogroup", "aria-label": title});
        body.append(el("strong", title), context, dates);
        for (const {ended_on, rp_nos} of source.reference_end_groups) {
          const radio = el("input", null, "", {type: "radio", name: "rx-reference-end", value: ended_on, checked: day === ended_on});
          if (!first || radio.checked) first = radio;
          dates.append(el("label", null, "rx-batch-check", radio,
            el("span", ended_on + "まで　" + rp_nos.map(n => "剤" + n).join("・"))));
          radio.addEventListener("change", () => {
            if (!radio.checked || !live()) return;
            day = ended_on;
            impact.reset();
            checks.clear();
            choices.replaceChildren();
            outside.textContent = "";
            date.value = "";
            date.disabled = true;
            verify(show);
          });
        }
      } else body.append(el("strong", "前回の記録　" + day + "まで"), context);
      body.append(choices, outside, rxLabeled("今回の開始日", date), impact.box, el("div", null, "hc-inline", status, apply));
      date.addEventListener("input", update);
      date.addEventListener("change", update);
      apply.onclick = () => {
        if (apply.disabled || !date.value || date.validity?.valid === false || !selected().length) return;
        if (!live()) {
          status.textContent = "対象が変わりました。閉じて選び直してください。";
          apply.disabled = true;
          return;
        }
        const targets = selected(), value = date.value;
        const commit = () => done(() => {
          const changes = write(targets, value, false);
          if (!changes.length) return;
          // This is a manual choice, but the operator consulted an unconfirmed record.
          grid.usedStartReference = true;
          const summary = changes.map(item => "剤" + item.rp.number).join("・") +
            "　開始日 " + value + "（前回第" + source.reference_previous_version + "版を参照）";
          rxRememberDates(grid, changes, summary, "開始日");
          grid.edited();
          reveal(changes[0].input);
        });
        impact.apply(() => verify(commit));
      };
      show(initial);
      return first || checks.values().next().value;
    }, {dismiss: () => impact.reset()});
  };
  return {refresh, apply, choose, continuation, changeGroup, reference};
}

// Group the live prescription fields, keeping the plan (and its instruction facts)
// intact for rxBatchStale. Loaded positions belong to one source version only.
function rxDayCandidates(form, plan) {
  const {grid} = form, source = grid.viewSource?.() || grid.record;
  const kind = form.querySelector('[name="prescription_kind"]').value;
  const saved = Boolean(source?.prescription_id);
  const regular = saved && source.prescription_kind === "regular" && kind === "regular";
  const hasDecisions = rxDosingChanges(source).length > 0;
  const sameDrug = row => {
    const line = source?.lines?.[row.loadedPosition - 1];
    return line?.line_kind === "regular" && line.drug_code && line.drug_code === row.inputs.drug_code.value.trim() &&
      line.code_system === row.inputs.code_system.value && line.drug_name === row.inputs.drug_name.value.trim();
  };
  const groups = new Map();
  const items = plan.map(item => {
    const {rp, rows, input, before} = item;
    const evidence = rxDayEvidence(grid, rows, source);
    const {positions, changes, adjustments} = evidence;
    const previous = [...new Set(positions.map(n => source?.lines?.[n - 1]?.days).filter(n => n != null))];
    const numbers = [...new Set(positions.map(n => source?.rp_numbers?.[n - 1]).filter(Boolean))];
    const adjusted = adjustments.filter(Boolean);
    const {started_on: start, ended_on: end} = rp.inputs;
    const [, endDerived, endCleared] = rp.draftDates();
    let reason = item.reason;
    if (!reason) {
      if (kind === "temporary") reason = "臨時";
      else if (evidence.changeReason) reason = evidence.changeReason;
      else if (adjusted.length) {
        const delivery = adjusted.every(a => a.kind === "dispensing");
        const days = [...new Set(adjusted.map(a => a.days).filter(Number.isInteger))];
        reason = delivery ? "交付量のみ調整" + (days.length ? "（交付" + days.join("・") + "日分）" : "") : "処方日数の調整あり";
      } else if (!before) reason = "日数未入力";
      else if (!/^[1-9][0-9]{0,2}$/.test(before) || input.validity?.valid === false) reason = "日数を確認";
      else if (start.validity?.badInput || end.validity?.badInput) reason = "日付を入力途中";
      // A drug still awaiting its name shares the course's days; a blank row does not.
      else if (rows.some(row => !row.inputs.drug_name.value.trim() && !grid.needsName(row))) reason = "薬剤名未入力";
    }
    // A split keeps the drug rows, including new ones without a source position.
    const entered = rows.some(row => row.rxDaysEntered);
    const changed = rows.some(row => row.loadedPosition &&
      (row.rxBatchDays ?? String(source?.lines?.[row.loadedPosition - 1]?.days ?? "")) !== before);
    const added = positions.length !== rows.length;
    // A regular source without per-drug decisions keeps its original defaults. When
    // decisions exist, every drug in the course needs its own confirmed continuation.
    const continuing = !hasDecisions || (changes.every(c => c.role === "continue" && c.evidence === "prescription") &&
      positions.every(n => changes.some(c => c.position === n)));
    const edited = entered || changed || added;
    const preselect = !reason && !edited && regular && continuing && rows.every(sameDrug);
    // The direct input remains available for uniform manual and unedited scanned prescriptions.
    const needsChoice = !reason && !preselect && (saved || hasDecisions || source != null && edited);
    const note = entered ? "日数を個別に入力済み" : changed ? "日数を変更済み" :
      added && source ? "今回追加した薬あり" : changes.some(c => c.role === "new") ? "読み込み元に新規薬あり" :
      "定期継続を確認できず";
    const origin = previous.some(n => String(n) !== before) ?
      (source === grid.record ? "読込時" : "前回") + previous.join("・") + "日" : "";
    const labels = [before && before + "日分", start.value ? start.value + "開始" : "開始日未入力",
      endCleared ? "終了日を消去済み" : end.value && !endDerived ? end.value + "終了（個別入力）" : "",
      origin, !reason && !preselect && note];
    const names = rows.map(row => row.inputs.drug_name.value || "薬名未入力").join("、");
    const number = "剤" + rp.number + (numbers.some(n => n !== rp.number) ? "（元の剤" + numbers.join("・") + "）" : "");
    const label = number + "　" + names, detail = labels.filter(Boolean).join("　");
    const stamp = JSON.stringify([rp.number, evidence, kind, preselect, needsChoice, input.rxIndividualEdit, input.value, reason,
      rxBatchState(grid, rp, plan.facts)]);
    const entry = {...item, reason, label, detail, preselect, needsChoice, stamp};
    if (!reason) {
      if (!groups.has(before)) groups.set(before, []);
      groups.get(before).push(entry);
    }
    return entry;
  });
  const mixed = groups.size !== 1 || items.some((entry, i) =>
    entry.reason !== plan[i].reason || entry.needsChoice);
  return {items, groups, mixed, kind};
}

// A proposal remembers row identities as well as values. Reopening it can only
// shrink the original set, even if a new drug has exactly the old name and dose.
function rxDaySelection(candidates, prior, {input, accept, edit, impact}) {
  const {items, groups} = candidates;
  let from = prior?.from || "";
  const omitted = prior?.omitted || new Set(items.filter(item => !item.preselect).map(item => item.rp));
  const checks = new Map(), radios = [];
  const choices = el("div", null, "rx-day-choices", {role: "radiogroup", "aria-label": "現在の処方日数"});
  const rows = el("div", null, "rx-day-rows", {role: "group", "aria-label": "変更する剤"});
  const status = el("p", null, "state-note", {role: "status"});
  const matching = entry => {
    const old = prior?.original.get(entry.rp);
    return !prior || old && old.stamp === entry.stamp && old.rows.length === entry.rows.length &&
      old.rows.every((row, i) => entry.rows[i] === row);
  };
  const draft = () => ({from, value: input.value, caret: input.selectionStart, omitted: new Set(omitted),
    original: new Map([...checks.keys()].map(item => [item.rp, item]))});
  const selected = () => [...checks].filter(([, box]) => box.checked).map(([entry]) => entry);
  let preview, composing = false;
  const update = () => {
    const targets = selected(), {count} = rxBatchSummary(targets);
    const value = input.value;
    const error = !radios.length ? "元の対象がありません。いったん閉じて選び直してください。" :
      !from ? "現在の日数を選んでください。" : !targets.length ? "変更する剤を選んでください。" :
      !value && !composing && !input.validity?.badInput ? "変更後は未入力" :
      composing || !/^[1-9][0-9]{0,2}$/.test(value) || input.validity?.badInput ? "変更後の日数を1〜999の整数で入力してください。" :
      value === from ? "日数は同じです。" : "";
    preview = {targets, count, from, value};
    status.textContent = [from && count, from && from + "日" + (error ? "" : " → " + value + "日"), error].filter(Boolean).join("　");
    accept.disabled = Boolean(error);
    impact.show(targets, error ? null : Number(value));
    input.disabled = !from || !radios.length;
  };
  const choose = () => {
    checks.clear();
    rows.replaceChildren();
    for (const entry of groups.get(from) || []) {
      if (!matching(entry)) continue;
      const {rp, label, detail} = entry;
      const box = el("input", null, "", {type: "checkbox", checked: !omitted.has(rp)});
      checks.set(entry, box);
      box.addEventListener("change", () => {
        if (box.checked) omitted.delete(rp); else omitted.add(rp);
        update();
      });
      const fix = el("button", "個別に直す", "text-button", {type: "button", "aria-label": "剤" + rp.number + "を個別に直す"});
      fix.onclick = () => {if (checks.get(entry) === box && !composing) edit(entry, draft());};
      rows.append(el("div", null, "rx-day-row", el("label", null, "rx-batch-check", box,
        el("span", null, "rx-batch-caption", el("strong", label), el("br"), el("span", detail))), fix));
    }
    update();
  };
  for (const [days, entries] of [...groups].sort(([a], [b]) => Number(a) - Number(b))) {
    const group = entries.filter(matching);
    if (!group.length) continue;
    const radio = el("input", null, "", {type: "radio", name: "day_group", value: days, checked: days === from});
    radios.push(radio);
    radio.addEventListener("change", () => {
      if (radio.checked) {from = days; choose();}
    });
    const drugs = group.reduce((n, entry) => n + entry.rows.length, 0);
    choices.append(el("label", null, "rx-batch-check", radio, el("span", null, "",
      el("strong", days + "日分　"), el("span", group.length + "剤・" + drugs + "薬"))));
  }
  const excluded = items.filter(item => item.reason || !matching(item));
  const outside = el("details", null, "rx-day-excluded");
  if (excluded.length) {
    // After an individual edit, mention the changed target before unrelated courses.
    const first = excluded.find(item => prior?.original.has(item.rp)) || excluded[0];
    const reason = item => {
      if (item.reason) return item.reason;
      const old = prior.original.get(item.rp);
      if (!old) return "元の対象外";
      return old.before !== item.before ? "日数を変更済み（" + old.before + "日 → " + item.before + "日）" : "前の案から変更";
    };
    outside.append(el("summary", "対象外 " + excluded.length + "剤　剤" + first.rp.number + " " + reason(first)));
    for (const item of excluded) {
      outside.append(el("p", null, "rx-batch-caption", el("strong", item.label), el("br"),
        [reason(item), item.detail, item.source].filter(Boolean).join("　")));
    }
  }
  input.value = prior?.value || "";
  if (prior?.caret != null) input.setSelectionRange(prior.caret, prior.caret);
  input.addEventListener("compositionstart", () => {composing = true; update();});
  input.addEventListener("compositionend", () => {composing = false; update();});
  input.addEventListener("input", event => {
    if (event.isComposing) composing = true;
    update();
    status.scrollIntoView?.({block: "nearest"});
  });
  accept.className = "button button-primary";
  choose();
  return {
    show(body) {
      if (prior) body.append(el("p", "変更した剤と新しい薬は対象外です。", "hc-caution", {role: "alert"}));
      body.append(el("strong", "現在の処方日数"), choices,
        rxLabeled("変更後の日数", input, "rx-field rx-day-value"), el("div", null, "", status, impact.box));
      if (excluded.length) body.append(outside);
      body.append(rows);
      return !radios.length ? body.closest("dialog").querySelector("button") : from ? input : radios[0];
    },
    read() {
      const current = selected();
      if (accept.disabled || !preview.targets.length || preview.value !== input.value || preview.from !== from ||
          radios.some(radio => radio.checked !== (radio.value === from)) ||
          current.length !== preview.targets.length || current.some((entry, i) => entry !== preview.targets[i])) return null;
      return preview;
    },
    draft,
  };
}

function rxBatchDays(form, bulk, {counter, unmark, changed, resume, message, focusField, patientId}) {
  const grid = form.grid;
  // The reception panel shares the layout class but disappears when its date is cancelled.
  const dayHost = form.querySelector(".rx-shortcuts").querySelector(".rx-starts");
  let draft = null, dialog = null, reception = 0;
  const context = () => {
    const {patient_id, prescription_id, version} = grid.viewSource?.() || {};
    return JSON.stringify([patient_id, prescription_id, version, reception,
      form.querySelector('[name="received_at"]').value, form.querySelector('[name="issued_on"]').value]);
  };
  form.addEventListener("input", event => {
    const input = event.target;
    if (input?.name === "received_at" || input?.name === "issued_on") reception++;
    if (event.rxFilled || event.draftRestored || !["days", "started_on"].includes(input?.name)) return;
    input.rxIndividualEdit = (input.rxIndividualEdit || 0) + 1;
    const rp = grid.rpOf(input);
    if (input.name === "days" && rp) for (const row of grid.rowsOf(rp)) row.rxDaysEntered = true;
  });
  const close = () => {
    const current = dialog;
    grid.scheduleImpact.clear();
    dialog = draft = null;
    if (grid.bulkDays) unmark(grid.bulkDays);
    grid.bulkDays = null;
    grid.history.clearHint();
    bulk.replaceChildren();
    bulk.remove();
    if (current?.open) current.close();
  };
  const guidePending = reopen => {
    const pending = grid.instructionInput ? [grid.instructionInput, "未反映の追加指示があります。指示を反映するか、"] :
      grid.prepInput ? [grid.prepInput, "未反映の調剤方法があります。入力に反映するか、"] : null;
    if (!pending) return false;
    message.textContent = pending[1] + (reopen ? "やめてからもう一度開いてください。" : "やめてから日数を変更してください。");
    revealEditorField(pending[0]); focusField(pending[0]);
    return true;
  };
  const begin = (back, operation = null) => {
    if (draft) {
      const saved = draft;
      if (!saved.valid() || saved.context !== context()) {
        close();
        message.textContent = "受付か処方が変わりました。対象を選び直してください。";
        return;
      }
      return open(saved.back, saved.operation, saved);
    }
    if (grid.bulkDays) {focusField(grid.bulkDays); return;}
    open(back, operation);
  };
  const open = (back, operation, prior = null) => {
    const valid = grid.changeScope(), canApply = grid.operationScope();
    if (!canApply()) return;
    if (guidePending(false)) return;
    if (prior && operation && !operation.sameSelection()) {
      close();
      message.textContent = "薬や選択範囲が変わりました。対象を確認して選び直してください。";
      resume();
      return;
    }
    // A reopened proposal is rebuilt from the current fields over the same selected rows.
    const replan = () => rxBatchPlan(grid, "days", operation?.scope, operation?.range);
    const plan = operation && !prior ? operation.plan : replan();
    if (plan.blocked) {
      message.textContent = plan.blocked.paper
        ? "原本の日程がどの薬に当たるか特定できないため、日数の一括変更を見送りました。原本と各剤の用法を確認してください。"
        : "対象を特定できない追加指示があるため、日数の一括変更を見送りました。追加指示を確認してください。";
      const target = plan.blocked.fix?.();
      if (target) {revealEditorField(target); focusField(target);}
      return;
    }
    const {targets, excluded, count} = rxBatchSummary(plan);
    const first = targets[0];
    if (!first) {
      message.textContent = "一括入力できる内服がありません。" + excluded + "。剤ごとに確認してください。";
      const target = plan.find(item => item.fix)?.fix?.();
      if (target) {revealEditorField(target); focusField(target);}
      return;
    }
    const candidates = rxDayCandidates(form, plan);
    if (!candidates.groups.size) {
      message.textContent = "一括入力できる内服がありません。" + rxBatchSummary(candidates.items).excluded;
      focusField(first.input);
      return;
    }
    const grouped = candidates.mixed || Boolean(prior);
    // Without instruction facts there is no safe way to group a scheduled course.
    const pending = () => form.rxComposing || grid.pendingChoice() || form.draftRestoreBlock?.() ||
      grouped && !plan.facts && (grid.instructions?.length || grid.prep?.groups?.length || grid.record?.unreadable_targets);
    if (pending()) {
      message.textContent = "入力中の候補や指示、調剤方法を確認してから日数を変更してください。";
      return;
    }
    let original = first.before;
    if (grouped && typeof el("dialog").showModal !== "function") {
      message.textContent = "日数がそろっていません。剤ごとに確認してください。";
      focusField(first.input);
      return;
    }
    // The finder's operation also guards its table selection until a proposal is reopened.
    const changedInputs = operation && !prior ? () => !operation.current() :
      rxBatchStale(grid, "days", plan, operation?.scope, operation?.range);
    const changedPlan = () => prior && operation && !operation.sameSelection() || changedInputs();
    const owner = context();
    const stale = () => {
      if (owner !== context() || pending() || changedPlan()) return true;
      const current = rxDayCandidates(form, replan());
      return current.kind !== candidates.kind || current.items.length !== candidates.items.length ||
        candidates.items.some((item, i) => {
          const now = current.items[i];
          // An Rp already outside the plan may still have its calculated end or warning change.
          return now.rp !== item.rp || !plan[i].reason && now.stamp !== item.stamp || item.rows.length !== now.rows.length ||
            item.rows.some((row, j) => now.rows[j] !== row);
        });
    };
    let selection;
    const input = grouped ? el("input", null, "rx-batch-choices", {type: "text", inputmode: "numeric", name: "bulk_days", autocomplete: "off"}) :
      el("input", null, "", {type: "number", name: "bulk_days", min: "1", max: "999", value: original});
    const cancel = el("button", "一括入力をやめる", "button", {type: "button"});
    const accept = el("button", "日数を反映", "button", {type: "button"});
    const list = el("button", count + "の内訳", "text-button", {type: "button", "aria-haspopup": "dialog"});
    // A page or whole-table selection is reviewed in a dialog, as are differing day groups.
    const scoped = operation && operation.range !== "search";
    const notice = scoped || grouped ? el("p", "", "state-note", {role: "alert"}) : message;
    let applied = false;
    // A dialog's close event can arrive after another control has taken over this proposal.
    const finish = (owner = input) => {
      if (grid.bulkDays !== owner) return;
      close();
      if (!valid()) return;
      if (!scoped || applied) changed();
      else resume();
      if (!scoped) back.focus();
    };
    // canApply includes valid(); a lost permission must still be explained.
    const permitted = () => {
      if (canApply()) return true;
      notice.textContent = "処方の編集権限と受付を確認してください。";
      return false;
    };
    const current = () => {
      if (grid.bulkDays !== input || !permitted() || guidePending(true)) return false;
      if (!stale()) return true;
      notice.textContent = "対象の薬や指示が変わりました。一括入力をやめて、もう一度開いてください。";
      input.focus();
      return false;
    };
    const breakdown = (body, done) => {
      const choices = el("select", null, "", {"aria-label": "剤ごとの変更と対象外の理由"});
      const detail = el("p", "", "rx-batch-caption");
      const go = el("button", "この剤へ移動", "button", {type: "button"});
      const options = plan.map((_, i) => el("option", "", "", {value: String(i)}));
      const preview = () => {
        if (scoped) accept.disabled = input.value === original;
        plan.forEach(({rp, reason, before}, i) => {
          options[i].textContent = "剤" + rp.number + "　" + (reason || before + "日 → " + (input.value ? input.value + "日" : "未入力"));
        });
      };
      preview();
      if (scoped) input.addEventListener("input", preview);
      choices.append(...options);
      choices.value = scoped ? String(plan.indexOf(first)) : "0";
      const describe = () => {
        const item = plan[Number(choices.value)];
        const drugs = item.rows.map(row => row.inputs.drug_name.value || "薬名未入力").join("、");
        const note = item.reason ? "対象外: " + item.reason + (item.source ? "（" + item.source + "）" : "") : "";
        detail.textContent = [drugs, note].filter(Boolean).join("　");
        go.textContent = item.fixLabel || "この剤へ移動";
      };
      choices.addEventListener("change", describe);
      go.onclick = () => done(() => {
        const item = plan[Number(choices.value)];
        if (!current()) return;
        const target = item.fix?.() || item.rows[0].inputs.drug_name;
        revealEditorField(target);
        focusField(target);
      });
      body.append(choices, detail);
      if (!scoped) body.append(go);
      describe();
      return choices;
    };
    const impact = grid.scheduleImpact.proposal(input, "days", () =>
      grid.bulkDays === input && canApply() && !stale() && (!selection || Boolean(selection.read())));
    if (!grouped) input.addEventListener("input", () => impact.show(targets,
      input.value !== original && /^[1-9][0-9]{0,2}$/.test(input.value) && !input.validity?.badInput ? Number(input.value) : null));
    list.onclick = () => current() && rxBatchDialog(list, "日数を変更する剤", patientId, valid, breakdown);
    cancel.onclick = () => finish();
    accept.onclick = () => {
      if (applied || grid.bulkDays !== input) return;
      // A changed reception discards the proposal; other permission losses keep it with the reason.
      if (owner === context() && (!permitted() || guidePending(true))) return;
      if (stale()) {
        if (owner !== context()) {
          finish();
          message.textContent = "受付か処方が変わりました。対象を選び直してください。";
          return;
        }
        if (selection) {
          const saved = selection.draft();
          close();
          open(back, operation, saved);
          return;
        }
        notice.textContent = "対象の薬や指示が変わりました。一括入力をやめて、もう一度開いてください。";
        input.focus();
        return;
      }
      if (grid.applyingDays || selection && !dialog?.open) return;
      const choice = selection?.read();
      if (selection && !choice) return;
      if (choice) original = choice.from;
      if (!/^[1-9][0-9]{0,2}$/.test(input.value)) {
        notice.textContent = "日数は1〜999の整数で入力してください。";
        input.focus();
        return;
      }
      if (input.value === original) {
        message.textContent = "日数は同じです。";
        finish();
        return;
      }
      impact.apply(() => {
        applied = true;
        const chosen = choice?.targets || targets;
        grid.applyingDays = true;
        try {
          for (const item of chosen) {
            item.original = rxBatchPeriod(item.rp, item.rows);
            // A known batch value is not a manual edit, even if it differs from the source.
            for (const row of item.rows) row.rxBatchDays = input.value;
            item.input.value = input.value;
          }
          // Synchronous listeners must see the same complete set as the preview.
          for (const item of chosen) rxNotify(item.input, {byStaff: true});
        } finally {grid.applyingDays = false;}
        rxRememberDates(grid, chosen, (choice?.count || count) + "　" + original + "日 → " + input.value + "日", "日数");
        message.textContent = "服用期間を確認してください。";
        finish();
      });
    };
    // A pending choice or instruction must leave the resume and cancel controls usable.
    if (draft) close();
    counter?.choose("days");
    grid.bulkDays = input;
    if (grouped) {
      const edit = (entry, saved) => {
        if (grid.bulkDays !== input || !dialog?.open || !permitted() || stale()) return;
        close();
        draft = {...saved, valid, context: owner, back, operation};
        const reopen = el("button", "日数の変更に戻る", "button", {type: "button"});
        reopen.onclick = () => {if (grid.bulkDays === reopen) begin(back);};
        cancel.onclick = () => finish(reopen);
        grid.bulkDays = reopen;
        bulk.append(reopen, cancel);
        dayHost.append(bulk);
        revealEditorField(entry.input);
        focusField(entry.input);
        entry.input.select();
      };
      selection = rxDaySelection(candidates, prior, {input, accept, edit, impact});
      dialog = rxBatchDialog(back, "処方日数を変更", patientId, valid, body => {
        const field = selection.show(body);
        body.append(notice);
        return field;
      }, {accept, cancel, dismiss: finish});
      return;
    }
    const field = rxLabeled("日数 " + original + "日 →", input);
    // An inline editor shortens the table and can move a selected medicine to
    // another page. Keep the selected range visible at its original page size.
    if (scoped) {
      const title = operation.range === "page" ? "このページで選択" : "選択済み全体";
      dialog = rxBatchDialog(back, "日数を変更", patientId, valid, (body, done) => {
        body.append(el("p", [title + "　対象 " + count, excluded].filter(Boolean).join("　")));
        breakdown(body, done);
        body.append(field, impact.box, notice, el("div", null, "hc-inline", accept, cancel));
        return input;
      }, {dismiss: finish});
      input.select();
      return;
    }
    if (!bulk.parentNode) dayHost.append(bulk);
    bulk.append(list, field, accept, cancel, impact.box);
    if (excluded) bulk.append(el("span", excluded, "hc-quiet"));
    input.focus();
    input.select();
  };
  return {begin, close};
}
