"use strict";
// Only the definitions are shared across patients. Every edit starts with fresh patient data.
let profileSchema;
async function loadProfileFields() {
  if (!profileSchema) {
    profileSchema = api("hc/patient-profile-fields").then(({pages}) => {
      const fields = pages?.flatMap(page => page.groups.flatMap(group => group.rows.flat()));
      if (!Array.isArray(pages) || !pages.length ||
          pages.some(page => !/^[a-z][a-z0-9_]*$/.test(page?.key || "") || typeof page?.title !== "string" || !Array.isArray(page.groups) || !page.groups.length ||
            page.groups.some(group => !/^[a-z][a-z0-9_]*$/.test(group?.key || "") || typeof group?.title !== "string" || !Array.isArray(group.rows) ||
              group.rows.some(row => !Array.isArray(row) || !row.length))) ||
          !fields?.length ||
          fields.some(spec => !/^[a-z][a-z0-9_]*$/.test(spec.key) || !spec.label ||
             typeof spec.owner !== "string" || !spec.owner ||
             !["text", "select", "multi", "date", "time", "tel", "textarea", "age"].includes(spec.kind) ||
             (["select", "multi"].includes(spec.kind) && !Object.keys(spec.options || {}).length)) ||
          fields.length !== new Set(fields.map(spec => spec.key)).size) throw new Error();
      return {pages, fields: new Map(fields.map(spec => [spec.key, spec]))};
    }).catch(error => {profileSchema = null; throw error;});
  }
  return profileSchema;
}
function profileMatches(patient, schema) {
  const values = patient.profile;
  if (!patientFields(patient) || !Number.isSafeInteger(patient.version) || patient.version <= 0 ||
      !Array.isArray(patient.conditions) || patient.conditions.some(row => row.patient_id !== patient.patient_id ||
        !Number.isSafeInteger(row.condition_id) || !Number.isSafeInteger(row.version)) ||
      !values || typeof values !== "object" || Array.isArray(values)) return false;
  return Object.entries(values).every(([key, value]) => {
    const spec = schema.fields.get(key);
    if (!spec) return false;
    if (spec.kind === "multi") return Array.isArray(value) && value.length &&
      value.every(code => typeof code === "string" && Object.hasOwn(spec.options, code));
    return typeof value === "string" && value && (spec.kind !== "select" || Object.hasOwn(spec.options, value));
  });
}
function profileField(spec, value) {
  const {key, label: title, kind, options} = spec, name = "profile-" + key;
  let box, controls;
  if (kind === "multi") {
    box = el("fieldset", null, "hc-field profile-choices", el("legend", title));
    controls = Object.entries(options).map(([code, text]) => {
      const input = el("input", null, "", {type: "checkbox", name, value: code, checked: Boolean(value?.includes(code))});
      input.dataset.draftChoice = "true";
      box.append(el("label", null, "", input, el("span", text)));
      if (spec.exclusive) input.onchange = () => {
        if (input.checked) for (const other of controls) {
          if (input !== other && (spec.exclusive.includes(code) || spec.exclusive.includes(other.value))) other.checked = false;
        }
      };
      return input;
    });
  } else {
    const type = kind === "age" ? "text" : kind;
    box = field([name, title, type, options && {"": "未確認", ...options}], value || "", "profile");
    const input = box.querySelector("input, select, textarea");
    controls = [input];
    input.autocomplete = "off";
    if (["text", "textarea", "tel", "age"].includes(kind)) input.maxLength = spec.limit;
    if (kind === "textarea") input.rows = 2;
    if (kind === "age") input.inputMode = "numeric";
    if (kind === "age") input.addEventListener("change", () => {input.value = halfWidthNumber(input.value);});
  }
  box.dataset.kind = kind;
  const read = () => kind === "multi" ? controls.filter(node => node.checked).map(node => node.value) : controls[0].value.trim();
  const fill = next => {
    if (kind === "multi") for (const input of controls) input.checked = next.includes(input.value);
    else controls[0].value = next;
  };
  return {box, input: controls[0], read, fill, spec};
}
const PROFILE_ERROR_TEXT = {
  allergy: "「なし」と原因・症状が両方入っています。", reaction: "「なし」と薬剤名・症状が両方入っています。",
  remaining_until: "残薬の状態と最終日を確認してください。", rx_end: "処方開始日以降の日付を指定してください。",
  discharge_rx: "退院時処方の有無と期間を確認してください。", reply_status: "返答記録と返答日時を確認してください。",
  reported_age: "年齢を半角数字で入力してください。",
};
function profileEditor(schema, previous = {}) {
  const entries = new Map(), counters = [];
  function editorGroup(group) {
    const count = el("span", null, "profile-count");
    const details = el("details", null, "profile-group", {open: true},
      el("summary", null, "", el("span", group.title), count));
    const items = [];
    for (const fields of group.rows) {
      const row = el("div", null, "profile-row profile-cols-" + fields.length);
      for (const spec of fields) {
        const item = profileField(spec, previous[spec.key]);
        entries.set(spec.key, item);
        items.push(item); row.append(item.box);
      }
      details.append(row);
    }
    function countAnswers() {
      const n = items.filter(item => item.read().length).length;
      const text = n ? `${n}項目` : "";
      if (count.textContent !== text) count.textContent = text;
    }
    for (const type of ["input", "change"]) details.addEventListener(type, countAnswers);
    counters.push(countAnswers);
    return details;
  }
  const pages = schema.pages.map(page => ({...page, groups: page.groups.map(editorGroup)}));
  const recount = () => counters.forEach(update => update());
  recount();
  function collect(form, draft) {
    const values = {};
    for (const [key, item] of entries) {
      const value = item.read();
      const before = previous[key] ?? (Array.isArray(value) ? [] : "");
      if (JSON.stringify(value) !== JSON.stringify(before)) values[key] = value;
    }
    if (Object.keys(values).length) draft.profile = values;
    return [];
  }
  function problems(error) {
    const issues = [];
    for (const [key, {input, spec}] of entries) {
      if (!error.fields?.includes("profile_" + key)) continue;
      const text = PROFILE_ERROR_TEXT[key] || (spec.kind === "tel" ? "数字と + - ( ) 空白で入力してください。" : "入力を確認してください。");
      issues.push({input, prefix: spec.label + "　", text});
    }
    return issues;
  }
  return {pages, entries, collect, problems, recount};
}

function profileContactChoice(form, entries) {
  const number = entries.get("requester_phone");
  if (!number) return;
  const preferred = form.querySelector('[name="preferred_contact"]');
  const contact = form.querySelector('[name="contact_phone"]');
  const use = el("button", null, "text-button", {type: "button"}, icon("phone"), el("span", "依頼元を優先連絡先にする"));
  const state = el("span", "", "hc-quiet", {role: "status"});
  const row = el("div", null, "profile-contact-action", use, state);
  number.box.parentNode.after(row);
  function sync() {
    const value = number.read();
    row.hidden = !value;
    const inUse = contact.value.trim() === value && preferred.value === "other";
    use.hidden = inUse || Boolean(contact.value.trim() && contact.value.trim() !== value);
    state.textContent = inUse ? "依頼元の電話を優先連絡先（その他）に設定済み" :
      use.hidden ? "優先連絡先には別の番号が入力済みです。" : "";
  }
  use.onclick = () => {
    const value = number.read();
    if (!value || contact.value.trim() && contact.value.trim() !== value) return;
    contact.value = value;
    preferred.value = "other";
    preferred.dispatchEvent(new Event("change", {bubbles: true}));
    contact.dispatchEvent(new Event("input", {bubbles: true}));
    sync();
    state.tabIndex = -1; state.focus();
  };
  for (const input of [number.input, contact, preferred]) input.addEventListener("input", sync);
  number.input.addEventListener("change", sync);
  sync();
}

function patientContactSnapshot(patient) {
  return {preferred: patient.preferred_contact, order: keypersonEntries(patient).map(row => [row.keyperson_id, row.version])};
}

// Only changed fields carry a second copy of the saved value. The date belongs to
// the patient record, not to a particular answer or the day a visit took place.
function patientEditHints(form, patient, entries, restored) {
  const previous = patientFields(patient);
  if (!previous) return;
  const basic = new Map(PATIENT_FORM.map(([key, , kind, options]) => [key, {kind, options}]));
  const updated = Number.isFinite(patient.updated_at) ? `　患者情報の更新 ${shortDate(patient.updated_at)}` : "";
  function reflect(input) {
    const name = input.name || "", item = name.startsWith("profile-") && entries.get(name.slice(8));
    const spec = item ? item.spec : basic.get(name);
    if (!spec) return;
    const box = item ? item.box : input.closest(".hc-field");
    if (!box) return;
    const before = item ? patient.profile[spec.key] ?? (spec.kind === "multi" ? [] : "") : previous[name];
    const value = item ? item.read() : input.value;
    const hint = box.querySelector(".profile-before");
    if (box.hidden || JSON.stringify(before) === JSON.stringify(value)) {
      hint?.remove();
      return;
    }
    if (hint) return;
    const text = spec.kind === "multi" ? before.map(code => spec.options[code]).join("・")
      : spec.kind === "select" ? spec.options[before] : before;
    box.firstChild.after(el("small", `変更前　${text || "（空欄）"}${updated}`, "profile-before hc-quiet"));
  }
  for (const type of ["input", "change"]) form.addEventListener(type, event => {
    if (!event.isComposing) reflect(event.target);
  });
  if (restored) {
    for (const [key] of basic) reflect(form.querySelector(`[name="${key}"]`));
    for (const {input} of entries.values()) reflect(input);
  }
}

function patientEditor(patient, schema, current, section = "", restored = null) {
  const expectedContacts = patient && patientContactSnapshot(patient);
  function request(record, values, extra) {
    if (record && values.preferred_contact === "keyperson") values.expected_contacts = expectedContacts;
    return recordWrite("patient", record, values, extra);
  }
  const keypersons = patient ? null : keypersonsEditor();
  const conditions = patientConditionsEditor(patient);
  const profile = profileEditor(schema, patient?.profile);
  // A module's extra profile panel keeps its own draft, version and save outside the patient form.
  const extras = patient ? hc.enabledModules().flatMap(mod => {
    const items = mod.profileExtras?.(patient, current);
    return Array.isArray(items) ? items : items ? [items] : [];
  }).filter(item => item?.node) : [];
  let panels;
  function arrange(form) {
    const base = [...form.querySelectorAll(":scope > .hc-group")];
    if (keypersons) base.push(keypersons.node);
    const clinical = [conditions.node];
    const allergies = allergyNotice(patient?.allergies);
    if (allergies) clinical.push(allergies);
    const pages = profile.pages.map(({key, title, groups}) => {
      const core = key === "basic" ? base : key === "clinical" ? clinical : [];
      for (const extra of extras) {
        if (extra.page !== key) continue;
        const {node} = extra;
        const open = el("button", extra.label, "button", {type: "button", onclick: () => {
          node.hidden = false;
          form.hidden = true;
          node.open = true;
          node.firstChild.focus();
          node.scrollIntoView({block: "start"});
        }});
        node.hidden = true;
        node.addEventListener("toggle", () => {
          if (node.open || node.hidden) return;
          node.hidden = true;
          form.hidden = false;
          open.focus();
        });
        core.push(open);
      }
      return [key, title, [...core, ...groups]];
    });
    const initial = pages.some(([key]) => key === section) ? section : "basic";
    panels = tabbedPanels(pages, initial, {label: "患者情報の項目"});
    panels.node.classList.add("profile-fields");
    const strip = panels.node.firstChild;
    strip.classList.add("profile-tabs");
    strip.addEventListener("focusin", event => revealTab(strip, event.target, 8));
    strip.addEventListener("click", () => {
      const active = strip.querySelector(".tab[aria-selected=true]");
      if (active) revealTab(strip, active, 8);
      if (panels.node.getBoundingClientRect().top < strip.getBoundingClientRect().top) {
        panels.node.scrollIntoView({block: "start", inline: "nearest"});
      }
    });
    form.append(panels.node);
    form.draftAccept = values => {
      for (const {box, spec} of profile.entries.values()) {
        if (spec.kind !== "multi" || !spec.exclusive) continue;
        const selected = [...box.querySelectorAll("input")].filter(item => values.get(item) ?? item.checked);
        if (selected.length > 1 && selected.some(item => spec.exclusive.includes(item.value))) return false;
      }
      return true;
    };
    if (patient) {
      const contacts = keypersonContact(patient);
      if (contacts) base[1].after(kv([["キーパーソン", contacts]]));
    }
    profileContactChoice(form, profile.entries);
    form.addEventListener("invalid", event => revealEditorField(event.target), true);
  }
  async function compare(record, basic, active) {
    const draft = {...basic};
    const id = record.patient_id;
    const reviewed = careScopeGuard();
    const valid = () => reviewed() && current() && active() && scopeAllowsPatient(id) && hc.patient === id;
    if (!valid()) return null;
    const {patient: latest, mcs} = await api("hc/patient", {patient: id, profile: "1"});
    if (!valid()) return null;
    if (latest?.patient_id !== id || !profileMatches(latest, schema) || latest.version < record.version) {
      throw new Error("invalid patient");
    }
    const before = patientFields(record), saved = patientFields(latest), fields = [...PATIENT_FORM];
    const contact = ["emergency_name", "emergency_relation", "emergency_phone"];
    const grouped = contact.every(key => profile.entries.has(key));
    for (const [key, item] of profile.entries) {
      const name = "profile-" + key, empty = item.spec.kind === "multi" ? [] : "";
      if (grouped && contact.includes(key)) {
        if (key === contact[0]) fields.push([contact.map(field => "profile-" + field), "緊急連絡先",
          parts => parts.map((value, i) => ["氏名", "続柄", "電話"][i] + "　" + (value || "（空欄）")).join(" ／ ")]);
      } else fields.push([name, item.spec.label, item.spec.kind, item.spec.options]);
      before[name] = record.profile[key] ?? empty;
      saved[name] = latest.profile[key] ?? empty;
      draft[name] = item.read();
    }
    if (latest.version === record.version && JSON.stringify(before) !== JSON.stringify(saved)) throw new Error("invalid version");
    const {additions, closed} = conditions.differences(latest.conditions, fields, before, saved, draft);
    const differences = patientDifferences(before, saved, draft, fields);
    const changedOrder = draft.preferred_contact === "keyperson" &&
      JSON.stringify(expectedContacts.order) !== JSON.stringify(patientContactSnapshot(latest).order);
    if (changedOrder) {
      differences.node.append(el("p", "キーパーソンの情報または連絡順が変わりました。最新の連絡順を確認してください。", "state-note"));
      const list = el("ol");
      for (const row of keypersonEntries(latest)) list.append(el("li", null, null, keypersonNode(row)));
      differences.node.append(list.children.length ? list : el("p", "現在、キーパーソンの登録はありません。"));
    }
    if (additions.length) differences.node.append(el("p", "追加する病名　" + additions.map(row => row.name).join("・")));
    if (closed.length) differences.node.append(el("p", "別の画面で既往歴になったため、次の入力は反映できません。戻ると入力を残せます。　" +
      closed.join("／"), "state-note"));
    const values = await confirmPatientDifferences(record, differences, "患者情報");
    if (!values || !valid()) return null;
    return {replaceEditor() {
      const next = patientEditor(latest, schema, current, panels.current(), {values, additions});
      patientHeading(latest, "profile", mcs?.project_id);
      form.closest(".patient-create").replaceWith(next);
      const modified = next.querySelector("form").dataset.unsaved;
      showNotice(modified ? "入力に反映しました。内容を確認して保存してください。" : "最新の記録と一致しています。",
        modified ? "warn" : "done");
      const notice = hc.notice;
      const clear = () => {if (hc.notice === notice && current()) showNotice(null);};
      for (const type of ["input", "change"]) next.addEventListener(type, clear, {once: true});
      const first = Object.keys(differences.choices[0]?.patch || {})[0] || (changedOrder && "preferred_contact");
      const conflict = first && next.querySelector(`[name="${first}"]`);
      if (conflict) {
        revealEditorField(conflict);
        conflict.focus({preventScroll: true});
        conflict.scrollIntoView({block: "center", inline: "nearest"});
      } else {
        scroller().scrollTop = 0;
        next.querySelector(".tab[aria-selected=true]")?.focus({preventScroll: true});
      }
    }};
  }
  const form = recordForm("patient", PATIENT_FORM, patient, async saved => {
    if (!current()) return;
    // Condition IDs and versions may have changed. Never reopen the pre-save
    // form if the directory or sheet cannot be read after a successful write.
    hcMain(el("p", "保存しました。患者情報を読み込んでいます。", "state-note", {role: "status"}));
    hc.patient = scopeAllowsPatient(saved.patient_id) ? saved.patient_id : null;
    writeScreenHash();
    try {
      await loadHcPatients();
    } catch {
      if (current()) hcMain(readProblem("保存しました。患者一覧を読み込めませんでした。", null,
        () => openPatientTab(saved.patient_id, "sheet")));
      return;
    }
    if (!current()) return;
    if (hc.patient == null || !scopeAllowsPatient(saved.patient_id)) {
      shell.heading("保存しました", "患者情報");
      hcMain(el("p", "保存した患者は現在の表示範囲に含まれません。", "hc-note"));
      return;
    }
    await openPatientTab(saved.patient_id, "sheet");
  }, {groups: PATIENT_GROUPS, keypersons, additions: [conditions, profile], arrange, review: conditions.review,
    request, compare: patient ? compare : null});
  if (restored) {
    for (const [key] of PATIENT_FORM) form.querySelector(`[name="${key}"]`).value = restored.values[key];
    for (const [key, item] of profile.entries) item.fill(restored.values["profile-" + key]);
    profile.recount();
    conditions.restore(restored.values, restored.additions);
    form.querySelector('[name="preferred_contact"]').dispatchEvent(new Event("change", {bubbles: true}));
    profile.entries.get("requester_phone")?.input.dispatchEvent(new Event("change", {bubbles: true}));
    form.querySelector('[name="birth_date"]').dispatchEvent(new Event("input", {bubbles: true}));
  }
  if (patient) patientEditHints(form, patient, profile.entries, restored);
  return el("section", null, "card patient-create", {"aria-label": patient ? "患者情報の編集" : "患者の登録"},
    operatorPrompt(), ...extras.map(item => item.node), form);
}

function profileAnswer(item) {
  return item.kind === "tel" && !item.key.endsWith("_fax") ? telLink(item.text) : item.text;
}
function reportedPatientAlerts(sections) {
  const reports = sections.find(section => section.key === "clinical")?.items || [];
  const alerts = new Map();
  for (const [key, label] of [["allergy", "アレルギー"], ["reaction", "副作用"]]) {
    const value = reports.find(item => item.key === key);
    const details = reports.find(item => item.key === key + "_details")?.text;
    if (value?.code === "present" || details) {
      alerts.set(key, [label + "（申告）", [value?.text, details].filter(Boolean).join("　")]);
    }
  }
  return alerts;
}
function patientAlerts(patient, sections, reported = reportedPatientAlerts(sections)) {
  const lines = [], primary = patient.conditions?.find(row => row.primary_flag && !row.ended_on);
  if (patient.caution_note) lines.push(["注意事項", patient.caution_note]);
  lines.push(...allergySummaryRows(patient.allergies));
  lines.push(...reported.values());
  if (primary) lines.push(["主な病名", primary.name]);
  if (!lines.length) return null;
  const node = kv(lines);
  node.classList.add("profile-alerts");
  node.setAttribute("aria-label", "患者の注意事項と主な病名");
  if (patient.caution_note || allergyRegistered(patient.allergies) || reported.size) {
    node.classList.add("has-alert");
  }
  return node;
}
function patientProfileSections(patient, sections, reported = new Map()) {
  const results = [];
  const conditions = patient.conditions || [];
  const active = conditions.filter(row => !row.ended_on && !row.primary_flag);
  const history = conditions.filter(row => row.ended_on);
  const row = (label, entries) => [label, entries.map(entry => entry.name).join("・")];
  if (active.length || history.length) {
    results.push(kv([row(conditions.some(entry => entry.primary_flag) ? "その他の病名" : "病名", active), row("既往歴", history)]));
  }
  const titles = {basic: "本人・緊急連絡先", clinical: "申告・病状経過"};
  for (const {key, title, items} of sections) {
    if (!items.length) continue;
    const previewItems = key === "clinical"
      ? items.filter(item => !reported.has(item.key.replace(/_details$/, ""))) : items;
    const preview = previewItems.slice(0, 2).map(item => item.label + " " + item.text).join("　");
    const summary = el("summary", null, "", el("strong", titles[key] || title),
      el("span", preview, "profile-preview"), el("span", `${items.length}項目`, "profile-count"), icon("chevron"));
    const values = kv(items.map(item => [item.label, profileAnswer(item)]));
    values.classList.add("profile-answers");
    const group = el("details", null, "profile-summary", summary, values);
    if (!hc.readOnly && hc.enabled) {
      const edit = el("button", null, "text-button", {type: "button", onclick: () => openPatientTab(patient.patient_id, "profile", key)},
        icon("edit"), el("span", (titles[key] || title) + "を編集"));
      group.append(edit);
    }
    results.push(group);
  }
  return results.length ? [card("患者情報", results, {wide: true})] : [];
}
hcNav.loadProfileFields = (...args) => loadProfileFields(...args);
hcNav.patientEditor = (...args) => patientEditor(...args);
hcNav.profileMatches = (...args) => profileMatches(...args);
