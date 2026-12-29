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
function rxBatchState(grid, rp, cachedFacts = null, {forUndo = false} = {}) {
  const {endDerived, endCleared, startFromBand} = rp.carry();
  const shared = rp.values();
  if (endDerived) shared.ended_on = null;
  const rows = grid.rowsOf(rp).map(row => [row.dataset.key, rxDrugValues(row), !!rp.directions.chosenFor(row)]);
  const partial = [...Object.values(rp.inputs), ...grid.rowsOf(rp).flatMap(row => Object.values(row.inputs))]
    .filter(input => input.validity?.badInput).map(input => input.name);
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
  return JSON.stringify([shared, rows, !!startFromBand, endCleared, partial, extra]);
}

function rxBatchHistory(grid, edited, home = null) {
  const bar = el("div", null, "rx-undo-bar rx-change-undo", {role: "status", hidden: true});
  const clear = () => {bar.hidden = true; bar.replaceChildren();};
  const warn = text => bar.replaceChildren(el("span", text));
  const remember = (summary, operation, groups, apply) => {
    if (home && bar.parentNode !== home) home.append(bar);
    const scope = grid.changeScope?.();
    const snapshot = () => {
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
      if (running || !bar.contains(undo) || (scope && !scope())) return;
      if (grid.prepInput || grid.instructionInput || grid.pendingChoice()) {
        bar.firstChild.textContent = "選択中の候補や調剤方法・追加指示を確定するか、閉じてから戻してください。";
        return;
      }
      running = true;
      try {
        // Compare all RPs before restoring any of them. A shared instruction may span several RPs.
        const current = snapshot();
        const {focus, note} = apply(rp => current.has(rp) && current.get(rp) === after.get(rp));
        if (note) warn(note);
        else clear();
        if (focus) {
          edited();
          revealEditorField(focus);
          focus.focus({preventScroll: true});
        }
      } finally {running = false;}
    };
  };
  const order = (label, groups, focus, restore) => {
    const reasons = [...grid.mixPlan().changes.values()].map(({mix, reason}) => "元の混合" + mix.mix_no + " " + reason);
    const summary = [label, ...reasons, reasons.length ? "調剤欄で確認してください。" : ""].filter(Boolean).join("　");
    remember(summary, "行の操作", groups, unchanged => {
      if (!groups.every(unchanged)) {
        return {note: "対象の薬や用法が変わったため戻せません。剤の内容を確認し、行の操作から直してください。"};
      }
      restore();
      grid.changed?.();
      return {focus};
    });
  };
  return {bar, remember, order, clear};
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
// cannot select its siblings for a write. Selection for preparation is independent.
function rxBatchPlan(grid, field, scope = null) {
  const facts = field === "days" ? rxBatchInstructionFacts(grid) : null;
  const plan = grid.rps().map(rp => {
    const all = grid.rowsOf(rp), input = rp.inputs[field];
    // A pending drug shares the RP's days even before collect() can name it.
    // Only a spare row may be outside the search without excluding its RP.
    const members = facts?.rpByRowKey && all.filter(row => facts.rpByRowKey.has(row.dataset.key) || grid.needsName(row));
    const rows = members?.length ? members : all;
    let reason = "", source = "", fix = null, fixLabel = "";
    if (scope && !rows.some(row => scope.has(row))) reason = "絞り込み外";
    else if (scope && !rows.every(row => scope.has(row))) reason = "同じ剤に非表示の薬あり";
    else if (input.validity?.badInput) reason = "入力途中";
    else if (field === "started_on") {
      if (input.value && !rp.startFromBand) reason = "開始日を個別に入力済み";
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

function rxBatchStale(grid, field, scope, plan) {
  const initialFacts = plan.facts || (grid.displayRx ? rxBatchInstructionFacts(grid) : null);
  const basis = plan.map(({rp}) => rxBatchState(grid, rp, initialFacts));
  const blocked = Boolean(plan.blocked);
  return () => {
    const current = rxBatchPlan(grid, field, scope);
    const currentFacts = current.facts || (grid.displayRx ? rxBatchInstructionFacts(grid) : null);
    return Boolean(current.blocked) !== blocked || current.length !== plan.length || current.some(({rp, reason}, i) =>
      rp !== plan[i].rp || reason !== plan[i].reason || rxBatchState(grid, rp, currentFacts) !== basis[i]);
  };
}

function rxBatchSummary(plan) {
  const targets = plan.filter(item => !item.reason);
  const drugs = targets.reduce((n, item) => n + item.rows.length, 0);
  const reasons = [...new Set(plan.map(item => item.reason).filter(Boolean))];
  return {targets, count: targets.length + "剤" + drugs + "薬",
    excluded: reasons.length ? "対象外" + (plan.length - targets.length) + "剤（" + reasons.join("・") + "）" : ""};
}

function rxBatchPeriod(rp) {
  const {started_on, ended_on, days} = rp.inputs;
  return {start: started_on.value, end: ended_on.value, days: days.value, state: rp.carry()};
}

// The user may have made a later exception to one rp. Restore independent rps
// only, leaving any new date, period or instruction and its calculation intact.
function rxRememberDates(grid, targets, summary, action, restoreBand) {
  grid.history.remember(summary, action, targets.map(item => item.rp), unchanged => {
    const kept = [], restored = [];
    for (const {rp, original, input} of targets) {
      if (!grid.table.contains(rp)) continue;
      if (!unchanged(rp)) {
        kept.push("剤" + rp.number);
        continue;
      }
      rp.restorePeriod(original);
      restored.push(input);
    }
    if (restored.length) grid.drawInstructions?.();
    const band = restored.length && restoreBand?.();
    const note = kept.length ? kept.join("・") + "は個別の変更を残しました。用法の詳細で確認してください。" : "";
    return {focus: band || restored[0], note};
  });
}

function rxRpCaption(grid, rp, issues) {
  const rows = grid.rowsOf(rp), {form, usage, days, times} = rp.inputs;
  const flags = rp.values().direction.supplements.map(rxSupplementText);
  if (rp.hasSpacing()) flags.push("間隔指定");
  if (rp.periodWarning.textContent) flags.push("期間を確認");
  if (rows.some(row => row.line.pack_exclusion)) flags.push("包外あり");
  if (rows.some(row => row.line.mix_no)) flags.push("混合あり");
  const count = issues.filter(issue => rp.contains(issue.input)).length;
  return ["剤" + rp.number + "・" + rows.length + "薬", usage.value.trim() || RX_EP_FORMS[form.value] || "用法未入力",
    days.value && days.value + "日", times.value && times.value + "回分", ...flags, "要入力" + count + "件"].filter(Boolean).join("　");
}

// Search only the navigation list. Neither form controls nor read positions are
// hidden, detached, disabled or renumbered by a filter.
function rxBatchMatches(grid, issues, text, unresolved) {
  const query = rxDrugKey(text);
  const matches = [], shown = new Set();
  for (const rp of grid.rps()) {
    const caption = rxRpCaption(grid, rp, issues);
    const shared = rxDrugKey(caption + " " + rxTimings(rp.values().timings)).includes(query);
    const rows = grid.rowsOf(rp), hits = rows.filter(row => shared ||
      rxDrugKey(row.inputs.drug_name.value + " " + row.inputs.drug_code.value).includes(query));
    if (!hits.length) continue;
    const first = matches.length;
    const add = (row, issue = null) => {
      shown.add(row);
      const label = row.drugLabel + "　" + (row.inputs.drug_name.value || "薬剤名なし");
      matches.push({row, rp, issue, caption, label: label + (issue ? "　" + issue.text : "")});
    };
    if (!unresolved) hits.forEach(row => add(row));
    else for (const issue of issues) {
      if (!rp.contains(issue.input)) continue;
      const row = rxDrugForField(issue.input);
      if (row) {
        if (hits.includes(row)) add(row, issue);
        continue;
      }
      // One shared input can have an Rp-wide problem as well as a reason specific to one drug.
      if (!issue.doseSources || issue.sharedText) {
        hits.forEach(hit => shown.add(hit));
        add(hits[0], issue.doseSources ? {...issue, text: issue.sharedText} : issue);
      }
      for (const [source, text] of issue.doseSources || []) {
        if (hits.includes(source)) add(source, {...issue, text});
      }
    }
    const hidden = rows.filter(row => !shown.has(row)).length;
    for (let i = first; i < matches.length; i++) matches[i].hidden = hidden;
  }
  return {matches, shown};
}

// A bounded selection keeps every result reachable on a short screen. Only the
// selected destination is expanded; Enter in search opens that same destination.
function rxBatchDialog(trigger, title, patientId, valid, build) {
  if (!valid()) return;
  const dialog = el("dialog", null, "action-review rx-batch-dialog", {"aria-label": title});
  const close = el("button", "閉じる", "text-button", {type: "button", onclick: () => dialog.close()});
  const heading = el("div", null, "lookup-head", el("h2", title), el("p", rxPatient(patientId)[1]), close);
  const content = el("div", null, "rx-batch-body");
  dialog.append(heading, content);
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
    if (valid() && (document.activeElement === document.body || dialog.contains(document.activeElement))) trigger.focus();
  };
  field.focus();
}

function rxBatchNavigator(form, patientId, issues, navigation, days, starts) {
  const grid = form.grid;
  return function find(trigger, previous) {
    const valid = grid.changeScope();
    rxBatchDialog(trigger, "剤・薬を探す", patientId, valid, (body, finish) => {
      const query = el("input", null, "", {type: "search", "aria-label": "薬名・剤番号・用法・日数・時点", placeholder: "薬名・剤番号・用法・日数・時点"});
      const unresolved = el("input", null, "", {type: "checkbox"});
      const status = el("p", "", "state-note", {role: "status"});
      const choices = el("select", null, "rx-batch-choices", {"aria-label": "移動先"});
      const detail = el("p", null, "rx-batch-caption");
      const open = el("button", "移動", "button button-primary", {type: "button"});
      const bulk = el("button", "該当する剤の日数を変更", "button", {type: "button"});
      const date = el("button", "開始日を変更", "button", {type: "button"});
      let result, currentRevision, composing = false;
      const selected = () => choices.value !== "" && result.matches[Number(choices.value)];
      const describe = () => {
        const current = selected();
        detail.textContent = current ? current.label + "　" + current.caption + (current.hidden ? "　この剤で非表示" + current.hidden + "薬" : "") : "";
      };
      const update = (restore = null) => {
        currentRevision = grid.displayRevision();
        result = rxBatchMatches(grid, issues(), query.value, unresolved.checked);
        const {matches, shown} = result, total = grid.rows().length;
        choices.replaceChildren(...matches.map(({label}, i) => el("option", label, "", {value: String(i)})));
        const index = restore ? matches.findIndex(hit => hit.row === restore.row && hit.issue?.input === restore.issue?.input) : 0;
        choices.value = matches[index] ? String(index) : "";
        choices.disabled = !matches.length;
        open.disabled = !selected();
        status.textContent = shown.size + "薬 / 全" + total + "薬　非表示" + (total - shown.size) + "薬";
        if (restore && !selected()) status.textContent += "　修正した項目は現在の検索結果にありません。";
        date.disabled = bulk.disabled = !!grid.bulkDays || !matches.length || unresolved.checked;
        describe();
      };
      open.onclick = () => {
        const current = selected();
        if (!current || composing) return;
        if (!currentRevision()) {
          update();
          status.textContent = "入力が変わりました。対象を選び直してください。";
          choices.value = "";
          open.disabled = true;
          describe();
          return;
        }
        finish(() => {
          if (!grid.table.contains(current.row) || grid.rpOf(current.row) !== current.rp) return;
          const target = current.issue ? issues().find(issue => issue.input === current.issue.input) :
            {input: current.row.inputs.drug_name};
          if (target) navigation.move(target, {label: "検索結果", restore: same => {
            if (!same) return {heading: trigger, reason: "処方の版が変わりました。もう一度検索してください。"};
            find(trigger, {query: query.value, unresolved: unresolved.checked, current});
            return {handled: true};
          }});
          else trigger.focus();
        });
      };
      bulk.onclick = () => finish(() => days(trigger, result.shown));
      date.onclick = () => finish(() => starts(trigger, result.shown));
      query.addEventListener("compositionstart", () => {composing = true;});
      query.addEventListener("compositionend", () => {composing = false; update();});
      query.addEventListener("input", event => {if (!event.isComposing && !composing) update();});
      unresolved.addEventListener("change", () => update());
      choices.addEventListener("change", () => {open.disabled = !selected(); describe();});
      query.addEventListener("keydown", event => {
        if (event.key === "Enter" && !event.repeat && !rxEditingKey(event)) {
          event.preventDefault();
          if (!open.disabled) open.click();
        }
      });
      body.append(el("div", null, "hc-inline", query, el("label", null, "rx-batch-check", unresolved, el("span", "要入力のみ"))),
        status, choices, detail, el("div", null, "hc-inline", open, bulk, date));
      if (previous) {
        query.value = previous.query;
        unresolved.checked = previous.unresolved;
      }
      update(previous?.current);
      return previous && selected() ? choices : query;
    });
  };
}

// Start dates still follow the common field as they are typed. A new rp and the
// initial previous-prescription suggestion use the same rule without creating an edit.
function rxBatchStarts(grid, band, input, changed, patientId) {
  const status = el("p", null, "rx-start-plan hc-quiet", {role: "status"});
  band.append(status);
  let prior = input.value;
  const refresh = () => {
    const {targets, count, excluded} = rxBatchSummary(rxBatchPlan(grid, "started_on"));
    const dates = [...new Set(targets.map(item => item.before || "未入力"))];
    const text = [count, dates.length === 1 && dates[0], excluded].filter(Boolean).join("　");
    if (status.textContent !== text) status.textContent = text;
  };
  const write = (targets, value, follow) => {
    const changes = targets.filter(item => item.before !== value);
    for (const item of changes) {
      item.original = rxBatchPeriod(item.rp);
      item.input.value = value;
      item.rp.startFromBand = follow;
      item.rp.refreshPeriod();
    }
    return changes;
  };
  const choose = (trigger, scope) => {
    const valid = grid.changeScope();
    const plan = rxBatchPlan(grid, "started_on", scope);
    const stale = rxBatchStale(grid, "started_on", scope, plan);
    const {targets, count, excluded} = rxBatchSummary(plan);
    rxBatchDialog(trigger, "開始日を変更", patientId, valid, (body, done) => {
      const date = el("input", null, "", {type: "date", "aria-label": "変更後の開始日"});
      const status = el("p", "", "state-note", {role: "status"});
      const before = el("select", null, "", {"aria-label": "変更する剤と現在の開始日"});
      for (const item of targets) before.append(el("option", "剤" + item.rp.number + "　" +
        (item.before || "未入力") + "　" + item.rows.length + "薬"));
      before.hidden = !targets.length;
      const accept = el("button", "開始日を反映", "button button-primary", {type: "button"});
      const show = () => {
        accept.disabled = !date.value || !targets.length;
        const dates = [...new Set(targets.map(item => item.before || "未入力"))];
        const from = dates.length === 1 ? dates[0] : "剤ごとの開始日";
        status.textContent = targets.length ? from + " → " + (date.value || "日付を選ぶ") : "対象の剤がありません。";
      };
      accept.onclick = () => {
        if (accept.disabled || !valid()) return;
        if (stale()) {
          status.textContent = "対象の薬や指示が変わりました。閉じて対象を選び直してください。";
          return;
        }
        done(() => {
          // A chosen subset must not change the default for newly added medicines.
          const changes = write(targets, date.value, false);
          if (!changes.length) return;
          rxRememberDates(grid, changes, changes.length + "剤の開始日 → " + date.value, "開始日");
          grid.edited();
        });
      };
      date.addEventListener("input", show);
      body.append(el("p", ["対象 " + count, excluded].filter(Boolean).join("　")), before, status,
        rxLabeled("対象の全剤に入れる開始日", date), accept);
      show();
      return targets.length ? date : body.closest("dialog").querySelector("button");
    });
  };
  const apply = (only = null, staff = false) => {
    if (input.validity?.badInput) return;
    const before = prior, value = input.value;
    prior = value;
    if (!value) return;
    const plan = rxBatchPlan(grid, "started_on");
    const {targets, excluded} = rxBatchSummary(only ? plan.filter(item => item.rp === only) : plan);
    const changes = write(targets, value, true);
    if (!changes.length) return;
    if (staff) {
      const summary = [changes.length + "剤の開始日　" + (before || "未入力") + " → " + value, excluded].filter(Boolean).join("　");
      rxRememberDates(grid, changes, summary, "開始日", () => {
        if (input.value === value) input.value = prior = before;
        return input;
      });
      if (!band.closest(".tabbed-panel")?.hidden) band.append(grid.history.bar);
    }
    changed();
  };
  input.addEventListener("input", event => {
    if (event.draftRestored) prior = input.value;
    else apply(null, true);
  });
  input.addEventListener("change", () => apply(null, true));
  return {refresh, apply, choose};
}

function rxBatchDays(form, bulk, {counter, unmark, changed, message, focusField, patientId}) {
  const grid = form.grid;
  const close = () => {
    if (grid.bulkDays) unmark(grid.bulkDays);
    grid.bulkDays = null;
    bulk.replaceChildren();
    bulk.remove();
  };
  const guidePending = reopen => {
    const pending = grid.instructionInput ? [grid.instructionInput, "未反映の追加指示があります。指示を反映するか、"] :
      grid.prepInput ? [grid.prepInput, "未反映の調剤方法があります。入力に反映するか、"] : null;
    if (!pending) return false;
    message.textContent = pending[1] + (reopen ? "やめてからもう一度開いてください。" : "やめてから日数を変更してください。");
    revealEditorField(pending[0]); focusField(pending[0]);
    return true;
  };
  const begin = (back, scope = null) => {
    if (grid.bulkDays) {focusField(grid.bulkDays); return;}
    const valid = grid.changeScope();
    if (!valid()) return;
    if (guidePending(false)) return;
    const plan = rxBatchPlan(grid, "days", scope);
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
    const original = first.before;
    if (!original || targets.some(item => item.before !== original)) {
      message.textContent = "日数がそろっていません。剤ごとに確認してください。";
      focusField(first.input);
      return;
    }
    const stale = rxBatchStale(grid, "days", scope, plan);
    const input = el("input", null, "", {type: "number", name: "bulk_days", min: "1", max: "999", value: original});
    const cancel = el("button", "一括入力をやめる", "button", {type: "button"});
    const accept = el("button", "日数を反映", "button", {type: "button"});
    const list = el("button", count + "の内訳", "text-button", {type: "button", "aria-haspopup": "dialog"});
    const finish = () => {
      close();
      changed();
      back.focus();
    };
    const current = () => {
      if (grid.bulkDays !== input || !valid() || guidePending(true)) return false;
      if (!stale()) return true;
      message.textContent = "対象の薬や指示が変わりました。一括入力をやめて、もう一度開いてください。";
      input.focus();
      return false;
    };
    list.onclick = () => current() && rxBatchDialog(list, "日数を変更する剤", patientId, valid, (body, done) => {
      const choices = el("select", null, "", {"aria-label": "剤ごとの変更と対象外の理由"});
      const detail = el("p", "", "rx-batch-caption");
      const go = el("button", "この剤へ移動", "button", {type: "button"});
      plan.forEach(({rp, reason, before}, i) => choices.append(el("option",
        "剤" + rp.number + "　" + (reason || before + "日 → " + (input.value || "未入力") + "日"), "", {value: String(i)})));
      choices.value = "0";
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
      body.append(choices, detail, go);
      describe();
      return choices;
    });
    cancel.onclick = () => {if (grid.bulkDays === input) finish();};
    let applied = false;
    accept.onclick = () => {
      if (applied || !current()) return;
      if (!/^[1-9][0-9]{0,2}$/.test(input.value)) {
        message.textContent = "日数は1〜999の整数で入力してください。";
        input.focus();
        return;
      }
      applied = true;
      if (input.value !== original) {
        grid.applyingDays = true;
        try {
          for (const item of targets) {
            item.original = rxBatchPeriod(item.rp);
            item.input.value = input.value;
            rxNotify(item.input, {byStaff: true});
          }
        } finally {grid.applyingDays = false;}
        rxRememberDates(grid, targets, count + "　" + original + "日 → " + input.value + "日", "日数");
      }
      message.textContent = input.value === original ? "日数は同じです。" : "服用期間を確認してください。";
      finish();
    };
    counter?.choose("days");
    grid.bulkDays = input;
    if (!bulk.parentNode) form.querySelector(".rx-starts").append(bulk);
    bulk.append(list, rxLabeled("日数 " + original + "日 →", input), accept, cancel);
    if (excluded) bulk.append(el("span", excluded, "hc-quiet"));
    input.focus();
    input.select();
  };
  return {begin, close};
}
