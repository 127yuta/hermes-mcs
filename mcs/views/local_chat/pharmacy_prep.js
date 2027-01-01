"use strict";
const RX_PRN_READ_ONLY = "この画面では分指定の最短間隔を保存できません。対応する版で開き直してください。";

function rxPrepPacked(grid, row) {
  return grid.prep.groups.some(group => group.kind === "one_pack" && group.keys.includes(row.dataset.key));
}

// A copy starts with the previous edition for comparison. Do not acknowledge
// its marker until the operator has removed or replaced the temporary fields.
function rxOnetimeCopy(grid, source, previousDo, protectedRows, paused) {
  const mark = source.onetime;
  const pending = "写し元に「今回だけ」の包装があります。「処方内容」で今回の包装を選んでください。";
  const stale = "通常の包装を照合できません。原本を確認し、今回の包装を手入力してください。";
  const changed = "包装が変わりました。「処方内容」で通常の包装案を取り消し、今回の包装を確認してください。";
  const removeLabel = "前回だけの包装を外す", undoLabel = "通常の包装案を取り消す";
  let offer, applied, notice, appliedState;
  // Object spread preserves these cells in preparation history, JSON never sends them.
  const proposed = Symbol("proposal cells");
  const rows = () => grid.rows().filter(row => row.inputs.drug_name.value.trim());
  const state = () => {
    const {lines, prep_groups} = grid.collect();
    const drugs = rows();
    return {prep_groups, lines: lines.map(({drug_code, code_system, drug_name, timings, one_pack, pack_exclusion, pack_exclusion_note}, i) =>
      ({identity: [drugs[i]?.dataset.key, drugs[i]?.loadedPosition, drug_code, code_system, drug_name, timings],
        one_pack, pack_exclusion, pack_exclusion_note}))};
  };
  const sameSource = () => {
    const live = grid.viewSource();
    return live && live.prescription_id === mark.prescription_id && Number.isSafeInteger(mark.version) && mark.version > 0 &&
      live.version >= mark.version && live.onetime === mark && /^[a-f0-9]{64}$/.test(mark.binding);
  };
  function original() {
    if (!sameSource() || !["manual", "copy"].includes(source.entry_method) || source.paper_origin || source.read_source_kind ||
        !["present", "empty", "cleared"].includes(grid.instructionState()) || !Array.isArray(mark.targets) || !Array.isArray(mark.exclusions ?? []) ||
        !(mark.targets.length || mark.exclusions?.length)) return null;
    const drugs = rows(), {lines, prep_groups} = grid.collect();
    const positions = drugs.map(row => row.loadedPosition);
    const removed = new Set(), clear = [];
    const sameDrug = i => {
      const old = source.lines[positions[i] - 1];
      return old && ["drug_name", "code_system", "drug_code"].every(k => old[k] && old[k] === lines[i][k]);
    };
    if (!drugs.length || !drugs.every((row, i) => sameDrug(i)) || new Set(positions).size !== drugs.length) return null;
    for (const t of mark.targets) {
      const old = source.prep_groups?.[t?.group_no - 1];
      if (!old || !Array.isArray(t.positions) || !t.positions.length || !Array.isArray(t.timings) || !t.timings.length ||
          !["one_pack", "separate"].includes(t.kind) || old.kind !== t.kind ||
          !rxEqual(t.positions, old.positions) || !rxEqual(t.timings, old.timings)) return null;
      const members = old.positions.map(p => positions.indexOf(p) + 1);
      if (!members.some(Boolean)) continue;
      const index = prep_groups.findIndex(g => rxEqual(g, {...old, group_no: g.group_no, positions: members}));
      if (index < 0) return null;
      removed.add(index);
    }
    for (const e of mark.exclusions || []) {
      const old = source.lines[e?.position - 1];
      if (e?.source !== "line" || e.reason !== "preference" || old?.pack_exclusion !== "preference" ||
          !Array.isArray(old.timings) || !rxEqual(e.timings, [...old.timings].sort())) return null;
      const i = positions.indexOf(e.position);
      if (i < 0) continue;
      if (lines[i].pack_exclusion !== "preference" || lines[i].pack_exclusion_note !== old.pack_exclusion_note ||
          !rxEqual([...lines[i].timings].sort(), e.timings)) return null;
      clear.push(i + 1);
    }
    const affected = new Set([...clear, ...[...removed].flatMap(i => prep_groups[i].positions)]);
    const members = drugs.filter((row, i) => affected.has(i + 1));
    const marked = (n, t) => clear.includes(n) || [...removed].some(i =>
      prep_groups[i].positions.includes(n) && prep_groups[i].timings.includes(t));
    if (members.some(row => row.line.mix_no || row.line.mixing || row.line.unreadable_direction ||
        row.line.pack_exclusion && !clear.includes(drugs.indexOf(row) + 1) ||
        grid.prep.groups.some(g => g.kind === "crush" && g.keys.includes(row.dataset.key)) ||
        grid.rpOf(row).values().direction?.supplements?.some(s => ["2", "4"].includes(s.kind))) ||
        grid.instructions.some(item => ["processing", "mixing", "powder_liquid_mix", "topical_mix", "injection_mix", "packing"].includes(item.kind) &&
          grid.instructionRows(item, members).some(row => !item.timings?.length ||
            item.timings.some(t => marked(drugs.indexOf(row) + 1, t))))) return null;
    return {drugs, lines, prep_groups, removed, clear, affected, marked};
  }
  // Remove only the marked drug/time pairs. Keep edits to the other members of each bag.
  function withoutMarked(list, marked) {
    return list.flatMap(g => {
      if (g.kind === "crush" || !g.timings.length) return [g];
      const parts = [];
      for (const t of g.timings) {
        const positions = g.positions.filter(n => !marked(n, t, g));
        if (!positions.length) continue;
        const part = parts.find(p => rxEqual(p.positions, positions));
        if (part) part.timings.push(t);
        else parts.push({...g, positions, timings: [t]});
      }
      return parts;
    });
  }
  function plan(carry) {
    const base = original();
    if (!base) return null;
    const {drugs, lines, prep_groups, removed, clear, affected, marked} = base;
    let next = prep_groups.filter((g, i) => !removed.has(i));
    if (carry) {
      if (paused() || !previousDo || carry.action !== "restore" || !mark.normal || !Array.isArray(carry.prep_groups) ||
          !rxEqual(carry.clear_exclusion_positions ?? [], clear) || !Array.isArray(carry.one_pack) ||
          carry.one_pack.length !== drugs.length || drugs.length !== source.lines.length) return null;
      const protectedDrugs = protectedRows(drugs);
      if (drugs.some((row, i) => affected.has(i + 1) && protectedDrugs.has(row))) return null;
      const retained = next;
      next = carry.prep_groups;
      if (next.some((g, i) => g?.group_no !== i + 1 || !["one_pack", "separate"].includes(g.kind) ||
          !Array.isArray(g.positions) || !g.positions.length || !Array.isArray(g.timings) ||
          g.positions.some(n => !Number.isInteger(n) || !lines[n - 1] ||
            lines[n - 1].pack_exclusion && !clear.includes(n) || !g.timings.every(t => lines[n - 1].timings.includes(t))))) return null;
      if (clear.some(n => carry.one_pack[n - 1] !== true)) return null;
      // A restored bag also affects the drugs that remained in it during the exclusion.
      if (next.some(g => g.positions.some(n => clear.includes(n)) &&
          g.positions.some(n => protectedDrugs.has(drugs[n - 1])))) return null;
      // Strip only the marked cells from the plan. Every other bag, including
      // the remaining members of an exclusion, must still have the same contents.
      for (const n of affected) for (const t of lines[n - 1].timings) {
        if (marked(n, t) && next.filter(g => g.positions.includes(n) && g.timings.includes(t)).length !== 1) return null;
      }
      const slots = list => withoutMarked(list, marked).flatMap(g => (g.timings.length ? g.timings : [""]).map(t =>
        JSON.stringify([g.kind, g.label, g.note, t, g.positions]))).sort();
      if (!rxEqual(slots(next), slots(retained))) return null;
    }
    return build(next, base, carry);
  }
  function build(next, {drugs, lines, clear, affected, marked, currentGroups}, carry) {
    if (next.length > 20) return null;
    const groups = next.map((g, i) => {
      // Keep the identity of unrelated edits, including any new “今回だけ” selection.
      if (currentGroups && rxEqual(g, currentGroups[g.group_no - 1])) return grid.prep.groups[g.group_no - 1];
      const group = {...g, group_no: i + 1, keys: g.positions.map(n => drugs[n - 1].dataset.key)};
      if (carry) group[proposed] = g.positions.flatMap((n, j) =>
        g.timings.filter(t => marked(n, t)).map(t => [group.keys[j], t]));
      return group;
    });
    if (grid.losesPrepTargets(groups)) return null;
    const marks = new Map();
    for (const [i, row] of drugs.entries()) {
      const one_pack = groups.some(g => g.kind === "one_pack" && g.keys.includes(row.dataset.key)) || null;
      if (carry && carry.one_pack[i] !== one_pack) return null;
      if (clear.includes(i + 1)) marks.set(row, {one_pack, pack_exclusion: "", pack_exclusion_note: ""});
      else if (affected.has(i + 1)) marks.set(row, {one_pack});
      else if (one_pack !== (lines[i].one_pack || null)) return null;
    }
    return {type: "defaults", groups, marks, affected};
  }
  function editing({type, item, values, groups, rows, remove}) {
    if (!item?.[proposed] || remove) return;
    const retain = group => item[proposed].filter(([key, t]) =>
      item.keys.includes(key) && group.keys.includes(key) && group.timings.includes(t));
    if (type === "cell") {
      // The split creates one explicit edit and zero or more untouched rectangles.
      for (const group of groups) if (group !== values && !grid.prep.groups.includes(group)) group[proposed] = retain(group);
    } else if (type === "group") {
      item[proposed] = ["kind", "label", "note"].every(k => (item[k] ?? "") === values[k]) ?
        retain({...values, keys: rows.map(row => row.dataset.key)}) : [];
    }
  }
  function undo(live) {
    const {affected} = applied, drugs = rows();
    if (!appliedState || grid.prep.groups.length !== live.prep_groups.length ||
        [...affected].some(n => !rxEqual(live.lines[n - 1]?.identity, appliedState.lines[n - 1].identity))) return null;
    const removed = new Set();
    const next = withoutMarked(live.prep_groups, (n, t, group) => {
      const cells = grid.prep.groups[group.group_no - 1][proposed];
      if (!cells?.some(([key, time]) => key === drugs[n - 1].dataset.key && time === t)) return false;
      removed.add(n);
      return true;
    });
    return build(next, {drugs, lines: live.lines, affected: removed, clear: [], currentGroups: live.prep_groups});
  }
  function copyProblem(carry) {
    if (!sameSource()) return stale;
    if (paused() && applied !== "manual") {
      if (!(applied ? undo(state()) : plan(null))) return stale;
      return applied ? "通常の包装案を取り消して手入力してください。" : "前回だけの包装を外して手入力してください。";
    }
    if (!applied) return pending;
    if (applied === "manual") return "";
    const live = state();
    if (!rxEqual(live, appliedState)) return undo(live) ? changed : stale;
    if (carry?.action !== "restore") return stale;
    // After restoring an exclusion, the server must explicitly confirm none remain to clear.
    const clear = carry.clear_exclusion_positions;
    if (applied.clear_exclusion_positions?.length && !Array.isArray(clear)) return stale;
    return rxEqual(carry.prep_groups, applied.prep_groups) && rxEqual(carry.one_pack, applied.one_pack) &&
      rxEqual(clear ?? [], []) ? "" : stale;
  }
  function draw(buttons, canToggle, controls, accept) {
    const status = el("span", notice || pending, applied ? "hc-note" : "hc-caution", {tabIndex: -1});
    controls.set("copyStatus", status);
    buttons.push(status);
    if (applied === "manual" || !grid.prepDifferences) return;
    const add = (label, proposal, restore) => {
      const differences = grid.prepDifferences(proposal);
      const button = el("button", label, "chip rx-prep-edit", {type: "button", onclick() {
        if (!canToggle(label, button) || !sameSource() || restore && !offer?.submission.matches()) return;
        const live = applied ? undo(state()) : plan(restore && offer.carry);
        if (!live || !rxEqual(differences, grid.prepDifferences?.(live))) return;
        const undoing = !!applied;
        applied = restore ? {...offer.carry, affected: live.affected} : "manual";
        notice = restore ? "通常の包装案を反映しました。登録前にもう一度照合します。" :
          (undoing ? "通常の包装案を取り消しました。" : "前回だけの包装を外しました。") + "今回の包装を原本で確認してください。";
        offer = null;
        accept(live, undoing);
        appliedState = state();
        if (restore) grid.refreshPrepLegend();
        controls.get("copyStatus")?.focus();
      }});
      controls.set(label, button);
      buttons.push(...differences.map(([drug, change]) => el("span", drug + "　" + change, "hc-note")), button);
    };
    if (applied) {
      const live = state(), reset = undo(live);
      if (paused()) status.textContent = reset ? "復旧中は通常の包装案を使えません。原本で確認してください。" : stale;
      else if (!rxEqual(live, appliedState)) status.textContent = reset ? changed : stale;
      if (reset) add(undoLabel, reset, false);
      return;
    }
    const manual = plan(null);
    if (!manual) {status.textContent = stale; return;}
    const restore = offer?.submission.matches() && plan(offer.carry);
    if (restore) add("通常の包装案を反映", restore, true);
    else status.textContent = paused() ? "復旧中のため、今回の包装は未設定です。原本で確認してください。" :
      "前回だけの包装は保留中です。前回の指定を外し、今回の包装を原本で確認してください。";
    add(removeLabel, manual, false);
  }
  return {draw, editing, copyProblem, get notice() {return notice || pending;},
    recoveryTarget: controls => controls.get(applied ? undoLabel : removeLabel) || controls.get("copyStatus"),
    binding: () => applied && sameSource() ? mark.binding : null,
    proposal(carry, submission) {
      if (applied || !previousDo) return;
      const next = !paused() && carry?.action === "restore" && submission?.matches() ? {carry, submission} : null;
      if (offer || next) {offer = next; grid.refreshPrepLegend();}
    }};
}

// Keep the editing controls outside the legend: recalculating a period redraws the legend.
function rxPrepEditor(grid, unmark) {
  const panel = el("fieldset", null, "rx-prep-editor");
  grid.prepPanel = panel;
  const groups = "prep_groups", mixes = "mixes";
  const named = () => grid.rows().filter(row => row.inputs.drug_name.value.trim());
  const hasPack = rp => rp.directions.supplements.fields.some(field => field.kind.value === "2");
  const conflict = "用法の補足に「一包化」があります。同じ剤に一包化する薬を残すか、補足を確認してください。";
  const action = (text, onclick, cls = "text-button") => el("button", text, cls, {type: "button", onclick});
  // Keep the choice outside prep_groups. A displayed number alone can point to a
  // different bag after a removal, and a row key alone survives product changes.
  const once = grid.onetime = (() => {
    let saved, copying, manual, initial, stored, cleared, problem;
    let stopped = false, wasPaused = false;
    const paused = () => stopped || !!grid.onetimePaused?.();
    const unavailable = "復旧中は「今回だけ」を指定できません。";
    const unmarkHint = "印を外すと通常の変更になります。";
    const chosen = new Map(), controls = new Map();
    const displayedDraft = new Set(), decisions = new Set();
    let manualEdits, appliedBase, draft;
    const target = ({group_no, kind, timings, positions}) => ({group_no, kind, timings, positions});
    const shape = group => JSON.stringify([group.kind, [...group.keys].sort(), [...(group.timings || [])].sort()]);
    const baseline = groups => new Map(groups.map(group => [shape(group), {...group, keys: [...group.keys]}]));
    function binding(group, members) {
      const drugs = members.map(row => [row.dataset.key, !saved && row.selectionDigest,
        ...["drug_name", "drug_code", "code_system"].map(k => row.inputs[k].value.trim())]);
      // Draft decisions follow the same drugs across row moves. A saved mark refers to its edition's row order.
      if (!saved) drugs.sort(([a], [b]) => a.localeCompare(b));
      return JSON.stringify([shape(group), group.label || "", group.note || "", drugs]);
    }
    // A restored bag can move to another time. A new bag for the same drug
    // is independent. Exclusions belong to the row across all its times.
    function restoredKeys(owner, group = owner) {
      const source = draft?.targets.get(owner);
      return source?.kind === group.kind ? group.keys.filter(key => source.keys.includes(key)) : [];
    }
    function trackReplacements(groups) {
      if (!draft || !groups) return;
      // Splits, defaults and copy plans can rebuild groups. Transfer only
      // the drug/time pairs of the bags that the plan actually replaces.
      const prior = grid.prep.groups;
      const replaced = prior.filter(group => !groups.includes(group) && draft.targets.has(group));
      for (const group of groups) {
        if (prior.includes(group) || draft.targets.has(group)) continue;
        const keys = replaced.filter(old => old.kind === group.kind && rxPrepTimingsOverlap(old, group))
          .flatMap(old => restoredKeys(old)).filter(key => group.keys.includes(key));
        if (keys.length) draft.targets.set(group, {kind: group.kind, keys});
      }
    }
    function entries(rows = named()) {
      const list = [];
      function add(owner, group, members, position) {
        const restored = restoredKeys(owner, group).length > 0;
        const text = members.map(row => row.drugLabel + " " + row.inputs.drug_name.value).join("・") +
          "の" + rxTimings(group.timings) + "は" + (position ? "包外" : RX_PREP_KINDS[group.kind]);
        list.push({owner, group, members, position, restored, text, key: binding(group, members)});
      }
      for (const group of grid.prep.groups) {
        const members = rows.filter(row => group.keys.includes(row.dataset.key));
        if (!members.length) continue;
        // grid.collect skips removed and blank rows. Preserve the full original
        // membership for saved marks, which cannot be reassigned to a subset.
        const live = draft && members.length < group.keys.length ?
          {...group, keys: members.map(row => row.dataset.key)} : group;
        add(group, live, members);
      }
      rows.forEach((row, i) => {
        if (row.line.pack_exclusion !== "preference") return;
        add(row, {kind: "excluded", keys: [row.dataset.key], timings: grid.rpOf(row).values().timings,
          note: row.line.pack_exclusion_note}, [row], i + 1);
      });
      return list;
    }
    function exclusion(line, position) {
      return {position, timings: [...line.timings].sort(), reason: "preference", source: "line", instruction: null};
    }
    function resetChoices() {
      chosen.clear();
      decisions.clear();
      manualEdits = new WeakMap();
      draft = null;
    }
    function start({current, copy, origin, loaded = false, previousDo = false}) {
      saved = current?.onetime;
      copying = copy?.onetime && rxOnetimeCopy(grid, copy, previousDo, protectedRows, paused);
      const source = current || copy;
      manual = !origin && !source?.paper_origin && !source?.read_source_kind &&
        (!source || ["manual", "copy"].includes(source.entry_method));
      resetChoices();
      initial = loaded && !saved ? baseline(entries().map(item => item.group)) : null;
      appliedBase = null;
      stored = null;
      cleared = false;
    }
    function load(list) {
      initial = baseline(list.map(item => item.group));
      if (!saved) return;
      const source = grid.viewSource();
      if (saved.prescription_id !== source?.prescription_id || !Array.isArray(saved.targets) ||
          !Array.isArray(saved.exclusions ?? [])) return;
      const items = saved.targets.map(t => {
        const group = t && source.prep_groups?.[t.group_no - 1];
        return group && rxEqual(t, target(group)) && list[t.group_no - 1];
      });
      for (const e of saved.exclusions || []) {
        const line = source.lines[e?.position - 1];
        items.push(line?.pack_exclusion === "preference" && rxEqual(e, exclusion(line, e.position)) &&
          list.find(item => item.position === e.position));
      }
      if (items.length && items.every(Boolean)) stored = items;
    }
    function restoreDraft() {
      if (!manual || saved) return;
      resetChoices();
      // Compare every restore with the source, even after applying a copy
      // plan that also contained the user's own changes.
      const changed = entries(grid.rows()).filter(({group}) => !initial?.has(shape(group)));
      if (!changed.length) return;
      const targets = new WeakMap(changed.map(({owner, group}) => [owner, {kind: group.kind, keys: [...group.keys]}]));
      const sameEdition = grid.editionScope(), actor = grid.actorInfo();
      draft = {targets, current: () => sameEdition() && rxEqual(actor, grid.actorInfo())};
    }
    // A decision is valid only for the complete current bag, products and
    // timings. Several bags can require independent decisions after a split.
    const undecided = ({restored, key}) => restored && !decisions.has(key);
    function rememberChoices() {
      if (!manual || saved) return;
      const marks = new Map(chosen);
      const previous = new Set(decisions);
      const eligible = currentEligibility();
      const before = new Map(entries().map(item =>
        [item.key, {owner: item.owner, binding: manualEdits.get(item.owner), eligible: !!eligible(item)}]));
      // Run after the revision check, while the edited groups are still live.
      // Decisions made on unrelated drugs since this edit stay in place.
      return () => {
        const current = currentEligibility();
        for (const item of entries()) {
          const {key} = item;
          // Excluding a member can revoke a choice without changing the bag.
          if (before.get(key)?.eligible === !!current(item)) {
            before.delete(key);
            continue;
          }
          if (!marks.has(key)) chosen.delete(key);
          decisions.delete(key);
        }
        for (const [key, {owner, binding}] of before) {
          if (binding) manualEdits.set(owner, binding);
          else manualEdits.delete(owner);
          if (previous.has(key)) decisions.add(key);
          if (marks.has(key)) chosen.set(key, marks.get(key));
        }
      };
    }
    const detached = "「今回だけ」の対象が変わりました。指定を外して、包装を確認してください。";
    function syncStored(list) {
      if (stored) {
        const live = stored.map((item, i) => item.position ? list.find(next => next.position === item.position) :
          list[saved.targets[i].group_no - 1]);
        stored = live.every((item, i) => item?.key === stored[i].key) ? live : null;
      }
      if (!stored) cleared = false;
    }
    function protectedRows(rows) {
      const source = grid.viewSource(), blocked = new Set();
      for (const change of grid.medication?.collect().medication_changes || []) {
        const previous = change?.previous;
        if (!previous || !["stop", "hold", "switch"].includes(change.relation)) continue;
        const {prescription_id, version, position} = previous;
        if (prescription_id == null) {
          blocked.add(rows[position - 1]);
          continue;
        }
        if (prescription_id !== source?.prescription_id) continue;
        // A reference uses the ordinal in that edition, never the possibly sparse DB position.
        if (!Number.isSafeInteger(version) || version !== source.version ||
            !Number.isSafeInteger(position) || !source.lines?.[position - 1]) return new Set(rows);
        for (const row of rows) if (row.loadedPosition === position) blocked.add(row);
      }
      return blocked;
    }
    // Row positions and stop/switch references can change before the legend redraws.
    function currentEligibility() {
      const blocked = protectedRows(named());
      const changed = ({group, key, owner, restored}) => {
        if (restored) return !initial?.has(shape(group));
        return manualEdits.get(owner) === key && !(appliedBase || initial)?.has(shape(group));
      };
      return item => {
        const {group, members, position} = item;
        return changed(item) &&
          ["one_pack", "separate", "excluded"].includes(group.kind) && group.timings?.length &&
          ["present", "empty", "cleared"].includes(grid.instructionState()) &&
          !grid.instructions.some(item => ["packing", "processing", "mixing", "powder_liquid_mix", "topical_mix", "injection_mix"].includes(item.kind) &&
            grid.instructionRows(item, members).length && (item.kind !== "packing" || !item.timings?.length || item.timings.some(t => group.timings.includes(t)))) &&
          members.length === group.keys.length && members.every(row => {
            const line = grid.rpOf(row).values();
            return !blocked.has(row) && row.inputs.drug_code.value.trim() && row.inputs.code_system.value &&
              (position ? !grid.prep.groups.some(g => g.keys.includes(row.dataset.key)) : !row.line.pack_exclusion) &&
              !row.line.mix_no && !row.line.unreadable_direction && group.timings.every(t => line.timings.includes(t)) &&
              !line.direction?.supplements?.some(s => ["2", "4"].includes(s.kind)) &&
              !grid.prep.groups.some(g => g.kind === "crush" && g.keys.includes(row.dataset.key));
          });
      };
    }
    function choices(list = entries()) {
      const live = list.filter(currentEligibility());
      // Expire choices as soon as the bag changes or becomes ineligible.
      // Only the explicit undo operation can restore the previous choice.
      if (decisions.size) {
        const current = new Set(live.map(item => item.key));
        for (const key of decisions) if (!current.has(key)) decisions.delete(key);
      }
      const pending = live.filter(undecided);
      // Offer a joint decision only for an unambiguous one-row reduction.
      // Both controls name the outcome for the remaining group.
      const bags = pending.filter(item => item.group.kind === "one_pack");
      const pairs = [];
      for (const item of pending.filter(item => item.position)) {
        for (const bag of bags) {
          const group = bag.group;
          const original = initial?.get(shape({...group, keys: [...group.keys, ...item.group.keys]}));
          if (original && (original.label || "") === (group.label || "") && (original.note || "") === (group.note || "")) {
            pairs.push({item, bag});
          }
        }
      }
      for (const pair of pairs) {
        if (pairs.some(other => pair !== other && (other.item === pair.item || other.bag === pair.bag))) continue;
        pair.item.bag = pair.bag;
        pair.item.joint = "一包化は通常の変更になります（" + pair.bag.text + "）。";
        pair.bag.paired = true;
      }
      return live;
    }
    function request() {
      // The server checks clear against the previous edition. Recheck the live rows even before redraw.
      if (cleared) syncStored(entries());
      if (saved) return {onetime: {echo: saved, ...(cleared && {clear: true})}};
      const source_binding = copying?.binding();
      const source = source_binding ? {source_binding} : {};
      if (!chosen.size) return source_binding ? {onetime: source} : {};
      if (draft && !draft.current()) return {onetime: {group_nos: []}};
      const numbers = [], positions = [], eligible = currentEligibility();
      entries().forEach((item, i) => {
        if (chosen.has(item.key) && !undecided(item) && eligible(item)) {
          (item.position ? positions : numbers).push(item.position || i + 1);
        }
      });
      // Never submit a surviving subset if a member disappeared before the redraw.
      if (numbers.length + positions.length !== chosen.size) return {onetime: {group_nos: []}};
      return {onetime: {...source, ...(numbers.length && {group_nos: numbers}), ...(positions.length && {exclusion_positions: positions})}};
    }
    function reviewEntries() {
      const list = entries();
      if (cleared) syncStored(list);
      if (saved) {
        return cleared ? [{type: "「今回だけ」", label: "「今回だけ」の解除", detail: review(list), signature: "clear",
          target: () => controls.get("saved")}] : [];
      }
      const eligible = currentEligibility();
      return list.flatMap(item => chosen.has(item.key) && !undecided(item) && eligible(item) ?
        [{type: "「今回だけ」", label: "「今回だけ」の指定", detail: item.text, signature: item.key,
          target: () => {
            const direct = controls.get(item.key) || controls.get("regular:" + item.key);
            if (direct) return direct;
            const positions = grid.prepPositions();
            const key = positions.get(item.owner) || positions.get(item.group);
            return key ? grid.prepTarget(...key.split(".")) : null;
          }}] : []);
    }
    function matches(record, asked) {
      if (!asked || asked.clear) return record.onetime == null;
      if (asked.source_binding && (asked.source_binding !== copying?.binding() ||
          record.copied_from !== grid.viewSource()?.prescription_id)) return false;
      if (asked.source_binding && !asked.group_nos && !asked.exclusion_positions) return record.onetime == null;
      if (asked.echo) return rxEqual(record.onetime, asked.echo);
      const mark = record.onetime;
      return mark?.prescription_id === record.prescription_id && mark.version === record.version &&
        /^[a-f0-9]{64}$/.test(mark.binding) && /^[a-f0-9]{64}$/.test(mark.digest) &&
        rxEqual(mark.targets, (asked.group_nos || []).map(n => target(record.prep_groups[n - 1]))) &&
        rxEqual(mark.exclusions, asked.exclusion_positions?.map(n => exclusion(record.lines[n - 1], n)));
    }
    function review(list) {
      if (saved) syncStored(list || entries());
      if (saved && !stored) return "保存済みの印を保持します。変更前の対象を照合できません。";
      if (cleared) return "「今回だけ」を解除します。今回の包装は変わりません。";
      if (saved) {
        // A later edition may have substituted a different drug at the same position.
        const descriptions = saved.version === grid.viewSource().version ? stored.map(item => item.text) :
          [...saved.targets, ...saved.exclusions || []].map(t =>
            `第${saved.version}版の${(t.positions || [t.position]).join("・")}行目　${rxTimings(t.timings)}は${t.position ? "包外" : RX_PREP_KINDS[t.kind]}`);
        return "保存済みの指定を保持します（" + descriptions.join("。") + "）。";
      }
      return [copying?.notice, chosen.size ? [...chosen.values()].join("。") + "。次回はこの変更を引き継ぎません。" : ""].filter(Boolean).join(" ");
    }
    function refresh(key) {
      // A limit on reuse changes no preparation fields or row undo data.
      grid.prepStarted();
      grid.changed();
      (controls.get(key) || grid.rows()[0]?.op)?.focus();
    }
    function canToggle(key, button) {
      if (draft && !draft.current()) return false;
      if (controls.get(key) !== button || !grid.legend.contains(button) || !grid.operationScope()()) return false;
      const pending = grid.prepInput || grid.instructionInput;
      pending?.focus();
      return !pending;
    }
    function draw(buttons) {
      wasPaused = paused();
      controls.clear();
      displayedDraft.clear();
      problem = null;
      // 前回Do loads the source rows after start(). Capture them even while
      // the previous one-time packaging is waiting for a choice.
      if (!manual && !saved && !copying) return;
      if (!initial) load(entries());
      if (copying) {
        copying.draw(buttons, canToggle, controls, (plan, undoing) => {
          if (!undoing) appliedBase = baseline(plan.groups);
          grid.history.clear();
          grid.prepStarted();
          rxApplyPrep(grid, plan);
        });
        if (!copying.binding()) return;
      }
      if (!manual && !saved) return;
      if (!saved && !chosen.size && !draft && !grid.prep.groups.some(group => manualEdits.has(group)) &&
          !named().some(row => manualEdits.has(row))) return;
      const list = entries();
      if (saved) {
        buttons.push(el("span", "今回だけ　" + review(list), "hc-note"));
        if (stored) {
          const button = action(cleared ? "解除を取り消す" : "「今回だけ」をすべて解除", () => {
            if (!canToggle("saved", button)) return;
            cleared = !cleared;
            refresh("saved");
          }, "chip rx-prep-edit");
          controls.set("saved", button);
          buttons.push(button);
        }
        return;
      }
      const missing = new Map(chosen);
      const live = choices(list);
      if (wasPaused && live.length) buttons.unshift(el("span", unavailable, "hc-caution"));
      function toggle({key, text, owner, bag, joint = ""}, regular = false) {
        const stale = !owner;
        const selected = chosen.has(key);
        const label = stale ? "指定を外す" : bag ? (regular ? "両方を通常の変更にする" : "今回だけ（包外のみ）") :
          regular ? "通常の変更にする" : selected ? "印を外す" : "今回だけ";
        const id = regular ? "regular:" + key : key;
        const control = action(label, () => {
          if (!canToggle(id, control)) return;
          if (!selected && !regular && paused()) {
            grid.refreshPrepLegend();
            (controls.get("regular:" + key) || controls.get(key))?.focus();
            return;
          }
          if (!stale) {
            const current = choices().find(item => item.owner === owner && item.key === key);
            if (!current || current.bag?.key !== bag?.key || current.bag?.owner !== bag?.owner) return;
            if (bag) decisions.add(bag.key);
            if (current.restored) decisions.add(key);
          } else {
            decisions.delete(key);
          }
          if (selected || regular) chosen.delete(key);
          else chosen.set(key, text);
          refresh(key);
        }, "chip rx-prep-edit" + (selected ? " chip-info" : ""));
        control.setAttribute("aria-label", label + (selected && !stale ? "　今回だけ　" : "　") + text +
          (joint && "　" + joint) +
          (selected && !stale && !wasPaused ? "　次回はこの変更を引き継ぎません。" : ""));
        if (!regular) control.setAttribute("aria-pressed", String(selected));
        controls.set(id, control);
        return control;
      }
      for (const [i, item] of list.entries()) {
        const {key, text, position} = item;
        if (!live.includes(item)) continue;
        const edit = grid.prepTarget(position ? "exclusions" : groups, position || i + 1);
        const at = buttons.indexOf(edit);
        if (at < 0) continue;
        if (missing.delete(key)) {
          if (undecided(item)) chosen.delete(key);
          else chosen.set(key, text);
        }
        const selected = chosen.has(key);
        const control = !wasPaused || selected ? toggle(item) : null;
        const pair = el("div", null, "rx-prep-fields", edit);
        if (item.restored) displayedDraft.add(key);
        if (undecided(item)) {
          const regular = toggle(item, true);
          (control || regular).rxTargets = edit.rxTargets;
          pair.append(el("span", "下書きの変更　" + text, "hc-note"));
          if (item.bag) pair.append(el("span", item.joint, "hc-note"));
          pair.append(el("div", null, "rx-prep-fields", control, regular));
        } else {
          if (control) pair.append(control);
          else controls.set(key, edit);
          if (item.restored && !selected) pair.append(el("span", "通常の変更", "hc-note"));
        }
        buttons.splice(at, 1, pair);
        if (selected) buttons.splice(at + 1, 0, el("span", wasPaused ? "未保存の印　" + text :
          "今回だけ　" + text + " → 次回はこの変更を引き継ぎません", "hc-note"));
      }
      if (missing.size) {
        for (const [key, text] of missing) {
          problem = toggle({key, text});
          buttons.push(el("span", detached + "（変更前　" + text + "）", "hc-caution"), problem);
        }
      }
    }
    // A preview or review may already be open when metadata changes. Do not
    // turn its selection into an unmarked request or reuse a restoration.
    function recoveryProblem() {
      if (!paused()) return "";
      return chosen.size ? unavailable : copying?.copyProblem() || "";
    }
    return {start, restoreDraft, rememberChoices, request, matches, review, draw, recoveryProblem, reviewEntries,
      stop() {
        stopped = true;
        grid.refreshPrepLegend();
        return unavailable;
      },
      hasControls: () => Boolean(saved || controls.size),
      proposal: (carry, submission) => copying?.proposal(carry, submission),
      copyProblem: carry => copying?.copyProblem(carry),
      editing(plan) {
        trackReplacements(plan.groups);
        copying?.editing(plan);
      },
      applied(plan) {
        if (!manual || saved || plan.remove || !["group", "cell", "batch", "exclude"].includes(plan.type)) return;
        if (plan.type === "batch" && !plan.packaging) return;
        const edited = plan.type === "exclude" ? plan.row : plan.type === "cell" ? plan.values : plan.item || grid.prep.groups.at(-1);
        const item = entries().find(entry => entry.group === edited || entry.owner === edited);
        if (item && !item.restored) manualEdits.set(item.owner, item.key);
      },
      validate(issue, fields) {
        if (wasPaused !== paused()) grid.refreshPrepLegend();
        if (draft && !draft.current()) {
          if (decisions.size) {
            decisions.clear();
            displayedDraft.clear();
          }
          issue(grid.rows()[0]?.op, "復元した包装の処方か入力権限が変わりました。処方を開き直してください。");
        }
        if (draft && (!copying || copying.binding())) {
          // Product selection and timing edits need not redraw the legend.
          // Validate the live targets, refreshing controls only when they changed.
          const live = choices().filter(item => item.restored);
          if (live.length !== displayedDraft.size || live.some(item => !displayedDraft.has(item.key))) {
            grid.refreshPrepLegend();
          }
          for (const item of live) if (undecided(item) && !item.paired) {
            const message = wasPaused ? "原本を確認し、通常の変更にするか包装を直してください。" :
              item.bag ? "「今回だけ（包外のみ）」か「両方を通常の変更にする」を選んでください。" :
              "「今回だけ」か「通常の変更にする」を選んでください。";
            issue(controls.get((wasPaused ? "regular:" : "") + item.key) || item.members[0].op, message, item.text + "　");
          }
        }
        if (problem) issue(problem, detached);
        else if (chosen.size && request().onetime.group_nos?.length === 0) issue(grid.rows()[0]?.op, detached);
        if (wasPaused) {
          for (const [key, text] of chosen) issue(controls.get(key) || grid.rows()[0]?.op, unmarkHint, text + "　");
          const reason = copying?.copyProblem();
          if (reason) issue(copying.recoveryTarget(controls), reason);
        }
        if (fields.some(field => field === "onetime" || field.startsWith("onetime.") && field !== "onetime.disabled")) {
          issue(controls.values().next().value || grid.rows()[0]?.op, "「今回だけ」を保存できません。対象の薬、原本の指示、期間と包装を確認してください。");
        }
      }};
  })();
  const targets = new Map();
  grid.prepTarget = (kind, number) => targets.get(kind + "." + number);
  grid.prepPositions = () => new Map([...targets].map(([key, button]) => [button.prepItem, key]));
  grid.clearPrepEditor = () => {
    if (grid.prepInput) unmark?.(grid.prepInput);
    panel.replaceChildren();
    panel.hidden = true;
    grid.prepInput = null;
    grid.history.clearHint();
    grid.editorClosed?.();
  };
  grid.clearPrepEditor();
  let warnings = new Set(), invalid = new Set(), arrange;
  grid.setPrepWarnings = items => {
    if (!items.size && !warnings.size) return;
    warnings = items;
    arrange?.();
  };
  grid.prepProblems = (issue, serverFields) => {
    once.validate(issue, serverFields || []);
    if (grid.prepInput) issue(grid.prepInput, "調剤の入力を「入力に反映」するか、「やめる」を選んでください。");
    for (const rp of grid.rps()) {
      const rows = grid.rowsOf(rp).filter(row => row.inputs.drug_name.value.trim());
      if (rows.length && rows.every(row => row.line.pack_exclusion) && hasPack(rp)) issue(rows[0].op, conflict, rows[0].drugLabel + "　");
    }
    // A local preflight has no update for the visible server errors.
    // Only a refresh with an explicit empty list clears the last one.
    if (!serverFields) return;
    const problems = new Set();
    for (const field of serverFields) {
      const [name, index, part] = field.split(".");
      const exclusion = name === "lines" && (part === "pack_exclusion" || part === "pack_exclusion_note");
      if (!exclusion && name !== groups && name !== mixes) continue;
      const target = grid.prepTarget(exclusion ? "exclusions" : name, index || 1);
      if (target) problems.add(target.prepItem);
      if (exclusion) continue; // The row menu owns the validation message.
      const label = name === groups ? "調剤グループ" : "混合";
      const hint = {label: "名前は20字以内です。", note: "指示は100字以内です。", ratio_text: "比率は40字以内です。",
        positions: "対象の薬を選んでください。", timings: "服用時点を確認してください。", rp_no: "同じ剤の薬を選んでください。"};
      const message = hint[part] || (index ? "対象の薬と指示を確認してください。" : "20件まで入力できます。");
      const prefix = label + (index || "") + "　";
      if (!target && index) {
        // The action cell is only as wide as its button. Keep the full guidance in the error list.
        const command = name === groups ? "調剤をまとめる" : "混合にする";
        issue(grid.rows()[0]?.op, "要確認", prefix + `行の操作で「${command}」を開き、${message}　`);
      } else issue(target || grid.rows()[0]?.op, message, prefix, target && (() => target.openProblem(part)));
    }
    if (problems.size || invalid.size) {
      invalid = problems;
      arrange?.();
    }
  };

  // A warning can move a button in either direction. Follow the instruction
  // across the whole legend, even if it has left the list or changed number.
  function rememberList() {
    const list = grid.legend.querySelector(".rx-prep-list");
    const active = document.activeElement;
    const inside = grid.legend.contains(active);
    const top = list?.open ? list.lastElementChild.scrollTop : 0;
    if (!inside && !top) return;
    return promoted => {
      const current = grid.legend.querySelector(".rx-prep-list");
      if (top && current?.open) current.lastElementChild.scrollTop = top;
      if (!inside) return;
      const same = active.prepItem && [...targets.values()].find(button => button.prepItem === active.prepItem);
      if (!same && active !== list?.firstElementChild && grid.legend.contains(active)) return;
      const next = same || current?.firstElementChild || promoted || targets.values().next().value || grid.rows()[0]?.op;
      if (!next) return;
      if (current?.contains(next) && next !== current.firstElementChild) current.open = true;
      if (next === document.activeElement) return;
      next.focus({preventScroll: true});
      next.scrollIntoView?.({block: "nearest", inline: "nearest"});
    };
  }

  // Keep the original order and button identities. Only standalone edits
  // left by once.draw can be grouped. Reconcile once per comparison, including
  // when an edit clears the marks without rebuilding the prescription grid.
  function prepList(buttons, methods, open) {
    const directLimit = 3;
    const edits = buttons.filter(button => methods.has(button));
    if (edits.length <= directLimit) return;
    const counts = el("span");
    const summary = el("summary", null, "button", counts,
      el("span", "一覧を開く", "rx-prep-expand"), el("span", "一覧を閉じる", "rx-prep-collapse"));
    const list = el("div", null, "rx-prep-fields");
    const details = el("details", null, "board-options rx-prep-list", summary, list);
    details.open = open;
    let grouped = new Set();
    return () => {
      const ordinary = new Set(edits.filter(({prepItem}) => !warnings.has(prepItem) && !invalid.has(prepItem) &&
        prepItem !== grid.prepInput?.prepItem));
      const next = ordinary.size > directLimit ? ordinary : new Set();
      if (next.size === grouped.size && [...next].every(button => grouped.has(button))) return;
      const restore = rememberList();
      const promoted = edits.find(button => grouped.has(button) && !ordinary.has(button));
      if (!details.parentNode) grid.legend.append(details);
      // Insert before the next sibling in the same section. Unchanged buttons
      // stay mounted, including the one currently being pressed.
      let direct = details, listed = null;
      for (let i = buttons.length - 1; i >= 0; i--) {
        const button = buttons[i];
        if (next.has(button)) {
          if (!grouped.has(button)) list.insertBefore(button, listed);
          listed = button;
        } else {
          if (grouped.has(button)) direct.before(button);
          direct = button;
        }
      }
      if (next.size) {
        const totals = new Map();
        for (const button of next) {
          const method = methods.get(button);
          totals.set(method, (totals.get(method) || 0) + 1);
        }
        counts.textContent = [...totals].map(([method, n]) => method + " " + n + "件").join("・");
      } else {
        details.open = false;
        details.remove();
      }
      grouped = next;
      restore?.(promoted);
    };
  }

  grid.refreshPrepLegend = () => {
    const {changes, numbers} = grid.mixPlan();
    // Recovery changes the available actions, not the comparison. Move its
    // live nodes so clearing the comparison still removes the same marks.
    const previous = new Map([...targets.values()].map(button => [button.prepItem, button]));
    grid.drawPrepLegend(changes, numbers, previous);
  };
  grid.drawPrepLegend = (changes, numbers, previous) => {
    const restore = rememberList();
    const wasOpen = !!grid.legend.querySelector(".rx-prep-list")?.open;
    grid.refreshPrepUndo?.();
    for (const target of targets.values()) unmark?.(target);
    targets.clear();
    const buttons = [], methods = new Map(), rows = named(), model = rxDoseProjection(grid.displayRx());
    function entry(key, title, type, row, item, needs = false) {
      const button = action(title, () => open(type, row, item), "chip rx-prep-edit" + (needs ? " chip-warn" : ""));
      button.prepItem = item;
      button.rxTargets = () => named().filter(drug => type === "group" ? item.keys.includes(drug.dataset.key) :
        type === "mix" ? drug.line.mix_no === item.mix_no : drug === row);
      button.openProblem = part => open(type, row, item, part, button);
      if (type === "group") button.openCell = (drug, cell) => open(type, drug, item, null, button, cell);
      if (key) targets.set(key, button);
      const prior = previous?.get(item);
      if (prior) button.append(...prior.querySelectorAll(".rx-diff"));
      if (!needs) {
        methods.set(button, type === "group" ? RX_PREP_KINDS[item.kind] : type === "mix" ? "混合" : "包外");
      }
      buttons.push(button);
    }
    let number = 0;
    for (const [index, group] of grid.prep.groups.entries()) {
      const row = rows.find(item => group.keys.includes(item.dataset.key));
      const scope = rxScopeText(group);
      if (!row) {
        buttons.push(chip(rxInstructionLine(rxGroupName(group), scope, "対象の薬を確認"), "warn"));
        continue;
      }
      const resolved = model.rows.some(r => r.groups.includes(model.groups[index]));
      number++;
      entry(groups + "." + number, rxInstructionLine(rxGroupName(group), scope, group.note, !resolved && "対象・服用時点を確認"),
        "group", row, group, !resolved);
    }
    for (const mix of grid.prep.mixes) {
      const changed = changes.has(mix.mix_no);
      const row = rows.find(item => item.line.mix_no === mix.mix_no);
      entry(changed ? null : mixes + "." + numbers.get(mix.mix_no),
        rxInstructionLine(rxMixLabel(mix.mix_no, numbers), changed ? "解除の確認が必要です" : mix.ratio_text, mix.note),
        "mix", row, mix, changed);
    }
    for (const [index, row] of rows.entries()) if (row.line.pack_exclusion) {
      const timing = row.line.pack_exclusion === "preference" && rxTimings(grid.rpOf(row).values().timings);
      entry("exclusions." + (index + 1), [row.drugLabel, timing, "包外", RX_PACK_EXCLUSIONS[row.line.pack_exclusion], row.line.pack_exclusion_note].filter(Boolean).join("　"),
        "exclude", row, row.line);
    }
    once.draw(buttons);
    grid.legend.replaceChildren(...(buttons.length ? [el("span", "調剤の指示", "rx-legend-title"), ...buttons] : []));
    arrange = prepList(buttons, methods, wasOpen);
    arrange?.();
    grid.legend.hidden = !buttons.length;
    restore?.();
    grid.drawInstructions(model, {changes, numbers});
  };

  const mixProblem = (rows, item) => {
    if (rows.length < 2 || rows.some(drug => grid.rpOf(drug) !== grid.rpOf(rows[0]))) return "同じ剤から薬を2つ以上選んでください。";
    return rows.some(drug => drug.line.mix_no && drug.line.mix_no !== item?.mix_no) ?
      "別の混合に入っている薬があります。先に解除してください。" : "";
  };
  const exclusionProblem = row => {
    const rp = grid.rpOf(row);
    return hasPack(rp) && !named().some(drug => grid.rpOf(drug) === rp && drug !== row && !drug.line.pack_exclusion) ? conflict : "";
  };
  // G/C seed an editable list with the opening row and the selection. I/X from a row
  // always start with that row alone. An existing group or mixture owns its own members.
  grid.prepOperation = (type, origin, item = null, selection = grid.readSelection()) => {
    if (type === "batch") {
      const candidates = selection.targets("selected");
      const canOpen = !selection.reason && candidates.includes(origin) && candidates.length >= 2 && !rxBatchPendingInput(grid);
      return {canOpen, caption: canOpen ? `（選択${candidates.length}薬）` : "",
        current: () => selection.current({checkPage: true, periodRows: candidates})};
    }
    const multiple = type === "group" || type === "mix";
    if (type === "instruction" && !item && !origin && selection.rows.length === 1) origin = selection.rows[0];
    const scope = item && type !== "exclude" ? type : multiple ? "withOrigin" : origin ? "origin" : "selected";
    const attached = !item || (type === "group" ? grid.prep.groups.includes(item) :
      type === "mix" ? grid.prep.mixes.includes(item) : type === "exclude" ? origin?.line === item : grid.instructions.includes(item));
    const candidates = !attached ? [] : scope === "instruction" ? grid.instructionRows(item, selection.rows) :
      selection.targets(scope, origin, item);
    // A saved group or mixture can be corrected while checking its instruction.
    // The open instruction then becomes stale and must be reviewed again.
    const correcting = multiple && item && !grid.prepInput;
    const blocked = selection.reason || (!correcting && selection.pending) || (!attached && "対象が変わりました。") ||
      ((origin || type === "exclude") && !selection.rows.includes(origin) ? "薬品名を確認してください。" : "");
    const reason = blocked || (type === "mix" ? mixProblem(candidates, item) : type === "exclude" ? exclusionProblem(origin) : "");
    const requiresReview = !!reason || candidates.some(drug => !selection.visible.includes(drug));
    const caption = blocked ? "（" + blocked + "）" : !selection.selected.length ? "" :
      multiple ? `（この薬を含む${candidates.length}薬）` : "（この薬のみ）";
    const current = () => selection.current({periodRows: candidates});
    return {type, origin, scope, candidates, reason, requiresReview, canOpen: !blocked, allowed: !reason, caption, current,
      targets: reason ? [] : candidates};
  };
  // A packaging proposal has explicit timings and a method. Opening an individual
  // editor is not such a proposal, and a mix or infusion never goes through this path.
  grid.packagingOperation = (selection, scope, intent, previous = null, origin = null, review = null) => {
    const candidates = ["origin", "page", "selected", "group"].includes(scope) ? selection.targets(scope, origin, intent.group) : [];
    // The dialog can narrow the selection, never extend it to a different row.
    const rows = review ? candidates.filter(row => review.included.has(row.dataset.key)) : candidates;
    const keys = drugs => drugs.map(row => row.dataset.key);
    const current = () => selection.current({checkPage: !review?.includeHidden});
    if (!current() || review && rows.length !== review.included.size || previous && (previous.scope !== scope || !previous.allowed || !previous.current())) {
      return {scope, origin, current, plan: null, allowed: false, reason: selection.reason || "薬や選択範囲が変わりました。",
        candidates: rows, targets: [], requiresReview: true};
    }
    const plan = rxPrepPlan(rxDoseProjection(selection.rx), {...intent, keys: keys(rows),
      visibleKeys: keys(rows.filter(row => review?.includeHidden || selection.visible.includes(row))), generation: selection.edition}, previous?.plan);
    if (plan.ready && intent.type === "group") {
      const limit = grid.defaultPrep?.limit({type: "batch", groups: plan.after.groups.map(entry => entry.group?.source || entry)});
      if (limit) {
        plan.problem = {code: "limit", reason: limit, repair: null};
        plan.ready = false;
        plan.targets = [];
        plan.after = plan.before;
      }
    }
    const reason = plan.problem?.reason || plan.excluded[0]?.reason || (!plan.ready ? "変更する薬がありません。" : "");
    return {scope, origin, current, plan, allowed: plan.ready, reason, candidates: rows, targets: plan.targets,
      requiresReview: !plan.ready || !!plan.counts.hidden || !!plan.affected.reviewKeys.length};
  };
  function open(type, row, item, part, source, cell) {
    if (grid.prepInput) {grid.prepInput.focus(); return;}
    const operation = grid.prepOperation(type, row, item);
    if (!operation.canOpen) {grid.instructionInput?.focus(); return;}
    const group = type === "group", mix = type === "mix";
    const mixPlan = mix && item ? grid.mixPlan() : null;
    const mixLabel = mixPlan && rxMixLabel(item.mix_no, mixPlan.numbers);
    const title = cell ? `この薬の${RX_TIMINGS[cell.timing]}だけを編集（全期間）` :
      group ? "調剤をまとめる" : mix ? "混合にする" : "一包化から外す";
    const error = el("p", "", "hc-caution", {role: "alert"});
    const warn = (text, input) => {error.textContent = text; input?.focus();};
    const controls = el("div", null, "rx-prep-fields");
    const text = (label, name, maxLength, value) => {
      const input = el("input", null, "", {name, maxLength, value: value || ""});
      controls.append(rxLabeled(label, input));
      return input;
    };
    const members = [], timings = [];
    const exclusionIdentity = () => JSON.stringify(named().map(drug => [grid.mixMember(drug), grid.rpOf(drug).number]));
    const originalExclusion = type === "exclude" ? exclusionIdentity() : null;
    panel.append(el("legend", mixLabel ? mixLabel + "を編集" : title));
    let kind, reason, label, ratio, opening;
    if (cell) {
      const code = row.inputs.drug_code.value;
      panel.append(el("strong", [row.drugLabel, row.inputs.drug_name.value, code && "薬剤コード " + code].filter(Boolean).join("　"), "hc-note"));
    } else if (group && item) {
      panel.append(el("p", `組全体を編集します。対象は${item.keys.length}薬（${rxTimings(item.timings) || "全時点"}・全期間）です。`));
    }
    if (group) {
      const {one_pack, separate} = RX_PREP_KINDS;
      kind = rxSelect("prep_kind", cell ? {one_pack, separate} : RX_PREP_KINDS, item?.kind || "one_pack");
      panel.append(rxLabeled("種類", kind));
    }
    if (!cell && (group || mix)) {
      const drugs = el("fieldset", null, "rx-prep-members", el("legend", mix ? "同じ剤の薬を2つ以上、表の順に混合" : "対象の薬"));
      for (const drug of named()) {
        const checked = operation.candidates.includes(drug);
        const input = el("input", null, "", {type: "checkbox", name: "prep_member", checked});
        drugs.append(el("label", null, "", input, el("span", drug.drugLabel + "　" + drug.inputs.drug_name.value)));
        members.push({drug, input});
      }
      panel.append(drugs);
      if (group) {
        const times = el("fieldset", null, "rx-prep-fields", el("legend", "服用時点"));
        for (const [key, name] of Object.entries(RX_TIMINGS)) {
          const input = el("input", null, "", {type: "checkbox", name: "prep_timing", value: key, checked: !!item?.timings?.includes(key)});
          times.append(el("label", null, "", input, el("span", name)));
          timings.push(input);
        }
        panel.append(times);
      } else {
        const change = mixPlan?.changes.get(item.mix_no);
        if (change) panel.append(el("p", change.reason + "元の比率を確認し、必要なら入れ直してください。", "hc-caution"));
        ratio = text((mixLabel ? mixLabel + "の" : "") + "比率（表の順、40字まで）", "prep_ratio", 40, item?.ratio_text);
      }
    } else if (!cell) {
      reason = rxSelect("prep_reason", {"": "理由を選ぶ", ...RX_PACK_EXCLUSIONS}, row.line.pack_exclusion);
      panel.append(el("p", row.drugLabel + "　" + row.inputs.drug_name.value + "をすべての一包化グループから外します。"),
        rxLabeled("包外の理由", reason));
    }
    if (group) label = text("名前（20字まで）", "prep_label", 20, item?.label);
    const note = text(reason ? "理由の補足（その他は必須、100字まで）" : "指示（100字まで）", "prep_note", 100,
      reason ? row.line.pack_exclusion_note : item?.note);
    if (cell) {
      // A new bag has no label or instruction until the user supplies one.
      const drafts = new Map();
      let previous = kind.value;
      kind.onchange = () => {
        drafts.set(previous, [label.value, note.value]);
        [label.value, note.value] = drafts.get(kind.value) || ["", ""];
        previous = kind.value;
      };
    }
    const stale = () => {
      if (type === "exclude" ? grid.rows().includes(row) && exclusionIdentity() === originalExclusion :
          openedSelection.current({selection: !cell && operation.scope === "withOrigin",
            periodRows: [...operation.candidates, ...selectedRows()]})) return false;
      warn("薬剤や並びが変わりました。「やめる」を選び、もう一度開いてください。");
      return true;
    };
    const rememberChange = plan => {
      // A mix can outlive every one of its rows. Its release has no pack undo.
      if (mix) return;
      const values = plan.values || item;
      const count = plan.rows?.length || values?.keys?.length || 1;
      const summary = group ? rxInstructionLine(cell && row.drugLabel, rxScopeText(values), RX_PREP_KINDS[values.kind], values.label,
        count + (cell ? "薬の包装を" : "薬の組を") + (plan.remove ? "外しました。" : item ? "変更しました。" : "作りました。")) :
        rxInstructionLine(row.drugLabel, plan.remove ? "包外を解除しました。" : rxExclusionText(plan.reason) + "に変更しました。");
      return rxPrepUndo(grid, row.inputs.drug_name, summary, group && values.kind === "crush");
    };
    const finish = plan => {
      if (panel.hidden || !panel.contains(controls)) return;
      const limit = plan && grid.defaultPrep?.limit(plan);
      if (limit) return warn(limit);
      grid.clearPrepEditor();
      if (plan) {
        const remember = rememberChange(plan);
        rxApplyPrep(grid, plan);
        remember?.();
      } else grid.changed();
      (grid.rows().includes(row) ? row : grid.rows()[0])?.inputs.drug_name.focus();
    };
    const selectedRows = () => cell ? [row] : members.filter(member => member.input.checked).map(member => member.drug);
    const remove = () => {
      if (!panel.contains(controls) || stale()) return;
      const period = !mix && rxPrepPeriodProblem(grid, operation.candidates);
      if (period) return warn(period);
      finish({type, item, row, remove: true});
    };
    const apply = () => {
      if (!panel.contains(controls) || stale()) return;
      const rows = selectedRows();
      const memo = note.value.trim();
      // Replacing a group also removes its unchecked members.
      const affected = group && item && !cell ? [...operation.candidates, ...rows] : reason ? [row] : rows;
      const period = rxPrepPeriodProblem(grid, affected);
      if (period) return warn(period);
      if (cell) {
        const live = rxDoseProjection(grid.displayRx());
        const {snapshot, sources} = rxPrepSnapshot(live);
        if (grid.instructionInput || live.rx.viewSource?.voided_at || !opening.matches(snapshot, sources)) {
          return warn("薬・服用時点・期間または指示が変わりました。「やめる」で戻り、表を開き直してください。");
        }
        const {plan, error} = rxPrepCellPlan(opening.model, item, cell, {
          kind: kind.value, label: label.value.trim(), note: memo, unresolvedPaper: grid.unresolvedPaperPrep?.(),
        });
        if (error) return warn(error);
        return finish(plan && {...plan, item});
      }
      if (reason) {
        if (!reason.value) return warn("包外の理由を選んでください。", reason);
        if (reason.value === "other" && !memo) return warn("その他の理由を補足に入力してください。", note);
        const problem = exclusionProblem(row);
        if (problem) return warn(problem, reason);
        if (item && item.pack_exclusion === reason.value && (item.pack_exclusion_note || "") === memo &&
            !item.one_pack && !rxPrepPacked(grid, row)) return finish();
        finish({type, row, reason: reason.value, note: memo});
        return;
      }
      if (!item && (group ? grid.collect().prep_groups : grid.prep.mixes).length >= 20) {
        return warn((group ? "調剤グループ" : "混合") + "は20件までです。");
      }
      if (group) {
        if (!rows.length) return warn("対象の薬を選んでください。");
        if (kind.value === "one_pack" && rows.some(drug => drug.line.pack_exclusion)) {
          return warn("包外の薬は一包化できません。対象から外すか、先に包外を解除してください。");
        }
        const values = {kind: kind.value, label: label.value.trim(), note: memo,
          timings: timings.filter(input => input.checked).map(input => input.value).sort()};
        if (item && item.kind === values.kind && (item.label || "") === values.label && (item.note || "") === memo &&
            rxEqual([...(item.timings || [])].sort(), values.timings) && item.keys.length === rows.length &&
            rows.every(drug => item.keys.includes(drug.dataset.key))) return finish();
        finish({type, item, rows, values});
      } else {
        const problem = mixProblem(rows, item);
        if (problem) return warn(problem);
        const values = {ratio_text: ratio.value.trim(), note: memo};
        if (item && (item.ratio_text || "") === values.ratio_text && (item.note || "") === memo &&
            rxEqual(item.members, rows.map(grid.mixComponent))) return finish();
        finish({type, item, rows, values});
      }
    };
    if (!grid.undoBar.hidden) panel.append(el("p", "調剤を変更すると、外した薬を元に戻せなくなります。", "hc-caution"));
    panel.append(controls, error, el("div", null, "rx-prep-fields",
      action("入力に反映", apply, "button"), action("やめる", () => finish()),
      item && !cell ? action(group ? "まとめを外す" : mix ? "混合を解除" : "包外を解除",
        remove) : null));
    panel.hidden = false;
    const member = members.find(entry => entry.input.checked)?.input;
    const fields = {ratio_text: ratio, label, note, positions: member, rp_no: member,
      timings: timings[0], pack_exclusion: reason, pack_exclusion_note: note};
    const fieldFor = name => Object.hasOwn(fields, name) && fields[name];
    const target = fieldFor(part);
    grid.prepStarted();
    if (cell) {
      const model = rxDoseProjection(grid.displayRx());
      opening = {model, matches: rxPrepSnapshot(model).matches};
    }
    const list = grid.legend.querySelector(".rx-prep-list");
    grid.prepInput = target || kind || reason || members[0]?.input || ratio;
    grid.prepInput.prepField = fieldFor;
    grid.prepInput.prepItem = item;
    arrange?.();
    if (list) list.open = false;
    grid.prepInput.rxItem = item;
    const name = mixLabel || (group && item ? RX_PREP_KINDS[item.kind] + item.group_no : title);
    grid.prepInput.rxName = () => name;
    grid.prepInput.rxTargets = reason ? () => [row] : selectedRows;
    grid.prepInput.rxLabel = group ? "調剤グループ" : mix ? "混合" : "包外";
    const description = source?.getAttribute("aria-describedby");
    if (description) grid.prepInput.setAttribute("aria-describedby", description);
    if (part || list && item) member?.scrollIntoView?.({block: "center", inline: "nearest", container: "nearest"});
    const openedSelection = grid.readSelection();
    grid.prepInput.focus();
  }
  grid.openPrep = open;
  (() => {
    const ixChip = (text, tone = "muted") => el("span", text, `chip chip-${tone}`);
    const actorInfo = () => grid.actorInfo?.() || {actor: null, isPharmacist: false};
    const rxIsPharmacist = () => Boolean(actorInfo().isPharmacist);
    const rxIxNeedsConfirm = item => {
      if (!item) return false;
      if (item._needsReconfirm || flaggedTargets.has(item) || unsupported(item)) return true;
      if (item.status !== "confirmed") return ["unknown", "conflict"].includes(item.status);
      const check = rxInstructionConfirmation(item);
      return !!check && check.status !== "confirmed";
    };
    const box = el("section", null, "rx-instructions-box", {"aria-label": "複雑な調製・投与指示"});
  const bar = el("div", null, "rx-instructions-bar");
  const list = el("div", null, "rx-instructions-list", {"aria-live": "polite"});
  const triggerHint = el("p", "", "rx-instructions-hint hc-quiet");
  const editor = el("fieldset", null, "rx-instruction-editor");
  editor.dataset.noDraft = "true";
  editor.hidden = true;
  const fieldIssues = formProblems(editor);
  const error = el("p", "", "hc-caution", {role: "alert"});
  const comparisonBox = el("div", null, "rx-instruction-comparison", {"aria-live": "polite"});
  comparisonBox.hidden = true;

  const addButton = el("button", "＋ 調製・投与指示", "text-button rx-ix-add", {type: "button", "aria-expanded": "false"});
  bar.append(addButton, triggerHint);
  box.append(bar, list, editor);

  grid.instructions = [];
  grid.prnMinutes = false;
  // One schedule is cached for the lifetime of the open instruction, even while another pattern is visible.
  let updatePrnInterval = null;
  const bindPrnMinutes = update => {
    updatePrnInterval = update;
    update(grid.prnMinutes);
  };
  const minuteReadOnly = item => !grid.prnMinutes && rxIsMinutePrn(item);
  const hasMinutes = () => rxHasPrnMinutes(grid.instructions) || rxHasPrnMinutes(grid.viewSource?.()?.instructions);
  grid.prnMinutesBlocked = () => !grid.prnMinutes && hasMinutes();
  const intervalWarning = "最短間隔の値と単位、1日の上限回数を原本と照合してください。";
  grid.setPrnMinutes = enabled => {
    if (grid.prnMinutes === enabled) return;
    grid.prnMinutes = enabled;
    updatePrnInterval?.(enabled);
    if (enabled && error.textContent === RX_PRN_READ_ONLY) error.textContent = "";
    const affected = hasMinutes();
    if (affected) grid.drawInstructions();
    // A blocked previous copy has not put any instructions into the grid.
    grid.prnMinutesChanged?.(affected);
  };
  grid.instructionPanel = box;
  grid.instructionComparisonBox = comparisonBox;
  grid.instructionInput = null;
  let loadedInstructions = {mode: "create", present: false};
  const itemButtons = new Map();
  grid.instructionTarget = number => itemButtons.get(number);
  const flaggedTargets = new Map();

  const namedRows = named;

  const requiredSections = () => {
    const needed = new Set();
    for (const item of grid.instructions) needed.add(item.kind);
    for (const rp of grid.rps()) {
      const v = rp.values();
      if (v.line_kind === "injection" || Object.hasOwn(RX_ROUTES, v.route)) needed.add("injection");
      if (v.route === "continuous_sc" || v.route === "continuous_iv") needed.add("continuous_infusion");
      if ((v.interval_days && v.interval_days > 1) || v.direction?.supplements?.some(s => s.kind === "1" || s.kind === "3")) {
        needed.add("schedule");
      }
    }
    return [...needed];
  };

  // Like an RP, a preparation keeps its identity when the preceding one is
  // removed. Never resolve a detached selection by its old (now reused) number.
  const prepPool = scope => scope === "group" ? grid.prep.groups : grid.prep.mixes;
  const prepNumber = (scope, prep) => scope === "group" ? prep.group_no : prep.mix_no;
  const prepAt = (scope, number) => {
    const matches = prepPool(scope).filter(prep => prepNumber(scope, prep) === number);
    return matches.length === 1 ? matches[0] : null;
  };
  // Bulk recovery and defaults rebuild objects. Match only one-to-one,
  // using the original row keys. A mixture's ratio follows ingredient order.
  const prepMatches = (scope, replacements) => {
    const rows = scope === "group" ? namedRows() : [];
    const unique = entries => {
      const result = new Map();
      for (const entry of entries) {
        const state = scope === "group" ? groupState(entry, rows) :
          {ratio: entry.ratio_text || "", keys: entry.members.map(member => member.key)};
        if (state.keys.length < (scope === "group" ? 1 : 2)) continue;
        const key = JSON.stringify(state);
        result.set(key, result.has(key) ? null : entry);
      }
      return result;
    };
    const incoming = unique(replacements), matches = new Map();
    for (const [key, previous] of unique(prepPool(scope))) {
      if (previous && incoming.get(key)) matches.set(previous, incoming.get(key));
    }
    return matches;
  };
  grid.losesPrepTargets = replacements => {
    const matches = prepMatches("group", replacements);
    return grid.instructions.some(item => item._scope === "group" && item._preps.some(prep => !matches.has(prep)));
  };
  grid.relinkPrep = (scope, replacements) => {
    const matches = prepMatches(scope, replacements);
    for (const item of grid.instructions) {
      if (item._scope === scope) item._preps = item._preps.map(prep => matches.get(prep) || prep);
    }
  };
  const attached = (scope, prep) => prep && prepAt(scope, prepNumber(scope, prep)) === prep;
  const prepNumbers = ({_scope: scope, _preps}) => {
    if (scope !== "group" && scope !== "mix") return [];
    return _preps.every(prep => attached(scope, prep)) ? _preps.map(prep => prepNumber(scope, prep)) : [];
  };
  const resolveTargets = (item, rows = namedRows()) => {
    const rps = grid.rps().filter(rp => grid.rowsOf(rp).some(r => r.inputs.drug_name.value.trim()));
    if (item._scope === "prescription") return [{scope: "prescription"}];
    if (item._scope === "line") {
      const nums = (item._keys || []).map(k => rows.findIndex(r => r.dataset.key === k) + 1).filter(n => n > 0);
      return nums.map(number => ({scope: "line", number}));
    }
    if (item._scope === "rp") {
      const nums = (item._rps || []).map(rp => rps.indexOf(rp) + 1).filter(n => n > 0);
      return nums.map(number => ({scope: "rp", number}));
    }
    if (item._scope === "group" || item._scope === "mix") {
      // grid.collect omits empty groups and invalid mixtures and closes the gaps.
      const numbers = item._scope === "mix" ? grid.mixPlan().numbers : new Map(grid.prep.groups
        .filter(g => rows.some(r => g.keys.includes(r.dataset.key))).map((g, i) => [g.group_no, i + 1]));
      const selected = prepNumbers(item);
      if (!selected.every(n => numbers.has(n))) return [];
      return selected.map(n => ({scope: item._scope, number: numbers.get(n)}));
    }
    return item.targets || [{scope: "prescription"}];
  };

  // Withdrawing an instruction still affects each surviving preparation, even
  // when the full target is no longer valid for display or submission.
  const itemRows = (item, rows) => {
    if (item._scope === "prescription") return rows;
    if (item._scope === "rp") return rows.filter(row => item._rps.includes(grid.rpOf(row)));
    if (item._scope === "line") return rows.filter(row => item._keys.includes(row.dataset.key));
    if (item._scope !== "group" && item._scope !== "mix") return [];
    const live = item._preps.filter(prep => attached(item._scope, prep));
    return rows.filter(row => live.some(prep => item._scope === "group" ?
      prep.keys.includes(row.dataset.key) : row.line.mix_no === prep.mix_no));
  };
  grid.instructionRows = itemRows;
  // Wire positions count named rows. Keep each quantity on the same product
  // through reorder, and refuse a disappearing or substituted target.
  const targetRows = (item, rows) => {
    if ((item._scope === "group" || item._scope === "mix") && !prepNumbers(item).length) return [];
    return itemRows(item, rows);
  };
  const identity = row => {
    const {drug_name, drug_code, code_system, dosage} = rxDrugValues(row);
    const rp = grid.rpOf(row);
    const {route, line_kind, administration, timings, per_day, interval_days,
      usage, direction, days, times, started_on, ended_on} = rp.values();
    // Match pharmacy_instructions._line_identity. The server derives dose from dosage and direction.
    return {
      drug: {key: row.dataset.key, drug_name, drug_code, code_system, dosage, route, line_kind, administration, timings, per_day, interval_days},
      course: {usage, direction, days, times, started_on, ended_on,
        ...(!grid.record?.prescription_id && {periodOrigin: rp.periodOrigin})},
    };
  };
  // The displayed group number can be reused, and two groups can trade drugs
  // without changing the union of all selected rows. Compare each group separately.
  const groupState = (group, rows) => ({
    kind: group.kind, timings: [...(group.timings || [])].sort(),
    keys: rows.filter(row => group.keys.includes(row.dataset.key)).map(row => row.dataset.key).sort(),
  });
  const binding = (item, rows) => {
    const selected = targetRows(item, rows).map(identity).sort((a, b) => a.drug.key.localeCompare(b.drug.key));
    return {
      drugs: selected.map(row => row.drug),
      courses: selected.map(row => row.course),
      groups: item._scope === "group" ? item._preps.filter(Boolean).map(g => groupState(g, rows)) : [],
      mixes: item._scope === "mix" ? prepNumbers(item).map(n => rows.filter(r => r.line.mix_no === n).map(r => r.dataset.key)) : [],
    };
  };
  const remember = (item, rows) => {
    item._binding = binding(item, rows);
    item._order = rows.map(r => r.dataset.key);
  };
  // Match linked injections by the actual row keys in this form. Moving a row or
  // correcting the origin alone does not change the instructions a pharmacist saw.
  const pcaContexts = new WeakMap();
  let savedPca = [];
  const pcaWarning = "PCAまたは同じ薬の注射指示が変わりました。";
  const pcaReuse = "同じ薬剤師が同じ根拠の版・確認日で確認し直すには、「未確認」で一度保存してください。";
  const pcaEvidence = check => check?.confirmed_by && [check.confirmed_by, check.evidence_version, check.evidence_date];
  const pcaContext = (pca, replacing = pca) => {
    const keys = new Set(pca._binding.drugs.map(drug => drug.key));
    const related = item => item !== replacing && ["injection", "injection_mix", "continuous_infusion"].includes(item.kind) &&
      item._binding.drugs.some(drug => keys.has(drug.key)) &&
      !(pca.ends_on && item.starts_on && pca.ends_on < item.starts_on) &&
      !(item.ends_on && pca.starts_on && item.ends_on < pca.starts_on) &&
      (!pca.timings?.length || !item.timings?.length || item.timings.some(t => pca.timings.includes(t)));
    // A line or RP can select just one ingredient. Preserve the order of the whole
    // mixture so its ratio cannot move to a different drug when the table changes.
    const rows = namedRows();
    const mixes = grid.prep.mixes.map(mix => ({
      ratio: mix.ratio_text || "",
      members: rows.filter(row => row.line.mix_no === mix.mix_no).map(identity),
    })).filter(mix => mix.members.length).sort((a, b) => a.members[0].drug.key.localeCompare(b.members[0].drug.key));
    const instruction = item => {
      const {kind, status, starts_on = "", ends_on = "", timings = [], _scope, _binding} = item;
      const value = {...item.value};
      delete value.confirmation;
      const bind = c => c.line_no ? {...c, line_no: item._order[c.line_no - 1]} : c;
      if (value.components) value.components = value.components.map(bind);
      if (value.diluent) value.diluent = bind(value.diluent);
      const mixtures = mixes.filter(mix => mix.members.some(row => _binding.drugs.some(drug => drug.key === row.drug.key)));
      return {kind, status, starts_on, ends_on, timings, scope: _scope, target: _binding, mixtures, value};
    };
    return {pca: instruction(pca), related: grid.instructions.filter(related).map(instruction)};
  };
  const sameContext = (previous, current) => {
    if (!rxEqual(previous.pca, current.pca) || previous.related.length !== current.related.length) return false;
    const remaining = [...current.related];
    for (const item of previous.related) {
      const i = remaining.findIndex(other => rxEqual(item, other));
      if (i < 0) return false;
      remaining.splice(i, 1);
    }
    return true;
  };
  const rememberPca = (item, saved = false) => {
    pcaContexts.delete(item);
    if (item.kind !== "narcotic_pca") return;
    const proof = pcaEvidence(item.value?.confirmation);
    const context = pcaContext(item);
    if (item.value) pcaContexts.set(item, context);
    if (saved) savedPca.push({proof, context});
  };
  const pcaMessage = item => {
    const proof = pcaEvidence(item.value?.confirmation);
    return pcaWarning + "今回の機器、適用日時、流量、濃度、追加投与と交付条件を原本で確認し直してください。" +
      (proof && savedPca.some(old => rxEqual(old.proof, proof)) ? pcaReuse : "薬剤師の確認状態を選び直してください。");
  };
  const hasUnnamedTarget = item => (item._scope === "prescription" || item._scope === "rp") &&
    targetRows(item, grid.rows()).some(row => grid.needsName(row));
  // Only a named material of a topical instruction can be checked on correction.
  // Index the component by its original row key, even after other rows have moved.
  const topicalParts = item => loadedInstructions.mode === "edit" && item.kind === "topical_mix" &&
    item.status === "confirmed" ? item.value?.components : null;
  const topicalMaterial = (item, key) => topicalParts(item)?.some(part =>
    item._order[part.line_no - 1] === key && (part.quantity || part.tube_size || part.ratio));
  const amountOnly = (before, after) => (before.amount !== after.amount || before.unit !== after.unit) &&
    rxEqual({...before, amount: after.amount, unit: after.unit}, after);
  grid.reviewableMixAmount = (mix, before, after) => amountOnly(before.dosage, after.dosage) &&
    grid.instructions.some(item => topicalMaterial(item, before.key) &&
      (item._scope !== "mix" || item._preps.includes(mix)));
  const changedTarget = (item, rows) => {
    if (!item._binding?.drugs.length || item._missingTarget ||
        (item._scope === "mix" || item._scope === "group") && resolveTargets(item, rows).length !== item._preps.length) return "target";
    const {courses: previous, ...original} = item._binding;
    const {courses, ...current} = binding(item, rows);
    if (hasUnnamedTarget(item)) return "target";
    if (!rxEqual(original, current)) {
      const parts = topicalParts(item);
      if (!parts?.length || !rxEqual(previous, courses)) return "target";
      let recheck = false;
      const drugs = current.drugs.map((drug, i) => {
        const was = original.drugs[i];
        if (!was || !amountOnly(was.dosage, drug.dosage)) return drug;
        if (topicalMaterial(item, drug.key)) recheck = true;
        // An RP may also contain medicines outside the explicitly listed mixture.
        // Only the amount and unit may differ. Keep the identity and course bound.
        else if (item._scope !== "rp" ||
            parts.some(part => !item._order[part.line_no - 1] || item._order[part.line_no - 1] === drug.key)) return drug;
        return {...drug, dosage: was.dosage};
      });
      if (!rxEqual(original, {...current, drugs})) return "target";
      return recheck ? "amount" : "";
    }
    if (!rxEqual(previous, courses)) return "course";
    const checked = pcaContexts.get(item);
    return checked && !sameContext(checked, pcaContext(item)) ? "pca" : "";
  };
  // A group edit can detach the grounds for a pharmacist check. An undo can
  // restore the group, but must never recreate a check that was lost here.
  grid.checkPrepBindings = () => {
    const rows = namedRows();
    for (const item of grid.instructions) {
      const check = item.value?.confirmation;
      if (item.kind === "processing" && item._scope === "group" &&
          (check?.confirmed_by || check?.status === "confirmed") && changedTarget(item, rows)) {
        item.value.confirmation = {status: "unconfirmed"};
      }
    }
  };
  grid.openPrepBatch = row => rxPrepBatch(grid, row.op, (plan, summary) => {
    const {after, before, proposal} = plan;
    const groups = after.groups.map(entry => entry.group?.source || entry);
    const marks = new Map();
    const rows = new Map(grid.rows().map(row => [row.dataset.key, row]));
    after.marks.forEach((mark, index) => {
      if (mark === before.marks[index]) return;
      const {one_pack, pack_exclusion, pack_exclusion_note} = mark;
      marks.set(rows.get(mark.key), {one_pack, pack_exclusion, pack_exclusion_note});
    });
    let instruction;
    if (proposal.type === "instruction") {
      const {scope, keys, groups: refs, ...fields} = after.instructions.at(-1);
      instruction = {...fields, _scope: scope, _keys: scope === "line" ? keys : [], _rps: [],
        _preps: refs.map(ref => ref.source), _needsReconfirm: false};
      remember(instruction, namedRows());
    }
    const history = rxPrepUndo(grid, row.op, summary, Object.hasOwn(RX_IX_PROC_METHODS, proposal.method));
    rxApplyPrep(grid, {type: "batch", groups, marks, instruction, packaging: proposal.type === "group"});
    history();
    grid.history.bar.querySelector("button").focus();
  });
  const currentValue = (item, rows) => {
    if (!item.value) return;
    const out = JSON.parse(JSON.stringify(item.value));
    const move = c => {
      if (c && Object.hasOwn(c, "line_no")) c.line_no = rows.findIndex(r => r.dataset.key === item._order[c.line_no - 1]) + 1;
    };
    if (Array.isArray(out.components)) out.components.forEach(move);
    move(out.diluent);
    return out;
  };
  // Both edits and copies must send [] when the last saved instruction is
  // removed. The preview response omits that empty list.
  grid.hasSavedInstructions = () => loadedInstructions.present && ["edit", "copy"].includes(loadedInstructions.mode);
  grid.instructionState = (source = grid.viewSource?.()) => {
    if (source?.unreadable_targets) return "unreadable";
    if (grid.instructions.length) return "present";
    if (grid.hasSavedInstructions()) return "cleared";
    const state = source?.instruction_state ??
      (source?.prescription_id && !Array.isArray(source.instructions) ? "unavailable" : "empty");
    if (loadedInstructions.mode === "copy" && state === "cleared") return "empty";
    return state === "present" ? "unavailable" : state;
  };
  // Match pharmacy_copy._comparison_key without joining separate numbers in a name or usage.
  const copyText = text => text.normalize("NFKC").replace(/\s+/g, " ").split(/(?<=\d)([ ・()]+)(?=\d)/)
    .map((part, i) => i % 2 ? part.replace(/ /g, "") : directoryKey(part).replace(/[・()]/g, "").replace(/[‐‑‒–—―−-]/g, "ー"));
  const repeatedCourses = rows => {
    const courses = new Map(), repeated = new Set();
    for (const row of rows) {
      const {drug: {key, drug_name, dosage, ...drug}, course} = identity(row);
      const {form, form_name, code, supplements} = course.direction;
      const notes = supplements.map(note => ({...note, text: note.text.replace(/[０-９]/g, n => n.normalize("NFKC"))}));
      const dose = rxReviewedDosage(dosage);
      // pharmacy_copy._dose_fields compares the standard unit only as part of a conversion.
      if (!dose.conversion) dose.standard_unit = "";
      const signature = JSON.stringify([drug, copyText(drug_name), dose, copyText(course.usage),
        form, form_name, code, notes, course.days, course.times, row.line.pack_exclusion || "", row.line.pack_exclusion_note || ""]);
      if (courses.has(signature)) {
        repeated.add(courses.get(signature));
        repeated.add(key);
      } else courses.set(signature, key);
    }
    return repeated;
  };
  // A sibling can become identical after the operator has already reapplied the
  // instruction. Keep the source intact and project the same origin for display and submission.
  const instructionOrigins = rows => {
    let repeated;
    return item => {
      if (loadedInstructions.mode === "copy" && rxIsInfusion(item) && !item._needsReconfirm &&
          item.status !== "confirmed" && item.origin?.kind === "prescription") {
        repeated ??= repeatedCourses(rows);
        if (item._binding.drugs.some(drug => repeated.has(drug.key))) return {kind: "corrected"};
      }
      return item.origin;
    };
  };
  // Display positions include unfinished rows. Resolve the live keys first, independently
  // of collect() which intentionally drops unnamed rows and renumbers groups for the wire.
  grid.displayRx = ({groupKeys = null} = {}) => {
    const rows = grid.rows(), named = namedRows(), rps = grid.rps();
    const positions = new Map(rows.map((row, i) => [row.dataset.key, i + 1]));
    const lines = rows.map(row => {
      const rp = grid.rpOf(row), shared = rp.values(), drug = rxDrugValues(row);
      return {...drug, ...shared, rp_no: rp.number, direction_master: rp.directions.selected(),
        spare: !drug.drug_name && !grid.needsName(row),
        unreadable_direction: !shared.direction?.code && row.line.unreadable_direction};
    });
    // Keep the source intact for undo. The picker also needs to diagnose
    // unfinished rows, while a batch must match the named members sent by collect().
    const prep_groups = grid.prep.groups.map(group => {
      const keys = groupKeys ? group.keys.filter(key => groupKeys.has(key)) : group.keys;
      return {...group, source: group, keys, positions: keys.map(key => positions.get(key)).filter(Boolean)};
    });
    const {changes, numbers: mixNumbers} = grid.mixPlan();
    const mixes = grid.prep.mixes.map(mix => ({...mix, source: mix, change: changes.get(mix.mix_no)?.reason}));
    const originFor = instructionOrigins(named);
    const instructions = grid.instructions.map(item => {
      const stale = changedTarget(item, named);
      const scope = item._scope;
      const numbers = scope === "line" ? item._keys.map(k => positions.get(k)) :
        scope === "rp" ? item._rps.map(rp => rps.indexOf(rp) + 1) : prepNumbers(item);
      const targets = scope === "prescription" ? [{scope}] : numbers.filter(Boolean).map(number => ({scope, number}));
      return {kind: item.kind, status: item.status, timings: item.timings?.slice(), starts_on: item.starts_on, ends_on: item.ends_on,
        origin: item.origin && {...originFor(item)}, _needsReconfirm: item._needsReconfirm, targets, stale,
        value: !stale || stale === "amount" ? currentValue(item, rows) : undefined};
    });
    const viewSource = grid.viewSource?.();
    return {lines, prep_groups, mixes, mixNumbers, instructions, rows, viewSource, displayCurrent: grid.displayScope(),
      unreadable_targets: viewSource?.unreadable_targets, instruction_state: grid.instructionState(viewSource),
      pending: grid.prepInput || grid.instructionInput};
  };
  const rowLabel = row => {
    const {drug_name, amount, unit} = row.inputs;
    return `${row.drugLabel}　${drug_name.value}　処方行の分量 ${amount.value || "未入力"}${unit.value || "（単位未入力）"}`;
  };

  const itemRowsInRp = (item, rp, rows = grid.rowsOf(rp)) => {
    if (item._scope === "rp") return (item._rps || []).includes(rp) ? rows : [];
    return itemRows(item, rows);
  };
  const itemMatchesRp = (item, rp) => itemRowsInRp(item, rp).length > 0;

  // A dose in a note belongs to the entire selection, even when this Rp
  // contains just one of its drugs. Never narrow a lost target to a survivor.
  grid.instructionsForRp = rp => {
    if (!grid.instructions.length) return [];
    const rows = namedRows(), keys = new Set(grid.rowsOf(rp).map(row => row.dataset.key));
    const result = [];
    for (const instruction of grid.instructions) {
      const bound = instruction._binding?.drugs;
      if (instruction._scope && !itemMatchesRp(instruction, rp) && !bound?.some(drug => keys.has(drug.key))) continue;
      const targets = targetRows(instruction, rows);
      const current = new Set(targets.map(row => row.dataset.key));
      const lost = instruction._missingTarget || bound && (bound.length !== current.size || bound.some(drug => !current.has(drug.key)));
      result.push({instruction, targets: lost ? [] : targets, groups: instruction._scope === "group" ? instruction._preps : []});
    }
    return result;
  };

  // A line change identifies one drug. An instruction change identifies a set
  // of drugs. Neither identifies a timing by order. Keep the bindings that
  // were compared: editing or replacing an instruction creates a new binding.
  grid.comparedSchedules = () => {
    const bindings = grid.instructions.filter(item => item.kind === "schedule").map(item => item._binding);
    const unique = matches => {
      const found = bindings.filter(({drugs}) => matches(drugs));
      return found.length === 1 ? found[0] : null;
    };
    return {
      forDrug: key => unique(drugs => drugs.some(drug => drug.key === key)),
      forTargets: keys => unique(drugs => drugs.length === keys.size && drugs.every(drug => keys.has(drug.key))),
    };
  };
  grid.instructionNeedsCheck = number => rxIxNeedsConfirm(grid.instructions[number - 1]);
  const scheduleBasis = item => {
    const basis = item.value?.start_basis;
    return basis === "unknown" ? "開始の根拠 不明" : RX_IX_START_BASES[basis];
  };
  const scheduleLabel = item => {
    const first = item.value?.start_basis === "first_dose" && item.timings?.length === 1 && RX_TIMINGS[item.timings[0]];
    if (!first) return rxInstructionLine(scheduleBasis(item) || rxMethodLabel(item), rxTimings(item.timings));
    // A single instruction can span several RPs. Check the entire binding before splitting the display.
    const drugs = item._binding.drugs;
    const changed = drugs.length && drugs.every(drug => grid.hasPriorRegimenChange?.(drug.key, item._binding));
    return changed ? first + "から変更" : "初回は" + first;
  };
  grid.instructionSummaryForRp = (rp, drugs = grid.rowsOf(rp)) => {
    const out = [];
    for (const item of grid.instructions) {
      const rows = itemRowsInRp(item, rp, drugs);
      if (!rows.length) continue;
      const needs = rxIxNeedsConfirm(item), stale = flaggedTargets.get(item)?.problem;
      const kind = (RX_IX_KINDS[item.kind] || "追加指示").split("（")[0];
      if (!needs && ["processing", "packing"].includes(item.kind)) continue;
      const origin = item._scope === "prescription" ? "処方全体・" : item._scope === "rp" ? "剤全体・" : "";
      let label = rxMethodLabel(item), rowLabel = "";
      if (stale) label = kind + "・" + stale;
      else if (needs && item.kind === "narcotic_pca") label = "麻薬PCA要確認";
      else if (item._needsReconfirm || unsupported(item)) {
        const knownMix = item.kind === "injection_mix" && item.status === "confirmed" &&
          Object.hasOwn(RX_INJECTION_MODES, item.value?.prep_mode);
        label = (knownMix ? label : kind) + "を再確認";
      } else if (item.status === "confirmed" && rxRateNeedsWeight(item.value?.rate || item.value?.basal_rate)) {
        label += "・体重未記載のため流量比較不可";
      } else if (!needs && item.status === "confirmed" && item.kind === "schedule") {
        label = rxInstructionLine(scheduleLabel(item), rxInstructionPeriod(item));
        if (rows.length < drugs.length) {
          // Keep the live rows until the labels have been deduplicated within each drug.
          rowLabel = label;
          label = kind + "（薬品行に表示）";
        }
      }
      out.push({label: origin + label, needs, scope: item._scope, kind: item.kind, stale: Boolean(stale), rows, rowLabel});
    }
    return out;
  };
  grid.instructionUnconfirmedForRp = (rp, required) => grid.instructions.filter((item, index) => {
    if (!itemMatchesRp(item, rp)) return false;
    if (!required) return rxIxNeedsConfirm(item);
    return required.has(itemButtons.get(index + 1)) ||
      grid.instructionInput?.instructionItem === item && required.has(grid.instructionInput);
  }).length;

  grid.clearInstructionEditor = () => {
    updatePrnInterval = null;
    if (grid.instructionInput) unmark?.(grid.instructionInput);
    fieldIssues.clear();
    editor.replaceChildren();
    editor.hidden = true;
    addButton.setAttribute("aria-expanded", "false");
    grid.instructionInput = null;
    grid.history.clearHint();
    grid.editorClosed?.();
  };
  grid.clearInstructions = () => {
    grid.clearInstructionEditor();
    grid.instructions = [];
    loadedInstructions = {mode: "create", present: false};
    savedPca = [];
    flaggedTargets.clear();
    itemButtons.clear();
  };

  // The copy check matches infusion orders by kind, targets and timings, without the previous dates.
  const infusionKey = (kind, targets = [], timings = []) => JSON.stringify([
    kind, targets.map(t => [t.scope, t.number]).sort(), [...timings].sort(),
  ]);
  // Like _detail_key on the server, none, unknown and other non-confirmed
  // states have no route or application time to distinguish a second order.
  const unresolvedKey = item => rxIsInfusion(item) && item.status !== "confirmed" && !item._needsReconfirm
    ? JSON.stringify([infusionKey(item.kind, resolveTargets(item), item.timings), item.starts_on || "", item.ends_on || ""]) : null;
  const duplicateNotice = (number, status) =>
    `追加指示${number}と対象・期間・服用時点が同じため、「${RX_IX_STATES[status]}」では指示が重複します。原本で確認し、今回登録しない場合は「この指示を外す」を選んでください。`;
  grid.loadInstructions = (items, {mode = "create", source = null, previous = null, reference = null} = {}) => {
    grid.invalidateDisplay();
    grid.clearInstructionEditor();
    const listItems = Array.isArray(items) ? items : [];
    loadedInstructions = {mode, present: listItems.length > 0};
    const copies = new Map();
    if (mode === "copy") for (const item of listItems) {
      if (!rxIsInfusion(item)) continue;
      const key = infusionKey(item.kind, item.targets, item.timings);
      copies.set(key, (copies.get(key) || 0) + 1);
    }
    // Paper crush groups refer to original row keys even before product selection.
    const rows = mode === "paperCrush" ? grid.rows() : namedRows();
    const rps = grid.rps().filter(rp => grid.rowsOf(rp).some(r => r.inputs.drug_name.value.trim()));
    // A local row number alone cannot prove the source when a course repeats.
    // Keep this decision even if the other row is removed during the edit.
    const ambiguous = copies.size ? repeatedCourses(rows) : new Set();
    grid.instructions = listItems.map(raw => {
      const cloned = JSON.parse(JSON.stringify(raw));
      const scope = cloned.targets?.[0]?.scope;
      const entry = {
        ...cloned,
        _scope: scope,
        _keys: scope === "line" ? cloned.targets.map(t => rows[t.number - 1]?.dataset.key).filter(Boolean) : [],
        _rps: scope === "rp" ? cloned.targets.map(t => rps[t.number - 1]).filter(Boolean) : [],
        _preps: scope === "group" || scope === "mix" ? cloned.targets.map(t => prepAt(scope, t.number)) : [],
        _needsReconfirm: false,
      };
      remember(entry, rows);
      entry._missingTarget = !cloned.targets?.length || resolveTargets(entry, rows).length !== cloned.targets.length ||
        cloned.targets.some(t => t.scope !== scope) || !["line", "rp", "prescription", "mix", "group"].includes(scope);
      if (mode === "copy") {
        const infusion = rxIsInfusion(entry);
        entry._needsReconfirm = entry.status === "confirmed" || infusion || entry.kind === "processing";
        // A dated instruction must never turn into an open-ended one when its old dates are removed.
        const limited = entry.starts_on || entry.ends_on || entry.value?.dates?.length || entry.value?.steps?.length;
        const packing = entry.kind === "packing" && entry.status === "confirmed";
        const referenceOnly = (previous && limited) || infusion;
        if (referenceOnly || packing) {
          const original = grid.viewSource();
          // A regular-only copy renumbers lines, so name the drugs from its projection.
          const summary = rxInstructionSummary(raw, reference || original), edition = rxInstructionEdition(original);
          if (packing) entry._priorPacking = {reference: summary, edition};
          // Decide against the original list, even if a sibling is removed later.
          if (infusion) entry._priorInfusion = {reference: summary, edition,
            corrected: (entry.status === "confirmed" ? !limited && !entry.value?.applied_at : Boolean(limited)) ||
              copies.get(infusionKey(raw.kind, raw.targets, raw.timings)) > 1 ||
              entry._binding.drugs.some(drug => ambiguous.has(drug.key))};
          if (referenceOnly) previous?.push(infusion ? rxInstructionLine("前回の指示（参考）", edition, summary) : summary);
        }
        if (referenceOnly) {
          entry._needsReconfirm = true;
          if (limited || entry.status === "confirmed" || entry.value) entry.status = "unknown";
          delete entry.starts_on;
          delete entry.ends_on;
          delete entry.value;
        }
        if (source?.id && source?.version) entry.origin = {kind: "prescription", id: source.id, version: source.version};
        else entry.origin = {kind: "manual"};
        if (entry.kind === "processing" && entry.value?.confirmation) entry.value.confirmation = {status: "unconfirmed"};
      }
      return entry;
    });
    savedPca = [];
    for (const item of grid.instructions) rememberPca(item, mode === "edit");
    grid.drawInstructions();
  };

  grid.collectInstructions = references => {
    const collected = [], rows = namedRows();
    const originFor = instructionOrigins(rows);
    for (const item of grid.instructions) {
      const targets = resolveTargets(item, rows);
      if (!targets.length) continue;
      const out = {
        kind: item.kind,
        status: item.status,
        origin: originFor(item) || {kind: "manual"},
        targets,
      };
      if (item.starts_on) out.starts_on = item.starts_on;
      if (item.ends_on) out.ends_on = item.ends_on;
      if (item.timings?.length) out.timings = [...item.timings];
      if (item.status === "confirmed" && item.value) {
        const change = (item.kind === "narcotic_pca" || item.value.confirmation?.confirmed_by) && changedTarget(item, rows);
        out.value = change && item.kind === "narcotic_pca" ? {confirmation: {status: "unconfirmed"}} : currentValue(item, rows);
        // Validation stops submission. A draft/preview must not show the previous
        // pharmacist as having checked a replacement drug in the meantime.
        if (out.value.confirmation?.confirmed_by && change) {
          out.value.confirmation = {status: "unconfirmed"};
        }
      }
      references?.push(item);
      collected.push(out);
    }
    return collected;
  };

  const instructionLabel = item => {
    if (item.kind === "schedule" && item.status === "confirmed" && !item._needsReconfirm) {
      return rxInstructionLine(rxInstructionSummary(item), scheduleBasis(item), rxInstructionPeriod(item));
    }
    if (!["packing", "processing"].includes(item.kind)) return rxInstructionSummary(item);
    const route = item.kind === "processing" && item.status === "confirmed" && item.value?.route;
    return rxInstructionLine(rxScopeText(item), rxMethodLabel(item), route && (RX_IX_PROC_ROUTES[route] || route),
      item._needsReconfirm && "前回Do再確認要");
  };

  grid.drawInstructions = (model = rxDoseProjection(grid.displayRx()), plan) => {
    for (const btn of itemButtons.values()) unmark?.(btn);
    itemButtons.clear();
    flaggedTargets.clear();
    const sections = requiredSections();
    const openNeeded = grid.instructions.length > 0 || sections.length > 0 || !editor.hidden;
    box.dataset.complexOpen = openNeeded ? "true" : "false";
    const hints = sections.filter(k => !grid.instructions.some(i => i.kind === k)).map(k => (RX_IX_KINDS[k] || k).split("（")[0]);
    triggerHint.textContent = hints.length ? `確認候補: ${hints.join("・")}` : "";
    triggerHint.hidden = !hints.length;
    const nodes = [];
    grid.instructions.forEach((item, index) => {
      const {stale, positions} = model.instructions[index];
      const problem = stale === "amount" ? "保存前に配合量を確認" : stale === "pca" ? "関連する注射指示を再確認" :
        stale === "course" ? "用法・期間を再確認" : stale ? "対象を再確認" : "";
      if (problem) flaggedTargets.set(item, {problem, change: model.instructions[index].item.stale});
      const needs = stale === "amount" || rxIxNeedsConfirm(item);
      const target = item._scope === "prescription" ? "処方全体" : item._scope === "rp" ?
        item._rps.map(rp => "剤" + rp.number).join("・") : [...positions].map(n => n + "行目").join("・");
      const label = stale ? rxInstructionLine((RX_IX_KINDS[item.kind] || "追加指示").split("（")[0], problem) :
        rxInstructionLine(instructionLabel(item), positions.size + "薬", target);
      const btn = el("button", `追加指示${index + 1}　${label}`, "chip rx-ix-chip" + (needs ? " chip-warn" : " chip-info"), {
        type: "button",
        onclick: () => open(item.kind, null, item),
      });
      if (minuteReadOnly(item)) btn.setAttribute("aria-disabled", "true");
      btn.instructionItem = item;
      btn.rxItem = item;
      btn.rxTargets = () => changedTarget(item, namedRows()) === "target" ? [] :
        grid.rps().flatMap(rp => itemRowsInRp(item, rp)).filter(row => row.inputs.drug_name.value.trim());
      itemButtons.set(index + 1, btn);
      nodes.push(btn);
    });
    if (grid.prnMinutesBlocked()) nodes.push(el("p", RX_PRN_READ_ONLY, "hc-caution"));
    list.replaceChildren(...nodes);
    list.hidden = !nodes.length;
    grid.drawMethodCells?.(model, plan);
    if (!plan) for (const rp of grid.rps()) rp.refreshHead();
  };
  // Update the live list only when an edit changes which instructions need review.
  grid.refreshInstructionReview = () => {
    if (!grid.instructions.length) return;
    const rows = namedRows();
    if (grid.instructions.some(item => changedTarget(item, rows) !== (flaggedTargets.get(item)?.change || ""))) {
      grid.drawInstructions();
    }
  };
  grid.table.addEventListener("input", ({target}) => {
    if (!grid.instructions.length) return;
    // Only an unresolved paper row can have a blank binding. Fill its product once,
    // keeping the original dose, course, group members and pharmacist check intact.
    const row = target.closest?.(".rx-drug");
    if (row?.selectedProduct && target === row.inputs.drug_name) {
      const {drug_name, drug_code, code_system} = rxDrugValues(row);
      for (const item of grid.instructions) {
        const drug = item._binding.drugs.find(d => d.key === row.dataset.key && !d.drug_name);
        if (drug) Object.assign(drug, {drug_name, drug_code, code_system});
      }
    }
    grid.refreshInstructionReview();
  });

  grid.instructionReviewFields = () => {
    if (!grid.instructions.length) return [];
    const rows = namedRows(), rx = grid.collect();
    const originFor = instructionOrigins(rows);
    return grid.instructions.map((item, i) => {
      const change = changedTarget(item, rows);
      if (change === "course") return [`追加指示${i + 1}`, courseWarning];
      if (change === "target") return [`追加指示${i + 1}`, hasUnnamedTarget(item) ? unnamedWarning() : "薬や服用時点が変わりました。対象を再確認してください。"];
      if (change === "pca") return [`追加指示${i + 1}`, pcaMessage(item)];
      const current = {...item, origin: originFor(item), targets: resolveTargets(item, rows), value: currentValue(item, rows)};
      return [`追加指示${i + 1}`, rxInstructionSummary(current, rx)];
    });
  };

  const courseWarning = "用法、日数、回数または服用期間が変わりました。今回の原本で指示を再確認してください。";
  const unsupported = item => !Object.hasOwn(RX_IX_KINDS, item.kind) || !Object.hasOwn(RX_IX_STATES, item.status);
  const unreadableWarning = "指示の種類か状態を確認できません。元の指示を残したまま、原本を確認してください。";
  const unnamedWarning = (editing = false) => editing ?
    "対象に薬品名が未入力の行があります。「やめる」で戻り、薬品名を入力するか行を外してから確認してください。" :
    "対象に薬品名が未入力の行があります。薬品名を入力するか行を外してください。";
  function targetWarning(item, editing = false) {
    if (item._preps.some(prep => !attached(item._scope, prep))) {
      return "対象の組を特定できません。組を作り直しても指示は戻りません。原本を確認し、「この指示を外す」を選んで入力し直してください。";
    }
    if (hasUnnamedTarget(item)) return unnamedWarning(editing);
    if (item._scope === "mix") {
      const {checkRatios, numbers} = grid.mixPlan();
      const mix = item._preps.find(prep => checkRatios.has(prep));
      if (mix) return (editing ? "「やめる」で戻り、" : "") +
        `「${rxMixLabel(mix.mix_no, numbers)}」を開いて原本の比率を確認し、「入力に反映」を押してください。`;
    }
    return editing ?
      "対象の薬・分量・服用時点を原本と照合してください。変更を取り消す場合は「やめる」で戻り、対象を元に戻します。変更する場合は「この指示を外す」を選び、指示を入力し直してください。" :
      "対象の薬や分量が変わったか、服用時点を確認できません。原本に戻すか、指示を外して入力し直してください。";
  }
  grid.instructionProblems = (issue, serverFields = []) => {
    if (grid.prnMinutesBlocked()) issue(addButton, RX_PRN_READ_ONLY);
    if (grid.instructionInput) {
      issue(grid.instructionInput, "複雑な調製・投与指示を「指示を反映」するか、「やめる」を選んでください。");
    }
    const unresolved = new Map();
    grid.instructions.forEach((item, index) => {
      const change = changedTarget(item, namedRows());
      if (minuteReadOnly(item)) return;
      if (change === "target" || unsupported(item)) {
        issue(itemButtons.get(index + 1) || addButton, unsupported(item) ? unreadableWarning : targetWarning(item),
          `追加指示${index + 1}　`, () => open(item.kind, null, item));
      } else if (change === "pca") {
        issue(itemButtons.get(index + 1) || addButton, pcaMessage(item), `追加指示${index + 1}　`, () => open(item.kind, null, item, "reconfirm"));
      } else if (change === "course" || item._needsReconfirm) {
        const target = itemButtons.get(index + 1) || addButton;
        issue(target, change === "course" ? courseWarning : "前回Doから引き継いだ指示です。開いて今回の内容を確認し、「指示を反映」してください。",
          `追加指示${index + 1}　`, () => open(item.kind, null, item));
      } else {
        const key = unresolvedKey(item);
        if (!key) return;
        if (unresolved.has(key)) issue(itemButtons.get(index + 1) || addButton, duplicateNotice(unresolved.get(key), item.status),
          `追加指示${index + 1}　`, () => open(item.kind, null, item));
        else unresolved.set(key, index + 1);
      }
    });
    for (const field of serverFields) {
      const [top, index, part] = field.split(".");
      if (top !== "instructions") continue;
      const num = Number(index);
      const item = num >= 1 ? grid.instructions[num - 1] : null;
      const target = itemButtons.get(num) || addButton;
      const hints = {
        min_interval_hours: intervalWarning,
        min_interval_minutes: intervalWarning,
        rate: "流量の数値・単位と総量・時間の整合を確認してください。",
        basal_rate: "基礎流量の数値と単位、時間の単位を原本と照合してください。",
        concentration: item?.kind === "continuous_infusion" ? "濃度と総薬量・総液量の整合を確認してください。" :
          "濃度の数値と単位を原本と照合してください。",
        confirmed_by: "確認する薬剤師が操作し、根拠資料の版と確認日を入力してください。",
        reconfirm: item?.kind === "narcotic_pca" ? pcaWarning + pcaReuse :
          "対象の薬が変わっています。「未確認」で一度保存してから、今回の薬剤師確認を入力してください。",
        delivery_form: "麻薬PCAの交付形態と安全確認チェックを確認してください。",
        targets: item?.value?.mix_scope === "same_rp" ? "「同じ剤の混合」は同じ剤の薬を選んでください。" :
          "対象範囲と、選んだ薬や剤が指示に合っているか確認してください。",
        conflict: "同じ薬の指示が重なっています。対象の薬、適用期間、服用時点を確認してください。",
        duplicate: "対象と適用期間、服用時点が同じ指示の重複を確認してください。",
        diluent: "調製方法と希釈液の加え方を照合し、希釈液の量と対象の薬を確認してください。",
        components: "各薬の配合量・単位・役割を原本と照合してください。",
        mix_recheck: "外用混合の確認内容が変わりました。原本の処方量と配合量をもう一度確認してください。",
        total_volume: "採取量・希釈液量と仕上がり液量を確認してください。",
        finish_quantity: "各薬の量と仕上がり量を確認してください。",
        containers: "仕上がり量と容器数・1容器分の量を確認してください。",
        packets: "調製後の量と分包数・1包の量を確認してください。",
        steps: "各段階の量と適用期間を確認してください。",
        dates: "指定日と適用期間・実服用日数を確認してください。",
      };
      issue(target, hints[part] || "追加指示の内容を確認してください。",
        `追加指示${num || ""}　`, item ? () => open(item.kind, null, item, part) : null);
    }
  };

  grid.instructionComparisonList = comparison => {
    const rows = comparison.items.map(entry => {
      const {kind, status, axes, where, interval} = rxPriorInstructionLabel(entry);
      const tone = entry.status === "same" ? "muted" : "warn";
      return el("li", null, "rx-ix-diff-item", ixChip(status, tone),
        el("span", kind + axes), where && el("span", where, "hc-quiet"), interval && el("span", interval));
    });
    return el("ul", null, "rx-ix-diff-list", ...rows);
  };
  grid.renderInstructionComparison = comparison => {
    comparisonBox.hidden = !comparison?.items?.length;
    if (comparisonBox.hidden) comparisonBox.replaceChildren();
    else comparisonBox.replaceChildren(el("h3", "追加指示の比較"), grid.instructionComparisonList(comparison));
  };

  // The picker belongs to one open instruction. Keep the actual controls per
  // scope: an empty selection is intentional, and ordinals are not identities.
  function instructionTargets(scopeSelect, rows, initial, existing, update) {
    // A removed row's key stays on the source group for undo. Project just the
    // live keys, retaining display positions and the source identity for saving.
    const opening = grid.readSelection(), groupKeys = new Set(grid.rows().map(row => row.dataset.key));
    const display = grid.displayRx({groupKeys});
    // The picker owns its selection. Recheck the prescription against both the
    // original targets and the ones now picked, independently of table selection.
    const displayCurrent = () => opening.samePrescription([...initial, ...selection().picked]);
    const model = rxDoseProjection({...display, displayCurrent}), {index} = model;
    const drugs = rows.map(source => index.byKey.get(source.dataset.key));
    // Component numbers follow the named rows, excluding blank table slots.
    const numbers = new Map(drugs.map((drug, i) => [drug, i + 1]));
    const choices = new Map(), mixNumbers = grid.mixPlan().numbers;
    const rps = new Map(drugs.map(drug => [drug, grid.rpOf(drug.source)]));
    const openingGroups = grid.prep.groups.map(group => groupState(group, rows));
    const unresolved = model.groups.filter(group => !index.byGroup.has(group));
    const labels = {line: "対象の薬", rp: "対象の剤", group: "対象の調剤グループ", mix: "対象の混合", prescription: "処方全体"};
    const units = {line: "薬", rp: "剤", group: "組", mix: "組"};
    const caption = drug => {
      const {line, original, rp} = drug;
      const prior = original?.rp && original.rp !== rp && `元の剤${original.rp}`;
      return [prior, line.usage, ...rxAdministration(line), rxTimings(line.timings)].filter(Boolean).join("　");
    };
    const describe = (drug, component) => el("span", null, "rx-ix-drug", el("span", rowLabel(drug.source)),
      component, el("span", caption(drug), "hc-quiet"));
    const searchable = new Map(drugs.map(drug => [drug, [drug.line.drug_name, drug.line.drug_code, "剤" + drug.rp,
      drug.original?.rp && "元剤" + drug.original.rp, caption(drug)].filter(Boolean).map(rxDrugKey)]));
    const option = (target, members, title, checked, disabled = false) => {
      const input = el("input", null, "", {type: "checkbox", name: "ix_target", checked, disabled: disabled || !members.length});
      const parts = members.map(drug => {
        const text = el("span", null, "", {hidden: true});
        return {number: numbers.get(drug), text, label: describe(drug, text)};
      });
      const node = el("label", null, "rx-ix-option", input, el("span", null, "rx-ix-content",
        title ? el("strong", title + (members.length ? "　" + members.length + "薬" : "")) : null, parts.map(part => part.label),
        input.disabled ? el("span", "対象の構成を確認してください。", "hc-caution") : null));
      const terms = [rxDrugKey(title), ...members.flatMap(drug => searchable.get(drug))];
      return {...target, input, node, terms, parts, original: Boolean(existing && checked)};
    };
    function candidates(scope) {
      // Take the table selection once for a new instruction opened from the toolbar.
      if (scope === "line") return drugs.map(drug => option({key: drug.key}, [drug], "",
        existing ? existing._keys.includes(drug.key) : initial.includes(drug.source)));
      if (scope === "rp") return [...new Set(rps.values())].map(rp =>
        option({rp}, drugs.filter(drug => rps.get(drug) === rp), "剤" + rp.number, !!existing?._rps.includes(rp)));
      if (scope === "prescription") return [];
      const group = scope === "group";
      return (group ? model.groups : model.mixes).map(prep => {
        const members = group ? index.byGroup.get(prep)?.rows || [] :
          drugs.filter(drug => drug.line.mix_no === prep.mix_no);
        const timings = group ? prep.timings : members[0]?.line.timings;
        const title = group ? ["グループ" + prep.group_no, RX_PREP_KINDS[prep.kind], prep.label] :
          [rxMixLabel(prep.mix_no, mixNumbers), members.length && rxShownForm(members[0].line), prep.ratio_text, prep.change];
        title.push(rxTimings(timings) || "時点の指定なし");
        return option({prep: prep.source}, members, title.filter(Boolean).join("　"), !!existing?._preps.includes(prep.source),
          !group && !index.byMix.has(prep));
      });
    }

    const legend = el("legend"), list = el("div", null, "rx-prep-members rx-ix-options");
    const search = el("input", null, "", {type: "search", name: "ix_filter", autocomplete: "off"});
    const counts = el("span", "", "rx-ix-counts", {role: "status", "aria-atomic": "true"});
    const notice = el("p", "", "hc-caution", {role: "status", tabIndex: -1});
    const peers = el("details", null, "rx-ix-peers"), summary = el("summary");
    const empty = el("p", "", "hc-quiet");
    const all = action("", () => bulk(true)), clear = action("表示分を外す", () => bulk(false));
    const only = action("選択済みだけ", () => filter(!selectedOnly));
    const reset = action("絞り込みを解除", () => {filter(false); search.focus();});
    const tools = el("div", null, "rx-prep-fields rx-ix-tools",
      rxLabeled("薬品名・規格・剤番号・用法・時点で絞り込む", search), only, reset);
    const bulkActions = el("div", null, "rx-prep-fields", all, clear);
    const box = el("fieldset", null, "rx-ix-targets", legend, tools, el("div", null, "rx-prep-fields", counts, bulkActions),
      notice, list, empty, peers);
    let checks = [], query = "", selectedOnly = false;
    const visible = c => !c.node.hidden && !c.input.disabled;
    const hidden = () => checks.some(c => c.node.hidden && (c.input.checked || c.original));
    const current = () => index.current() && (!existing || grid.instructions.includes(existing)) &&
      drugs.every(d => d.key === d.source.dataset.key && d.rp === rps.get(d).number && rps.get(d) === grid.rpOf(d.source) &&
        d.line.mix_no === (d.source.line.mix_no ?? null) && d.line.drug_name === d.source.inputs.drug_name.value.trim()) &&
      model.groups.every(g => g.group_no === g.source.group_no && attached("group", g.source)) &&
      rxEqual(openingGroups, grid.prep.groups.map(g => groupState(g, rows))) &&
      model.mixes.every(m => m.mix_no === m.source.mix_no && m.ratio_text === m.source.ratio_text && attached("mix", m.source));
    const selectedTargets = () => {
      const chosen = checks.filter(c => c.input.checked);
      if (existing?._scope === scopeSelect.value) {
        const order = c => {
          const i = c.key ? existing._keys.indexOf(c.key) : c.rp ? existing._rps.indexOf(c.rp) : existing._preps.indexOf(c.prep);
          return i < 0 ? Infinity : i;
        };
        chosen.sort((a, b) => order(a) - order(b));
      }
      return {_scope: scopeSelect.value, _keys: chosen.map(c => c.key).filter(Boolean), _rps: chosen.map(c => c.rp).filter(Boolean),
        _preps: chosen.map(c => c.prep).filter(Boolean)};
    };
    const selection = () => {
      const target = selectedTargets(), picked = targetRows(target, rows);
      const incomplete = unresolved.some(group => target._preps.includes(group.source) ||
        group.kind === "one_pack" && picked.some(r => group.keys.includes(r.dataset.key)));
      return {target, picked, incomplete};
    };
    const selectedRows = () => current() ? selection().picked : [];
    function refresh() {
      const scope = scopeSelect.value, unit = units[scope], whole = scope === "prescription";
      box.disabled = !current();
      if (box.disabled) {
        list.hidden = tools.hidden = bulkActions.hidden = empty.hidden = peers.hidden = true;
        counts.textContent = "処方が変わりました。「やめる」で戻り、対象を確認してください。";
        notice.hidden = true;
        return;
      }
      const key = rxDrugKey(query);
      for (const c of checks) c.node.hidden = selectedOnly && !c.input.checked || !c.terms.some(term => term.includes(key));
      const shown = checks.filter(c => !c.node.hidden), available = shown.filter(visible);
      const selected = checks.filter(c => c.input.checked);
      const outside = selected.filter(c => c.node.hidden).length;
      const {picked, incomplete} = selection();
      const members = new Set(picked.map(source => index.byKey.get(source.dataset.key)));
      const related = new Set();
      for (const drug of members) for (const group of drug.groups) {
        if (incomplete || group.kind !== "one_pack") continue;
        for (const other of index.byGroup.get(group).rows) if (!members.has(other)) related.add(other);
      }
      peers.hidden = !related.size;
      summary.textContent = `同じ包のほかの薬 ${related.size}薬（対象外）`;
      peers.replaceChildren(summary, ...[...related].map(drug => describe(drug)));
      counts.textContent = whole ? `処方全体の${members.size}薬に反映` :
        `表示 ${shown.length}/${checks.length}${unit}　選択 ${selected.length}${unit}（非表示 ${outside}${unit}）` +
          (scope === "line" ? "" : `　反映範囲 ${members.size}薬`);
      const concealed = hidden();
      if (!concealed) fieldIssues.unmark(reset);
      const message = concealed ? "非表示の対象があります。絞り込みを解除し、反映範囲を確認してください。" :
        incomplete ? "調剤グループの薬を特定できません。「やめる」で戻り、組の構成を確認してください。" : "";
      notice.hidden = !message;
      if (notice.textContent !== message) notice.textContent = message;
      const range = available.length === shown.length ? "表示中の" : "選択可能な";
      all.textContent = `${range}${available.length}${unit}を選ぶ`;
      all.disabled = !available.some(c => !c.input.checked);
      clear.disabled = !available.some(c => c.input.checked);
      only.setAttribute("aria-pressed", String(selectedOnly));
      reset.hidden = !query && !selectedOnly;
      tools.hidden = bulkActions.hidden = whole || checks.length < 2;
      list.hidden = whole;
      empty.hidden = whole || shown.length > 0;
      empty.textContent = !checks.length ? "薬品名を入力してから対象を選んでください。" :
        selectedOnly && !selected.length ? "選択した対象はありません。" : "条件に合う対象はありません。";
    }
    const flush = bindDebouncedSearch(search, () => query, value => {
      query = value;
      list.scrollTop = 0;
      refresh();
    }, {delay: 0});
    function filter(onlySelected) {
      flush.cancel();
      query = search.value = "";
      selectedOnly = onlySelected;
      list.scrollTop = 0;
      refresh();
    }
    function bulk(checked) {
      if (flush.composing() || !current()) return;
      flush();
      for (const c of checks) if (visible(c)) c.input.checked = checked;
      refresh();
      update();
    }
    function drawTargets() {
      const scope = scopeSelect.value;
      if (!choices.has(scope)) choices.set(scope, candidates(scope));
      checks = choices.get(scope);
      legend.textContent = labels[scope];
      list.replaceChildren(...checks.map(c => c.node));
      filter(false);
    }
    // Keep focus, resume and IME handling on the form. Only applying the selection edits the prescription.
    for (const control of [scopeSelect, box]) for (const type of ["input", "change"]) {
      control.addEventListener(type, event => {
        event.stopPropagation?.();
        if (type === "input") grid.instructionSelectionInput?.(event);
      });
    }
    search.addEventListener("keydown", event => {
      if (rxEditingKey(event) || flush.composing() || !["Enter", "Escape"].includes(event.key)) return;
      event.preventDefault();
      if (event.key === "Escape") filter(false);
      else flush();
    });
    scopeSelect.onchange = () => {drawTargets(); update();};
    box.addEventListener("change", ({target}) => {
      if (target.name !== "ix_target") return;
      const before = checks.findIndex(c => c.input === target);
      fieldIssues.unmark(target);
      refresh();
      if (checks[before]?.node.hidden) (checks.slice(before + 1).find(visible)?.input || checks.find(visible)?.input || only).focus();
      update();
    });
    drawTargets();
    function showComponents(componentText) {
      for (const {input, parts} of checks) for (const {number, text} of parts) {
        const label = input.checked && componentText?.(number) || "";
        if (text.textContent === label) continue;
        text.textContent = label;
        text.hidden = !label;
      }
    }
    const first = () => checks.find(visible)?.input || (tools.hidden ? scopeSelect : search);
    return {box, selectedTargets, selectedRows, current, flush, hidden, reset, first, selection, notice, showComponents};
  }

  function open(initialKind = "schedule", row = null, existing = null, part = null, component = null) {
    if (grid.instructionInput) {
      // Another material of the instruction being edited: go to its field, keeping what was entered.
      const material = component && grid.instructionInput.rxItem === existing && grid.instructionInput.rxMaterial(component);
      if (!material) grid.instructionInput.focus();
      return material || undefined;
    }
    if (minuteReadOnly(existing)) {
      itemButtons.get(grid.instructions.indexOf(existing) + 1)?.focus();
      return;
    }
    const operation = grid.prepOperation("instruction", row, existing);
    if (!operation.canOpen) {grid.prepInput?.focus(); return;}
    const rows = namedRows();
    const clearWarning = () => {
      fieldIssues.clear();
      error.textContent = "";
    };
    const warn = (text, input) => {
      if (!input || input.disabled || !editor.contains(input)) {
        error.textContent = text;
        return;
      }
      // Keep the reason beside the correction, even in a multi-screen compound prescription.
      fieldIssues.show([{input, text}], {focus: false});
      input.focus({preventScroll: true});
      input.scrollIntoView?.({block: "center", inline: "nearest"});
    };
    const kindSelect = rxSelect("ix_kind", RX_IX_KINDS, existing?.kind || initialKind);
    const statusSelect = rxSelect("ix_status", {"": "状態を選択", ...RX_IX_STATES}, existing?._needsReconfirm ? "" : existing?.status);
    const change = existing && changedTarget(existing, rows);
    const blocked = existing && (unsupported(existing) ? unreadableWarning : change === "target" ? targetWarning(existing, true) : "");
    if (component && (component.recheck || change === "amount") && existing && topicalMaterial(existing, component.source.dataset.key)) {
      // The review identifies the material even when only part of an RP is
      // mixed and there is no entry for the whole group in the dispensing view.
      if (blocked || change && change !== "amount" || !targetRows(existing, rows).includes(component.source)) return;
    } else if (component) {
      const model = rxDoseProjection(grid.displayRx());
      const entry = rxMixtureEntries(model).active.get(grid.instructions.indexOf(existing) + 1);
      if (blocked || !model.index.current() || !entry?.editable || !entry.rows.some(r => r.source === component.source)) return;
    }
    const scopeSelect = rxSelect("ix_scope", {
      prescription: "処方全体", rp: "剤を指定", line: "薬品行を一括指定",
      ...(grid.prep.groups.length ? {group: "調剤グループ"} : {}),
      ...(grid.prep.mixes.length ? {mix: "混合"} : {}),
    }, existing?._scope || "line");

    let fields = null;
    const details = new Map();
    const updateInfusions = () => {
      // A temporarily hidden infusion editor may still hold settings for the old targets.
      for (const [kind, detail] of details) if (rxIsInfusion({kind})) detail.update();
    };
    const updateTargets = () => {
      grid.instructionTargetsChanged?.();
      if (!rxIsInfusion({kind: kindSelect.value})) fields?.update();
      updateInfusions();
      showComponents();
    };
    grid.prepStarted();
    const picker = instructionTargets(scopeSelect, rows, operation.candidates, existing, updateTargets);
    const showComponents = () => picker.showComponents(fields?.componentText);
    const {selectedTargets, selectedRows} = picker;
    const selected = () => selectedRows().map(r => ({label: rowLabel(r), number: rows.indexOf(r) + 1, rp: grid.rpOf(r)}));

    const startsOn = el("input", null, "", {type: "date", name: "ix_starts_on", value: existing?.starts_on || ""});
    const endsOn = el("input", null, "", {type: "date", name: "ix_ends_on", value: existing?.ends_on || ""});
    const detailArea = el("div", null, "rx-ix-detail-fields");
    detailArea.addEventListener("input", showComponents);
    detailArea.addEventListener("change", showComponents);
    const timingBox = el("fieldset", null, "rx-prep-members", el("legend", "服用時点（指定がある場合）"));
    const timings = Object.entries(RX_TIMINGS).map(([key, label]) => {
      const input = el("input", null, "", {type: "checkbox", name: "ix_timing_" + key, checked: Boolean(existing?.timings?.includes(key))});
      timingBox.append(el("label", null, "", input, el("span", label)));
      return {key, input};
    });
    let collectValue = () => null;
    const selectedTimings = () => timings.filter(t => t.input.checked).map(t => t.key).sort();
    timingBox.addEventListener("change", updateInfusions);
    const matchesExisting = (value, next, nextTimings) =>
      existing && existing.kind === kindSelect.value && existing.status === statusSelect.value &&
      (existing.starts_on || "") === startsOn.value && (existing.ends_on || "") === endsOn.value &&
      rxEqual(existing.timings || [], nextTimings) && rxEqual(currentValue(existing, rows) || null, value) &&
      rxEqual(resolveTargets(existing), resolveTargets(next)) && rxEqual(existing._binding, binding(next, rows));

    const txt = (label, name, value = "", attrs = {}) => {
      const input = el("input", null, "", {type: "text", name, value: value == null ? "" : String(value), autocomplete: "off", ...attrs});
      return {node: rxLabeled(label, input), input};
    };

    const buildConfirmBlock = (initial, checking) => {
      const c = initial || {};
      const previous = c.status === "confirmed" || c.status === "contraindicated";
      const st = rxSelect("ix_confirm_status", previous ?
        {"": "前回 " + RX_IX_CONFIRM_STATES[c.status] + "（変更時は再選択）", ...RX_IX_CONFIRM_STATES} :
        RX_IX_CONFIRM_STATES, previous ? "" : c.status || "unconfirmed");
      const src = txt("根拠資料（任意）", "ix_evidence_source", c.evidence_source || "", {maxLength: 100});
      const ver = txt("根拠の版（確認時は必須）", "ix_evidence_version", c.evidence_version || "", {maxLength: 60});
      const dt = el("input", null, "", {type: "date", name: "ix_evidence_date", value: c.evidence_date || ""});
      const note = txt("確認メモ（任意）", "ix_confirm_note", c.note || "", {maxLength: 200});
      const pharmacistOnly = el("p", rxIsPharmacist() ? "薬剤師確認：確定時は現在の操作者IDを記録します。" :
        "薬剤師の資格を持つ操作者だけが「薬剤師確認済み」にできます。", "hc-quiet");
      const block = el("fieldset", null, "rx-prep-fields rx-ix-confirm", el("legend", "薬剤師確認"),
        rxLabeled("確認状態", st), src.node, ver.node, rxLabeled("確認日（確認時は必須）", dt), note.node, pharmacistOnly);
      return {
        block,
        read() {
          const status = st.value || c.status;
          const out = {status};
          if (src.input.value.trim()) out.evidence_source = src.input.value.trim();
          if (ver.input.value.trim()) out.evidence_version = ver.input.value.trim();
          if (dt.value) out.evidence_date = dt.value;
          if (note.input.value.trim()) out.note = note.input.value.trim();
          if (status === "confirmed" || status === "contraindicated") {
            if (checking() || !st.value) return {...out, confirmed_by: c.confirmed_by};
            if (!rxIsPharmacist()) {warn("薬剤師の確認は薬剤師アカウントで行ってください。", st); return null;}
            if (!out.evidence_version) {warn("確認時は根拠の版を入力してください。", ver.input); return null;}
            if (!out.evidence_date) {warn("確認時は確認日を入力してください。", dt); return null;}
            out.confirmed_by = actorInfo().actor;
          }
          return out;
        },
      };
    };

    const drawFields = () => {
      clearWarning();
      fields = null;
      collectValue = () => null;
      detailArea.replaceChildren();
      showComponents();
      if (blocked) {warn(blocked); return;}
      if (statusSelect.value !== "confirmed") {
        if (!statusSelect.value) detailArea.append(el("p", (change === "course" ? courseWarning : "原本の指示を確認してください。") +
          "状態で「確定指示」を選ぶと詳細を入力できます。", "hc-quiet"));
        return;
      }
      fields = fieldsFor(kindSelect.value);
      detailArea.append(fields.area);
      fields.update();
      showComponents();
      collectValue = fields.read;
    };
    const fieldsFor = kind => {
      if (!details.has(kind)) {
        const area = el("div", null, "rx-ix-confirm");
        const original = existing?.kind === kind ? existing : null;
        const value = original?.value ? currentValue(original, rows) : {};
        const originalRows = original ? targetRows(original, rows) : [];
        const source = existing?.origin;
        area.append(el("p", source?.kind === "prescription" || source?.kind === "dispensing" ?
          `根拠　${source.kind === "prescription" ? "前の処方" : "調剤記録"}（第${source.version}版）。今回の原本と照合してください。` :
          "原本に記載された量・単位だけを入力してください。処方行の分量からは換算しません。", "hc-quiet"));
        const controls = rxPreparationFields({area, kind, value, scope: scopeSelect, selected, selectedTimings, startsOn, endsOn, warn,
          resetInfusion: existing?.kind === kind && Boolean(change), bindPrnMinutes,
          isOriginal: candidate => matchesExisting(candidate, selectedTargets(), selectedTimings()),
          // An RP may include drugs outside the preparation, including a replaced diluent.
          // Changing the selection must never make a newly selected row optional.
          canOmitComponent: number => originalRows.includes(rows[number - 1]) && (kind === "injection_mix" ?
            scopeSelect.value === "rp" && (original._scope === "rp" || value.diluent?.line_no === number) :
            !original._needsReconfirm && scopeSelect.value !== "line"),
          patterns: RX_IX_SCHED_PATTERNS, weekdays: RX_IX_WEEKDAYS, confirm: buildConfirmBlock});
        details.set(kind, {area, ...controls});
      }
      return details.get(kind);
    };

    kindSelect.onchange = () => {
      const original = kindSelect.value === existing?.kind;
      statusSelect.value = "";
      startsOn.value = original ? existing.starts_on || "" : "";
      endsOn.value = original ? existing.ends_on || "" : "";
      for (const {input, key} of timings) input.checked = original && Boolean(existing.timings?.includes(key));
      drawFields();
    };
    statusSelect.onchange = drawFields;
    // Round-trip a copied mixture against its original rows before the picker can change.
    // Keep the status blank. update() and read() use the live selection when editing.
    if (!blocked && existing?._needsReconfirm && existing.kind === "injection_mix" && existing.status === "confirmed") {
      fieldsFor(existing.kind);
    }
    drawFields();
    if (change === "course" && !blocked) {
      // Preserve the round-trip check of the stored fields, even when choosing another status.
      statusSelect.value = "";
      drawFields();
    }

    const form = editor.closest("form"), dirtyAtOpen = form?.dataset.unsaved;
    const returnFocus = () => {
      if (component) component.restore();
      else (row?.inputs.drug_name || addButton).focus();
    };
    const finish = () => {
      const current = picker.current();
      const refresh = !current || form?.dataset.unsaved !== dirtyAtOpen ||
        grid.instructionInput.getAttribute("aria-invalid") || [...itemButtons.values()].some(btn => btn.getAttribute("aria-invalid"));
      grid.clearInstructionEditor();
      grid.drawInstructions();
      if (refresh) grid.changed();
      else {
        grid.invalidateDisplay();
        grid.refreshProblems?.();
      }
      if (!component || current) returnFocus();
    };
    const withCurrentInstruction = action => () => {
      clearWarning();
      if (form?.rxComposing) return;
      if (minuteReadOnly(existing)) return warn(RX_PRN_READ_ONLY);
      if (!picker.current() || (existing && changedTarget(existing, rows) !== change)) {
        return warn("指示の入力中に処方が変わりました。「やめる」で戻り、対象の薬・分量・服用時点を原本と照合してから指示を開き直してください。", scopeSelect);
      }
      // Both deletion and replacement withdraw the original instruction.
      if (["packing", "processing"].includes(existing?.kind)) {
        const period = rxPrepPeriodProblem(grid, operation.candidates);
        if (period) return warn(period);
      }
      action();
    };
    const apply = withCurrentInstruction(() => {
      if (blocked) return warn(blocked, scopeSelect);
      if (existing && details.get(existing.kind)?.supported === false) return warn("元の指示をすべて表示できません。「やめる」で戻り、原本を確認してください。");
      if (!statusSelect.value) return warn("原本を確認して指示の状態を選んでください。", statusSelect);
      if (picker.flush.composing()) return;
      picker.flush();
      if (picker.hidden()) return warn("絞り込みを解除し、選択した対象をすべて確認してください。", picker.reset);
      const {target: next, picked, incomplete} = picker.selection();
      if (incomplete) return picker.notice.focus();
      if (hasUnnamedTarget(next)) return warn(unnamedWarning(true), scopeSelect);
      if (["group", "mix"].includes(next._scope) && resolveTargets(next).length !== next._preps.length) {
        return warn("対象のグループか混合を先に確認してください。", scopeSelect);
      }
      if (!picked.length) {
        return warn("対象を1つ以上選んでください。", picker.first());
      }
      if (["packing", "processing"].includes(kindSelect.value)) {
        const period = rxPrepPeriodProblem(grid, picked);
        if (period) return warn(period, picker.first());
      }
      if (startsOn.validity?.badInput) return warn("適用開始日を最後まで入力してください。", startsOn);
      if (endsOn.validity?.badInput) return warn("適用終了日を最後まで入力してください。", endsOn);
      if (startsOn.value && endsOn.value && startsOn.value > endsOn.value) {
        return warn("終了日には開始日以降の日付を入力してください。", endsOn);
      }
      const value = statusSelect.value === "confirmed" ? collectValue() : null;
      if (statusSelect.value === "confirmed" && !value) return;
      const nextTimings = selectedTimings();
      const candidate = {...next, kind: kindSelect.value, status: statusSelect.value, starts_on: startsOn.value,
        ends_on: endsOn.value, timings: nextTimings, value};
      const key = unresolvedKey(candidate);
      if (key) {
        const duplicate = grid.instructions.findIndex(other => other !== existing && unresolvedKey(other) === key);
        if (duplicate >= 0) return warn(duplicateNotice(duplicate + 1, statusSelect.value), statusSelect);
      }
      if (value?.product_digest && !rxEqual(binding(next, rows), existing?._binding)) {
        return warn("製品の確認情報があるため、対象を変える場合は元の指示を外して新しく入力してください。", scopeSelect);
      }
      const unchanged = matchesExisting(value, next, nextTimings);
      const confirmation = detailArea.querySelector('[name="ix_confirm_status"]');
      if (confirmation && !confirmation.value && (!unchanged || change === "pca")) {
        return warn("指示を変更したため、薬剤師の確認状態を選び直してください。", confirmation);
      }
      // Keep the saved check until a successful save reloads the form. Switching
      // to "unconfirmed" and back in this draft alone cannot renew that check.
      const proof = kindSelect.value === "narcotic_pca" && pcaEvidence(value?.confirmation);
      if (proof && savedPca.some(old => rxEqual(old.proof, proof))) {
        remember(candidate, rows);
        const context = pcaContext(candidate, existing);
        if (!savedPca.some(old => (!old.proof || rxEqual(old.proof, proof)) && sameContext(old.context, context))) {
          return warn(pcaWarning + pcaReuse, confirmation);
        }
      }
      if (unchanged && !change && !existing._needsReconfirm) return finish();
      const history = !existing && ["packing", "processing"].includes(kindSelect.value) &&
        rxPrepUndo(grid, row?.inputs.drug_name || addButton,
          rxInstructionLine(rxTimings(nextTimings), rxMethodLabel({kind: kindSelect.value, status: statusSelect.value, value}),
            picked.length + "薬に指示を追加しました。"), kindSelect.value === "processing");
      const entry = existing || {};
      if (nextTimings.length) entry.timings = nextTimings; else delete entry.timings;
      entry.kind = kindSelect.value;
      entry.status = statusSelect.value;
      entry.origin = (!unchanged || entry._priorInfusion?.corrected) && (existing?.origin?.kind === "prescription" || existing?.origin?.kind === "dispensing")
        ? {kind: "corrected"} : (existing?.origin || {kind: "manual"});
      Object.assign(entry, next);
      entry._needsReconfirm = false;
      delete entry._priorPacking;
      delete entry._priorInfusion;
      if (startsOn.value) entry.starts_on = startsOn.value; else delete entry.starts_on;
      if (endsOn.value) entry.ends_on = endsOn.value; else delete entry.ends_on;
      if (value) entry.value = value; else delete entry.value;
      remember(entry, rows);
      if (!existing) grid.instructions.push(entry);
      rememberPca(entry);
      grid.clearInstructionEditor();
      grid.prepEdited();
      if (history) history();
      returnFocus();
    });
    const remove = withCurrentInstruction(() => {
      if (existing) {
        const idx = grid.instructions.indexOf(existing);
        if (idx >= 0) grid.instructions.splice(idx, 1);
      }
      grid.clearInstructionEditor();
      grid.prepEdited();
      returnFocus();
    });

    const prior = existing?._priorInfusion || existing?._priorPacking;
    editor.replaceChildren(
      el("legend", existing ? `追加指示${grid.instructions.indexOf(existing) + 1}を編集` : "追加指示を追加"),
      ...(prior ? [el("div", null, "rx-prior-infusion", el("strong", rxInstructionLine("前回の指示（参考）", prior.edition)),
        el("p", prior.reference, "hc-note"), el("strong", "今回の指示は原本を確認して入力してください。"))] : []),
      el("div", null, "rx-prep-fields", rxLabeled("種類", kindSelect), rxLabeled("状態", statusSelect), rxLabeled("対象範囲", scopeSelect)),
      picker.box,
      el("div", null, "rx-prep-fields", rxLabeled("適用開始日（任意）", startsOn), rxLabeled("適用終了日（任意）", endsOn)),
      timingBox, detailArea,
      error,
      el("div", null, "rx-prep-fields",
        el("button", "指示を反映", "button button-primary", {type: "button", onclick: apply}),
        el("button", "やめる", "text-button", {type: "button", onclick: finish}),
        existing && el("button", "この指示を外す", "text-button", {type: "button", onclick: remove})),
    );
    editor.hidden = false;
    addButton.setAttribute("aria-expanded", "true");
    if (change === "pca" && !part) part = "reconfirm";
    const correction = {targets: "scope", conflict: "scope", duplicate: "scope", diluent: "extra_mode", packing: "pack_method",
      rate: initialKind === "narcotic_pca" ? "basal_amount" : "rate_amount", basal_rate: "basal_amount",
      concentration: initialKind === "injection" ? "inj_concentration_amount" : "conc_numerator_amount",
      reconfirm: "confirm_status"}[part];
    const control = Object.hasOwn(RX_PRN_INTERVALS, part) ?
      editor.querySelector('[name="ix_min_interval_hours"]') || editor.querySelector('[name="ix_min_interval_minutes"]') :
      correction && editor.querySelector(`[name="ix_${correction}"]`);
    const detail = control?.closest("details");
    if (detail && editor.contains(detail)) detail.open = true;
    grid.instructionInput = control || kindSelect;
    grid.instructionInput.instructionItem = existing;
    grid.instructionInput.rxItem = existing;
    grid.instructionInput.rxTargets = selectedRows;
    grid.instructionInput.rxName = () => {
      const kind = RX_IX_KINDS[kindSelect.value]?.split("（")[0];
      const title = existing ? "追加指示" + (grid.instructions.indexOf(existing) + 1) : "追加中の指示";
      const mixes = existing?._scope === "mix" ? prepNumbers(existing) : [];
      const label = mixes.length === 1 && rxMixLabel(mixes[0], grid.mixPlan().numbers);
      return (label ? label + "の" : "") + title + (kind ? `（${kind}）` : "");
    };
    // The field names use the row numbers of this editor, not those of a later view.
    grid.instructionInput.rxMaterial = ({source, field}) => {
      const n = rows.indexOf(source) + 1;
      const input = n && detailArea.querySelector(`[name="ix_line_${n}_${field}"]`);
      if (!input) return null;
      const detail = input.closest("details");
      if (detail && editor.contains(detail)) detail.open = true;
      input.focus({preventScroll: true});
      input.scrollIntoView?.({block: "center", inline: "nearest"});
      return input;
    };
    // A component can disappear while the selection is edited. Keep the stable
    // instruction input for validation and resuming an unfinished edit.
    const material = component && grid.instructionInput.rxMaterial(component);
    if (material) {
      if (component.warning) warn(component.warning, material);
      return material;
    }
    if (change === "pca" && control) warn(pcaMessage(existing), control);
    else if (Object.hasOwn(RX_PRN_INTERVALS, part) && control) warn(intervalWarning, control);
    else grid.instructionInput.focus();
  }

  addButton.onclick = () => open("schedule", null, null);
  grid.openInstruction = open;
  grid.drawInstructions();
  })();
}

function rxApplyPrep(grid, plan) {
  const {type, item, rows, values, row, remove} = plan;
  let {groups, mixes} = grid.prep;
  const drugs = grid.rows();
  const before = drugs.filter(drug => rxPrepPacked(grid, drug));
  const remember = type !== "defaults" && grid.readCarry?.beforeEdit(drugs, plan);
  grid.defaultPrep?.editing(plan);
  grid.onetime?.editing(plan);
  if (type === "defaults" || type === "batch") {
    groups = plan.groups;
    for (const [target, mark] of plan.marks) Object.assign(target.line, mark);
    if (plan.instruction) grid.instructions.push(plan.instruction);
  } else if (type === "cell") {
    groups = plan.groups;
  } else if (type === "exclude") {
    row.line.pack_exclusion = plan.reason || "";
    row.line.pack_exclusion_note = plan.note || "";
    if (!remove) {
      row.line.one_pack = null;
      for (const group of groups) if (group.kind === "one_pack") group.keys = group.keys.filter(key => key !== row.dataset.key);
    }
  } else if (type === "group") {
    if (remove) groups.splice(groups.indexOf(item), 1);
    else {
      const group = item || {};
      Object.assign(group, values, {keys: rows.map(drug => drug.dataset.key)});
      if (!item) groups.push(group);
    }
  } else if (type === "mix") {
    const mix = item || {mix_no: mixes.length + 1};
    if (item) for (const drug of drugs) if (drug.line.mix_no === item.mix_no) {
      drug.line.mix_no = null;
      drug.line.mixing = null;
    }
    if (remove) mixes.splice(mixes.indexOf(item), 1);
    else {
      Object.assign(mix, values, {members: rows.map(grid.mixComponent)});
      if (!item) mixes.push(mix);
      for (const drug of rows) {drug.line.mix_no = mix.mix_no; drug.line.mixing = true;}
    }
    const numbers = new Map(mixes.map((entry, index) => [entry.mix_no, index + 1]));
    for (const drug of drugs) drug.line.mix_no = numbers.get(drug.line.mix_no) ?? null;
    mixes.forEach((entry, index) => {entry.mix_no = index + 1;});
  }
  const keys = new Set(drugs.map(drug => drug.dataset.key));
  groups = groups.filter(group => group.keys.some(key => keys.has(key)));
  if (type === "defaults") grid.relinkPrep("group", groups);
  grid.prep.groups = groups;
  grid.prep.groups.forEach((group, index) => {group.group_no = index + 1;});
  if (type !== "batch") for (const drug of drugs) {
    if (rxPrepPacked(grid, drug)) drug.line.one_pack = true;
    else if (type !== "defaults" && before.includes(drug)) drug.line.one_pack = null;
  }
  grid.checkPrepBindings();
  if (remember) remember();
  grid.onetime?.applied(plan);
  plan.onApplied?.();
  grid.prepEdited();
}

rxPrepHooks({init: rxPrepEditor, legend: (node, grid, changes, numbers) => grid.drawPrepLegend(changes, numbers)});
for (const [type, label, key] of [["group", "調剤をまとめる", "G"], ["exclude", "一包化から外す", "X"], ["mix", "混合にする", "C"]]) {
  rxRowAction({type, label, hint: key, keys: [key.toLowerCase(), key],
    run: (row, grid) => grid.openPrep(type, row, type === "exclude" && row.line.pack_exclusion ? row.line : null)});
}
rxRowAction({type: "instruction", label: "追加指示（複雑処方）", hint: "I", keys: ["i", "I"],
  run: (row, grid) => grid.openInstruction?.("schedule", row, null)});
rxRowAction({type: "batch", label: RX_PREP_BATCH_TITLE,
  run: (row, grid) => grid.openPrepBatch(row)});
