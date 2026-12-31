"use strict";
// Read and review the actual residents of one unit on one date. A late response cannot change the selection.
function roundForm(facility, reload = () => showFacilities(facility.facility_id, "plan")) {
  const units = facility.units.filter(row => row.active && (!hc.scope.startsWith("unit:") || hc.scope === `unit:${row.unit_id}`));
  if (!units.length) return el("p", "「ユニット」で棟やフロアを登録すると、ユニットごとの巡回を作れます。", "hc-quiet");
  const form = el("form", null, "round-form");
  const unit = pickList(units.map(row => [row.unit_id, row.name]));
  unit.value = String(units[0].unit_id); unit.required = true; unit.setAttribute("aria-label", "巡回するユニット");
  const dateField = field(["round_date", "巡回日（必須）", "date"], siteToday(), "plan");
  const date = dateField.querySelector("input"); date.required = true;
  const kindChoices = plannedVisitKinds();
  const spec = [["start_time", "開始時刻", "time"], ["staff_id", "担当", "staff"], ["kind", "訪問種別", "select", kindChoices],
    ["note", "巡回メモ", "textarea"]];
  const grid = el("div", null, "hc-form", el("label", null, "hc-field", el("span", "ユニット（必須）"), unit), dateField);
  for (const item of spec) grid.append(field(item, item[0] === "kind" ? Object.keys(kindChoices)[0] : null, "plan"));
  grid.querySelector("textarea").maxLength = 500;
  const status = el("p", "", "hc-quiet", {role: "status"});
  const choices = el("div", null, "round-residents");
  const submit = el("button", "巡回内容を確認", "button button-primary", {type: "submit", disabled: true});
  const save = recordActions("巡回を登録", reload);
  save.controls.append(grid, el("p", "ユニットや巡回日を変えると、入居者の選択が初期状態に戻ります。入院・外泊・休止中や利用終了の方は、最初は選択されません。", "hc-quiet"),
    choices, el("div", null, "facility-tools", status, submit));
  form.append(save.box);
  const clearDraft = guardForm(form, "巡回の登録");
  bindEditorDraft(form, ["roundCreate", facility.facility_id, facility.version]);
  let turn = 0, seen = null, picks = [];
  let restored = false;
  const selected = () => picks.filter(pick => pick.check.checked);
  const counted = () => {
    const count = selected().length;
    submit.disabled = !seen || count < 1 || count > 200;
    status.textContent = seen && picks.length ? `${count} / ${picks.length}人を選択` +
      (!count ? "　訪問する方を選んでください。" : count > 200 ? "　一度に選べるのは200人までです。" : "") : "";
  };
  const matches = data => data?.digest && data.round_date === date.value && data.unit_id === Number(unit.value) &&
    data.facility_id === facility.facility_id && data.facility_name === facility.name &&
    data.unit_name === units.find(row => row.unit_id === data.unit_id)?.name;
  const residents = async () => {
    const request = ++turn, scope = hc.scope;
    seen = null; picks = []; counted(); save.message.textContent = "";
    if (!date.value || !unit.value) {
      choices.replaceChildren(el("p", "ユニットと巡回日を選んでください。", "hc-quiet")); return;
    }
    choices.replaceChildren(el("p", "この日の入居者を確認しています…", "hc-quiet", {role: "status"}));
    const data = await api("hc/round-candidates", {facility: facility.facility_id, unit: unit.value, date: date.value}).catch(() => null);
    if (request !== turn || !form.isConnected || hc.scope !== scope) return;
    if (!data) {choices.replaceChildren(readProblem("この日の入居者を読み込めませんでした。", null, residents)); return;}
    if (!matches(data)) {
      choices.replaceChildren(readProblem("施設・ユニット・巡回日の組み合わせを確認できませんでした。施設の一覧を更新してください。", null,
        () => leaveEditors(form, reload)));
      return;
    }
    seen = data;
    const rows = scopedRows(data.items, "patient");
    const name = residentNamer(rows);
    const group = el("fieldset", null, "plan-candidates", el("legend", `${data.unit_name}　${longDay(date.value)}`));
    if (rows.length !== data.items.length) group.append(el("p", "現在の表示範囲で選べる方だけを表示しています。", "hc-quiet"));
    if (!rows.length) group.append(el("p", "この日の巡回に含められる入居者はいません。", "hc-quiet"));
    picks = rows.map(row => {
      const flags = [];
      if (row.absence_kind) flags.push(absentLabel(row.absence_kind));
      if (row.patient_status && row.patient_status !== "active") flags.push(`利用${PATIENT_STATUS[row.patient_status] || row.patient_status}`);
      const check = el("input", null, "", {type: "checkbox", value: String(row.patient_id), checked: !restored && !flags.length});
      check.setAttribute("data-no-draft", "");
      const label = [name(row), row.room_label || "居室未登録"].join("・");
      const main = el("span", null, "resident-heading", el("strong", label));
      for (const flag of flags) main.append(chip(flag, "warn"));
      main.append(el("span", `患者ID ${row.patient_id}`, "hc-quiet"));
      group.append(el("label", null, "candidate-pick", check, main));
      check.onchange = counted;
      return {row, check, flags, label};
    });
    choices.replaceChildren(group);
    clearDraft.captureAdded();
    counted();
  };
  unit.addEventListener("change", residents); date.addEventListener("change", residents);
  // A restored round must never include residents selected by default in place of the user's choices.
  let refreshing = false;
  form.addEventListener("input", event => {
    if (!event.draftRestored || refreshing) return;
    restored = refreshing = true;
    Promise.resolve().then(() => {
      refreshing = false;
      if (!form.isConnected) return;
      if (!matches(seen)) residents();
      else {
        for (const {check} of picks) check.checked = false;
        counted();
      }
    });
  });
  form.onsubmit = event => {
    event.preventDefault();
    counted();
    if (submit.disabled || !matches(seen)) return;
    const chosen = selected();
    if (chosen.some(pick => !scopeAllowsPatient(pick.row.patient_id))) {
      save.message.textContent = "表示範囲が変わりました。入居者の一覧を更新してください。"; return;
    }
    const values = {...formValues(form, spec), facility_id: facility.facility_id, unit_id: seen.unit_id, round_date: date.value,
      patient_ids: chosen.map(pick => pick.row.patient_id)};
    values.start_time = values.start_time || null;
    const people = el("ol", null, "round-confirm"), alert = chosen.filter(pick => pick.flags.length);
    const controls = [];
    if (alert.length) controls.push(el("p", `${alert.length}人に不在または利用状況の注意があります。訪問できるか確認してください。`, "round-alert"));
    const names = new Map();
    for (const {row, label, flags} of chosen) {
      names.set(row.patient_id, patientRef(row)[1]);
      const item = el("li", null, null, el("strong", label), el("span", `患者ID ${row.patient_id}`, "hc-quiet"));
      for (const flag of flags) item.append(chip(flag, "warn"));
      people.append(item);
    }
    controls.push(people);
    const fields = [facilityRef(facility), ["ユニット", seen.unit_name], ["巡回日", `${longDay(values.round_date)}　${values.start_time || "時刻未定"}`],
      ["担当", assignedName(values.staff_id)], ["訪問種別", kindChoices[values.kind]], ["巡回メモ", values.note || "なし"],
      ["訪問する方", `${chosen.length}人（選択外 ${picks.length - chosen.length}人）`]];
    return save.submit({op: "round.create", body: {values, expected_candidates: seen.digest}, failure: error => roundFailure(error, names),
      review: {title: "巡回の登録を確認", fields, controls, accept: `${chosen.length}人の巡回を登録`},
      onResult: data => {
        clearDraft(); save.controls.disabled = true;
        const round = data.record, own = Number.isSafeInteger(round?.round_id) && round.facility_id === facility.facility_id &&
          round.round_date === values.round_date;
        const open = el("button", own ? "登録した巡回を見る" : "この日の訪問を見る", "button", {type: "button",
          onclick: () => own ? openFacilityRound(facility, round, "plan") : setScreen("visits", {date: values.round_date})});
        save.message.append(el("p", `${chosen.length}人の巡回を登録しました。${roundNotes(data)}`), open,
          el("button", "別の巡回を登録", "text-button", {type: "button", onclick: reload}));
        save.message.focus();
      }});
  };
  residents();
  return form;
}
