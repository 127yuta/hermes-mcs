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
function relatedOrganization(patient, row, today, reload, phones) {
  const state = relationState(row, today), contact = row.contact;
  const box = el("article", null, "contact-entry organization-entry");
  const title = el("h4", null, "", el("span", row.relation_label), chip(state, state === "現在" ? "done" : ""));
  const identity = `${row.organization_name}（事業所ID ${row.organization_id}）`;
  function phoneLine(label, number, contactId) {
    const line = withPhone(label, number);
    if (phones && number && state === "現在") {
      const warning = el("strong", null, "state-note");
      const link = line.querySelector("a");
      line.insertBefore(warning, line.lastElementChild);
      const version = (contactId == null ? row : contact).phone_version;
      phones.push({linkId: row.link_id, contactId, version, warning, link});
    }
    return line;
  }
  box.append(title, phoneLine(identity, row.organization_phone, null));
  if (contact) box.append(phoneLine([orgContactName(contact), contact.hours].filter(Boolean).join(" ／ "), contact.phone, contact.contact_id));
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
function professionalSummary(contacts) {
  const names = new Set(), repeated = new Set();
  for (const person of contacts) {
    const name = directoryKey(person.name);
    if (names.has(name)) repeated.add(name);
    names.add(name);
  }
  return kv(contacts.map(person => {
    const id = repeated.has(directoryKey(person.name)) ? " ・ MCS送信者ID " + person.sender_id : "";
    return [person.profession || "職種未取得", person.name + "（" + person.organization + "）" + id];
  }));
}

function professionalEntry(patient, row, reload) {
  const candidate = Boolean(row.revision), role = row.profession || "職種未取得";
  const title = el("strong", row.name), detail = el("span", row.organization);
  const identity = "MCS送信者ID " + row.sender_id;
  const seen = candidate ? "所属の記録 " + shortDate(row.observed_at) : "";
  const info = el("div", null, "professional-person",
    el("div", null, "professional-name", title, chip(role)), detail,
    el("span", [identity, seen].filter(Boolean).join(" ・ "), "hc-quiet"));
  const replace = candidate && row.replace_previous === true;
  const label = replace ? "登録し直す" : candidate ? "紐付ける" : "紐付けを解除";
  const actions = recordActions(row.name + "の紐付け", reload);
  const button = el("button", label, candidate ? "button" : "text-button",
    {type: "button", "aria-label": row.name + "（" + row.organization + "、" + identity + "）" + (candidate ? "を" : "の") + label});
  const fields = [patientRef(patient), ["氏名", row.name], ["職種", role], ["所属", row.organization],
    ["MCS送信者ID", row.sender_id]];
  button.onclick = () => actions.submit(candidate ? {
    op: "patient-professional.link", body: {patient: patient.patient_id, revision: row.revision, ...(replace ? {replace_previous: true} : {})},
    verify: ({record}) => record?.patient_id === patient.patient_id && Number.isSafeInteger(record.professional_id) && record.professional_id > 0,
    review: {title: "連携する他職種を確認", fields: [...fields, ["所属の記録", postTime(row.observed_at)]],
      description: replace ? "前の登録と追加出典を終了します。投稿時の所属を見て、現在もこの患者に関わる方か確認してください。" :
        "投稿時の所属です。現在もこの患者に関わる方か確認してください。",
      accept: replace ? "前の登録と追加出典を終了して登録し直す" : "この患者に紐付ける"},
    staleNotice: "患者情報、所属、または紐付けが変わりました。候補を更新してください。",
    saved: row.name + "をこの患者に紐付けました。",
  } : {
    op: "patient-professional.end", body: {patient: patient.patient_id, id: row.professional_id, source_revision: row.source_revision},
    verify: data => data.done === true,
    review: {title: "他職種の紐付けを解除", fields,
      description: "この患者との紐付けと追加した出典を解除します。関係機関や直通番号、MCSの投稿は残ります。", accept: "紐付けを解除"},
    saved: row.name + "の紐付けを解除しました。",
  });
  actions.controls.append(info, button);
  return el("li", null, "professional-entry", actions.box);
}

function professionalContacts(patient, mcs, current, reload) {
  const canChoose = mcs?.project_id && mcs.kind === "patient_room";
  const list = el("ul", null, "professional-list");
  const toggle = el("button", "MCSの所属から選ぶ", "button",
    {type: "button", hidden: !canChoose, "aria-expanded": "false"});
  const search = el("input", null, "", {type: "search", placeholder: "氏名・所属・職種で絞り込み", "aria-label": "他職種の候補を絞り込み"});
  const panel = el("div", null, "professional-picker", {hidden: true});
  const heading = el("h4", "連携する他職種", "", {tabIndex: -1});
  const box = el("div", null, "professional-contacts", {hidden: true},
    el("div", null, "professional-tools", heading, toggle), list, panel);
  let turn = 0;
  async function refresh() {
    if (!(await reload(true)) || !current()) return;
    if (!panel.hidden) await choose();
    else heading.focus();
  }
  async function choose() {
    const read = ++turn;
    panel.replaceChildren(el("p", "MCSの所属を読み込んでいます…", "hc-quiet", {role: "status"}));
    const result = await api("hc/professional-candidates", {patient: patient.patient_id}).catch(() => null);
    if (read !== turn || !current() || panel.hidden) return;
    if (!Array.isArray(result?.items) || !Array.isArray(result.projects)) {
      panel.replaceChildren(readProblem("MCSの所属を取得できませんでした。", null, choose));
      return;
    }
    // Empty choices from an older patient revision are not a current "no new contacts".
    if ((result.projects.length || result.items.length) && (result.patient_version !== patient.version ||
        !result.projects.length || result.projects.some(id => !channelIds(mcs).includes(id)))) {
      panel.replaceChildren(readProblem("患者情報かMCSの部屋が変わりました。患者情報を更新してください。",
        null, () => showHcPatient(patient.patient_id, "edit", "organizations")));
      return;
    }
    const unlisted = result.projects.length ? "新しい候補はありません。所属と送信者IDを確認できた投稿者が対象です。" :
      "この患者の個人の部屋を確認できませんでした。MCSの対応付けと閲覧範囲を確認してください。";
    if (!result.items.length) {
      panel.replaceChildren(el("p", unlisted, "hc-quiet", {role: "status"}));
      toggle.focus();
      return;
    }
    const count = el("span", null, "hc-quiet", {role: "status"});
    const rows = el("ul", null, "professional-list"), more = el("button", "続きを表示", "text-button", {type: "button"});
    const render = () => {
      const key = directoryKey(search.value);
      const matches = result.items.filter(row => [row.name, row.organization, row.profession]
        .some(label => directoryKey(label).includes(key)));
      count.textContent = matches.length ? "候補 " + matches.length + "件" : "一致する候補はありません。";
      rows.replaceChildren();
      let start = 0;
      function next() {
        const chunk = matches.slice(start, start + 10);
        rows.append(...chunk.map(row => professionalEntry(patient, row, refresh)));
        start += chunk.length;
        more.hidden = start >= matches.length;
      }
      more.onclick = () => {const index = start; next(); rows.children[index]?.querySelector("button")?.focus();};
      next();
    };
    search.oninput = render;
    panel.replaceChildren(el("p", "MCSの投稿時の所属です。現在の関係を確認し、一人ずつ選んでください。", "hc-quiet"),
      el("label", null, "hc-field", search), count, rows, more);
    render();
    search.focus();
  }
  toggle.onclick = () => {
    panel.hidden = !panel.hidden;
    toggle.setAttribute("aria-expanded", String(!panel.hidden));
    toggle.textContent = panel.hidden ? "MCSの所属から選ぶ" : "候補を閉じる";
    if (panel.hidden) {turn++; search.value = ""; panel.replaceChildren();}
    else choose();
  };
  return {box, refresh, show(contacts) {
    box.hidden = !contacts.length && !canChoose;
    const entries = new Map(contacts.map(row => [row.professional_id, professionalEntry(patient, row, refresh)]));
    list.replaceChildren(...entries.values());
    return entries;
  }};
}

function organizationSection(patient, current, mcs, readPart = api, history = []) {
  const body = el("div", null, "hc-section-body organization-list", el("p", "関係機関を読み込んでいます…", "hc-quiet"));
  let turn = 0, links = null, professionals, review, patientRoom;
  function bindRoom() {
    professionals = professionalContacts(patient, mcs, current, reload);
    patientRoom = hc.enabled && mcs?.kind === "patient_room";
    review = patientRoom && mcs.project_id
      ? professionalReview(patient, mcs, current, professionals.refresh) : null;
  }
  bindRoom();
  const add = adder("＋ 関係機関を紐付け", () => organizationEditor(patient,
    {links: () => links, close: add.close, reload, current}));
  async function reload(fromProfessional = false) {
    const read = ++turn;
    review?.clear();
    add.button.disabled = true;
    const data = await readPart("hc/patient-organizations", {patient: patient.patient_id, professionals: 1}).catch(() => null);
    if (read !== turn || !current() || !professionals) return;
    links = data?.items || null;
    if (!links) {
      professionals.box.hidden = true;
      body.replaceChildren(readProblem("関係機関を読み込めませんでした。", null, reload));
      return;
    }
    add.button.disabled = false;
    const entries = professionals.show(data.professionals || []);
    const previousRoom = Array.isArray(history) && history.some(row => row.kind === "patient_room");
    const phones = hc.enabled && (patientRoom || previousRoom) ? [] : null;
    const today = siteToday(), sections = [];
    for (const state of ["現在", "開始予定", "終了"]) {
      const entries = links.filter(row => relationState(row, today) === state);
      if (state === "現在" && !entries.length) sections.push(el("p", "現在、紐付けられた関係機関はありません。", "hc-quiet"));
      if (state !== "終了") sections.push(...entries.map(row => relatedOrganization(patient, row, today, reload, phones)));
      else if (entries.length) {
        const history = el("details", null, "clinical-history", el("summary", `終了した関係（${entries.length}件）`));
        entries.sort((a, b) => b.ended_on.localeCompare(a.ended_on));
        history.append(...entries.map(row => relatedOrganization(patient, row, today, reload)));
        sections.push(history);
      }
    }
    body.replaceChildren(...sections);
    if (review) review.show(entries, phones);
    else if (phones) professionalPhoneWarnings(phones);
    if (!fromProfessional && read > 1 && add.area.hidden) add.button.focus();
    else add.area.querySelector('[name="relation"]')?.dispatchEvent(new Event("change"));
    return links;
  }
  reload();
  const section = card("関係機関", [add.area, ...(review ? [review.box] : []), body, professionals.box],
    {wide: true, actions: [add.button]});
  // Keep the manual editor and index target mounted across room changes.
  section.updateRoom = fresh => {
    turn++;
    review?.clear();
    review?.box.remove();
    professionals?.box.remove();
    review = professionals = null;
    if (!fresh) return;
    mcs = fresh.mcs;
    history = fresh.history;
    bindRoom();
    if (review) section.insertBefore(review.box, body);
    section.append(professionals.box);
    reload(true);
  };
  return section;
}

// The picker and the directory must not show contacts from another organization.
async function organizationContacts(org) {
  const result = await api("hc/organization", {id: org.organization_id, contacts_only: 1}).catch(() => null);
  const rows = result?.contacts;
  return Array.isArray(rows) && rows.every(row => row?.organization_id === org.organization_id &&
    Number.isSafeInteger(row?.contact_id) && row.contact_id > 0) ? rows : null;
}

// A directory entry may have been stored even if its response never reached this browser.
// A match is a choice, not proof of which user's request created the entry.
async function chooseSharedEntry(org, values, fields, active, linking) {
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
    description: linking ? "入力と同じ内容です。選ぶと紐付けの入力欄に戻ります。患者への紐付けは次に確認します。" :
      "入力と同じ内容です。選ぶと登録済みの連絡先を使い、一覧に戻ります。新たに登録することはありません。",
    accept: `この${label}を選ぶ`, collect: () => same.length === 1 ? same[0] : same.find(row => row[key] === Number(select.value)) ?? null});
  return record ? {record} : null;
}

// Register shared directory entries separately. Never create an organization as a side effect of linking a patient.
function directoryForm(directory, org, saved, {linking = false} = {}) {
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
        "事業所内で共有する連絡先に保存します。" +
        (linking ? "患者への紐付けは次の画面で確認します。" : "患者への紐付けは、患者の「登録内容」から行えます。"),
      accept: contact ? "担当者を登録" : "機関を登録"});
  };
  const form = recordForm(contact ? "organization-contact" : "organization", spec, null, saved,
    {fixed: contact ? {organization_id: org.organization_id} : {}, idField: contact ? "contact_id" : "organization_id",
      defaults: {facility_id: ""}, review, createLabel: "登録内容を確認",
      compare: (_, draft, active) => chooseSharedEntry(org, draft, details(draft), active, linking)});
  const input = key => form.querySelector(`[name="${key}"]`);
  const name = input("name");
  form.focusEntry = () => (contact ? name : input("facility_id")).focus();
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
  let pending = null, reading = 0;
  const {box, controls, message, submit} = recordActions("関係機関の紐付け", async () => {
    const read = ++reading;
    const latest = await reload();
    if (!current() || !form.isConnected || !latest || !pending || read !== reading) return;
    if (latest.some(row => Object.entries(pending).every(([key, value]) => row[key] === value))) {
      reset(); complete();
      showNotice("同じ内容の紐付けを台帳で確認しました。", "done");
    } else {
      const fresh = await api("hc/organizations", {picker: 1});
      if (!current() || !form.isConnected || !pending || read !== reading) return;
      if (!Array.isArray(fresh?.items) || !fresh.kinds || !fresh.relations || !Array.isArray(fresh.facilities)) {
        throw new Error("関係機関を読み込めませんでした。");
      }
      directory = fresh;
      search.value = "";
      filter("");
      controls.disabled = false;
      message.textContent = "同じ登録は見つかりません。期間とメモを残しました。機関と担当者を選び直してください。";
      message.focus();
    }
  });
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
  const selected = () => directory.items.find(entry => entry.organization_id === Number(org.value));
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
      location.textContent = !directory.items.length ? "登録済みの機関はありません。「機関を登録」から追加できます。" :
        org.options.length === 1 ? "該当する機関がありません。絞り込みを変えるか、機関を登録してください。" : "";
      return;
    }
    location.textContent = [identity(target), directory.kinds[target.kind], target.phone, target.address].filter(Boolean).join(" ／ ");
    contactsInfo.textContent = "担当者を読み込んでいます…";
    const rows = await organizationContacts(target);
    if (!current() || !form.isConnected || read !== turn) return;
    if (!rows) {
      contactsInfo.replaceChildren(readProblem("担当者を読み込めませんでした。", null, choose)); return;
    }
    renderContacts(rows);
  }
  function filter(id) {
    const query = directoryKey(search.value);
    const options = directory.items.filter(o => !query || [o.name, o.kana].some(key => directoryKey(key).includes(query)));
    org.replaceChildren(new Option(`機関を選んでください（${options.length}件）`, ""),
      ...options.map(o => new Option(`${identity(o)} ／ ${directory.kinds[o.kind]}`, String(o.organization_id))));
    const kept = id && options.some(entry => String(entry.organization_id) === id);
    org.value = kept ? id : "";
    if (!kept) choose();
  }
  for (const field of [relation, org, contact]) field.setAttribute("data-draft-change", "");
  org.onchange = choose; contact.onchange = contactHint;
  search.oninput = () => filter(org.value);
  filter("");
  const reset = guardForm(form, "関係機関の紐付け");
  bindEditorDraft(form, ["organizationLink", patient.patient_id, patient.version, "new",
    (links() || []).map(row => [row.link_id, row.version]), directory.items.map(row => [row.organization_id, row.version])]);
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
        const known = directory.items.find(o => o.organization_id === item.organization_id);
        if (known) Object.assign(known, item);
        else directory.items.push(item);
        if (item.facility_id) directory.facilities = directory.facilities.filter(f => f.facility_id !== item.facility_id);
        search.value = ""; filter(String(item.organization_id)); choose();
      }
      form.dispatchEvent(new Event("change")); close();
      showNotice((existing ? "登録済みの連絡先を選びました。" : "連絡先を登録しました。") + "続けて患者への紐付けを確認してください。", "done");
    }, {linking: true});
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
    const versions = {organization_version: target.version ?? null, contact_version: person?.version ?? null};
    submit(async () => {
      const latest = await reload();
      if (!latest) return {notice: "登録済みの期間を確認できませんでした。入力は残っています。もう一度お試しください。"};
      const overlap = overlappingRelation(latest, values);
      if (overlap) return {notice: relationConflict(overlap) + "開始日か終了日を変更してください。"};
      pending = values;
      return {op: "patient-organization.link", body: {values: {...values, ...versions}}, clearDraft: () => {reset(); complete();},
        verify: ({record}) => Number.isSafeInteger(record?.link_id) && record.link_id > 0 && record.version === 1 &&
          ["patient_id", "organization_id", "contact_id", "relation", "started_on", "ended_on"].every(key => record[key] === values[key]),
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

function organizationEditForm(directory, org, saved) {
  const form = el("form", null, "hc-form organization-edit-form");
  const clearDraft = guardForm(form, "関係機関の編集");
  bindEditorDraft(form, ["organizationEdit", org.organization_id, org.version]);
  const problems = formProblems(form);
  const actions = recordActions("関係機関の変更", () => leaveEditors(form, saved));
  const spec = [
    ["name", "機関名（必須）"], ["kana", "ふりがな"],
    ["kind", "種類（必須）", "select", {"": "選択してください", ...directory.kinds}],
    ["phone", "代表電話", "tel"], ["fax", "FAX", "tel"],
    ["address", "所在地"], ["note", "備考", "textarea"],
    ["active", "有効（外すと新規紐付けの候補から除外）", "checkbox", true],
  ];
  for (const item of spec) actions.controls.append(field(item, item[0] === "active" ? Boolean(org.active) : (org[item[0]] ?? ""), "organization-edit"));
  form.append(problems.summary, actions.box);
  const input = key => form.querySelector(`[name="${key}"]`);
  input("name").required = input("kind").required = true;
  input("name").maxLength = input("kana").maxLength = 100;
  input("phone").maxLength = input("fax").maxLength = 20;
  input("address").maxLength = 200;
  input("note").maxLength = 500;
  actions.controls.append(el("button", "変更内容を確認", "button button-primary", {type: "submit"}));
  clearDraft();
  form.onsubmit = event => {
    event.preventDefault();
    problems.clear();
    if (!form.reportValidity()) return;
    const values = {
      name: input("name").value.trim(),
      kana: input("kana").value.trim(),
      kind: input("kind").value,
      phone: input("phone").value.trim(),
      fax: input("fax").value.trim(),
      address: input("address").value.trim(),
      note: input("note").value.trim(),
      active: Boolean(input("active").checked),
    };
    actions.submit({
      op: "organization.update",
      body: {id: org.organization_id, expected_version: org.version, values},
      review: {
        title: "関係機関の変更を確認",
        fields: [
          ["事業所ID", String(org.organization_id)],
          ["機関名", values.name],
          ["ふりがな", values.kana || "未登録"],
          ["種類", directory.kinds[values.kind] || values.kind],
          ["代表電話", values.phone || "未登録"],
          ["FAX", values.fax || "未登録"],
          ["所在地", values.address || "未登録"],
          ["状態", values.active ? "有効" : "無効"],
        ],
        description: values.active ? "事業所内で共有する関係機関の情報を更新します。" :
          "無効にすると新しい患者への紐付け候補に出なくなります。既存の紐付け記録は残ります。",
        accept: "変更を保存",
      },
      clearDraft,
      saved: `${values.name}を更新しました。`,
    });
  };
  return form;
}

function organizationContactEditForm(org, contact, saved) {
  const form = el("form", null, "hc-form organization-contact-edit");
  const clearDraft = guardForm(form, "担当者の編集");
  bindEditorDraft(form, ["organizationContactEdit", org.organization_id, org.version, contact.contact_id, contact.version]);
  const actions = recordActions("担当者の変更", () => leaveEditors(form, saved));
  const spec = [
    ["name", "担当者名"], ["role", "職種・窓口"], ["phone", "電話", "tel"],
    ["hours", "連絡できる時間帯"], ["note", "備考", "textarea"],
  ];
  for (const item of spec) actions.controls.append(field(item, contact[item[0]] ?? "", "organization-contact-edit"));
  form.append(actions.box);
  const input = key => form.querySelector(`[name="${key}"]`);
  input("name").maxLength = input("role").maxLength = input("hours").maxLength = 60;
  input("phone").maxLength = 20;
  input("note").maxLength = 200;
  const checkAny = () => input("name").setCustomValidity(
    ["name", "role", "phone", "hours"].some(k => input(k).value.trim()) ? "" : "担当者名・職種・電話・時間帯のいずれかを入力してください。"
  );
  form.addEventListener("input", checkAny);
  checkAny();
  actions.controls.append(el("button", "変更内容を確認", "button button-primary", {type: "submit"}));
  clearDraft();
  form.onsubmit = event => {
    event.preventDefault();
    checkAny();
    if (!form.reportValidity()) return;
    const values = {
      name: input("name").value.trim(),
      role: input("role").value.trim(),
      phone: input("phone").value.trim(),
      hours: input("hours").value.trim(),
      note: input("note").value.trim(),
    };
    actions.submit({
      op: "organization-contact.update",
      body: {id: contact.contact_id, expected_version: contact.version, values},
      review: {
        title: "担当者の変更を確認",
        fields: [
          ["機関", `${org.name}（事業所ID ${org.organization_id}）`],
          ["担当者", values.name || "未登録"],
          ["職種・窓口", values.role || "未登録"],
          ["電話", values.phone || "未登録"],
          ["連絡できる時間帯", values.hours || "未登録"],
        ],
        description: "事業所内で共有する担当者情報を更新します。",
        accept: "変更を保存",
      },
      clearDraft,
      saved: "担当者情報を更新しました。",
    });
  };
  return form;
}

function organizationDirectoryEntry(org, directory, reload) {
  const entry = el("details", null, "card staff-entry organization-dir-entry");
  const name = el("span", null, "staff-name",
    el("strong", org.name), el("span", `事業所ID ${org.organization_id}`, "hc-quiet"));
  if (org.kana) name.append(el("span", org.kana, "staff-kana"));
  const badges = el("span", null, "chips",
    chip(directory.kinds[org.kind] || org.kind),
    org.active ? chip("有効", "done") : chip("無効", "muted"));
  const summary = el("summary", null, "staff-heading", name,
    el("span", org.phone || "電話未登録", "staff-roles"), badges);
  const inner = el("div", null, "staff-inner");
  entry.append(summary, inner);
  let loaded = false;
  const contactsBox = el("div", null, "organization-dir-contacts");
  function loadDetails() {
    const info = kv([
      ["種類", directory.kinds[org.kind] || org.kind],
      ["代表電話", org.phone || "未登録"],
      ["FAX", org.fax || "未登録"],
      ["所在地", org.address || "未登録"],
      ["備考", org.note || "なし"],
    ]);
    const edit = adder("機関情報を編集", () => organizationEditForm(directory, org, reload));
    const toggleWrap = recordActions(org.active ? "機関の無効化" : "機関の有効化", reload);
    const toggleBtn = el("button", org.active ? "無効にする" : "有効に戻す", "text-button", {type: "button"});
    toggleBtn.onclick = () => toggleWrap.submit({
      op: "organization.update",
      body: {id: org.organization_id, expected_version: org.version, values: {active: !org.active}},
      review: {
        title: org.active ? "この関係機関を無効にしますか" : "この関係機関を有効に戻しますか",
        fields: [["機関", `${org.name}（事業所ID ${org.organization_id}）`], ["種類", directory.kinds[org.kind] || org.kind]],
        description: org.active ? "無効にすると新しい患者への紐付け候補に出なくなります。既存の紐付け記録は残ります。" :
          "有効に戻すと、患者への紐付け候補として再び選べるようになります。",
        accept: org.active ? "無効にする" : "有効に戻す",
      },
      saved: org.active ? `${org.name}を無効にしました。` : `${org.name}を有効に戻しました。`,
    });
    toggleWrap.controls.append(toggleBtn);
    inner.append(info, el("div", null, "staff-tools", edit.button, toggleWrap.box), edit.area, contactsBox);
    loadContacts();
  }
  async function loadContacts() {
    if (preserveEditors(contactsBox, loadContacts, "担当者一覧")) return;
    contactsBox.replaceChildren(el("p", "担当者を読み込んでいます…", "hc-quiet"));
    const contacts = await organizationContacts(org);
    if (!entry.isConnected) return;
    if (!contacts) {
      contactsBox.replaceChildren(readProblem("担当者を読み込めませんでした。", null, loadContacts));
      return;
    }
    const heading = el("h4", `担当者（${contacts.length}件）`);
    const addContact = adder("＋ 担当者を登録", () => directoryForm(directory, org, loadContacts));
    const list = el("ul", null, "staff-assignments-list");
    for (const c of contacts) {
      const cEdit = adder("編集", () => organizationContactEditForm(org, c, loadContacts));
      list.append(el("li", null, "",
        el("strong", orgContactName(c)),
        el("span", [c.phone, c.hours].filter(Boolean).join(" ／ ") || "連絡先未登録", "hc-quiet"),
        cEdit.button, cEdit.area));
    }
    contactsBox.replaceChildren(heading, contacts.length ? list : el("p", "登録済みの担当者はありません。", "hc-quiet"),
      addContact.button, addContact.area);
  }
  entry.ontoggle = () => {
    if (entry.open && !loaded) {loaded = true; loadDetails();}
  };
  return entry;
}

async function renderOrganizationDirectory(root, current, state = {}, revealId = null, linked = false, retry = false) {
  const origin = document.activeElement, scope = careScopeGuard(), recovery = connection.recovery;
  // Headers can report the first outage long before its error body arrives.
  const firstOutage = connection.outages + (connection.lost || retry ? 0 : 1);
  const request = globalThis.AbortController ? new AbortController() : null;
  const watch = () => watchActionFocus(document.activeElement, {reading: true, owner: root});
  let follow = (linked || retry) && watch();
  const loading = el("p", "関係機関を読み込んでいます…", "hc-quiet", {role: "status"});
  if (follow) loading.dataset.keepSnapshot = "1";
  root.replaceChildren(loading);
  // The URL names only the staff section. Both retry buttons belong to this mounted panel.
  let selected = revealId, failedDuring = null, confirming = false;
  const live = () => root.isConnected && current() && root.retryDirectory === retryDirectory;
  const here = () => hc.mode === "office" && hc.officeSection === "staff" &&
    hashParams().toString() === currentScreenHash().toString();
  async function retryDirectory(connected = () => true) {
    if (confirming || !live() || !connected() || !here()) return;
    if (root.firstChild === loading && retry) {
      // A second retry is the same intent. Keep its focus without starting a second read.
      follow(); follow = watch();
      return;
    }
    if (connection.outages > firstOutage || (failedDuring && failedDuring !== connection.recovery)) selected = null;
    const id = selected, valid = careScopeGuard();
    const stillHere = () => connected() && live() && here() && valid() && selected === id;
    confirming = true;
    try {
      await leaveEditors(root, () => {
        if (!scope()) return setScreen("office", {section: "staff"});
        // The band may already offer a retry while the initial response body is pending.
        if (root.firstChild === loading) {
          if (follow) follow();
          request?.abort();
        }
        return renderOrganizationDirectory(root, current, state, id, linked, true);
      }, {current: stillHere, reloading: true});
    } finally {confirming = false;}
  }
  root.retryDirectory = retryDirectory;
  const data = await api("hc/organizations", {picker: 1, inactive: 1}, {signal: request?.signal}).catch(() => null);
  const followLink = follow && follow();
  if (!live() || root.firstChild !== loading) return;
  const loaded = Array.isArray(data?.items) && data.kinds && Array.isArray(data.facilities);
  // Keep the target on another failed read in the same outage, never across a later outage.
  if (connection.outages > firstOutage) selected = revealId = null;
  const restore = follow ? followLink && !connection.newer && connection.outages <= firstOutage && (!retry ||
    (here() && recovery === connection.recovery && (!loaded || !connection.lost))) :
    revealId && (origin === document.body || !origin?.isConnected) && document.activeElement === document.body;
  if (retry && !restore) selected = revealId = null;
  if (!scope() || !loaded) {
    failedDuring = connection.recovery;
    const problem = readProblem(scope() ? "関係機関の一覧を読み込めませんでした。" :
      "操作者か表示範囲が変わりました。職員画面で関係機関を選び直してください。");
    const button = el("button", scope() ? "関係機関を更新する" : "職員画面を開く", "text-button");
    bindReadButton(button, () => retryDirectory(), live);
    problem.append(button);
    root.replaceChildren(problem);
    if (scope() && restore) button.focus();
    return;
  }
  const reload = id => {
    if (!current() || !root.isConnected) return;
    if (!preserveEditors(root, () => reload(id), "関係機関一覧")) return renderOrganizationDirectory(root, current, state, id);
  };
  const search = el("input", null, "", {type: "search", autocomplete: "off", placeholder: "機関名・ふりがな・電話・所在地・事業所ID",
    "aria-label": "関係機関を探す"});
  const kindFilter = pickList([["all", "すべての種類"], ...Object.entries(data.kinds)]);
  search.value = state.query || "";
  kindFilter.value = Object.hasOwn(data.kinds, state.kind) ? state.kind : "all";
  kindFilter.setAttribute("aria-label", "種類で絞り込み");
  const statusFilter = pickList([["active", "有効のみ"], ["all", "すべて"], ["inactive", "無効のみ"]]);
  statusFilter.value = state.status || "active";
  statusFilter.setAttribute("aria-label", "状態で絞り込み");
  const add = sectionAdder("＋ 機関を登録", saved => directoryForm(data, null, saved), record => reload(record.organization_id));
  const tools = el("div", null, "staff-tools", search, kindFilter, statusFilter, add.button);
  const list = el("div", null, "staff-rows");
  let reveal;
  const rows = data.items.map(org => {
    const card = organizationDirectoryEntry(org, data, () => reload(org.organization_id));
    if (org.organization_id === revealId) reveal = card;
    list.append(card);
    const matches = () => (kindFilter.value === "all" || org.kind === kindFilter.value) &&
      (statusFilter.value === "all" || (statusFilter.value === "active" && org.active) || (statusFilter.value === "inactive" && !org.active));
    return {card, matches, key: directoryKey(`${org.name} ${org.kana || ""} ${org.phone || ""} ${org.address || ""} ${org.organization_id}`)};
  });
  const results = directoryResults(search, [[kindFilter, "all"], [statusFilter, "active"]], rows, {
    label: "関係機関", unit: "件", reveal, sync() {
      state.query = search.value; state.kind = kindFilter.value; state.status = statusFilter.value;
      selected = null;
    },
  });
  root.replaceChildren(tools, add.area, results, list);
  if (linked && reveal) {
    reveal.open = true;
    selected = revealId;
    list.addEventListener("toggle", event => {
      const card = event.target;
      if (card.parentNode === list && (card === reveal ? !card.open : card.open)) selected = null;
    }, true);
  } else if (linked && revealId && !reveal) {
    results.prepend(el("p", "選んだ関係機関が一覧に見つかりません。検索条件を確認してください。", "hc-quiet", {role: "status"}));
  }
  if (restore) {
    const target = reveal?.querySelector("summary") || search;
    target.focus({preventScroll: true}); target.scrollIntoView({block: linked ? "center" : "nearest"});
  }
}
