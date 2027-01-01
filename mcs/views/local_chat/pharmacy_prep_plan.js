"use strict";

// A plan belongs to one live rxDoseProjection. Keep the original references for
// navigation, and use stable keys for membership even when save positions differ.
function rxPrepPlanState(model) {
  const {index} = model;
  const members = (map, item) => map.get(item)?.rows.map(row => row.key) || [];
  const groups = model.groups.map(group => ({
    group, keys: members(index.byGroup, group), kind: group.kind, timings: group.timings || [],
    label: group.label || "", note: group.note || "",
  }));
  const mixes = model.mixes.map(mix => ({mix, keys: members(index.byMix, mix)}));
  const instructions = model.instructions.map(({item, number, keys, stale}) => {
    const {targets = [], ...rule} = item;
    const scope = targets[0]?.scope;
    return {...rule, number, stale, scope, keys: [...keys],
      groups: scope === "group" ? targets.map(t => model.groups.find(g => g.group_no === t.number)) : []};
  });
  const marks = model.rows.map(({key, line}) => ({key, one_pack: line.one_pack,
    pack_exclusion: line.pack_exclusion, pack_exclusion_note: line.pack_exclusion_note}));
  return {groups, mixes, instructions, marks};
}

// Accept only the fields for which this operation can preserve the entire
// intent. In particular it cannot carry a pharmacist check or a dose.
function rxPrepPlanSupported(intent) {
  const {type, method, timings, starts_on, ends_on, reason, label, note} = intent;
  if (typeof method !== "string" || Object.keys(intent).some(key =>
    !["type", "method", "group", "keys", "visibleKeys", "generation", "timings", "starts_on", "ends_on",
      "label", "reason", "note", "unresolvedPaper"].includes(key))) return false;
  if ((type !== "group" && label) || (type !== "instruction" && (starts_on || ends_on))) return false;
  if (type === "line") return method === "excluded" && timings === null;
  if (type === "group") return !reason && Object.hasOwn(RX_PREP_KINDS, method);
  if (type !== "instruction") return false;
  return method === "excluded" || (!reason && !note &&
    (["one_pack", "separate"].includes(method) || Object.hasOwn(RX_IX_PROC_METHODS, method)));
}

function rxPrepPlanProblem(model, state, intent, selected, target) {
  const {index, rx} = model, {groups, mixes, instructions} = state;
  const {type, method, group, timings, starts_on, ends_on, reason, label = "", note = ""} = intent;
  const problem = (code, reason, repair = null) => ({code, reason, repair});
  if (!rx.rows || !rx.displayCurrent || !index.current() || !Number.isSafeInteger(intent.generation) || intent.generation < 0 ||
      index.byKey.size !== model.rows.length || !Array.isArray(intent.visibleKeys) || !selected.size ||
      [...selected].some(key => typeof key !== "string" || !key || !index.byKey.has(key))) {
    return problem("selection", "対象の薬を選び直してください。");
  }
  if (rx.pending) return problem("pending", "編集中の指示を確認してください。");
  if (intent.unresolvedPaper) return problem("paper", "原本の未確認の調剤指示を確認してください。");
  const broken = groups.find(({keys, group}) => !keys.length || !group.keys ||
    keys.length !== group.keys.length || !keys.every(key => group.keys.includes(key)));
  if (broken) return problem("members", "調剤グループの対象を確認してください。", {group: broken.group});
  // A changed mix is absent from the display index. Check both the original
  // members and the live rows, without guessing the scope of an unknown mix.
  const unrelated = new Set(mixes.filter(({mix}) => mix.change && mix.members?.length &&
    !mix.members.some(member => selected.has(member.key)) &&
    !model.rows.some(row => row.line.mix_no === mix.mix_no && selected.has(row.key))).map(({mix}) => mix.mix_no));
  const mixed = mixes.find(({mix, keys}) => !unrelated.has(mix.mix_no) && (mix.change || !keys.length));
  if (mixed) return problem("members", "混合の対象を確認してください。", {mix: mixed.mix});
  if (model.missing || !["empty", "cleared", "present"].includes(index.state)) {
    return problem("missing", "指示と対象の薬を原本で確認してください。");
  }
  for (const rule of instructions) {
    const preparation = ["packing", "processing"].includes(rule.kind);
    const targets = rx.instructions[rule.number - 1].targets;
    if (rule.stale === "target" && ["mixing", "injection_mix"].includes(rule.kind) &&
        targets?.length && targets.every(t => t.scope === "mix" && unrelated.has(t.number))) continue;
    if (rule.stale || !rule.keys.length || preparation && (rule.scope === "mix" ||
        rule.status === "confirmed" && (!rule.value?.method || rule.groups.some(g => g?.kind !== rule.value.method)))) {
      return problem("instruction", "元の追加指示の対象を確認してください。", {number: rule.number});
    }
  }
  // An empty selection of timings is not permission to apply to all timings.
  if (timings !== null && (!rxKnownTimings(timings) || !timings.length || timings.some(t => typeof t !== "string"))) {
    return problem("timings", "服用時点を指定してください。");
  }
  const date = value => value === undefined || value === "" || (typeof value === "string" && isDayValue(value) &&
    !value.startsWith("0000") && Number.isFinite(dayOf(value).getTime()) && shiftDay(value, 0) === value);
  if (!date(starts_on) || !date(ends_on) || (starts_on && ends_on && starts_on > ends_on)) {
    return problem("period", "適用期間を確認してください。");
  }
  if (group != null && (type !== "instruction" || !target || target.kind !== method ||
      target.keys.length !== selected.size || !target.keys.every(key => selected.has(key)) ||
      target.timings.length && timings?.some(t => !target.timings.includes(t)))) {
    const mixedTarget = model.mixes.find(mix => mix.source === group);
    if (mixedTarget) return problem("group", "混合を包装・加工の対象にはできません。", {mix: mixedTarget});
    return problem("group", "調剤グループの種類、対象の薬、服用時点を確認してください。", target && {group: target.group});
  }
  const validText = (text, limit) => typeof text === "string" && !text.includes("\0") && [...text.trim()].length <= limit;
  const knownReason = typeof reason === "string" && (Object.hasOwn(RX_PACK_EXCLUSIONS, reason) ||
    type === "instruction" && reason === "crushed_separate");
  const optionalReason = type === "instruction" && (reason === undefined || reason === "") && !note;
  if (!validText(label, 20) || !validText(note, 100) ||
      method === "excluded" && !optionalReason && (!knownReason || reason === "other" && !note.trim())) {
    return problem("details", "名前、包外の理由、補足を確認してください。");
  }
  if (!rxPrepPlanSupported(intent)) {
    return problem("unsupported", "この指定は個別の指示で確認してください。");
  }
  if (model.rows.filter(row => row.line.drug_name.trim()).length > RX_MAX_LINES || groups.length > 20 ||
      mixes.length > 20 || instructions.length > 240) return problem("limit", "薬、調剤グループ、追加指示の件数を確認してください。");
  return null;
}

// Both the staged selection and an open cell editor must notice silent changes
// to a course, or replacement of an object with the same displayed number.
function rxPrepSnapshot(model, before = rxPrepPlanState(model), proposal = {}) {
  const {index} = model, {group} = proposal;
  const sources = [...model.rows, ...model.groups, ...model.mixes].map(item => item.source);
  const snapshot = JSON.stringify([{...proposal, group: undefined}, index.state, model.missing,
    model.rows.map(row => [row.key, row.line]), model.rx.instructions,
    before.groups.map(({group, ...fields}) => [group.group_no, fields]),
    model.mixes.map(mix => [mix.mix_no, mix.ratio_text, mix.note, mix.change])]);
  const matches = (next, refs, source) => index.current() && snapshot === next && group === source &&
    sources.length === refs.length && sources.every((ref, i) => ref === refs[i]);
  return {snapshot, sources, matches};
}

function rxPrepPlan(model, intent, previous = null) {
  return rxPrepChanges(model, intent, {previous});
}

function rxPrepChanges(model, intent, {previous, cell}) {
  const before = rxPrepPlanState(model), {index} = model;
  const {type, method, timings, starts_on, ends_on, reason, group, label = "", note = ""} = intent;
  const selected = new Set(Array.isArray(intent.keys) ? intent.keys : []);
  const visible = new Set(Array.isArray(intent.visibleKeys) ? intent.visibleKeys : []);
  const proposal = {...intent, keys: [...selected], visibleKeys: [...visible],
    timings: Array.isArray(timings) ? [...timings] : timings};
  const target = before.groups.find(g => g.group.source === group && group != null);
  const {snapshot, sources, matches} = rxPrepSnapshot(model, before, proposal);
  const problem = previous && (!previous.ready || !previous.matches(snapshot, sources, group))
    ? {code: "stale", reason: "対象や指示が変わりました。薬を選び直してください。", repair: null}
    : rxPrepPlanProblem(model, before, intent, selected, target);
  const processing = typeof method === "string" && Object.hasOwn(RX_IX_PROC_METHODS, method);
  const kind = processing ? "processing" : "packing";
  // rxDoseMarks limits an untimed group instruction to that group's slots.
  // The server compares instructions using their own timings, even for groups.
  const groupScope = timings === null && target ? target : intent;
  const overlaps = (rule, scope = intent) => !problem && rxPrepTimingsOverlap(scope, rule) && rxPeriodsOverlap(intent, rule);
  const sameScope = rule => rxEqual([...(rule.timings || [])].sort(), [...(timings || [])].sort()) &&
    (starts_on || "") === (rule.starts_on || "") && (ends_on || "") === (rule.ends_on || "");
  const related = item => item.keys.some(key => selected.has(key));
  const groups = before.groups.filter(g => related(g) && overlaps(g, groupScope)), mixes = before.mixes.filter(related);
  const peers = new Set([...groups, ...mixes].flatMap(item => item.keys));
  // When adding a group, mirror rxDoseMarks for each medicine in the
  // existing rule. A sibling group's slots do not extend this medicine's scope.
  const applies = (rule, key) => type !== "group" || rule.scope !== "group" ||
    rule.groups.some(g => g.keys.includes(key) && rxPrepTimingsOverlap(intent, g, rule));
  const instructions = before.instructions.filter(rule =>
    overlaps(rule) && rule.keys.some(key => (selected.has(key) || peers.has(key)) && applies(rule, key)));
  for (const rule of instructions) for (const key of rule.keys) if (applies(rule, key)) peers.add(key);
  const affected = {groups, mixes, instructions, reviewKeys: [...peers].filter(key => !selected.has(key))};
  const value = {method};
  if (!problem && method === "excluded" && reason) {
    value.exclusion_reason = reason;
    if (note.trim()) value.exclusion_note = note.trim();
  }
  const assess = key => {
    const row = index.byKey.get(key), hidden = !visible.has(key);
    const exclude = (code, reason, repair = {row}) => ({key, hidden, state: "excluded", code, reason, repair});
    if (problem) return {...problem, key, hidden, state: "excluded"};
    if (!row.line.drug_name.trim()) return exclude("empty", "薬品名が未入力です。");
    const {line} = row;
    if (rxInjectionLine(line)) return exclude("injection", "注射薬と希釈液は包装・加工の対象外です。");
    const inRow = item => item.keys.includes(key);
    const own = groups.filter(inRow), rules = instructions.filter(rule => inRow(rule) && applies(rule, key));
    const same = {key, hidden, state: "same"};
    const pack = own.find(g => g.kind === "one_pack");
    // As in _line_one_pack_conflicts, a mark or a group has no date boundary.
    if (row.standaloneMix) return exclude("members", "混合の組み合わせを確認してください。");
    if (type !== "line" && !processing) {
      if (line.pack_exclusion) return exclude("excluded", "薬全体に包外の指定があります。");
      if (row.standalonePack) return exclude("mark", "時点を区別できない一包化の印があります。");
    }
    if (type === "line") {
      const partial = own.find(g => g.kind === "one_pack" && g.keys.some(k => !selected.has(k)));
      if (partial) return exclude("members", "一包化する薬の一部だけを外せません。", {group: partial.group});
      const bound = rules.find(rule => rule.groups.some(g => g.kind === "one_pack"));
      if (bound) return exclude("instruction", "一包化の組に追加指示があります。", {number: bound.number});
      if (line.direction?.supplements?.some(s => s.kind === "2") &&
          !model.rows.some(other => other.rp === row.rp && !selected.has(other.key) &&
            other.line.drug_name.trim() && !other.line.pack_exclusion)) {
        return exclude("supplement", "同じ剤の一包化の補足を確認してください。");
      }
    } else if (pack && method === "excluded") {
      return exclude("one_pack", "指定した時点に一包化の組があります。", {group: pack.group});
    }
    const relevant = own.filter(g => (g.kind === "crush") === processing && (!processing || g.kind === method));
    const conflicting = relevant.find((g, i) => relevant.some((other, j) => j < i && rxPrepTimingsOverlap(g, other)));
    if (conflicting) return exclude("duplicate", "同じ時点の調剤グループが重なっています。", {group: conflicting.group});
    // Only the single cell has already checked the schedule at its own
    // timing. A bulk selection still requires the whole row to be eligible.
    const slots = row === cell ? row.recordedSlots : row.slots;
    if ((target || timings) && (!slots?.length || groupScope.timings.some(t => !slots.includes(t)))) {
      return exclude("timing", "服用時点を照合できません。");
    }
    if (!rxPeriodsOverlap(intent, {starts_on: line.started_on, ends_on: line.ended_on})) {
      return exclude("outside", "薬の服用期間外です。");
    }
    let unchanged = type === "line" && line.pack_exclusion === reason && line.pack_exclusion_note === note.trim();
    for (const g of relevant) {
      if (type === "line" && g.kind === "one_pack") continue;
      if (type === "group" && g.kind === method && sameScope(g) && g.keys.length === selected.size &&
          g.keys.every(k => selected.has(k)) && g.note === note.trim() && g.label === label.trim()) {
        unchanged = true;
      } else if (type === "group" || g.kind !== method) {
        return exclude("group", "指定した時点の" + RX_PREP_KINDS[g.kind] + "の組を確認してください。", {group: g.group});
      }
    }
    for (const rule of rules) {
      if (rule.kind !== kind) continue;
      if (rule._needsReconfirm || ["unknown", "conflict"].includes(rule.status) ||
          rule.value?.confirmation?.status === "contraindicated") {
        return exclude("unconfirmed", "元の追加指示を確認してください。", {number: rule.number});
      }
      if (rule.status !== "confirmed" || processing && rule.value.method !== method) continue;
      if (type !== "instruction" && rule.value.method === method && (!processing || unchanged)) continue;
      const {confirmation, ...details} = rule.value;
      if (type === "instruction" && sameScope(rule) && rxEqual(value, details) &&
          (target ? rule.groups.includes(target.group) : rule.scope !== "group")) unchanged = true;
      else return exclude("instruction", "適用範囲が元の追加指示と重なります。", {number: rule.number});
    }
    if (unchanged) return same;
    if (type === "group" && before.groups.length >= 20) return exclude("limit", "調剤グループは20組までです。");
    if (type === "instruction" && before.instructions.length >= 240) return exclude("limit", "追加指示は240件までです。");
    // The batch dialog offers inclusion only when visibility is the last obstacle.
    if (hidden) return exclude("hidden", "表示範囲外の薬です。");
    return {key, hidden, state: "change"};
  };
  const rows = [...selected].map(assess);
  const candidates = rows.filter(row => row.state === "change").map(row => row.key);
  const excluded = rows.filter(row => row.state === "excluded");
  const conflicts = excluded.filter(row => !["hidden", "empty", "timing", "outside"].includes(row.code));
  const hidden = rows.filter(row => row.hidden).length;
  const counts = {selected: rows.length, hidden, visible: rows.length - hidden, changed: candidates.length,
    unchanged: rows.length - excluded.length - candidates.length, excluded: excluded.length, conflicts: conflicts.length};
  const ready = !problem && !excluded.length && candidates.length > 0;
  const targets = ready ? candidates : [];
  let after = before;
  if (ready) {
    after = {...before};
    if (type === "line") {
      after.groups = before.groups.filter(g => g.kind !== "one_pack" || !groups.includes(g));
      after.marks = before.marks.map(mark => !targets.includes(mark.key) ? mark :
        {...mark, one_pack: null, pack_exclusion: reason, pack_exclusion_note: note.trim()});
    } else if (type === "group") {
      after.groups = [...before.groups, {keys: targets, kind: method, label: label.trim(), note: note.trim(),
        timings: [...(timings || [])].sort()}];
      if (method === "one_pack") after.marks = before.marks.map(mark =>
        targets.includes(mark.key) ? {...mark, one_pack: true} : mark);
    } else {
      const addition = {kind, keys: targets, scope: target ? "group" : "line", groups: target ? [target.group] : [],
        value, status: "confirmed", origin: {kind: "manual"}};
      if (timings) addition.timings = [...timings].sort();
      if (starts_on) addition.starts_on = starts_on;
      if (ends_on) addition.ends_on = ends_on;
      after.instructions = [...before.instructions, addition];
    }
  }
  return {proposal, before, after, rows, affected, counts, candidates, excluded, conflicts, targets, ready, problem, matches};
}

// A group stores a rectangle of drugs and times. Keep the original packaging
// together at each untouched time, and never rebind a group instruction by number.
function rxPrepCellPlan(model, source, {key, timing, starts_on, ends_on}, {kind, label, note, unresolvedPaper}) {
  const group = model.groups.find(g => g.source === source), row = model.index.byKey.get(key);
  const members = model.index.byGroup.get(group)?.rows;
  const packing = method => method === "one_pack" || method === "separate";
  if (!members?.includes(row) || !packing(group.kind) || !packing(kind) || starts_on || ends_on ||
      group.starts_on || group.ends_on || group.timings?.length && !group.timings.includes(timing)) {
    return {error: "元の組と包装の範囲を確認してください。"};
  }
  const bound = model.instructions.find(({item}) =>
    item.targets?.some(t => t.scope === "group" && t.number === group.group_no));
  if (bound) return {error: `この組は追加指示${bound.number}の対象です。組を分ける前に元の指示を確認してください。`};
  if (row.mix) return {error: "混合の一部だけを別の包に移せません。混合の対象を確認してください。"};
  // Only an untimed group needs to derive new times for every remaining member.
  const explicit = group.timings?.length;
  for (const member of explicit ? [row] : members) {
    const timings = explicit ? [timing] : member.recordedSlots;
    if (!timings?.length || member === row && !row.recordedSlots?.includes(timing) || rxDoseDayCheck(member, timings) ||
        rxSchedulePeriods(member).some(p => p.check && rxPrepTimingsOverlap(p, {timings}))) {
      return {error: `${member.position}行目の服用時点や日程を特定できません。元の用法と追加指示を確認してください。`};
    }
  }
  if (kind === group.kind && label === (group.label || "") && note === (group.note || "")) return {};

  // Check the proposed cell against every other group, mark and instruction
  // while the original group still accounts for the row's one_pack mark.
  const other = model.groups.filter(g => g !== group);
  const result = rxPrepChanges({...model, groups: other}, {type: "group", method: kind, label, note,
    keys: [key], visibleKeys: [key], timings: [timing], generation: 0, unresolvedPaper}, {cell: row});
  if (!result.ready) return {error: result.excluded[0]?.reason || "同じ時点の包装の組を確認してください。"};

  const remaining = [];
  const times = explicit ? group.timings : [...new Set(members.flatMap(r => r.recordedSlots))];
  for (const time of [...times.filter(t => t !== timing), timing]) {
    const keys = members.filter(r => (explicit || r.recordedSlots.includes(time)) && (time !== timing || r !== row)).map(r => r.key);
    if (!keys.length) continue;
    const match = remaining.find(part => rxEqual(part.keys, keys));
    if (match) match.timings.push(time);
    else remaining.push({kind: group.kind, label: group.label, note: group.note, keys, timings: [time]});
  }
  if (other.length + remaining.length + 1 > 20) return {error: "分けると調剤グループが20組を超えます。元の組を確認してください。"};
  for (const part of remaining) part.timings.sort();
  const values = result.after.groups.at(-1);
  const [first, ...rest] = [...remaining, values];
  const groups = model.groups.map(g => g === group ? first : g.source);
  return {plan: {type: "cell", groups: groups.concat(rest), values}};
}
