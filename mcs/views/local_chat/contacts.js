"use strict";
// 連絡の記録と文面（#655）。相手・用件・結果の符号と名前はサーバーが返す。記録と文面は事業所の中に残るだけで、どこへも送らない。
const CONTACT_KINDS = {patient: "本人", keyperson: "キーパーソン", facility: "施設", organization: "関係機関"};
const contactsEnabled = () => Boolean(hc.enabled && hc.meta?.contact_purposes);
const contactKey = recipient => `${recipient.kind}:${recipient.id}`;
const contactWhen = row => `${dayLabel(row.contacted_at.slice(0, 10))} ${row.contacted_at.slice(11)}`;
const contactDue = row => row.due_date && [dayLabel(row.due_date), row.due_time].filter(Boolean).join(" ");

async function readContacts(patientId, options = {}) {
  const data = await api("hc/patient-contacts", {patient: patientId}, options);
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
  const message = el("p", "", "hc-quiet", {role: "status"}), output = el("div", null, "contact-output");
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
async function contactTextPanel(patientId, code, defaults) {
  const {recipients} = await readContacts(patientId);
  const offered = recipients.filter(row => hc.meta.contact_purposes[code]?.groups.includes(row.group));
  if (!offered.length) return el("p", "伝える相手の登録がありません。患者の「関係機関」に担当者を登録してください。", "hc-quiet");
  const choice = field(["recipient", "相手", "select", contactChoices(offered)], contactKey(offered[0]), "contact-text");
  const host = el("div"), select = choice.querySelector("select");
  const draw = () => {
    const box = contactText(patientId, offered.find(row => contactKey(row) === select.value), code, defaults);
    box.open = true;
    host.replaceChildren(box);
  };
  select.onchange = draw;
  draw();
  return el("div", null, "contact-text-panel", choice, host);
}

// One contact. ``thread`` continues a matter: its purpose stays, and the last recipient, assignee and deadline are kept.
function contactForm(patient, data, {thread = null, notice = null, reload, current}) {
  const id = patient.patient_id, last = thread?.rows.find(row => row.contact_id === thread.last_id) || null;
  const purposes = hc.meta.contact_purposes, codes = Object.keys(purposes);
  const options = contactChoices(data.recipients), {choices} = data;
  const spec = [...(last ? [] : [["purpose", "用件（必須）", "select",
    {"": "選択してください", ...Object.fromEntries(codes.map(code => [code, purposes[code].label]))}]]),
  ["recipient", "相手（必須）", "select", {"": "選択してください", ...options}],
  ["direction", "向き", "select", choices.directions], ["channel", "手段", "select", choices.channels],
  ["result", "結果（必須）", "select", {"": "選択してください", ...choices.results}],
  ["contacted_at", "連絡した日時（必須）", "datetime-local"],
  ["decision", "決まったこと", "select", {"": "なし", ...choices.decisions}],
  ["next_staff_id", "次の担当", "staff"], ["due_date", "期限の日", "date"], ["due_time", "期限の時刻", "time"],
  ["memo", "メモ（200文字まで）", "textarea"]];
  const start = last ? {recipient: `${last.recipient_kind}:${last.recipient_id}`, channel: last.channel,
    next_staff_id: last.next_staff_id, due_date: last.due_date, due_time: last.due_time} :
    {purpose: codes.find(code => notice && code.startsWith(notice.rule.split(".")[0] + ".")) || "", channel: "phone"};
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
  actions.controls.append(...(last ? [el("p", `用件　${last.purpose_label}`)] : []), grid, phone, text,
    el("button", label, "button button-primary", {type: "submit"}));
  form.append(actions.box);
  const reset = guardForm(form, label);
  const showRecipient = () => {
    const person = recipient(), box = person && contactText(id, person, purpose());
    phone.replaceChildren(...(person ? [withPhone(person.name, person.phone), ...(person.hours ? [el("p", person.hours, "hc-quiet")] : [])] : []));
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

// Reads the patient's contacts when it opens, so the numbers and the last record are the current ones.
function contactAdder(label, patient, {threadId = null, notice = null, current, saved}) {
  const add = adder(label, () => {
    const area = el("div");
    const load = async () => {
      area.replaceChildren(el("p", "連絡先を読み込んでいます…", "hc-quiet", {role: "status"}));
      try {
        const data = await readContacts(patient.patient_id);
        if (!area.isConnected || !current()) return;
        // The matter already begun for this notice goes on, instead of a second one beside it.
        const thread = data.items.find(item => item.last_id && (threadId ? item.thread_id === threadId :
          notice && item.open && item.rows[0].notice_key === notice.notice_id)) || null;
        const form = contactForm(patient, data, {thread, notice, current,
          reload: async () => {add.close(); add.button.focus({preventScroll: true}); await saved();}});
        area.replaceChildren(form);
        // Reading again takes the pressed button away, and focus falls back to the page.
        if ([add.button, document.body].includes(document.activeElement)) form.querySelector("select").focus();
      } catch (error) {
        if (area.isConnected) area.replaceChildren(readProblem("連絡先を読み込めませんでした。", error, load));
      }
    };
    void load();
    return area;
  });
  return add;
}

// 「連絡する」 on a ledger notice. Recording a contact leaves the notice as it is.
function noticeContact(line, info, actions, row, patient) {
  const ended = row.ended_contact;
  if (ended) info.append(el("p", `前の連絡は、返事の記録がないまま終わっています（${ended.result_label}　${contactWhen(ended)}　${ended.recipient_name}）`, "hc-quiet"));
  if (!contactsEnabled() || !canWriteNonclinical() || !row.patient_id) return;
  const add = contactAdder("連絡する", {patient_id: row.patient_id, name: row.patient}, {notice: row,
    current: () => line.isConnected, saved: () => hc.page?.querySelector(".contact-followups")?.reread()});
  add.button.classList.add("notice-action");
  add.button.setAttribute("aria-label", `連絡する　${patient}`);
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
// Who follows up, as the closing names them: staff of one name carry their IDs, and nobody is said to be nobody.
const contactStaff = row => row.next_staff_id ? staffLabel(row.next_staff_id) : "担当未定";

// 「今日」: the matters without a recorded reply. The card is hidden while there is none.
function contactFollowups(screenSignal, read = api) {
  const box = el("section", null, "card contact-followups", {hidden: true}), reads = panelReads(screenSignal);
  // Where focus goes when its matter is no longer listed.
  let place = () => null;
  const entry = row => {
    const patient = {patient_id: row.patient_id, name: row.patient}, name = ledgerIdentity(row.patient, row.patient_id);
    const open = el("button", name, "text-button notice-patient", {type: "button",
      onclick: () => scopeAllowsPatient(row.patient_id) && openPatient(row.patient_id, {back: {screen: "today", contact: row.thread_id}})});
    const line = el("li", null, "notice-row", el("div", null, "notice-info",
      el("div", null, "notice-title", row.overdue ? chip("期限超過", "warn") : null, open),
      el("p", `${row.purpose_label}　${row.recipient_name}`),
      el("p", `返事の記録がありません（${row.result_label}　${contactWhen(row)}）`),
      el("p", [row.next_staff_id ? `担当　${contactStaff(row)}` : contactStaff(row), row.due_date && `期限　${contactDue(row)}`].filter(Boolean).join("　"), "hc-quiet")));
    Object.assign(line, {threadId: row.thread_id, resume: open});
    if (canWriteNonclinical()) {
      const add = contactAdder("続きを記録", patient, {threadId: row.thread_id, current: () => line.isConnected, saved: load});
      add.button.setAttribute("aria-label", `続きを記録　${name}`);
      line.append(el("div", null, "notice-actions", add.button), add.area);
      line.resume = add.button;
    }
    return line;
  };
  async function load() {
    const {signal, current} = reads.begin();
    try {
      const data = await read("hc/contact-followups", {}, {signal});
      if (!current()) return;
      if (!Array.isArray(data?.items)) throw new Error("連絡の記録を確認できませんでした。");
      const rows = scopedRows(data.items, "patient");
      const heading = el("h3", `連絡の返事待ち ${rows.length}件`, "", {tabIndex: -1});
      const nodes = [el("div", null, "card-head", heading), el("ul", null, "hc-notice-list", rows.map(entry))];
      if (data.omitted) nodes.push(el("p", `ほかに${data.omitted}件あります。患者の「連絡の記録」で確かめてください。`, "hc-quiet"));
      const empty = !rows.length && !data.omitted;
      place = () => empty ? $("patient-name") : heading;
      redrawContacts(box, ".notice-row", nodes, place);
      box.hidden = empty;
    } catch (error) {
      if (!current()) return;
      place = () => box.querySelector("button");
      redrawContacts(box, ".notice-row", [readProblem("連絡の返事待ちを読み込めませんでした。", error, load)], place);
      box.hidden = false;
    }
  }
  box.reread = load;
  box.returnTo = thread => {
    const line = [...box.querySelectorAll(".notice-row")].find(row => row.threadId === thread);
    if (box.hidden) place()?.focus({preventScroll: true});
    else focusReadingStart(line ? line.querySelector(".notice-patient") : place(), line);
  };
  box.loaded = load();
  return box;
}

// The patient's page: every matter with its records, the ones without a reply first.
function patientContactsCard(patient, sheetCurrent) {
  const id = patient.patient_id, body = el("div"), current = () => sheetCurrent() && hc.patient === id;
  let turn = 0;
  async function load() {
    const seq = ++turn;
    if (!body.childElementCount) body.append(el("p", "連絡の記録を読み込んでいます…", "hc-quiet", {role: "status"}));
    let data = null, problem = null;
    try {data = await readContacts(id);} catch (error) {problem = error;}
    if (seq !== turn || !current()) return;
    if (patientScopeDenied(problem)) return invalidatePatient();
    if (problem) {
      redrawContacts(body, ".ledger-entry", [readProblem("連絡の記録を読み込めませんでした。", problem, load)], () => body.querySelector("button"));
      return;
    }
    const nodes = data.items.map(entry);
    if (canWriteNonclinical()) {
      const add = contactAdder("連絡を記録", patient, {current, saved: load});
      nodes.unshift(add.button, add.area);
    }
    if (!data.items.length) nodes.push(el("p", "連絡の記録はありません。", "hc-quiet"));
    if (data.omitted) nodes.push(el("p", `以前の用件がほかに${data.omitted}件あります。`, "hc-quiet"));
    redrawContacts(body, ".ledger-entry", nodes, () => body.querySelector("button"));
  }
  function history(rows) {
    const list = el("ul", null, "staff-assignments-list");
    for (const row of rows) {
      list.append(el("li", null, "", el("span", [contactWhen(row), row.direction_label, row.channel_label, row.recipient_name, row.result_label,
        row.decision_label, row.memo, `記録　${row.actor_name}`, row.reversed && `取消し（${row.reversed.reason}）`].filter(Boolean).join("　"))));
    }
    return el("details", null, "hc-expand", el("summary", `履歴（${rows.length}件）`), list);
  }
  function entry(item) {
    const last = item.rows.find(row => row.contact_id === item.last_id), shown = last || item.rows[0];
    const node = el("article", null, "ledger-entry", el("h4", null, "", el("span", shown.purpose_label),
      item.open ? chip("返事の記録なし", "warn") : null, last ? null : chip("取消し")));
    if (last) {
      node.append(kv([["相手", last.recipient_name], ["結果", `${last.result_label}　${contactWhen(last)}`], ["決まったこと", last.decision_label],
        ["次の担当", item.open || last.next_staff_id ? contactStaff(last) : ""], ["期限", contactDue(last)], ["メモ", last.memo]]));
      if (item.settled) node.append(el("p", "元のお知らせが台帳の変更で消えたため、終わりました。", "hc-quiet"));
      if (canWriteNonclinical()) {
        const add = contactAdder("続きを記録", patient, {threadId: item.thread_id, current, saved: load});
        // The pressed button is off while it saves, so focus waits on the result until the matter is drawn again.
        // A reader who has moved on is left alone.
        const actions = recordActions(`${shown.purpose_label}の操作`, () => {
          if (document.activeElement === document.body || actions.box.contains(document.activeElement)) actions.message.focus({preventScroll: true});
          return load();
        });
        actions.controls.append(add.button, el("button", "最後の記録を取り消す", "text-button", {type: "button", onclick: () => actions.submit({
          op: "contact.reverse", body: reason => ({id: last.contact_id, reason}),
          review: {title: "最後の記録を取り消しますか", accept: "取り消す", reason: {label: "理由（必須・200文字まで）", limit: 200},
            fields: [patientRef(patient), ["用件", last.purpose_label], ["相手", last.recipient_name], ["結果", `${last.result_label}　${contactWhen(last)}`]]},
          verify: ({record}) => record?.reverses_id === last.contact_id && record.patient_id === id,
          saved: "記録を取り消しました。"}, {guard: contactGuard(id, current)})}));
        node.append(actions.box, add.area);
        Object.assign(node, {threadId: item.thread_id, resume: add.button});
      }
    }
    node.append(history(item.rows));
    return node;
  }
  void load();
  return card("連絡の記録", [body]);
}
