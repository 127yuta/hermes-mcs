"use strict";
// The patient register: key persons, the index of its sections and the comparison before a stale save. Opened from homecare.js.
// ---------- キーパーソン ----------
// The active key persons in contact order; the ledger keeps ended rows but the screens order by actives.
function keypersonEntries(patient) {
  return (patient.keypersons || []).filter(row => row.active).sort((a, b) => a.contact_order - b.contact_order);
}
function keypersonNode(row) {
  return withPhone(personText(row.name, row.relation) || "キーパーソン（氏名未登録）", row.phone);
}
// The first person is the contact; when there are several, opening the entry lists everyone in order.
function keypersonContact(patient) {
  const entries = keypersonEntries(patient);
  if (!entries.length) return null;
  if (entries.length === 1) return keypersonNode(entries[0]);
  const detail = el("details", null, "hc-keypersons"), summary = el("summary");
  summary.append(keypersonNode(entries[0]));
  detail.append(summary);
  entries.forEach((row, index) => {
    const line = el("p", null, "hc-keyperson-line");
    line.append(el("span", `${index + 1}番 `, "hc-quiet"), keypersonNode(row));
    const roles = (row.roles || []).map(code => KEYPERSON_ROLES[code] || code);
    if (roles.length) line.append(el("span", `（${roles.join("・")}）`, "hc-quiet"));
    detail.append(line);
  });
  return detail;
}
// Rows you can add to inside the patient registration form; collect() reads the filled rows in order.
// Inputs are prefixed so they never collide with the patient's own fields.
function keypersonsEditor() {
  const box = el("fieldset", null, "hc-group hc-keyperson-editor"), grid = el("div");
  const add = el("button", null, "button", {type: "button"}, icon("plus"), el("span", "キーパーソンを追加"));
  const hint = el("p", null, "hc-quiet", {role: "status"});
  box.append(el("legend", "キーパーソン"), hint, grid, add,
    actionHelp("キーパーソン", "連絡する順に追加します。優先連絡先に選ぶと、1番の人の電話番号を使います。"));
  let preferred = false, submitted = [];
  function renumber() {
    const rows = [...grid.children];
    rows.forEach((line, index) => {
      line.firstChild.textContent = `連絡順　${index + 1}番`;
      const drop = line.querySelector("button"), first = preferred && index === 0;
      drop.setAttribute("aria-label", `キーパーソン${index + 1}番を外す`);
      drop.disabled = first && rows.length === 1;
      requiredField(line.querySelector('[name="kp-phone"]'), first);
    });
    add.disabled = rows.length >= 10;
    hint.textContent = (preferred ? "1番の人の氏名と電話番号が必要です。" : "")
      + (add.disabled ? "登録できるのは10人までです。" : "");
  }
  function addRow(focus) {
    if (add.disabled) return;
    const line = el("fieldset", null, "hc-keyperson-row hc-group-fields", el("legend"));
    for (const item of KEYPERSON_FORM) {
      const node = field(item, null, "keyperson");
      if (item[2] !== "keyperson-roles") node.querySelector("input").name = `kp-${item[0]}`;
      line.append(node);
    }
    const drop = el("button", "この人を外す", "text-button", {type: "button"});
    drop.onclick = () => {
      const next = line.nextElementSibling;
      line.remove(); renumber();
      box.dispatchEvent(new Event("change", {bubbles: true}));
      (next?.querySelector('[name="kp-name"]') || add).focus();
    };
    line.append(drop); grid.append(line); renumber();
    if (focus) line.querySelector('[name="kp-name"]').focus();
  }
  add.onclick = () => addRow(true);
  function prefer(enabled) {
    preferred = enabled;
    if (preferred && !grid.firstChild) addRow(false);
    else renumber();
  }
  function collect(form, values) {
    const issues = [], entries = [];
    submitted = [];
    for (const line of grid.children) {
      const entry = formValues(line, KEYPERSON_FORM, "kp-");
      const hasValue = Object.values(entry).some(value => Array.isArray(value) ? value.length : value.trim());
      if (!hasValue && !preferred && grid.children.length === 1) continue;
      entries.push(entry); submitted.push(line);
      const prefix = `キーパーソン${entries.length}番　`;
      if (!entry.name.trim()) issues.push({prefix, input: line.querySelector('[name="kp-name"]'), text: "氏名を入力してください。"});
      if (preferred && entries.length === 1 && !entry.phone.trim()) {
        issues.push({prefix, input: line.querySelector('[name="kp-phone"]'), text: "優先連絡先の電話番号を入力してください。"});
      }
    }
    if (entries.length) values.keypersons = entries;
    return issues;
  }
  return {node: box, collect, prefer, row: index => submitted[index - 1]};
}
// One patient's key persons on the ledger tab: add rows, edit, reorder by one step, deactivate. No row is deleted.
function contactLabel(row, position = null) {
  if (!row) return "登録なし";
  const name = personText(row.name, row.relation) || "氏名未登録";
  return el("span", null, "review-contact", el("span", position ? `${position}番　${name}` : name),
    el("bdi", row.phone || "電話未登録"));
}
function contactChange(patient, entries, index, shift) {
  const row = entries[index], next = [...entries];
  const remove = !shift;
  if (remove) next.splice(index, 1);
  else [next[index], next[index + shift]] = [next[index + shift], next[index]];
  const preferred = patient.preferred_contact === "keyperson";
  const fields = [patientRef(patient)];
  if (index || !remove) fields.push(["対象", contactLabel(row, index + 1)]);
  if (entries[0] !== next[0]) {
    if (preferred && !/[0-9０-９]/.test(next[0]?.phone || "")) {
      return {notice: next.length ? "1番の人に電話番号が必要です。先に繰り上がる人の電話番号を登録してください。" :
        "この人が優先連絡先です。電話番号のある人を追加するか、基本情報で優先連絡先を変更してください。"};
    }
    fields.push(["現在の1番", contactLabel(entries[0])], ["変更後の1番", contactLabel(next[0])]);
  } else fields.push(["変更後の1番", contactLabel(next[0])]);
  if (!remove) fields.push(["変更後の順番", el("ol", null, "review-contacts",
    next.map((item, i) => el("li", null, "", contactLabel(item, i + 1))))]);
  const impact = preferred && entries[0] !== next[0] ? "1番の人が優先連絡先になります。" : "";
  const expected_contacts = {preferred: patient.preferred_contact, order: entries.map(item => [item.keyperson_id, item.version])};
  return {
    op: remove ? "keyperson.deactivate" : "keyperson.reorder",
    body: remove ? {id: row.keyperson_id, expected_version: row.version, expected_contacts} :
      {patient: patient.patient_id, keypersons: next.map(item => item.keyperson_id), expected_contacts},
    review: {title: remove ? "キーパーソンの登録を終了しますか" : "連絡する順番を変えますか", fields,
      description: impact + (remove ? "連絡先の一覧から外れます。記録は残ります。" : ""), accept: remove ? "登録を終了" : "順番を変更"},
    saved: remove ? "キーパーソンの登録を終了しました。" : "連絡する順番を変更しました。",
  };
}
function renderKeypersons(patient, contacts, reload) {
  const entries = keypersonEntries({keypersons: contacts}), ended = contacts.filter(row => !row.active);
  const rows = entries.map((row, index) => {
    const title = el("h4", null, "", chip(`${index + 1}番`, index ? "muted" : "info"), keypersonNode(row));
    const item = el("article", null, index ? "contact-entry" : "contact-entry contact-first", title);
    const roles = (row.roles || []).map(code => KEYPERSON_ROLES[code] || code);
    if (roles.length) item.append(el("p", roles.join("・"), "hc-quiet"));
    if (row.note) item.append(el("p", row.note, "hc-note"));
    const edit = adder("編集", () => {
      const form = recordForm("keyperson", KEYPERSON_FORM, row, reload);
      if (!index) requiredField(form.querySelector('[name="phone"]'), patient.preferred_contact === "keyperson");
      return form;
    });
    const actions = recordActions(`${index + 1}番の連絡先の操作`, reload);
    const change = (amount, text) => {
      const btn = el("button", text, "text-button", {type: "button"});
      btn.onclick = () => actions.submit(() => contactChange(patient, entries, index, amount));
      actions.controls.append(btn);
    };
    actions.controls.append(edit.button);
    if (index) change(-1, "1つ前へ");
    if (index < entries.length - 1) change(1, "1つ後へ");
    change(0, "登録を終了");
    item.append(actions.box, edit.area);
    return item;
  });
  if (!entries.length) rows.push(el("p", "現在のキーパーソンは未登録です。", "hc-quiet"));
  if (entries.length === 10) rows.push(el("p", "登録上限の10人に達しました。", "hc-quiet"));
  if (ended.length) rows.push(el("details", null, "clinical-history", el("summary", `登録を終了した人　${ended.length}人`),
    ended.map(row => el("p", personText(row.name, row.relation) || "氏名未登録"))));
  return rows;
}
function keypersonSection(patient, current) {
  return patientRecordSection(patient, current, {key: "keypersons", title: "キーパーソン", label: "＋ キーパーソンを登録する",
    render: renderKeypersons, limit: entries => entries.filter(row => row.active).length >= 10,
    sync: (saved, latest) => {saved.preferred_contact = latest.preferred_contact;},
    makeForm: saved => recordForm("keyperson", KEYPERSON_FORM, null, saved, {fixed: {patient_id: patient.patient_id}})});
}

// ---------- 患者情報を編集 ----------
// Keep the open work form mounted when the remaining sections are first loaded.
function focusRegisterSection(section, target = section?.querySelector("h3")) {
  if (!target) return;
  if (target.tabIndex < 0) target.tabIndex = -1;
  target.focus({preventScroll: true});
  target.scrollIntoView({block: "start"});
  // Sections above this one finish reading independently. Keep the chosen
  // heading or record in view only until the reader interacts or leaves the register.
  if (!globalThis.AbortController) return;
  const register = target.closest(".hc-register, .hc-sheet");
  if (!register) return;
  const top = target.getBoundingClientRect().top;
  const changes = new AbortController();
  target.registerFocus = changes.signal;
  const stop = () => {observer?.disconnect(); changes.abort();};
  const observer = globalThis.ResizeObserver && new ResizeObserver(() => {
    if (!target.isConnected || document.activeElement !== target) return stop();
    if (Math.abs(target.getBoundingClientRect().top - top) > 1) target.scrollIntoView({block: "start"});
  });
  const options = {signal: changes.signal, capture: true, passive: true};
  for (const event of ["pointerdown", "touchstart", "wheel", "keydown", "visibilitychange"]) {
    document.addEventListener(event, stop, options);
  }
  target.addEventListener("blur", stop, options);
  observer?.observe(register);
}
function registerIndex(groups, workSection = "", prepare = null, subject = "登録内容") {
  const page = el("div", null, "hc-register");
  const focused = workSection && groups.flatMap(([, entries]) => entries)
    .find(section => section.dataset.registerSection === workSection);
  const others = [];
  const problem = el("p", null, "state-note", {role: "alert", hidden: true});
  let opening = false;
  const revealAll = async target => {
    if (opening) return;
    let focus = true;
    if (prepare) {
      const finish = watchActionFocus(document.activeElement, {reading: true});
      opening = true;
      expand.disabled = true;
      try {
        if (!await prepare()) return;
        prepare = null;
      } catch (error) {
        if (page.isConnected && error.name !== "AbortError") {
          problem.textContent = error.message || "登録内容を読み込めませんでした。もう一度お試しください。";
          problem.hidden = false;
        }
        return;
      } finally {
        focus = finish();
        opening = false;
        expand.disabled = false;
      }
    }
    for (const entry of others) {
      const card = entry.firstElementChild;
      if (card?.registerExpand) {
        card.before(card.registerExpand());
        card.remove();
      }
      entry.hidden = false;
    }
    problem.remove();
    expand.remove();
    if (focus) focusRegisterSection(target.firstElementChild);
  };
  const expand = el("button", "すべての登録内容を表示", "button register-expand", {type: "button", onclick: () => {
    revealAll(focused.parentNode);
  }});
  const menu = el("details", null, "ledger-index");
  const rows = el("nav", null, "ledger-links", {"aria-label": subject + "の目次"});
  const toggle = el("summary", null, "", icon("list"), el("span", subject + "の目次"));
  menu.append(toggle, rows); page.append(menu);
  let size = 0;
  const returnToIndex = () => {
    menu.open = true;
    toggle.focus({preventScroll: true});
    toggle.scrollIntoView({block: "start"});
  };
  menu.ontoggle = () => {
    if (menu.open) toggle.scrollIntoView({block: "start"});
  };
  menu.onkeydown = event => {
    if (event.key === "Escape" && menu.open) {
      event.preventDefault(); event.stopPropagation(); menu.open = false; toggle.focus();
    }
  };
  for (const [title, entries] of groups) {
    if (!entries.length) continue;
    const links = el("div", null, "ledger-group", el("strong", title));
    for (const section of entries) {
      const label = section.querySelector("h3").textContent.replace(/（.*）$/, "");
      const button = el("button", label, "ledger-link", {type: "button"});
      button.onclick = () => {
        menu.open = false;
        if (focused && section !== focused) return revealAll(entry);
        focusRegisterSection(section);
      };
      links.append(button);
      const back = el("button", null, "ledger-back text-button", {type: "button", "aria-label": `${label}から目次に戻る`},
        icon("list"), el("span", "目次"));
      back.onclick = returnToIndex;
      const entry = el("div", null, "ledger-section", section, size ? back : null);
      if (focused && section !== focused) {
        entry.hidden = true;
        others.push(entry);
      }
      page.append(entry); size++;
    }
    rows.append(links);
  }
  toggle.append(el("span", `${size}項目`, "ledger-size"), icon("chevron"));
  if (focused) page.append(problem, expand);
  return page;
}
// Compare only the scalar fields shown in 基本情報. Related sections have their own versions and drafts.
const CARE_DATES = ["care_started_on", "care_ended_on"], NULLABLE_PATIENT_FIELDS = ["birth_date", "sex", ...CARE_DATES];
function patientFields(row) {
  if (!row?.name || typeof row.name !== "string" || !row.name.trim()) return null;
  const values = {};
  for (const [key, , type, options] of PATIENT_FORM) {
    const value = row[key] === null && NULLABLE_PATIENT_FIELDS.includes(key) || row[key] === undefined && CARE_DATES.includes(key) ? "" : row[key];
    if (typeof value !== "string" || (type === "select" && !Object.hasOwn(options, value))) return null;
    values[key] = value.replace(/\r\n?/g, "\n");
  }
  return values;
}

function patientDifferences(before, saved, draft, spec = PATIENT_FORM) {
  const node = el("div", null, "patient-differences"), values = {...saved}, choices = [];
  for (const [key, label, type, options] of spec) {
    const keys = Array.isArray(key) ? key : [key];
    const read = row => Array.isArray(key) ? keys.map(field => row[field]) : row[key];
    const patch = row => Object.fromEntries(keys.map(field => [field, row[field]]));
    const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
    if (same(read(draft), read(saved))) continue;
    const show = value => {
      if (!value || Array.isArray(value) && !value.length) return "（空欄）";
      if (typeof type === "function") return type(value);
      if (type === "multi") return value.map(code => options[code]).join("・");
      return type === "select" ? options[value] : value;
    };
    const local = !same(read(draft), read(before)), remote = !same(read(saved), read(before));
    const item = el("fieldset", null, "patient-difference", el("legend", label.replace(/（必須）$/, "")));
    if (local && remote) {
      item.firstChild.textContent += "（選択必須）";
      // A change on both devices has no default. Selecting a label chooses the whole value, including a deletion.
      const group = el("div", null, "difference-choices");
      for (const [source, title, row] of [["saved", "保存済み", saved], ["draft", "この画面の入力", draft]]) {
        const radio = el("input", null, "", {type: "radio", name: `compare-${keys[0]}`, value: source, required: true});
        choices.push({radio, patch: patch(row)});
        group.append(el("label", null, "", radio, el("span", null, "", el("strong", title), el("span", show(read(row))))));
      }
      item.append(group);
    } else {
      if (local) Object.assign(values, patch(draft));
      item.append(el("strong", local ? "入力を残す" : "保存済みの内容に更新"), el("span", show(read(values))));
    }
    node.append(item);
  }
  return {node, values, choices};
}

async function compareBasicInfo(record, draft, active) {
  const id = record.patient_id, before = patientFields(record);
  if (!active() || !scopeAllowsPatient(id)) return null;
  const {patient} = await api("hc/patient", {patient: id});
  if (!active() || !scopeAllowsPatient(id)) return null;
  const saved = patient && patientFields(patient);
  if (!before || !saved || patient.patient_id !== id || !Number.isSafeInteger(patient.version)
      || patient.version < record.version || (patient.version === record.version && JSON.stringify(before) !== JSON.stringify(saved))) {
    throw new Error("invalid patient version");
  }
  const values = await confirmPatientDifferences(record, patientDifferences(before, saved, draft), "基本情報");
  if (!values || !active() || !scopeAllowsPatient(id)) return null;
  return {record: {...saved, ...Object.fromEntries(NULLABLE_PATIENT_FIELDS.map(key => [key, saved[key] || null])), patient_id: id, version: patient.version}, saved, values};
}

async function confirmPatientDifferences(record, {node, values, choices}, title) {
  const changed = node.children.length > 0;
  const description = changed ? (choices.length ? `両方で変更した${choices.length / 2}項目は、使う内容を選んでください。` : "") +
    "入力欄に反映したあと、「保存」を押すまで記録は変わりません。" :
    `${title}は最新の記録と同じです。もう一度保存する必要はありません。`;
  const accepted = await reviewAction({title: changed ? `${title}の違いを確認` : "保存済みの内容と一致しました",
    fields: [patientRef(record)], description, controls: changed ? [node] : [], accept: changed ? "入力欄に反映" : "確認しました",
    collect: () => {
      if (choices.some(({radio}) => !radio.validity.valid)) return null;
      for (const {radio, patch} of choices) if (radio.checked) Object.assign(values, patch);
      return true;
    }});
  return accepted ? values : null;
}

// Only the exact first page can use the response prepared for this render. Pagination,
// edits and retries always read again. No patient data is held across screen changes.
function registerReader(pages) {
  const initial = new Map(Object.entries(pages || {}).map(([route, page]) => ["hc/" + route, page]));
  return (route, values = {}) => {
    const page = initial.get(route);
    initial.delete(route);
    const fields = Object.entries(values).filter(([, value]) => value != null && value !== "");
    if (page?.params && page.data && Object.keys(page.params).length === fields.length &&
        fields.every(([key, value]) => page.params[key] === String(value))) return Promise.resolve(page.data);
    return api(route, values);
  };
}

// A work shortcut mounts the register once so the open draft survives expansion.
// Hidden sections share one later response and never refill the active work pages.
function registerReads(patientId, data, current) {
  const work = registerReader(data.register);
  if (data.register_focus !== "work") return {work, read: work};
  const version = data.patient.version, room = data.history?.[0]?.link_id, scope = careRangeGuard();
  let release, opening;
  const ready = new Promise(resolve => {release = resolve;});
  const live = () => current() && scope() && hc.patient === patientId;
  async function load(apply) {
    if (!live()) return false;
    const actor = hc.actor, readerScope = careOperatorReadGuard();
    const params = {patient: patientId, register: "1", register_focus: "rest"};
    if (data.register_entry) params.register_entry = data.register_entry;
    if (actor != null) params.actor = actor;
    const fresh = await patientApi("hc/patient", params, current.signal);
    if (!live()) return false;
    if (!readerScope() || !fresh?.register || fresh.clinical_restricted || fresh.patient?.patient_id !== patientId ||
        fresh.patient.version !== version || fresh.history?.[0]?.link_id !== room ||
        JSON.stringify(fresh.mcs) !== JSON.stringify(data.mcs)) {
      throw new Error("患者情報が変わりました。入力内容を確認してから患者情報を更新してください。");
    }
    apply?.(fresh);
    // A section missing from this bundle may still be awaiting its own first page after the operator changes.
    read.initialScope = readerScope;
    delete read.deferRefresh;
    release(registerReader(fresh.register));
    return true;
  }
  // Check the section's owner at consumption time, before taking a one-use page.
  const read = (...args) => read.ifCurrent(null, ...args);
  read.ifCurrent = (valid, ...args) => ready.then(reader => {
    if (!live() || valid && !valid()) throw new DOMException("Patient or reader changed", "AbortError");
    return reader(...args);
  });
  // Initial reads survive a failed expansion. A refresh belongs only to the attempt
  // already in flight: a later retry will itself include the change.
  read.deferRefresh = (initial, refresh) => {
    if (!opening) return initial;
    return opening.then(opened => opened && live() && refresh(), () => false);
  };
  async function prepare(apply) {
    opening = load(apply);
    try {return await opening;}
    finally {opening = null;}
  }
  return {work, read, prepare};
}

function patientAbsenceSection(patientId, data, current, refreshVisits) {
  let refresh, generation = 0;
  const section = registerSection("入院・外泊・休止", (box, reload, initial) => {
    const turn = ++generation;
    refresh = reload;
    return patientAbsences(box, patientId, reload, () => current() && turn === generation, initial ? data : null, refreshVisits);
  }, canWriteNonclinical() ? {label: "＋ 不在期間を登録する", form: added => absenceForm(patientId, added)} : null);
  return {section, reloadAbsences: () => refresh?.()};
}

function registerCore(patientId, data, current, readPart, sections) {
  // Saving the basic form refreshes only the heading and the list, so open visit or prescription forms keep their input.
  const basic = card("基本情報", [recordForm("patient", PATIENT_FORM, data.patient, async saved => {
    if (!current()) return;
    await loadHcPatients();
    if (current()) {
      Object.assign(data.patient, saved);
      const first = keypersonBody.querySelector('.contact-first [name="phone"]');
      if (first) requiredField(first, saved.preferred_contact === "keyperson");
      patientHeading(saved, "edit", data.mcs.project_id);
    }
  }, {groups: PATIENT_GROUPS, compare: (record, draft, active) =>
    compareBasicInfo(record, draft, () => current() && active())})], {wide: true});
  const team = relationshipSection("ケアチーム（この事業所の担当）", data, current, careTeam);
  const organizations = organizationSection(data.patient, current, data.mcs, readPart, data.history);
  const link = relationshipSection("MCS の患者", data, current, mcsLink, {linked: true, updateRoom: organizations.updateRoom});
  const received = sections.received ? receivedDocumentsSection(data.patient, current) : null;
  const communications = patientCommunications(data.patient, current);
  const visits = patientVisitSection(data.patient, current, "訪問", readPart);
  const reloadVisits = visits.reload;
  const {section: absences, reloadAbsences} = patientAbsenceSection(patientId, data, current, () => reloadVisits?.());
  const preferences = preferenceSection(data.patient, current, readPart);
  const externalVisits = externalVisitSection(data.patient, current, () => reloadVisits?.(), readPart);
  const meetings = meetingSection(data.patient, current, reloadAbsences, () => reloadVisits?.(), readPart);
  const seriesSec = registerSection("繰り返しの訪問", (box, reload) => patientSeries(box, data.patient, async () => {await reload(); await reloadVisits?.();}, current, readPart),
    {label: "＋ 繰り返しを作る", form: added => seriesForm(data.patient, async () => {await added(); await reloadVisits?.();})});
  // A module that shows the insurance periods in its own card keeps the only entry to them.
  const coverages = sections.coverage ? [coverageSection(data.patient, current, readPart)] : [];
  const keypersonBody = keypersonSection(data.patient, current);
  const [conditionBody, allergyBody] = clinicalSections(data.patient, current);
  basic.dataset.registerSection = "basic";
  team.dataset.registerSection = "team";
  organizations.dataset.registerSection = "organizations";
  keypersonBody.dataset.registerSection = "keypersons";
  if (received) received.dataset.registerSection = "received";
  communications.dataset.registerSection = "communications";
  conditionBody.dataset.registerSection = "conditions";
  allergyBody.dataset.registerSection = "allergies";
  absences.dataset.registerSection = "absence";
  preferences.dataset.registerSection = "preference";
  externalVisits.dataset.registerSection = "external";
  meetings.dataset.registerSection = "meetings";
  visits.card.dataset.registerSection = "visits";
  return [
    [basic, keypersonBody, team, organizations, ...coverages, ...(received ? [received] : []), communications, link],
    [conditionBody, allergyBody, absences, preferences],
    [visits.card, seriesSec, externalVisits, meetings],
  ];
}

function registerView(patientId, data, current) {
  const {work, read: readPart, prepare} = registerReads(patientId, data, current);
  const sections = {
    coverage: !hc.meta.modules.some(({name}) => hc.modules[name]?.showsCoverages),
    received: Boolean(hc.meta.received_kinds),
  };
  // Build only the index labels for the unopened register. Its clinical records
  // can change without a change to the version of the patient's basic details.
  const groups = prepare ? [
    ["基本情報", "キーパーソン", "ケアチーム", "関係機関", ...(sections.coverage ? ["医療保険・介護保険"] : []),
      ...(sections.received ? ["受け取った文書"] : []), "伝達と確認", "MCS の患者"],
    ["病名", "アレルギー・副作用歴", "入院・外泊・休止", "患者の都合"],
    ["訪問", "繰り返しの訪問", "他の事業所の訪問", "会議"],
  ].map(labels => labels.map(label => card(label))) : registerCore(patientId, data, current, readPart, sections);
  const parts = hc.meta.modules.filter(module => hc.modules[module.name]?.patient).map(module => {
    const entry = hc.modules[module.name];
    return [module.label, entry.patient(patientId, current, readPart, entry.registerProfile ? data.patient : null, work,
      prepare && data.register_entry)];
  });
  function expand() {
    const versions = new Map(Array.from(page.querySelectorAll(".rx-allergies"), node => [node, node.readVersion()]));
    return prepare(fresh => {
      // A more recent clinical read or a newly opened prescription takes precedence.
      const notices = [...page.querySelectorAll(".rx-allergies")];
      if (notices.some(node => versions.get(node) == null || versions.get(node) !== node.readVersion())) {
        throw new Error("処方欄のアレルギー情報を確認してから、もう一度、登録内容を開いてください。");
      }
      const cards = registerCore(patientId, fresh, current, readPart, sections);
      groups.forEach((group, i) => group.forEach((placeholder, j) => {
        placeholder.before(cards[i][j]);
        placeholder.remove();
      }));
      for (const notice of notices) notice.updatePatient(fresh.patient);
    });
  }
  const page = registerIndex([
    ["本人・連携", groups[0]], ["療養・生活", groups[1]], ["訪問・会議", groups[2]], ...parts,
  ], current.workTarget?.section, prepare ? expand : null);
  return page;
}
hcNav.focusRegisterSection = (...args) => focusRegisterSection(...args);
hcNav.registerIndex = (...args) => registerIndex(...args);
hcNav.registerReader = (...args) => registerReader(...args);
hcNav.registerView = (...args) => registerView(...args);
