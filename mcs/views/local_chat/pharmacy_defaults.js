"use strict";

// Removing a row leaves its key available for row undo until the next
// preparation edit. Compare and remember only the members still present.
function rxLivePrepGroups(groups, keys) {
  return groups.map(group => ({...group, keys: group.keys.filter(key => keys.has(key))}))
    .filter(group => group.keys.length);
}

function rxDefaultPlan(grid, values) {
  const rows = grid.rows().filter(row => row.inputs.drug_name.value.trim());
  const {lines} = grid.collect(), groups = [], warnings = [], matched = new Set();
  const marks = new Map(), packs = values.packs.map(pack => ({...pack, kind: "one_pack", keys: []}));
  const note = [values.holder, values.print.length && "印字 " + values.print.join("・"), values.note].filter(Boolean).join("　");
  const crush = {kind: "crush", keys: []};
  let partial = false;
  const byDrug = new Map();
  lines.forEach((line, i) => {
    const row = rows[i], key = row.dataset.key;
    const drugs = values.drugs.filter(d => d.code_system === line.code_system && d.drug_code === line.drug_code);
    const outside = drugs.find(d => d.kind === "exclude");
    marks.set(row, {one_pack: null, pack_exclusion: outside?.reason || "", pack_exclusion_note: outside?.note || ""});
    for (const d of drugs) {
      matched.add(d);
      if (d.kind === "exclude") continue;
      if (!byDrug.has(d)) byDrug.set(d, {kind: d.kind, keys: [], note: [d.reason, d.note].filter(Boolean).join("　")});
      byDrug.get(d).keys.push(key);
    }
    if (line.direction?.form !== "1") return;
    if (values.crush_all && !drugs.some(d => d.kind === "crush")) crush.keys.push(key);
    if (!packs.length || outside || drugs.some(d => d.kind === "separate")) return;
    const {slots, fromCode} = rxDoseSlots(line, grid.rpOf(row).directions.selected());
    if (!slots?.length) {partial = true; warnings.push("区切りを決められない薬　" + line.drug_name); return;}
    if (fromCode) warnings.push("用法コードの時点　" + line.drug_name + " " + slots.map(s => RX_TIMINGS[s]).join("・"));
    for (const pack of packs) if (!pack.timings.length || pack.timings.some(t => slots.includes(t))) pack.keys.push(key);
    if (slots.some(t => !packs.some(pack => !pack.timings.length || pack.timings.includes(t)))) {
      partial = true;
      warnings.push("区切りに含まれない時点があります　" + line.drug_name);
    }
  });
  for (const d of values.drugs) if (!matched.has(d)) warnings.push("今回の処方に見当たらない薬　" + d.drug_name);
  for (const pack of packs) if (pack.keys.length) groups.push({...pack, note});
  if (!groups.length && note) warnings.push("一包化の指示に写せませんでした　" + note);
  if (crush.keys.length) groups.push(crush);
  groups.push(...byDrug.values());
  // A patient default names only some methods and drugs. Keep everything outside that scope,
  // including legacy row marks, independent processing groups and all mixtures.
  const added = new Set(groups), displaced = new Map();
  const packaging = new Set(groups.filter(g => g.kind !== "crush").flatMap(g => g.keys));
  const processing = new Set(groups.filter(g => g.kind === "crush").flatMap(g => g.keys));
  for (const [row, mark] of marks) {
    if (mark.pack_exclusion) packaging.add(row.dataset.key);
    else if (!packaging.has(row.dataset.key)) marks.delete(row);
  }
  const live = new Set(grid.rows().map(row => row.dataset.key));
  for (const [index, group] of rxLivePrepGroups(grid.prep?.groups || [], live).entries()) {
    const affected = group.kind === "crush" ? processing : packaging;
    const keys = group.keys.filter(key => !affected.has(key));
    const remainder = keys.length ? {...group, keys} : null;
    if (remainder) groups.push(remainder);
    if (keys.length !== group.keys.length) displaced.set(group, {index, remainder});
  }
  if (!rows.length) return {error: "薬を入力してから入れてください。"};
  if (groups.length > 20 || groups.some(g => [...(g.note || "")].length > 100)) {
    return {error: "調剤グループを20組以内、各指示を100字以内に直してから入れてください。"};
  }
  return {type: "defaults", groups, marks, added, displaced, warnings, partial};
}

function rxCurrentPrep(grid) {
  const marks = new Map(grid.rows().map(row => {
    const {one_pack, pack_exclusion, pack_exclusion_note} = row.line;
    return [row, {one_pack, pack_exclusion, pack_exclusion_note}];
  }));
  return {type: "defaults", groups: grid.prep.groups, marks};
}

function rxDefaultDifferences(grid, plan) {
  const rows = grid.rows().filter(row => row.inputs.drug_name.value.trim());
  const positions = new Map(rows.map((row, i) => [row.dataset.key, i + 1]));
  const describe = ({groups, marks}) => {
    // A label such as 朝 must never stand in for a timing. Compare the fields, not their rendered text.
    const prep_groups = groups.map(g => ({
      kind: g.kind, label: g.label || "", timings: [...(g.timings || [])].sort(), note: g.note || "",
      positions: g.keys.map(key => positions.get(key)).filter(Boolean).sort((a, b) => a - b),
    })).sort((a, b) => JSON.stringify(a).localeCompare(JSON.stringify(b)));
    return rows.map((row, i) => {
      const mark = marks.get(row) || row.line;
      const related = prep_groups.filter(g => g.positions.includes(i + 1));
      const one_pack = related.some(g => g.kind === "one_pack") || !!mark.one_pack;
      return {one_pack, pack_exclusion: mark.pack_exclusion || "", pack_exclusion_note: mark.pack_exclusion_note || "",
        groups: related};
    });
  };
  const show = (row, position) => {
    const prep_groups = row.groups.map(g => ({...g, group_no: "",
      label: [g.label && "名前「" + g.label + "」", !g.timings.length && "全時点",
        g.positions.length > 1 && "同じ組 " + g.positions.join("・")].filter(Boolean).join(" "),
      note: g.note && "指示「" + g.note + "」"}));
    return rxPrepDetails(row, position, {prep_groups}, "compare").join("／") || "指定なし";
  };
  const before = describe(rxCurrentPrep(grid)), after = describe(plan), fields = [];
  rows.forEach((row, i) => {
    if (!rxEqual(before[i], after[i])) {
      fields.push([String(i + 1) + "　" + row.inputs.drug_name.value.trim(), show(before[i], i + 1) + " → " + show(after[i], i + 1)]);
    }
  });
  return fields;
}

function rxDefaultBar(grid, patientId, issued, {active, edits, scope, identity, waitForRelease,
    invalidateOutlook, continuation, readOnly, context, validDay}) {
  if (continuation) grid.readCarry = rxReadCarry(grid, continuation);
  if (readOnly) return null;
  grid.prepDifferences = plan => rxDefaultDifferences(grid, plan);
  const bar = el("div", null, "rx-default-bar", {role: "status"});
  const action = (label, onclick) => el("button", label, "button", {type: "button", onclick});
  const enter = action("いつもの調剤方法を入れる", () => bar.apply());
  // Packaging undo fills omitted fields with their empty defaults. Compare
  // the same group values for undo, edit protection and adoption tracking.
  const signature = group => JSON.stringify([group.kind, group.label || "", group.note || "",
    [...(group.timings || [])].sort(), [...group.keys].sort()]);
  const byKey = ([a], [b]) => a.localeCompare(b);
  const keysOf = rows => new Set(rows.map(row => row.dataset.key));
  const packedKeys = groups => new Set(groups.filter(g => g.kind === "one_pack").flatMap(g => g.keys));
  const overlaps = (a, b) => (a.kind === "crush") === (b.kind === "crush") &&
    rxPrepTimingsOverlap(a, b) && a.keys.some(key => b.keys.includes(key));
  // A restored mixture has no stored Rp number. Its members still carry
  // the row identities, products, doses and courses needed for comparison.
  const protection = () => ({
    groups: grid.prep.groups.map(({kind, label, note, timings, keys}) =>
      ({kind, label, note, timings: [...(timings || [])], keys: [...keys]})),
    other: JSON.stringify([grid.prep.mixes.map(mix => [mix.mix_no, mix.ratio_text || "", mix.note || "", mix.members]),
      grid.collectInstructions?.()]),
    marks: grid.rows().filter(row => row.line.one_pack || row.line.pack_exclusion || row.line.pack_exclusion_note)
      .map(row => [row.dataset.key, grid.mixMember(row), !!row.line.one_pack, row.line.pack_exclusion || "", row.line.pack_exclusion_note || ""])
      .sort(byKey),
  });
  const protectedState = (state = protection()) => {
    const keys = keysOf(grid.rows());
    return JSON.stringify([rxLivePrepGroups(state.groups, keys).map(signature).sort(), state.other,
      state.marks.filter(([key]) => keys.has(key))]);
  };
  const snapshot = () => JSON.stringify([issued.value, context(), grid.collect(), grid.rows().map(row => row.dataset.key), protection()]);
  // Review covers the whole prescription. Undo and draft recovery only
  // restore preparation, so bind them to the affected products and slots.
  const member = row => {
    const rp = grid.rpOf(row), line = rp.values();
    const {slots, spaced} = rxDoseSlots(line, rp.directions.selected());
    return {identity: JSON.stringify([grid.mixMember(row), line.direction.form, line.line_kind, spaced]), slots};
  };
  const matches = (was, now, timings) => {
    if (!was || !now || was.identity !== now.identity) return false;
    if (rxEqual(was.slots, now.slots)) return true;
    // An evening change need not disturb a separate morning bag.
    return was.slots && now.slots && timings?.length && timings.some(t => was.slots.includes(t)) &&
      timings.every(t => was.slots.includes(t) === now.slots.includes(t));
  };
  let generation = 0, original = protection(), items = null, last, fromDo = false, applied = null;
  let edited = false;
  const offer = (text, fields = []) => {
    const message = fields.length ? el("details", null, "", el("summary", text),
      ...fields.map(([name, value]) => el("p", name + "　" + value))) : el("span", text);
    bar.replaceChildren(message, enter);
  };
  const compare = (explicit = false) => {
    if (!items.length) return {message: "いつもの調剤方法は未登録です。"};
    if (!issued.value || issued.validity?.badInput) {
      return {message: fromDo && !explicit ? "前回の調剤方法を引き継ぎました。" : "処方日を入力してください。"};
    }
    // Versions are returned newest first. Never substitute a newer version for a historical entry.
    const item = items.find(entry => entry.effective_on && entry.effective_on <= issued.value);
    if (!item) return {message: "処方日時点のいつもの調剤方法は未取得です。"};
    if (!Number.isSafeInteger(item.revision) || item.revision < 1 || !validDay(item.effective_on)) {
      return {message: "いつもの調剤方法の版を確認できません。読み直してください。"};
    }
    if (edited || protectedState(original) !== protectedState()) return {message: "今回の調剤方法を変更したため、入力を残しています。個別に確認してください。"};
    const plan = rxDefaultPlan(grid, item.values);
    if (plan.error) return {message: plan.error};
    const fields = grid.prepDifferences(plan);
    if (!fields.length) {
      const text = plan.warnings.join("　") || (plan.marks.size || item.values.crush_all || item.values.drugs.length ?
        "調剤方法に変更はありません。" : "いつもの調剤方法に指定はありません。");
      return {message: text};
    }
    const blocked = plan.partial || grid.losesPrepTargets(plan.groups);
    const message = blocked ? "時点や追加指示の対象を保てないため個別に確認してください。" :
      "いつもの調剤方法との差（薬" + fields.length + "件）";
    return {item, plan, fields, message, blocked};
  };
  grid.defaultPrep = bar;
  // An unnamed row still belongs to the draft. Only a submission needs
  // every member to be named, in the same order as grid.collect.
  const retained = (group, keys) => applied.groups.get(group) === signature(group) && group.keys.every(key => keys.has(key));
  const excluded = row => {
    const mark = applied?.marks.get(row);
    return mark && row.line.pack_exclusion === mark.pack_exclusion &&
      (row.line.pack_exclusion_note || "") === mark.pack_exclusion_note;
  };
  bar.hasApplied = row => {
    if (!applied) return false;
    const rows = grid.rows(), keys = keysOf(rows);
    return grid.prep.groups.some(group => (!row || group.keys.includes(row.dataset.key)) && retained(group, keys)) ||
      (row ? !!excluded(row) : rows.some(excluded));
  };
  bar.request = () => {
    if (!applied) return;
    const rows = grid.rows().filter(row => row.inputs.drug_name.value.trim());
    const keys = keysOf(rows);
    const group_nos = [], exclusion_positions = [];
    let number = 0;
    for (const group of grid.prep.groups) {
      if (!group.keys.some(key => keys.has(key))) continue;
      number++;
      if (retained(group, keys)) group_nos.push(number);
    }
    rows.forEach((row, i) => {if (excluded(row)) exclusion_positions.push(i + 1);});
    if (group_nos.length || exclusion_positions.length) {
      return {prep_default: {...applied.version, group_nos, exclusion_positions}};
    }
  };
  // A manual replacement stays manual even if it spells the same thing.
  bar.editing = ({type, item, row, marks}) => {
    if (type === "defaults" || type === "mix") return;
    // A manual clear can restore the initial empty value. A later bulk
    // proposal must still respect that explicit choice.
    edited = true;
    if (!applied) return;
    // Removing a group leaves nothing to compare at withdrawal time.
    // Retire only the previous groups and standalone marks it covered.
    const retire = scope => {
      for (const group of applied.displaced.keys()) if (overlaps(group, scope)) applied.displaced.delete(group);
      for (const target of applied.standalone.keys()) {
        if (overlaps({keys: [target.dataset.key]}, scope)) applied.standalone.delete(target);
      }
    };
    if ((type === "group" || type === "cell") && item) {
      applied.groups.delete(item);
      retire(item);
    }
    const clearMark = target => {
      applied.marks.delete(target);
      retire({keys: [target.dataset.key]});
    };
    if (type === "exclude") clearMark(row);
    if (type === "batch") for (const [target, mark] of marks) {
      if (mark.one_pack) applied.marks.delete(target);
      else clearMark(target);
    }
  };
  bar.captureUndo = () => {
    const manual = edited;
    const before = applied && {...applied, groups: new Map(applied.groups), marks: new Map(applied.marks),
      displaced: new Map(applied.displaced), standalone: new Map(applied.standalone)};
    return () => {edited = manual; applied = before;};
  };
  // Use the same restoration for the draft, the button and proposed edits.
  // Reserve room for a course that can still be changed back before undo.
  const restoration = (source, {retiring, departing, reserve = false} = {}) => {
    const rows = grid.rows().filter(row => row !== departing), keys = keysOf(rows);
    const {members, displaced} = applied;
    const current = reserve ? null : new Map(rows.filter(row => members.has(row.dataset.key)).map(row => [row.dataset.key, member(row)]));
    const groups = source.filter(group => !retained(group, keys) && group.keys.some(key => keys.has(key)));
    const restorable = (group, remainder) => (!retiring || !overlaps(group, retiring)) &&
      group.keys.every(key => reserve ? keys.has(key) : matches(members.get(key), current.get(key), group.timings)) &&
      !groups.some(other => other !== remainder && overlaps(group, other));
    let full = !reserve && !edited && [...members].every(([key, was]) => matches(was, current.get(key)));
    for (const [group, {index, remainder}] of displaced) {
      if (!restorable(group, remainder) || remainder && !groups.includes(remainder)) {
        full = false;
        continue;
      }
      if (remainder) groups.splice(groups.indexOf(remainder), 1);
      groups.splice(index, 0, group);
    }
    return {groups, restorable, full};
  };
  bar.limit = ({type, item, values, rows, groups = grid.prep.groups, remove, row}) => {
    if (!applied?.displaced.size || remove || type === "mix") return "";
    let retiring = item;
    if (type === "group") {
      groups = grid.prep.groups.filter(group => group !== item);
      groups.push({...values, keys: rows.map(drug => drug.dataset.key)});
    } else if (type === "exclude") {
      retiring = {keys: [row.dataset.key]};
      groups = grid.prep.groups.map(group => group.kind === "one_pack" && group.keys.includes(row.dataset.key) ?
        {...group, keys: group.keys.filter(key => key !== row.dataset.key)} : group);
    }
    const departing = type === "removeRow" ? row : null;
    const excess = restoration(groups, {retiring, departing, reserve: true}).groups.length - 20;
    return excess > 0 ? `元の調剤方法に戻すと20組を超えます。先に${excess}組減らしてください。` : "";
  };
  bar.withdrawal = () => {
    if (!applied) return;
    const {groups, restorable, full} = restoration(grid.prep.groups);
    const before = packedKeys(grid.prep.groups), packed = packedKeys(groups);
    const marks = new Map();
    for (const row of grid.rows()) {
      const key = row.dataset.key, previous = applied.standalone.get(row);
      if (previous && restorable({keys: [key]})) marks.set(row, previous);
      else if (excluded(row)) marks.set(row, {pack_exclusion: "", pack_exclusion_note: "", one_pack: packed.has(key) || null});
      else if (before.has(key) !== packed.has(key)) marks.set(row, {one_pack: packed.has(key) || null});
    }
    return {type: "defaults", groups, marks, full};
  };
  const label = el("span");
  let undo;
  const withdraw = owner => {
    if (!applied || !bar.contains(undo) || !active() || !owner.visible() || !owner.writable()) return;
    if (grid.prepInput || grid.instructionInput || grid.pendingChoice()) {
      label.textContent = "編集中の内容を反映するか、編集を閉じてから戻してください。";
      return;
    }
    const plan = bar.withdrawal();
    if (grid.losesPrepTargets(plan.groups)) {
      label.textContent = "追加指示で参照している組を確認してから戻してください。";
      return;
    }
    applied = null;
    bar.review = "";
    rxApplyPrep(grid, plan);
    offer(plan.full ? "入れる前の調剤方法に戻しました。" : "いつもの調剤方法の反映分を外しました。手入力は残っています。");
    enter.focus();
  };
  bar.undoTarget = () => active() && applied && undo && !undo.hidden ? undo : null;
  bar.conflict = error => {
    if (!error.fields?.includes("prep_default") || !bar.request()) return "";
    if (bar.review) label.textContent = "照合できません　" + bar.review;
    bar.error = `いつもの調剤方法を照合できません。「処方内容」で「${undo.textContent}」を押してください。`;
    return bar.error;
  };
  bar.refresh = () => {
    if (applied) {
      const used = bar.request()?.prep_default;
      const incomplete = !used && bar.hasApplied();
      const note = applied.day !== issued.value ? "処方日が変わりました。適用した版を確認してください。" : "";
      const summary = used && ["いつもの調剤方法（" + used.effective_on + "・第" + used.revision + "版）",
        used.group_nos.length && "組" + used.group_nos.join("・"), used.exclusion_positions.length &&
          "包外 薬" + used.exclusion_positions.join("・"), ...applied.warnings].filter(Boolean).join("　");
      bar.review = used ? [note, summary].filter(Boolean).join("　") : "";
      label.textContent = bar.review || (incomplete ? "薬剤名を入力するか、反映分を外してください。" :
        "いつもの調剤方法の反映分は残っていません。");
      if (!undo) {
        const owner = scope();
        const button = action("", () => {if (button === undo) withdraw(owner);});
        undo = button;
        bar.replaceChildren(label, undo);
      }
      undo.textContent = bar.withdrawal().full ? (fromDo ? "前回の調剤方法に戻す" : "反映分を戻す") : "反映分を外す";
      undo.hidden = !used && !incomplete;
      return;
    }
    if (!items) return;
    const key = snapshot();
    if (key === last) return;
    last = key;
    const {message, fields} = compare();
    offer(message, fields);
  };
  bar.invalidate = ({keepApplied = false} = {}) => {
    generation++;
    items = undo = null;
    if (keepApplied && applied) return bar.refresh();
    if (!keepApplied) edited = false;
    applied = null;
    bar.review = "";
    offer("");
  };
  const read = async apply => {
    if (applied || apply && !active()) return;
    invalidateOutlook();
    const turn = ++generation, {current: inScope, visible, writable} = scope(), version = edits(), before = snapshot();
    const sameSource = grid.evidenceScope();
    const current = () => turn === generation && bar.isConnected && inScope() && writable();
    const unchanged = () => current() && visible() && active() && sameSource() && version === edits() && before === snapshot() &&
      !grid.prepInput && !grid.instructionInput && !grid.pendingChoice();
    items = null;
    last = null;
    offer("いつもの調剤方法を読み込んでいます…");
    try {
      const result = await api("hc/pharmacy/prep-defaults", {patient_id: patientId});
      await waitForRelease();
      if (!current()) return;
      if (!Array.isArray(result.items)) throw new Error();
      items = result.items;
      if (!apply) return bar.refresh();
      if (!unchanged()) return offer("入力が変わったため、いつもの調剤方法は入れていません。");
      const {item, plan, fields, message, blocked} = compare(true);
      offer(message, fields);
      if (!plan || blocked) return;
      const {revision, effective_on} = item;
      const accepted = await reviewAction({title: "調剤方法の変更を確認", accept: "この内容を入れる",
        fields: [identity(), ["患者既定の変更日", effective_on + "（第" + revision + "版）"], ...fields, ...plan.warnings.map(w => ["確認", w])],
        description: "今回の処方だけに反映します。患者の設定は変わりません。"});
      if (!current() || !accepted) return;
      if (!unchanged()) return offer("入力が変わったため、いつもの調剤方法は入れていません。");
      const prior = rxCurrentPrep(grid);
      const groups = new Map(), marks = new Map();
      const {displaced} = plan;
      const existing = new Map([...displaced.keys()].map(group => [signature(group), group]));
      for (const group of plan.added) {
        const previous = existing.get(signature(group));
        if (previous) displaced.delete(previous);
        else groups.set(group, signature(group));
      }
      for (const [row, mark] of plan.marks) {
        if (mark.pack_exclusion && (mark.pack_exclusion !== row.line.pack_exclusion ||
            mark.pack_exclusion_note !== (row.line.pack_exclusion_note || ""))) marks.set(row, mark);
      }
      items = null;
      undo = null;
      const packed = packedKeys(prior.groups);
      const standalone = new Map([...prior.marks].filter(([row, mark]) => plan.marks.has(row) &&
        (mark.pack_exclusion || mark.one_pack && !packed.has(row.dataset.key))));
      const targets = new Set([...displaced.keys(), ...groups.keys()].flatMap(group => group.keys));
      const members = new Map(grid.rows().filter(row => plan.marks.has(row) || targets.has(row.dataset.key))
        .map(row => [row.dataset.key, member(row)]));
      applied = {day: issued.value, version: {revision, effective_on}, groups, marks, displaced, standalone, members, warnings: plan.warnings};
      rxApplyPrep(grid, plan);
      bar.refresh();
      undo.focus();
    } catch {
      await waitForRelease();
      if (current()) {items = null; offer("いつもの調剤方法を読めませんでした。もう一度お試しください。");}
    }
  };
  bar.previous = () => {
    fromDo = true;
    original = protection();
    bar.review = "";
    return read(false);
  };
  bar.apply = () => read(true);
  offer("");
  return bar;
}

function rxDefaultText(v) {
  return [...v.packs.map(p => "一包化 " + [p.label, p.timings.map(t => RX_TIMINGS[t]).join("・") || "全時点"].join(" ")),
    v.crush_all && "内服を全部粉砕", ...v.drugs.map(d => [d.drug_name, d.drug_code, RX_PREP_KINDS[d.kind] || "包外",
      d.kind === "exclude" ? RX_PACK_EXCLUSIONS[d.reason] : d.reason, d.note].filter(Boolean).join(" ")),
    v.holder, v.print.length && "印字 " + v.print.join("・"), v.note].filter(Boolean).join("　") || "指定なし";
}

function rxDefaultForm(patientId, latest, source, reload, guard) {
  const v = latest?.values || {packs: [], drugs: [], print: []};
  const form = el("form", null, "visit-task-form"), actions = recordActions("いつもの調剤方法", reload);
  const box = el("div", null, "rx-prep-editor");
  const input = (name, value, maxLength) => el("input", null, "", {name, value: value || "", maxLength});
  const action = (text, onclick) => el("button", text, "button", {type: "button", onclick});
  const choices = (area, labels, selected) => {
    const items = Object.entries(labels).map(([key, label]) => {
      const check = el("input", null, "", {type: "checkbox", checked: selected.includes(key)});
      area.append(el("label", null, "", check, el("span", label)));
      return [key, check];
    });
    return () => items.filter(([, check]) => check.checked).map(([key]) => key);
  };
  const day = el("input", null, "", {name: "effective_on", type: "date", value: siteToday(), max: siteToday(),
    min: latest?.effective_on || "", required: true});
  const reason = input("reason", "", 200), note = input("note", v.note, 100);
  reason.required = Boolean(latest);
  const holder = rxSelect("holder", {"": "指定なし", "カレンダー": "カレンダー", BOX: "BOX"}, v.holder || "");
  const crush = el("input", null, "", {type: "checkbox", checked: Boolean(v.crush_all)});
  const packs = el("div"), drugs = el("div"), print = el("fieldset", null, "", el("legend", "印字"));
  const printing = choices(print, {"氏名": "氏名", "日付": "日付", "時点": "時点", "薬名": "薬名"}, v.print);
  const serial = input("changes", "0", 10);
  serial.type = "hidden";
  const touch = () => {serial.value = String(Number(serial.value) + 1); reset.compare();};
  const add = (area, row, read) => {
    row.read = read;
    row.append(action("この指定を外す", () => {row.remove(); touch(); day.focus();}));
    area.append(row);
  };
  const addPack = pack => {
    const label = input("pack_label", pack.label, 20);
    const row = el("fieldset", null, "", el("legend", "一包化（時点を選ばなければ全時点）"), rxLabeled("名前", label));
    const timings = choices(row, RX_TIMINGS, pack.timings || []);
    add(packs, row, () => ({label: label.value.trim(), timings: timings()}));
    return label;
  };
  const addDrug = d => {
    const system = rxSelect("code_system", {mhlw_medicine: "医薬品", mhlw_material: "材料", yj: "YJ", general_name: "一般名"}, d.code_system || "mhlw_medicine");
    const code = input("drug_code", d.drug_code, 12), name = input("drug_name", d.drug_name, 180);
    const kind = rxSelect("kind", {exclude: "包外", separate: "別包", crush: "粉砕"}, d.kind || "exclude");
    const exclusion = rxSelect("pack_exclusion", {"": "選択してください", ...RX_PACK_EXCLUSIONS}, d.kind === "exclude" ? d.reason : "");
    const why = input("drug_reason", d.kind === "exclude" ? "" : d.reason, 100), extra = input("drug_note", d.note, 100);
    const row = el("fieldset", null, "", el("legend", "薬ごとの指定"), rxLabeled("コード種別", system),
      rxLabeled("コード", code), rxLabeled("薬名", name), rxLabeled("扱い", kind), rxLabeled("包外の理由", exclusion),
      rxLabeled("理由", why), rxLabeled("補足（その他のとき必須）", extra));
    code.required = name.required = true;
    kind.dataset.draftChange = "true";
    kind.onchange = () => {
      const outside = kind.value === "exclude";
      exclusion.parentNode.hidden = why.required = !outside;
      why.parentNode.hidden = exclusion.required = outside;
    };
    kind.onchange();
    add(drugs, row, () => ({code_system: system.value, drug_code: code.value.trim(), drug_name: name.value.trim(),
      kind: kind.value, reason: kind.value === "exclude" ? exclusion.value : why.value.trim(), note: extra.value.trim()}));
    return name;
  };
  v.packs.forEach(addPack);
  v.drugs.forEach(addDrug);
  box.append(rxLabeled("変更日", day), rxLabeled(latest ? "変更理由（必須）" : "理由", reason), packs,
    action("一包化の区切りを追加", () => {addPack({}).focus(); touch();}),
    el("label", null, "", crush, el("span", "内服を全部粉砕")), drugs,
    action("薬ごとの指定を追加", () => {addDrug({}).focus(); touch();}), rxLabeled("収納", holder), print,
    rxLabeled("一包化の指示", note), serial, el("button", "いつもの調剤方法を保存", "button button-primary", {type: "submit"}));
  actions.controls.append(box);
  form.append(actions.box);
  const reset = guardForm(form, "いつもの調剤方法");
  bindEditorDraft(form, ["prepDefault", patientId, latest?.revision ?? 0, source?.prescription_id ?? null, source?.version ?? null]);
  if (source) {
    for (const group of source.prep_groups || []) {
      if (group.kind === "one_pack") addPack(group);
      else for (const pos of group.positions) addDrug({...source.lines[pos - 1], kind: group.kind, note: group.note});
    }
    for (const line of source.lines) if (line.pack_exclusion) addDrug({...line, kind: "exclude", reason: line.pack_exclusion, note: line.pack_exclusion_note});
    box.prepend(el("p", "直近の処方から区切りと薬ごとの指定を写しました。理由、収納、印字、指示を確認してください。"));
    touch();
  }
  form.focusEntry = () => day.focus();
  form.onsubmit = event => {
    event.preventDefault();
    const current = patientWriteGuard(patientId);
    const values = {packs: [...packs.children].map(row => row.read()), drugs: [...drugs.children].map(row => row.read()),
      holder: holder.value, print: printing(), crush_all: crush.checked, note: note.value.trim()};
    const revision = latest?.revision || 0;
    return actions.submit({op: "pharmacy/prep-default.save", clearDraft: reset, saved: "いつもの調剤方法を保存しました。",
      body: {patient: patientId, effective_on: day.value, expected_revision: revision, reason: reason.value.trim(), values},
      review: {title: "いつもの調剤方法を確認", fields: [["変更日", day.value], ["理由", reason.value], ["調剤方法", rxDefaultText(values)]], accept: "保存する"},
      verify: ({record}) => record?.patient_id === patientId && record.revision === revision + 1},
      {guard: () => current() && guard()});
  };
  return form;
}

function rxPrepWarning(count) {
  return el("p", `読み取れない処方が${count}件あるため、その前後の調剤方法の変更は示せません。`, "state-note");
}

// History and visit reports each show up to 20 changes, over different periods.
// A missing list needs the caller's own recovery. Keep readable rows even when their coverage is unknown.
function rxPrepChangeNotes(prep, scope, empty) {
  if (!Array.isArray(prep?.items) || prep.items.some(item => !item || typeof item !== "object" || Array.isArray(item))) return null;
  const {items, unreadable, more} = prep, notes = [];
  const countKnown = Number.isSafeInteger(unreadable) && unreadable >= 0;
  const rangeKnown = countKnown && typeof more === "boolean" && (!more || items.length > 0);
  if (countKnown && unreadable > 0) notes.push(rxPrepWarning(unreadable));
  if (!rangeKnown) notes.push(el("p", "変更記録の取得範囲を確認できません。", "state-note"));
  if (items.length && more === true) {
    notes.push(el("p", `${scope}の新しい${items.length}件を表示しています。ほかにも記録があります。`, "hc-quiet"));
  } else if (items.length && rangeKnown) {
    notes.push(el("p", `${scope}の記録を新しい順に20件まで表示します。`, "hc-quiet"));
  } else if (rangeKnown && unreadable === 0 && empty) {
    notes.push(el("p", empty, "hc-quiet"));
  }
  return notes;
}

// Only the first page establishes the latest non-voided source. If all its rows are void,
// previous[0] identifies that source only when the server did not omit the latest prescription.
function rxDefaultCopy(patientId, readPart, writable, editor, origin) {
  const slot = el("div");
  async function draw() {
    if (!writable() || preserveEditors(slot, draw, "直近の処方")) return;
    const held = origin();
    slot.replaceChildren();
    if (!held) return; // The first page is still loading.
    const retry = () => slot.replaceChildren(readProblem("直近の処方を確認できません。先頭から表示を更新してください。",
      null, () => writable() && held === origin() && refreshAfterWrite(held.reload, false)));
    if (held.unavailable) return retry();
    const missingTarget = () => slot.replaceChildren(
      el("p", "直近の処方からは写せません。" + RX_MISSING_TARGET_NOTICE, "hc-caution"));
    if (held.latestOmitted) return missingTarget();
    let source = held.source;
    const previous = held.previous;
    if (!source && !previous) return;
    if (!source && previous?.patient_id === patientId && Number.isSafeInteger(previous.prescription_id)) {
      slot.textContent = "直近の処方を読み込んでいます…";
      const current = patientWriteGuard(patientId);
      const page = await readPart("hc/pharmacy/prescriptions",
        {patient: patientId, id: previous.prescription_id, revision: "1"}).catch(() => null);
      if (!current() || !writable() || held !== origin()) return;
      if (!held.revision || page?.history_revision !== held.revision) return retry();
      if (page?.items?.length === 1 && page.more === false) source = page.items[0];
    }
    if (source?.patient_id !== patientId || source.voided_at != null || !Array.isArray(source.lines) ||
        previous && (previous.prescription_id !== source.prescription_id || previous.version !== source.version)) {
      return retry();
    }
    if (source.unreadable_targets || previous?.unreadable_targets) return missingTarget();
    const add = editor("直近の処方から写して作る", source);
    const toggle = add.button.onclick;
    add.button.onclick = () => {
      if (!writable()) return;
      // A held draft can still be reopened, but discarding it must not offer the old source again.
      if (!add.area.firstChild && held !== origin()) return draw();
      toggle();
    };
    slot.replaceChildren(add.button, add.area);
  }
  slot.refresh = draw;
  draw();
  return slot;
}

function rxDefaultsSection(patientId, current, readPart, patient = null) {
  let origin, copy, generation = 0;
  const section = registerSection("いつもの調剤方法", async (box, reload, initial) => {
    const turn = ++generation;
    let actor = hc.actor, allowed = patientWriteGuard(patientId), history;
    const active = () => turn === generation && current() && allowed();
    const writable = () => active() && canWriteNonclinical();
    box.classList.add("actor-restricted");
    box.refreshActor = () => {
      if (actor === hc.actor || !current() || hc.patient !== patientId || !scopeAllowsPatient(patientId)) return;
      if (actor || !hasEditors(box)) return reload();
      // The first operator takes over input started before anyone was selected.
      actor = hc.actor;
      allowed = patientWriteGuard(patientId);
      if (history?.open) history.ontoggle();
      if (copy && !hasEditors(copy)) return copy.refresh();
    };
    copy = null;
    box.replaceChildren(el("p", "いつもの調剤方法を読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const {items} = await readPart("hc/pharmacy/prep-defaults", {patient_id: patientId});
      if (!active()) return;
      const latest = items[0], describe = item => el("p", [item.effective_on, rxDefaultText(item.values), item.reason].filter(Boolean).join("　"));
      const nodes = [latest ? describe(latest) : el("p", "いつもの調剤方法は未登録です。")];
      const editor = (label, source) => adder(label, () => rxDefaultForm(patientId, latest, source, reload, writable));
      if (!latest) {
        const info = initial && patient?.patient_id === patientId && patient.profile ? {patient} :
          await readPart("hc/patient", {patient: patientId, profile: "1"}).catch(() => null);
        if (!active()) return;
        if (info?.clinical_restricted) {
          box.replaceChildren(el("p", "表示範囲が変わりました。患者情報を開き直してください。", "state-note"));
          return;
        }
        const profile = info?.patient?.patient_id === patientId && info.patient.profile;
        const support = profile?.support;
        if (!profile) nodes.push(el("p", "プロフィールの服薬支援を読み込めませんでした。", "state-note"));
        else if (Array.isArray(support) && support.length) nodes.push(el("p", "プロフィールの服薬支援（参考）　" + support.map(key =>
          ({pack: "一包化", calendar: "カレンダー", box: "BOX", crush: "粉砕", suspension: "簡易懸濁"})[key] || "その他").join("・")));
        if (writable()) {
          copy = rxDefaultCopy(patientId, readPart, writable, editor, () => origin);
          nodes.push(copy);
        }
      }
      if (writable()) {
        const add = editor(latest ? "変更する" : "新しく作る");
        nodes.push(add.button, add.area);
      }
      if (items.length > 1) nodes.push(el("details", null, "", el("summary", "前の版"), ...items.slice(1).map(describe)));
      history = el("details", null, "hc-details", el("summary", "調剤方法の変更履歴"));
      const events = el("div");
      history.append(events);
      let serial = 0;
      history.ontoggle = async () => {
        const request = ++serial;
        if (!history.open || !active()) return;
        const reading = patientWriteGuard(patientId);
        const visible = () => request === serial && history.open && reading() && active() && history.isConnected;
        events.textContent = "読み込んでいます…";
        try {
          const result = await readPart("hc/pharmacy/prep-changes", {patient_id: patientId});
          if (!visible()) return;
          const notes = rxPrepChangeNotes(result, "全期間", "全期間で変更の記録はありません。");
          if (!notes) throw new Error();
          events.replaceChildren(...notes, ...result.items.map(item => el("p", [item.date,
            item.kind === "default" ? "いつもの調剤方法" : "処方", item.text, item.reason].join("　"))));
        } catch (error) {if (visible()) events.replaceChildren(readProblem("変更の履歴を読めませんでした。", error, history.ontoggle));}
      };
      box.replaceChildren(...nodes, history);
    } catch (error) {if (active()) box.replaceChildren(readProblem("いつもの調剤方法を読めませんでした。", error, reload));}
  });
  section.historyChanged = (page, reload) => {
    origin = page === null ? {unavailable: true, reload} : page && {
      source: page.items.find(row => row.voided_at == null), previous: page.previous?.[0],
      latestOmitted: page.previous_omitted === "latest", revision: page.history_revision, reload};
    copy?.refresh();
  };
  return section;
}

// 日付の再照合と登録失敗後の案内では、採用した期間だけを空欄に戻して問い合わせる。
function rxPeriodProbe(submission, original = submission.input) {
  const {carryover, read_carryover, ...periods} = submission.periods;
  const automatic = new Map(carryover?.targets.map(item => [item.target.number, item.source.number]));
  const lines = original.lines.map((line, i) => automatic.has(i + 1) ? {...line, started_on: null, ended_on: null} : line);
  periods.period_origins = periods.period_origins.map((origin, i) => automatic.has(i + 1) ? {origin: "unknown_draft"} : origin);
  const {candidate_digest, adopted, ...basis} = read_carryover || {};
  const options = read_carryover ? {read_carryover: {...basis, preview: true}} : {};
  return {probe: {...submission, input: {...original, lines}, periods}, automatic, adopted, basis, options};
}

// A read or manual entry stays independent of a previous Do. Only a proposal
// verified for this draft can modify empty preparation cells.
function rxReadCarry(grid, {kind, note, route, available, resetStarts}) {
  const bar = el("div", null, "rx-default-bar rx-read-carry", {role: "status"});
  let offer, selected, applied, dates, comparable, changing = false;
  let stopped = false, undoControl = null;
  const paused = () => stopped || hc.meta?.module_recovery?.pharmacy?.includes("read_carryover");
  const hint = el("span", "前回からの自動入力は一時停止中です。", "hc-quiet");
  const pausedText = "前回の調剤方法と服用開始日の自動入力は一時停止中です。";
  const manual = el("span", pausedText + "手入力できます。");
  // A proposal is an action, never a new saved prescription kind or draft option.
  const choose = focus => {
    if (!available() || kind.value || !offer?.matches()) return;
    if (!recovery()) {
      selected = offer;
      hide();
      bar.replaceChildren(el("span", "前回の続き（未反映）"));
      kind.value = "regular";
      kind.dispatchEvent(new Event("input", {bubbles: true}));
    }
    if (focus === bar) bar.tabIndex = -1;
    focus.focus({preventScroll: true});
  };
  const option = el("button", "定期（前回の続き）", "text-button rx-continue", {type: "button", onclick: () => choose(kind)});
  const continueHere = el("button", "定期（前回の続き）にする", "text-button", {type: "button", onclick: () => choose(bar)});
  const hide = () => {
    option.remove();
    continueHere.remove();
    offer = null;
  };
  // The restore action belongs to the selected continuation, even when its dates are blank.
  const releaseDates = (withdraw = false) => {
    if (dates) resetStarts(withdraw);
    dates = null;
  };
  const reset = () => {
    hide();
    hint.remove();
    releaseDates();
    selected = applied = null;
    bar.replaceChildren();
  };
  const scope = input => JSON.stringify([input.institution, input.department, input.prescriber, input.issued_on,
    input.lines.map(({one_pack, pack_exclusion, pack_exclusion_note, started_on, ended_on, ...line}) => line),
    input.mixes, input.medication_changes]);
  // Registration includes manual exclusions even when only the dates were adopted.
  const comparisonKey = input => JSON.stringify([input.instructions,
    input.lines.map(line => [line.started_on, line.ended_on, line.pack_exclusion, line.pack_exclusion_note])]);
  const unchanged = item => grid.prep.groups.includes(item.group) && item.key === signature(item.group);
  const signature = g => JSON.stringify([g.kind, g.keys, g.timings, g.label || "", g.note || ""]);
  const sameMark = (row, mark) => row.line.pack_exclusion === mark.pack_exclusion &&
    (row.line.pack_exclusion_note || "") === mark.pack_exclusion_note;
  const retained = () => new Set(applied?.added.filter(unchanged).map(item => item.group));
  const draft = row => {
    if (!applied) return row.line;
    const mark = applied.marks.get(row);
    if (mark && sameMark(row, mark)) return applied.before.get(row);
    if (!applied.packed.has(row)) return row.line;
    const automatic = retained();
    return {...row.line, one_pack: grid.prep.groups.some(g =>
      !automatic.has(g) && g.kind === "one_pack" && g.keys.includes(row.dataset.key)) || null};
  };
  const warn = message => {
    // A linked instruction can prevent removal. Keep the original undo available after correction.
    const warning = el("span", message, "hc-caution");
    if (!applied) bar.replaceChildren(warning);
    else {
      bar.querySelector(".hc-caution")?.remove();
      bar.append(warning);
    }
  };
  const remove = message => {
    const automatic = retained();
    const groups = grid.prep.groups.filter(group => !automatic.has(group));
    if (grid.losesPrepTargets(groups)) {
      warn((paused() ? "自動分を外せません。" : "") + "調剤の指示で参照している組を確認してください。");
      return false;
    }
    const marks = new Map();
    for (const row of grid.rows()) {
      const mark = draft(row);
      if (mark !== row.line) marks.set(row, {one_pack: mark.one_pack, pack_exclusion: mark.pack_exclusion,
        pack_exclusion_note: mark.pack_exclusion_note});
    }
    applied = null;
    if (dates) selected.removed = true;
    else reset();
    changing = true;
    try {rxApplyPrep(grid, {type: "defaults", groups, marks, onApplied: grid.readCarry.keepDates});}
    finally {changing = false;}
    bar.replaceChildren(el("span", message));
    return true;
  };
  // A server refusal can reach an open editor before its next metadata refresh.
  // Keep the evidence until the linked-instruction guard permits withdrawal.
  function recovery() {
    if (!paused() || !route()) {
      hint.remove();
      manual.remove();
      return false;
    }
    const hadDates = dates && grid.rps().some(rp => rp.periodOrigin === "auto");
    if (applied || hadDates) manual.textContent = pausedText + "自動分を外しました。手入力できます。";
    if (offer) hide();
    releaseDates(true);
    if (applied) {
      if (!remove("調剤の自動分を外しました。")) {
        if (!hint.parentNode) note.after(hint);
        if (hadDates) grid.changed();
        return true;
      }
    } else if (selected) {
      reset();
      if (hadDates) grid.changed();
    }
    if (kind.value === "temporary") {
      hint.remove();
      manual.remove();
    } else if (!bar.contains(manual)) {
      note.after(hint);
      bar.replaceChildren(manual);
    }
    return true;
  }
  function stop() {
    stopped = true;
    recovery();
    return applied ? "前回からの自動入力は停止中です。調剤の指示で参照している組を確認してください。" :
      "前回からの自動入力は停止中です。今回の入力を確認してください。";
  }
  function refresh(input) {
    if (changing || recovery() || !offer && !selected) return;
    if (offer && (kind.value || !offer.matches())) hide();
    if (!selected) return;
    const rows = grid.rows().filter(row => row.inputs.drug_name.value.trim());
    const sameCourse = route() && kind.value === "regular" && selected.scope === scope(input()) &&
      selected.rows.length === rows.length && selected.rows.every((row, i) => rows[i] === row);
    if (sameCourse && (!applied || applied.added.every(unchanged) &&
        [...applied.marks].every(([row, mark]) => sameMark(row, mark)))) return;
    if (!sameCourse) releaseDates();
    if (applied) remove("入力が変わったため、調剤の自動分を外しました。");
    else reset();
  }
  // A cleared time stays empty even if the operator later selects continuation.
  // Match the row itself: removing or reordering another drug changes its position.
  const cleared = new WeakMap();
  const packing = group => group.kind === "one_pack" || group.kind === "separate";
  const beforeEdit = (drugs, plan) => {
    // A cell split produces a manual replacement and untouched pieces of the
    // original group. Only the complete original group can be revalidated.
    const keepDates = dates && (plan.type === "cell" || plan.type === "exclude" ||
      plan.type === "group" && packing(plan.values || plan.item)) ? grid.readCarry.beforePacking() : null;
    const split = plan.type === "cell" && applied?.added.some(item => item.group === plan.item && unchanged(item));
    const remnants = split ? plan.groups.filter(group => group !== plan.values && !grid.prep.groups.includes(group)) : [];
    if (plan.type === "exclude" && !plan.remove) {
      for (const item of applied?.added || []) {
        if (item.group.kind === "one_pack" && item.group.keys.includes(plan.row.dataset.key)) remnants.push(item.group);
      }
    }
    const prior = grid.prep.groups.map(group => ({...group, keys: [...group.keys], timings: [...(group.timings || [])]}));
    const excluded = drugs.filter(row => row.line.pack_exclusion);
    return () => {
      keepDates?.();
      if (applied && remnants.length) applied.added = [...applied.added, ...remnants.map(group => ({group, key: signature(group)}))];
      for (const row of drugs) {
        const times = cleared.get(row) || new Set();
        for (const group of prior) {
          if (!packing(group) || !group.keys.includes(row.dataset.key)) continue;
          // Without a time on the group or the row, the operator removed the packing of every time.
          const cells = [group.timings, grid.rpOf(row).values().timings].find(list => list.length) || Object.keys(RX_TIMINGS);
          for (const time of cells) {
            if (!grid.prep.groups.some(g => packing(g) && g.keys.includes(row.dataset.key) &&
                (!g.timings?.length || g.timings.includes(time)))) times.add(time);
          }
        }
        if (excluded.includes(row) && !row.line.pack_exclusion) times.add("*");
        if (times.size) cleared.set(row, times);
      }
    };
  };
  const protectedRows = ({input, rows}) => {
    const result = {};
    for (const [i, line] of input.lines.entries()) {
      const fields = {}, times = {};
      const removed = cleared.get(rows[i]);
      for (const time of removed || []) if (time !== "*") times[time] = "cleared";
      for (const g of input.prep_groups || []) if (g.positions.includes(i + 1)) {
        if (!packing(g)) fields.processing = "manual";
        else if (!g.timings?.length) fields.packing = "manual";
        else for (const time of g.timings) times[time] = "manual";
      }
      if (line.pack_exclusion || line.one_pack === false) fields.packing = "original";
      else if (removed?.has("*")) fields.packing = "cleared";
      else if (Object.keys(times).length) fields.packing ??= times;
      else if (line.one_pack) fields.packing ??= "original";
      if (fields.packing) fields.pack_exclusion = typeof fields.packing === "string" ? fields.packing :
        Object.values(times).includes("manual") ? "manual" : "cleared";
      if (Object.keys(fields).length) result[i + 1] = fields;
    }
    return result;
  };
  // A draft keeps the empty cell, not the decision to empty it. Read what
  // the next comparison would protect, after any undo or manual replacement.
  const removed = read => {
    if (!comparable || !route() || paused() || kind.value === "temporary") return false;
    const rows = grid.rows().filter(row => row.inputs.drug_name.value.trim());
    if (!rows.some(row => cleared.get(row)?.size)) return false;
    const input = read();
    return comparable === scope(input) && Object.values(protectedRows({input, rows})).some(({packing}) =>
      packing === "cleared" || Object.values(packing || {}).includes("cleared"));
  };
  function showExceptions({input}, result) {
    const reasons = {
      group_member_missing: "前回の薬が一部ない", group_member_added: "同じ時点に薬が追加",
      group_days_mismatch: "薬の日数が異なる", same_name_different_strength: "同名で規格が異なる",
      onetime_or_period_limited_excluded: "前回だけの指示", ambiguous_previous_match: "前回の対応薬が複数",
      unread_or_unknown: "用量・用法を確認", split_origin_ambiguous: "剤の分け方を確認",
    };
    const rows = new Set();
    const add = (item, reason) => {
      const line = input.lines[item.position - 1];
      const name = line ? "薬" + item.position + " " + line.drug_name :
        item.previous_group_no ? "前回の組" + item.previous_group_no : "処方全体";
      rows.add([name, RX_TIMINGS[item.timing], reason].filter(Boolean).join("　"));
    };
    for (const row of result.conflicts || []) add(row, row.current_origin === "cleared" ? "消去済み" : "今回の指示を優先");
    for (const row of [...result.comparisons || [], ...result.holds || []]) {
      if (row.reason !== "initial_no_previous") add(row, reasons[row.reason] || "対応を確認");
    }
    for (const row of result.proposals.processing_candidates || []) add(row, (RX_PREP_KINDS[row.kind] || "加工") + "は今回の指示を確認");
    if (rows.size) bar.append(el("details", null, "", el("summary", "引き継がない内容 " + rows.size + "件"),
      ...[...rows].map(text => el("p", text))));
  }
  function apply(submission, request, result) {
    const {rows} = submission, {prep_groups, pack_exclusions} = result.proposals;
    const groups = [...grid.prep.groups], added = [], marks = new Map(), before = new Map(), packed = new Set();
    const slots = new Map();
    const adopted = {prep_groups: [], pack_exclusions: [], processing_candidates: []};
    for (const item of prep_groups) {
      const {kind, positions, timings} = item;
      if (!["one_pack", "separate"].includes(kind) || !positions.length || !timings.length ||
          positions.some(n => {
            const known = request.protected[n]?.packing;
            return !Number.isSafeInteger(n) || !rows[n - 1] || typeof known === "string" || timings.some(t => known?.[t]);
          }) ||
          timings.some(t => !Object.hasOwn(RX_TIMINGS, t))) return false;
      const key = JSON.stringify([kind, positions, item.previous_group_no]);
      if (!slots.has(key)) slots.set(key, {kind, keys: positions.map(n => rows[n - 1].dataset.key), timings: []});
      slots.get(key).timings.push(...timings);
      if (kind === "one_pack") for (const n of positions) packed.add(rows[n - 1]);
      adopted.prep_groups.push(item);
    }
    for (const group of slots.values()) {
      groups.push(group);
      added.push({group, key: signature(group)});
    }
    for (const item of pack_exclusions) {
      const row = rows[item.position - 1];
      if (!row || request.protected[item.position]?.pack_exclusion || row.line.pack_exclusion ||
          !Object.hasOwn(RX_PACK_EXCLUSIONS, item.pack_exclusion) || packed.has(row)) return false;
      before.set(row, {...row.line});
      marks.set(row, {one_pack: null, pack_exclusion: item.pack_exclusion, pack_exclusion_note: item.pack_exclusion_note || ""});
      adopted.pack_exclusions.push(item);
    }
    if ((!added.length && !marks.size) || groups.length > 20 || grid.losesPrepTargets(groups)) return false;
    const source = request.previous;
    applied = {added, marks, before, packed, key: comparisonKey(submission.input), request: {...request, adopted, candidate_digest: result.candidate_digest}};
    changing = true;
    try {rxApplyPrep(grid, {type: "defaults", groups, marks});}
    finally {changing = false;}
    const summary = [...added.map(({group}) => group.timings.map(t => RX_TIMINGS[t]).join("・") + " " + RX_PREP_KINDS[group.kind] + group.keys.length + "薬"),
      ...(marks.size ? ["包外" + marks.size + "薬"] : [])].join("・");
    const undo = undoControl = el("button", "調剤の自動分を外す", "text-button", {type: "button", onclick: () => {
      if (!available() || !bar.contains(undo) || !applied || !remove("調剤の自動分を外しました。")) return;
      bar.tabIndex = -1;
      bar.focus();
    }});
    bar.replaceChildren(el("span", "前回第" + source.version + "版から　" + summary), undo);
    if (grid.draftRestored) bar.append(el("span", "下書きに戻す前に外した調剤方法も入ることがあります。原本で確認してください。", "state-note"));
    return true;
  }
  function withoutAutomaticExclusions({input, rows}, used) {
    if (!used?.marks.size) return input;
    return {...input, lines: input.lines.map((line, i) => {
      const row = rows[i], before = used.before.get(row);
      return before && sameMark(row, used.marks.get(row)) ?
        {...line, pack_exclusion: before.pack_exclusion || "", pack_exclusion_note: before.pack_exclusion_note || ""} : line;
    })};
  }
  function verifyGroups(result, adopted) {
    if (!result?.candidate_digest || !Object.entries(adopted).every(([key, items]) => items.every(item =>
        result.proposals?.[key]?.some(candidate => rxEqual(candidate, item))))) {
      throw new Error("前回の調剤方法が変わりました。調剤の自動分を外して確認してください。");
    }
  }
  const periodProbe = submission => rxPeriodProbe(submission, withoutAutomaticExclusions(submission, applied));
  async function renew(submission, inspect, active) {
    const evidence = submission.periods;
    if (!evidence?.read_carryover) return;
    const used = applied || dates;
    if (!used) return;
    if (paused()) throw new Error(stop());
    const {probe, automatic, adopted, basis, options} = periodProbe(submission);
    const key = comparisonKey(probe.input);
    if (used.key === key) return;
    const data = await inspect(probe, options);
    const result = data?.read_carryover;
    if (!active() || !submission.matches() || used !== (applied || dates)) throw new Error("入力が変わりました。もう一度確認してください。");
    if (result?.disabled || paused()) throw new Error(stop());
    verifyGroups(result, adopted);
    for (const [position, previous] of automatic) {
      if (!result.continuation?.some(item => item.position === position && item.previous_position === previous && item.eligible)) {
        throw new Error("前回の開始日を照合できません。開始日を確認してください。");
      }
    }
    used.key = key;
    evidence.read_carryover = used.request = {...basis, adopted, candidate_digest: result.candidate_digest};
  }
  async function compare(submission, data, inspect, active, applyStarts) {
    const {input, rows, matches} = submission;
    const restore = selected?.restore && applyStarts;
    if (!route() || !active() || !matches() || recovery()) return false;
    if (!restore && (applied || selected?.removed) || submission.periods?.carryover || !submission.periods ||
        input.prescription_kind && !selected || !input.issued_on || !rows.length) return false;
    if (!data?.previous || data.comparison_state !== "ok") {
      comparable = null;
      if (selected) warn("前回と照合できません。今回の処方を確認してください。");
      return false;
    }
    const {prescription_id, version} = data.previous;
    const request = {entry_route: route(), previous: {prescription_id, version}, protected: applied?.request.protected || protectedRows(submission)};
    if (selected && !rxEqual(selected.previous, request.previous)) {
      if (applied && !remove("前回の処方が変わりました。")) return false;
      reset();
      bar.replaceChildren(el("span", "前回の処方が変わりました。定期の区分を選び直してください。"));
      return false;
    }
    const probe = {...submission, input: {...withoutAutomaticExclusions(submission, applied), prescription_kind: "regular"}};
    let checked;
    try {checked = await inspect(probe, {read_carryover: {...request, preview: true},
      ...(selected && applyStarts && {regular_starts: true})});}
    catch (error) {
      if (error.fields?.includes("read_carryover.disabled")) throw error;
      if (restore && applied) throw new Error("前回の開始日を照合できません。");
      if (selected && active() && matches()) bar.replaceChildren(el("span", "前回と照合できません。今回の内容を入力してください。"));
      return false;
    }
    if (!active() || !matches() || !route() || grid.prepInput || grid.instructionInput || grid.pendingChoice()) return false;
    const result = checked.read_carryover;
    if (result?.disabled || paused()) {
      stop();
      return false;
    }
    if (restore && applied) verifyGroups(result, applied.request.adopted);
    if (!result?.candidate_digest || !result.continuation?.some(row => row.eligible === true) ||
        checked.previous?.prescription_id !== prescription_id || checked.previous?.version !== version) {
      comparable = null;
      if (selected) warn("前回から引き継げる内容がありません。");
      return false;
    }
    if (!selected) {
      if (!kind.value && !offer) {
        offer = {previous: request.previous, rows, scope: scope(input), matches};
        comparable = offer.scope;
        note.after(option);
        bar.replaceChildren(continueHere);
      }
      return false;
    }
    note.textContent = "";
    let packing = false;
    if (restore) selected.restore = false;
    else {
      bar.replaceChildren();
      packing = apply(submission, request, result);
      showExceptions(submission, result);
    }
    // The same booklet can offer dates before the pharmacist pairs the lines.
    // Only the subsequent paired review can supply the registration digest.
    const unpaired = request.entry_route === "techo_qr" && checked.dispensing_link &&
      checked.digest === null && !checked.period_review;
    const starts = checked.regular_starts;
    const reference = request.entry_route === "manual" && starts?.lines?.some(row => row.before_issued_diff > 0);
    if (applyStarts && (starts?.carryover || reference) && (unpaired || checked.period_review?.can_register === true)) {
      const positions = new Map(result.continuation.filter(row => row.eligible === true)
        .map(row => [row.position, row.previous_position]));
      dates = {key: comparisonKey(probe.input), request: {...request, adopted: {}, candidate_digest: result.candidate_digest}};
      if (applyStarts(submission, starts, {...request.previous, positions, manual: request.entry_route === "manual"})) {
        if (unpaired) note.textContent = "登録前に手帳と処方の対応を確認してください。";
        return true;
      }
      dates = null;
    }
    if (!packing && !bar.children.length) bar.append(el("span", "自動で入る調剤方法と開始日はありません。"));
    return packing;
  }
  // Called only by the existing single-step undo after its row, revision and role checks.
  const captureUndo = () => {
    const prior = applied && {...applied, key: null};
    const selection = selected && {...selected}, priorDates = dates;
    const children = [...bar.children];
    const old = grid.rows().map(row => [row, new Set(cleared.get(row))]);
    return () => {
      for (const [row, times] of old) cleared.set(row, times);
      if (!prior && !priorDates || !route() || kind.value !== "regular") return;
      if (prior && !prior.added.every(unchanged)) return;
      selected = selection;
      applied = prior;
      dates = priorDates;
      if (dates) grid.readCarry.keepDates();
      bar.replaceChildren(...children);
    };
  };
  const restoreDates = () => {if (selected) selected.restore = true;};
  return {bar, refresh, compare, draft, retained, reset, renew, periodProbe, beforeEdit, captureUndo, restoreDates, removed, stop, withdrawOffer: hide,
    undoTarget: () => available() && applied && undoControl?.isConnected ? undoControl : null,
    request: auto => applied?.request || (auto ? dates?.request : null)};
}
