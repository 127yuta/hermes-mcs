"use strict";
// Editing the room and ending the stay are deliberately different forms, including their Enter keys.
function residencyLabel(stay, units) {
  const unit = stay.unit_id ? units.find(row => row.unit_id === stay.unit_id)?.name || `ユニットID ${stay.unit_id}` : "ユニットなし";
  return [unit, stay.room_label || "居室未登録", stay.round_order ? `巡回順 ${stay.round_order}` : "巡回順未定"].join("　");
}

// The directory has one current stay per patient, but can hold several future moves for the same person.
function residencySummary(current, future) {
  return `入居中 ${current}人` + (future ? `　入居予定 ${future}件` : "");
}

function residencyForm(facility, patients, stay, reload) {
  const form = el("form", null, "placement-form");
  const active = facility.units.filter(row => row.active || row.unit_id === stay?.unit_id);
  const units = {"": "ユニットなし"};
  const unitField = field(["unit", "ユニット", "select", units], "", "placement");
  const unit = unitField.querySelector("select");
  for (const row of active) unit.append(el("option", row.name, "", {value: String(row.unit_id)}));
  const scopeUnit = hc.scope.startsWith("unit:") ? Number(hc.scope.slice(5)) : null;
  unit.value = String(stay ? stay.unit_id || "" : active.find(row => row.unit_id === scopeUnit)?.unit_id || "");
  const who = !stay && field(["patient", "入居する患者（必須）", "select", {"": "患者を選択してください"}], "", "placement");
  const select = who && who.querySelector("select");
  if (select) {
    select.required = true;
    for (const person of patients) {
      const status = person.status && person.status !== "active" ? `・利用${PATIENT_STATUS[person.status] || person.status}` : "";
      select.append(el("option", `${person.name}（患者ID ${person.patient_id}）${status}`, "", {value: String(person.patient_id)}));
    }
  }
  const start = field(["started_on", "入居開始日（必須）", "date"], stay?.started_on || siteToday(), "placement");
  const room = field(["room_label", "居室"], stay?.room_label, "placement");
  const order = field(["round_order", "巡回順", "number"], stay?.round_order, "placement");
  const note = field(["note", "入居メモ", "textarea"], stay?.note, "placement");
  const first = start.querySelector("input"), place = room.querySelector("input"), position = order.querySelector("input");
  const memo = note.querySelector("textarea");
  first.required = true; place.maxLength = 30; position.min = "1"; position.max = "9999"; memo.maxLength = 200;
  if (stay?.ended_on) first.max = stay.ended_on;
  const action = stay ? "入居の変更を確認" : "入居内容を確認";
  const save = recordActions(action, reload);
  const grid = el("div", null, "hc-form", ...(who ? [who] : []), unitField, start, room, order, note);
  save.controls.append(grid, el("button", action, "button button-primary", {type: "submit"}));
  form.append(save.box);
  const clearDraft = guardForm(form, stay ? "入居の変更" : "入居の登録");
  bindEditorDraft(form, ["residency", facility.facility_id, facility.version, stay ? "edit" : "new",
    stay?.residency_id, stay?.version, stay?.patient_id, stay ? null : patients.map(row => [row.patient_id, row.version])]);
  form.onsubmit = event => {
    event.preventDefault();
    const person = stay || patients.find(row => row.patient_id === Number(select.value));
    if (!person) {save.message.textContent = "患者を選択してください。"; select.focus(); return;}
    const values = {started_on: first.value, unit_id: unit.value ? Number(unit.value) : null,
      room_label: place.value.trim(), round_order: position.value ? Number(position.value) : null, note: memo.value.trim()};
    const body = stay ? {id: stay.residency_id, expected_version: stay.version, values} :
      {values: {...values, patient_id: person.patient_id, facility_id: facility.facility_id}};
    const fields = [patientRef(person), facilityRef(facility)];
    const details = row => `${longDay(row.started_on)}から　${residencyLabel(row, facility.units)}`;
    if (stay) fields.push(["変更前", details(stay)]);
    fields.push([stay ? "変更後" : "入居先", details(values)]);
    if (stay?.ended_on) fields.push(["最終日（変更なし）", longDay(stay.ended_on)]);
    if (values.note || stay?.note) fields.push(["入居メモ", values.note || "なし"]);
    return save.submit({op: stay ? "residency.update" : "residency.start", body, clearDraft,
      saved: stay ? "入居情報を変更しました。" : `入居を登録しました。${afterReturnMessage({event: "residency.start", patient_id: person.patient_id, facility_id: facility.facility_id})}`,
      review: {title: action, fields, accept: stay ? "入居を保存" : "入居を登録"}});
  };
  return form;
}

function departureForm(facility, stay, reload) {
  const form = el("form", null, "departure-form", {"aria-label": `${stay.name}の退去`});
  const end = field(["ended_on", "入居の最終日（必須）", "date"], "", "departure");
  const last = end.querySelector("input");
  last.min = stay.started_on; last.required = true;
  const save = recordActions("退去を記録", reload);
  save.controls.append(el("p", "最終日も入居中として扱います。「入居の変更」とは別に記録します。", "hc-quiet"),
    end, el("button", "退去の内容を確認", "button", {type: "submit"}));
  form.append(save.box);
  const clearDraft = guardForm(form, "退去の記録");
  bindEditorDraft(form, ["residencyEnd", facility.facility_id, facility.version,
    stay.residency_id, stay.version, stay.patient_id]);
  form.onsubmit = event => {
    event.preventDefault();
    if (!last.value || last.value < stay.started_on) {
      save.message.textContent = "入居開始日以降の最終日を入力してください。"; last.focus(); return;
    }
    const room = stay.started_on > siteToday() ? "入居予定の居室" : "現在の居室";
    return save.submit({op: "residency.end", body: {id: stay.residency_id, ended_on: last.value, expected_version: stay.version},
      clearDraft, saved: "入居の最終日を記録しました。",
      review: {title: "退去の内容を確認", fields: [patientRef(stay), facilityRef(facility),
        [room, residencyLabel(stay, facility.units)], ["入居開始日", longDay(stay.started_on)], ["最終日", longDay(last.value)]],
        description: "最終日の翌日から、この施設の入居者として表示されなくなります。", accept: "退去を記録"}});
  };
  return form;
}

function residentsPanel(facility, register, reload) {
  const body = el("div", null, "facility-residents");
  const load = typeof register === "function" ? register : null;
  let patients = load ? null : register;
  const names = residentNamer(facility.residencies), today = siteToday();
  const add = adder("入居を登録", () => residencyForm(facility, patients, null, reload));
  add.button.disabled = true;
  const list = el("ul", null, "facility-rows");
  const query = el("input", null, "", {type: "search", "aria-label": "入居者を絞り込む", autocomplete: "off",
    placeholder: "氏名・居室・ユニット・患者ID"});
  const controls = el("div", null, "facility-tools", query, add.button);
  const summary = el("p", "", "hc-quiet", {role: "status"});
  body.append(controls, add.area);
  const note = el("div", null, "hc-quiet");
  const scope = hc.scope, view = hc.view;
  function ready() {
    add.button.disabled = !patients?.length;
    if (!patients) note.replaceChildren(readProblem("患者一覧を取得できないため、新しく入居を登録できません。", null, load ? read : reload));
    else if (!patients.length) note.textContent = "現在の範囲で入居を登録できる患者はいません。";
    else note.remove();
  }
  async function read() {
    if (note.contains(document.activeElement)) query.focus({preventScroll: true});
    note.replaceChildren(el("span", "登録用の患者一覧を読込中…", "is-loading", {role: "status"}));
    const rows = await load().catch(() => null);
    if (!body.isConnected || hc.view !== view || hc.scope !== scope) return;
    patients = rows;
    ready();
  }
  body.append(note);
  if (load) void read();
  else ready();
  body.append(summary, list);
  const rows = facility.residencies.map(stay => {
    const name = el("button", names(stay), "text-button resident-name", {type: "button",
      "aria-label": `${names(stay)}（患者ID ${stay.patient_id}）の患者情報を開く`, onclick: () => openPatient(stay.patient_id)});
    const head = el("div", null, "resident-heading", name, el("span", `患者ID ${stay.patient_id}`, "hc-quiet"));
    const future = stay.started_on > today;
    if (future) head.append(chip("入居予定"));
    if (!future && stay.absence_kind) head.append(chip(absentLabel(stay.absence_kind), "warn"));
    const where = residencyLabel(stay, facility.units);
    const when = `${dayLabel(stay.started_on)}から` + (stay.ended_on ? `　${dayLabel(stay.ended_on)}まで` : "");
    const info = el("div", null, "resident-info", head, el("p", where), el("p", when, "hc-quiet"));
    if (stay.note) info.append(el("p", stay.note, "hc-note"));
    const item = el("li", null, "resident-entry", info);
    const edit = adder("入居の変更", () => residencyForm(facility, patients, stay, reload));
    const actions = el("div", null, "resident-actions", edit.button);
    if (!future && typeof chatOpenButton === "function" && chatFlowAvailable()) actions.append(chatOpenButton(stay.patient_id, names(stay)));
    item.append(actions, edit.area);
    if (!stay.ended_on) {
      const leave = adder("退去の記録", () => departureForm(facility, stay, reload));
      leave.button.className = "text-button"; actions.append(leave.button); item.append(leave.area);
    }
    list.append(item);
    return {item, future, key: directoryKey(`${names(stay)} ${where} ${stay.patient_id}`)};
  });
  const filter = () => {
    const key = directoryKey(query.value);
    let current = 0, future = 0;
    for (const row of rows) {
      row.item.hidden = !row.key.includes(key) && !hasEditors(row.item);
      if (row.item.hidden) continue;
      if (row.future) future++;
      else current++;
    }
    const shown = key ? `表示 ${current + future} / ${rows.length}件（編集中の方を含む）　` : "";
    summary.textContent = rows.length ? shown + residencySummary(current, future) : "入居中・入居予定の方はいません。";
  };
  query.oninput = filter;
  filter();
  return body;
}
