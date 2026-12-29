"use strict";
// The pharmacy's card of insurance periods and count exceptions. The form and the list are the core's (patient_coverages.js).
Object.assign(HC_ERRORS, {
  coverage_migration_pending: "薬局の記録の移行が済んでいません。薬局を有効にすると登録できます。",
});
const PHARMACY_COVERAGE = {...COVERAGE_PERIOD, draftScope: "pharmacy", request: coverageRequest("pharmacy/coverage"),
  effects: (row, next) => row.kind === "care" && ["kind", "care_level", "started_on", "cert_valid_until"].some(key => next[key] !== row[key]) ?
    [["請求・集金", next.kind === "care"
      ? "確認済みの証と内容が変わると、この期間の請求と回収を保留します。訂正後に証を再確認してください。"
      : "この期間は、介護保険証を確認しなくても請求と回収を記録できます。申請日・区分変更日以降の分は、その後に証を確認するまで保留のままです。"]] : []};
const COUNT_EXCEPTION = {name: "回数の例外", add: "＋ 回数の例外を付ける", insurance: false, draftScope: "pharmacy",
  status: active => active ? "あり" : "登録なし",
  request: ({patientId, row, values, endOnly}) => {
    if (!row) return {op: "pharmacy/count-exception.create", body: {patient: patientId, values}};
    const body = {id: row.exception_id, expected_version: row.version};
    return endOnly ? {op: "pharmacy/count-exception.end", body: {...body, ended_on: values.ended_on}} :
      {op: "pharmacy/count-exception.update", body: {...body, values}};
  },
  failure: error => error.code === "invalid_fields" && error.fields.includes("started_on") && error.fields.includes("ended_on") ?
    HC_ERRORS.coverage_overlap : ""};

function periodEditor(patientId, reload, data, {insurance, ...options}) {
  return periodForm(patientId, reload, data, insurance ? PHARMACY_COVERAGE : COUNT_EXCEPTION, options);
}

function coveragePeriods(patientId, current, refreshRequirements, readPart = api) {
  const content = el("div", null, "coverage-periods");
  const insurance = pharmacyPart("保険", current, () => readPart("hc/pharmacy/coverages", {patient: patientId}), (data, reload) =>
    periodList(patientId, data, reload, PHARMACY_COVERAGE, data.billing && careReviewPanel(patientId, data, reload)));
  const exceptions = pharmacyPart("回数の例外", current, () => readPart("hc/pharmacy/count-exceptions", {patient: patientId}), (data, reload) =>
    periodList(patientId, data, async () => {refreshRequirements(); await reload();}, COUNT_EXCEPTION,
      el("p", "職員が確かめた期間を記録します。病名からの自動判定はありません。", "hc-quiet")));
  content.append(insurance.box, exceptions.box);
  return registerCard("保険・回数の例外", [content], insurance.ready);
}
