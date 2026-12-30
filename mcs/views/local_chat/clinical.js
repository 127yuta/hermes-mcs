"use strict";
// These are registrations with an explicit source. An empty category is different from a recorded check.
const CONDITION_SOURCES = {prescription: "処方箋", doctor_document: "医師の指示・情報提供の文書", patient_family: "本人や家族", mcs_post: "MCS の投稿", other: "その他"};
const ALLERGY_KINDS = {allergy: "アレルギー", side_effect: "副作用"};
const CONDITION_IN_HISTORY = "この病名は既往歴にあります。既往歴の「現在の病名に戻す」で戻せます。";
const CLINICAL_SOURCE = ["source", "情報源（必須）", "select", {"": "情報源を選択", ...CONDITION_SOURCES}];
const CONDITION_FORM = [["name", "病名（必須）"], CLINICAL_SOURCE, ["confirmed_on", "確認日", "date"],
  ["started_on", "開始日", "date"], ["note", "メモ", "textarea"]];
const ALLERGY_FORM = [["kind", "種類（必須）", "select", {"": "種類を選択", ...ALLERGY_KINDS}], ["cause", "原因（必須）"],
  ["symptom", "症状", "textarea"], ["timing", "時期"], CLINICAL_SOURCE, ["confirmed_on", "確認日", "date"], ["note", "メモ", "textarea"]];

// Store sourced conditions here. A reported or suspected diagnosis in the profile stays separate.
function patientConditionsEditor(patient = null) {
  const spec = [...CONDITION_FORM, ["ended_on", "終了日（既往歴）", "date"], ["primary", "主な病名", "checkbox", false]];
  const node = el("fieldset", null, "hc-group initial-conditions", el("legend", "病名・既往歴"));
  const rows = el("div", null, "initial-condition-rows");
  const add = el("button", null, "button", {type: "button"}, icon("plus"), el("span", "病名・疾患名を追加"));
  node.append(rows, add, actionHelp("病名・既往歴", "情報源を選んで登録します。終了日を入れた病名は既往歴になります。現在の病名から1件を「主な病名」に選べます。"));
  const saved = new Map(), existing = patient?.conditions || [];
  const past = existing.filter(row => row.ended_on);
  const previous = existing.find(row => row.primary_flag && !row.ended_on);
  const primaryOrder = new Set();
  let submitted = [];
  const input = (line, key) => line.querySelector(`[name="condition-${key}"]`);
  const problem = (line, key, text) => ({
    input: input(line, key), text, prefix: `病名${[...rows.children].indexOf(line) + 1}　`,
  });
  function renumber() {
    let added = 0;
    for (const line of rows.children) {
      if (saved.has(line)) {
        const row = saved.get(line);
        const name = input(line, "name").value.trim() || row.name;
        const status = input(line, "ended_on").value ? "既往歴" : input(line, "primary").checked ? "主な病名" : "病名";
        line.firstChild.textContent = `${status}　${name}`;
      } else line.firstChild.textContent = `病名 ${++added}`;
    }
    add.disabled = added >= 30;
  }
  function addRow(row, focus = true) {
    const fields = el("fieldset", null, "initial-condition", el("legend", row ? "病名を編集" : ""));
    const line = row ? el("details", null, "saved-condition", el("summary"), fields) : fields;
    if (row) saved.set(line, row);
    for (const item of spec) {
      const wrapper = field(item, item[0] === "primary" ? Boolean(row?.primary_flag) : row?.[item[0]], "condition");
      const control = wrapper.querySelector(`[name="${item[0]}"]`);
      control.name = "condition-" + item[0];
      if (item[0] === "name") control.maxLength = 100;
      if (item[0] === "note") {control.maxLength = 200; control.rows = 1;}
      fields.append(wrapper);
    }
    const primary = input(line, "primary");
    if (primary.checked) primaryOrder.add(line);
    primary.onchange = () => {
      if (!primary.checked) return primaryOrder.clear();
      primaryOrder.delete(line);
      primaryOrder.add(line);
      for (const other of rows.children) if (other !== line) input(other, "primary").checked = false;
    };
    rows.append(line);
    if (row) {
      if (row.primary_flag) input(line, "ended_on").onchange = () => {
        if (input(line, "ended_on").value) primary.checked = false;
      };
      return;
    }
    const drop = el("button", null, "text-button", {type: "button"}, icon("close"), el("span", "外す"));
    drop.onclick = () => {
      const next = line.nextElementSibling;
      primaryOrder.delete(line);
      line.remove();
      // Discarding a draft must also undo its implicit change to the existing primary.
      if (primary.checked) {
        const restore = [...primaryOrder].reverse().find(other => !input(other, "ended_on").value);
        if (restore) input(restore, "primary").checked = true;
      }
      renumber();
      node.dispatchEvent(new Event("change", {bubbles: true}));
      (next ? input(next, "name") : add).focus();
    };
    line.append(drop);
    renumber();
    if (focus) input(line, "name").focus();
  }
  for (const row of existing) if (!row.ended_on) addRow(row);
  if (past.length) node.append(el("details", null, "clinical-history", el("summary", `既往歴　${past.length}件`),
    past.map(row => conditionEntry(patient, row))));
  rows.addEventListener("change", renumber);
  renumber();
  add.onclick = () => addRow(null);
  function collect(form, values) {
    const issues = [], entries = [], names = new Set(past.map(row => row.name));
    let hasPrimary = false;
    submitted = [];
    for (const line of rows.children) {
      const entry = formValues(line, spec, "condition-");
      const original = saved.get(line);
      if (!original && !Object.values(entry).some(value => typeof value === "string" ? value.trim() : value)) continue;
      const name = entry.name.trim();
      if (!name) issues.push(problem(line, "name", "病名を入力してください。"));
      else if (past.some(row => row.name === name)) issues.push(problem(line, "name", CONDITION_IN_HISTORY));
      else if (names.has(name)) issues.push(problem(line, "name", "同じ病名が複数あります。"));
      if (!entry.source) issues.push(problem(line, "source", "情報源を選んでください。"));
      if (entry.started_on && entry.ended_on && entry.started_on > entry.ended_on) {
        issues.push(problem(line, "ended_on", "開始日以降の日付を指定してください。"));
      }
      if (entry.ended_on && entry.primary) issues.push(problem(line, "primary", "既往歴は主な病名に選べません。"));
      if (entry.primary && hasPrimary) issues.push(problem(line, "primary", "主な病名を1件だけ選んでください。"));
      if (entry.primary) hasPrimary = true;
      names.add(name);
      if (original) {
        const changed = Object.entries(entry).filter(([key, value]) =>
          value !== (key === "primary" ? Boolean(original.primary_flag) : original[key] ?? ""));
        if (!changed.length) continue;
        entries.push({condition_id: original.condition_id, expected_version: original.version, ...Object.fromEntries(changed)});
      } else entries.push(entry);
      submitted.push(line);
    }
    if (entries.length > 30) issues.push(problem(submitted[30], "name", "病名は一度に30件まで変更できます。"));
    if (entries.length) values[patient ? "condition_changes" : "initial_conditions"] = entries;
    return issues;
  }
  function problems(error) {
    const line = submitted[error.batchIndex - 1];
    if (!line) return [];
    return spec.filter(([key]) => error.fields?.includes((patient ? "condition_" : "initial_condition_") + key))
      .map(([key, title]) => problem(line, key, recordIssueText(error, key, input(line, key), title)));
  }
  function review(values) {
    const changes = values.condition_changes || [];
    const ending = changes.filter(row => row.condition_id && row.ended_on);
    const switchPrimary = changes.some(row => Object.hasOwn(row, "primary") && (row.condition_id || row.primary));
    if (!patient || !ending.length && !switchPrimary) return true;
    const fields = [patientRef(patient)];
    const nameOf = row => row.name || existing.find(entry => entry.condition_id === row.condition_id)?.name;
    if (switchPrimary) {
      const next = changes.find(row => row.primary);
      fields.push(["変更前の主な病名", previous?.name || "指定なし"], ["変更後の主な病名", next ? nameOf(next) : "指定なし"]);
    }
    for (const row of ending) fields.push(["既往歴へ移す", `${nameOf(row)}　${row.ended_on} 終了`]);
    return reviewAction({title: "病名の変更を確認", fields, accept: "変更を保存"});
  }
  // Compare a sourced condition as a unit. A name must never inherit another edit's source or dates.
  const fromRecord = row => Object.fromEntries(spec.map(([key]) =>
    [key, key === "primary" ? Boolean(row.primary_flag) : row[key] ?? ""]));
  function differences(latest, fields, before, stored, draft) {
    const additions = [], closed = [];
    const describe = entry => [entry.name, CONDITION_SOURCES[entry.source],
      entry.confirmed_on && `確認 ${entry.confirmed_on}`, entry.started_on && `開始 ${entry.started_on}`,
      entry.ended_on && `終了 ${entry.ended_on}`, entry.primary && "主な病名", entry.note].filter(Boolean).join("　");
    for (const line of rows.children) {
      const entry = formValues(line, spec, "condition-"), row = saved.get(line);
      if (!row) {
        if (!Object.values(entry).some(Boolean)) continue;
        if (!latest.some(item => JSON.stringify(fromRecord(item)) === JSON.stringify(entry))) additions.push(entry);
        continue;
      }
      const fresh = latest.find(item => item.condition_id === row.condition_id);
      if (!fresh || fresh.version < row.version) throw new Error("invalid condition");
      const key = "condition-" + row.condition_id;
      if (fresh.ended_on) {
        if (JSON.stringify(entry) !== JSON.stringify(fromRecord(row))) closed.push(describe(entry));
        continue;
      }
      fields.push([key, "病名　" + row.name, describe]);
      before[key] = fromRecord(row);
      stored[key] = fromRecord(fresh);
      draft[key] = entry;
    }
    return {additions, closed};
  }
  function restore(values, additions) {
    const fill = (line, entry) => {
      for (const [key, value] of Object.entries(entry)) input(line, key)[key === "primary" ? "checked" : "value"] = value;
    };
    for (const [line, row] of saved) {
      const entry = values["condition-" + row.condition_id];
      if (entry) fill(line, entry);
    }
    for (const entry of additions) {
      addRow(null, false);
      fill(rows.lastElementChild, entry);
    }
    // Restoring a conflict choice sets checked without firing change. Discarding
    // the next temporary row must restore this choice, including an explicit clear.
    const chosen = [...rows.children].filter(line => input(line, "primary").checked);
    if (!chosen.length || chosen.some(line => saved.has(line))) primaryOrder.clear();
    for (const line of chosen) primaryOrder.add(line);
    renumber();
    draft.value = snapshot();
  }
  // Dynamic additions must not change the positions of the other patient fields.
  // Keep saved rows attached to their exact IDs and versions, never to an added row.
  rows.dataset.noDraft = "true";
  const draft = el("input", null, "", {type: "hidden", name: "condition-rows"});
  draft.dataset.draftRows = "true";
  node.append(draft);
  const originals = [...saved.values()];
  const snapshot = () => JSON.stringify([...rows.children].map(line => {
    const row = saved.get(line);
    const entry = formValues(line, spec, "condition-");
    const same = row && JSON.stringify(entry) === JSON.stringify(fromRecord(row));
    return [row?.condition_id ?? null, row?.version ?? null, same ? null : entry];
  }));
  draft.value = snapshot();
  function decode(text) {
    let list;
    try {list = JSON.parse(text);} catch {return null;}
    if (!Array.isArray(list) || list.length < originals.length || list.length > originals.length + 30) return null;
    const values = {}, additions = [];
    let primary = false;
    for (const [i, tuple] of list.entries()) {
      if (!Array.isArray(tuple) || tuple.length !== 3) return null;
      const [id, version, entry] = tuple, row = originals[i];
      if (id !== (row?.condition_id ?? null) || version !== (row?.version ?? null)) return null;
      if (entry === null && row) {
        if (row.primary_flag && primary) return null;
        if (row.primary_flag) primary = true;
        values["condition-" + id] = fromRecord(row);
        continue;
      }
      if (!entry || typeof entry !== "object" || Object.keys(entry).length !== spec.length ||
          spec.some(([key]) => typeof entry[key] !== (key === "primary" ? "boolean" : "string")) ||
          (entry.source && !Object.hasOwn(CONDITION_SOURCES, entry.source)) ||
          entry.name.length > 100 || entry.note.length > 200 || (entry.primary && primary)) return null;
      for (const key of ["started_on", "confirmed_on", "ended_on"]) {
        if (!entry[key]) continue;
        const date = dayOf(entry[key]);
        if (!Number.isFinite(date.getTime()) || date.toISOString().slice(0, 10) !== entry[key]) return null;
      }
      if (entry.primary) primary = true;
      if (row) values["condition-" + id] = entry;
      else additions.push(entry);
    }
    return {values, additions};
  }
  draft.draftAccept = text => Boolean(decode(text));
  function sync(event) {
    if (event.target !== draft) draft.value = snapshot();
  }
  for (const type of ["input", "change"]) node.addEventListener(type, sync);
  draft.addEventListener("input", event => {
    if (!event.draftRestored) return;
    const next = decode(draft.value);
    if (!next) return;
    for (const line of [...rows.children]) if (!saved.has(line)) {
      primaryOrder.delete(line);
      line.remove();
    }
    restore(next.values, next.additions);
  });
  return {node, collect, problems, review, differences, restore};
}

// The one judgement behind every allergy display: registered, checked with nothing found, or no check on file.
// Allergies that were not read (no items) say nothing here; the caller tells a failed read apart.
function allergyStates(allergies) {
  if (!Array.isArray(allergies?.items)) return [];
  return Object.entries(ALLERGY_KINDS).map(([kind, label]) => {
    const rows = allergies.items.filter(row => row.kind === kind), marker = allergies.none?.[kind];
    const state = rows.length ? "registered" : marker ? "none" : "unchecked";
    const values = rows.length ? rows.map(row => [row.cause, row.symptom].filter(Boolean).join("："))
      : [marker ? `確認してなし（${dayLabel(marker.confirmed_on)}確認）` : "確認の記録なし"];
    return {kind, label, state, values, cls: rows.length ? "hc-caution" : "hc-quiet"};
  });
}
const allergyRegistered = allergies => allergyStates(allergies).some(row => row.state === "registered");
const allergyLines = allergies => allergyStates(allergies).flatMap(row => row.values.map(value => `${row.label}：${value}`));
// The patient sheet and visit cards can share a single label only when
// neither kind has any record. Keep the two kinds separate everywhere else.
function allergySummaryRows(allergies) {
  const states = allergyStates(allergies);
  if (states.length && states.every(row => row.state === "unchecked")) {
    return [[states.map(row => row.label).join("・"), states[0].values[0]]];
  }
  return states.map(row => [row.label, row.values.join("\n")]);
}
function allergyNotice(allergies, cls = "hc-caution", quiet = "hc-quiet") {
  if (!Array.isArray(allergies?.items)) return null;
  if (allergyRegistered(allergies)) return el("p", allergyLines(allergies).join("　／　"), cls);
  return el("p", allergySummaryRows(allergies).map(row => row.join("：")).join("　／　"), quiet);
}

// Keep the safety band on this patient and discard older reads after a copy or a clinical update.
function prescriptionAllergies(patientId, initial, onPatient, onReload) {
  const notice = el("div", null, "rx-allergies", {role: "status"});
  const state = {turn: 0}, reads = sectionRuntime(state, "turn");
  let reading = null;
  const load = async (current = () => true, deadline = null) => {
    onReload?.();
    const read = reads.begin();
    reading = state.turn;
    notice.ready = false;
    notice.replaceChildren(el("span", "アレルギー・副作用歴を確認しています。", "hc-quiet"));
    const signal = deadline && read.signal && AbortSignal.any ?
      AbortSignal.any([read.signal, deadline]) : deadline || read.signal;
    const data = await api("hc/patient", {patient: patientId}, {signal}).catch(() => null);
    if (!read.current()) return;
    // A cancelled copy may still own the last read. Retire its loading state
    // without replacing a newer return check or accepting the discarded reply.
    if (!current()) return notice.clear(true);
    notice.updatePatient(data?.patient);
    return data?.patient;
  };
  notice.reload = load;
  notice.readVersion = () => reading === state.turn ? null : state.turn;
  notice.updatePatient = patient => {
    if (patient?.patient_id !== patientId) {
      notice.updateFor(patientId, undefined);
      return;
    }
    if (onPatient?.(patient) === false) {
      reads.cancel();
      notice.ready = false;
      notice.replaceChildren(el("span", "患者の情報が変わりました。台帳の表示を更新してください。", "state-note"));
      return;
    }
    notice.updateFor(patientId, patient.allergies ?? undefined);
  };
  notice.clear = (offerReload = false) => {
    reads.cancel();
    notice.ready = false;
    notice.replaceChildren();
    if (offerReload) notice.append(el("button", "患者情報の表示を更新する", "text-button rx-reload-person",
      {type: "button", onclick: () => load()}));
  };
  notice.updateFor = (id, allergies) => {
    if (patientId !== id) return;
    notice.clear();
    if (allergies === null) {
      notice.replaceChildren(el("span", "アレルギー・副作用歴を更新しています。", "hc-quiet"));
      return;
    }
    if (!Array.isArray(allergies?.items)) {
      notice.replaceChildren(el("span", "アレルギー・副作用歴を読み込めませんでした。", "state-note"),
        el("button", "更新する", "text-button", {type: "button", onclick: () => load()}));
      return;
    }
    notice.ready = true;
    const states = allergyStates(allergies);
    if (states.every(row => row.state === "unchecked")) {
      notice.replaceChildren(allergyNotice(allergies));
      return;
    }
    notice.replaceChildren(...states.map(row =>
      el("p", row.values.map(value => `${row.label}：${value}`).join("\n"), row.cls)));
  };
  if (Array.isArray(initial?.items)) notice.updateFor(patientId, initial);
  else load();
  return notice;
}

function clinicalFacts(row, pairs = []) {
  return kv([...pairs, ["情報源", CONDITION_SOURCES[row.source] || row.source || "未記入"],
    ["確認日", row.confirmed_on && longDay(row.confirmed_on)], ["メモ", row.note]]);
}
function conditionEntry(patient, row, primary, reload) {
  const entry = el("article", null, "clinical-entry"), title = el("h4", row.name);
  if (row.primary_flag) title.prepend(chip("主な病名", "info"));
  const facts = clinicalFacts(row, [["開始日", row.started_on && longDay(row.started_on)], ["終了日", row.ended_on && longDay(row.ended_on)]]);
  entry.append(title, facts);
  if (row.ended_on) {
    // One row per name: a condition that came back is this row reopened, its history kept in the audit.
    if (!reload) return entry;
    const actions = recordActions(`${row.name}の操作`, reload);
    const reopen = el("button", "現在の病名に戻す", "text-button", {type: "button"});
    reopen.onclick = () => actions.submit({
      op: "condition.update", body: {id: row.condition_id, expected_version: row.version, values: {ended_on: ""}},
      review: {title: "現在の病名に戻しますか", fields: [patientRef(patient), ["病名", row.name],
        ["終了日", longDay(row.ended_on)], ["情報源", CONDITION_SOURCES[row.source]]],
        description: "終了日を消して現在の病名に戻します。終了日を記録したことは変更の履歴に残ります。", accept: "現在の病名に戻す"},
      saved: "現在の病名に戻しました。",
    });
    actions.controls.append(reopen);
    entry.append(actions.box);
    return entry;
  }
  const actions = recordActions(`${row.name}の操作`, reload);
  const edit = adder("編集", () => recordForm("condition", CONDITION_FORM, row, reload));
  const mark = el("button", row.primary_flag ? "主な病名から外す" : "主な病名にする", "button", {type: "button"});
  const end = el("button", "終了日を記録", "text-button", {type: "button"});
  mark.onclick = () => actions.submit({
    op: "condition.set-primary",
    body: {patient: patient.patient_id, id: row.primary_flag ? "" : row.condition_id, expected_version: row.version,
      expected_primary: primary ? {id: primary.condition_id, version: primary.version} : {}},
    review: {title: "主な病名を変更しますか", fields: [patientRef(patient),
      ["変更前", primary?.name || "指定なし"], ["変更後", row.primary_flag ? "指定なし" : row.name]],
      description: "訪問カードに表示する主な病名を変更します。登録済みの病名と履歴は残ります。", accept: "変更を保存"},
    saved: "主な病名の指定を変更しました。",
  });
  end.onclick = () => {
    const date = reviewDate("終了日", siteToday(), {min: row.started_on});
    actions.submit({
      op: "condition.end", body: ended_on => ({id: row.condition_id, expected_version: row.version, ended_on}),
      review: {title: "既往歴に移しますか", fields: [patientRef(patient), ["病名", row.name],
        ["開始日", row.started_on && longDay(row.started_on)], ["情報源", CONDITION_SOURCES[row.source]]],
        controls: [date.node], collect: () => date.input.value,
        description: row.primary_flag ? "主な病名の指定も外れます。記録は既往歴に残ります。" : "記録は既往歴に残ります。",
        accept: "終了日を記録"},
      saved: "終了日を記録し、既往歴に移しました。",
    });
  };
  actions.controls.append(edit.button, mark, end);
  entry.append(actions.box, edit.area);
  return entry;
}
function renderConditions(patient, conditions, reload) {
  const active = conditions.filter(row => !row.ended_on), history = conditions.filter(row => row.ended_on);
  const primary = active.find(row => row.primary_flag);
  const rows = active.map(row => conditionEntry(patient, row, primary, reload));
  if (!rows.length) rows.push(el("p", "現在の病名は未登録です。", "hc-quiet"));
  if (history.length) rows.push(el("details", null, "clinical-history", el("summary", `既往歴　${history.length}件`),
    history.map(row => conditionEntry(patient, row, primary, reload))));
  return rows;
}

const reviewedMarker = marker => marker ? {confirmed_on: marker.confirmed_on, note: marker.note || ""} : {};

function allergyEntry(patient, row, reload) {
  const label = ALLERGY_KINDS[row.kind];
  const entry = el("article", null, "clinical-entry", el("h5", row.cause),
    clinicalFacts(row, [["症状", row.symptom], ["時期", row.timing]]));
  const actions = recordActions(`${label}の記録の操作`, reload);
  const edit = adder("編集", () => {
    const form = recordForm("allergy", ALLERGY_FORM, row, reload);
    const kind = form.querySelector('[name="kind"]');
    kind.disabled = true;
    kind.parentNode.append(el("small", "登録後は種類を変更できません。", "hc-quiet"));
    return form;
  });
  const end = el("button", "登録を終了", "text-button", {type: "button"});
  end.onclick = () => actions.submit({
    op: "allergy.end", body: {id: row.allergy_id, expected_version: row.version},
    review: {title: `${label}の登録を終了しますか`, fields: [patientRef(patient),
      ["原因", row.cause], ["症状", row.symptom], ["情報源", CONDITION_SOURCES[row.source]]],
      description: "この記録は訪問や記録の画面から外れます。履歴は残り、「確認してなし」にはなりません。", accept: "登録を終了"},
    saved: `${label}の登録を終了しました。`,
  });
  actions.controls.append(edit.button, end);
  entry.append(actions.box, edit.area);
  return entry;
}
function allergyCheck(patient, kind, marker, reload) {
  const label = ALLERGY_KINDS[kind], actions = recordActions(`${label}の確認`, reload);
  const button = el("button", marker ? "確認日とメモを更新" : "「確認してなし」を記録", "button", {type: "button"});
  button.onclick = () => {
    const date = reviewDate("確認日", siteToday());
    const note = el("textarea", null, "", {rows: 2, maxLength: 200, autocomplete: "off"});
    note.value = marker?.note || "";
    actions.submit({
      op: "allergy.none",
      body: values => ({patient: patient.patient_id, kind, ...values, expected_none: reviewedMarker(marker)}),
      review: {title: `${label}の確認結果を記録しますか`, fields: [patientRef(patient),
        ["確認結果", `${label}：確認してなし`], ["前回の確認日", marker && longDay(marker.confirmed_on)]],
        description: `${label}がないことを実際に確かめた場合だけ記録してください。`,
        controls: [date.node, reviewField("メモ（任意）", note, "200文字以内")], accept: "確認結果を記録",
        collect: () => ({confirmed_on: date.input.value, note: note.value})},
      saved: `${label}の確認結果を記録しました。`,
    });
  };
  actions.controls.append(button);
  return actions.box;
}
function renderAllergies(patient, allergies, reload) {
  return Object.entries(ALLERGY_KINDS).map(([kind, label]) => {
    const rows = allergies.items.filter(row => row.kind === kind), marker = allergies.none?.[kind];
    const title = el("h4", label), group = el("section", null, "allergy-group", title);
    if (rows.length) {
      title.append(chip(`登録 ${rows.length}件`, "warn"));
      group.append(...rows.map(row => allergyEntry(patient, row, reload)));
    } else {
      title.append(chip(marker ? "確認してなし" : "確認の記録なし", "muted"));
      if (marker) group.append(kv([["確認日", longDay(marker.confirmed_on)], ["メモ", marker.note]]));
      group.append(allergyCheck(patient, kind, marker, reload));
    }
    return group;
  });
}
// Keep dirty groups mounted so a refresh of the other kind cannot blur or reset a draft.
function refreshAllergyGroups(body, patient, state, reload, problem) {
  const fresh = state && renderAllergies(patient, state, reload);
  const labels = Object.values(ALLERGY_KINDS);
  const groups = Array.from(body.children);
  groups.forEach((group, index) => {
    if (preserveEditors(group, reload, labels[index], !fresh)) return;
    group.replaceChildren(...(fresh ? Array.from(fresh[index].children) : [el("h4", labels[index]), problem()]));
  });
}
function newAllergy(patient, currentMarkers, saved, refresh) {
  return recordForm("allergy", ALLERGY_FORM, null, saved, {
    fixed: {patient_id: patient.patient_id},
    prepare: async values => {
      const marker = currentMarkers()?.[values.kind];
      if (marker && !await reviewAction({title: `${ALLERGY_KINDS[values.kind]}を登録しますか`,
        fields: [patientRef(patient), ["現在の記録", `確認してなし（${longDay(marker.confirmed_on)}）`],
          ["前回のメモ", marker.note], ["登録する原因", values.cause], ["情報源", CONDITION_SOURCES[values.source]]],
        description: "「確認してなし」の表示が外れ、登録する内容が訪問や記録の画面に表示されます。", accept: "登録する"})) return null;
      return {expected_none: reviewedMarker(marker)};
    },
    onConflict: refresh,
  });
}

function clinicalSections(patient, current) {
  const id = patient.patient_id;
  return [
    patientRecordSection(patient, current, {key: "conditions", title: "病名", label: "＋ 病名を登録する",
      render: renderConditions,
      makeForm: saved => recordForm("condition", CONDITION_FORM, null, saved, {fixed: {patient_id: id}})}),
    patientRecordSection(patient, current, {key: "allergies", title: "アレルギー・副作用歴", label: "＋ アレルギー・副作用歴を登録する",
      rows: state => state?.items, render: renderAllergies, refreshGroups: refreshAllergyGroups,
      makeForm: (saved, state, reload) => newAllergy(patient, () => state()?.none, saved, reload),
      notify: (body, state, fresh) => {
        for (const notice of body.closest(".hc-register")?.querySelectorAll(".rx-allergies") || []) {
          if (fresh) notice.updatePatient(fresh);
          else notice.updateFor(id, state);
        }
      }}),
  ];
}
