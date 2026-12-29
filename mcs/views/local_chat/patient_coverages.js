"use strict";
// A patient's insurance periods: the form and the list every occupation shares, and the register section of an office
// without a module that shows them itself.

// Intervals include both boundary days. A scheduled end is still in force until that day has passed.
function periodStatus(row, today) {
  return row.started_on > today ? "開始前" : row.ended_on && row.ended_on < today ? "終了" : "適用中";
}
// The care certificate can lapse while its insurance period still runs. Its last day is still valid.
function certificationNote(row, today) {
  if (row.kind !== "care") return null;
  const until = row.cert_valid_until;
  if (!until) return {text: "認定期限 未入力", cls: "hc-caution"};
  if (until < today) return {text: `認定期限切れ（${until}）`, cls: "visit-caution", expired: true};
  const days = (dayOf(until) - dayOf(today)) / 86400000;
  if (days > 30) return null;
  return {text: days ? `認定期限まで ${days}日（${until}）` : `認定期限は今日まで（${until}）`, cls: "hc-caution"};
}
function coverageDates(row) {return `${row.started_on} 〜 ${row.ended_on || "終了日なし"}`;}
function periodConflict(rows, edited, start, end) {
  return rows.find(row => row !== edited && (!end || row.started_on <= end) && (!row.ended_on || start <= row.ended_on));
}
function coverageLabel(row, data) {
  return [data.kinds[row.kind], row.care_level].filter(Boolean).join(" ・ ");
}

// What a kind of period is called, sent as and answers. An occupation's module adds its own beside this one.
const coverageRequest = op => ({patientId, row, values}) => row ?
  {op: `${op}.update`, body: {id: row.coverage_id, expected_version: row.version, values}} :
  {op: `${op}.create`, body: {values: {patient_id: patientId, ...values}}};
const COVERAGE_PERIOD = {name: "保険", add: "＋ 保険の期間を登録する", insurance: true, request: coverageRequest("coverage"),
  status: (active, data) => active ? coverageLabel(active, data) : "未登録"};

// One form registers a period, corrects it or enters only its end date.
function periodForm(patientId, reload, data, type, {row = null, endOnly = false, cancel} = {}) {
  const {name, insurance} = type, person = ledgerPatient(patientId);
  const patient = person ? patientRef(person) : ["患者", `患者ID ${patientId}`];
  const title = endOnly ? `${name}の終了日を入れる` : row ? `${name}を修正` : `${name}を登録`;
  const form = el("form", null, "period-form", {noValidate: true});
  const issues = formProblems(form);
  const {box, controls, message, submit} = recordActions(title, () => leaveEditors(form, reload));
  const spec = [];
  if (!endOnly) {
    if (insurance) spec.push(["kind", "保険の種類（必須）", "select", {"": "種類を選択", ...data.kinds}],
      ["care_level", "介護の区分", "select", Object.fromEntries(data.care_levels.map(level => [level, level || "区分なし"]))]);
    spec.push(["started_on", "開始日（必須）", "date"]);
  }
  const endRequired = endOnly || Boolean(!insurance && row?.ended_on);
  spec.push(["ended_on", endRequired ? "終了日（必須）" : "終了日（未定なら空欄）", "date"]);
  if (!endOnly) {
    if (insurance) spec.push(["cert_valid_until", "認定の有効期限", "date"], ["confirmed_on", "確認日（必須）", "date"],
      ["confirmed_method", "確認方法（必須）", "select", {"": "方法を選択", ...data.methods}]);
    spec.push(["note", "メモ（200字まで）", "textarea"]);
  }
  const fields = el("div", null, "period-fields");
  const inputs = {};
  for (const item of spec) {
    const key = item[0], group = field(item, row?.[key] ?? "", "period");
    fields.append(group); inputs[key] = group.querySelector(`[name="${key}"]`);
    if (key === "note") {inputs.note.rows = 2; inputs.note.maxLength = 200;}
  }
  if (inputs.kind) {
    const update = () => {
      const care = inputs.kind.value === "care";
      inputs.care_level.disabled = !care;
      inputs.care_level.parentNode.hidden = !care;
    };
    inputs.kind.setAttribute("data-draft-change", "");
    inputs.kind.onchange = update; update();
  }
  const check = el("button", "内容を確認", "button button-primary", {type: "submit"});
  const back = el("button", "取り消す", "text-button", {type: "button"});
  back.onclick = () => leaveEditors(form, cancel, {closing: true}).catch(fail);
  controls.append(fields, el("div", null, "hc-inline", check, back));
  form.append(el("h5", title), el("p", patient[1], "rx-person"));
  if (row) form.append(el("p", `変更前　${insurance ? coverageLabel(row, data) + "　" : ""}${coverageDates(row)}`, "hc-quiet"));
  if (insurance && row?.kind === "care" && !endOnly) form.append(el("p",
    "新しい証に切り替えるときは、前の期間に終了日を入れ、「＋ 保険の期間を登録する」で新しい期間を追加してください。", "hc-quiet"));
  form.append(issues.summary, box);
  const reset = guardForm(form, title);
  bindEditorDraft(form, ["patientPeriod", patientId, person?.version, type.draftScope || (type === COVERAGE_PERIOD ? "core" : "module"),
    insurance ? "coverage" : "exception",
    endOnly ? "end" : row ? "edit" : "new", row?.coverage_id ?? row?.exception_id, row?.version]);
  form.onsubmit = event => {
    event.preventDefault();
    const problems = [], values = formValues(form, spec);
    if (insurance && !endOnly && values.kind !== "care") values.care_level = "";
    const combined = {...row, ...values};
    const error = (key, text) => problems.push({input: inputs[key], text});
    for (const [key, label, type] of spec) {
      if (label.endsWith("（必須）") && !values[key])
        error(key, label.replace("（必須）", "") + (type === "select" ? "を選んでください。" : "を入力してください。"));
      else if (type === "date" && (inputs[key].validity?.badInput || values[key] && !/^\d{4}-\d\d-\d\d$/.test(values[key])))
        error(key, "日付を年・月・日まで入力してください。");
    }
    const {started_on: start, ended_on: end} = combined;
    if (end && end < start) error("ended_on", "終了日は開始日以降にしてください。");
    if (start && !problems.length) {
      const clash = periodConflict(data.items, row, start, end);
      if (clash) error(!endOnly && clash.started_on <= start ? "started_on" : "ended_on",
        `${coverageDates(clash)} と重なります。終了日も期間に含まれます。`);
    }
    if (issues.show(problems)) return;
    if (row && Object.keys(values).every(key => values[key] === row[key])) {
      message.textContent = "変更された項目がありません。"; return;
    }
    const overview = [patient];
    if (row) overview.push(["変更前", [insurance && coverageLabel(row, data), coverageDates(row)].filter(Boolean).join("　")]);
    if (insurance) overview.push(["保険", coverageLabel(combined, data)]);
    overview.push([row ? "変更後の期間" : "期間", coverageDates(combined)]);
    if (row) overview.push(...type.effects?.(row, combined) || []);
    if (insurance && !endOnly) overview.push(["認定の有効期限", values.cert_valid_until || "未登録"],
      ["確認", `${values.confirmed_on}　${data.methods[values.confirmed_method]}`]);
    if (!endOnly && (values.note || row?.note)) overview.push(["メモ", values.note || "削除します"]);
    return submit({...type.request({patientId, row, values, endOnly}), clearDraft: reset, saved: `${name}の期間を保存しました。`,
      review: {title: `${name}の期間を保存しますか？`, fields: overview, accept: "期間を保存",
        description: end ? "終了日当日までが対象です。" : "終了日は未定として記録します。"},
      failure: error => type.failure?.(error) || error.message});
  };
  return form;
}

// Today's status, then every registered period, the one in force first. Only one editor is open at a time.
function periodList(patientId, data, save, type, intro = null) {
  const {name, insurance} = type, today = siteToday();
  const active = data.items.find(row => periodStatus(row, today) === "適用中");
  const cert = active && certificationNote(active, today);
  const entries = el("div", null, "period-list", el("div", null, "period-current",
    el("h4", name), el(cert?.expired ? "span" : "strong", type.status(active, data)), cert && el("span", cert.text, cert.cls),
    el("span", `${today} 現在`, "hc-quiet")));
  if (intro) entries.append(intro);
  const editor = el("div", null, "period-editor");
  const button = (label, row, endOnly = false) => {
    const open = el("button", label, row ? "text-button" : "button", {type: "button"});
    open.onclick = () => leaveEditors(editor, () => {
      const cancel = () => {editor.replaceChildren(); open.focus();};
      const form = periodForm(patientId, save, data, type, {row, endOnly, cancel});
      editor.replaceChildren(form);
      open.closest(".period-entry")?.after(editor);
      if (!row) open.after(editor);
      form.querySelector("select, input").focus();
    }).catch(fail);
    return open;
  };
  entries.append(button(type.add, null));
  if (data.items.length) entries.append(el("h5", `登録した期間（${data.items.length}件）`));
  const sorted = active ? [active, ...data.items.filter(row => row !== active)] : data.items;
  for (const row of sorted) {
    const item = el("div", null, "period-entry");
    const status = periodStatus(row, today), limit = status !== "終了" ? certificationNote(row, today) : null;
    const period = el("div", null, "period-range",
      limit?.expired ? null : el("span", status, row === active ? "period-active" : "hc-quiet"),
      limit && el("span", limit.text, limit.cls), el("strong", coverageDates(row)));
    item.append(period);
    if (insurance) {
      item.append(el("p", [coverageLabel(row, data), row.cert_valid_until && !limit && `認定は ${row.cert_valid_until} まで`].filter(Boolean).join("　")),
        el("p", `${row.confirmed_on} 確認 ・ ${data.methods[row.confirmed_method]}`, "hc-quiet"));
    }
    if (row.note) item.append(el("p", row.note, "hc-note"));
    const actions = el("div", null, "period-ops", button("修正する", row));
    if (!row.ended_on) actions.append(button("終了日を入れる", row, true));
    item.append(actions); entries.append(insurance ? registerRecord(item, row, "coverage_id") : item);
  }
  return entries;
}

// "Not registered" is said only of periods that were read. Until a module's earlier records are moved, nothing can be entered.
function coverageSection(patient, current, readPart = api) {
  const title = "医療保険・介護保険", reads = sectionRuntime({turn: 0}, "turn");
  const section = registerSection(title, async (box, reload) => {
    const read = reads.begin(current);
    if (!box.childElementCount) box.append(el("p", `${title}を読み込んでいます…`, "hc-quiet", {role: "status"}));
    let data;
    try {
      data = await readPart("hc/coverages", {patient: patient.patient_id});
    } catch (error) {
      if (read.current() && !preserveEditors(box, reload, title, true)) box.replaceChildren(readProblem(`${title}を読み込めませんでした。`, error, reload));
      return;
    }
    if (!read.current() || preserveEditors(box, reload, title)) return;
    const save = async () => {
      await reload();
      if (!current() || hasEditors(box)) return;
      box.tabIndex = -1; box.focus({preventScroll: true});
    };
    box.replaceChildren(data.pending ? el("p", HC_ERRORS.coverage_migration_pending, "state-note") :
      periodList(patient.patient_id, data, save, COVERAGE_PERIOD));
  });
  section.dataset.registerSection = "coverage";
  return section;
}
