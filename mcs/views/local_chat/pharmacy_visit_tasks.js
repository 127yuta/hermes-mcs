"use strict";
// Payment and pickup are tasks on the same appointment. A separate trip is explicitly selected by kind.
const COLLECTION_KINDS = ["pharmacy.task.collection", "pharmacy.task.bereavement"];
const COLLECTION_METHODS = {"": "方法未定", cash: "現金", transfer: "振込", debit: "口座引落", cashless: "キャッシュレス決済", other: "その他"};
const COLLECTION_STATUS = {none: "集金なし", pending: "未集金", waiting: "入金待ち", collected: "回収済み", waived: "回収不要"};
const PICKUP_STATUS = {none: "なし", pending: "未回収", done: "回収済み"};
const CLAIM_STATUS = {none: "対象にしない", pending: "未請求", submitted: "請求済み"};
const PICKUPS = [["prescription", "処方せん"], ["paperwork", "書類"]];
const OUTSTANDING_TITLE = "この日までの未集金・未回収・未請求・訪問業務";
// The list a reader came from, and the one to reopen with the same filters. Never outlives the page.
let outstandingOrigin = null, outstandingResume = null;

// The server sets one hold for both the claim and the patient's share.
const billingHeld = billing => Boolean(billing?.no_claim);
const hasTask = tasks => ["collection", ...PICKUPS.map(([key]) => key), "claim"].some(key => tasks?.[key] && tasks[key] !== "none");
const yenText = amount => amount.toLocaleString("ja-JP") + "円";

function taskLabels(tasks, detail = false) {
  if (!tasks) return [];
  const labels = [], billing = tasks.billing;
  if (billingHeld(billing)) labels.push(["請求・回収保留　" + careHoldReason(billing), "warn"]);
  if (tasks.collection && tasks.collection !== "none") {
    const pending = ["pending", "waiting"].includes(tasks.collection);
    const label = billingHeld(billing) && pending ? "集金保留" : COLLECTION_STATUS[tasks.collection];
    const amount = !detail ? "" : tasks.amount_yen ? yenText(tasks.amount_yen) : pending ? "金額未入力" : "";
    const on = detail && tasks.service_on ? tasks.service_on + "分" : "";
    labels.push([[label, COLLECTION_METHODS[tasks.method], amount, on].filter(Boolean).join(" ・ "), pending ? "warn" : "done"]);
  }
  for (const [key, name] of PICKUPS) {
    if (["pending", "done"].includes(tasks[key])) labels.push([name + " " + PICKUP_STATUS[tasks[key]], tasks[key] === "done" ? "done" : "info"]);
  }
  if (tasks.claim === "pending" && !billingHeld(billing)) labels.push(["未請求", "warn"]);
  if (tasks.claim === "submitted") labels.push(["請求済み", "done"]);
  return labels;
}

function taskText(tasks) {
  return taskLabels(tasks, true).map(([text]) => text).join("　") || "用件なし";
}

function visitTaskMarks(visit, detail = false) {
  const entries = visit.status === "cancelled" ? [] : taskLabels(visit.visit_tasks, detail);
  return entries.length ? el("span", null, "visit-marks", entries.map(([text, tone]) => chip(text, tone))) : null;
}

function collectionFields(data, visitDate) {
  const method = field(["method", "集金方法", "select", COLLECTION_METHODS], data.method || "", "payment");
  const money = field(["amount_yen", "金額（円・任意）", "number"], data.amount_yen, "payment");
  const service = field(["service_on", "費用の対象日（空欄なら訪問日）", "date"], data.service_on, "payment");
  const amount = money.querySelector("input"), day = service.querySelector("input");
  Object.assign(amount, {min: 1, max: 99999999, step: 1, inputMode: "numeric"});
  const box = el("div", null, "work-fields", method, money, service);
  function show(visible, separate) {
    box.hidden = !visible;
    service.hidden = !separate;
    day.disabled = !visible || !separate;
    amount.disabled = !visible;
    day.max = visitDate() || "";
  }
  return {box, show, values: () => ({
    method: box.hidden ? "" : method.querySelector("select").value,
    amount_yen: box.hidden || !amount.value ? null : amount.valueAsNumber,
    service_on: day.disabled ? "" : day.value
  })};
}

function newVisitTasks(form, selected) {
  const select = key => form.querySelector('[name="' + key + '"]');
  const collection = field(["collect_money", "集金", "checkbox"], false, "new-visit");
  const pickup = PICKUPS.map(([key, name]) => field([key, name + "回収", "checkbox"], false, "new-visit"));
  const claim = field(["record_claim", "保険請求を確認", "checkbox"], false, "new-visit");
  const payment = collectionFields({}, () => select("visit_date").value);
  const hint = el("p", "", "hc-quiet");
  const section = el("fieldset", null, "visit-task-create", el("legend", "訪問時の用件"),
    el("div", null, "work-checks", collection, pickup, claim), payment.box, hint);
  form.append(section);
  const collect = collection.querySelector("input"), kind = select("kind"), status = select("status");
  const fields = [...section.querySelectorAll("input, select")];
  // These choices request work on a planned visit. They never record a payment or submit a claim.
  for (const input of fields) if (input.type === "checkbox") input.setAttribute("data-draft-choice", "");
  collect.setAttribute("data-draft-change", "");
  const accepts = (input, values) => {
    const proposed = values?.get(kind) ?? kind.value;
    if (!selected(proposed) || (values?.get(status) ?? status.value) === "cancelled") return false;
    const separate = COLLECTION_KINDS.includes(proposed);
    if (input.name === "service_on") return separate;
    if (input.name === "record_claim") return !proposed.includes(".task.");
    if (input.type === "checkbox") return !separate;
    return separate || (values ? values.get(collect) === true : collect.checked);
  };
  let optionalCollection = false, separate = false;
  // A mandatory collection can have been checked at form creation. Only an explicit choice is recoverable.
  collect.draftChanged = () => collect.checked;
  const sync = () => {
    if (!separate) optionalCollection = collect.checked;
    separate = COLLECTION_KINDS.includes(kind.value);
    section.disabled = section.hidden = !selected() || status.value === "cancelled";
    collect.checked = separate || optionalCollection;
    for (const entry of pickup) entry.hidden = separate;
    claim.hidden = kind.value.includes(".task.");
    payment.show(collect.checked, separate);
    // The fieldset alone locks an inactive section. Within an active one only visible, editable choices count.
    for (const input of fields) {
      input.disabled = !section.disabled && !accepts(input);
      const toggle = input.name === "method" || input.name === "amount_yen" ? collect : null;
      input.draftEnabledBy = {select: kind, container: section.disabled ? section : null, toggle,
        allows: values => accepts(input, values)};
    }
    hint.textContent = kind.value === "pharmacy.task.bereavement" ?
      "ご逝去後の集金です。訪問先は個別に確認して申し送りに記入してください。以前の住所はルートに使いません。" :
      "印を付けた用件は予定に表示します。訪問の実施と入金は別に記録します。";
  };
  collect.addEventListener("change", sync);
  kind.addEventListener("change", sync);
  select("visit_date").addEventListener("input", sync);
  status.addEventListener("change", sync);
  sync();
  const read = () => {
    if (section.hidden || !selected()) return null;
    const values = {collection: collect.checked ? "pending" : "none", ...payment.values(),
      claim: !claim.hidden && select("record_claim").checked ? "pending" : "none"};
    for (const [key] of PICKUPS) values[key] = !COLLECTION_KINDS.includes(kind.value) && select(key).checked ? "pending" : "none";
    if (!hasTask(values)) return null;
    return {request: {module: "pharmacy", values}, text: taskText(values)};
  };
  read.draftAccept = values => fields.every(input => !values.has(input) || accepts(input, values));
  return read;
}

// A received payment or a submitted claim already stops the cancellation on the server.
function cancelledWorkNote(tasks) {
  if (!hasTask(tasks) || ["waiting", "collected"].includes(tasks.collection) || tasks.claim === "submitted") return null;
  const open = taskLabels({...tasks, billing: null}, true).filter(([, tone]) => tone !== "done").map(([text]) => text);
  return open.length ? el("p", "この予定には、終わっていない用件が残っています（" + open.join("、") + "）。中止すると「" + OUTSTANDING_TITLE +
    "」に出なくなります。引き続き必要な用件は、別の予定に登録してください。", "visit-caution") : null;
}

async function paymentReview(patient, visit, tasks) {
  if (visit.status === "cancelled") return cancelledWorkNote(tasks);
  if (!(COLLECTION_KINDS.includes(visit.kind) ||
      ["pending", "waiting"].includes(tasks?.collection) || tasks?.claim === "pending")) return null;
  const date = tasks?.service_on || visit.visit_date;
  const data = await api("hc/pharmacy/coverage-on", {patient, date}).catch(() => null);
  if (!data?.billing) return el("p", "請求・回収の保留状況を取得できませんでした。集金前に保険情報を確認してください。", "visit-caution");
  return billingHeld(data.billing) ? el("p", careHoldReason(data.billing) + "のため、" + date +
    "分の請求と回収は保留です。訪問を登録しても保留は続きます。", "visit-caution") : null;
}

function taskHistory(items) {
  if (!items.length) return null;
  return el("details", null, "work-history", el("summary", "用件の更新履歴　" + items.length + "件"),
    el("ol", null, "visit-review-list", items.map(row => el("li", null, "",
      el("small", postTime(row.at) + "　" + row.actor_name, "hc-quiet"), el("div", taskText(row))))));
}

// ---------- 用件を開く・一覧へ戻る ----------
function openVisitTasks(visit, origin = null, back = null) {
  outstandingOrigin = origin && {...origin, visit: visit.visit_id, actor: hc.actor};
  const target = {tab: "visits", section: {visit: visit.visit_id, date: visit.visit_date, work: true}};
  return back ? openPatient(visit.patient_id, {...target, back}) : setScreen("patients", {patient: visit.patient_id, ...target});
}
const outstandingOriginOf = visit => outstandingOrigin?.visit === visit.visit_id && outstandingOrigin.actor === hc.actor ? outstandingOrigin : null;
function outstandingReturn(visit) {
  const origin = outstandingOriginOf(visit);
  if (!origin) return null;
  return el("button", (origin.task === "work" ? "訪問業務" : "未集金") + "の一覧に戻る", "text-button", {type: "button", onclick: async () => {
    outstandingResume = origin;
    // Keeping an unsaved entry cancels the move, and with it the wish to reopen the list.
    if (await setScreen("visits", {date: origin.date}) === false) outstandingResume = null;
  }});
}

// A collection-only visit settles its own mark. The visit the money was owed for keeps its own.
async function otherCollections(visit, serviceDay) {
  const through = visit.visit_date > siteToday() ? visit.visit_date : siteToday();
  const params = {through, task: "collection", scope: "person:" + visit.patient_id};
  if (hc.actor != null) params.actor = hc.actor;
  const data = await api("hc/pharmacy/outstanding-visits", params);
  if (!Array.isArray(data?.items) || data.items.some(row => row.patient_id !== visit.patient_id)) throw new Error();
  const sameDay = row => (row.visit_tasks.service_on || row.visit_date) === serviceDay;
  const rows = data.items.filter(row => row.visit_id !== visit.visit_id);
  return {rows: [...rows.filter(sameDay), ...rows.filter(row => !sameDay(row))], sameDay, more: data.more};
}
function otherCollectionsNote(found, open = null) {
  if (!found) return el("p", "この患者のほかの未集金を確認できませんでした。「" + OUTSTANDING_TITLE + "」で確認してください。", "visit-caution");
  if (!found.rows.length) return null;
  return el("div", null, "", el("p", "この患者には、ほかの未集金・入金待ちが" + found.rows.length + "件" + (found.more ? "以上" : "") +
    "残っています。今回の入金に含まれる分は、それぞれの訪問の「用件・集金」で回収済みにしてください。", "visit-caution"),
    el("ul", null, "visit-review-list", found.rows.map(row => {
      const text = visitWhen(row) + "　" + kindLabel(row.kind);
      return el("li", null, "work-link", open ? el("button", text, "text-button", {type: "button", onclick: () => open(row)}) : el("span", text),
        found.sameDay(row) ? chip("対象日が同じ") : null, visitTaskMarks(row, true));
    })));
}

function visitTaskEditor(visit, read, reload, afterSave = null) {
  const data = read.visit_tasks, hold = billingHeld(data.billing), separate = COLLECTION_KINDS.includes(visit.kind);
  const form = el("form", null, "visit-task-form");
  const actions = recordActions("用件・集金の更新", reload), problems = formProblems(form);
  const choices = {...COLLECTION_STATUS};
  if (separate) delete choices.none;
  const spec = [["collection", "集金状況", "select", choices]];
  if (!separate) spec.push(...PICKUPS.map(([key, name]) => [key, name + "回収", "select", PICKUP_STATUS]));
  if (!visit.kind.includes(".task.")) spec.push(["claim", "保険請求", "select", CLAIM_STATUS]);
  const grid = el("div", null, "work-fields", spec.map(s => field(s, data[s[0]], "visit-task")));
  const payment = collectionFields(data, () => visit.visit_date);
  const select = key => grid.querySelector('[name="' + key + '"]'), collection = select("collection");
  for (const option of collection.querySelectorAll("option")) {
    if (hold && ["collected", "waiting"].includes(option.value) && option.value !== data.collection) option.disabled = true;
  }
  const claim = select("claim"), paid = claim?.querySelector('option[value="submitted"]');
  if (paid && data.claim !== "submitted") paid.disabled = hold || visit.status !== "done";
  collection.onchange = () => payment.show(collection.value !== "none", separate);
  collection.dataset.draftChange = "true";
  collection.onchange();
  actions.controls.append(problems.summary);
  if (hold) actions.controls.append(el("p", careHoldReason(data.billing) +
    "のため、保険請求と自己負担金の回収を保留しています。" +
    (separate ? "対象日を変更する場合は、先に日付を保存してください。" : ""), "visit-caution"));
  let claimHint = null;
  if (claim && data.claim !== "submitted" && !hold && visit.status !== "done") {
    claimHint = el("p", "請求済みにするには、先に訪問を実施済みにしてください。", "hc-quiet", {id: claim.id + "-hint"});
    claim.setAttribute("aria-describedby", claimHint.id);
  }
  actions.controls.append(grid, ...(claimHint ? [claimHint] : []), payment.box, el("p", "実際の入金や請求を確認してから記録してください。ここで決済や請求の送信は行いません。", "hc-quiet"),
    el("button", "変更を確認", "button button-primary", {type: "submit"}));
  form.append(actions.box);
  const reset = guardForm(form, "訪問時の用件・集金");
  bindEditorDraft(form, ["visitTasks", visit.patient_id, visit.visit_id, visit.visit_date, read.version, data.billing?.revision ?? null]);
  form.onsubmit = event => {
    event.preventDefault();
    const values = {...formValues(grid, spec), ...payment.values()};
    const issues = [];
    if (["collected", "waiting"].includes(values.collection) && !values.method)
      issues.push({input: payment.box.querySelector("select"), text: "集金方法を選択してください。"});
    if (problems.show(issues)) return;
    if (Object.keys(values).every(key => values[key] === data[key])) {
      actions.message.textContent = "変更された項目がありません。"; return;
    }
    const target = {...data, ...values}, saved = "用件・集金状況を更新しました。";
    return actions.submit(async () => {
      const settles = separate && values.collection === "collected" && data.collection !== "collected";
      // Failing to look for other unpaid visits must not stop the receipt from being recorded.
      const others = settles ? await otherCollections(visit, values.service_on || visit.visit_date).catch(() => null) : undefined;
      const remaining = open => others === undefined ? null : otherCollectionsNote(others, open);
      const note = remaining(), origin = outstandingOriginOf(visit);
      return {op: "pharmacy/visit-tasks.save", clearDraft: reset,
        body: {id: visit.visit_id, expected_version: read.version, expected_review: data.billing.revision, values},
        review: {title: "用件と集金状況を更新しますか", fields: [["患者", visitIdentity(visit)],
          ["訪問", visitWhen(visit) + "　" + kindLabel(visit.kind)], ["変更前", taskText(data)], ["変更後", taskText(target)]],
          description: "訪問の実施状況は変わりません。", accept: "更新する", controls: note ? [note] : []},
        verify: result => result.record?.visit_id === visit.visit_id && result.record.version > read.version &&
          Object.keys(values).every(key => result.record.visit_tasks?.[key] === values[key]),
        saved, staleNotice: "予定または保険の確認状況が変わりました。表示を更新してください。",
        // Reading the page again closes this visit, so keep the next step on screen until it is chosen.
        onResult: afterSave || note || origin ? ({record}) => {
          reset();
          let message = actions.message;
          if (afterSave) {
            afterSave(record);
            // Rebuild the payment controls with the saved billing review and version.
            const next = visitTaskEditor(visit, record, reload, afterSave);
            form.before(next);
            form.remove();
            message = next.querySelector(".record-result");
          } else actions.controls.disabled = true;
          message.replaceChildren(...[el("p", saved), remaining(row => explainPatientScope(message, row.patient_id) || openVisitTasks(row, origin)), outstandingReturn(visit),
            !afterSave && el("button", "画面を更新する", "text-button", {type: "button", onclick: () => refreshAfterWrite(reload, false)})].filter(Boolean));
          message.focus();
        } : null};
    });
  };
  return form;
}

function visitTaskControl(visit, reload, afterSave = null) {
  if (!visit.visit_tasks) return null;
  const box = el("details", null, "visit-task-control", el("summary", "用件・集金", null,
    {"aria-label": visitActionLabel("用件・集金", visit)}));
  box.dataset.workVisit = String(visit.visit_id);
  const content = el("div");
  box.append(content);
  let loaded = false;
  box.ontoggle = async () => {
    if (!box.open || loaded) return;
    const actor = hc.actor, view = hc.view, current = () => box.isConnected && sameReader(actor) && view === hc.view && !closingSession;
    loaded = true;
    content.replaceChildren(el("p", "用件を読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const result = await api("hc/pharmacy/visit-tasks", {visit: visit.visit_id});
      if (!current()) return;
      if (result.visit_id !== visit.visit_id || result.patient_id !== visit.patient_id || result.version !== visit.version) {
        content.replaceChildren(readProblem("予定が更新されました。表示を更新してから変更してください。", null, reload)); return;
      }
      content.replaceChildren();
      if (visit.status !== "cancelled" && !hc.readOnly) content.append(visitTaskEditor(visit, result, reload, afterSave));
      const back = outstandingReturn(visit);
      if (back) content.prepend(back);
      const history = taskHistory(result.items);
      if (history) content.append(history);
      else if (!content.children.length) content.append(el("p", "用件の更新履歴はありません。", "hc-quiet"));
    } catch (error) {
      if (current()) {loaded = false; content.replaceChildren(readProblem("用件を読み込めませんでした。", error, reload));}
    }
  };
  return box;
}

function collectionVisitForm(date, reload) {
  const box = el("div", null, "collection-entry"), editor = el("div");
  const choose = scheduledPatientPicker("集金先の患者（利用終了を含む）", {activeOnly: false, changed: () => {
    const patient = choose.selected();
    if (!patient) return;
    directory.hidden = true;
    const back = el("button", "患者を選び直す", "text-button", {type: "button", onclick: () =>
      leaveEditors(editor, () => {
        editor.replaceChildren(); directory.hidden = false; choose.reset(); choose.pick.focus();
      }).catch(fail)});
    const kinds = Object.fromEntries(COLLECTION_KINDS.map(code => [code, kindLabel(code)]));
    const form = patientVisitForm(patient, null, reload, date, {kinds, title: "集金のみの予定",
      defaults: {kind: COLLECTION_KINDS[0], staff_id: hc.actor, planned_minutes: 15}});
    editor.replaceChildren(back, form);
    form.querySelector('[name="kind"]').focus();
  }});
  const directory = el("div", null, "work-fields", ...choose.fields);
  box.append(el("h4", "集金のみの予定"), el("p", "事務員だけで訪問できます。ご逝去後は、患者を選んでから種類を「集金のみ（ご逝去後）」にします。", "hc-quiet"),
    directory, choose.note, editor);
  return {box, load: choose.load};
}

function dayWorkSummary(shown) {
  const rows = shown.filter(visit => visit.status !== "cancelled" && hasTask(visit.visit_tasks));
  if (!rows.length) return null;
  const filters = [
    ["未集金", t => t.collection === "pending" && !billingHeld(t.billing)],
    ["入金待ち", t => t.collection === "waiting" && !billingHeld(t.billing)],
    ["回収済み", t => t.collection === "collected"],
    ["保留", t => billingHeld(t.billing)], ["処方せん未回収", t => t.prescription === "pending"],
    ["書類未回収", t => t.paperwork === "pending"], ["未請求", t => t.claim === "pending" && !billingHeld(t.billing)]
  ];
  const picks = el("div", null, "chips"), list = el("ul", null, "visit-review-list");
  const show = (items, button) => {
    for (const item of picks.children) item.setAttribute("aria-pressed", String(item === button));
    list.replaceChildren(...items.map(visit => el("li", null, "work-link",
      el("button", (visit.start_time || "時刻未定") + "　" + visitIdentity(visit), "text-button", {type: "button", onclick: () => {
        const control = list.closest(".day-visits")?.querySelector('[data-work-visit="' + visit.visit_id + '"]');
        if (control) {control.open = true; control.querySelector("summary").focus(); control.scrollIntoView({block: "center"});}
      }}), visitTaskMarks(visit))));
  };
  const counts = [];
  for (const [label, test] of [["すべて", () => true], ...filters]) {
    const items = rows.filter(visit => test(visit.visit_tasks));
    if (!items.length) continue;
    const text = label + " " + items.length;
    if (label !== "すべて" && label !== "回収済み") counts.push(text);
    const pick = el("button", text, "chip chip-filter", {type: "button", onclick: () => show(items, pick)});
    picks.append(pick);
  }
  show(rows, picks.firstChild);
  return el("details", null, "day-work", el("summary", "用件・集金 " + rows.length + "件" +
    (counts.length ? "　" + counts.join(" ・ ") : "")), picks, list);
}

// The server totals the whole filtered list; a page of rows is never presented as the sum.
function outstandingTotal({count, collections, amount_yen: amount, without_amount: missing}) {
  const parts = ["該当 " + count + "件"];
  if (collections) parts.push("未集金・入金待ち " + collections + "件" + (missing < collections ? "　金額の合計 " + yenText(amount) : "") +
    (missing ? (missing < collections ? "　ほかに金額未入力 " + missing + "件" : "　金額未入力") : ""));
  return parts.join(" ・ ");
}

function outstandingVisitTasks(date) {
  let resume = outstandingResume?.date === date && outstandingResume.actor === hc.actor ? outstandingResume : null;
  outstandingResume = null;
  const group = field(["task", "確認する用件", "select", {all: "集金・回収・請求のすべて", work: "訪問業務", collection: "未集金・入金待ち",
    prescription: "処方せん未回収", paperwork: "書類未回収", claim: "未請求", hold: "介護保険の保留"}], resume?.task || "all", "outstanding");
  const payment = field(["method", "集金方法", "select", {...COLLECTION_METHODS, "": "すべての方法"}], resume?.method || "", "outstanding");
  const task = group.querySelector("select"), method = payment.querySelector("select");
  const status = el("p", "", "hc-quiet"), narrowed = el("p", "", "state-note");
  const people = el("div", null, "work-checks day-staff", {role: "group", "aria-label": "一覧の担当"});
  const results = el("div"), reload = el("button", "更新する", "text-button", {type: "button"});
  const heading = el("summary", OUTSTANDING_TITLE, "button");
  const box = el("details", null, "outstanding-visits", heading, status, narrowed, people,
    el("div", null, "work-fields", group, payment), results, reload);
  // ``outer`` is the day board's own staff filter. The list starts from it and can then be read on its own.
  let staff = resume?.staff ?? "all", outer = {key: "all", name: "全員"}, turn = 0;
  const picks = new Map();
  const staffName = () => staff === "all" ? "全員" : staff === hc.actor ? "自分" : outer.name;
  const describe = () => {
    status.textContent = date + "まで ・ 担当 " + staffName() + " ・ " + scopeLabel() +
      (task.value === "work" ? "" : "。保留分を含め、古い順に表示します。");
    narrowed.hidden = staff === "all" || staff !== outer.key;
    narrowed.textContent = narrowed.hidden ? "" : "この日の表示を担当「" + outer.name + "」で絞り込んでいるため、この一覧も" +
      (task.value === "work" ? "同じ担当で絞り込みます。" : "その担当の訪問だけです。");
    for (const [key, pick] of picks) pick.setAttribute("aria-pressed", String(key === staff));
  };
  const choose = key => {staff = key; describe(); return load();};
  const item = visit => {
    const link = el("button", visitIdentity(visit), "text-button", {type: "button"});
    link.onclick = () => openVisitTasks(visit, {date, staff, task: task.value, method: method.value});
    return el("li", null, "outstanding-visit",
      el("small", visitWhen(visit) + "　" + kindLabel(visit.kind) + "　" + (visit.staff_name || "担当未定")),
      link, visitTaskMarks(visit, true));
  };
  const nothing = () => {
    if (staff === "all") return [el("p", "該当する用件はありません。", "hc-quiet", {role: "status"})];
    return [el("p", "担当「" + staffName() + "」の訪問に、該当する用件はありません。ほかの担当の訪問は含みません。", "hc-quiet", {role: "status"}),
      el("button", "全員の分を表示", "button", {type: "button", onclick: () => {choose("all"); picks.get("all").focus();}})];
  };
  const load = async () => {
    const generation = ++turn, actor = hc.actor, view = hc.view, scope = hc.scope;
    const current = () => generation === turn && box.isConnected && box.open && !closingSession &&
      scope === hc.scope && view === hc.view && sameReader(actor);
    results.replaceChildren();
    if (!current()) return;
    describe();
    // Back from a visit opened here, the list's own heading takes focus once.
    const landed = () => {
      if (!resume || !current()) return;
      resume = null;
      heading.focus({preventScroll: true});
      heading.scrollIntoView({block: "center"});
    };
    if (task.value === "work") {
      await outstandingWork(results, date, {staff, name: staffName()}, current);
      return landed();
    }
    const params = scopeParams({through: date, staff, task: task.value, method: task.value === "collection" ? method.value : ""});
    const page = async offset => {
      const data = await api("hc/pharmacy/outstanding-visits", {...params, offset});
      if (!Array.isArray(data?.items) || !data.totals || !data.items.every(row => scopeAllowsPatient(row.patient_id))) throw new Error();
      return data;
    };
    results.append(el("p", "未完了の用件を確認しています…", "hc-quiet", {role: "status"}));
    try {
      const data = await page(0);
      if (!current()) return;
      const list = el("ol", null, "care-records");
      if (data.items.length) results.replaceChildren(el("p", outstandingTotal(data.totals), "", {role: "status"}), list,
        historyPages(list, data, item, page, "さらに表示", current, load));
      else results.replaceChildren(...nothing());
    } catch (error) {
      if (current()) results.replaceChildren(readProblem("未完了の用件を取得できませんでした。", error, load));
    }
    landed();
  };
  payment.hidden = task.value !== "collection";
  task.onchange = () => {payment.hidden = task.value !== "collection"; load();};
  box.ontoggle = method.onchange = reload.onclick = load;
  box.open = Boolean(resume);
  return {box, pick(key, name) {
    outer = {key, name};
    const choices = new Map([["all", "全員"], ...(hc.actor == null ? [] : [[hc.actor, "自分"]])]);
    if (!choices.has(key)) choices.set(key, name);
    // Coming back keeps the list's own choice, unless the board no longer offers that person.
    staff = resume && choices.has(resume.staff) ? resume.staff : key;
    picks.clear();
    for (const [value, label] of choices) picks.set(value, el("button", label, "chip chip-filter", {type: "button", onclick: () => choose(value)}));
    people.replaceChildren(el("span", "担当", "hc-quiet"), ...picks.values());
    describe();
    load();
  }};
}

const VISIT_WORK_STATUSES = {...TASK_STATUSES, blocked: "中断"};
// The kinds a work item is stored with (pharmacy_episodes.WORK_ITEM_KINDS).
const VISIT_WORK_KINDS = {entry: "入力", packaging: "一包化", audit: "監査", stapling: "ホチキス止め", set: "セット", delivery: "配達",
  drug_history: "薬歴", report: "報告書", plan_review: "計画の見直し", dispensing_exception: "調剤の例外対応", remaining_medication: "残薬"};
const visitWorkKind = kind => VISIT_WORK_KINDS[kind] || "その他の業務";

// Unfinished work up to a day. A row outside the range asked for means the answer is not this list's.
async function visitWorkPage(params, offset, options) {
  const data = await api("hc/pharmacy/work-items", {...params, offset}, options);
  if (!Array.isArray(data?.items) || data.items.some(row => !scopeAllowsPatient(row.patient_id) ||
      !row.visit_date || row.visit_date > params.through || !visitWorkOpen(row)))
    throw new Error();
  return data;
}

// The list as long as it was: a change or a way back leaves the opened rows where the reader found them.
async function visitWorkShown(page, wanted, current) {
  let data = await page(0);
  while (current() && data.more && data.items.length < wanted) {
    const next = await page(data.items.length);
    // Pages of two states do not make one list. The next page then says that the list has changed.
    if (next.history_revision !== data.history_revision) break;
    data = {...data, items: [...data.items, ...next.items], more: next.more && next.items.length > 0};
  }
  return data;
}

// Two lists with two owners: the work is its assignee's, a visit without records is the visiting staff member's.
async function outstandingWork(results, through, {staff, name}, current) {
  const params = scopeParams({through, ...(staff === "all" ? {} : {assignee: staff})});
  const work = el("div"), missing = el("div", null, "unrecorded-visits");
  const lines = () => [...work.querySelectorAll("li")];
  // A new priority can move a refused edit beyond the pages already displayed. Keep it only in this list.
  const conflicts = new Map();
  const render = row => visitWorkRow(row, through, current, refresh, conflicts.get(row.work_item_id));
  let turn = 0;
  const read = async () => {
    const mine = ++turn, latest = () => mine === turn && current();
    await Promise.all([readWork(latest), readMissing(latest)]);
    return latest();
  };
  const refresh = async (id, conflict = null) => {
    const own = line => line.dataset.workItem === String(id), place = lines().findIndex(own);
    if (!current()) return;
    if (conflict && scopeAllowsPatient(conflict.patient)) conflicts.set(id, conflict);
    else conflicts.delete(id);
    if (!await read()) return;
    const rows = lines(), kept = rows.find(own);
    if (conflict && !kept && scopeAllowsPatient(conflict.patient)) {
      // A completed task or a new owner can also remove the row from this filter.
      work.prepend(el("p", conflict.notice, "state-note", {role: "status"}));
    }
    // The saved line, or the one that took its place. A reader who has moved on is left alone.
    const focused = document.activeElement;
    if (focused && focused !== document.body && !results.contains(focused)) return;
    const line = kept || rows[Math.min(place, rows.length - 1)] || results;
    line.focus({preventScroll: true});
    line.scrollIntoView({block: "nearest"});
  };
  const readWork = outstandingWorkPart(work, "訪問業務を取得できませんでした。",
    offset => visitWorkPage({...params, order: "due"}, offset), render, read,
    (data, ...list) => {
      if (staff === "all" && !Number.isSafeInteger(data.totals?.count)) throw new Error();
      return [el("h4", "未完了の訪問業務"),
        el("p", "業務担当「" + name + "」の業務を、優先度・期限の順に表示します。" +
          (through === siteToday() ? "" : "期限超過は" + longDay(through) + "の時点です。"), "hc-quiet"),
        el("p", data.items.length ? visitWorkCount(data, staff) : "該当する未完了の訪問業務はありません。", "", {role: "status"}), ...list];
    });
  const readMissing = outstandingWorkPart(missing, "薬歴・報告書の記録を確認できない訪問を取得できませんでした。",
    offset => unrecordedVisitPage(params, offset), row => unrecordedVisitRow(row, {date: through, staff, task: "work", method: ""}), read,
    (data, ...list) => data.items.length ? [el("h4", "確定した薬歴・報告書を確認できない訪問"),
      el("p", "訪問担当「" + name + "」の訪問を、新しい順に表示します。", "hc-quiet"), ...list] : []);
  results.tabIndex = -1;
  results.replaceChildren(work, missing);
  work.append(el("p", "訪問業務を確認しています…", "hc-quiet", {role: "status"}));
  await read();
}
// The totals are the whole range's. One person's list counts only what it has read.
function visitWorkCount({items, more, totals}, staff) {
  return staff === "all" ? "該当 " + totals.count + "件　期限超過 " + totals.overdue + "件 ・ 担当なし " + totals.unassigned +
    "件 ・ 中断 " + totals.blocked + "件" : "該当 " + items.length + (more ? "件以上" : "件");
}
// The work and the visits without records are read and continued apart: neither hides the other when it fails.
function outstandingWorkPart(box, problem, fetchPage, row, read, layout) {
  let shown = 0;
  return async current => {
    const page = async offset => {
      const data = await fetchPage(offset);
      if (current()) shown = offset + data.items.length;
      return data;
    };
    try {
      const data = await visitWorkShown(page, shown, current);
      if (!current()) return;
      const list = el("ol", null, "care-records");
      const more = historyPages(list, data, row, page, "さらに表示", current, read);
      box.replaceChildren(...layout(data, ...(data.items.length ? [list, more] : [])));
    } catch (error) {
      if (current()) box.replaceChildren(readProblem(problem, error, read));
    }
  };
}

// Read from the records themselves, with no work item behind them: what the board has not seen confirmed, not what was left undone.
async function unrecordedVisitPage(params, offset) {
  const data = await api("hc/pharmacy/work-items", {...params, unrecorded: 1, offset});
  if (!Array.isArray(data?.items) || data.items.some(row => !scopeAllowsPatient(row.patient_id) || !Array.isArray(row.missing) || !Array.isArray(row.finished)))
    throw new Error();
  return data;
}
function unrecordedVisitRow(row, origin) {
  return el("li", null, "outstanding-visit",
    el("small", visitWhen(row) + "　" + kindLabel(row.kind) + "　" + "訪問担当 " + (row.staff_name || "未定")),
    el("button", visitIdentity(row), "text-button", {type: "button", onclick: () => openVisitTasks(row, origin)}),
    // Work marked done is no proof of the record, which may also be kept elsewhere. Both are said, neither is judged.
    ...[[false, "　確定の記録なし"], [true, "　作業済み・確定の記録なし"]].flatMap(([finished, state]) => {
      const kinds = row.missing.filter(kind => row.finished.includes(kind) === finished);
      return kinds.length ? [el("div", kinds.map(visitWorkKind).join("・") + state)] : [];
    }));
}

// What to look at first. The day a list is read up to decides what is late, as in its count.
function visitWorkChips(row, through) {
  const urgent = ["urgent", "high"].includes(row.priority);
  return [...(urgent ? [chip("優先度 " + TASK_PRIORITIES[row.priority], "warn")] : []),
    ...(row.due_date && row.due_date < through ? [chip("期限超過", "warn")] : []),
    chip(VISIT_WORK_STATUSES[row.status], row.status === "blocked" ? "warn" : "")];
}
const visitWorkDue = row => row.due_date ? longDay(row.due_date) : "なし";
const visitWorkOwner = row => row.assignee_name || "未定";
const visitWorkOpen = row => ["open", "in_progress", "blocked"].includes(row.status);

function visitWorkRow(row, through, current, refresh, conflict) {
  const patient = row.patient_name + "（患者ID " + row.patient_id + "）";
  const facts = el("div"), item = el("li", null, "outstanding-visit", facts);
  item.tabIndex = -1;
  item.dataset.workItem = String(row.work_item_id);
  facts.append(
    el("small", "訪問 " + longDay(row.visit_date) + "　期限 " + visitWorkDue(row) +
      (row.priority === "normal" ? "　優先度 通常" : "")),
    el("div", null, "", el("strong", patient + "　" + row.title)),
    el("div", null, "chips", ...visitWorkChips(row, through), el("span", "業務担当 " + visitWorkOwner(row))),
    ...(row.status === "blocked" ? [el("p", "中断の理由　" + row.blocked_reason, "state-note")] : []));
  if (!canWriteNonclinical() || !hc.actor) return item;
  const action = recordActions("訪問業務 " + row.title, () => refresh(row.work_item_id));
  let draft = {};
  if (conflict?.patient === row.patient_id) {
    draft = conflict.draft;
    action.message.textContent = conflict.notice + "確かめてからもう一度操作してください。";
  }
  // Another device was first. Show what is stored now beside what this line said; nothing is sent again by itself.
  const changed = async () => {
    const unread = "最新の内容を確認できませんでした。変更は保存していません。もう一度お試しください。";
    const data = await api("hc/pharmacy/work-items", {patient: row.patient_id, id: row.work_item_id}).catch(() => null);
    if (!current() || !item.isConnected) return "";
    const now = data?.items?.length === 1 ? data.items[0] : null;
    if (now?.work_item_id !== row.work_item_id || now.patient_id !== row.patient_id) return unread;
    const said = [["題名", held => held.title], ["優先度", held => TASK_PRIORITIES[held.priority]], ["期限", visitWorkDue],
      ["業務担当", visitWorkOwner], ["状態", held => VISIT_WORK_STATUSES[held.status]]].flatMap(([name, read]) =>
      read(row) === read(now) ? [] : [name + "　" + read(row) + " → " + read(now)]);
    const notice = "ほかの操作で内容が変わりました。変更は保存していません。" + said.join("、") + (said.length ? "。" : "");
    await refresh(row.work_item_id, {patient: row.patient_id, notice, draft});
    return notice;
  };
  const operation = (label, request) => {
    const button = el("button", label, "button", {type: "button"});
    button.onclick = () => {
      const {op, body, review, saved} = request();
      return action.submit({op, saved, cancelFocus: button, onReviewChanged: changed,
        body: choice => ({id: row.work_item_id, expected_version: row.version, ...body(choice)}),
        review: {fields: [["患者", patient], ["訪問日", longDay(row.visit_date)], ["業務", row.title],
          ["業務担当", visitWorkOwner(row)]], ...review}}, {guard: current});
    };
    return button;
  };
  const assign = () => {
    const choice = field(["staff_id", "新しい担当", "staff"], null, "visit-work"), input = choice.querySelector("select");
    return {op: "pharmacy/work_item.assign", body: staff_id => ({staff_id}), saved: "担当を割り当てました。",
      review: {title: "訪問業務の担当を決めますか", controls: [choice], accept: "割り当てる",
        collect: problems => problems.show(input.value ? [] : [{input, text: "担当を選んでください。"}]) ? null : Number(input.value)}};
  };
  const correct = () => {
    const held = {...row, ...draft}, {normal, high, urgent} = TASK_PRIORITIES;
    const controls = [["title", "題名（必須）"], ["priority", "優先度", "select", {normal, high, urgent}], ["due_date", "期限", "date"]]
      .map(spec => field(spec, held[spec[0]], "visit-work"));
    const [title, priority, due] = controls.map(box => box.querySelector("input, select"));
    title.maxLength = 100;
    return {op: "pharmacy/work_item.update", body: values => {draft = values; return {values};}, saved: "訪問業務を更新しました。",
      review: {title: "訪問業務の題名・優先度・期限を直しますか", controls, accept: "変更を保存",
        fields: [["患者", patient], ["訪問日", longDay(row.visit_date)], ["種別", visitWorkKind(row.kind)], ["いまの題名", row.title],
          ["いまの優先度", TASK_PRIORITIES[row.priority]], ["いまの期限", visitWorkDue(row)]],
        collect(problems) {
          const next = {title: title.value.trim(), priority: priority.value, due_date: due.value || null};
          const values = Object.fromEntries(Object.entries(next).filter(([key, value]) => value !== row[key]));
          return problems.show([...(next.title ? [] : [{input: title, text: "題名を入力してください。"}]),
            ...(due.validity?.badInput ? [{input: due, text: "期限を最後まで入力するか、空欄にしてください。"}] : []),
            ...(Object.keys(values).length ? [] : [{input: title, text: "変更がありません。"}])]) ? null : values;
        }}};
  };
  const turn = (to, label) => () => ({op: "pharmacy/work_item.transition", saved: "訪問業務を更新しました。",
    body: reason => ({to_status: to, ...(to === "blocked" ? {reason} : {})}),
    review: {title: "訪問業務を" + label, accept: label, reason: to === "blocked" ? {label: "中断の理由", limit: 500} : null}});
  const buttons = el("div", null, "card-actions");
  action.controls.append(buttons);
  buttons.append(operation("担当を割り当てる", assign),
    operation("題名・優先度・期限を直す", correct),
    ...(row.status === "blocked" ? [["open", "再開する"]] : [["done", "済みにする"], ["blocked", "中断する"]])
      .map(([to, label]) => operation(label, turn(to, label))));
  item.append(action.box);
  return item;
}

// A work item belongs to an episode, separately from payment and pickup. Read the
// selection in its current patient/day, without opening a memo or a change form.
function selectedVisitWork(visit, id, current, openVisit) {
  const detail = el("div", null, "visit-work-detail", {role: "status"});
  const box = el("section", null, "visit-work-selection", {"aria-label": "訪問業務"}, detail);
  const valid = () => current() && box.isConnected;
  const show = async () => {
    detail.replaceChildren(el("p", "訪問業務を確認しています…", "is-loading"));
    const data = await api("hc/pharmacy/work-items", {patient: visit.patient_id, on: visit.visit_date, id}).catch(() => null);
    if (!valid()) return;
    if (!Array.isArray(data?.items)) {
      detail.replaceChildren(readProblem("訪問業務を読み込めませんでした。", null, show));
      return;
    }
    const item = data.items.length === 1 && !data.more ? data.items[0] : null;
    if (item?.work_item_id !== id || item.patient_id !== visit.patient_id || item.visit_id !== visit.visit_id ||
        item.visit_status !== visit.status || item.visit_kind !== visit.kind) {
      detail.replaceChildren(el("p", "この訪問に該当する業務を確認できませんでした。もう一度検索してください。", "state-note"));
      return;
    }
    const owner = scheduledStaffName({staff_id: item.assignee_staff_id, staff_name: item.assignee_name});
    const status = VISIT_WORK_STATUSES[item.status] || "状態未確認";
    const priority = TASK_PRIORITIES[item.priority] || "未確認";
    const urgency = ["urgent", "high"].includes(item.priority);
    const picks = el("div", null, "chips", chip(status, item.status === "blocked" ? "warn" : ""),
      chip("優先度 " + priority, urgency ? "warn" : ""));
    if (visit.status === "cancelled") picks.append(chip("訪問は中止", "warn"));
    const meta = el("div", null, "visit-work-meta", el("span", "担当　" + owner),
      el("span", "期限　" + (item.due_date ? longDay(item.due_date) : "なし")));
    const open = el("button", "この訪問を開く", "text-button", {type: "button", onclick: () => valid() && openVisit()});
    detail.replaceChildren(el("h4", item.title), picks, meta,
      ...(item.status === "blocked" && item.blocked_reason ? [el("p", "中断の理由　" + item.blocked_reason, "state-note")] : []),
      el("div", null, "visit-list-tools", el("span", "訪問 " + visitWhen(visit)), open));
  };
  show();
  return box;
}

// ---------- The work part of the today screen ----------
const TODAY_WORK_FILTERS = {"": ["すべて", "count", {}], overdue: ["期限超過", "overdue", {overdue: 1}],
  unassigned: ["担当なし", "unassigned", {assignee: "none"}], blocked: ["中断", "blocked", {status: "blocked"}]};
// The occupation decides which list comes first. What the lists hold and count is the same for everyone.
function todayWorkOrder() {
  const staff = hc.staff.find(row => row.staff_id === hc.actor);
  const has = code => Boolean(staff?.active && staff.qualifications?.includes(code));
  const order = has("pharmacy.pharmacist") ? ["periods", "work", "starts"] :
    has("core.clerk") ? ["starts", "work", "periods"] : ["work", "periods", "starts"];
  return ["receipts", ...order];
}
function todayVisitWork(board) {
  const parts = {receipts: el("div", null, "today-receipt-list"), work: el("div", null, "today-work-list"),
    periods: el("div", null, "today-work-list"), starts: el("div", null, "today-work-list")};
  const groups = el("div", null, "today-work-lists");
  const box = el("section", null, "today-board-part", {"aria-label": "やること"}, el("h3", "やること", "", {tabIndex: -1}), groups);
  const itemReads = panelReads(board.signal), rxReads = panelReads(board.signal), receiptReads = panelReads(board.signal);
  const owner = row => row.assignee_name ? scheduledStaffName({staff_id: row.assignee_staff_id, staff_name: row.assignee_name}) : "未定";
  const workItem = (row, through) => {
    if (![row.patient_id, row.visit_id, row.work_item_id].every(id => Number.isSafeInteger(id) && id > 0) ||
        !row.visit_date || shiftDay(row.visit_date, 0) !== row.visit_date) throw new Error("invalid_work_item");
    const finished = row.status === "done", chips = finished ? [] : visitWorkChips(row, through), status = VISIT_WORK_STATUSES[row.status];
    const kind = visitWorkKind(row.kind), due = row.due_date ? dayLabel(row.due_date) : "なし", staff = owner(row);
    const blocked = row.status === "blocked" ? row.blocked_reason || "記録なし" : "";
    const when = finished ? "完了 " + postTime(row.completed_at) : "期限 " + due;
    return {key: "work:" + row.work_item_id, person: row, subject: row.title || kind, chips,
      facts: kind + "　" + when + "　業務担当 " + staff + (finished ? "" : "　訪問 " + dayLabel(row.visit_date)),
      note: blocked ? "中断の理由　" + blocked : "",
      fields: () => [["業務", kind], ["訪問日", longDay(row.visit_date)], ["期限", row.due_date ? longDay(row.due_date) : "なし"],
        ["状態", status], ["完了日時", finished ? postTime(row.completed_at) : ""], ["中断の理由", blocked],
        ["業務担当", staff], ["優先度", TASK_PRIORITIES[row.priority]]],
      action: "訪問の用件・集金を開く", open: back => openVisitTasks(row, null, back)};
  };

  async function readItems(through, focusFilter = false) {
    board.close(parts.work);
    const {signal, current} = itemReads.begin(careScopeGuard());
    const place = board.place(), wanted = place.shown, filter = place.filter;
    const params = scopeParams({through, order: "due", ...TODAY_WORK_FILTERS[filter][2]});
    const page = async offset => {
      const data = await visitWorkPage(params, offset, {signal});
      if (current()) place.shown = offset + data.items.length;
      return data;
    };
    const retry = () => readItems(through);
    try {
      const data = await visitWorkShown(page, wanted, current);
      if (!current() || !box.isConnected) return;
      const {totals} = data, [, key] = TODAY_WORK_FILTERS[filter];
      if (!Number.isSafeInteger(totals?.count)) throw new Error();
      const picks = el("div", null, "today-work-filters", {role: "group", "aria-label": "訪問業務の絞り込み"});
      for (const [value, [label, count]] of Object.entries(TODAY_WORK_FILTERS)) {
        if (value && value !== filter && !totals[count]) continue;
        picks.append(el("button", label + " " + totals[count] + "件", "chip chip-filter", {type: "button",
          "aria-pressed": String(value === filter), onclick: () => {
            Object.assign(board.place(), {filter: value, shown: 0});
            return readItems(through, true);
          }}));
      }
      const list = el("ol", null, "care-records");
      const render = row => board.row({...workItem(row, through), current});
      const rest = historyPages(list, data, render, page, "さらに表示", current, retry);
      parts.work.replaceChildren(el("h4", "訪問業務"), ...(totals.count ? [picks] : []),
        ...(data.items.length ? board.fold(list, "work" + filter, totals[key], rest).filter(Boolean) :
          [el("p", totals.count ? "該当する訪問業務はありません。" : "未完了の訪問業務はありません。", "hc-quiet")]));
      if (focusFilter) [...picks.children].find(pick => pick.getAttribute("aria-pressed") === "true")?.focus({preventScroll: true});
    } catch (error) {
      if (!current() || !box.isConnected) return;
      parts.work.replaceChildren(el("h4", "訪問業務"), readProblem("訪問業務を取得できませんでした。", error, retry));
    }
  }

  async function readReceipts() {
    const {signal, current} = receiptReads.begin(careScopeGuard());
    if (!hc.actor) {
      parts.receipts.replaceChildren();
      return;
    }
    const retry = () => readReceipts();
    try {
      const data = await receiptBacklogPage("", 0, {signal});
      if (!current() || !box.isConnected) return;
      const counts = data.counts;
      if (!counts.receipts) {
        parts.receipts.replaceChildren();
        return;
      }
      const open = filter => {
        if (!current() || !box.isConnected) return;
        return setScreen("pharmacy.office", {receiptBacklog: {filter, origin: "today"}});
      };
      const facts = [["自分", counts.mine], ["担当なし", counts.unassigned], ["訪問なし", counts.no_visit]]
        .filter(([, count]) => count).map(([label, count]) => label + " " + count + "枚").join("・");
      const main = el("button", null, "button button-primary rx-entry-backlog-open", {type: "button",
        "aria-label": "入力待ち " + counts.receipts + "枚の受取一覧へ", onclick: () => open(counts.mine ? "mine" : "")},
        el("span", "入力待ち " + counts.receipts + "枚"), facts ? el("small", facts) : null);
      const picks = el("div", null, "today-work-filters", {role: "group", "aria-label": "入力待ちの絞り込み"});
      for (const [filter, label] of [["mine", "自分"], ["unassigned", "担当なし"], ["no_visit", "訪問なし"]]) {
        if (!counts[filter]) continue;
        picks.append(el("button", label + " " + counts[filter] + "件", "chip chip-filter", {type: "button",
          onclick: () => open(filter)}));
      }
      parts.receipts.replaceChildren(el("h4", "処方箋"), el("div", null, "today-board-row rx-entry-backlog-today",
        main, picks.children.length ? picks : null));
    } catch (error) {
      if (!current() || !box.isConnected) return;
      parts.receipts.replaceChildren(el("h4", "処方箋"), readProblem("入力待ちの受取を取得できませんでした。", error, retry));
    }
  }

  // One read holds both lists: a prescription without a start date cannot have its period confirmed yet.
  async function readPrescriptions() {
    const {signal, current} = rxReads.begin(careScopeGuard());
    const lists = {periods: "服用期間の確定待ち", starts: "服用開始日の未入力"};
    try {
      const data = await api("hc/pharmacy/pending-periods", {}, {signal});
      if (!current() || !box.isConnected) return;
      if (!Array.isArray(data?.items) || typeof data.truncated !== "boolean") throw new Error();
      const rows = scopedRows(data.items, "patient");
      if (rows.some(row => ![row.patient_id, row.prescription_id].every(id => Number.isSafeInteger(id) && id > 0) ||
          typeof row.missing_start !== "boolean")) throw new Error("invalid_prescription");
      for (const [key, title] of Object.entries(lists)) {
        const own = rows.filter(row => row.missing_start === (key === "starts"));
        const list = el("ol", null, "care-records", own.map(row => board.row({key: "rx:" + row.prescription_id,
          person: {patient_name: row.name, patient_id: row.patient_id}, subject: row.missing_start ? "服用開始日" : "服用期間",
          facts: pharmacyRxLabel(row), chips: [chip(row.missing_start ? "未入力" : "確定待ち")], current,
          fields: () => [["処方", pharmacyRxLabel(row)], ["状態", title]],
          // The pending list identifies a record, not a verified selection for dispensing.
          action: "処方を開く", open: back => openRegisterSearchHit(
            {source: "prescriptions", patient_id: row.patient_id, prescription_id: row.prescription_id}, "prescriptions", {
              caption: `「今日」で選んだ処方（処方ID ${row.prescription_id}）`,
              workTarget: {patient: row.patient_id, section: "prescriptions", current: careScopeGuard()},
              navigate: options => openPatient(row.patient_id, {...options, back})
            })})));
        parts[key].replaceChildren(...(own.length || data.truncated ? [el("h4", title + " " + own.length + "件"),
          ...(data.truncated ? [el("p", "処方の新しい順に" + data.items.length + "件だけを調べています。ほかにもあります。", "visit-caution")] : []),
          ...board.fold(list, key, own.length).filter(Boolean)] : []));
      }
    } catch (error) {
      if (!current() || !box.isConnected) return;
      parts.starts.replaceChildren();
      parts.periods.replaceChildren(readProblem("服用期間の確認待ちを取得できませんでした。", error, readPrescriptions));
    }
  }

  return {box,
    async read(through) {
      board.close(groups);
      groups.replaceChildren(...todayWorkOrder().map(key => parts[key]));
      for (const part of Object.values(parts)) part.replaceChildren();
      parts.work.append(el("p", "訪問業務を確認しています…", "hc-quiet", {role: "status"}));
      await Promise.all([readItems(through), readPrescriptions(), readReceipts()]);
      board.landed();
    },
    async finished(day, signal) {
      const data = await api("hc/pharmacy/work-items", scopeParams({completed_on: day}), {signal});
      if (!Array.isArray(data?.items) || data.items.some(row => row.status !== "done" || !scopeAllowsPatient(row.patient_id) ||
          !Number.isFinite(row.completed_at) || jstDayStart(row.completed_at) !== jstDayStart(dayOf(day).getTime() / 1000)))
        throw new Error();
      return {more: data.more, rows: data.items.map(row => workItem(row, day))};
    }};
}
// The board's two taps are the visit run's own records, sent with the versions the list showed.
async function advanceVisit(visit, to) {
  const body = {...pharmacyRunVersions(visit, visit.progress), to};
  const {run} = await hcPost("pharmacy/visit-run.progress", body, {quiet: true, verify: ({run}) =>
    pharmacyRunMatches(visit, run) && run.supported && run.episode?.phase === to && run.episode.version > visit.progress.version});
  return run;
}

const pharmacyVisitWork = {sharedKinds: ["core.other"], today: todayVisitWork, advance: advanceVisit,
  historyMarks: "hc/pharmacy/visit-marks", missingMarks: "hc/pharmacy/visits-missing-marks",
  supportsFlow: pharmacyWorkVisit, dayFlow: pharmacyDayFlow, patientFlow: pharmacyPatientFlow, visitFlow: pharmacyVisitFlow,
  updatedVisit: pharmacyVisitUpdated, effort: pharmacyVisitEffort,
  marks: visit => visitTaskMarks(visit), control: visitTaskControl, create: newVisitTasks,
  searchItem: selectedVisitWork, statuses: VISIT_WORK_STATUSES, review: paymentReview,
  summary: dayWorkSummary, collection: collectionVisitForm, outstanding: outstandingVisitTasks};
