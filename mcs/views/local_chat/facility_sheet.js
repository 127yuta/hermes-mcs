"use strict";
// The facility's one sheet: every resident of a day with the items the enabled modules add. Read only.
function facilitySheetItem(item) {
  const box = el("li", null, "facility-sheet-item", el("strong", item.label), el("p", item.value));
  if (item.started_on) box.append(el("p", `開始日 ${longDay(item.started_on)}`, "hc-quiet"));
  if (item.caution) box.append(el("p", item.caution, "visit-caution"));
  return box;
}
function facilitySheetResident(row, data, {units, openResident}) {
  const open = el("button", row.display_name, "text-button resident-name", {type: "button",
    "aria-label": `${row.display_name}（患者ID ${row.patient_id}）の患者情報を開く`,
    onclick: () => openResident(row.patient_id)});
  open.dataset.patientId = String(row.patient_id);
  const info = el("div", null, "resident-info", el("div", null, "resident-heading", open),
    el("p", residencyLabel(row, units), "hc-quiet"));
  for (const module of data.modules) {
    const items = row.modules[module.module] || [];
    info.append(el("h4", module.label), items.length ? el("ul", null, "facility-sheet-items", ...items.map(facilitySheetItem)) :
      el("p", "項目はありません。", "hc-quiet"));
  }
  // A module that could not be read is said beside each resident too: silence would read as "no change".
  for (const module of data.unavailable) info.append(el("p", `${module.label}の項目は読み込めませんでした。`, "visit-caution"));
  return el("li", null, "resident-entry", info);
}
function facilitySheetView(data, place, retry) {
  const box = el("div", null, "facility-sheet-body");
  const rows = scopedRows(data.items, "patient"), hidden = data.items.length - rows.length;
  if (data.unavailable.length) box.append(readProblem(`${data.unavailable.map(row => row.label).join("、")}の項目を読み込めませんでした。`, null, retry));
  box.append(el("p", `入居者 ${rows.length}人`, "hc-quiet", {role: "status"}));
  if (data.outside) box.append(el("p", "MCSの表示範囲の外に、表示していない入居者がいます。", "hc-quiet"));
  if (hidden) box.append(el("p", `選択中の範囲の外の入居者　${hidden}人`, "hc-quiet"));
  if (!data.modules.length && !data.unavailable.length) box.append(el("p", "表示できる項目はありません。", "hc-quiet"));
  else if (rows.length) box.append(el("ul", null, "facility-rows", ...rows.map(row => facilitySheetResident(row, data, place))));
  return box;
}
// ``openResident`` opens a resident's chart with the way back to this facility (facilities.js).
// ``left``: the day and unit shown before that trip; ``drawn`` puts the reader back when the first read lists
// the residents. That read alone may do so: after a failure or a change of day, the old place no longer applies.
function facilitySheet(facility, openResident, left = null, drawn = null) {
  const host = el("div", null, "facility-sheet"), body = el("div");
  const dayField = field(["day", "日付", "date"], left?.day || siteToday(), "facility-sheet"), day = dayField.querySelector("input");
  const units = {"": "すべてのユニット"};
  const unitField = field(["unit", "ユニット", "select", units], "", "facility-sheet"), unit = unitField.querySelector("select");
  for (const row of facility.units.filter(row => row.active)) unit.append(el("option", row.name, "", {value: String(row.unit_id)}));
  // A unit that has ended meanwhile is no longer offered: every unit stays chosen.
  if (left && [...unit.options].some(option => option.value === left.unit)) unit.value = left.unit;
  const open = id => openResident(id, {day: day.value, unit: unit.value});
  let turn = 0;
  const read = async () => {
    const request = ++turn, current = () => request === turn && host.isConnected;
    const restore = drawn;
    drawn = null;
    if (!day.value) {body.replaceChildren(el("p", "日付を入れてください。", "hc-quiet", {role: "status"})); return;}
    body.replaceChildren(el("p", "申し送り項目を読み込んでいます…", "hc-quiet", {role: "status"}));
    const query = {facility: facility.facility_id, day: day.value};
    if (unit.value) query.unit = unit.value;
    try {
      const data = await api("hc/facility-sheet", query);
      if (!current()) return;
      body.replaceChildren(facilitySheetView(data, {units: facility.units, openResident: open}, read));
      restore?.(host);
    } catch (error) {
      if (current()) body.replaceChildren(readProblem("申し送り項目を読み込めませんでした。", error, read));
    }
  };
  day.onchange = unit.onchange = read;
  host.append(el("div", null, "hc-form", dayField, unitField), body);
  read();
  return host;
}
