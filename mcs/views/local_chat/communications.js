"use strict";
// 「伝達と確認」: what was handed to a facility or an office, and who there confirmed which version (#1185). The server
// compares the versions. A missing confirmation is never shown as not confirmed, and nothing says the message arrived.
const COMMUNICATION_TONE = {current: "done", previous: "warn", none: "muted", unknown: "muted"};
// These forms keep the version they were opened with, so after a conflict saving again is refused every time.
const COMMUNICATION_OUTDATED = "内容が変わったため、このままでは保存できません。表示を更新してください。";
// The way on stands above the form; ``recordForm`` puts the focus there.
function communicationOutdated(box, read, name) {
  preserveEditors(box, read, name, false, COMMUNICATION_OUTDATED);
  return box.querySelector(".draft-refresh");
}
const confirmingPerson = row => [row.confirmed_by, row.confirmed_role && `（${row.confirmed_role}）`].filter(Boolean).join("");

function limitCommunicationText(form, limits) {
  for (const [name, limit] of Object.entries(limits)) form.querySelector(`[name="${name}"]`).maxLength = limit;
}

function confirmationEditor(item, contacts, limit, reload) {
  const people = Object.fromEntries(contacts.map(person => [person.id, [person.name, person.role].filter(Boolean).join("　")]));
  const spec = [...(contacts.length ? [["recipient_contact_id", "登録済みの担当者", "organization", {"": "選ばない", ...people}]] : []),
    ["confirmed_by", "確認した人の氏名"], ["confirmed_role", "役職"], ["confirmed_on", "確認した日（必須）", "date"]];
  const form = recordForm("communication-confirmation", spec, null, reload, {idField: "confirmation_id", createLabel: "確認を記録",
    defaults: {confirmed_on: siteToday()},
    onConflict: () => communicationOutdated(form.closest(".hc-adder"), reload, "確認する内容"),
    request: (_row, values) => ({op: "communication.confirm", body: {target: item.target, id: item.id, expected: item.current, values}})});
  const input = name => form.querySelector(`[name="${name}"]`);
  limitCommunicationText(form, {confirmed_by: limit, confirmed_role: limit});
  Object.assign(input("confirmed_on"), {required: true, min: item.done_on, max: siteToday()});
  input("recipient_contact_id")?.addEventListener("change", event => {
    const person = contacts.find(row => String(row.id) === event.target.value);
    if (person) {input("confirmed_by").value = person.name; input("confirmed_role").value = person.role;}
  });
  const which = item.changed ? "渡した後に内容が変わっています。前の版への確認として残ります。" :
    item.changed == null ? "今の版を読み込めません。渡したときの版への確認として残ります。" : "";
  form.prepend(el("p", `相手から聞き取った確認を残します。氏名か役職を入力してください。${which}`, "hc-quiet"));
  return form;
}

// ``context`` = {route, params, current, guard, patient, name, empty, keepReversed}: where the rows are read and who may still write.
function communicationEntry(item, data, context, reload) {
  const title = [item.label, item.method_label, recordedDay(item.done_on)].filter(Boolean).join(" ・ ");
  const marks = item.reversed ? [chip("打ち消し済み", "muted")] : [chip(item.state_label, COMMUNICATION_TONE[item.state])];
  if (!item.reversed && item.state === "none" && item.changed) marks.push(chip("渡した後に変更", "warn"));
  if (["before_visit", "unknown"].includes(item.provided_date_state)) marks.push(chip("日付の確認が必要", "warn"));
  const node = el("article", null, "contact-entry", el("h4", null, "", el("span", item.label), ...marks));
  node.dataset.handed = `${item.target}-${item.id}`;
  // The server answers nothing else about a schedule that covers a patient outside the launch scope.
  if (item.partial) {
    node.append(kv([["渡した日", recordedDay(item.done_on)]]),
      el("p", "閲覧範囲外の患者を含みます。確認の内容の表示と記録には、事業所全体の起動が必要です。", "hc-quiet"));
    return node;
  }
  node.append(kv([["患者", !context.patient && item.patient_id && ledgerIdentity(item.patient, item.patient_id)],
    ["相手", context.patient && item.recipient], ["渡した日", recordedDay(item.done_on)],
    item.provision_target_date ? ["対象の訪問日", longDay(item.provision_target_date)] :
      item.provided_date_state === "unknown" ? ["対象の訪問日", "確認できません"] : null,
    ["方法", item.method_label],
    [item.target === "communication" ? "伝えたこと" : "メモ", item.note],
    ["記録", `${item.staff_name}　${postTime(item.created_at)}`]].filter(Boolean).filter(([, value]) => value)));
  if (item.note_withheld) node.append(el("p", "メモがあるかどうかは、事業所全体の起動で確かめられます。", "hc-quiet"));
  const review = [...(context.patient ? [patientRef(context.patient)] : item.patient_id ? [["患者", ledgerIdentity(item.patient, item.patient_id)]] : []),
    ["相手", item.recipient], ["内容", item.label], ["渡した日", recordedDay(item.done_on)]];
  const undo = (label, op, id, asked, fields, saved) => {
    const actions = recordActions(label, reload);
    actions.controls.append(el("button", label, "text-button", {type: "button", "aria-label": `${title}　${label}`,
      onclick: () => actions.submit({op, body: {id}, verify: ({record}) => record?.reverses === id,
        review: {title: asked, fields: [...review, ...fields], description: "元の記録は残ります。", accept: "記録を打ち消す"}, saved},
      {guard: context.guard()})}));
    return actions.box;
  };
  // Recorded oldest first; the newest confirmation is read first.
  for (const row of [...item.confirmations].reverse()) {
    const person = confirmingPerson(row);
    node.append(el("p", null, "", el("span", `${longDay(row.confirmed_on)}に確認　${person}　`),
      el("span", `記録 ${row.staff_name}`, "hc-quiet"), ...(row.reversed ? [chip("打ち消し済み", "muted")] : [])));
    if (item.writable && !row.reversed) node.append(undo("この確認を打ち消す", "communication.confirm-reverse", row.confirmation_id,
      "この確認の記録を打ち消しますか", [["確認した人", person], ["確認した日", longDay(row.confirmed_on)]], "確認の記録を打ち消しました。"));
  }
  if (!item.writable) return node;
  const contacts = data.contacts[`${item.recipient_type}/${item.recipient_id}`] || [];
  const add = adder("相手の確認を記録", () => confirmationEditor(item, contacts, data.limits.person, reload));
  add.button.setAttribute("aria-label", `${title}　相手の確認を記録`);
  node.append(add.button, add.area);
  if (item.target === "communication") node.append(undo("この伝達を打ち消す", "communication.reverse", item.id,
    "この伝達の記録を打ち消しますか", [["伝えたこと", item.note]], "伝達の記録を打ち消しました。"));
  return node;
}

// The choices are read when the form opens, so the version recorded is the one shown in it.
function communicationEditor(context, saved, reload) {
  const editor = el("div");
  async function load() {
    editor.replaceChildren(el("p", "登録の準備をしています…", "hc-quiet", {role: "status"}));
    const data = await api(context.route, context.params).catch(() => null);
    if (!context.current() || !editor.isConnected) return;
    const {choices, limits} = data || {};
    if (!Array.isArray(choices?.subjects) || !Array.isArray(choices.recipients)) {
      editor.replaceChildren(readProblem("登録に使う一覧を読み込めませんでした。", null, load)); return;
    }
    const missing = choices.unavailable.length ? `${choices.unavailable.join("・")}は読み込めませんでした。` : "";
    if (!choices.subjects.length || !choices.recipients.length) {
      editor.replaceChildren(el("p", missing || (choices.subjects.length ? "先に、患者の施設か関係機関を登録してください。" : "伝えられる内容の登録がありません。"), "hc-quiet"));
      return;
    }
    const subjects = Object.fromEntries(choices.subjects.map((row, index) =>
      [index, [!context.patient && row.patient, row.kind_label, row.label].filter(Boolean).join("　")]));
    const places = Object.fromEntries(choices.recipients.map((row, index) => [index, row.name]));
    const spec = [["subject", "伝えた内容（必須）", "select", {"": "内容を選択", ...subjects}],
      ["recipient", "伝えた相手（必須）", "select", {"": "相手を選択", ...places}],
      ["method", "方法（必須）", "select", {"": "方法を選択", ...choices.methods}],
      ["told_on", "伝えた日（必須）", "date"], ["summary", "伝えたこと（必須）", "textarea"]];
    const form = recordForm("communication", spec, null, saved, {idField: "communication_id", createLabel: "伝達を記録",
      defaults: {told_on: siteToday(), recipient: choices.recipients.length === 1 ? "0" : ""},
      onConflict: async () => {
        const way = communicationOutdated(editor, load, "伝える内容");
        await reload();
        return way;
      },
      request: (_row, {subject, recipient, ...values}) => {
        const told = choices.subjects[subject], place = choices.recipients[recipient];
        return {op: "communication.record", body: {expected: {version: told.version, digest: told.digest},
          values: {...values, patient_id: told.patient_id, subject_kind: told.kind, subject_id: told.subject_id,
            recipient_type: place.type, recipient_id: place.id}}};
      }});
    for (const [name] of spec) form.querySelector(`[name="${name}"]`).required = true;
    limitCommunicationText(form, {summary: limits.summary});
    form.querySelector('[name="told_on"]').max = siteToday();
    form.prepend(el("p", `今の版を伝えた記録を残します。電話の結果や折り返しは「連絡の記録」に残してください。${missing}`, "hc-quiet"));
    editor.replaceChildren(form);
  }
  load();
  return editor;
}

// Draw the rows and say whether a new one may be recorded: only a module that declares its subjects has any to offer.
function communicationFill(context) {
  const reads = sectionRuntime({turn: 0}, "turn");
  let acted = null;
  // Redrawing removes the control that was pressed: the focus continues at the same record, or at the closed history
  // or the retry that took its place. A reader who has moved on is left alone.
  const redraw = (box, ...nodes) => {
    const held = acted && (document.activeElement === document.body || box.contains(document.activeElement));
    box.replaceChildren(...nodes);
    if (held) {
      const entry = box.querySelector(`[data-handed="${acted}"]`), title = entry?.querySelector("h4");
      if (title) title.tabIndex = -1;
      const target = entry?.closest(".clinical-history")?.querySelector("summary") || title || box.querySelector("button");
      target?.focus({preventScroll: true}); (target?.closest(".read-problem") || target)?.scrollIntoView({block: "nearest"});
    }
    acted = null;
  };
  return async (box, reload, initial, add) => {
    if (initial) {
      if (add) add.button.hidden = true;
      box.replaceChildren(el("p", `${context.name}を読み込んでいます…`, "hc-quiet", {role: "status"}));
    }
    const read = reads.begin(context.current);
    let data = null, failure = null;
    try {data = await api(context.route, context.params);} catch (error) {failure = error;}
    if (!read.current()) return;
    if (preserveEditors(box, reload, context.name)) {acted = null; return;}
    if (!Array.isArray(data?.items) || !data.contacts || !data.limits) {
      redraw(box, readProblem(`${context.name}を読み込めませんでした。`, failure, reload)); return;
    }
    if (add) add.button.hidden = !data.choices?.offered;
    const entry = item => communicationEntry(item, data, context, () => {
      acted = `${item.target}-${item.id}`;
      const reading = reload();
      if (!reading) acted = null;  // held for an open form: a later redraw does not belong to this record
      return reading;
    });
    const rows = data.items.filter(item => !item.reversed), undone = context.keepReversed ? data.items.filter(item => item.reversed) : [];
    const nodes = rows.length ? rows.map(entry) : [el("p", context.empty, "hc-quiet")];
    if (undone.length) nodes.push(el("details", null, "clinical-history", el("summary", `打ち消した記録（${undone.length}件）`), undone.map(entry)));
    if (data.omitted) nodes.push(el("p", `古い記録がほかに${data.omitted}件あります。`, "hc-quiet"));
    redraw(box, ...nodes);
  };
}

function patientCommunications(patient, current) {
  const context = {route: "hc/communications", params: {patient: patient.patient_id}, current, patient, name: "伝達と確認",
    guard: () => patientWriteGuard(patient.patient_id), empty: "渡した記録は見つかりません。", keepReversed: true};
  let refresh = null;
  const fill = communicationFill(context);
  return registerSection("伝達と確認", (box, reload, initial, add) => {refresh = reload; return fill(box, reload, initial, add);},
    {label: "＋ 伝達を記録", form: saved => communicationEditor(context, saved, () => refresh?.())});
}

// The panel of one facility, and below the schedules handed over the confirmations of that month.
function recipientCommunications(target, {month = null, heading = null} = {}) {
  const body = el("div"), box = el("section", null, month ? "recipient-communications handover-history" : "recipient-communications", heading && el("h3", heading));
  const context = {route: "hc/recipient-communications", current: () => body.isConnected, guard: careScopeGuard, patient: null,
    params: {recipient_type: target.recipient_type, recipient_id: target.recipient_id, ...(month ? {month} : {})},
    name: heading || "伝達と確認", empty: "渡した記録は見つかりません。", keepReversed: !month};
  const fill = communicationFill(context);
  const reload = () => {if (!preserveEditors(body, reload, context.name)) return fill(body, reload, false, add);};
  const add = month ? null : sectionAdder("伝達を記録", saved => communicationEditor(context, saved, reload), reload);
  if (add) box.append(add.button, add.area);
  box.append(body);
  fill(body, reload, true, add);
  return box;
}
