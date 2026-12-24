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
function chooseRecordVisit(patientId, data, reload) {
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
  area.append(reviewField("記録する訪問（必須）", picker), chosen, state, more, errors, start);
  const filter = el("div", null, "note-picker", rxPatientHeading(patientId), tools, area);
  root.append(filter);
  const visits = new Map(), done = new Set(data.records.map(record => record.visit_id));
  let day = "", turn = 0, seen = 0;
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
  const load = async append => {
    const generation = ++turn;
    resetChoices(append);
    state.textContent = "訪問を読み込んでいます…";
    try {
      const page = await api("hc/visits", {patient: patientId, on: day, offset: seen});
      if (turn !== generation || !root.isConnected) return;
      if (page.items.some(row => row.patient_id !== patientId || (day && row.visit_date !== day))) {
        throw new Error("患者と訪問日を照合できませんでした。");
      }
      seen += page.items.length;
      for (const visit of page.items) {
        if (!visit.kind.startsWith("pharmacy.") || visit.kind.startsWith("pharmacy.task.") || visits.has(visit.visit_id)) continue;
        visits.set(visit.visit_id, visit);
        const recorded = done.has(visit.visit_id);
        const label = [recordVisitLabel(visit), recorded ? "記録あり" : ""].filter(Boolean).join(" ・ ");
        picker.append(el("option", label, "", {value: String(visit.visit_id), disabled: recorded}));
      }
      const count = [...visits.keys()].filter(id => !done.has(id)).length;
      state.textContent = `${day || "全期間"} ・ 表示中の${visits.size}件中、選べる訪問は${count}件です。記録済みの訪問は履歴から開けます。`;
      picker.disabled = count === 0;
      more.hidden = !page.more;
    } catch (error) {
      if (turn !== generation || !root.isConnected) return;
      state.textContent = "";
      errors.append(readProblem("訪問の候補を読み込めませんでした。", error, () => load(append)));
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
  more.onclick = () => load(true);
  picker.onchange = () => {
    const visit = visits.get(Number(picker.value));
    chosen.textContent = visit ? recordVisitLabel(visit) : "";
    start.disabled = !visit;
  };
  start.onclick = () => {
    const visit = visits.get(Number(picker.value));
    if (!visit || done.has(visit.visit_id) || date.value !== day || date.validity?.badInput) return;
    filter.hidden = true;
    const change = el("button", "訪問を選び直す", "text-button", {type: "button"});
    const form = visitRecordForm(patientId, visit, null, data.limits, reload);
    change.onclick = () => leaveEditors(form, () => {
      change.remove(); form.remove(); filter.hidden = false; picker.focus();
    }).catch(fail);
    root.append(change, form);
    form.querySelector("textarea").focus();
  };
  load(false);
  return root;
}

// Record writes that the server refused because the record or its visit changed since this screen read them
// (the same codes recordActions treats as stale for these operations).
const RECORD_WRITE_STALE = ["version_conflict", "not_found", "already_confirmed", "not_confirmed"];
// The visit's actual times, with the visit form's fields. They are the visit's own (visit.update), so no record
// keeps a copy. A record lists its visit without them, and its form reads the visit; only a done visit takes them.
function recordVisitTimes(patientId, visit, check, ready, readBack) {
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
        restrictToActor(el("p", "実際の時刻は、この種類の訪問の実施を記録できる資格のある職員が入れます。", "hc-quiet"), () => !allowed()));
    }
    ready();
  };
  const load = async () => {
    times.editable = false;
    check.disabled = true;
    box.replaceChildren(el("p", "訪問の実際の時刻を読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const row = (await api("hc/visits", {patient: patientId, visit: visit.visit_id}))?.items?.[0];
      if (!box.isConnected) return;
      // A record header and its visit are read separately. Do not combine two different versions.
      if (row?.visit_id !== visit.visit_id || row.patient_id !== patientId || row.version !== visit.visit_version) {
        box.replaceChildren(el("p", "訪問が変わったか、記録との一致を確認できません。入力は残しています。保存する前に画面を読み直してください。",
          "state-note", {role: "alert"}), el("button", "画面を読み直す", "text-button",
          {type: "button", onclick: () => refreshAfterWrite(readBack, false)}));
        return;
      }
      check.disabled = false;
      show(row);
    } catch (error) {
      // A failed read still allows a text-only draft with the record's original visit version.
      check.disabled = false;
      if (box.isConnected) box.replaceChildren(readProblem("訪問の実際の時刻を読み込めませんでした。", error, load));
    }
  };
  times.values = () => times.editable && canChangeDoneVisit(times.row.kind) ? visitActualRead(box) : null;
  times.input = key => box.querySelector(`[name="${key}"]`);
  if (Object.hasOwn(visit, "actual_start_time")) show(visit);
  else load();
  return times;
}

// Only the operator can append a verbatim sentence. The saved memo remains available during a failed request.
function visitMemoDraft(visitId, patient, fields, none, limits) {
  const actor = hc.actor, purpose = "pharmacy.visit_memo";
  const box = el("section", null, "note-memo-draft", {"aria-label": "訪問メモ"});
  const status = el("p", "", "hc-quiet", {role: "status"});
  const start = el("button", "メモを項目に分ける", "button", {type: "button"});
  const stop = el("button", "やめる", "text-button", {type: "button"});
  const source = el("p", "", "hc-memo-old"), list = el("div", null, "note-memo-options");
  const draft = {box, request: null};
  let generation = 0, run = null;
  const current = id => box.isConnected && generation === id && hc.actor === actor;
  const cancel = token => {
    if (token && hc.actor === actor) hcPost("inference.cancel", {patient, run: token}, {quiet: true}).catch(() => {});
  };
  const finish = message => {
    status.textContent = message;
    start.disabled = false;
    stop.hidden = true;
    run = null;
  };
  stop.hidden = true;
  stop.onclick = () => {
    generation++;
    cancel(run);
    finish("振り分けを中止しました。");
    start.focus();
  };
  const show = (memo, result) => {
    const chars = Array.from(memo.body);
    const remaining = result.value.unplaced || [];
    for (const [key, label, options] of PHARMACY_RECORD_FIELDS) {
      if (options) continue;
      const input = fields.get(key);
      for (const part of result.value[key] || []) {
        if (!input || chars.slice(part.start, part.end).join("") !== part.text) continue;
        const evidence = el("details", null, "review-evidence", el("summary", "メモの該当部分"),
          el("p", null, "hc-memo-old", el("span", chars.slice(0, part.start).join("")),
            el("mark", part.text), el("span", chars.slice(part.end).join(""))));
        const add = el("button", label + "に追加", "button", {type: "button"});
        const note = el("p", "", "hc-quiet", {role: "status"});
        add.onclick = () => {
          if (add.disabled || !box.isConnected || actor !== hc.actor) return;
          if (key === "leftover" && none.checked) {
            note.textContent = "残薬を記入する場合は「残薬なしを確認」を外してください。"; return;
          }
          const next = input.value ? input.value + "\n" + part.text : part.text;
          if (next.length > limits[key]) {
            note.textContent = limits[key] + "字を超えるため追加できません。元のメモを見ながら入力してください。"; return;
          }
          input.value = next;
          input.dispatchEvent(new Event("input", {bubbles: true}));
          draft.request = result.request;
          add.disabled = true;
          note.textContent = "追加しました。";
          input.focus();
        };
        list.append(el("div", null, "note-memo-item", el("p", part.text, "hc-memo-old"), evidence, add, note));
      }
    }
    if (remaining.length) list.append(el("h5", "振り分けていないメモ"),
      ...remaining.map(part => el("p", part.text, "hc-memo-old")));
    finish("追加したい文を選んでください。入力済みの欄には末尾に追加します。");
    start.hidden = true;
  };
  const problem = state => finish(state === "stale" ? "メモか訪問が更新されました。もう一度分けてください。" :
    state === "too_long" ? "メモが長いため分けられません。メモを見ながら入力できます。" :
    "今は分けられません。メモを見ながら入力できます。");
  start.onclick = async () => {
    if (start.disabled || actor !== hc.actor) return;
    const id = ++generation;
    start.disabled = true; stop.hidden = false;
    status.textContent = "保存済みのメモを確認しています…";
    try {
      const row = (await api("hc/visits", {patient, visit: visitId})).items[0];
      if (!current(id)) return;
      if (row?.visit_id !== visitId || row.patient_id !== patient) return problem("stale");
      const memo = row.memo?.latest;
      source.textContent = memo?.body || "";
      if (!memo) return finish("この訪問に保存済みのメモは見つかりません。");
      status.textContent = "メモを項目に分けています…";
      const job = await hcPost("inference.start", {purpose, patient, id: memo.memo_id}, {quiet: true});
      if (!current(id)) {cancel(job.run); return;}
      if (job.state !== "running" || !job.run) return problem(job.state);
      run = job.run;
      pollUntil(async attempt => {
        if (!current(id)) return true;
        try {
          const result = await api("hc/inference-run", {patient, actor, run: job.run});
          if (!current(id)) return true;
          if (result.state === "running" && attempt < 110) return false;
          if (result.state === "done" && result.request === job.request && result.run === job.run) show(memo, result);
          else problem(result.state);
        } catch {if (current(id)) problem();}
        return true;
      }, 2000);
    } catch {
      if (current(id)) finish("メモの読取りか振り分けに失敗しました。入力を残しています。もう一度お試しください。");
    }
  };
  box.append(start, stop, status, source, list);
  return draft;
}

function visitRecordForm(patientId, visit, record, limits, reload, choiceData = null) {
  const choices = {};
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
  const times = recordVisitTimes(patientId, visit, check, () => reset?.captureAdded(), readBack);
  actions.controls.append(times.box);
  const none = el("input", null, "", {type: "checkbox", name: "leftover_none", checked: !!record?.leftover_none});
  const memoDraft = !correction && (visit.visit_status || visit.status) !== "cancelled" &&
    hc.meta?.ready_inferences?.includes("pharmacy.visit_memo")
    ? visitMemoDraft(visit.visit_id, patientId, fields, none, limits) : null;
  if (memoDraft) actions.controls.append(memoDraft.box);
  const context = el("p", recordVisitLabel(visit), "visit-context");
  form.append(el("h4", title), rxPatientHeading(patientId), context,
    el("p", correction ? "元の記録を残します。訂正の理由を入力してください。" : "下書きは途中で保存できます。確定するには患者個別の確認結果が必要です。", "hc-quiet"),
    issues.summary);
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
      else if (choiceData?.fields[key] && ["adherence", "storage", "support", "condition_change"].includes(key))
        group.append(el("div", null, "", pharmacyChoiceField(key, label, input, choiceData, choices), wrap));
      else group.append(wrap);
    }
    actions.controls.append(group);
  }
  const reason = el("textarea", null, "", {name: "reason", rows: 2, maxLength: 200, required: true});
  if (correction) actions.controls.append(reviewField("訂正の理由（必須）", reason, "200字まで"));
  actions.controls.append(check);
  form.append(actions.box);
  reset = guardForm(form, title, choiceData ? dirty => {
    actions.message.textContent = dirty ? "保存できていません。" : record ? "下書き保存済み" : "";
  } : null);
  none.onchange = () => {if (!none.checked) issues.unmark(fields.get("leftover"));};
  form.onsubmit = event => {
    event.preventDefault();
    if (check.disabled) return;
    const problems = [];
    const values = {leftover_none: Number(none.checked)};
    for (const [key, input] of fields) {
      values[key] = input.value;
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
    const recordChanged = !record || Object.keys(values).some(key => record[key] !== values[key]);
    const timesChanged = Boolean(actual) && !sameVisitActual(times.row, actual);
    if (correction && recordChanged && !reason.value.trim()) problems.push({input: reason, text: "訂正の理由を入力してください。"});
    if (issues.show(problems)) return;
    if (!recordChanged && !timesChanged) {
      actions.message.textContent = "変更された項目がありません。"; return;
    }
    const body = {values, expected_visit_version: visitVersion};
    if (choiceData) body.choices = choices;
    if (memoDraft?.request) body.inference_request = memoDraft.request;
    if (record) {body.id = record.record_id; body.expected_version = record.version;}
    else {values.visit_id = visit.visit_id; values.patient_id = patientId;}
    const summary = recordOverview(patientId, visit, record);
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
    if (!timesChanged) return actions.submit({op, body, review, saved, failure: error => "保存できていません。" + error.message, clearDraft: acknowledge});
    // The times go to the visit first. Its new version is what the record is then saved against.
    return actions.submit({op: "visit.update", body: {id: visit.visit_id, values: actual, expected_version: visitVersion},
      verify: ({record: row}) => row?.visit_id === visit.visit_id && row.patient_id === patientId && row.status === "done" &&
        Number.isSafeInteger(row.version) && row.version > visitVersion &&
        Object.keys(actual).every(key => row[key] === actual[key]),
      review: recordChanged ? {...review, description: `訪問の実際の時刻を先に保存し、続けて記録を保存します。${review.description}`} :
        {title: "訪問の実際の時刻を保存しますか？", fields: summary, accept: "実際の時刻を保存",
          description: correction && reason.value.trim() ? "時刻だけの変更では、入力した訂正の理由は使いません。記録は変わりません。" : "記録は変わりません。"},
      onResult: async ({record: row}) => {
        acknowledge(times.box);
        times.row = row; visitVersion = row.version;
        visit = {...visit, ...visitActualValues(row)};
        context.textContent = recordVisitLabel(visit);
        if (recordChanged) {
          body.expected_visit_version = visitVersion;
          actions.controls.disabled = true;
          actions.message.textContent = "記録を保存しています…";
          try {await hcPost(op, body, {quiet: true});}
          catch (error) {
            if (!form.isConnected) return;
            const lost = error.code === "outcome_unknown", stale = RECORD_WRITE_STALE.includes(error.code);
            actions.message.textContent = lost ? "実際の時刻は保存しました。記録は保存できたか確認できません。画面を読み直して確かめてください。" :
              stale ? "実際の時刻は保存しました。記録は、確認中に内容が変わったため保存していません。画面を読み直してください。" :
              `実際の時刻は保存しました。訪問記録は保存できませんでした（${error.message || "理由不明"}）。入力は残しています。もう一度保存すると記録だけを送ります。`;
            // A record that may be stored, or that changed meanwhile, is never resent from here: only read back.
            if (lost || stale) actions.message.append(el("button", "画面を読み直す", "text-button", {type: "button", onclick: () => refreshAfterWrite(readBack, false)}));
            else actions.controls.disabled = false;
            actions.message.focus();
            return;
          }
        }
        acknowledge();
        showNotice(recordChanged ? `実際の時刻を保存しました。${saved}` : "実際の時刻を保存しました。", "done");
        await refreshAfterWrite(reload);
      }});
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
  const caution = el("p", "確定は薬剤師が行います。", "hc-quiet");
  if (!ready) view.append(el("p", "「下書きを編集」で患者個別の確認結果を入力すると、薬剤師が確定できます。", "hc-caution"));
  else {
    const actions = recordActions("訪問記録の確定", reload);
    const confirm = el("button", "記録を確定する", "button", {type: "button"});
    confirm.onclick = () => {
      if (!rxProfession()) return;
      return actions.submit({op: "pharmacy/visit-record.confirm",
        body: {id: record.record_id, expected_version: record.version, expected_visit_version: record.visit_version},
        review: {title: "訪問の記録を確定しますか？", fields: recordOverview(record.patient_id, record, record),
          controls: [pharmacyRecordContents(record)],
          description: "確定後に直すときは、元の記録と訂正の理由が残ります。訪問の実施状況は変わりません。", accept: "記録を確定"},
        saved: "訪問の記録を確定しました。報告の作成に使えます。"});
    };
    actions.controls.append(restrictToActor(confirm, rxProfession));
    view.append(restrictToActor(caution, () => !rxProfession()), actions.box);
  }
  return view;
}

function pharmacyRecordEntry(record, limits, reload) {
  const draft = record.status === "draft";
  const entry = el("details", null, "pharmacy-entry");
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
        el("div", null, "", pharmacyRecordContents(record), pharmacyChartCopy(record, reload))]],
      ["edit", [draft ? "下書きを編集" : "訂正する", () => visitRecordForm(record.patient_id, record, record, limits, reload)]],
    ]);
    if (!draft) panels.set("revisions", ["訂正履歴", () => recordCorrections(record)]);
    if (!draft && documentsEnabled()) {
      panels.set("documents", ["この訪問の文書", () => patientDocuments(record.patient_id, {visitId: record.visit_id}).node]);
    }
    recordTasks(body, `訪問記録 ${record.record_id}`, "pharmacy-note", panels, "read", reload);
  };
  return registerRecord(entry, record, "record_id");
}

function pharmacyVisitRecords(patientId, current, read, changed) {
  const title = "訪問の記録";
  const part = pharmacyPart(title, current, read, (data, reload) => {
    const save = async () => {
      changed();
      await reload();
    };
    const add = adder("＋ 訪問の記録を書く", () => chooseRecordVisit(patientId, data, save));
    const list = el("div", null, "pharmacy-notes");
    if (!data.records.length) list.append(el("p", "この患者の訪問記録はまだありません。", "hc-quiet"));
    for (const record of data.records) list.append(pharmacyRecordEntry(record, data.limits, save));
    return el("div", null, "pharmacy-notes-wrap", add.button, add.area, list);
  });
  return registerCard(title, [part.box], part.ready);
}

function pharmacyRunRecord(visit, current) {
  const patientId = visit.patient_id;
  return pharmacyPart("訪問記録", current, () => Promise.all([
    api("hc/pharmacy/visit-records", {patient_id: patientId}),
    api("hc/pharmacy/visit-choices", {patient: patientId, visit: visit.visit_id}),
  ]), ([{records, limits}, data], reload) => {
      const record = records.find(item => item.visit_id === visit.visit_id);
      if (data.patient_id !== patientId || data.visit_id !== visit.visit_id || data.visit_version !== visit.version ||
          data.record_version !== (record?.version ?? null) ||
          record && (record.patient_id !== patientId || record.visit_version !== visit.version))
        return el("p", "予定が変わりました。訪問予定を読み直してください。", "state-note", {role: "alert"});
      if (record?.status === "confirmed") return el("div", null, "", el("p", "確定済み"), pharmacyRecordContents(record));
      const form = visitRecordForm(patientId, {...visit, actual_start_time: null}, record, limits, reload, data);
      if (record) form.querySelector(".record-result").textContent = "下書き保存済み";
      return el("div", null, "", pharmacyRunDiff(visit, current, form), form);
    }).box;
}
