// Absence periods and visits are separate decisions. Always show which appointments will change.
"use strict";

const ABSENCE_FIELDS = [
  ["kind", "種類（必須）", "select", {"": "選択してください", ...ABSENCE_KINDS}],
  ["started_on", "開始日（必須）", "date"], ["ended_on", "最終日（未定なら空欄）", "date"], ["note", "メモ（200文字まで）", "textarea"],
];
// Shown after a stay ends and after a new resident is registered: the shared schedule check plus what
// each enabled occupation declares as its own unresolved check. A module answers only for the context it is given;
// core never compares its name.
function afterReturnMessage(context = {}) {
  const items = [];
  for (const module of hc.enabledModules()) {
    let declared;
    try {declared = typeof module.afterReturnChecks === "function" ? module.afterReturnChecks(context) : module.afterReturnChecks;}
    catch {continue;}
    for (const item of Array.isArray(declared) ? declared : []) {
      if (typeof item === "string" && item.trim() && !items.includes(item.trim())) items.push(item.trim());
    }
  }
  return `確かめること：${[...items, "次の訪問の予定"].join("、")}。`;
}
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
    saved: `${ABSENCE_KINDS[row.kind]}の最終日を記録しました。${afterReturnMessage({event: "absence.end", kind: row.kind, patient_id: patient?.patient_id})}`,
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
// A history is read when it is opened and released when it is closed. An answer for an earlier opening, another
// operator or another range is dropped, and a detail drawn for an earlier range reads nothing more.
function historyDetails(label, read, current, className = "hc-details") {
  const summary = el("summary", label), body = el("div");
  const details = el("details", null, className + " actor-restricted", summary, body);
  summary.style.minHeight = "var(--control)";
  const range = careRangeGuard();
  let turn = 0;
  const load = async () => {
    const now = ++turn, scope = careScopeGuard();
    if (!details.open) return body.replaceChildren();
    const valid = () => turn === now && details.open && details.isConnected && current() && range() && scope();
    const show = (...nodes) => {
      if (turn !== now) return;
      body.replaceChildren(...valid() ? nodes : [el("p", "表示の条件が変わりました。画面を更新してから開いてください。", "state-note", {role: "status"})]);
    };
    show(el("p", "記録を読み込んでいます…", "hc-quiet", {role: "status"}));
    if (!valid()) return;
    try {show(...await read(valid, load));}
    catch (error) {show(readProblem("記録を読み込めませんでした。", error, load));}
  };
  details.ontoggle = load;
  details.refreshActor = details.refreshActorRead = () => {
    ++turn;
    details.open = false;
    body.replaceChildren();
  };
  return details;
}
// What one bulk operation did and whether it was undone. Reading it is apart from undoing it. The reply holds only the
// visits of this range, so its numbers are never given as the operation's total. ``visit`` is where the reader came from.
function batchHistory(label, batchId, current, visit = null) {
  return historyDetails(label, async () => {
    const {entries, visits, kind, kind_label: name} = await api("hc/history/batch", {id: batchId}) || {};
    if (!Array.isArray(entries) || !Array.isArray(visits) || entries.some(entry => entry.entity_id !== batchId) ||
        visit && visits.length && !visits.includes(visit)) throw new Error("操作番号か訪問番号が一致しません。画面を更新してください。");
    if (!visits.length) return [el("p", "この操作の記録は、今の表示範囲では確認できません。", "hc-quiet")];
    const value = (entry, field) => entry.fields?.find(item => item.field === field)?.after || [];
    const undos = entries.filter(entry => entry.kind === "visit_batch.revert");
    const restored = new Set(undos.flatMap(entry => value(entry, "reverted_items"))), count = visits.filter(id => restored.has(id)).length;
    const facts = [["対象の訪問番号", `${visits.join("、")}（今の表示範囲で${visits.length}件）`]];
    if (kind === "core.revert") {
      return [kv(facts), el("p", "まとめ操作を元に戻した変更です。変更した人と時刻は、この変更の見出しで確認できます。元の操作は、この訪問の1つ前の変更から開けます。", "hc-quiet")];
    }
    const skips = {...BATCH_SKIPS, changed_after_batch: "まとめ操作の後に変更済み、または復元済みです"};
    const rows = entries.map(entry => {
      const undo = entry.kind === "visit_batch.revert";
      const kept = undo ? value(entry, "skipped").map(item => `${item.visit_id}（${skips[item.skip_reason] || "理由を確認できません"}）`) : [];
      return [undo ? "元に戻した" : entry.kind === "visit_batch.apply" ? "実行" : entry.kind_label,
        el("div", null, "", ...[[postTime(entry.at), entry.actor].join(" ・ "), undo && "戻した訪問番号 " + (value(entry, "reverted_items").join("、") || "なし"),
          kept.length && "戻さなかった訪問番号 " + kept.join("、")].filter(Boolean).map(text => el("div", text)))];
    });
    return [kv([["操作", name], ...facts, ["状態", !entries.length ? "実行の記録が見つかりません" : !count ? "元に戻した記録なし" :
      count === visits.length ? `${count}件すべてを元に戻した` : `${visits.length}件のうち${count}件を元に戻した`], ...rows])];
  }, current);
}
function absenceBatch(patient, row, batch, reload, current) {
  const when = postTime(batch.at);
  const label = `${when}　${batch.item_count}件取り消し`;
  const item = el("li", null, "absence-batch", el("span", label));
  if (batch.status === "reverted") item.append(chip("復元済み", "muted"));
  else if (batch.status === "confirmed" && canWriteNonclinical()) {
    const actions = recordActions(`${label}の操作`, reload);
    actions.controls.append(el("button", "元に戻す", "text-button",
      {type: "button", onclick: () => actions.submit(() => restoreAbsenceVisits(patient, row, batch))}));
    item.append(actions.box);
  }
  item.append(batchHistory(`この取り消しの記録（操作番号 ${batch.batch_id}）`, batch.batch_id, current));
  return item;
}
function absenceEntry(patient, row, batches, reload, refreshVisits, current = () => true) {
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
  // Without permission to write, the period and its history are read only.
  if (canWriteNonclinical()) entry.append(actions.box, edit.area);
  if (batches.length) {
    entry.append(el("h5", "訪問予定の取り消し履歴"),
      el("ul", null, "absence-history", ...batches.map(batch => absenceBatch(patient, row, batch, changedVisits, current))));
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
    for (const period of periods) rows.push(absenceEntry(data.patient, period, grouped.get(period.absence_id), reload, refreshVisits, current));
  }
  if (!preserveEditors(box, reload, "不在期間")) box.replaceChildren(...rows);
}
