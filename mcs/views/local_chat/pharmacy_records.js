"use strict";
// One visit, one clinical record. A visit may be rescheduled independently of its record.
const PHARMACY_RECORD_GROUPS = [
  ["患者ごとの確認", [["patient_specific", "患者個別の確認結果"], ["condition_change", "体調の変化"],
    ["adverse_event", "薬物有害事象の有無", {"": "未記入", yes: "あり", no: "なし", unknown: "確かめられなかった"}], ["points", "今後の留意点"]]],
  ["服薬の状況", [["adherence", "服用の状況"], ["storage", "保管の状況"], ["leftover", "残薬"],
    ["leftover_adjustment", "残薬の調整の要否", {"": "未記入", needed: "要る", not_needed: "要らない"}]]],
  ["併用と支援", [["concurrent", "併用している薬・食品"], ["interactions", "相互作用の確認"], ["support", "服用の支援"]]],
  ["指導と連絡", [["guidance", "指導の内容"], ["consultation", "相談・連絡"],
    ["contact_physician", "医師への連絡・提案"], ["contact_team", "ケアマネジャー・他職種への連絡"]]],
];
const PHARMACY_RECORD_FIELDS = PHARMACY_RECORD_GROUPS.flatMap(([, items]) => items);
function pharmacyRecordContents(record) {
  const pairs = PHARMACY_RECORD_FIELDS.map(([name, title, options]) => {
    if (options) return [title, options[record[name]] ?? options[""]];
    const none = name === "leftover" && record.leftover_none;
    return [title, none ? ["残薬なし", record.leftover].filter(Boolean).join("　") : record[name]];
  }).filter(([, value]) => value?.trim());
  const area = el("div", null, "pharmacy-record-text");
  area.append(pairs.length ? kv(pairs) : el("p", "記入された項目はありません。", "hc-quiet"));
  return area;
}
function recordVisitLabel(visit) {
  return [visitWhen(visit), kindLabel(visit.visit_kind || visit.kind), VISIT_STATUS[visit.visit_status || visit.status],
    visitActualText(visit), visit.staff_name || "担当未定", `訪問番号 ${visit.visit_id}`].filter(Boolean).join(" ・ ");
}
function recordOverview(patientId, visit, record = null) {
  const pairs = [rxPatient(patientId), ["訪問", recordVisitLabel(visit)]];
  if (record) pairs.push(["記録", `記録ID ${record.record_id} ・ 第${record.version}版`]);
  return pairs;
}

// Keep the target fixed while typing. Changing it discards a draft only after a separate decision.
function chooseRecordVisit(patientId, data, reload, target = null) {
  const root = el("div", null, "note-encounter");
  const date = el("input", null, "", {type: "date", name: "visit_date"});
  const byDate = el("button", "日付で絞る", "button", {type: "button"});
  const reset = el("button", "全期間", "text-button", {type: "button"});
  const tools = el("div", null, "hc-inline visit-choice-filter", reviewField("訪問日", date), byDate, reset);
  const area = el("div", null, "visit-choice-results");
  const picker = el("select", null, "", {name: "visit_id"}), state = el("p", null, "hc-quiet", {role: "status"});
  const more = el("button", "以前の訪問を表示", "text-button", {type: "button"});
  const start = el("button", "この訪問の記録を書く", "button button-primary", {type: "button"});
  const errors = el("div"), chosen = el("p", null, "visit-context", {role: "status"});
  const selectField = reviewField("記録する訪問（必須）", picker);
  const other = el("button", "別の訪問を選ぶ", "text-button", {type: "button", hidden: true});
  area.append(selectField, chosen, state, more, errors, start, other);
  const filter = el("div", null, "note-picker", rxPatientHeading(patientId), tools, area);
  root.append(filter);
  const visits = new Map(), done = new Set(data.records.map(record => record.visit_id));
  const current = careRangeGuard();
  const allowed = () => current() && scopeAllowsPatient(patientId);
  let day = target?.back?.date || target?.date || "", turn = 0, seen = 0;
  date.value = day;
  const resetChoices = append => {
    if (!append) {
      visits.clear(); seen = 0; chosen.textContent = "";
      picker.replaceChildren(el("option", "訪問を選択", "", {value: ""}));
    }
    errors.replaceChildren(); more.hidden = true; start.disabled = true; picker.disabled = true;
  };
  date.oninput = () => {
    turn++;
    resetChoices(false);
    state.textContent = "訪問日を変更しました。「日付で絞る」か「全期間」を押してください。";
  };
  const load = async (append, selected = null) => {
    if (!allowed()) return;
    const generation = ++turn;
    resetChoices(append);
    state.textContent = "訪問を読み込んでいます…";
    try {
      const params = selected ? {patient: patientId, visit: selected} : {patient: patientId, on: day, offset: seen};
      const page = await api("hc/visits", params);
      if (turn !== generation || !root.isConnected || !allowed()) return;
      if (selected) {
        const row = page.items.length === 1 && page.items[0];
        if (!row || !pharmacyMatchesVisit(target, row, row.created_at) || !pharmacyWorkVisit(row) ||
            !isDayValue(row.visit_date) || (day && day !== row.visit_date)) {
          state.textContent = "選んだ訪問を確認できません。日付で絞るか、全期間から訪問を選び直してください。";
          return;
        }
        day = date.value = row.visit_date;
      }
      if (page.items.some(row => row.patient_id !== patientId || (day && row.visit_date !== day))) {
        throw new Error("患者と訪問日を照合できませんでした。");
      }
      seen += page.items.length;
      for (const visit of page.items) {
        if (!pharmacyWorkVisit(visit) || visits.has(visit.visit_id)) continue;
        visits.set(visit.visit_id, visit);
        const recorded = done.has(visit.visit_id);
        const label = [recordVisitLabel(visit), recorded ? "記録あり" : ""].filter(Boolean).join(" ・ ");
        picker.append(el("option", label, "", {value: String(visit.visit_id), disabled: recorded}));
      }
      const count = [...visits.keys()].filter(id => !done.has(id)).length;
      state.textContent = `${day || "全期間"} ・ 表示中の${visits.size}件中、選べる訪問は${count}件です。記録済みの訪問は履歴から開けます。`;
      picker.disabled = count === 0;
      more.hidden = !page.more;
      if (selected) {
        state.textContent = "";
        selectField.hidden = tools.hidden = true;
        other.hidden = false;
        picker.value = String(selected);
        picker.onchange();
      }
    } catch (error) {
      if (turn !== generation || !root.isConnected || !allowed()) return;
      state.textContent = "";
      errors.append(readProblem("訪問の候補を読み込めませんでした。", error, () => load(append, selected)));
      picker.disabled = !append || !visits.size;
    }
    start.disabled = picker.disabled || !picker.value;
  };
  byDate.onclick = () => {
    if (!date.value || !date.checkValidity()) {date.required = true; date.reportValidity(); return;}
    day = date.value;
    return load(false);
  };
  reset.onclick = () => {day = date.value = ""; date.required = false; return load(false);};
  other.onclick = () => {
    selectField.hidden = tools.hidden = false;
    other.hidden = true;
    date.focus();
    return load(false);
  };
  more.onclick = () => load(true);
  picker.onchange = () => {
    const visit = visits.get(Number(picker.value));
    chosen.textContent = visit ? recordVisitLabel(visit) : "";
    start.disabled = !visit;
  };
  start.onclick = () => {
    const visit = visits.get(Number(picker.value));
    if (!allowed() || !visit || !pharmacyWorkVisit(visit) || done.has(visit.visit_id) || date.value !== day || date.validity?.badInput) return;
    filter.hidden = true;
    const change = el("button", "訪問を選び直す", "text-button", {type: "button"});
    const form = visitRecordForm(patientId, visit, null, data.limits, reload);
    change.onclick = () => leaveEditors(form, () => {
      change.remove(); form.remove(); filter.hidden = false;
      if (!other.hidden) return other.onclick();
      picker.focus();
    }).catch(fail);
    root.append(change, form);
    form.querySelector("textarea").focus();
  };
  load(false, done.has(target?.visit) ? null : target?.visit);
  return root;
}

// Record writes that the server refused because the record or its visit changed since this screen read them
// (the same codes recordActions treats as stale for these operations).
const RECORD_WRITE_STALE = ["version_conflict", "not_found", "already_confirmed", "not_confirmed"];
// The visit's actual times, with the visit form's fields. They are the visit's own (visit.update), so no record
// keeps a copy. A record lists its visit without them, and its form reads the visit; only a done visit takes them.
function recordVisitTimes(patientId, visit, check, ready, readBack, initialVisit) {
  const box = el("div", null, "record-visit-times");
  const times = {box, row: null, editable: false};
  const show = row => {
    times.row = row;
    times.editable = row.status === "done";
    if (!times.editable) box.replaceChildren(el("p", "訪問を実施済みにすると、実際の時刻を入れられます。", "hc-quiet"));
    else {
      // Only staff who may change the done visit see the times; the draft itself stays open to everyone.
      const allowed = () => canChangeDoneVisit(row.kind);
      box.replaceChildren(restrictToActor(visitActualGroup(VISIT_ACTUAL_SPEC.map(item => field(item, row[item[0]], "visit-record"))), allowed),
        restrictToActor(el("p", canConfirmClinical() ? "実際の時刻は、この種類の訪問の実施を記録できる資格のある職員が入れます。" :
          "実際の時刻は、必要な資格を持つ職員が常駐モードでログインして入力します。", "hc-quiet"), () => !allowed()));
    }
    ready();
  };
  const load = async page => {
    times.editable = false;
    check.disabled = true;
    box.replaceChildren(el("p", "訪問の実際の時刻を読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const {items} = await (page ?? api("hc/visits", {patient: patientId, visit: visit.visit_id}));
      const row = items?.length === 1 && items[0];
      if (!box.isConnected) return;
      // A record header and its visit are read separately. Do not combine two different versions.
      const target = {patient: patientId, visit: visit.visit_id, created: visit.visit_created_at};
      if (!row || !pharmacyMatchesVisit(target, row, row.created_at) || row.version !== visit.visit_version) {
        box.replaceChildren(el("p", "訪問が変わったか、記録との一致を確認できません。入力は残しています。保存する前に画面を更新してください。",
          "state-note", {role: "alert"}), el("button", "画面を更新する", "text-button",
          {type: "button", onclick: () => refreshAfterWrite(readBack, false)}));
        return;
      }
      check.disabled = false;
      show(row);
      if (!page) times.onReload?.(row);
    } catch (error) {
      // A failed read still allows a text-only draft with the record's original visit version.
      check.disabled = false;
      if (box.isConnected) box.replaceChildren(readProblem("訪問の実際の時刻を読み込めませんでした。", error, load));
    }
  };
  times.values = () => times.editable && canChangeDoneVisit(times.row.kind) ? visitActualRead(box) : null;
  times.input = key => box.querySelector(`[name="${key}"]`);
  if (Object.hasOwn(visit, "actual_start_time")) show(visit);
  else load(initialVisit);
  return times;
}

function visitRecordForm(patientId, visit, record, limits, reload, choiceData = null, voice = null, entry = null) {
  const choices = {}, slots = [];
  const correction = record?.status === "confirmed";
  const title = correction ? "確定記録の訂正" : "訪問記録の下書き";
  const form = el("form", null, "pharmacy-note-form", {noValidate: true});
  const issues = formProblems(form);
  const readBack = () => leaveEditors(form, reload);
  const actions = recordActions(title, readBack);
  const fields = new Map();
  // The version this screen shows; saving the actual times moves it on, and the record is then checked against that.
  let visitVersion = record ? record.visit_version : visit.version, reset = null;
  const check = el("button", correction ? "訂正内容を確認" : "下書きを確認", "button button-primary", {type: "submit"});
  // Only the opening read is shared. Time retries and memo checks before inference read afresh.
  const initialVisit = record && !Object.hasOwn(visit, "actual_start_time") && !visit.memo?.latest
    ? api("hc/visits", {patient: patientId, visit: visit.visit_id}) : null;
  const times = recordVisitTimes(patientId, visit, check, () => reset?.captureAdded(), readBack, initialVisit);
  actions.controls.append(times.box);
  const none = el("input", null, "", {type: "checkbox", name: "leftover_none", checked: !!record?.leftover_none});
  const canDraft = !correction && (visit.visit_status || visit.status) !== "cancelled";
  const ready = purpose => canDraft && hc.meta?.ready_inferences?.includes("pharmacy." + purpose);
  const memoDraft = visitRecordDraft(visit, patientId, fields, none, limits, false, ready("visit_memo"), initialVisit);
  if (initialVisit) times.onReload = memoDraft.recoverMemo;
  const conversationReady = ready("visit_conversation");
  const conversation = visitRecordDraft(visit, patientId, fields, none, limits, true, conversationReady, null, voice);
  actions.controls.append(memoDraft.box, conversation.box);
  const context = el("p", recordVisitLabel(visit), "visit-context");
  form.append(el("h4", title), rxPatientHeading(patientId), context,
    el("p", correction ? "元の記録を残します。訂正の理由を入力してください。" : "下書きは途中で保存できます。確定するには患者個別の確認結果が必要です。", "hc-quiet"),
    issues.summary);
  const index = el("nav", null, "visit-record-index", {"aria-label": "訪問記録の入力欄に移動"});
  const jump = (label, field) => el("button", label, "button", {type: "button", onclick: () => {
    field.focus({preventScroll: true});
    field.scrollIntoView({block: "center"});
  }});
  form.append(index);
  for (const [heading, items] of PHARMACY_RECORD_GROUPS) {
    const group = el("fieldset", null, "note-group", el("legend", heading));
    for (const [key, label, options] of items) {
      const required = key === "patient_specific";
      const title = required ? label + (correction ? "（必須）" : "（確定時に必須）") : label;
      const input = options ? rxSelect(key, options, record?.[key]) :
        el("textarea", null, "", {name: key, rows: required ? 3 : 2, value: record?.[key] || "",
          maxLength: limits[key], autocomplete: "off"});
      if (required && correction) input.required = true;
      const wrap = reviewField(title, input, options ? "" : `${limits[key]}字まで`);
      wrap.classList.add("hc-field");
      fields.set(key, input);
      if (key === "leftover") group.append(el("div", null, "note-leftover", wrap,
        el("label", null, "hc-check", none, el("span", "残薬なしを確認"))));
      else if (key === "leftover_adjustment") group.querySelector(".note-leftover").append(wrap);
      else if ((entry || choiceData?.fields[key]) && ["adherence", "storage", "support", "condition_change"].includes(key)) {
        slots.push({key, label, input, wrap});
        group.append(el("div", null, "", wrap));
      } else group.append(wrap);
      if (required && conversationReady) group.append(conversation.related);
    }
    actions.controls.append(group);
    index.append(jump(heading, fields.get(items[0][0])));
  }
  // A tap can be removed and its wording typed back. The text then matches but the saved codes must change.
  const choiceChange = el("input", null, "", {type: "hidden", hidden: true, value: ""});
  if (slots.length) form.append(choiceChange);
  function showChoices(data) {
    for (const {key, label, input, wrap} of slots) {
      if (data.fields[key]) wrap.before(pharmacyChoiceField(key, label, input, data, choices));
    }
    const initial = pharmacyChoiceSignature(choices);
    // The choice control updates its codes on the field before the input bubbles to guardForm.
    for (const {input} of slots) input.addEventListener("input", () => {
      choiceChange.value = initial === pharmacyChoiceSignature(choices) ? "" : "changed";
    });
    choiceData = data;
  }
  if (choiceData) showChoices(choiceData);
  const lookup = entry && panelReads();
  if (lookup) {
    const show = el("button", "選択肢を表示", "button", {type: "button"});
    const status = el("span", "", "hc-quiet", {role: "status", tabIndex: -1});
    const {view, patient} = hc, range = careRangeGuard();
    const available = () => !choiceData && entry.open && entry.contains(form) && form.isConnected && !document.hidden &&
      view === hc.view && patient === hc.patient && range() && scopeAllowsPatient(patientId) &&
      canDraftClinical() && !actions.controls.disabled;
    // Even an edit that is undone or a submission that is cancelled supersedes the read.
    const edited = () => {
      lookup.cancel();
      status.textContent = "入力を残し、選択肢の読み込みを中止しました。";
    };
    bindReadButton(show, async () => {
      if (form.dataset.unsaved) {
        status.textContent = "入力した内容を下書きに保存してから、選択肢を表示してください。";
        return;
      }
      status.textContent = "";
      const scope = careScopeGuard();
      const {signal, current} = lookup.begin(() => available() && scope());
      form.addEventListener("input", edited);
      form.addEventListener("change", edited);
      entry.addEventListener("toggle", lookup.cancel);
      let data;
      try {
        data = await api("hc/pharmacy/visit-choices", {patient: patientId, visit: visit.visit_id}, {signal});
      } catch {
        if (current()) status.textContent = "選択肢を読み込めませんでした。手入力するか、もう一度お試しください。";
        return;
      } finally {
        entry.removeEventListener("toggle", lookup.cancel);
        form.removeEventListener("input", edited);
        form.removeEventListener("change", edited);
      }
      if (!current()) return;
      const target = {patient: patientId, visit: visit.visit_id, created: record.visit_created_at};
      if (form.dataset.unsaved || !data?.fields || !data.choices || !Array.isArray(data.single) ||
          !pharmacyMatchesVisit(target, data) || data.visit_version !== visitVersion || data.record_version !== record.version) {
        status.textContent = "選択肢を表示できません。入力は残しています。訪問と下書きの最新の内容を確認してください。";
        return;
      }
      showChoices(data);
      status.textContent = "体調、服用、保管、支援の欄に選択肢を表示しました。";
      if (document.activeElement === show) status.focus({preventScroll: true});
      show.hidden = true;
    }, available);
    actions.controls.insertBefore(el("div", null, "hc-inline", show, status), actions.controls.querySelector(".note-group"));
  }
  const reason = el("textarea", null, "", {name: "reason", rows: 2, maxLength: 200, required: true});
  if (correction) {
    actions.controls.append(reviewField("訂正の理由（必須）", reason, "200字まで"));
    index.append(jump("訂正の理由", reason));
  }
  index.append(jump("確認ボタンへ", check));
  actions.controls.append(check);
  form.append(actions.box);
  let removals;
  if (record && canConfirmClinical() && rxProfession()) {
    removals = hearingRemovals(form, record, key => fields.get(key), () => !actions.controls.disabled);
    actions.controls.prepend(hearingImpacts(patientId, {visit: record.visit_id, version: visitVersion},
      () => form.isConnected && canConfirmClinical() && rxProfession(), removals));
  }
  reset = guardForm(form, title, choiceData ? dirty => {
    actions.message.textContent = dirty ? "保存できていません。" : record ? "下書き保存済み" : "";
  } : null);
  const bindRecord = () => bindEditorDraft(form, ["visitRecord", patientId, visit.visit_id, visitVersion, visit.visit_date, visit.created_at,
    record?.record_id ?? null, record?.version ?? 0, record?.status ?? "create"]);
  bindRecord();
  none.onchange = () => {if (!none.checked) issues.unmark(fields.get("leftover"));};
  form.onsubmit = event => {
    event.preventDefault();
    lookup?.cancel();
    if (check.disabled) return;
    const removal = removals?.request();
    if (removal === null) {actions.message.textContent = "引用を外す欄か担当が変わりました。入力を確認してください。"; return;}
    const problems = [];
    const values = {leftover_none: Number(none.checked)};
    for (const [key, input] of fields) {
      values[key] = removals ? removals.text(key, input) : input.value;
      if (correction && key === "patient_specific" && !input.value.trim())
        problems.push({input, text: "確定記録には患者個別の確認結果が必要です。"});
      if (key === "leftover" && none.checked && input.value.trim())
        problems.push({input, text: "残薬を記入する場合は「残薬なしを確認」を外してください。"});
    }
    const actual = times.values();
    for (const key of actual ? visitActualProblems(actual, times.box) : []) {
      const input = times.input(key);
      problems.push({input, text: visitActualIssue(key, actual, input)});
    }
    const decisions = [memoDraft?.decision(), conversation?.decision()].filter(Boolean);
    const transcriptRefs = conversation?.transcriptRefs?.() || [];
    const recordChanged = decisions.length > 0 || transcriptRefs.length > 0 || Boolean(choiceChange.value) || !record || Object.keys(values).some(key => record[key] !== values[key]);
    const timesChanged = Boolean(actual) && !sameVisitActual(times.row, actual);
    if (correction && recordChanged && !reason.value.trim()) problems.push({input: reason, text: "訂正の理由を入力してください。"});
    if (issues.show(problems)) return;
    if (!recordChanged && !timesChanged) {
      actions.message.textContent = "変更された項目がありません。"; return;
    }
    const body = {values, expected_visit_version: visitVersion};
    if (removal?.uses) body.removed_hearing_uses = removal.uses;
    if (choiceData) body.choices = JSON.parse(JSON.stringify(choices));
    if (decisions.length) body.inference_request = decisions;
    if (transcriptRefs.length) body.transcript_refs = transcriptRefs;
    if (record) {body.id = record.record_id; body.expected_version = record.version;}
    else {values.visit_id = visit.visit_id; values.patient_id = patientId;}
    const summary = recordOverview(patientId, visit, record);
    if (removal?.uses) summary.push(["外す引用", removal.uses.length + "件"]);
    if (record && choiceChange.value) summary.push(["選択肢", "選択の変更も下書きに保存します。"]);
    if (correction && recordChanged) {
      body.reason = reason.value.trim();
      summary.push(["訂正の理由", body.reason]);
    }
    if (timesChanged) {
      if (!Object.hasOwn(visit, "actual_start_time")) summary.push(["変更前の実際の時刻", visitActualText(times.row) || "未入力"]);
      summary.push(["実際の時刻", visitActualText(actual) || "未入力"]);
    }
    const preview = [];
    if (record && recordChanged) {
      const before = el("details", null, "review-evidence", el("summary", "変更前の記録"), pharmacyRecordContents(record));
      preview.push(before, el("h3", "変更後の記録"));
    }
    if (recordChanged) preview.push(pharmacyRecordContents(values));
    const op = `pharmacy/visit-record.${correction ? "correct" : record ? "update" : "create"}`;
    const saved = correction ? "訪問の記録を訂正しました。" : "訪問記録の下書きを保存しました。";
    const review = {title: correction ? "記録を訂正しますか？" : "下書きを保存しますか？", fields: summary, controls: preview,
      description: correction ? "訂正前の記録と理由を残します。作成済みの報告の本文は変わりません。" : "この操作では確定しません。",
      accept: correction ? "訂正を保存" : "下書きを保存"};
    const acknowledge = reset.captureSubmitted();
    const options = {guard: removal?.current};
    if (!timesChanged) return actions.submit({op, body, review, failure: error => "保存できていません。" + error.message,
      onResult: pharmacyFollowupSaved(actions, reload, visit, saved, acknowledge)}, options);
    // The times go to the visit first. Its new version is what the record is then saved against.
    return actions.submit({op: "visit.update", body: {id: visit.visit_id, values: actual, expected_version: visitVersion},
      verify: ({record: row}) => row?.visit_id === visit.visit_id && row.patient_id === patientId && row.status === "done" &&
        (times.row.created_at == null || row.created_at === times.row.created_at) &&
        Number.isSafeInteger(row.version) && row.version > visitVersion &&
        Object.keys(actual).every(key => row[key] === actual[key]),
      review: recordChanged ? {...review, description: `訪問の実際の時刻を先に保存し、続けて記録を保存します。${review.description}`} :
        {title: "訪問の実際の時刻を保存しますか？", fields: summary, accept: "実際の時刻を保存",
          description: correction && reason.value.trim() ? "時刻だけの変更では、入力した訂正の理由は使いません。記録は変わりません。" : "記録は変わりません。"},
      onResult: async ({record: row}) => {
        acknowledge(times.box);
        times.row = row; visitVersion = row.version;
        bindRecord();
        visit = {...visit, ...visitActualValues(row)};
        context.textContent = recordVisitLabel(visit);
        let result = {record};
        if (recordChanged) {
          body.expected_visit_version = visitVersion;
          actions.controls.disabled = true;
          actions.message.textContent = "記録を保存しています…";
          try {result = await hcPost(op, body, {quiet: true});}
          catch (error) {
            if (!form.isConnected) return;
            const lost = error.code === "outcome_unknown", stale = RECORD_WRITE_STALE.includes(error.code);
            actions.message.textContent = lost ? "実際の時刻は保存しました。記録は保存できたか確認できません。画面を更新して確かめてください。" :
              stale ? "実際の時刻は保存しました。記録は、確認中に内容が変わったため保存していません。画面を更新してください。" :
              `実際の時刻は保存しました。訪問記録は保存できませんでした（${error.message || "理由不明"}）。入力は残しています。もう一度保存すると記録だけを送ります。`;
            // A record that may be stored, or that changed meanwhile, is never resent from here: only read back.
            if (lost || stale) actions.message.append(el("button", "画面を更新する", "text-button", {type: "button", onclick: () => refreshAfterWrite(readBack, false)}));
            else actions.controls.disabled = false;
            actions.message.focus();
            return;
          }
        }
        const message = "実際の時刻を保存しました。" + (recordChanged ? saved : "");
        await pharmacyFollowupSaved(actions, reload, visit, message, acknowledge)(result);
      }}, options);
  };
  return form;
}

function recordCorrections(record) {
  const box = el("div", null, "note-revisions");
  const load = async () => {
    box.replaceChildren(el("p", "訂正履歴を読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const {revisions} = await api("hc/pharmacy/visit-record-revisions", {id: record.record_id});
      if (!box.isConnected) return;
      box.replaceChildren();
      if (!revisions.length) box.append(el("p", "訂正履歴はありません。", "hc-quiet"));
      for (const revision of revisions.slice().reverse()) {
        const staff = hc.staff.find(person => person.staff_id === revision.actor);
        box.append(el("p", `第${revision.version}版の訂正 ・ ${postTime(revision.created_at)} ・ ${staff ? staffRef(staff)[1] : "職員ID " + revision.actor}`, "hc-quiet"),
          el("p", revision.reason, "hc-note"));
      }
    } catch (error) {
      box.replaceChildren(readProblem("訂正履歴を読み込めませんでした。", error, load));
    }
  };
  load();
  return box;
}
function pharmacyConfirmation(record, reload) {
  const ready = !!record.patient_specific.trim();
  const view = el("div", null, "note-confirm", pharmacyRecordContents(record));
  if (!canChange("pharmacy.visit_record", record.status, "confirmed")) return view;
  if (!canConfirmClinical()) {
    view.append(el("p", "訪問記録の確定は、薬剤師が常駐モードでログインして行います。", "hc-quiet"));
    return view;
  }
  const caution = el("p", "確定は薬剤師が行います。", "hc-quiet");
  if (!ready) view.append(el("p", "「下書きを編集」で患者個別の確認結果を入力すると、薬剤師が確定できます。", "hc-caution"));
  else {
    const actions = recordActions("訪問記録の確定", reload);
    const confirm = el("button", "記録を確定する", "button", {type: "button"});
    confirm.onclick = () => {
      if (!canConfirmClinical() || !rxProfession()) return;
      return actions.submit({op: "pharmacy/visit-record.confirm",
        body: {id: record.record_id, expected_version: record.version, expected_visit_version: record.visit_version},
        review: {title: "訪問の記録を確定しますか？", fields: recordOverview(record.patient_id, record, record),
          controls: [pharmacyRecordContents(record)],
          description: "確定後に直すときは、元の記録と訂正の理由が残ります。訪問の実施状況は変わりません。", accept: "記録を確定"},
        onResult: pharmacyFollowupSaved(actions, reload, record, "訪問の記録を確定しました。報告の作成に使えます。")});
    };
    actions.controls.append(restrictToActor(confirm, rxProfession));
    view.append(restrictToActor(caution, () => !rxProfession()), actions.box);
  }
  return view;
}

function pharmacyRecordEntry(record, limits, reload) {
  const draft = record.status === "draft";
  const entry = el("details", null, "pharmacy-entry");
  entry.matchesWorkTarget = target => record.visit_status !== "cancelled" && pharmacyMatchesVisit(target, record);
  const header = el("summary", null, "pharmacy-entry-head",
    el("b", visitWhen(record)), el("span", kindLabel(record.visit_kind)),
    el("span", `${VISIT_STATUS[record.visit_status]} ・ 訪問番号 ${record.visit_id} ・ 記録ID ${record.record_id}`, "hc-quiet"),
    el("strong", draft ? "下書き" : "確定", draft ? "hc-caution" : "hc-quiet"));
  const body = el("div", null, "pharmacy-entry-body");
  entry.append(header, body);
  entry.ontoggle = () => {
    if (!entry.open || body.childElementCount) return;
    const by = hc.staff.find(person => person.staff_id === record.confirmed_by);
    const details = [record.staff_name ? `担当　${record.staff_name}` : "担当未定",
      `第${record.version}版`, `更新　${postTime(record.updated_at)}`];
    if (record.confirmed_at) details.push(`確定　${postTime(record.confirmed_at)}　${by ? staffRef(by)[1] : "職員ID " + record.confirmed_by}`);
    body.append(el("p", details.join(" ・ "), "hc-quiet"));
    const panels = new Map([
      ["read", ["記録の内容", () => draft ? pharmacyConfirmation(record, reload) :
        el("div", null, "", pharmacyRecordContents(record), pharmacyChartCopy(record, reload),
          record.visit_status !== "cancelled" && hc.modules?.pharmacy?.recordOutcomes?.(record))]],
    ]);
    if (draft ? canDraftClinical() : canConfirmClinical()) {
      const choices = draft && pharmacyWorkVisit({kind: record.visit_kind, status: record.visit_status});
      panels.set("edit", [draft ? "下書きを編集" : "訂正する", () =>
        visitRecordForm(record.patient_id, record, record, limits, reload, null, null, choices ? entry : null)]);
    }
    if (!draft) panels.set("revisions", ["訂正履歴", () => recordCorrections(record)]);
    if (!draft && documentsEnabled()) {
      panels.set("documents", ["この訪問の文書", () => {
        const at = {visitId: record.visit_id};
        if (!hc.meta?.documents?.["pharmacy.visit_report"]) return patientDocuments(record.patient_id, at).node;
        // The maker and the list share one set of confirmation, print and provision controls for this visit.
        const set = visitReportSet({...at, patientId: record.patient_id, visitDate: record.visit_date,
          changed: () => part.refresh()});
        const part = patientDocuments(record.patient_id, {...at, group: {kind: "pharmacy.visit_report", node: set},
          onChanged: set.follow});
        return part.node;
      }]);
    }
    const documents = entry.documentsForVisit && entry.documentsForVisit === record.visit_id && panels.has("documents");
    recordTasks(body, `訪問記録 ${record.record_id}`, "pharmacy-note", panels, documents ? "documents" : "read", reload);
  };
  return registerRecord(entry, record, "record_id");
}

function pharmacyVisitRecords(patientId, current, read, changed, deferHistory = false) {
  const title = "訪問の記録";
  const scope = careRangeGuard();
  let pending = null;
  const allowed = () => current() && scope() && scopeAllowsPatient(patientId);
  const closed = Symbol("unopened history");
  let expanded = !deferHistory || pharmacyTarget(patientId, current).section === "records";
  let writing = false;
  const writeLabel = "＋ 訪問の記録を書く";
  const part = pharmacyPart(title, allowed, () => expanded ? read() : closed, (data, reload) => {
    const save = async (visit, record) => {
      if (!allowed()) return;
      expanded = true;
      const created = visit?.record_id ? visit.visit_created_at : visit?.created_at;
      const follow = visit?.patient_id === patientId && created != null;
      pending = follow ? {target: {patient: patientId, visit: visit.visit_id, created}, previous: current.workTarget,
        sourceId: visit.record_id, record} : null;
      await reload();
      if (pending) pending.retry = true;
      if (allowed()) changed();
    };
    const useDocuments = documentOpener("pharmacy.visit_report");
    const reports = useDocuments ?
      el("button", "従来の報告を確認", "text-button", {type: "button",
        onclick: () => allowed() && pharmacyOpenRegister(pharmacyTarget(patientId, current), "reports")}) : null;
    if (data === closed) {
      const list = el("div", null, "pharmacy-notes", {"data-history-field": "record_id"});
      list.showOlderRecord = async ({id, key}, active) => {
        if (!allowed() || !active() || !Number.isSafeInteger(id) || id < 1) return false;
        const page = await read(id);
        if (!allowed() || !active() || !list.isConnected || page.records.length !== 1) return false;
        const [record] = page.records;
        if (record.patient_id !== patientId || registerRecordKey(record, "record_id") !== key) return false;
        list.replaceChildren(pharmacyRecordEntry(record, page.limits, save));
        return true;
      };
      const open = write => {
        if (!allowed() || !list.isConnected) return;
        expanded = true;
        writing = write;
        return reload();
      };
      const writer = canDraftClinical() ?
        el("button", writeLabel, "button", {type: "button", onclick: () => open(true)}) : visitRecordLogin();
      return el("div", null, "pharmacy-notes-wrap", writer, reports, list,
        el("button", "訪問の記録を表示", "button", {type: "button", onclick: () => open(false)}));
    }
    // Consume the selection only after a successful read. A newer choice in a sibling card takes priority.
    const saved = pending?.previous === current.workTarget ? pending : null;
    pending = null;
    let target = saved?.target || pharmacyTarget(patientId, current);
    const list = el("div", null, "pharmacy-notes");
    const matches = target.visit ? data.records.filter(record =>
      record.patient_id === patientId && record.visit_id === target.visit) : [];
    const row = matches.length === 1 && matches[0];
    const receipt = saved?.record;
    const verified = !saved || (row && receipt?.patient_id === patientId && receipt.visit_id === target.visit &&
      registerRecordKey(receipt, "record_id") && Number.isSafeInteger(receipt.version) && (!saved.sourceId || receipt.record_id === saved.sourceId) &&
      receipt.record_id === row.record_id && receipt.version === row.version && receipt.status === row.status);
    const matched = verified && row && pharmacyMatchesVisit(target, row);
    const selected = matched && row.visit_status !== "cancelled" ? row : null;
    if (saved && matched && pharmacySelectVisit(row, current, row.visit_created_at, Boolean(selected), "records")) {
      if (selected) target = current.workTarget;
      if (saved.retry) changed();
    }
    const direct = !saved && target.section === "records" && target.visit && !matches.length && canDraftClinical();
    const forReport = target.section === "records" && target.forReport && useDocuments;
    const choose = () => chooseRecordVisit(patientId, data, save, target);
    const add = !direct && canDraftClinical() ? adder(writeLabel, choose, writing) : null;
    writing = false;
    let lead;
    if (selected) {
      const entry = pharmacyRecordEntry(selected, data.limits, save);
      const documents = forReport && selected.status === "confirmed";
      if (current.workTarget?.section === "records") {
        if (documents) entry.documentsForVisit = target.visit;
        entry.open = true;
      }
      const label = selected.status === "draft" ? "報告書を作るには、この訪問記録の確定が必要です。" :
        documents ? "この訪問の報告書" : "選んだ訪問の記録";
      lead = el("div", null, "pharmacy-selected", el("strong", label), entry);
    } else if (direct) {
      lead = el("div", null, "pharmacy-selected", el("strong", "報告書の作成には訪問記録の確定が必要です。"), choose());
    } else if (saved && matched) {
      lead = el("p", `訪問ID ${target.visit} の記録を保存しました。この訪問は取消済みです。`, "state-note");
    } else if (target.visit) {
      const message = saved ? `訪問ID ${target.visit} の記録を照合できませんでした。履歴を確認してください。` :
        !matches.length ? "選んだ訪問の記録が見つかりません。報告書の作成には確定した訪問記録が必要です。" :
        "選んだ訪問の記録を特定できませんでした。訪問番号を確認してください。";
      lead = el("p", message, "state-note");
    } else if (forReport) {
      const confirmed = data.records.some(record => record.patient_id === patientId && record.status === "confirmed");
      lead = el("p", confirmed ? "確定した訪問記録を開き、「この訪問の文書」で報告書を作成してください。" :
        "報告書を作るには、訪問記録を作成し、薬剤師が確定してください。", "state-note");
    }
    if (!target.visit && !data.records.length) list.append(el("p", "この患者の訪問記録はまだありません。", "hc-quiet"));
    for (const record of data.records) {
      if (record.patient_id === patientId && record !== selected) list.append(pharmacyRecordEntry(record, data.limits, save));
    }
    const writer = add ? [add.button, add.area] : canDraftClinical() ? null : visitRecordLogin();
    return el("div", null, "pharmacy-notes-wrap", lead, writer, reports, list);
  });
  const card = registerCard(title, [part.box], part.ready);
  card.refresh = part.refresh;
  return card;
}

function visitRecordLogin() {
  return el("p", "訪問記録の下書きを作るには、常駐モードでログインしてください。", "hc-quiet");
}
// ``residuals(inDraft)`` makes the count of each medicine. ``checklist`` draws the open draft as the visit's list of questions and
// puts the count with the question about leftovers; without it the draft is the register's form.
function pharmacyRunRecord(visit, current, residuals = null, checklist = null, voice = null) {
  const patientId = visit.patient_id;
  const editable = canDraftClinical();
  return pharmacyPart("訪問記録", current, () => Promise.all([
    api("hc/pharmacy/visit-records", {patient_id: patientId, visit: visit.visit_id}),
    editable ? api("hc/pharmacy/visit-choices", {patient: patientId, visit: visit.visit_id}) : null,
  ]), ([{records, limits}, data], reload) => {
      const target = {patient: patientId, visit: visit.visit_id, created: visit.created_at};
      const matches = row => pharmacyMatchesVisit(target, row) && row.visit_version === visit.version;
      const candidates = records.filter(item => item.visit_id === visit.visit_id);
      const record = candidates[0];
      if (candidates.length > 1 || (record && !matches(record)) ||
          (editable && (!matches(data) || data.record_version !== (record?.version ?? null))))
        return el("p", "予定が変わりました。訪問予定を更新してください。", "state-note", {role: "alert"});
      if (record?.status === "confirmed")
        return el("div", null, "", el("p", "確定済み"), pharmacyRecordContents(record), residuals?.(false));
      if (!editable) return el("div", null, "visit-run-record", pharmacyRunDiff(visit, current, null),
        record && el("div", null, "", el("p", "下書き保存済み"), pharmacyRecordContents(record)), visitRecordLogin(), residuals?.(false));
      if (checklist) {
        const list = checklist(patientId, visit, record, limits, reload, data, {leftover: residuals?.(true), voice, current});
        return el("div", null, "visit-run-record", pharmacyRunDiff(visit, current, list), list);
      }
      const form = visitRecordForm(patientId, {...visit, actual_start_time: null}, record, limits, reload, data, voice);
      if (record) form.querySelector(".record-result").textContent = "下書き保存済み";
      return el("div", null, "visit-run-record", pharmacyRunDiff(visit, current, form), form, residuals?.(false));
    }).box;
}
