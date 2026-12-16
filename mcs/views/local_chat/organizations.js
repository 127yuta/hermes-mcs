"use strict";
// The end date is inclusive. A link with an end in the future is still in effect today.
function relationState(row, today) {
  return row.ended_on && row.ended_on < today ? "終了" : row.started_on > today ? "開始予定" : "現在";
}
function relationPeriod(row) {
  return longDay(row.started_on) + " 〜 " + (row.ended_on ? longDay(row.ended_on) : "");
}
function overlappingRelation(links, row) {
  return links.find(link => link.relation === row.relation && (!row.ended_on || link.started_on <= row.ended_on)
    && (!link.ended_on || link.ended_on >= row.started_on));
}
function relationConflict(row) {
  return `${row.organization_name}（事業所ID ${row.organization_id}、${relationPeriod(row)}）と期間が重なります。`;
}
function orgContactName(contact) {
  return [contact.name, contact.role].filter(Boolean).join(" ・ ") || "連絡窓口";
}
function orgContactChoice(contact) {
  return [orgContactName(contact), contact.hours, contact.phone, `担当者ID ${contact.contact_id}`].filter(Boolean).join(" ／ ");
}
function relatedOrganization(patient, row, today, reload) {
  const state = relationState(row, today), contact = row.contact;
  const box = el("article", null, "contact-entry organization-entry");
  const title = el("h4", null, "", el("span", row.relation_label), chip(state, state === "現在" ? "done" : ""));
  const identity = `${row.organization_name}（事業所ID ${row.organization_id}）`;
  box.append(title, withPhone(identity, row.organization_phone));
  if (contact) box.append(withPhone([orgContactName(contact), contact.hours].filter(Boolean).join(" ／ "), contact.phone));
  if (row.note) box.append(el("p", row.note, "organization-note"));
  const period = el("span", relationPeriod(row), "hc-quiet");
  if (row.ended_on) {box.append(period); return box;}
  const {box: action, controls, submit} = recordActions(`${row.relation_label}の期間`, reload);
  const end = el("button", "終了日を記録", "text-button", {type: "button", "aria-label": `${row.relation_label}の終了日を記録`});
  end.onclick = () => {
    const date = reviewDate("終了日", row.started_on > siteToday() ? "" : siteToday(), {min: row.started_on});
    submit({op: "patient-organization.end",
      body: ended_on => ({id: row.link_id, expected_version: row.version, ended_on}), verify: data => data.done === true,
      review: {title: "紐付けの終了日を確認", fields: [patientRef(patient), [row.relation_label, identity],
        ["担当者", contact ? orgContactChoice(contact) : "指定なし"], ["開始日", longDay(row.started_on)]],
        controls: [date.node], collect: () => date.input.value || null, accept: "終了日を保存",
        description: "終了日当日までこの関係が続きます。保存後は終了日を変更できません。機関と担当者の登録は残ります。"},
      saved: `${row.relation_label}の終了日を保存しました。`});
  };
  controls.append(period, end); box.append(action);
  return box;
}
function organizationSection(patient, current) {
  const body = el("div", null, "hc-section-body organization-list", el("p", "関係機関を読み込んでいます…", "hc-quiet"));
  let turn = 0, links = null;
  const add = adder("＋ 関係機関を紐付け", () => organizationEditor(patient,
    {links: () => links, close: add.close, reload, current}));
  async function reload() {
    const read = ++turn;
    add.button.disabled = true;
    const data = await api("hc/patient-organizations", {patient: patient.patient_id}).catch(() => null);
    if (read !== turn || !current()) return;
    links = data?.items || null;
    if (!links) {
      body.replaceChildren(readProblem("関係機関を読み込めませんでした。", null, reload));
      return;
    }
    add.button.disabled = false;
    const today = siteToday(), sections = [];
    for (const state of ["現在", "開始予定", "終了"]) {
      const entries = links.filter(row => relationState(row, today) === state);
      if (state === "現在" && !entries.length) sections.push(el("p", "現在、紐付けられた関係機関はありません。", "hc-quiet"));
      if (state !== "終了") sections.push(...entries.map(row => relatedOrganization(patient, row, today, reload)));
      else if (entries.length) {
        const history = el("details", null, "clinical-history", el("summary", `終了した関係（${entries.length}件）`));
        entries.sort((a, b) => b.ended_on.localeCompare(a.ended_on));
        history.append(...entries.map(row => relatedOrganization(patient, row, today, reload)));
        sections.push(history);
      }
    }
    body.replaceChildren(...sections);
    if (read > 1 && add.area.hidden) add.button.focus();
    else add.area.querySelector('[name="relation"]')?.dispatchEvent(new Event("change"));
    return links;
  }
  reload();
  return card("関係機関", [add.area, body], {wide: true, actions: [add.button]});
}

// A directory entry may have been stored even if its response never reached this browser.
// A match is a choice, not proof of which user's request created the entry.
async function chooseSharedEntry(org, values, fields, active) {
  const contact = Boolean(org), label = contact ? "担当者" : "機関";
  const key = contact ? "contact_id" : "organization_id", id = contact ? "担当者ID" : "事業所ID";
  const items = contact ? (await api("hc/organization", {id: org.organization_id, contacts_only: 1})).contacts :
    (await api("hc/organizations", {picker: 1})).items;
  if (!active()) return null;
  const same = items.filter(row => Number.isSafeInteger(row[key]) && row[key] > 0 &&
    (!contact || row.organization_id === org.organization_id) &&
    sameDirectoryValues(row, values));
  if (!same.length) return {notice: `同じ内容の${label}は確認できませんでした。入力は残っています。時間をおいてもう一度比べてください。`};
  const controls = [], select = el("select");
  if (same.length === 1) fields.unshift([id, String(same[0][key])]);
  else {
    select.required = true;
    select.append(new Option("選んでください", ""), ...same.map(row => new Option(`${id} ${row[key]}`, String(row[key]))));
    controls.push(reviewField(`使う${label}（必須）`, select, `同じ内容が${same.length}件あります。番号を確認して選んでください。`));
  }
  const record = await reviewAction({title: `登録済みの${label}を確認`, fields, controls,
    description: "入力と同じ内容です。選ぶと紐付けの入力欄に戻ります。患者への紐付けは次に確認します。",
    accept: `この${label}を選ぶ`, collect: () => same.length === 1 ? same[0] : same.find(row => row[key] === Number(select.value)) ?? null});
  return record ? {record} : null;
}

// Register shared directory entries separately. Never create an organization as a side effect of linking a patient.
function directoryForm(directory, org, saved) {
  const contact = Boolean(org);
  const facilityOptions = {"": "施設と結ばない"};
  for (const f of directory.facilities) facilityOptions[f.facility_id] = `${f.name}（施設ID ${f.facility_id}）`;
  const spec = contact ? [["name", "担当者名"], ["role", "職種・窓口"], ["phone", "電話", "tel"], ["hours", "連絡できる時間帯"]] :
    [["facility_id", "施設台帳の参照先", "organization", facilityOptions], ["name", "機関名（必須）"], ["kana", "ふりがな"],
      ["kind", "種類（必須）", "select", {"": "選択してください", ...directory.kinds}], ["phone", "代表電話", "tel"],
      ["fax", "FAX", "tel"], ["address", "所在地"]];
  const details = values => {
    const facility = values.facility_id && facilityOptions[values.facility_id];
    return contact ? [["機関", `${org.name}（事業所ID ${org.organization_id}）`], ["担当者", values.name], ["職種・窓口", values.role],
      ["電話", values.phone], ["連絡できる時間帯", values.hours]] :
      [["機関名", values.name], ["ふりがな", values.kana], ["種類", directory.kinds[values.kind]], ["施設", facility],
        ["代表電話", values.phone], ["FAX", values.fax], ["所在地", values.address]];
  };
  const review = values => {
    const fields = details(values);
    const duplicate = !contact && directory.items.some(item => directoryKey(item.name) === directoryKey(values.name));
    return reviewAction({title: contact ? "担当者の登録内容を確認" : "機関の登録内容を確認", fields,
      description: (duplicate ? "同名の機関があります。別の機関か確認してください。" : "") +
        "事業所内で共有する連絡先に保存します。患者への紐付けは次の画面で確認します。", accept: contact ? "担当者を登録" : "機関を登録"});
  };
  const form = recordForm(contact ? "organization-contact" : "organization", spec, null, saved,
    {fixed: contact ? {organization_id: org.organization_id} : {}, idField: contact ? "contact_id" : "organization_id",
      defaults: {facility_id: ""}, review, createLabel: "登録内容を確認",
      compare: (_, draft, active) => chooseSharedEntry(org, draft, details(draft), active)});
  const input = key => form.querySelector(`[name="${key}"]`);
  const name = input("name");
  name.maxLength = contact ? 60 : 100;
  input("phone").maxLength = 20;
  if (contact) {
    const role = input("role");
    role.maxLength = input("hours").maxLength = 60;
    const showHint = () => name.setCustomValidity([name, role, input("hours"), input("phone")].some(field => field.value.trim()) ? "" : "担当者名・職種・電話・時間帯のいずれかを入力してください。");
    form.addEventListener("input", showHint); showHint();
  } else {
    name.required = input("kind").required = true;
    input("kana").maxLength = 100; input("address").maxLength = 200; input("fax").maxLength = 20;
    const select = input("facility_id");
    let typed = "";
    select.onchange = () => {
      if (!name.readOnly) typed = name.value;
      const f = directory.facilities.find(row => row.facility_id === Number(select.value));
      name.readOnly = Boolean(f);
      name.value = f ? f.name : typed;
    };
  }
  return form;
}

function organizationEditor(patient, context) {
  const editor = el("div", null, "organization-editor");
  async function load() {
    editor.replaceChildren(el("p", "機関の一覧を読み込んでいます…", "hc-quiet"));
    const data = await api("hc/organizations", {picker: 1}).catch(() => null);
    if (!context.current() || !editor.isConnected) return;
    if (!data?.relations || !data.kinds || !data.facilities) {
      editor.replaceChildren(readProblem("機関の一覧を読み込めませんでした。", null, load)); return;
    }
    editor.replaceChildren(organizationLinkForm(patient, data, context));
  }
  load();
  return editor;
}

function organizationLinkForm(patient, directory, {links, close: complete, reload, current}) {
  const container = el("div"), form = el("form", null, "organization-link"), panel = el("div", null, "organization-new");
  let pending = null;
  const {box, controls, message, submit} = recordActions("関係機関の紐付け", async () => {
    const latest = await reload();
    if (!current() || !form.isConnected || !latest || !pending) return;
    if (latest.some(row => Object.entries(pending).every(([key, value]) => row[key] === value))) {
      reset(); complete();
      showNotice("同じ内容の紐付けを台帳で確認しました。", "done");
    } else {
      controls.disabled = false;
      message.textContent = "同じ内容の登録は確認できませんでした。入力は残しています。最新の期間を確かめてください。";
      message.focus();
    }
  });
  const orgs = directory.items;
  const identity = org => `${org.name}（事業所ID ${org.organization_id}）`;
  const fields = [
    ["relation", "患者との関係（必須）", "select", {"": "関係を選んでください", ...directory.relations}],
    ["query", "機関名・ふりがなで絞り込み", "search"],
    ["organization_id", "機関（必須）", "organization", {}],
    ["contact_id", "担当者", "organization", {"": "指定なし"}],
    ["started_on", "開始日（必須）", "date"], ["ended_on", "終了日", "date"], ["note", "この患者についてのメモ", "textarea"],
  ];
  const parts = fields.map(spec => field(spec, spec[0] === "started_on" ? siteToday() : "", "patient-organization"));
  const [relation, search, org, contact, start, end, note] = parts.map(part => part.lastChild);
  relation.required = org.required = start.required = true; note.maxLength = 200;
  const addOrg = el("button", "＋ 機関を登録", "text-button", {type: "button"});
  const addContact = el("button", "＋ 担当者を登録", "text-button", {type: "button"});
  const action = el("button", "紐付けを確認", "button button-primary", {type: "submit"});
  const location = el("div", null, "org-choice", {role: "status"}), contactsInfo = el("div", null, "org-choice", {role: "status"});
  const period = el("p", null, "org-period", {role: "status", id: `${start.id}-period`});
  for (const input of [start, end]) input.setAttribute("aria-describedby", period.id);
  controls.append(el("strong", patientRef(patient)[1]), parts[0], parts[1],
    el("div", null, "org-choice", parts[2], addOrg), location,
    el("div", null, "org-choice", parts[3], addContact), contactsInfo,
    el("div", null, "org-dates", parts[4], parts[5]), period, parts[6], action);
  form.append(box); container.append(form, panel);
  let turn = 0, contacts = [];
  const selected = () => orgs.find(entry => entry.organization_id === Number(org.value));
  const selectedContact = () => contacts.find(entry => entry.contact_id === Number(contact.value));
  function periodInfo() {
    end.min = start.value;
    const existing = links()?.filter(link => link.relation === relation.value) || [];
    const conflict = start.value && overlappingRelation(existing, {relation: relation.value, started_on: start.value, ended_on: end.value});
    const notice = conflict ? relationConflict(conflict) : "";
    period.classList.toggle("conflict", Boolean(conflict));
    period.textContent = notice + "同じ関係は終了日の翌日から登録できます。";
    start.setAttribute("aria-invalid", String(Boolean(conflict)));
    if (!controls.disabled) message.replaceChildren();
  }
  relation.onchange = start.oninput = end.oninput = periodInfo;
  periodInfo();
  function contactHint() {
    const c = selectedContact();
    contactsInfo.textContent = c ? [c.hours, c.phone].filter(Boolean).join(" ／ ") : contacts.length ? "" : "登録済みの担当者はありません。機関のみでも紐付けられます。";
  }
  function renderContacts(items, id = "") {
    contacts = items;
    contact.replaceChildren(new Option("指定なし", ""), ...items.map(c => new Option(`${orgContactName(c)}（担当者ID ${c.contact_id}）`, String(c.contact_id))));
    contact.value = String(id); contact.disabled = !items.length;
    addContact.disabled = action.disabled = false;
    contactHint();
  }
  async function choose() {
    const read = ++turn, target = selected();
    contact.replaceChildren(new Option("指定なし", "")); contacts = [];
    contact.disabled = addContact.disabled = action.disabled = true;
    contactsInfo.replaceChildren();
    if (!target) {
      location.textContent = !orgs.length ? "登録済みの機関はありません。「機関を登録」から追加できます。" :
        org.options.length === 1 ? "該当する機関がありません。絞り込みを変えるか、機関を登録してください。" : "";
      return;
    }
    location.textContent = [identity(target), directory.kinds[target.kind], target.phone, target.address].filter(Boolean).join(" ／ ");
    contactsInfo.textContent = "担当者を読み込んでいます…";
    const result = await api("hc/organization", {id: target.organization_id, contacts_only: 1}).catch(() => null);
    if (!current() || !form.isConnected || read !== turn) return;
    if (!result?.contacts) {
      contactsInfo.replaceChildren(readProblem("担当者を読み込めませんでした。", null, choose)); return;
    }
    renderContacts(result.contacts);
  }
  function filter(id) {
    const query = directoryKey(search.value);
    const options = orgs.filter(o => !query || [o.name, o.kana].some(key => directoryKey(key).includes(query)));
    org.replaceChildren(new Option(`機関を選んでください（${options.length}件）`, ""),
      ...options.map(o => new Option(`${identity(o)} ／ ${directory.kinds[o.kind]}`, String(o.organization_id))));
    const kept = id && options.some(entry => String(entry.organization_id) === id);
    org.value = kept ? id : "";
    if (!kept) choose();
  }
  org.onchange = choose; contact.onchange = contactHint;
  search.oninput = () => filter(org.value);
  filter("");
  const reset = guardForm(form, "関係機関の紐付け");
  function create(target) {
    const back = el("button", "紐付けに戻る", "text-button", {type: "button"});
    const close = () => {
      panel.replaceChildren(); form.hidden = false;
      (target ? contact.disabled ? addContact : contact : org).focus();
    };
    back.onclick = () => leaveEditors(panel, close, {closing: true});
    const createForm = directoryForm(directory, target, (item, {existing = false} = {}) => {
      if (!current() || !createForm.isConnected) return;
      if (target) renderContacts([...contacts.filter(c => c.contact_id !== item.contact_id), item], item.contact_id);
      else {
        const known = orgs.find(o => o.organization_id === item.organization_id);
        if (known) Object.assign(known, item);
        else orgs.push(item);
        if (item.facility_id) directory.facilities = directory.facilities.filter(f => f.facility_id !== item.facility_id);
        search.value = ""; filter(String(item.organization_id)); choose();
      }
      form.dispatchEvent(new Event("change")); close();
      showNotice((existing ? "登録済みの連絡先を選びました。" : "連絡先を登録しました。") + "続けて患者への紐付けを確認してください。", "done");
    });
    const heading = el("h4", target ? `${identity(target)}に担当者を登録` : "機関を登録", "", {tabIndex: -1});
    const help = target ? "氏名が不明な場合は職種や窓口などを入力できます。" :
      "施設台帳にある機関は参照先を選んでください。機関名は登録時の施設名になります。";
    panel.replaceChildren(heading, el("p", help, "hc-quiet"), createForm, back);
    form.hidden = true;
    heading.focus();
  }
  addOrg.onclick = () => create(null);
  addContact.onclick = () => {if (selected()) create(selected());};
  form.onsubmit = event => {
    event.preventDefault(); periodInfo();
    if (action.disabled || !form.reportValidity()) return;
    const target = selected(), person = selectedContact();
    if (!target || contact.value && !person) return;
    const values = {patient_id: patient.patient_id, relation: relation.value, organization_id: target.organization_id,
      contact_id: person?.contact_id || null, started_on: start.value, ended_on: end.value || null, note: note.value.trim()};
    submit(async () => {
      const latest = await reload();
      if (!latest) return {notice: "登録済みの期間を確認できませんでした。入力は残っています。もう一度お試しください。"};
      const overlap = overlappingRelation(latest, values);
      if (overlap) return {notice: relationConflict(overlap) + "開始日か終了日を変更してください。"};
      pending = values;
      return {op: "patient-organization.link", body: {values}, clearDraft: () => {reset(); complete();},
        verify: ({record}) => Number.isSafeInteger(record?.link_id) && record.link_id > 0 && record.version === 1 &&
          ["patient_id", "organization_id", "relation", "started_on", "ended_on"].every(key => record[key] === values[key]),
        review: {title: "紐付けの内容を確認", fields: [patientRef(patient), ["患者との関係", directory.relations[values.relation]],
          ["機関", identity(target)], ["代表電話", target.phone], ["所在地", target.address],
          ["担当者", person ? orgContactChoice(person) : "指定なし"], ["期間", relationPeriod(values)], ["メモ", values.note]],
          description: values.ended_on ? "終了日当日までの紐付けを登録します。保存後は終了日を変更できません。" : "",
          accept: "この患者に紐付ける"},
        staleNotice: "確認中に登録内容が変わりました。入力を残して、最新の機関と期間を確認できます。",
        saved: `${target.name}を${directory.relations[values.relation]}として紐付けました。`};
    });
  };
  return container;
}
