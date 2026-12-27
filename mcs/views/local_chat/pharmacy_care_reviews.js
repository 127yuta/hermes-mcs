"use strict";
// The active insurance period, staff review and storage of supporting documents are separate decisions.
const CARE_STATES = {applying: "介護保険申請中", changing: "区分変更中", verified: "保険証を確認", archive: "過去の証を保存"};
const CARE_HOLD = "保険請求と自己負担金の回収を保留";
const CARE_PROOFS = [["certificate_id", "介護保険証"], ["share_card_id", "負担割合証"]];
function careHoldReason(billing) {
  return ({...CARE_STATES, coverage_changed: "保険情報の再確認が必要", document_withdrawn: "証の取り下げ",
    outside_period: "対象日の証を要確認"})[billing.reason] || "保険情報の確認待ち";
}

function careHoldNote(billing) {return el("p", careHoldReason(billing) + "　" + CARE_HOLD + "中", "visit-caution");}
// The period, level, share and certificate limit of a registered period or of the card copied at a review.
function careCardText(row, missingLevel = "") {
  return [coverageDates(row), row.care_level || missingLevel, row.share_percent && "負担 " + row.share_percent + "％",
    row.cert_valid_until && "認定期限 " + row.cert_valid_until].filter(Boolean).join(" ・ ");
}
// What each form asks for, and what each recorded state does.
const CARE_FORMS = {
  application: {title: "申請・区分変更を登録", state: "申請状況", day: "申請日", dayReview: "申請日",
    states: {applying: CARE_STATES.applying, changing: CARE_STATES.changing},
    note: "登録すると、" + CARE_HOLD + "します。すでに記録した請求と入金の履歴は残ります。",
    saved: "申請状況を登録し、" + CARE_HOLD + "しました。"},
  proof: {title: "介護保険証を確認", state: "証の扱い", day: "証を確認した日", dayReview: "確認日",
    states: {verified: "対象期間の保留を解除", archive: "履歴に保存のみ"},
    note: "履歴に保存するだけでは保留を解除しません。紙の証を確認した場合は写しを添付せずに記録できます。",
    saved: "介護保険証の確認内容を保存しました。"}
};
const CARE_START_HOLD = {accept: "保留にする", description: CARE_HOLD + "します。"};
const CARE_EFFECTS = {
  applying: CARE_START_HOLD, changing: CARE_START_HOLD,
  verified: {accept: "対象期間を確認して登録",
    description: "確認した期間の請求・回収を記録できます。申請日以降の費用には、申請後に確認した証が必要です。自動で請求・決済は行いません。"},
  archive: {accept: "履歴に保存", description: "過去の証を履歴に追加します。現在の保留状況は変えません。"}
};

function careHistory(patient, data) {
  const rows = data.reviews;
  if (!rows.length) return null;
  const list = el("ol", null, "care-records");
  for (const row of rows) {
    const item = el("li", null, "", el("strong", row.reviewed_on + "　" + CARE_STATES[row.state]),
      el("small", staffLabel(row.actor_staff_id) + "　記録 " + postTime(row.at), "hc-quiet"));
    if (row.coverage_id) {
      item.append(el("p", careCardText(row)));
      for (const [key, label] of CARE_PROOFS) {
        if (!row[key]) continue;
        const file = data.documents.find(entry => entry.file_id === row[key]);
        const description = file ? [label, file.title !== label && file.title, file.taken_on].filter(Boolean).join("　") :
          label + "　取り下げ済み";
        const link = el("div", null, "period-ops", el("span", description));
        if (file && canOpenPatientFiles()) link.append(fileViewer(patient, file));
        item.append(link);
      }
    }
    list.append(item);
  }
  return el("details", null, "care-history", el("summary", "申請・保険証・負担割合の履歴　" + rows.length + "件"), list);
}

function careReviewForm(patient, data, reload, proof) {
  const words = proof ? CARE_FORMS.proof : CARE_FORMS.application, {title} = words;
  const periods = data.items.filter(row => row.kind === "care");
  const label = row => careCardText(row, "区分未入力");
  if (proof && !periods.length) return el("p", "先に「＋ 保険の期間を登録する」で介護保険の適用期間と区分を登録してください。", "state-note");
  const empty = {"": "選択してください"};
  const spec = [
    ["state", words.state, "select", {...empty, ...words.states}],
    ["reviewed_on", words.day, "date"]
  ];
  if (proof) {
    const periodsById = Object.fromEntries(periods.map(row => [row.coverage_id, label(row)]));
    const docs = Object.fromEntries(data.documents.map(row =>
      [row.file_id, [row.title, row.taken_on, "番号 " + row.file_id].filter(Boolean).join(" ・ ")]));
    spec.push(["coverage_id", "対象の介護保険", "select", {...empty, ...periodsById}],
      ...CARE_PROOFS.map(([key, name]) => [key, name + "の写し", "select", {"": "添付なし", ...docs}]),
      ["share_percent", "負担割合（％・任意）", "number"], ["confirmed", "証の内容と適用期間を確認しました", "checkbox", false]);
  }
  const form = el("form", null, "care-review-form"), actions = recordActions(title, reload), problems = formProblems(form);
  const initial = {reviewed_on: siteToday(), confirmed: false};
  if (periods.length === 1) initial.coverage_id = periods[0].coverage_id;
  const fields = el("div", null, "work-fields", spec.map(entry => field(entry, initial[entry[0]] ?? "", "care")));
  const input = key => fields.querySelector('[name="' + key + '"]');
  input("reviewed_on").max = siteToday();
  if (proof) {
    Object.assign(input("share_percent"), {min: 1, max: 100, step: 1, inputMode: "numeric"});
    const checked = input("confirmed");
    const summary = el("p", "", "hc-quiet", {role: "status"});
    const details = () => {
      const selected = periods.find(row => row.coverage_id === Number(input("coverage_id").value));
      summary.textContent = selected ? label(selected) : "";
    };
    input("coverage_id").closest(".hc-field").append(summary);
    input("coverage_id").addEventListener("change", details);
    input("coverage_id").dataset.draftChange = "true";
    details();
    for (const [name] of spec) if (name !== "confirmed") {
      input(name).oninput = input(name).onchange = () => {checked.checked = false;};
    }
  }
  actions.controls.append(problems.summary, fields, el("p", words.note, "hc-quiet"),
    el("button", "内容を確認", "button button-primary", {type: "submit"}));
  form.append(actions.box);
  const reset = guardForm(form, title);
  if (proof) for (const [key] of CARE_PROOFS) input(key).dataset.noDraft = "true";
  bindEditorDraft(form, ["careReview", patient.patient_id, proof ? "proof" : "application", data.billing?.revision ?? null,
    periods.map(row => [row.coverage_id, row.version])]);
  form.onsubmit = event => {
    event.preventDefault();
    const values = formValues(fields, spec), invalid = [];
    const error = (name, text) => invalid.push({input: input(name), text});
    if (!values.state) error("state", words.state + "を選択してください。");
    if (!values.reviewed_on || values.reviewed_on > siteToday()) error("reviewed_on", "日付は今日までの日を指定してください。");
    const period = periods.find(row => row.coverage_id === Number(values.coverage_id));
    if (proof) {
      if (!period) error("coverage_id", "適用する介護保険の期間を選択してください。");
      if (values.certificate_id && values.certificate_id === values.share_card_id)
        error("share_card_id", "保険証と負担割合証はそれぞれの書類を選択してください。");
      if (!values.confirmed) error("confirmed", "証の内容と適用期間を確認してからチェックしてください。");
    }
    if (problems.show(invalid)) return;
    const fieldsToReview = [patientRef(patient), ["登録内容", CARE_STATES[values.state]], [words.dayReview, values.reviewed_on]];
    if (proof) {
      values.coverage_id = period.coverage_id; values.coverage_version = period.version;
      values.share_percent = Number(values.share_percent) || null;
      fieldsToReview.push(["適用期間", label(period)], ["負担割合", values.share_percent ? values.share_percent + "％" : "未入力"]);
      for (const [key, name] of CARE_PROOFS) {
        values[key] = Number(values[key]) || null;
        const doc = data.documents.find(item => item.file_id === values[key]);
        fieldsToReview.push([name, doc ? doc.title + "（番号 " + doc.file_id + "）" : "添付なし"]);
      }
    }
    return actions.submit({op: "pharmacy/care-review.record", clearDraft: reset,
      body: {patient: patient.patient_id, expected_revision: data.billing.revision, values},
      verify: result => result.record?.review_id > data.billing.revision && result.record?.billing?.revision === result.record.review_id,
      review: {title: title + "しますか", fields: fieldsToReview, ...CARE_EFFECTS[values.state]},
      failure: error => error.code === "invalid_fields" ? "日付、適用期間、証の写しを確認してください。申請前の確認日では保留を解除できません。" : error.message,
      saved: words.saved});
  };
  return form;
}

function careReviewPanel(patientId, data, reload) {
  const patient = ledgerPatient(patientId) || {patient_id: patientId, name: ""};
  const {billing} = data;
  const box = el("section", null, "care-reviews", el("h5", "介護保険・自己負担金"));
  if (billing.no_claim) box.append(careHoldNote(billing));
  else if (billing.state === "verified") box.append(el("p", "保険証を確認済み。対象日の請求・回収を記録できます。", "period-active"));
  else box.append(el("p", "申請状況の登録なし", "hc-quiet"));
  const controls = el("div", null, "period-ops"), editor = el("div", null, "care-editor");
  function add(label, make) {
    const open = el("button", label, "button", {type: "button"});
    open.onclick = () => leaveEditors(editor, () => {
      const close = el("button", "閉じる", "text-button", {type: "button", onclick: () =>
        leaveEditors(editor, () => {editor.replaceChildren(); open.focus();}, {closing: true}).catch(fail)});
      editor.replaceChildren(el("h5", label), make(), close);
      editor.querySelector("select, input, button")?.focus();
    }).catch(fail);
    controls.append(open);
  }
  add("申請・区分変更", () => careReviewForm(patient, data, reload, false));
  if (canUploadPatientFiles()) add("証の写しを保存", () => {
    const names = Object.fromEntries(CARE_PROOFS), kind = field(["proof", "保存する証", "select", names], "certificate_id", "care");
    const upload = fileForm(patient, data.file_rules, reload, "介護保険証");
    kind.querySelector("select").onchange = event => {
      upload.querySelector('[name="title"]').value = names[event.target.value];
    };
    return el("div", null, "care-upload", kind, el("p", "保存後に「証を確認・履歴に追加」で対象の期間と結び付けます。保存だけでは保留を解除しません。", "hc-quiet"), upload);
  });
  add("証を確認・履歴に追加", () => careReviewForm(patient, data, reload, true));
  box.append(controls, editor);
  if (!fileSession()) box.append(el("p", "写しの登録・閲覧には職員認証付きのまちそいを使います。", "hc-quiet"));
  else if (canOpenPatientFiles()) {
    const notice = sharedPdfNotice(data.documents);
    if (notice) box.append(el("p", notice, "hc-quiet"));
  }
  const history = careHistory(patient, data);
  if (history) box.append(history);
  return box;
}
