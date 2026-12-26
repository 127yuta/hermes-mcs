"use strict";
// Preferences guide the calendar. A saved preference never reschedules an existing visit.
function preferenceSection(patient, current, readPart = api) {
  const reads = sectionRuntime({turn: 0}, "turn");
  return registerSection("患者の都合", async (box, reload) => {
    const read = reads.begin(current);
    let prefs;
    try {
      prefs = (await readPart("hc/patient-preferences", {patient: patient.patient_id})).preferences;
    } catch (error) {
      if (read.current() && !preserveEditors(box, reload, "患者の都合")) box.replaceChildren(readProblem("患者の都合を読み込めませんでした。", error, reload));
      return;
    }
    if (!read.current() || preserveEditors(box, reload, "患者の都合")) return;
    const days = (prefs.preferred_weekdays || "").split(",").filter(Boolean).sort().map(i => WEEKDAY_LABELS[i] + "曜");
    const hours = [prefs.preferred_start && `${prefs.preferred_start}以降`, prefs.preferred_end && `${prefs.preferred_end}より前`].filter(Boolean);
    const has = days.length || hours.length || prefs.avoid_note;
    const summary = has ? kv([["希望の曜日", days.join("・")], ["訪問の開始時刻", hours.join("、")], ["避けたいこと・補足", prefs.avoid_note]]) :
      el("p", "希望する曜日や時間帯は登録されていません。", "hc-quiet");
    const edit = adder(has ? "希望を変更" : "希望を登録", () => preferenceForm(prefs, reload));
    box.replaceChildren(summary, edit.button, edit.area);
  });
}

function preferenceForm(prefs, saved) {
  const form = recordForm("patient-preferences", [
    ["preferred_weekdays", "希望する曜日（複数可）", "weekdays"],
    ["preferred_start", "この時刻以降に開始", "time"], ["preferred_end", "この時刻より前に開始", "time"],
    ["avoid_note", "避けたいこと・補足（200字まで）", "textarea"],
  ], prefs, saved, {idField: "patient_id", request: (row, values) => ({op: "patient-preferences.update",
    body: {patient: row.patient_id, expected_version: row.version, values}})});
  form.classList.add("coordination-prefs");
  form.prepend(el("p", "希望の曜日や時間帯から外れる予定には注意が出ます。指定しない項目は空欄のまま保存できます。", "hc-quiet coordination-help"));
  form.querySelector("textarea").maxLength = 200;
  return form;
}

function externalTime(row) {
  if (!row.start_time) return row.end_time ? `${row.end_time}まで（開始未定）` : "時刻未定";
  return row.start_time + (row.end_time ? "〜" + row.end_time : "から");
}
function externalPeriod(row) {
  return row.rule ? `${recurrenceText(row)}　${recurrencePeriod(row)}` : `${dayLabel(row.start_date)}（1回だけ）`;
}
function externalVisitForm(patient, data, organizations, saved) {
  const choices = Object.fromEntries(organizations.map(org => [org.organization_id, organizationLabel(org, organizations)]));
  const spec = [
    ["kind", "訪問の種類（必須）", "select", {"": "種類を選択", ...data.kinds}],
    ["organization_id", "事業所", "organization", {"": "指定しない", ...choices}],
    ["start_date", "開始日（必須）", "date"],
    ["start_time", "開始時刻", "time"], ["end_time", "終了時刻", "time"],
    ["rule", "繰り返し", "select", data.rules], ["weekday", "曜日", "select", weekdayChoices()],
    ["end_date", "終了日（この日も含む）", "date"], ["note", "メモ（200字まで）", "textarea"],
  ];
  const prepare = async values => {
    if (!hc.actor) throw new Error(HC_ERRORS.actor_required);
    values.weekday = recurrenceWeekday(values);
    if (!values.rule) values.end_date = "";
    if (values.start_time && values.end_time && values.end_time <= values.start_time) {
      throw Object.assign(new Error("終了時刻は開始時刻より後にしてください。"), {fields: ["end_time"]});
    }
    const fields = [patientRef(patient), ["種類", data.kinds[values.kind]],
      ["事業所", choices[values.organization_id] || "指定なし"], ["日程", externalPeriod(values)], ["時刻", externalTime(values)], ["メモ", values.note]];
    const shared = data.items.some(row => row.from_facility && row.kind === values.kind && row.organization_id === values.organization_id);
    return await reviewAction({title: "他の事業所の訪問を登録", fields,
      description: shared ? "この患者には、同じ種類・事業所の施設共通予定に代わって、個別の予定が表示されます。" : "この患者の個別予定として登録します。",
      accept: "個別予定を登録"}) ? {} : null;
  };
  const form = recordForm("external-visit", spec, null, saved, {prepare, idField: "external_id",
    fixed: {patient_id: patient.patient_id}, defaults: {organization_id: "", rule: ""}, createLabel: "登録内容を確認"});
  form.querySelector("textarea").maxLength = 200;
  return recurrenceFields(form);
}

function organizationLabel(org, items) {
  const same = items.some(item => item.organization_id !== org.organization_id && item.name === org.name);
  return same ? `${org.name}（事業所ID ${org.organization_id}）` : org.name;
}

function externalEndLabel(shared, withdraw) {
  if (withdraw) return shared ? "施設共通の予定を取り下げる" : "個別予定を取り下げる";
  return shared ? "施設共通の終了日を設定" : "終了日を設定";
}

function externalEnd(patient, row, kind, org, withdraw) {
  const shared = Boolean(row.from_facility);
  const target = shared ? `${row.facility_name}（施設ID ${row.facility_id}）の共通予定` : "この患者の個別予定";
  const limit = row.end_date ? shiftDay(row.end_date, -1) : "";
  const first = row.start_date > siteToday() ? row.start_date : siteToday();
  const day = withdraw ? null : reviewDate("最終日（この日も含む）", first, {min: first, max: limit});
  const action = withdraw ? "取り下げる" : "終了日を設定";
  const title = externalEndLabel(shared, withdraw);
  const scope = shared ? "この予定を共有するほかの入居者にも反映されます。" : "";
  return {
    op: "external-visit.update",
    body: values => ({id: row.external_id, patient: patient.patient_id, expected_version: row.version, values}),
    review: {title,
      fields: [patientRef(patient), ["変更する範囲", target], ["種類", kind], ["事業所", org],
        ["現在の日程", externalPeriod(row)], ["時刻", externalTime(row)]],
      description: scope + (withdraw ? "予定を一覧から外します。" : "最終日の翌日から繰り返しを止めます。") +
        (row.kind === "house_call" ? "登録済みの同行予定や実施記録は変わりません。" : "実施記録は変わりません。"),
      controls: day ? [day.node] : [],
      collect: () => withdraw ? {active: 0} : {end_date: day.input.value}, accept: shared ? title : action},
    saved: withdraw ? `${target}を取り下げました。` : `${target}の終了日を設定しました。`,
  };
}

// Only modules that can actually register an accompanying visit expose the action.
function accompanyForm(patient, row, org, op, saved) {
  const params = {id: row.external_id, patient: patient.patient_id};
  const suggestions = el("div", null, "coordination-days");
  const read = async () => {
    suggestions.replaceChildren(el("span", "往診日を確認しています…", "hc-quiet", {role: "status"}));
    let preview;
    try {
      preview = await api("hc/external-visit-occurrences", params);
    } catch (error) {
      suggestions.replaceChildren(readProblem("往診日の候補を読み込めませんでした。", error, read));
      return;
    }
    if (preview.version !== row.version) {suggestions.textContent = HC_ERRORS.version_conflict; return;}
    const dates = preview.dates.slice(0, 5);
    suggestions.replaceChildren(el("span", dates.length ? "次の往診日" : "直近の往診日はありません。", "hc-quiet"));
    for (const day of dates) suggestions.append(el("button", dayLabel(day), "button", {type: "button", onclick: () => {
      date.value = day;
      date.dispatchEvent(new Event("input", {bubbles: true})); date.dispatchEvent(new Event("change", {bubbles: true}));
      person.focus();
    }}));
  };
  const prepare = async values => {
    if (!hc.actor) throw new Error(HC_ERRORS.actor_required);
    const actor = hc.actor;
    const preview = await api("hc/external-visit-occurrences", {...params, date: values.date});
    if (!form.isConnected || hc.actor !== actor) return null;
    if (preview.version !== row.version) throw new Error(HC_ERRORS.version_conflict);
    const [day] = preview.days;
    if (!day) throw Object.assign(new Error("この日は往診予定がありません。日程を確認して、往診日を選び直してください。"), {fields: ["date"]});
    const fields = [patientRef(patient), ["事業所", org], ["同行日", longDay(day.date)], ["開始時刻", row.start_time || "未定"],
      ["同行する職員", staffLabel(values.staff_id)]];
    const notes = [];
    if (day.date < preview.today) notes.push("過去の日付です。");
    if (day.existing || day.absence_kind) notes.push("同日の予定や不在期間を確認してください。");
    const accepted = await reviewAction({title: "往診同行の予定を確認", fields,
      controls: day.existing || day.absence_kind ? [visitReviewList([day], "同日の記録")] : [],
      description: notes.join("") + "この日の同行を訪問予定に1件追加します。", accept: "訪問予定に追加"});
    return accepted ? {...params, expected_version: row.version, expected_day: day} : null;
  };
  const form = recordForm("external-visit.accompany", [
    ["date", "同行する往診日（必須）", "date"], ["staff_id", "同行する職員（必須）", "staff"],
  ], null, saved, {idField: "visit_id", prepare, createLabel: "同行内容を確認", request: (_, values, extra) => ({op, body: {...extra, ...values}})});
  const date = form.querySelector("input"), person = form.querySelector("select");
  date.required = true; person.required = true;
  person.firstChild.textContent = "職員を選択";
  form.prepend(suggestions); read();
  return form;
}

function externalEntry(patient, row, data, organizations, reload, visits) {
  const kind = data.labels?.[row.kind] || data.kinds[row.kind] || "外部の予定";
  const source = organizations.find(item => item.organization_id === row.organization_id);
  const org = source ? organizationLabel(source, organizations) : row.organization_id ? `事業所ID ${row.organization_id}（名称を確認できません）` : "事業所の指定なし";
  const shared = Boolean(row.from_facility);
  const past = row.rule ? Boolean(row.end_date && row.end_date < siteToday()) : row.start_date < siteToday();
  const entry = el("article", null, "ledger-entry coordination-entry");
  const title = el("h4", kind);
  title.append(chip(shared ? "施設共通" : "個別", shared ? "warn" : ""));
  if (past) title.append(chip("期間終了", "muted"));
  entry.append(title, el("p", org), el("p", null, "hc-quiet", el("span", externalPeriod(row) + "　"), el("span", externalTime(row), "external-time")));
  if (shared) entry.append(el("p", `${row.facility_name}（施設ID ${row.facility_id}）のほかの入居者とも共有します。`, "hc-quiet"));
  if (row.note) entry.append(el("p", row.note, "hc-note"));
  if (shared && row.facility_read_only) {
    if (!past) entry.append(el("p", "起動時に指定した患者の範囲では、施設共通の予定を変更できません。", "hc-quiet"));
    return entry;
  }
  const actions = recordActions(`${kind}の操作`, reload);
  const accompany = hc.meta.modules.map(module => hc.modules[module.name]?.accompany).find(Boolean);
  let join;
  if (!shared && row.kind === "house_call" && accompany && !past) {
    join = adder("同行の訪問を予定する", () => accompanyForm(patient, row, org, accompany, async () => {
      join.close(); await visits();
    }));
    actions.controls.append(join.button);
  }
  const addEnd = withdraw => actions.controls.append(el("button", externalEndLabel(shared, withdraw), "text-button", {type: "button",
    onclick: () => actions.submit(externalEnd(patient, row, kind, org, withdraw))}));
  const first = row.start_date > siteToday() ? row.start_date : siteToday();
  if (row.rule && (!row.end_date || first < row.end_date)) addEnd(false);
  if (row.start_date >= siteToday()) addEnd(true);
  if (actions.controls.children.length) entry.append(actions.box);
  if (join) entry.append(join.area);
  return entry;
}

function externalVisitSection(patient, current, visits, readPart = api) {
  const title = "他の事業所の訪問";
  const reads = sectionRuntime({turn: 0}, "turn");
  return registerSection(title, async (box, reload) => {
    const read = reads.begin(current);
    if (!box.childElementCount) box.append(el("p", "他の事業所の予定を読み込んでいます…", "hc-quiet", {role: "status"}));
    const [schedule, directory] = await Promise.allSettled([
      readPart("hc/external-visits", {patient: patient.patient_id}), readPart("hc/organizations", {}),
    ]);
    if (!read.current() || preserveEditors(box, reload, title)) return;
    if (schedule.status !== "fulfilled") {
      box.replaceChildren(readProblem("他の事業所の予定を読み込めませんでした。", schedule.reason, reload));
      return;
    }
    const data = schedule.value;
    const organizations = directory.value?.items || [];
    const rows = data.items.map(row => externalEntry(patient, row, data, organizations, reload, visits));
    if (!rows.length) rows.push(el("p", "他の事業所の予定は登録されていません。", "hc-quiet"));
    if (directory.status === "fulfilled") {
      const add = adder("＋ 個別予定を登録", () => externalVisitForm(patient, data, organizations, reload));
      box.replaceChildren(add.button, add.area, ...rows);
    } else {
      box.replaceChildren(readProblem("事業所の一覧を読み込めませんでした。再読み込み後に個別予定を登録できます。", directory.reason, reload), ...rows);
    }
  });
}
