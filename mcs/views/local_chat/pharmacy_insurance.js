"use strict";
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

function periodEditor(patientId, reload, data, {insurance, row = null, endOnly = false, cancel}) {
  const name = insurance ? "保険" : "回数の例外";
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
    inputs.kind.onchange = update; update();
  }
  const check = el("button", "内容を確認", "button button-primary", {type: "submit"});
  const back = el("button", "取り消す", "text-button", {type: "button"});
  back.onclick = () => leaveEditors(form, cancel, {closing: true}).catch(fail);
  controls.append(fields, el("div", null, "hc-inline", check, back));
  form.append(el("h5", title), rxPatientHeading(patientId));
  if (row) form.append(el("p", `変更前　${insurance ? coverageLabel(row, data) + "　" : ""}${coverageDates(row)}`, "hc-quiet"));
  if (insurance && row?.kind === "care" && !endOnly) form.append(el("p",
    "新しい証に切り替えるときは、前の期間に終了日を入れ、「＋ 保険の期間を登録する」で新しい期間を追加してください。", "hc-quiet"));
  form.append(issues.summary, box);
  const reset = guardForm(form, title);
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
    const overview = [rxPatient(patientId)];
    if (row) overview.push(["変更前", [insurance && coverageLabel(row, data), coverageDates(row)].filter(Boolean).join("　")]);
    if (insurance) overview.push(["保険", coverageLabel(combined, data)]);
    overview.push([row ? "変更後の期間" : "期間", coverageDates(combined)]);
    if (insurance && row?.kind === "care" && ["kind", "care_level", "started_on", "cert_valid_until"].some(key => combined[key] !== row[key])) {
      overview.push(["請求・集金", combined.kind === "care"
        ? "確認済みの証と内容が変わると、この期間の請求と回収を保留します。訂正後に証を再確認してください。"
        : "この期間は、介護保険証を確認しなくても請求と回収を記録できます。申請日・区分変更日以降の分は、その後に証を確認するまで保留のままです。"]);
    }
    if (insurance && !endOnly) overview.push(["認定の有効期限", values.cert_valid_until || "未登録"],
      ["確認", `${values.confirmed_on}　${data.methods[values.confirmed_method]}`]);
    if (!endOnly && (values.note || row?.note)) overview.push(["メモ", values.note || "削除します"]);
    const op = insurance ? "coverage" : "count-exception";
    const change = !row ? "create" : endOnly && !insurance ? "end" : "update";
    const body = row ? {id: insurance ? row.coverage_id : row.exception_id, expected_version: row.version} :
      insurance ? {} : {patient: patientId};
    if (change === "end") body.ended_on = end;
    else body.values = !row && insurance ? {patient_id: patientId, ...values} : values;
    return submit({op: `pharmacy/${op}.${change}`, body, clearDraft: reset, saved: `${name}の期間を保存しました。`,
      review: {title: `${name}の期間を保存しますか？`, fields: overview, accept: "期間を保存",
        description: end ? "終了日当日までが対象です。" : "終了日は未定として記録します。"},
      failure: err => err.code === "coverage_overlap" || !insurance && err.code === "invalid_fields" &&
        err.fields.includes("started_on") && err.fields.includes("ended_on") ?
        "別の期間と重なります。表示を更新して最新の記録の日付を確認してください。" : err.message});
  };
  return form;
}

function coveragePeriods(patientId, current, refreshRequirements, readPart = api) {
  const content = el("div", null, "coverage-periods");
  let insuranceReady;
  for (const insurance of [true, false]) {
    const title = insurance ? "保険" : "回数の例外", read = insurance ? "coverages" : "count-exceptions";
    const part = pharmacyPart(title, current, () => readPart(`hc/pharmacy/${read}`, {patient: patientId}), (data, reload) => {
      const today = siteToday(), active = data.items.find(row => periodStatus(row, today) === "適用中");
      const status = insurance ? (active ? coverageLabel(active, data) : "未登録") : (active ? "あり" : "登録なし");
      const cert = active && certificationNote(active, today);
      const lead = el("div", null, "period-current",
        el("h4", title), el(cert?.expired ? "span" : "strong", status), cert && el("span", cert.text, cert.cls),
        el("span", `${today} 現在`, "hc-quiet"));
      const entries = el("div", null, "period-list", lead);
      if (insurance && data.billing) entries.append(careReviewPanel(patientId, data, reload));
      const editor = el("div", null, "period-editor");
      const close = () => editor.replaceChildren();
      const button = (label, row, endOnly = false) => {
        const open = el("button", label, row ? "text-button" : "button", {type: "button"});
        open.onclick = () => leaveEditors(editor, () => {
          const save = async () => {
            if (!insurance) refreshRequirements();
            await reload();
          };
          const cancel = () => {close(); open.focus();};
          const form = periodEditor(patientId, save, data, {insurance, row, endOnly, cancel});
          editor.replaceChildren(form);
          open.closest(".period-entry")?.after(editor);
          if (!row) open.after(editor);
          form.querySelector("select, input").focus();
        }).catch(fail);
        return open;
      };
      if (!insurance) entries.append(el("p", "職員が確かめた期間を記録します。病名からの自動判定はありません。", "hc-quiet"));
      entries.append(button(insurance ? "＋ 保険の期間を登録する" : "＋ 回数の例外を付ける", null));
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
    });
    if (insurance) insuranceReady = part.ready;
    content.append(part.box);
  }
  return registerCard("保険・回数の例外", [content], insuranceReady);
}
