"use strict";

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
  const packaging = new Set(groups.filter(g => g.kind !== "crush").flatMap(g => g.keys));
  const processing = new Set(groups.filter(g => g.kind === "crush").flatMap(g => g.keys));
  for (const [row, mark] of marks) {
    if (mark.pack_exclusion) packaging.add(row.dataset.key);
    else if (!packaging.has(row.dataset.key)) marks.delete(row);
  }
  for (const group of grid.prep?.groups || []) {
    const affected = group.kind === "crush" ? processing : packaging;
    const keys = group.keys.filter(key => !affected.has(key));
    if (keys.length) groups.push({...group, keys});
  }
  if (!rows.length) return {error: "薬を入力してから入れてください。"};
  if (groups.length > 20 || groups.some(g => [...(g.note || "")].length > 100)) {
    return {error: "調剤グループを20組以内、各指示を100字以内に直してから入れてください。"};
  }
  return {type: "defaults", groups, marks, warnings, partial};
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

function rxDefaultBar(grid, patientId, issued, {active, edits, scope, identity, waitForRelease, invalidateOutlook}) {
  grid.prepDifferences = plan => rxDefaultDifferences(grid, plan);
  const bar = el("div", null, "rx-default-bar", {role: "status"});
  const action = (label, onclick) => el("button", label, "button", {type: "button", onclick});
  const enter = action("いつもの調剤方法を入れる", () => bar.apply());
  const protectedState = () => JSON.stringify([grid.prep.groups, grid.prep.mixes, grid.collectInstructions?.(),
    grid.rows().filter(row => row.line.one_pack || row.line.pack_exclusion || row.line.pack_exclusion_note)
      .map(row => [row.dataset.key, grid.mixMember(row), row.line.one_pack, row.line.pack_exclusion, row.line.pack_exclusion_note])]);
  const rowState = () => JSON.stringify([grid.collect(), grid.rows().map(row => row.dataset.key), protectedState()]);
  const snapshot = () => issued.value + rowState();
  let generation = 0, original = protectedState(), items = null, last, fromDo = false, applied = null;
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
    if (original !== protectedState()) return {message: "今回の調剤方法を変更したため、入力を残しています。個別に確認してください。"};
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
  bar.refresh = () => {
    if (applied) {
      const note = applied.day !== issued.value ? "処方日が変わりました。適用した版を確認してください。" : "";
      bar.review = [note, applied.summary].filter(Boolean).join("　");
      applied.label.textContent = bar.review;
      return;
    }
    if (!items) return;
    const key = snapshot();
    if (key === last) return;
    last = key;
    const {message, fields} = compare();
    offer(message, fields);
  };
  bar.invalidate = () => {
    generation++;
    applied = items = null;
    bar.review = "";
    offer("");
  };
  const read = async apply => {
    invalidateOutlook();
    const turn = ++generation, {current: inScope, visible, writable} = scope(), version = edits(), before = snapshot();
    const current = () => turn === generation && bar.isConnected && inScope() && writable();
    const unchanged = () => current() && visible() && active() && version === edits() && before === snapshot() &&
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
      const accepted = await reviewAction({title: "調剤方法の変更を確認", accept: "この内容を入れる",
        fields: [identity(), ["患者既定の変更日", item.effective_on], ...fields, ...plan.warnings.map(w => ["確認", w])],
        description: "今回の処方だけに反映します。患者の設定は変わりません。"});
      if (!current() || !accepted) return;
      if (!unchanged()) return offer("入力が変わったため、いつもの調剤方法は入れていません。");
      const prior = rxCurrentPrep(grid);
      items = null;
      rxApplyPrep(grid, plan);
      const state = rowState();
      bar.review = ["いつもの調剤方法（" + item.effective_on + "の版）を入れました。", ...plan.warnings].join("　");
      applied = {day: issued.value, summary: bar.review, label: el("span", bar.review)};
      bar.replaceChildren(applied.label, action("前回の調剤方法に戻す", () => {
        if (!current() || !visible() || !active()) return;
        if (grid.prepInput || grid.instructionInput || grid.pendingChoice()) {
          applied.label.textContent = "編集中の内容を反映するか、編集を閉じてから戻してください。";
          return;
        }
        if (state !== rowState()) {
          bar.replaceChildren(el("span", "薬の行や調剤の入力が変わったため、元に戻せません。調剤の欄を確認してください。")); return;
        }
        applied = null;
        rxApplyPrep(grid, prior);
        bar.review = "";
        offer("入れる前の調剤方法に戻しました。");
        enter.focus();
      }));
      bar.querySelector("button").focus();
    } catch {
      await waitForRelease();
      if (current()) {items = null; offer("いつもの調剤方法を読めませんでした。もう一度お試しください。");}
    }
  };
  bar.previous = () => {
    fromDo = true;
    original = protectedState();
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
