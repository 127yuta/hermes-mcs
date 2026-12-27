// Absence periods and visits are separate decisions. Always show which appointments will change.
"use strict";

const ABSENCE_KINDS = {hospital: "入院", overnight: "外泊", short_stay: "短期入所", pause: "休止"};
const ABSENCE_FIELDS = [
  ["kind", "種類（必須）", "select", {"": "選択してください", ...ABSENCE_KINDS}],
  ["started_on", "開始日（必須）", "date"], ["ended_on", "最終日（未定なら空欄）", "date"], ["note", "メモ（200文字まで）", "textarea"],
];
// Shown after a stay ends and after a new resident is registered: what the change itself does not settle.
const AFTER_RETURN = "確かめること：持参薬、処方の変更、次の訪問の予定。";
const BATCH_SKIPS = {changed_after_batch: "取り消し後に変更済み、または復元済みです", already_done: "実施済みです",
  under_way: "進行の記録があるため変更しません",
  round_not_planned: "巡回が実施済みか取り消し済みです",
  restore_staff_unavailable: "元の担当者が在籍していません",
  restore_kind_unavailable: "元の訪問の種類は現在使えません"};
const periodLabel = row => `${dayLabel(row.started_on)}から${row.ended_on ? dayLabel(row.ended_on) + "まで" : "（最終日未定）"}`;

function absenceForm(patientId, onSaved, row = null) {
  const form = recordForm("absence", ABSENCE_FIELDS, row, onSaved, {
    fixed: {patient_id: patientId}, defaults: {started_on: siteToday()}, createLabel: "期間を登録",
    request: (current, values) => current ? recordWrite("absence", current, values) : {op: "absence.start", body: {values}},
  });
  form.classList.add("absence-form");
  form.prepend(el("p", "最終日も不在に含みます。期間を登録・訂正しても、訪問予定は変わりません。", "hc-quiet form-wide"));
  const start = form.querySelector('[name="started_on"]'), end = form.querySelector('[name="ended_on"]');
  const sync = () => {end.min = start.value;};
  start.required = true; form.querySelector('[name="kind"]').required = true;
  start.addEventListener("input", sync); sync();
  return form;
}

function absenceDetails(patient, row) {
  return [patientRef(patient), ["種類", ABSENCE_KINDS[row.kind]], ["不在期間", periodLabel(row)]];
}
function endAbsence(patient, row) {
  const day = reviewDate("最終日", row.started_on > siteToday() ? row.started_on : siteToday(), {min: row.started_on});
  return {
    op: "absence.end", body: value => ({id: row.absence_id, expected_version: row.version, ended_on: value}),
    review: {
      title: `${ABSENCE_KINDS[row.kind]}の最終日を記録しますか`, fields: absenceDetails(patient, row),
      description: "この日までを不在として記録します。取り消した訪問予定は自動では元に戻りません。",
      controls: [day.node], collect: () => day.input.value, accept: "最終日を記録",
    },
    saved: `${ABSENCE_KINDS[row.kind]}の最終日を記録しました。${AFTER_RETURN}`,
  };
}
function samePeriod(row, period) {
  return period?.absence_id === row.absence_id && period.version === row.version;
}
const changedPeriod = () => ({notice: "不在の記録が変わりました。期間の表示を更新してください。", stale: true});
function completeVisitPreview(visits, count) {
  return Array.isArray(visits) && visits.length === count &&
    visits.every(visit => Number.isSafeInteger(visit?.visit_id) && visit.visit_id > 0);
}
// Undoing a batch touches only the visits that are still as the batch left them. The preview names both groups.
async function visitRevertPlan(batchId, count) {
  const plan = await api("hc/visit-batch", {id: batchId, plan: 1});
  if (!completeVisitPreview(plan.items, count) || plan.items.some(item => typeof item.revertible !== "boolean") ||
      plan.batch && plan.batch.batch_id !== batchId) throw new Error("preview");
  const restore = plan.items.filter(item => item.revertible);
  if (restore.length && !plan.digest) throw new Error("preview");
  return {plan, restore, skipped: plan.items.filter(item => !item.revertible),
    write: {op: "visit-batch.revert", body: {id: batchId, expected_digest: plan.digest}}};
}
async function cancelAbsenceVisits(patient, row) {
  const preview = await api("hc/absence-visits", {absence: row.absence_id});
  if (!samePeriod(row, preview.absence)) return changedPeriod();
  const {visits, count, digest} = preview, kept = preview.under_way || [];
  if (!completeVisitPreview(visits ?? [], count)) throw new Error("preview");
  if (!count) return {notice: "期間内に取り消しの対象となる訪問予定はありません。" +
    (kept.length ? `進行の記録がある${kept.length}件は、訪問ごとに確かめてください。` : "")};
  if (!digest) throw new Error("preview");
  const span = `${dayLabel(preview.first_date)} 〜 ${dayLabel(preview.last_date)}`;
  const scope = preview.open_ended ? `最終日が未定のため、${dayLabel(row.started_on)}以降の訪問予定がすべて対象です。` :
    "開始日と最終日の予定も対象です。";
  return {
    op: "absence.cancel-visits", body: {id: row.absence_id, expected_digest: digest},
    review: {
      title: `訪問予定を${count}件取り消しますか`, fields: [...absenceDetails(patient, row), ["対象の訪問日", span]],
      description: `${scope}実施済みの訪問は変わりません。`,
      controls: [visitReviewList(visits, "取り消す訪問予定"), ...underWayVisits(kept)], accept: `${count}件を取り消す`,
    },
    saved: `期間内の訪問予定を${count}件取り消しました。${kept.length ? `進行の記録がある${kept.length}件は残しています。` : ""}`,
  };
}
async function restoreAbsenceVisits(patient, row, batch) {
  const {plan, restore, skipped, write} = await visitRevertPlan(batch.batch_id, batch.item_count);
  if (!samePeriod(row, plan.absence)) return changedPeriod();
  const reason = item => [visitWhen(item), `訪問番号 ${item.visit_id}`, BATCH_SKIPS[item.skip_reason] || "戻せない状態です",
    visitActualText(item)].filter(Boolean).join("　");
  if (!restore.length) return {notice: ["元に戻せる訪問予定はありません。", ...skipped.map(reason)].join("\n")};
  const controls = [visitReviewList(restore, "元に戻す訪問予定")];
  if (skipped.length) controls.push(el("h3", `元に戻さない予定　${skipped.length}件`),
    el("ul", null, "visit-review-list", ...skipped.map(item => el("li", reason(item)))));
  const fields = [...absenceDetails(patient, row), ["取り消した日時", postTime(batch.at)]];
  const remaining = skipped.length ? `${skipped.length}件は戻していません。` : "";
  return {
    ...write,
    review: {
      title: `訪問予定を${restore.length}件元に戻しますか`, fields, controls,
      description: "不在期間は変わりません。訪問を再開できる日を確認してください。", accept: `${restore.length}件を元に戻す`,
    },
    saved: `訪問予定を${restore.length}件元に戻しました。${remaining}`,
  };
}
function absenceBatch(patient, row, batch, reload) {
  const when = postTime(batch.at);
  const label = `${when}　${batch.item_count}件取り消し`;
  const item = el("li", null, "absence-batch", el("span", label));
  if (batch.status === "reverted") item.append(chip("復元済み", "muted"));
  else if (batch.status === "confirmed") {
    const actions = recordActions(`${label}の操作`, reload);
    actions.controls.append(el("button", "元に戻す", "text-button",
      {type: "button", onclick: () => actions.submit(() => restoreAbsenceVisits(patient, row, batch))}));
    item.append(actions.box);
  }
  return item;
}
function absenceEntry(patient, row, batches, reload, refreshVisits) {
  const kind = ABSENCE_KINDS[row.kind], title = el("h4", kind);
  const today = siteToday();
  if (row.started_on > today) title.append(chip("開始前"));
  else if (row.ended_on && row.ended_on < today) title.append(chip("終了", "muted"));
  else title.append(chip("現在", "warn"));
  const entry = el("article", null, "ledger-entry absence-entry", title, el("p", periodLabel(row)));
  if (row.note) entry.append(el("p", row.note, "hc-note"));
  const edit = adder("訂正", () => absenceForm(patient.patient_id, reload, row));
  const changedVisits = async () => {await reload(); await refreshVisits();};
  const actions = recordActions(`${kind}　${periodLabel(row)}の操作`, changedVisits);
  actions.controls.append(edit.button);
  if (!row.ended_on) actions.controls.append(el("button", "最終日を記録", "button",
    {type: "button", onclick: () => actions.submit(endAbsence(patient, row))}));
  actions.controls.append(el("button", "期間内の予定を取り消す", "text-button",
    {type: "button", onclick: () => actions.submit(() => cancelAbsenceVisits(patient, row))}));
  entry.append(actions.box, edit.area);
  if (batches.length) {
    entry.append(el("h5", "訪問予定の取り消し履歴"),
      el("ul", null, "absence-history", ...batches.map(batch => absenceBatch(patient, row, batch, changedVisits))));
    if (batches.length === 50) entry.append(el("p", "最新の50回分を表示しています。", "hc-quiet"));
  }
  return entry;
}
async function patientAbsences(box, patientId, reload, current, initial = null, refreshVisits = async () => {}) {
  const data = initial || await api("hc/patient", {patient: patientId}).catch(() => null);
  if (!current()) return;
  const periods = data?.absences;
  const rows = [];
  if (!Array.isArray(periods) || data.patient?.patient_id !== patientId) {
    rows.push(readProblem("不在の記録を読み込めませんでした。", null, reload));
  } else if (!periods.length) {
    rows.push(el("p", "入院・外泊・短期入所・休止の記録はありません。", "hc-quiet"));
  } else {
    const history = await api("hc/visit-batches", {patient: patientId, kind: "core.absence"}).catch(() => null);
    if (!current()) return;
    const grouped = new Map(periods.map(period => [period.absence_id, []]));
    if (Array.isArray(history?.items) && history.items.every(item => item?.batch_id && item.absence_id)) {
      for (const batch of history.items) grouped.get(batch.absence_id)?.push(batch);
    } else rows.push(readProblem("訪問予定の取り消し履歴を読み込めませんでした。", null, reload));
    for (const period of periods) rows.push(absenceEntry(data.patient, period, grouped.get(period.absence_id), reload, refreshVisits));
  }
  if (!preserveEditors(box, reload, "不在期間")) box.replaceChildren(...rows);
}
