"use strict";
// The calendar is computed by the server, using exactly the same rules that write the visits.
const SERIES_RULES = {weekly: "毎週", biweekly: "隔週", monthly: "毎月"};
function recurrenceText(row) {
  if (row.rule === "monthly") {
    const day = dayOf(row.start_date).getUTCDate();
    return `毎月${day}日${day > 28 ? "（短い月は月末）" : ""}`;
  }
  return `${SERIES_RULES[row.rule] || row.rule}${WEEKDAY_LABELS[row.weekday]}曜日`;
}
function recurrencePeriod(row) {
  return `${dayLabel(row.start_date)}から${row.end_date ? dayLabel(row.end_date) + "まで" : "（終了日未定）"}`;
}
function seriesFields(patient, row) {
  return [patientRef(patient), ["繰り返し", recurrenceText(row)], ["期間", recurrencePeriod(row)],
    ["訪問", `${kindLabel(row.kind)}　${row.start_time || "時刻未定"}`], ["担当", staffLabel(row.staff_id)],
    ["除外日", row.exceptions?.map(dayLabel).join("、") || "なし"]];
}
function generationReview(patient, row, days, create) {
  const warnings = days.filter(day => day.existing || day.absence_kind).length;
  const fields = seriesFields(patient, row);
  if (warnings) fields.push(["要確認", `ほかの訪問や不在期間と重なる日が${warnings}日あります。これらの日も登録されます。`]);
  return {
    title: days.length ? `訪問予定を${days.length}件追加しますか` : "繰り返しの条件だけを登録しますか",
    fields,
    description: days.length ? (create ? "予定に追加する日は次のとおりです。除外日を変える場合は「戻る」を押してください。" : "この繰り返しから未登録の訪問日だけを追加します。")
      : "今回追加する日はありません。終了日と除外日を確認してください。",
    controls: days.length ? [visitReviewList(days, "追加する訪問日")] : [],
    accept: days.length ? `${days.length}件を追加` : "条件だけを登録",
  };
}
async function seriesDecision(patient, row, action) {
  const preview = await api("hc/series", {patient: patient.patient_id, id: row.series_id, action});
  if (preview.version !== row.version) return {notice: "繰り返しの条件が変わっています。一覧を更新してください。", stale: true};
  const body = {id: row.series_id, expected_version: row.version};
  if (action === "generate") {
    if (!preview.days.length) return {notice: "今回追加できる訪問日はありません。登録済みの日と除外日は追加されません。"};
    return {op: "series.generate", body: {...body, expected_days: preview.days},
      review: generationReview(patient, row, preview.days, false), saved: `訪問予定を${preview.days.length}件追加しました。`};
  }
  const count = preview.future.length, kept = preview.under_way || [];
  return {
    op: "series.stop", body: {...body, expected_digest: preview.digest},
    review: {
      title: "繰り返しを終了しますか", fields: [...seriesFields(patient, row), ["中止する予定", `${count}件`]],
      description: `${dayLabel(preview.today)}以降のこの繰り返しを終了します。実施済みの訪問と昨日までの記録は残ります。`,
      controls: [...(count ? [visitReviewList(preview.future, "中止する訪問予定")] : []), ...underWayVisits(kept)],
      accept: count ? `${count}件を中止して終了` : "繰り返しを終了",
    },
    saved: `繰り返しを終了しました。訪問予定の中止は${count}件です。${kept.length ? `進行の記録がある${kept.length}件は残しています。` : ""}`,
  };
}
async function patientSeries(box, patient, reload, current, readPart = api) {
  const result = await readPart("hc/series", {patient: patient.patient_id}).catch(() => null);
  if (!current()) return;
  if (!result) {box.replaceChildren(readProblem("繰り返しの訪問を読み込めませんでした。", null, reload)); return;}
  if (!result.items.length) {box.replaceChildren(el("p", "繰り返しの予定はありません。", "hc-quiet")); return;}
  const entries = result.items.map(row => {
    const label = recurrenceText(row);
    const entry = el("article", null, "ledger-entry");
    const title = el("h4", `${label}　${row.start_time || "時刻未定"}`);
    const past = row.end_date && row.end_date < siteToday();
    if (row.stopped_at || past) title.append(chip(row.stopped_at ? "終了" : "期間終了", "muted"));
    entry.append(title, el("p", `${kindLabel(row.kind)}　${staffLabel(row.staff_id)}`), el("p", recurrencePeriod(row), "hc-quiet"));
    if (row.exceptions.length) entry.append(el("p", `除外日　${row.exceptions.map(dayLabel).join("、")}`, "hc-quiet"));
    if (row.note) entry.append(el("p", row.note, "hc-note"));
    if (!row.stopped_at) {
      const actions = recordActions(`${label}の訪問`, reload);
      const retired = row.staff_active === false ||
        (row.staff_active == null && hc.staff.some(s => s.staff_id === row.staff_id && !s.active));
      if (!past && retired) {
        entry.append(el("p", "担当職員が退職しています。次の予定を作る前に担当を変更してください。"));
        const picker = pickList([["", "担当を選択"], ["none", "未定"],
          ...hc.staff.filter(s => s.active && s.staff_id !== row.staff_id).map(s => [s.staff_id, staffLabel(s.staff_id)])]);
        picker.setAttribute("aria-label", "新しい担当職員");
        const change = el("button", "担当を変更", "button", {type: "button", onclick: () => {
          if (!picker.value) return;
          const staff_id = picker.value === "none" ? null : Number(picker.value);
          return actions.submit({op: "series.update",
            body: {id: row.series_id, expected_version: row.version, values: {staff_id, new_visits_only: true}},
            review: {title: "繰り返しの担当を変更しますか", fields: [...seriesFields(patient, row), ["新しい担当", staffLabel(staff_id)]],
              description: "これから追加する訪問に適用します。登録済みの訪問は変わりません。", accept: "担当を変更"},
            saved: "担当を変更しました。次の予定を確認してください。"});
        }});
        change.disabled = true;
        picker.onchange = () => {change.disabled = !picker.value;};
        actions.controls.append(picker, change);
      } else if (!past) actions.controls.append(el("button", "次の予定を確認", "button", {type: "button",
        onclick: () => actions.submit(() => seriesDecision(patient, row, "generate"))}));
      actions.controls.append(el("button", "繰り返しを終了", "text-button", {type: "button",
        onclick: () => actions.submit(() => seriesDecision(patient, row, "stop"))}));
      entry.append(actions.box);
    }
    return entry;
  });
  box.replaceChildren(...entries);
}

// Browser date inputs silently clear invalid values. Refuse the entire draft before assigning any of them.
function recurrenceDate(value) {
  return /^\d{4}-\d{2}-\d{2}$/.test(value) && !value.startsWith("0000") &&
    Number.isFinite(dayOf(value).getTime()) && shiftDay(value, 0) === value;
}

// A date input can add several exceptions. An uncommitted date in it is included in the review too.
function exceptionPicker(input) {
  const list = el("div", null, "exception-dates", {role: "group", "aria-label": "除外する日"});
  const add = el("button", "除外日に追加", "button", {type: "button"});
  const field = input.closest(".hc-field");
  const stored = el("input", null, "", {type: "hidden", value: "", "data-draft-dates": ""});
  stored.draftAccept = value => value === "" || value.split(",").every((day, i, days) =>
    recurrenceDate(day) && (!i || days[i - 1] < day));
  const dates = () => new Set(stored.value ? stored.value.split(",") : []);
  const group = el("div", null, "exception-picker");
  field.after(group); field.remove(); group.append(field, add, list, stored);
  const update = days => {
    stored.value = [...days].sort().join(",");
    stored.dispatchEvent(new Event("input", {bubbles: true}));
  };
  stored.addEventListener("input", () => {
    const days = dates();
    list.replaceChildren();
    for (const day of days) {
      const remove = el("button", `${dayLabel(day)}を外す`, "text-button", {type: "button"});
      remove.onclick = () => {days.delete(day); update(days); input.focus();};
      list.append(remove);
    }
  });
  add.disabled = true;
  input.addEventListener("input", () => {add.disabled = !input.value;});
  add.onclick = () => {
    if (!input.value || !input.reportValidity()) return;
    const days = dates().add(input.value); input.value = "";
    // WebKit can keep a cleared date invalid after a leap day until validity is recomputed.
    input.setCustomValidity(""); add.disabled = true; update(days); input.focus();
  };
  return () => [...dates().add(input.value)].filter(Boolean).sort();
}

function weekdayChoices() {
  return Object.fromEntries(WEEKDAY_LABELS.map((day, index) => [String(index), `${day}曜日`]));
}
function recurrenceWeekday({start_date, rule, weekday}) {
  if (!rule) return null;
  return rule === "monthly" ? (dayOf(start_date).getUTCDay() + 6) % 7 : Number(weekday);
}

function seriesForm(patient, onSaved) {
  const spec = [
    ["start_date", "開始日（必須）", "date"], ["end_date", "終了日（この日も含む）", "date"],
    ["start_time", "開始時刻", "time"], ["rule", "間隔", "select", SERIES_RULES],
    ["weekday", "曜日", "select", weekdayChoices()], ["kind", "訪問の種類（必須）", "select", {"": "選択してください", ...plannedVisitKinds()}],
    ["staff_id", "担当職員", "staff"], ["exceptions", "除外する日", "date"],
  ];
  const prepare = async values => {
    if (!hc.actor) throw new Error(HC_ERRORS.actor_required);
    const {start_date, end_date, rule} = values;
    values.weekday = recurrenceWeekday(values);
    values.exceptions = exceptions();
    if (values.exceptions.some(day => day < start_date || end_date && day > end_date)) {
      throw Object.assign(new Error("除外日は繰り返しの期間内で選んでください。"), {fields: ["exceptions"]});
    }
    const actor = hc.actor;
    const plan = await api("hc/series", {patient: patient.patient_id, start_date, end_date, rule, weekday: values.weekday});
    if (!form.isConnected || actor !== hc.actor) return null;
    const days = plan.days.filter(day => !values.exceptions.includes(day.date));
    return await reviewAction(generationReview(patient, values, days, true)) ? {expected_days: days} : null;
  };
  const form = recordForm("series", spec, null, async result => {
    showNotice(`繰り返しの条件を登録し、訪問予定を${result.created}件追加しました。`, "done");
    await onSaved();
  }, {fixed: {patient_id: patient.patient_id}, prepare, createLabel: "訪問日を確認"});
  const exceptions = exceptionPicker(form.querySelector('[name="exceptions"]'));
  recurrenceFields(form);
  bindEditorDraft(form, ["recurrence", patient.patient_id, patient.version]);
  return form;
}

// The starting day suggests the weekday until the user explicitly picks one.
function recurrenceFields(form) {
  form.classList.add("series-form");
  const pick = key => form.querySelector(`[name="${key}"]`);
  const start = pick("start_date"), end = pick("end_date"), rule = pick("rule"), weekday = pick("weekday");
  start.required = true; pick("kind").required = true;
  for (const input of form.querySelectorAll('input[type="date"]')) input.draftAccept = recurrenceDate;
  rule.dataset.draftChange = "true";
  // An external visit starts as a one-off, with the last day disabled until a rule is chosen.
  if (!rule.value) end.draftEnabledBy = {select: rule, allows: values => Boolean(values.get(rule))};
  // A manual Monday can equal the default and be absent from a sparse draft.
  // Restore the choice flag before the starting date emits its input event.
  const selected = el("input", null, "", {type: "checkbox", hidden: true, "data-draft-choice": ""});
  form.append(selected);
  const hint = el("p", null, "hc-quiet series-hint", {role: "status"});
  weekday.closest(".hc-field").after(hint);
  const sync = () => {
    end.min = start.value;
    if (!selected.checked) weekday.value = start.value ? String((dayOf(start.value).getUTCDay() + 6) % 7) : "0";
    const monthly = rule.value === "monthly";
    end.closest(".hc-field").hidden = !rule.value;
    end.disabled = !rule.value;
    weekday.closest(".hc-field").hidden = !rule.value || monthly;
    hint.hidden = !monthly;
    hint.textContent = monthly ? "毎月、開始日と同じ日付に訪問します。その日がない月は月末になります。" : "";
  };
  weekday.addEventListener("change", () => {selected.checked = true;});
  start.addEventListener("input", sync); rule.addEventListener("change", sync); sync();
  return form;
}
