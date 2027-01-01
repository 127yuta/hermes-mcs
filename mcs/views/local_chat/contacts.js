"use strict";
// 連絡の記録と文面（#655）。相手・用件・結果の符号と名前はサーバーが返す。記録と文面は事業所の中に残るだけで、どこへも送らない。
const CONTACT_KINDS = {patient: "本人", keyperson: "キーパーソン", facility: "施設", organization: "関係機関"};
const contactsEnabled = () => Boolean(hc.enabled && hc.meta?.contact_purposes);
const contactPerson = visit => ledgerIdentity(visit.patient_name, visit.patient_id);
const contactKey = recipient => `${recipient.kind}:${recipient.id}`;
const contactWhen = row => `${dayLabel(row.contacted_at.slice(0, 10))} ${row.contacted_at.slice(11)}`;
const contactDue = row => row.due_date && [dayLabel(row.due_date), row.due_time].filter(Boolean).join(" ");

async function readContacts(patientId, {visit, ...options} = {}) {
  const data = await api("hc/patient-contacts", {patient: patientId, ...(visit ? {visit} : {})}, options);
  if (!Array.isArray(data?.items) || !Array.isArray(data.recipients) || !data.choices) throw new Error("連絡の記録を確認できませんでした。");
  return data;
}
function contactChoices(recipients) {
  return Object.fromEntries(recipients.map(row => [contactKey(row),
    `${CONTACT_KINDS[row.kind]}　${row.name}${row.note ? `（${row.note}）` : ""}`]));
}
// A write goes on only while the same operator reads the same range, and the place it began in is still shown.
function contactGuard(patientId, current) {
  const inScope = careScopeGuard();
  return () => inScope() && current() && scopeAllowsPatient(patientId);
}

// The text for one recipient: filled in here, made by the server, read and copied by staff. Nothing sends it.
function contactText(patientId, recipient, code, defaults = {}) {
  const purpose = hc.meta.contact_purposes[code];
  if (!purpose?.groups.includes(recipient?.group)) return null;
  const spec = purpose.fields.map(item => [item.name, item.label + (item.required ? "（必須）" : ""),
    item.limit > 100 ? "textarea" : item.kind]);
  const fields = el("div", null, "work-fields", spec.map(item => field(item, defaults[item[0]], "contact-text")));
  for (const item of purpose.fields) if (item.limit) fields.querySelector(`[name="${item.name}"]`).maxLength = item.limit;
  const make = el("button", "文面を作る", "button", {type: "button"});
  const message = el("p", "", "hc-quiet", {role: "status"}), output = el("div", null, "contact-output copy-output");
  const box = el("details", null, "hc-details", el("summary", "伝える文面"), fields, make, message, output);
  // An edited field no longer matches the text made from it.
  fields.addEventListener("input", () => {output.replaceChildren(); message.textContent = "";});
  make.onclick = async () => {
    if (!hc.actor) {message.textContent = HC_ERRORS.actor_required; focusOperator(); return;}
    const values = formValues(fields, spec), missing = purpose.fields.find(item => item.required && !values[item.name].trim());
    if (missing) {
      message.textContent = `${missing.label}を入力してください。`;
      fields.querySelector(`[name="${missing.name}"]`).focus();
      return;
    }
    const allowed = contactGuard(patientId, () => box.isConnected);
    make.disabled = true; fields.inert = true;
    message.textContent = "文面を作っています…";
    try {
      const {text} = await hcPost("contact.text", {patient: patientId, values: {purpose: code, recipient_kind: recipient.kind,
        recipient_id: recipient.id, fields: values}}, {quiet: true, verify: data => typeof data?.text === "string"
          && data.purpose === code && data.recipient_kind === recipient.kind && data.recipient_id === recipient.id});
      if (!allowed()) return;
      const shown = el("textarea", null, "copy-selectable", {readOnly: true, rows: 10, value: text});
      const copy = el("button", "文面をコピー", "button", {type: "button"});
      copy.onclick = () => copyOrSelect(text, {area: output, message, label: `${recipient.name}に伝える文面`,
        done: "コピーしました。送信はしていません。", fallback: "文面を選択しました。コピーしてください。", current: allowed});
      output.replaceChildren(reviewField(`${recipient.name}に伝える文面`, shown), copy);
      message.textContent = "内容を確かめてから使ってください。";
    } catch (error) {
      if (box.isConnected) message.textContent = error.code === "outcome_unknown" ? "文面を作れませんでした。もう一度お試しください。" : error.message;
    } finally {make.disabled = false; fields.inert = false;}
  };
  return box;
}

// A text started from another record, such as a proposal: only the recipients it may go to are offered.
async function contactTextPanel(patientId, code, defaults, inquiryId, version, visitId) {
  const {recipients} = await readContacts(patientId);
  const offered = recipients.filter(row => hc.meta.contact_purposes[code]?.groups.includes(row.group));
  if (!offered.length) return el("p", "伝える相手の登録がありません。患者の「関係機関」に担当者を登録してください。", "hc-quiet");
  const choice = field(["recipient", "相手", "select", contactChoices(offered)], contactKey(offered[0]), "contact-text");
  const host = el("div"), select = choice.querySelector("select");
  const draw = () => {
    const recipient = offered.find(row => contactKey(row) === select.value);
    const box = contactText(patientId, recipient, code, defaults);
    bindEditorDraft(box.querySelector(".work-fields"), ["contactText", patientId, code, inquiryId, version, visitId,
      recipient.kind, recipient.id]);
    box.open = true;
    host.replaceChildren(box);
  };
  select.onchange = draw;
  const recipientField = el("div", null, "", choice);
  select.setAttribute("data-draft-change", "");
  bindEditorDraft(recipientField, ["contactRecipient", patientId, code, inquiryId, version, visitId]);
  draw();
  return el("div", null, "contact-text-panel", recipientField, host);
}

// One contact. ``thread`` continues a matter: its purpose stays, and the last recipient, assignee and deadline are kept.
function contactForm(patient, data, {thread = null, notice = null, reload, current}) {
  const id = patient.patient_id, last = thread?.rows.find(row => row.contact_id === thread.last_id) || null;
  const options = contactChoices(data.recipients), {choices} = data;
  // The contact about a visit's date is recorded on that visit, so it starts no matter here.
  const purposes = hc.meta.contact_purposes, codes = Object.keys(purposes).filter(code => code !== choices.visit_purpose);
  const spec = [...(last ? [] : [["purpose", "用件（必須）", "select",
    {"": "選択してください", ...Object.fromEntries(codes.map(code => [code, purposes[code].label]))}]]),
  ["recipient", "相手（必須）", "select", {"": "選択してください", ...options}],
  ["direction", "向き", "select", choices.directions], ["channel", "手段", "select", choices.channels],
  ["result", "結果（必須）", "select", {"": "選択してください", ...choices.results}],
  ["contacted_at", "連絡した日時（必須）", "datetime-local"],
  ["decision", "決まったこと", "select", {"": "なし", ...choices.decisions}],
  ["next_staff_id", "次の担当", "staff"], ["due_date", "期限の日", "date"], ["due_time", "期限の時刻", "time"],
  ["memo", "メモ（200文字まで）", "textarea"]];
  // Only an occupation's own notice says what the contact is about; for one of the core, staff choose.
  const start = last ? {recipient: `${last.recipient_kind}:${last.recipient_id}`, channel: last.channel,
    next_staff_id: last.next_staff_id, due_date: last.due_date, due_time: last.due_time} :
    {purpose: codes.find(code => notice && !code.startsWith("core.") && code.startsWith(notice.rule.split(".")[0] + ".")) || "", channel: "phone"};
  // A recipient taken off the register since the last contact has to be chosen again.
  if (!options[start.recipient]) start.recipient = "";
  const label = last ? "続きを記録" : "連絡を記録", actions = recordActions(label, reload);
  const form = el("form", null, "contact-form"), phone = el("div"), text = el("div");
  const grid = el("div", null, "work-fields", spec.map(item => field(item,
    {direction: "out", contacted_at: siteDateTime(), decision: "", ...start}[item[0]], "contact")));
  const input = name => grid.querySelector(`[name="${name}"]`);
  const recipient = () => data.recipients.find(row => contactKey(row) === input("recipient").value);
  const purpose = () => last ? last.purpose : input("purpose").value;
  input("memo").maxLength = 200;
  actions.controls.append(...(last ? [el("p", `用件　${last.purpose_label}`)] :
    [el("p", "訪問の日時を伝えた連絡は、その訪問の「連絡を記録」から記録します。", "hc-quiet")]), grid, phone, text,
    el("button", label, "button button-primary", {type: "submit"}));
  form.append(actions.box);
  const contactIdentity = [id, patient.version, last ? "continue" : "new",
    thread?.thread_id, last?.contact_id, notice?.notice_id, notice?.visit_id];
  input("contacted_at").setAttribute("data-draft-clock", "");
  // Each recipient and purpose owns a different draft. Keep a single editor per key until the
  // containing form is closed, so discarding the form can also clear its off-screen text.
  const messages = new Map();
  const messageOwner = () => {
    const allowed = careScopeGuard(), {patient, mode, csrf} = hc, level = hc.meta?.write_level;
    return () => allowed() && patient === hc.patient && mode === hc.mode && csrf === hc.csrf && level === hc.meta?.write_level;
  };
  let owner = messageOwner();
  form.detachedDrafts = () => [...messages.values()].filter(box => box !== text.firstElementChild)
    .map(box => box.querySelector(".work-fields"));
  form.detachedFocus = input("recipient");
  const reset = guardForm(form, label);
  bindEditorDraft(form, ["patientContact", ...contactIdentity]);
  for (const key of ["recipient", "purpose", "direction", "result"]) input(key)?.setAttribute("data-draft-change", "");
  const showRecipient = () => {
    if (!owner()) {messages.clear(); owner = messageOwner();}
    const person = recipient(), key = person && JSON.stringify([purpose(), person.kind, person.id]);
    const box = person && (messages.get(key) || contactText(id, person, purpose()));
    if (box && !messages.has(key)) {
      messages.set(key, box);
      bindEditorDraft(box.querySelector(".work-fields"), ["contactMessage", ...contactIdentity,
        purpose(), person.kind, person.id]);
    }
    const shiftLines = [];
    if (person?.in_shift === false) {
      shiftLines.push(el("p", "登録された勤務の時間帯の外です。", "hc-quiet"));
      const alternative = data.recipients.find(row => row.kind === "facility" && row.role === person.role &&
        row.in_shift === true && contactKey(row) !== contactKey(person));
      if (alternative) shiftLines.push(el("p", `${alternative.name}は時間内です。宛先の変更は記録する人が選びます。`, "hc-quiet"));
    }
    phone.replaceChildren(...(person ? [withPhone(person.name, person.phone), ...(person.hours ? [el("p", person.hours, "hc-quiet")] : []),
      ...shiftLines] : []));
    text.replaceChildren(...(box ? [box] : []));
    reset.compare();
  };
  const follows = () => choices.open_results.includes(input("result").value);
  const showResult = () => {
    const missed = input("direction").value === "missed";
    if (missed) {input("channel").value = "phone"; input("result").value = "callback";}
    input("channel").disabled = input("result").disabled = missed;
    for (const name of ["next_staff_id", "due_date", "due_time"]) input(name).closest(".hc-field").hidden = !follows();
  };
  input("recipient").addEventListener("change", showRecipient);
  if (!last) input("purpose").addEventListener("change", showRecipient);
  for (const name of ["direction", "result"]) input(name).addEventListener("change", showResult);
  showResult(); showRecipient(); reset();
  form.onsubmit = event => {
    event.preventDefault();
    const {recipient: _key, ...values} = formValues(grid, spec), person = recipient();
    const missing = spec.find(([name, title]) => title.endsWith("（必須）") && !input(name).value);
    const problem = missing ? [missing[0], `${missing[1].replace("（必須）", "")}を入力してください。`] :
      follows() && values.due_time && !values.due_date ? ["due_date", "期限の日を入力してください。"] :
        values.contacted_at > siteDateTime() ? ["contacted_at", "連絡した日時に先の日時は使えません。"] : null;
    if (problem) {actions.message.textContent = problem[1]; input(problem[0]).focus(); return;}
    if (!follows()) Object.assign(values, {next_staff_id: null, due_date: "", due_time: ""});
    Object.assign(values, {recipient_kind: person.kind, recipient_id: person.id});
    if (!last && notice) Object.assign(values, {notice_key: notice.notice_id, ...(notice.visit_id ? {visit_id: notice.visit_id} : {})});
    return actions.submit({op: "contact.record", body: {patient: id, values, ...(last ? {after: last.contact_id} : {})},
      review: {title: "この内容で記録しますか", accept: "記録する", fields: [patientRef(patient),
        ["用件", last ? last.purpose_label : purposes[values.purpose].label], ["相手", options[contactKey(person)]],
        ["向き", choices.directions[values.direction]], ["手段", choices.channels[values.channel]],
        ["結果", choices.results[values.result]], ["連絡した日時", contactWhen(values)],
        ["決まったこと", choices.decisions[values.decision]], ["次の担当", values.next_staff_id && staffLabel(values.next_staff_id)],
        ["期限", contactDue(values)], ["メモ", values.memo.trim()]]},
      verify: ({record}) => record?.patient_id === id && record.recipient_id === person.id && record.result === values.result
        && record.contacted_at === values.contacted_at && (!last || record.thread_id === last.thread_id),
      clearDraft: reset, saved: "連絡を記録しました。"}, {guard: contactGuard(id, current)});
  };
  return form;
}

// Reads when it opens, so the numbers and the last record are the current ones. ``build(reload)`` reads and makes the form.
function contactReader(label, build, {current, saved}) {
  const add = adder(label, () => {
    const area = el("div");
    const load = async () => {
      area.replaceChildren(el("p", "連絡先を読み込んでいます…", "hc-quiet", {role: "status"}));
      try {
        const form = await build(async () => {
          const active = document.activeElement;
          const held = !active || active === document.body || add.area.contains(active);
          add.close();
          if (held) add.button.focus({preventScroll: true});
          await saved();
        });
        if (!area.isConnected || !current()) return;
        area.replaceChildren(form);
        // Reading again takes the pressed button away, and focus falls back to the page.
        if ([add.button, document.body].includes(document.activeElement)) form.querySelector("select")?.focus();
      } catch (error) {
        if (area.isConnected) area.replaceChildren(readProblem("連絡先を読み込めませんでした。", error, load));
      }
    };
    void load();
    return area;
  });
  return add;
}

function currentFollowup(thread, threadId, contactId) {
  return Number.isSafeInteger(contactId) && thread?.open && thread.thread_id === threadId && thread.last_id === contactId &&
    thread.rows.some(row => row.contact_id === contactId && row.thread_id === threadId && !row.reversed);
}
function changedFollowup() {
  return el("p", "折返しの記録が変わりました。作業を読み直してください。", "state-note", {role: "alert"});
}
function contactAdder(label, patient, {threadId = null, expectedLastId = null, notice = null, current, saved}) {
  return contactReader(label, async reload => {
    const data = await readContacts(patient.patient_id);
    // The matter already begun for this notice goes on, instead of a second one beside it.
    const thread = data.items.find(item => item.last_id && (threadId ? item.thread_id === threadId :
      notice && item.open && item.rows[0].notice_key === notice.notice_id)) || null;
    if (expectedLastId !== null && !currentFollowup(thread, threadId, expectedLastId)) return changedFollowup();
    return contactForm(patient, data, {thread, notice, current, reload});
  }, {current, saved});
}

// ---- 訪問前の連絡（#1205） ----

// How a date is moved is the schedule's: it lends its preview and its questions here when it loads.
const visitContactPlan = {};
const VISIT_CONTACT_LINES = 20;
const VISIT_CONTACT_OPEN = ["absent", "voicemail", "callback"];

function visitContactForm({visit = null, round = null}, data, {fixed, onSaved, reload, current}) {
  const people = round ? data.recipients.filter(row => row.kind === "facility") : data.recipients;
  if (!people.length) return el("p", "施設の窓口の登録がありません。施設の画面で登録してください。", "hc-quiet");
  const {choices} = data, planned = round ? round.visits.filter(row => row.status === "planned") : [visit];
  const patientId = planned[0].patient_id, earlier = visit ? visitContactRows(visit, data) : [];
  const last = earlier.find(row => !row.reversed);
  const shown = visit || roundContactVisit(round);
  const tail = visit ? last : visitContactRows(shown, data).find(row => !row.reversed);
  const expectedContacts = Object.fromEntries(planned.map(row => [row.visit_id,
    row.visit_id === shown.visit_id ? tail?.contact_id ?? 0 : row.contact?.last_id ?? 0]));
  const usual = people.find(row => last && row.kind === last.recipient_kind && row.id === last.recipient_id) ||
    people.find(row => visit?.round_id && row.kind === "facility") || people.find(row => row.urgent) || people[0];
  const spec = [["recipient", "相手（必須）", "select", contactChoices(people)], ["channel", "手段", "select", choices.channels],
    ["contacted_at", "連絡した日時（必須）", "datetime-local"]];
  const more = [["direction", "向き", "select", {out: choices.directions.out, in: choices.directions.in}],
    ["next_staff_id", "次の担当", "staff"], ["due_date", "期限の日", "date"], ["due_time", "期限の時刻", "time"],
    ["memo", "メモ（200文字まで）", "textarea"]];
  const moving = [["visit_date", "変更後の日付（必須）", "date"], ["start_time", "変更後の時刻", "time"]];
  const label = "訪問前の連絡を記録", actions = recordActions(label, reload), form = el("form", null, "contact-form visit-contact-form");
  const fields = (items, start) => el("div", null, "work-fields", items.map(item => field(item, start[item[0]], "visit-contact")));
  const grid = fields(spec, {recipient: contactKey(usual), channel: last?.channel || "phone", contacted_at: siteDateTime()});
  const others = fields(more, {direction: "out", next_staff_id: last?.next_staff_id, due_date: last?.due_date, due_time: last?.due_time});
  const input = name => form.querySelector(`[name="${name}"]`);
  const phone = el("div"), decide = el("div", null, "schedule-buttons", {role: "group", "aria-label": "日時の扱い", hidden: true});
  const move = el("div", null, "work-fields", {hidden: true});
  const showPhone = () => {
    const person = people.find(row => contactKey(row) === input("recipient").value);
    phone.replaceChildren(withPhone(person.name, person.phone), ...(person.hours ? [el("p", person.hours, "hc-quiet")] : []));
  };
  const send = (result, decision = "") => {
    const {recipient, ...values} = {...formValues(grid, spec), ...formValues(others, more), result, decision,
      ...(decision === "changed" ? formValues(move, moving) : {})};
    const person = people.find(row => contactKey(row) === recipient), open = choices.open_results.includes(result);
    const problem = !values.contacted_at ? ["contacted_at", "連絡した日時を入力してください。"] :
      values.contacted_at > siteDateTime() ? ["contacted_at", "連絡した日時に先の日時は使えません。"] :
        open && values.due_time && !values.due_date ? ["due_date", "期限の日を入力してください。"] :
          decision === "changed" && !values.visit_date ? ["visit_date", "変更後の日付を入力してください。"] :
            decision === "changed" && values.visit_date === visit.visit_date && values.start_time === (visit.start_time || "") ?
              ["visit_date", "日付か時刻を変更してください。"] : null;
    if (problem) {
      actions.message.textContent = problem[1];
      const target = input(problem[0]);
      if (target.closest("details")) target.closest("details").open = true;
      return target.focus();
    }
    if (!open) Object.assign(values, {next_staff_id: null, due_date: "", due_time: ""});
    Object.assign(values, {recipient_kind: person.kind, recipient_id: person.id});
    const request = {op: "visit-contact.record", review: null, saved: "訪問前の連絡を記録しました。", clearDraft: reset,
      body: {expected_contacts: expectedContacts, values, ...(round ?
        {round: round.round_id, expected_version: round.version, expected_digest: round.visits_digest} :
        {visit: visit.visit_id, expected_version: visit.version})},
      isStale: error => error.code === "visit_not_planned",
      verify: ({record}) => record?.visits?.length === planned.length && record.visits.every(row => row.contact?.recorded &&
        planned.some(item => item.visit_id === row.visit_id)),
      ...(onSaved ? {onResult: ({record}) => {reset(); return onSaved(record.visits[0]);}} : {})};
    const about = visit && [["患者", contactPerson(visit)], ["訪問", visitWhen(visit)]];
    const asked = decision === "declined" ? {...request, review: {title: "この訪問を見送りますか", fields: about,
      description: "訪問の予定は中止になります。", accept: "見送りを記録"}} : decision === "changed" ? async () => {
      const next = {visit_date: values.visit_date, start_time: values.start_time || null, staff_id: visit.staff_id};
      const plan = await visitContactPlan.preview(visit, patientId, next);
      return {...request, body: {...request.body, ...visitContactPlan.tokens(plan, true), expected_leaves_round: plan.leaves_round},
        review: {title: "この日時に変更しますか", fields: [about[0], ["変更前", visitWhen(visit)], ["変更後", visitWhen(next)]],
          controls: visitContactPlan.checks(plan, false), accept: "変更と連絡を記録"}};
    } : request;
    return actions.submit(asked, {guard: contactGuard(patientId, current)});
  };
  const press = (text, onclick, kind = "button") => el("button", text, kind, {type: "button", onclick});
  const reached = press("連絡がついた", () => {
    decide.hidden = false;
    reached.setAttribute("aria-expanded", "true");
    decide.querySelector("button").focus();
  }, "button button-primary");
  reached.setAttribute("aria-expanded", "false");
  const results = el("div", null, "schedule-buttons", {role: "group", "aria-label": "連絡の結果"}, reached,
    VISIT_CONTACT_OPEN.map(code => press(choices.results[code], () => send(code))));
  decide.append(press("この日時で確定", () => send("reached", "confirmed"), "button button-primary"));
  // A round moves or is dropped as a whole on its own card; one resident's date is settled on that visit.
  if (visit && !fixed) {
    move.append(...moving.map(item => field(item, visit[item[0]], "visit-contact")),
      press("変更後の予定を確認", () => send("reached", "changed")));
    decide.append(press("日時を変更", () => {move.hidden = false; input("visit_date").focus();}));
    if (canChange("core.visit", "planned", "cancelled")) decide.append(press("見送る", () => send("reached", "declined")));
  }
  decide.append(press("未定のまま", () => send("reached", "undecided")));
  actions.controls.append(el("p", round ? `予定中の${planned.length}人全員に、同じ連絡を記録します。日時の変更は訪問ごとに記録してください。` :
    `${visitWhen(visit)}の訪問`), ...(round ? [roundLastContact(round, data)] : []), grid, phone, el("details", null, "hc-expand", el("summary", "向き・次の担当・期限・メモ"), others),
    results, decide, move, ...(earlier.length ? [contactHistory(earlier)] : []));
  form.append(actions.box);
  others.querySelector('[name="memo"]').maxLength = 200;
  input("contacted_at").setAttribute("data-draft-clock", "");
  const reset = guardForm(form, label);
  bindEditorDraft(form, ["visitContact", patientId, visit ? "visit" : "round", visit?.visit_id, visit?.version,
    round?.round_id, round?.version, round?.visits_digest, last?.contact_id, Boolean(fixed),
    planned.map(row => round ? [row.patient_id, row.visit_id, row.version, expectedContacts[row.visit_id]] :
      [row.patient_id, row.visit_id, row.version])]);
  input("recipient").setAttribute("data-draft-change", "");
  input("recipient").addEventListener("change", showPhone);
  showPhone(); reset();
  form.onsubmit = event => event.preventDefault();
  return form;
}

// This visit's records, the newest first.
const visitContactRows = (visit, data) => data.items.flatMap(item => item.rows)
  .filter(row => row.about && row.visit_id === visit.visit_id).sort((a, b) => b.contact_id - a.contact_id);

// The planned visit whose records stand for the round's: one already contacted, as a late resident has none yet.
function roundContactVisit(round) {
  const planned = round.visits.filter(row => row.status === "planned");
  return planned.find(row => row.contact?.recorded) || planned[0];
}
// The last call to the facility, read as the form opens: one whose answer was lost is seen before it is recorded again.
function roundLastContact(round, data) {
  const rows = visitContactRows(roundContactVisit(round), data).filter(row => !row.reversed && row.recipient_kind === "facility");
  const last = rows.find(row => row.about.call_size > 1) || rows[0];
  return el("p", last ? `前回の施設への連絡（${last.about.call_size}人分）　${last.result_label}　${contactWhen(last)}　${last.recipient_name}` :
    "施設への連絡の記録はありません。", "hc-quiet");
}

// One planned visit, or every planned visit of a round. ``fixed`` keeps the date, for a visit already under way.
// Null when there is nothing to record or to show. A round's records are read on each resident's own visit.
function visitContactAdder({visit = null, round = null}, {label = "連絡を記録", fixed = false, onSaved = null, current, saved = () => {}}) {
  const target = visit || roundContactVisit(round);
  if (!contactsEnabled() || !target || target.kind?.includes(".task.")) return null;
  const writable = target.status === "planned" && canWriteNonclinical();
  if (!writable && (round || !target.contact?.recorded)) return null;
  const add = contactReader(writable ? label : "連絡の記録を見る", async reload => {
    const [data, read] = await Promise.all([readContacts(target.patient_id, {visit: target.visit_id}),
      visit && api("hc/visits", {patient: visit.patient_id, visit: visit.visit_id})]);
    const row = visit && read?.items?.find(item => item.visit_id === visit.visit_id);
    if (visit && !row || fixed && row.version !== visit.version) throw new Error(HC_ERRORS.version_conflict);
    if (visit?.thread_id && visit.contact_id) {
      const thread = data.items.find(item => item.thread_id === visit.thread_id);
      if (!currentFollowup(thread, visit.thread_id, visit.contact_id) ||
          visitContactRows(row, data).find(item => !item.reversed)?.contact_id !== visit.contact_id) return changedFollowup();
    }
    if (round || writable && row.status === "planned") {
      return visitContactForm({visit: row && {...row, patient_name: visit.patient_name}, round}, data, {fixed, onSaved, reload, current});
    }
    const rows = visitContactRows(row, data);
    return el("div", null, "", writable ? el("p", HC_ERRORS.visit_not_planned, "state-note") : null,
      rows.length ? contactHistory(rows, true) : el("p", "連絡の記録はありません。", "hc-quiet"));
  }, {current, saved});
  add.button.setAttribute("aria-label", `${add.button.textContent}　${round ? "巡回の全員" : contactPerson(visit)}`);
  return add;
}

// A confirmed discard releases the editor guard before the read. Close only those forms, never a new edit.
function closeDiscardedContacts(box) {
  for (const area of box.querySelectorAll(".hc-adder")) {
    if (area.querySelector('[data-unsaved="true"]') && !hasEditors(area)) area.close();
  }
}

// A retry in a different list can replace the refresh control while a notice is being recorded.
function syncContactRefresh(box) {
  const read = box.querySelector(".draft-refresh")?.querySelector("button");
  if (read) read.disabled = Boolean(box.saving);
}

// 「今日」 shows one visit's contact in several lists: saved in one of them, it is read again in all of them.
// A list with an unsaved form keeps it and says that it is not the latest. What it lists is then unknown to the notices,
// and reading it again reads them all, so that a visit it no longer names is not missing from both.
function rereadVisitContacts() {
  const lists = hc.page?.querySelectorAll(".contact-followups, .hc-notices, .today-visit-line") || [];
  return Promise.all([...lists].map(box => {
    if (!preserveEditors(box, rereadVisitContacts, box.readName)) return box.reread();
    syncContactRefresh(box);
    box.listed = null;
  }));
}

// 「今日」: today's and tomorrow's visits whose contact is not settled, one line for a round. Hidden while there is none.
// ``listed`` holds the visits it shows once ``loaded`` settles, for the notices to leave out; null while unknown.
// ``back`` is the visit whose patient was opened from here: its line is drawn even when it is further down the list.
function visitContactPanel(screenSignal, read, back = null) {
  const box = el("section", null, "card contact-followups", {hidden: true}), reads = panelReads(screenSignal);
  let place = () => null;
  const entry = rows => {
    const [visit] = rows, round = rows.length > 1, when = `${dayLabel(visit.visit_date)} ${visit.start_time || "時刻未定"}`;
    const name = round ? `${visit.facility_name}　巡回 ${rows.length}人` : contactPerson(visit);
    const states = new Map(rows.map(row => visitContactState({...row, status: "planned"})).filter(Boolean).map(state => [state[0], state]));
    const open = el("button", name, "text-button notice-patient", {type: "button", onclick: () => round ?
      setScreen("visits", {date: visit.visit_date, checkReturn: todayReturn({visitContact: visit.visit_id}), roundTarget: {date: visit.visit_date,
        roundId: visit.round_id, visits: rows.map(row => row.visit_id), label: `${visit.facility_name}の巡回`, current: careScopeGuard()}}) : scopeAllowsPatient(visit.patient_id) && openPatient(visit.patient_id,
        {back: {screen: "today", visitContact: visit.visit_id}, tab: "visits", section: {visit: visit.visit_id, date: visit.visit_date}})});
    const line = el("li", null, "notice-row", el("div", null, "notice-info",
      el("div", null, "notice-title", [...states.values()].map(state => chip(...state)), open),
      el("p", `${when}　${kindLabel(visit.kind)}　担当 ${visit.staff_name || "未定"}`),
      visit.contact.contacted_at && !round ? el("p", `前回　${visit.contact.result_label}　${contactWhen(visit.contact)}　${visit.contact.recipient_name}`, "hc-quiet") : null));
    const add = round ? null : visitContactAdder({visit: {...visit, status: "planned"}}, {current: () => line.isConnected,
      saved: rereadVisitContacts});
    if (add) line.append(el("div", null, "notice-actions", add.button), add.area);
    Object.assign(line, {threadId: visit.visit_id, resume: add?.button || open});
    return line;
  };
  // What was opened stays open when a record draws the list again. The rest is counted in visits, as the heading is.
  let shown = VISIT_CONTACT_LINES;
  const listOf = groups => {
    const list = el("ul", null, "hc-notice-list"), more = el("button", null, "text-button output-more", {type: "button"});
    const draw = () => {
      const lines = groups.slice(list.children.length, shown).map(entry), left = groups.slice(shown).flat().length;
      list.append(...lines);
      more.hidden = !left;
      more.textContent = `続きを表示（残り${left}件）`;
      return lines;
    };
    more.onclick = () => {shown += VISIT_CONTACT_LINES; draw()[0].querySelector("button").focus();};
    draw();
    return [list, more];
  };
  async function load(from = read) {
    const {signal, current} = reads.begin();
    try {
      const data = await from("hc/visit-contacts", {}, {signal});
      if (!current()) return;
      if (!Array.isArray(data?.items)) throw new Error("訪問前の連絡を確認できませんでした。");
      const groups = new Map();
      for (const row of scopedRows(data.items, "patient")) {
        const key = row.round_id ? `round:${row.round_id}` : row.visit_id;
        groups.set(key, [...groups.get(key) || [], row]);
      }
      const visits = [...groups.values()].flat(), line = [...groups.values()].findIndex(rows => rows.some(row => row.visit_id === back));
      while (shown <= line) shown += VISIT_CONTACT_LINES;
      const heading = el("h3", `今日・明日の連絡が未確定の訪問 ${visits.length}件`, "", {tabIndex: -1});
      place = () => groups.size ? heading : $("patient-name");
      redrawContacts(box, ".notice-row", [el("div", null, "card-head", heading), ...listOf([...groups.values()])], place);
      box.listed = new Set(visits.map(visit => visit.visit_id));
      box.hidden = !groups.size;
    } catch (error) {
      if (!current()) return;
      box.listed = null;
      place = () => box.querySelector("button");
      // The notices name these visits meanwhile, so they are read again with this list.
      redrawContacts(box, ".notice-row", [readProblem("訪問前の連絡を読み込めませんでした。", error, rereadVisitContacts)], place);
      box.hidden = false;
    }
  }
  // Never joins a read begun before the save.
  Object.assign(box, {readName: "訪問前の連絡", listed: null, reread: () => box.loaded = load(api), returnTo: contactReturn(box, () => place())});
  box.loaded = load();
  return box;
}

// 「連絡する」 on a ledger notice. Recording a contact leaves the notice as it is.
function noticeContact(line, info, actions, row, patient) {
  const ended = row.ended_contact;
  if (ended) info.append(el("p", `前の連絡は、返事の記録がないまま終わっています（${ended.result_label}　${contactWhen(ended)}　${ended.recipient_name}）`, "hc-quiet"));
  if (!contactsEnabled() || !canWriteNonclinical() || !row.patient_id) return;
  const current = () => line.isConnected;
  const add = row.rule === "core.visit_contact" ?
    visitContactAdder({visit: {visit_id: row.visit_id, patient_id: row.patient_id, patient_name: row.patient, status: "planned"}}, {label: "連絡を記録", current, saved: rereadVisitContacts}) :
    contactAdder("連絡する", {patient_id: row.patient_id, name: row.patient}, {notice: row, current,
      saved: () => hc.page?.querySelector(".contact-replies")?.reread()});
  add.button.classList.add("notice-action");
  add.button.setAttribute("aria-label", `${add.button.textContent}　${patient}`);
  actions.append(add.button);
  line.append(add.area);
}

// Drawing the matters again takes the pressed button away: focus goes to the same matter, or to ``fallback`` without it.
function redrawContacts(box, lines, nodes, fallback) {
  const active = document.activeElement, held = box.contains(active);
  const place = [...box.querySelectorAll(lines)].find(line => line.contains(active))?.threadId;
  box.replaceChildren(...nodes);
  if (!held) return;
  const resume = [...box.querySelectorAll(lines)].find(line => line.threadId === place)?.resume;
  if (resume) resume.focus();
  else fallback()?.focus({preventScroll: true});
}
// Back from the patient opened from a line: the same line takes focus, or ``fallback`` without it.
const contactReturn = (box, fallback) => thread => {
  const line = [...box.querySelectorAll(".notice-row")].find(row => row.threadId === thread);
  if (box.hidden) fallback()?.focus({preventScroll: true});
  else focusReadingStart(line ? line.querySelector(".notice-patient") : fallback(), line);
};
// The way back to one line of 「今日」, named as a chart opened from there names it.
function todayReturn(origin) {
  const current = careScopeGuard();
  return {current, label: "今日に戻る", open: () => setScreen("today", {noticeTarget: {...origin, screen: "today", current}})};
}
// Who follows up, as the closing names them: staff of one name carry their IDs, and nobody is said to be nobody.
const contactStaff = row => row.next_staff_id ? staffLabel(row.next_staff_id) : "担当未定";

// 「今日」: the matters without a recorded reply. The card is hidden while there is none.
function contactFollowups(screenSignal, read = api) {
  const box = el("section", null, "card contact-followups contact-replies", {hidden: true}), reads = panelReads(screenSignal);
  // Where focus goes when its matter is no longer listed.
  let place = () => null;
  const entry = row => {
    const patient = {patient_id: row.patient_id, name: row.patient}, name = ledgerIdentity(row.patient, row.patient_id);
    const open = el("button", name, "text-button notice-patient", {type: "button",
      onclick: () => scopeAllowsPatient(row.patient_id) && openPatient(row.patient_id, {back: {screen: "today", contact: row.thread_id}})});
    const line = el("li", null, "notice-row", el("div", null, "notice-info",
      el("div", null, "notice-title", row.overdue ? chip("期限超過", "warn") : null, open),
      el("p", `${row.purpose_label}　${row.recipient_name}${row.others ? `　ほか${row.others}人の訪問` : ""}`),
      el("p", `返事の記録がありません（${row.result_label}　${contactWhen(row)}）`),
      el("p", [row.next_staff_id ? `担当　${contactStaff(row)}` : contactStaff(row), row.due_date && `期限　${contactDue(row)}`].filter(Boolean).join("　"), "hc-quiet")));
    Object.assign(line, {threadId: row.thread_id, contactId: row.contact_id, patientId: row.patient_id, resume: open});
    if (row.others) {
      const day = el("button", "訪問予定を開く", "button", {type: "button", "aria-label": `訪問予定を開く　${name}　ほか${row.others}人の訪問`});
      // The call covered a round. Its visit says which one, and whether it has moved since.
      day.onclick = () => hcNav.openDayVisit(day, {patient: row.patient_id, visit: row.visit_id, date: row.visit_date, wholeRound: true,
        label: "連絡した巡回", checkReturn: todayReturn({contact: row.thread_id})});
      line.append(el("div", null, "notice-actions", day));
      line.resume = day;
    } else if (canWriteNonclinical()) {
      const current = () => line.isConnected && !line.retired;
      const add = row.visit_date ? visitContactAdder({visit: {...row, patient_name: row.patient, status: "planned"}}, {label: "続きを記録", current, saved: rereadVisitContacts}) :
        contactAdder("続きを記録", patient, {threadId: row.thread_id, expectedLastId: row.contact_id, current, saved: async () => {
          await box.reread();
          const keep = box.querySelector(".draft-refresh");
          if (keep && document.activeElement === add.button) focusReadingStart(keep.querySelector("button"), keep);
        }});
      add.button.setAttribute("aria-label", `続きを記録　${name}`);
      line.append(el("div", null, "notice-actions", add.button), add.area);
      line.resume = add.button;
      line.retire = () => {
        if (line.retired) return;
        line.retired = true;
        line.contactId = line.threadId = null;
        line.querySelector(".notice-info").replaceChildren(el("strong", name),
          el("p", "更新前の入力です。保存を止めています。", "state-note", {role: "status"}));
        add.button.hidden = true;
        add.area.hidden = false;
        for (const control of add.area.querySelector("form").querySelectorAll("button")) control.disabled = true;
      };
    }
    return line;
  };
  // Keep the editor mounted, with its original submit guard and draft key. Only exact
  // matches can continue to represent a live follow-up in the worklist.
  function reconcile(rows, head, more) {
    const list = box.querySelector(".hc-notice-list");
    const pending = new Map(rows.map(row => [row.contact_id, row]));
    let retired = false;
    for (const line of list.querySelectorAll(".notice-row")) {
      if (!hasEditors(line) || !scopeAllowsPatient(line.patientId)) {line.remove(); continue;}
      const row = pending.get(line.contactId);
      if (row && row.patient_id === line.patientId && row.thread_id === line.threadId && !row.others) {
        pending.delete(line.contactId);
        const old = line.querySelector(".notice-info");
        old.before(entry(row).querySelector(".notice-info"));
        old.remove();
      } else {
        line.retire();
        retired = true;
      }
    }
    list.prepend(...Array.from(pending.values(), entry));
    for (const child of [...box.children]) if (child !== list) child.remove();
    list.before(head);
    if (more) box.append(more);
    preserveEditors(box, box.reread, box.readName, false, retired ?
      "返事待ちを更新しました。更新前の入力は残しています。内容を確認してから破棄してください。" :
      "返事待ちを更新しました。入力中の内容は残しています。");
  }
  async function load(from = read, verify = false) {
    const {signal, current} = reads.begin(verify ? careScopeGuard() : undefined);
    const keep = (failed = false) => preserveEditors(box, box.reread, box.readName, failed);
    if (!verify && keep()) return;
    try {
      const data = await from("hc/contact-followups", {}, {signal});
      if (!current()) return;
      if (!Array.isArray(data?.items)) throw new Error("連絡の記録を確認できませんでした。");
      if (!verify && keep()) return;
      const rows = scopedRows(data.items, "patient");
      const heading = el("h3", `連絡の返事待ち ${rows.length}件`, "", {tabIndex: -1});
      const head = el("div", null, "card-head", heading);
      const more = data.omitted && el("p", `ほかに${data.omitted}件あります。患者の「連絡の記録」で確かめてください。`, "hc-quiet");
      const empty = !rows.length && !data.omitted;
      place = () => empty ? $("patient-name") : heading;
      if (verify && hasEditors(box)) return reconcile(rows, head, more);
      const nodes = [head, el("ul", null, "hc-notice-list", rows.map(entry))];
      if (more) nodes.push(more);
      redrawContacts(box, ".notice-row", nodes, place);
      box.hidden = empty;
    } catch (error) {
      if (!current()) return;
      const denied = patientScopeDenied(error) || [401, 403].includes(error?.status);
      if (!denied && keep(true)) return;
      place = () => box.querySelector("button");
      redrawContacts(box, ".notice-row", [readProblem("連絡の返事待ちを読み込めませんでした。", error, load)], place);
      box.hidden = false;
    }
  }
  function reread({verify = false} = {}) {
    closeDiscardedContacts(box);
    return load(api, verify);
  }
  Object.assign(box, {readName: "連絡の返事待ち", reread, returnTo: contactReturn(box, () => place())});
  box.loaded = load();
  return box;
}

const contactMatter = row => row.about ? `${row.purpose_label}　${dayLabel(row.about.visit_date)} ${row.about.start_time || "時刻未定"}の訪問` : row.purpose_label;
function contactHistory(rows, open = false) {
  const list = el("ul", null, "staff-assignments-list");
  for (const row of rows) {
    list.append(el("li", null, "", el("span", [contactWhen(row), row.direction_label, row.channel_label, row.recipient_name, row.result_label,
      row.decision_label, row.about && `訪問　${dayLabel(row.about.visit_date)} ${row.about.start_time || "時刻未定"}`, row.memo,
      `記録　${row.actor_name}`, row.reversed && `取消し（${row.reversed.reason}）`].filter(Boolean).join("　"))));
  }
  return el("details", null, "hc-expand", {open}, el("summary", `履歴（${rows.length}件）`), list);
}
