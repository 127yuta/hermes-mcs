"use strict";
// Payment and pickup are tasks on the same appointment. A separate trip is explicitly selected by kind.
const COLLECTION_KINDS = ["pharmacy.task.collection", "pharmacy.task.bereavement"];
const COLLECTION_METHODS = {"": "方法未定", cash: "現金", transfer: "振込", debit: "口座引落", cashless: "キャッシュレス決済", other: "その他"};
const COLLECTION_STATUS = {none: "集金なし", pending: "未集金", waiting: "入金待ち", collected: "回収済み", waived: "回収不要"};
const PICKUP_STATUS = {none: "なし", pending: "未回収", done: "回収済み"};
const CLAIM_STATUS = {none: "対象にしない", pending: "未請求", submitted: "請求済み"};
const PICKUPS = [["prescription", "処方せん回収"], ["paperwork", "書類回収"]];

function taskLabels(tasks, detail = false) {
  if (!tasks) return [];
  const labels = [], billing = tasks.billing;
  if (billing?.no_claim) labels.push(["請求・回収保留　" + careHoldReason(billing), "warn"]);
  if (tasks.collection && tasks.collection !== "none") {
    const pending = ["pending", "waiting"].includes(tasks.collection);
    const label = billing?.collection_hold && pending ? "集金保留" : COLLECTION_STATUS[tasks.collection];
    const amount = detail && tasks.amount_yen ? tasks.amount_yen.toLocaleString("ja-JP") + "円" : "";
    const on = detail && tasks.service_on ? tasks.service_on + "分" : "";
    labels.push([[label, COLLECTION_METHODS[tasks.method], amount, on].filter(Boolean).join(" ・ "), pending ? "warn" : "done"]);
  }
  for (const [key, name] of PICKUPS) {
    if (tasks[key] === "pending") labels.push([name, "info"]);
    if (tasks[key] === "done") labels.push([name + "済み", "done"]);
  }
  if (tasks.claim === "pending" && !billing?.no_claim) labels.push(["未請求", "warn"]);
  if (tasks.claim === "submitted") labels.push(["請求済み", "done"]);
  return labels;
}

function taskText(tasks) {
  return taskLabels(tasks, true).map(([text]) => text).join("　") || "用件なし";
}

function visitTaskMarks(visit) {
  const entries = visit.status === "cancelled" ? [] : taskLabels(visit.visit_tasks);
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

function newVisitTasks(form) {
  const select = key => form.querySelector('[name="' + key + '"]');
  const collection = field(["collect_money", "集金", "checkbox"], false, "new-visit");
  const pickup = PICKUPS.map(([key, name]) => field([key, name, "checkbox"], false, "new-visit"));
  const claim = field(["record_claim", "保険請求を確認", "checkbox"], false, "new-visit");
  const payment = collectionFields({}, () => select("visit_date").value);
  const hint = el("p", "", "hc-quiet");
  const section = el("fieldset", null, "visit-task-create", el("legend", "訪問時の用件"),
    el("div", null, "work-checks", collection, pickup, claim), payment.box, hint);
  form.append(section);
  const collect = collection.querySelector("input"), kind = select("kind");
  let optionalCollection = collect.checked;
  const sync = () => {
    const separate = COLLECTION_KINDS.includes(kind.value);
    section.disabled = section.hidden = select("status").value === "cancelled";
    collect.disabled = separate;
    collect.checked = separate || optionalCollection;
    for (const entry of pickup) entry.hidden = separate;
    claim.hidden = kind.value.includes(".task.");
    payment.show(collect.checked, separate);
    hint.textContent = kind.value === "pharmacy.task.bereavement" ?
      "ご逝去後の集金です。訪問先は個別に確認して申し送りに記入してください。以前の住所はルートに使いません。" :
      "印を付けた用件は予定に表示します。訪問の実施と入金は別に記録します。";
  };
  collect.onchange = () => {optionalCollection = collect.checked; sync();};
  kind.addEventListener("change", sync);
  select("visit_date").addEventListener("input", sync);
  select("status").addEventListener("change", sync);
  sync();
  return () => {
    if (section.hidden) return null;
    const values = {collection: collect.checked ? "pending" : "none", ...payment.values(),
      claim: !claim.hidden && select("record_claim").checked ? "pending" : "none"};
    for (const [key] of PICKUPS) values[key] = !COLLECTION_KINDS.includes(kind.value) && select(key).checked ? "pending" : "none";
    if (!taskLabels(values).length) return null;
    return {request: {module: "pharmacy", values}, text: taskText(values)};
  };
}

async function paymentReview(patient, visit, tasks) {
  if (visit.status === "cancelled" || !(COLLECTION_KINDS.includes(visit.kind) ||
      ["pending", "waiting"].includes(tasks?.collection) || tasks?.claim === "pending")) return null;
  const date = tasks?.service_on || visit.visit_date;
  const data = await api("hc/pharmacy/coverage-on", {patient, date}).catch(() => null);
  if (!data?.billing) return el("p", "請求・回収の保留状況を取得できませんでした。集金前に保険情報を確認してください。", "visit-caution");
  return data.billing.no_claim ? el("p", careHoldReason(data.billing) + "のため、" + date +
    "分の請求と回収は保留です。訪問を登録しても保留は続きます。", "visit-caution") : null;
}

function taskHistory(items) {
  if (!items.length) return null;
  return el("details", null, "work-history", el("summary", "用件の更新履歴　" + items.length + "件"),
    el("ol", null, "visit-review-list", items.map(row => el("li", null, "",
      el("small", postTime(row.at) + "　" + row.actor_name, "hc-quiet"), el("div", taskText(row))))));
}

function visitTaskEditor(visit, read, reload) {
  const data = read.visit_tasks, hold = data.billing.no_claim, separate = COLLECTION_KINDS.includes(visit.kind);
  const form = el("form", null, "visit-task-form");
  const actions = recordActions("用件・集金の更新", reload), problems = formProblems(form);
  const choices = {...COLLECTION_STATUS};
  if (separate) delete choices.none;
  const spec = [["collection", "集金状況", "select", choices]];
  if (!separate) spec.push(...PICKUPS.map(([key, name]) => [key, name, "select", PICKUP_STATUS]));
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
    const target = {...data, ...values};
    return actions.submit({op: "pharmacy/visit-tasks.save", clearDraft: reset,
      body: {id: visit.visit_id, expected_version: read.version, expected_review: data.billing.revision, values},
      review: {title: "用件と集金状況を更新しますか", fields: [["患者", visitIdentity(visit)],
        ["訪問", visitWhen(visit) + "　" + kindLabel(visit.kind)], ["変更前", taskText(data)], ["変更後", taskText(target)]],
        description: "訪問の実施状況は変わりません。", accept: "更新する"},
      verify: result => result.record?.visit_id === visit.visit_id && result.record.version > read.version &&
        Object.keys(values).every(key => result.record.visit_tasks?.[key] === values[key]),
      saved: "用件・集金状況を更新しました。", staleNotice: "予定または保険の確認状況が変わりました。読み直してください。"});
  };
  return form;
}

function visitTaskControl(visit, reload) {
  if (!visit.visit_tasks) return null;
  const box = el("details", null, "visit-task-control", el("summary", "用件・集金"));
  box.dataset.workVisit = String(visit.visit_id);
  const content = el("div");
  box.append(content);
  let loaded = false;
  box.ontoggle = async () => {
    if (!box.open || loaded) return;
    const actor = hc.actor, view = hc.view, current = () => box.isConnected && actor === hc.actor && view === hc.view && !closingSession;
    loaded = true;
    content.replaceChildren(el("p", "用件を読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const result = await api("hc/pharmacy/visit-tasks", {visit: visit.visit_id});
      if (!current()) return;
      if (result.visit_id !== visit.visit_id || result.patient_id !== visit.patient_id || result.version !== visit.version) {
        content.replaceChildren(readProblem("予定が更新されました。読み直してから変更してください。", null, reload)); return;
      }
      content.replaceChildren();
      if (visit.status !== "cancelled" && !hc.readOnly) content.append(visitTaskEditor(visit, result, reload));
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
  const rows = shown.filter(visit => visit.status !== "cancelled" && taskLabels(visit.visit_tasks).length);
  if (!rows.length) return null;
  const filters = [
    ["未集金", t => t.collection === "pending" && !t.billing.collection_hold],
    ["入金待ち", t => t.collection === "waiting" && !t.billing.collection_hold],
    ["回収済み", t => t.collection === "collected"],
    ["保留", t => t.billing.no_claim], ["処方せん未回収", t => t.prescription === "pending"],
    ["書類未回収", t => t.paperwork === "pending"], ["未請求", t => t.claim === "pending" && !t.billing.no_claim]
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

function outstandingVisitTasks(date) {
  const group = field(["task", "確認する用件", "select", {all: "すべて", collection: "未集金・入金待ち",
    prescription: "処方せん未回収", paperwork: "書類未回収", claim: "未請求"}], "all", "outstanding");
  const payment = field(["method", "集金方法", "select", {...COLLECTION_METHODS, "": "すべての方法"}], "", "outstanding");
  const task = group.querySelector("select"), method = payment.querySelector("select");
  const status = el("p", "", "hc-quiet");
  const results = el("div"), reload = el("button", "読み直す", "text-button", {type: "button"});
  const box = el("details", null, "outstanding-visits", el("summary", "この日までの未集金・未回収・未請求", "button"),
    status, el("div", null, "work-fields", group, payment), results, reload);
  let staff = "all", turn = 0;
  const item = visit => {
    const link = el("button", visitIdentity(visit), "text-button", {type: "button"});
    link.onclick = () => setScreen("patients", {patient: visit.patient_id, tab: "visits",
      section: {visit: visit.visit_id, date: visit.visit_date, work: true}});
    return el("li", null, "outstanding-visit",
      el("small", visitWhen(visit) + "　" + kindLabel(visit.kind) + "　" + (visit.staff_name || "担当未定")),
      link, visitTaskMarks(visit));
  };
  const load = async () => {
    const generation = ++turn, actor = hc.actor, view = hc.view, scope = hc.scope;
    const current = () => generation === turn && box.isConnected && box.open && !closingSession &&
      scope === hc.scope && view === hc.view && actor === hc.actor;
    results.replaceChildren();
    if (!current()) return;
    const params = scopeParams({through: date, staff, task: task.value, method: task.value === "collection" ? method.value : ""});
    const page = async offset => {
      const data = await api("hc/pharmacy/outstanding-visits", {...params, offset});
      if (!Array.isArray(data?.items) || !data.items.every(row => scopeAllowsPatient(row.patient_id))) throw new Error();
      return data;
    };
    results.append(el("p", "未完了の用件を確認しています…", "hc-quiet", {role: "status"}));
    try {
      const data = await page(0);
      if (!current()) return;
      const list = el("ol", null, "care-records");
      if (data.items.length) results.replaceChildren(list, historyPages(list, data, item, page, "さらに表示", current, load));
      else results.replaceChildren(el("p", "該当する用件はありません。", "hc-quiet", {role: "status"}));
    } catch (error) {
      if (current()) results.replaceChildren(readProblem("未完了の用件を取得できませんでした。", error, load));
    }
  };
  payment.hidden = true;
  task.onchange = () => {payment.hidden = task.value !== "collection"; load();};
  box.ontoggle = method.onchange = reload.onclick = load;
  return {box, pick(key, name) {
    staff = key;
    status.textContent = date + "まで ・ " + name + " ・ " + scopeLabel() + "。保留分を含め、古い順に表示します。";
    load();
  }};
}

const pharmacyVisitWork = {marks: visitTaskMarks, control: visitTaskControl, create: newVisitTasks, review: paymentReview,
  summary: dayWorkSummary, collection: collectionVisitForm, outstanding: outstandingVisitTasks};
