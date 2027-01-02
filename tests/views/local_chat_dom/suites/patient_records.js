"use strict";
// Facility kind, contacts, problems, meetings, the profile, files, sheets, conditions and allergies.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {document, sandbox, content, button, settle, reply, runTimers, StubEvent} = require("../runtime");
const {direct, collected, whenPharmacy} = require("../registry");

async function checkFacilityKindForm() {
  const run = code => vm.runInContext(code, sandbox);
  run('hc.meta.facility_kinds = {group_home: "認知症対応型グループホーム", paid_home: "有料老人ホーム", other: "その他"};' +
      'hc.meta.specified_labels = {yes: "あり", no: "なし", unknown: "不明"}; hc.meta.specified_kinds = ["paid_home", "serviced_housing"];');
  run('hc.meta.night_nursing_labels = {onsite: "施設内に配置", on_call: "オンコール", absent: "配置なし", unknown: "不明"}');
  const form = document.createElement("form");
  const buildField = vm.runInContext("field", sandbox);
  for (const item of run("facilitySpec()")) form.append(buildField(item, null, "facility-add"));
  vm.runInContext("wireFacilityKind", sandbox)(form);
  const code = form.querySelector('[name="kind_code"]'), detail = form.querySelector('[name="kind"]'), answer = form.querySelector('[name="specified"]');
  const nursing = form.querySelector('[name="night_nursing"]'), org = form.querySelector('[name="mcs_organization"]');
  assert.equal(nursing.options[0].value, "");
  assert.equal(nursing.options[2].value, "on_call");
  assert.equal(org.value, "");
  nursing.value = "on_call"; org.value = "合成ホーム";
  const change = () => code.listeners.change();
  assert.equal(code.options[0].value, "");
  assert.equal(code.options[0].textContent, "（未登録）");
  assert.equal(detail.closest(".hc-field").hidden, true, "the detail is hidden until その他 is chosen");
  assert.equal(answer.closest(".hc-field").hidden, true, "the answer is hidden until a housing kind is chosen");
  code.value = "other"; change();
  assert.equal(detail.closest(".hc-field").hidden, false, "その他 shows the detail");
  assert.equal(answer.closest(".hc-field").hidden, true);
  code.value = "paid_home"; change();
  assert.equal(detail.closest(".hc-field").hidden, true);
  assert.equal(answer.closest(".hc-field").hidden, false, "有料老人ホーム shows the designated-facility answer");
  detail.value = "合成の注"; answer.value = "yes";
  code.value = "group_home"; change();
  assert.equal(answer.closest(".hc-field").hidden, true);
  assert.equal(answer.value, "", "a hidden answer is cleared");
  assert.equal(detail.value, "", "a hidden detail is cleared");
  assert.equal(nursing.value, "on_call");
  assert.equal(org.value, "合成ホーム");
}

async function checkKeypersonContacts() {
  const run = code => vm.runInContext(code, sandbox);
  // The first person is the contact of record; several people fold into a details that lists everyone in order.
  const one = run(`contactPairs({preferred_contact: "keyperson", phone: "", contact_note: "", keypersons: [
    {keyperson_id: 1, active: 1, contact_order: 1, name: "合成 一夫", relation: "夫", phone: "111-1111", roles: ["urgent"]},
    {keyperson_id: 2, active: 1, contact_order: 2, name: "合成 長女", relation: "長女", phone: "222-2222", roles: []}]});`);
  assert.equal(typeof one, "object");
  const text = node => [node.textContent, ...node.children.map(text)].join("\n");
  const pairs = one.filter(([, value]) => value);
  const keyperson = pairs.find(([label]) => label === "優先連絡先");
  assert.ok(keyperson, "the preferred contact row is present");
  assert.match(keyperson[1].textContent + keyperson[1].children.map(text).join(""), /合成 一夫/);
  const detail = keyperson[1].tagName === "details" ? keyperson[1] : keyperson[1].querySelector?.("details");
  assert.ok(detail, "several key persons fold into a details");
  const full = text(detail);
  assert.ok(full.indexOf("合成 一夫") < full.indexOf("合成 長女"), "the contact order is kept");
  assert.match(full, /急ぎの連絡先/);
  const single = run(`contactPairs({preferred_contact: "patient", phone: "000", keypersons: [
    {keyperson_id: 1, active: 1, contact_order: 1, name: "合成 一夫", relation: "夫", phone: "111", roles: []}]});`);
  const row = single.find(([label]) => label === "キーパーソン");
  assert.ok(row && !row[1].querySelector?.("details"), "one person needs no details");
  const resident = run(`contactPairs({preferred_contact: "other", contact_phone: "000-3333-4444",
    contact_note: "先に家族", current_residency: {label: "合成施設", shared_window: {phone: "000-1111-2222",
    shifts: [{role: "日勤", hours: "9時から17時"}]}}})`);
  assert.equal(resident.find(([label]) => label === "施設の窓口")[1], "代表電話　000-1111-2222\n日勤　9時から17時");
  assert.match(text(resident.find(([label]) => label === "優先連絡先")[1]), /000-3333-4444/);
  assert.equal(resident.find(([label]) => label === "連絡しやすい時間")[1], "先に家族");
  assert.equal(single.some(([label]) => label === "施設の窓口"), false);
  const preview = run("contactChange"), patient = {name: "合成 花子", preferred_contact: "keyperson", patient_id: 2};
  const people = [{keyperson_id: 10, version: 3, name: "合成 一夫", phone: "000"}, {keyperson_id: 11, version: 4, name: "合成 次郎", phone: ""}];
  assert.match(preview(patient, people, 0, 0).notice, /電話番号/);
  assert.match(preview(patient, people, 1, -1).notice, /電話番号/);
  people[1].phone = "111";
  const change = preview(patient, people, 1, -1);
  assert.deepEqual([...change.body.keypersons], [11, 10]);
  assert.deepEqual(JSON.parse(JSON.stringify(change.body.expected_contacts)), {preferred: "keyperson", order: [[10, 3], [11, 4]]});
  assert.match(content(change.review.fields.find(([label]) => label === "変更後の1番")[1]), /合成 次郎[\s\S]*111/);
  // The patient registration form carries the add-row keyperson editor.
  const editor = run("keypersonsEditor()");
  assert.ok(editor.collect, "the editor collects rows");
  const form = document.createElement("form");
  form.append(editor.node);
  const values = {};
  // Real HTMLCollection instances are iterable but have no Array.map method.
  const grid = editor.node.querySelector("div");
  grid.children.map = undefined;
  editor.collect(form, values);
  assert.equal(values.keypersons, undefined, "empty rows are not sent");
  editor.node.querySelector("button").onclick();
  editor.node.querySelectorAll('[name="kp-name"]')[0].value = "合成 一夫";
  editor.node.querySelectorAll('[name="kp-phone"]')[0].value = "111";
  editor.collect(form, values);
  assert.deepEqual(values.keypersons.length, 1);
  assert.deepEqual([values.keypersons[0].name, values.keypersons[0].phone], ["合成 一夫", "111"]);
}

function checkInitialConditions() {
  const editor = vm.runInContext("patientConditionsEditor()", sandbox), form = document.createElement("form");
  form.append(editor.node);
  const add = editor.node.querySelector("button");
  add.onclick(); add.onclick();
  const values = {}, collect = () => editor.collect(form, values);
  assert.equal(collect().length, 0);
  assert.equal(values.initial_conditions, undefined, "an empty row is not a condition");
  const [first, second] = editor.node.querySelectorAll('[name="condition-name"]');
  second.value = "合成病名";
  assert.equal(collect()[0].input.name, "condition-source");
  const [source1, source2] = editor.node.querySelectorAll('[name="condition-source"]');
  source2.value = "patient_family";
  assert.equal(collect().length, 0);
  assert.equal(editor.problems({code: "invalid_fields", batchIndex: 1, fields: ["initial_condition_name"]})[0].input, second);
  first.value = second.value; source1.value = "other";
  assert.equal(collect()[0].input, second);
  first.value = "合成既往";
  const [p1, p2] = editor.node.querySelectorAll('[name="condition-primary"]');
  editor.node.querySelector('[name="condition-ended_on"]').value = "2026-12-01";
  p1.checked = true; p1.onchange();
  assert.equal(collect()[0].input, p1);
  p2.checked = true; p2.onchange();
  assert.equal(collect().length, 0);
  assert.deepEqual(Array.from(values.initial_conditions, row => row.primary), [false, true]);
  assert.equal(form.querySelector('[name="name"]'), null, "no duplicate patient fields");
}

async function checkPatientProfile() {
  const run = code => vm.runInContext(code, sandbox);
  const patient = {patient_id: 9, version: 1, name: "合成患者", birth_date: null, status: "active", preferred_contact: "patient",
    conditions: [{patient_id: 9, condition_id: 5, version: 3, name: "合成病名", primary_flag: 1, source: "doctor_document"}],
    profile: {course: "合成経過", preparations: ["sterile"]}};
  for (const [key] of run("PATIENT_FORM")) if (!Object.hasOwn(patient, key)) patient[key] = "";
  const conditions = run("patientConditionsEditor")(patient);
  const original = conditions.node.querySelector('[name="condition-primary"]');
  const previousEvent = sandbox.Event;
  try {
    sandbox.Event = Event;
    conditions.node.dispatchEvent = event => {assert.equal(event.type, "change");};
    const draft = () => {
      conditions.node.querySelectorAll("button").find(button => content(button).includes("病名・疾患名を追加")).onclick();
      const row = conditions.node.querySelector(".initial-condition-rows").lastElementChild;
      const primary = row.querySelector('[name="condition-primary"]');
      primary.checked = true;
      primary.onchange();
      return {primary, remove: () => row.lastElementChild.onclick()};
    };
    const first = draft(), second = draft();
    assert.equal(original.checked, false);
    second.remove();
    assert.equal(first.primary.checked, true);
    first.remove();
    assert.equal(original.checked, true);
    const values = {};
    assert.equal(conditions.collect(null, values).length, 0);
    assert.equal(values.condition_changes, undefined, "no implicit demotion on save");
    const third = draft(), fourth = draft();
    third.remove(); fourth.remove();
    assert.equal(original.checked, true);
    original.checked = false;
    original.onchange();
    draft().remove();
    assert.equal(original.checked, false, "explicit clearing survives a discarded draft");
    original.checked = true;
    original.onchange();
    const last = draft();
    conditions.node.querySelector('[name="condition-ended_on"]').value = "2026-12-01";
    last.remove();
    assert.equal(original.checked, false, "a past condition cannot become primary");
    const restored = run("patientConditionsEditor")({...patient, conditions: [
      patient.conditions[0], {...patient.conditions[0], condition_id: 6, primary_flag: 0, name: "合成別名"},
    ]});
    restored.node.dispatchEvent = conditions.node.dispatchEvent;
    const checked = () => restored.node.querySelectorAll('[name="condition-primary"]').map(control => control.checked);
    const removeTemporary = () => {
      restored.node.querySelectorAll("button").find(button => content(button).includes("病名・疾患名を追加")).onclick();
      const row = restored.node.querySelector(".initial-condition-rows").lastElementChild;
      const control = row.querySelector('[name="condition-primary"]');
      control.checked = true; control.onchange(); row.lastElementChild.onclick();
    };
    for (const primary of [true, false]) {
      restored.restore({"condition-5": {primary: false}, "condition-6": {primary}}, []);
      removeTemporary();
      assert.deepEqual(checked(), [false, primary], "keep the selection chosen during conflict review");
    }
  } finally {
    sandbox.Event = previousEvent;
  }
  const site = run("hc"), prior = {enabled: site.enabled, readOnly: site.readOnly, patientIdentity: site.patientIdentity};
  const oldApi = sandbox.api, open = sandbox.openPatientTab;
  const pages = ["basic", "clinical", "medication", "living", "team", "request"].map(key => ({
    key, title: key, groups: [{title: key, rows: [[{key, kind: "text", label: key, limit: 30}]]}],
  }));
  pages[1].groups[0].rows.push([{key: "course", label: "病状・経過", kind: "textarea", limit: 100}]);
  pages[2].groups[0].rows.push([{key: "preparations", label: "特別な準備", kind: "multi",
    options: {sterile: "無菌調剤", none: "なし", unknown: "不明"}, exclusive: ["none", "unknown"]}]);
  const apiCalls = [];
  let target;
  try {
    sandbox.api = async kind => {apiCalls.push(kind); return {pages};};
    sandbox.openPatientTab = (...where) => {target = where;};
    Object.assign(site, {enabled: true, readOnly: false});
    const header = run("patientHeading"), edit = document.getElementById("patient-edit");
    header(patient, "sheet");
    assert.equal(edit.hidden, false);
    edit.click();
    assert.deepEqual(target, [patient.patient_id, "profile"]);
    assert.doesNotMatch(content(document.getElementById("heading-actions")), /電話受付/);
    header(patient, "visits");
    assert.equal(edit.hidden, true); assert.equal(edit.onclick, null);
    site.readOnly = true; header(patient, "sheet");
    assert.equal(edit.hidden, true, "a read-only sheet has no edit action");
    site.readOnly = false;
    const schema = await run("loadProfileFields()");
    assert.equal(await run("loadProfileFields()"), schema);
    assert.deepEqual(apiCalls, ["hc/patient-profile-fields"], "only field definitions are cached");
    assert.equal(run("profileMatches")(patient, schema), true);
    assert.equal(run("profileMatches")({...patient, patient_id: 10}, schema), false);
    assert.equal(run("profileMatches")({...patient, profile: {otherPatient: "unknown"}}, schema), false);
    const editor = run("profileEditor")(schema, patient.profile);
    const form = document.createElement("form");
    const sex = run("field")(["sex", "性別", "select", {"": "未登録", female: "女性"}], "", "patient");
    form.append(sex, ...editor.pages.flatMap(page => page.groups));
    run("patientEditHints")(form, {...patient, updated_at: 1000, sex: null}, editor.entries, false);
    const change = (input, value) => {input.value = value; input.dispatchEvent(new StubEvent("input", {bubbles: true}));};
    change(sex.querySelector("select"), "female");
    assert.match(content(sex.querySelector(".profile-before")), /変更前.*未登録.*患者情報の更新/);
    change(sex.querySelector("select"), "");
    assert.equal(sex.querySelector(".profile-before"), null, "reverting removes the old value from the DOM");
    const multi = editor.entries.get("preparations");
    assert.ok(multi.box.querySelectorAll("input").every(box => box.dataset.draftChoice === "true"));
    const held = run("patientConditionsEditor")(patient);
    const rows = held.node.querySelector('[name="condition-rows"]');
    assert.equal(rows.dataset.draftRows, "true");
    const extra = {name: "合成の新規病名", source: "other", note: "", primary: false, confirmed_on: "", started_on: "", ended_on: ""};
    const savedRows = JSON.parse(rows.value);
    assert.deepEqual(savedRows, [[5, 3, null]], "do not include unchanged clinical values in a draft");
    const incomplete = run("patientConditionsEditor")(null);
    const pending = incomplete.node.querySelector('[name="condition-rows"]');
    const unfinished = JSON.stringify([[null, null, {...extra, primary: true, ended_on: "2026-02-01"}]]);
    assert.equal(pending.draftAccept(unfinished), true, "allow a temporary conflict in the draft only");
    pending.value = unfinished;
    pending.dispatchEvent(Object.assign(new StubEvent("input", {bubbles: true}), {draftRestored: true}));
    assert.equal(incomplete.collect(null, {}).length, 1, "saving still requires correcting the ended primary");
    const combined = JSON.stringify([...savedRows, [null, null, extra]]);
    assert.equal(rows.draftAccept(combined), true);
    assert.equal(rows.draftAccept(JSON.stringify([[5, 4, null]])), false);
    assert.equal(rows.draftAccept(JSON.stringify([[6, 3, null]])), false);
    assert.equal(rows.draftAccept(JSON.stringify([...savedRows, [null, null, {...extra, primary: true}]])), false);
    assert.equal(rows.draftAccept(JSON.stringify([...savedRows, [null, null, {...extra, ended_on: "2026-02-31"}]])), false);
    rows.value = combined;
    rows.dispatchEvent(Object.assign(new StubEvent("input", {bubbles: true}), {draftRestored: true}));
    const restoredChanges = {};
    assert.equal(held.collect(null, restoredChanges).length, 0);
    assert.deepEqual(structuredClone(restoredChanges.condition_changes), [extra], "no existing condition ended or demoted");
    const originalCourse = editor.entries.get("course");
    change(originalCourse.input, "合成の変更");
    assert.match(content(originalCourse.box.querySelector(".profile-before")), /合成経過/);
    change(originalCourse.input, patient.profile.course);
    assert.equal(originalCourse.box.querySelector(".profile-before"), null);
    const draft = {};
    editor.collect(null, draft);
    assert.deepEqual(draft, {}, "unmodified fields stay off the wire");
    const course = editor.entries.get("course");
    course.input.value = "";
    const boxes = editor.entries.get("preparations").box.querySelectorAll("input");
    boxes[1].checked = true; boxes[1].onchange();
    assert.equal(boxes[0].checked, false);
    editor.collect(null, draft);
    assert.deepEqual(JSON.parse(JSON.stringify(draft.profile)), {course: "", preparations: ["none"]});
    assert.equal(editor.problems({fields: ["profile_course"]})[0].input, course.input);
    const condition = run("patientConditionsEditor")(patient), changes = {};
    condition.collect(null, changes); assert.deepEqual(changes, {});
    condition.node.querySelector('[name="condition-name"]').value = "合成病名の訂正";
    condition.collect(null, changes);
    assert.deepEqual(JSON.parse(JSON.stringify(changes.condition_changes)),
      [{condition_id: 5, expected_version: 3, name: "合成病名の訂正"}]);
    const alerts = run("patientAlerts")(patient, [{key: "clinical", items: [
      {key: "allergy", code: "present", text: "あり"}, {key: "allergy_details", text: "合成申告"},
      {key: "reaction", code: "none", text: "なし"},
    ]}]);
    assert.match(content(alerts), /合成病名/);
    assert.match(content(alerts), /アレルギー（申告）/);
    assert.match(content(alerts), /合成申告/);
    assert.doesNotMatch(content(alerts), /副作用/);
    const diff = run("patientDifferences")({care: ["a"]}, {care: ["b"]}, {care: []},
      [["care", "選択項目", "multi", {a: "合成A", b: "合成B"}]]);
    assert.equal(diff.choices.length, 2, "a conflicting clear needs an explicit choice");
    assert.match(content(diff.node), /合成B/); assert.match(content(diff.node), /空欄/);
  } finally {
    run("profileSchema = null");
    sandbox.api = oldApi; sandbox.openPatientTab = open; Object.assign(site, prior);
  }
}

function checkPatientFiles() {
  const run = code => vm.runInContext(code, sandbox), site = run("hc");
  const prior = {resident: site.resident, user: site.user, enabled: site.enabled, device: site.device};
  const patient = {patient_id: 78, name: "合成 一郎"}, rules = {limit: 20, kinds: {document: "書類", other: "その他"},
    types: {jpeg: "image/jpeg", pdf: "application/pdf"}, max_bytes: 10485760};
  const rows = [{file_id: 2, title: "合成の写真", kind: "other", format: "jpeg", size: 700, orientation: 6},
    {file_id: 3, title: "合成の書類", kind: "document", format: "pdf", size: 620}];
  const draw = () => run("filesCard")(patient, rows, rules, () => true);
  try {
    Object.assign(site, {enabled: true, resident: false, user: null});
    let sheet = draw();
    assert.match(content(sheet), /職員認証付きのまちそい/);
    assert.equal(button(sheet, "写真・書類を登録"), null);
    assert.equal(button(sheet, "写真を見る"), null);
    assert.equal(sheet.querySelector("a"), null);
    assert.ok(button(sheet, "取り下げる"));
    site.resident = true;
    assert.equal(button(draw(), "写真・書類を登録"), null);
    site.user = {staff_id: 1};
    sheet = draw();
    assert.ok(button(sheet, "写真を見る"));
    assert.equal(sheet.querySelector("img"), null);
    const pdf = sheet.querySelector("a");
    assert.equal(pdf.href, "api/hc/file?id=3");
    assert.equal(pdf.rel, "noopener noreferrer");
    assert.doesNotMatch(content(sheet), /交代前にPDF/);
    site.device = {mode: "shared"};
    assert.match(content(draw()), /交代前にPDFのタブを閉じてください/);
    site.device = prior.device;
    button(sheet, "写真・書類を登録").click();
    const form = sheet.querySelector("form");
    const issues = file => run("fileProblems")(file, form, rules).map(row => row.input.name).join(",");
    assert.equal(issues(null), "content,kind,title");
    form.querySelector('[name="title"]').value = "合成書類";
    form.querySelector('[name="kind"]').value = "other";
    const file = {type: "application/pdf", size: 400, name: "sample.pdf"};
    assert.equal(issues(file), "kind");
    form.querySelector('[name="kind"]').value = "document";
    assert.equal(issues(file), "");
    assert.equal(issues({...file, size: rules.max_bytes + 1}), "content");
  } finally {
    Object.assign(site, prior);
  }
}

function checkRecordActions() {
  const run = code => vm.runInContext(code, sandbox), site = run("hc");
  const prior = {meta: site.meta, enabled: site.enabled, resident: site.resident, user: site.user};
  const patient = {patient_id: 78, name: "合成 一郎"};
  const target = {recipient_type: "patient", recipient_id: 78, month: "2026-12", name: patient.name};
  const history = [{date: "2026-12-01", method: "hand", id: 1, reversed: false}];
  const draw = (issued, partial = false) => {
    const view = document.createElement("div");
    sandbox.buildRecipientOutput(view, target, {recipient: {active: 1}, fields: ["date"], schedule: [{date: "2026-12-01"}],
      handovers: [], issued_at: issued, partial}, () => {});
    return view;
  };
  const files = () => run("filesCard")(patient, [{file_id: 1, title: "合成書類", kind: "document", format: "pdf", size: 1}],
    {kinds: {document: "書類"}, limit: 20}, () => true);
  const canUndo = rows => button(sandbox.handoverHistory(target, rows, {}, () => {}, document.createElement("div")), "この記録を打ち消す");
  try {
    Object.assign(site, {enabled: true, resident: true, user: {staff_id: 1}, meta: {transitions: {}}});
    assert.ok(button(draw(1), "印刷内容を確認"), "an older server has no record_actions");
    assert.ok(canUndo(history));
    site.meta.record_actions = {"core.output": {new: ["output"]}, "core.file": {active: ["file.view"]}, "core.handover": {}};
    assert.ok(button(draw(null), "印刷内容を確認"));
    assert.equal(button(draw(1), "印刷内容を確認"), null);
    assert.equal(button(draw(null, true), "印刷内容を確認"), null);
    assert.equal(draw(null).querySelector(".handover-sheet"), null);
    assert.equal(canUndo(history), null);
    assert.ok(files().querySelector("a"));
    assert.equal(button(files(), "取り下げる"), null);
    assert.equal(button(files(), "写真・書類を登録"), null);
    site.meta.record_actions["core.handover"] = {recorded: ["handover.reverse"], new: ["handover.record"]};
    assert.ok(canUndo(history));
    assert.equal(canUndo([{...history[0], reversed: true}]), null);
    assert.ok(draw(null).querySelector(".handover-sheet"));
    assert.equal(draw(null, true).querySelector(".handover-sheet"), null);
    site.meta.record_actions["core.file"] = {active: "file.view", new: ["file.upload"]};
    assert.equal(files().querySelector("a"), null, "malformed rules do not enable file viewing");
    assert.ok(button(files(), "写真・書類を登録"));
  } finally {
    Object.assign(site, prior);
  }
}

function checkSheetPrescriptions() {
  const run = code => vm.runInContext(code, sandbox);
  if (!run("Boolean(hc.modules.pharmacy)")) return;
  const go = (key, label) => run("el")("button", label, key);
  const sheet = prescriptions => run("hc.modules.pharmacy.sheet")({label: "最近の処方", coverage: null, prescriptions}, go);
  assert.match(content(sheet([])), /保険: 未登録[\s\S]*処方の登録はありません/);
  const row = {issued_on: "2026-10-02", lines: [{drug_name: "合成薬", line_kind: "daily", one_pack: true, mixing: true,
    comment: "合成のコメント"}], note: "説明の補足", prescription_kind: "regular", entry_method: "copy", received_at: "2026-10-02T09:30"};
  const view = sheet([{...row, prescription_id: 4}, {...row, prescription_id: 3},
    {...row, prescription_id: 2, issued_on: "2026-10-01"}]);
  const entries = view.querySelectorAll(".rx-record");
  assert.deepEqual(entries.map(item => item.open), [true, true, false]);
  assert.match(content(entries[0]), /10\/2[\s\S]*確定待ち[\s\S]*合成薬[\s\S]*説明の補足/);
  // #629: the visit sheet shows the instructions, the comment, the kind and the entry method of each prescription.
  assert.match(content(entries[0]), /指示　一包化・混合/);
  assert.match(content(entries[0]), /コメント　合成のコメント/);
  const schedule = {...row.lines[0], usage: "1日1回 朝食後", per_day: 1, timings: ["morning"]};
  const schedules = sheet([{...row, lines: [schedule, {...schedule, per_day: 3, timings: ["evening"]},
    {...schedule, usage: "朝食後 1日1回、夕食後 1日2回"}]}]).querySelector("tbody").querySelectorAll("tr").map(content);
  assert.equal(schedules[0].match(/1日1回/g).length, 1);
  assert.doesNotMatch(schedules[0], /内訳/);
  assert.match(schedules[1], /1日1回 朝食後.*内訳　夕 ・ 1日3回/s);
  assert.match(schedules[2], /内訳　朝 ・ 1日1回/);
  const prepared = {...row, prescription_id: 6, lines: [
    {drug_name: "合成錠", rp_no: 1, one_pack: true, days: 7},
    {drug_name: "合成注", rp_no: 2, line_kind: "injection", route: "central_venous", administration: "持続 40mL/時",
      total_quantity: 1, total_unit: "25mL瓶", pack_exclusion: "other", pack_exclusion_note: "合成理由"},
    {drug_name: "合成軟膏A", rp_no: 3, mix_no: 1, mixing: true, total_quantity: 1e-7, total_unit: "g"},
    {drug_name: "合成軟膏B", rp_no: 3, mix_no: 1, mixing: true}],
    prep_groups: [{group_no: 1, kind: "one_pack", label: "包A", timings: ["evening", "morning"], note: "合成指示", positions: [1]},
      {group_no: 2, kind: "crush", positions: [1]}],
    mixes: [{mix_no: 1, rp_no: 3, ratio_text: "2:1", note: "合成混合指示"}]};
  const rows = sheet([prepared]).querySelector("tbody").querySelectorAll("tr").map(content);
  assert.match(rows[0], /剤1[\s\S]*合成錠[\s\S]*一包化1　包A　朝・夕　合成指示[\s\S]*粉砕2/);
  assert.doesNotMatch(rows[0], /包外|混合|指示　一包化/);
  assert.match(rows[1], /包外　その他　合成理由[\s\S]*総量 1 25mL瓶[\s\S]*経路 中心静脈[\s\S]*投与方法 持続 40mL\/時/);
  assert.doesNotMatch(rows[1], /一包化|粉砕|混合/);
  assert.match(rows[2], /総量 0\.0000001g/);
  for (const item of rows.slice(2)) assert.match(item, /混合1　2:1　合成混合指示/);
  assert.match(run("rxLineLabel")(prepared.lines[1], 1), /総量 1 25mL瓶.*中心静脈.*持続 40mL\/時/);
  assert.match(content(entries[0]), /定期 ／ 複製/);
  assert.doesNotMatch(content(entries[0]), /定期・臨時　定期/);
  assert.match(content(entries[0]), /受付　2026-10-02 09:30（日本時間）/);
  const unclassified = sheet([{...row, prescription_id: 5, prescription_kind: "", entry_method: "", received_at: null, lines: [{drug_name: "合成薬"}]}]);
  assert.match(content(unclassified.querySelector(".rx-record")), /定期・臨時　未入力[\s\S]*登録方法　未入力/);
  assert.doesNotMatch(content(unclassified.querySelector(".rx-record")), /受付　/);
  assert.doesNotMatch(content(view), /処方ID/, "a prescription is named by its date and origin, not an internal number");
  assert.equal(view.querySelectorAll("button").length, 1);
  assert.equal(view.querySelector(".prescriptions").textContent, "処方歴を開く");
}
function checkRegisterNavigation() {
  const run = code => vm.runInContext(code, sandbox);
  const page = run('registerIndex([["本人", [card("基本情報", []), card("キーパーソン", [])]], ["その他", []]])');
  const summary = page.querySelector("summary"), menu = page.querySelector("details");
  const links = page.querySelectorAll(".ledger-link");
  assert.equal(links.length, 2);
  menu.open = true;
  links[1].click();
  assert.equal(menu.open, false);
  assert.equal(document.activeElement.textContent, "キーパーソン");
  page.querySelector(".ledger-back").click();
  assert.equal(menu.open, true);
  assert.equal(document.activeElement, summary);
  menu.onkeydown({key: "Escape", preventDefault() {}, stopPropagation() {}});
  assert.equal(menu.open, false);
  const basic = sandbox.card("基本情報"), prescriptions = sandbox.card("処方");
  prescriptions.dataset.registerSection = "prescriptions";
  const work = sandbox.registerIndex([["本人", [basic, prescriptions]]], "prescriptions");
  assert.equal(basic.parentNode.hidden, true);
  assert.equal(prescriptions.parentNode.hidden, false);
  work.querySelector(".ledger-link").click();
  assert.equal(basic.parentNode.hidden, false);
  assert.equal(document.activeElement.textContent, "基本情報");
}

async function checkDeferredRegisterReads() {
  const home = vm.runInContext("hc", sandbox);
  const before = {patient: home.patient, actor: home.actor};
  const oldApi = sandbox.api, oldPatient = sandbox.patientApi;
  const calls = [], individual = [];
  const page = value => ({params: {patient: "7"}, data: {value}});
  const data = {patient: {patient_id: 7, version: 2}, history: [{link_id: 1}], mcs: {project_id: 11},
    register_focus: "work", register: {active: page(1)}};
  const rest = {...data, register: {deferred: page(2)}};
  try {
    home.patient = 7; home.actor = 3;
    sandbox.api = async route => {individual.push(route); return {value: 3};};
    let next;
    sandbox.patientApi = async (route, params) => {
      calls.push([route, structuredClone(params)]);
      return next;
    };
    let current = true;
    const plan = sandbox.registerReads(7, data, () => current);
    const waiting = plan.read("hc/deferred", {patient: 7});
    assert.equal((await plan.work("hc/active", {patient: 7})).value, 1);
    assert.equal(calls.length, 0);
    for (const changed of [{clinical_restricted: true}, {patient: {patient_id: 8, version: 2}},
      {patient: {patient_id: 7, version: 3}}, {mcs: {project_id: 12}}, {history: [{link_id: 2}]}]) {
      next = {...rest, ...changed};
      await assert.rejects(plan.prepare(), /患者情報/);
    }
    assert.deepEqual(individual, []);
    next = rest;
    const basic = sandbox.card("基本情報"), rx = sandbox.card("処方");
    rx.dataset.registerSection = "prescriptions";
    const work = sandbox.registerIndex([["本人", [basic, rx]]], "prescriptions", plan.prepare);
    const expand = button(work, "すべての登録内容を表示");
    expand.click(); expand.click();
    await settle();
    assert.equal(calls.length, 6);
    assert.deepEqual(calls.at(-1), ["hc/patient", {patient: 7, register: "1", register_focus: "rest", actor: 3}]);
    assert.equal(basic.parentNode.hidden, false);
    assert.equal((await waiting).value, 2);
    assert.equal((await plan.read("hc/deferred", {patient: 7})).value, 3);
    assert.deepEqual(individual, ["hc/deferred"]);
    const core = sandbox.registerCore, meta = home.meta, modules = home.modules;
    try {
      const draft = sandbox.card("処方"), field = document.createElement("input");
      draft.dataset.registerSection = "prescriptions";
      const band = sandbox.prescriptionAllergies(7, {items: []});
      draft.append(field, band);
      home.meta = {modules: [{name: "demo", label: "薬局"}]};
      home.modules = {demo: {patient: () => [draft]}};
      let rendered;
      sandbox.registerCore = (id, fresh) => {
        rendered = fresh.patient.allergies;
        return [7, 4, 4].map(count => Array.from({length: count}, () => sandbox.card("最新情報")));
      };
      const active = () => true;
      active.workTarget = {section: "prescriptions"};
      const view = sandbox.registerView(7, data, active);
      assert.ok(button(view, "医療保険・介護保険"));
      assert.ok(button(view, "伝達と確認"));
      assert.equal(button(view, "受け取った文書"), null);
      assert.equal(rendered, undefined);
      next = Promise.resolve({...rest, patient: {...rest.patient, version: 3}});
      button(view, "すべての登録内容を表示").click();
      await settle();
      assert.match(view.querySelector(".state-note").textContent, /患者情報が変わりました/);
      let release;
      let finishRead;
      sandbox.api = () => new Promise(resolve => {finishRead = resolve;});
      const reload = band.reload();
      next = rest;
      button(view, "アレルギー・副作用歴").click();
      await settle();
      assert.equal(rendered, undefined);
      finishRead({patient: {...rest.patient, allergies: {items: [{kind: "allergy", cause: "合成新規"}]}}});
      await reload;
      assert.match(content(band), /合成新規/);
      next = new Promise(resolve => {release = resolve;});
      button(view, "アレルギー・副作用歴").click();
      band.updateFor(7, {items: [{kind: "allergy", cause: "合成項目"}]});
      release(rest);
      await settle();
      assert.equal(rendered, undefined);
      assert.match(content(band), /合成項目/);
      assert.match(view.querySelector(".state-note").textContent, /もう一度/);
      next = new Promise(resolve => {release = resolve;});
      button(view, "アレルギー・副作用歴").click();
      field.value = "入力中";
      field.focus();
      release({...rest, patient: {...rest.patient, allergies: {items: [{cause: "合成項目"}]}}});
      await settle();
      assert.equal(rendered.items[0].cause, "合成項目");
      assert.equal(document.activeElement, field);
      assert.equal(field.value, "入力中");
      assert.ok(!view.querySelector(".state-note"));
      button(view, "アレルギー・副作用歴").click();
      assert.equal(document.activeElement.textContent, "最新情報");
    } finally {
      sandbox.registerCore = core; home.meta = meta; home.modules = modules;
    }
    const stale = sandbox.registerReads(7, data, () => current);
    const opening = stale.prepare();
    current = false;
    assert.equal(await opening, false);
    assert.equal(sandbox.registerReads(7, {...data, register_focus: null}, () => true).prepare, undefined);
  } finally {
    Object.assign(home, before);
    sandbox.api = oldApi; sandbox.patientApi = oldPatient;
  }
}

async function checkRecordProblems() {
  const run = code => vm.runInContext(code, sandbox), before = sandbox.fetch;
  {
    const form = document.createElement("form");
    const first = document.createElement("input"), next = document.createElement("input");
    first.setAttribute("aria-describedby", "previous-hint");
    const panels = run("tabbedPanels")([["one", "本人", [first]], ["two", "連絡先", [next]]], "two");
    for (const panel of panels.node.querySelectorAll(".tabbed-panel")) panel.classList.add("tabbed-panel");
    const jump = document.createElement("button"), problems = run("formProblems")(form, jump);
    form.append(problems.summary, panels.node, jump);
    problems.show([{input: first, text: "条件1"}, {input: first, text: "条件2"}, {input: next, text: "条件3"}]);
    assert.match(content(problems.summary), /本人　条件1 条件2[\s\S]*連絡先　条件3/);
    assert.equal(problems.summary.querySelectorAll("button").length, 2);
    assert.match(jump.getAttribute("aria-label"), /2か所/);
    jump.click(); assert.equal(panels.current(), "one"); assert.equal(document.activeElement, first);
    form.listeners.input({target: first});
    assert.equal(first.getAttribute("aria-describedby"), "previous-hint");
    assert.doesNotMatch(content(problems.summary), /条件[12]/);
    assert.match(jump.textContent, /1か所/);
    jump.click(); assert.equal(panels.current(), "two"); assert.equal(document.activeElement, next);
    form.listeners.input({target: next});
    assert.equal(jump.hidden, true); assert.equal(problems.summary.hidden, true);
    assert.equal(form.querySelectorAll(".field-problem").length, 0);
  }
  const home = run("hc"), actor = home.actor;
  try {
    // Registration validation runs after operator selection, including when the preceding suite signed out.
    home.actor = 1;
    const form = run('recordForm("patient", PATIENT_FORM, null, () => {}, {groups: PATIENT_GROUPS, keypersons: keypersonsEditor()})');
    const post = () => form.onsubmit({preventDefault() {}});
    const field = key => form.querySelector(`[name="${key}"]`);
    field("preferred_contact").value = "patient"; field("preferred_contact").listeners.change();
    assert.equal(field("phone").getAttribute("aria-required"), "true");
    // A number typed in full width is shown as it will be saved before the review.
    field("phone").value = "０９０ー１２３４－５６７８"; field("phone").listeners.change();
    field("postal_code").value = "１２３−４５６７"; field("postal_code").listeners.change();
    assert.equal(field("phone").value, "090-1234-5678");
    assert.equal(field("postal_code").value, "123-4567");
    field("phone").value = ""; field("postal_code").value = "";
    const issue = (key, value, id = "") => run("recordIssueText")({code: "invalid_fields", fields: [key]}, key,
      {value, id, maxLength: -1, type: key === "birth_date" ? "date" : "text", tagName: "INPUT"}, "項目");
    assert.match(issue("birth_date", "2999-01-01"), /1900年1月1日から今日まで/);
    // Without a start date, the end is compared with the first visit.
    const periodForm = run('recordForm("patient", PATIENT_FORM, {patient_id: 7, version: 1, first_visit_on: "2026-11-08", care_ended_on: "2026-11-05"}, () => {}, {groups: PATIENT_GROUPS})');
    const start = periodForm.querySelector('[name="care_started_on"]');
    const end = periodForm.querySelector('[name="care_ended_on"]');
    const label = start.parentNode.firstChild;
    assert.match(content(label), /要確認.*初回の訪問日.*11月8日/);
    end.value = "2026-11-08"; end.listeners.input({target: end});
    assert.doesNotMatch(content(label), /要確認/);
    assert.match(content(label), /空欄なら初回の訪問日/);
    const early = () => run("recordIssueText")({code: "invalid_fields", fields: ["care_ended_on"]}, "care_ended_on", field("care_ended_on"), "終了日");
    field("care_ended_on").value = "2026-01-05"; field("care_started_on").value = "";
    assert.equal(early(), "終了日は初回の訪問日以降の日付を選んでください。");
    field("care_started_on").value = "2026-01-10";
    assert.equal(early(), "終了日は開始日以降の日付を選んでください。");
    // A year typed with too many digits is refused as a date, with or without a start.
    field("care_ended_on").value = "20260-01-05";
    for (const start of ["2026-01-10", ""]) {
      field("care_started_on").value = start;
      assert.equal(early(), "終了日の年・月・日を確かめてください。");
    }
    field("care_ended_on").value = field("care_started_on").value = "";
    assert.match(issue("cause", "合成の原因", "hc-allergy-cause-1"), /同じ原因の記録がすでにあります/);
    assert.match(issue("cause", "あ".repeat(101), "hc-allergy-cause-1"), /長さと内容/);
    assert.doesNotMatch(issue("cause", "合成の原因", "hc-incident-cause-1"), /同じ原因/);
    assert.match(issue("name", "合成病名", "hc-condition-name-1"), /既往歴の病名は「現在の病名に戻す」/);
    assert.doesNotMatch(issue("name", "合成 患者", "hc-patient-name-1"), /既往歴/);
    // A review dialog's refused date is worded like the forms' problems, never left to the browser's bubble.
    const ended = run("reviewDate")("終了日", "", {min: "2026-03-01"});
    const said = validity => run("reviewIssueText")(Object.assign(ended.input, {validity}));
    assert.equal(said({valueMissing: true}), "終了日を選んでください。");
    assert.equal(said({rangeUnderflow: true}), "終了日は2026/03/01以降にしてください。");
    // A choice group is named by its legend, and a select or radio is chosen, never "入力".
    const group = run('el("fieldset", null, "patient-difference", el("legend", "生年月日（選択必須）"))');
    const radio = run('el("input", null, "", {type: "radio", name: "compare-birth_date"})');
    group.append(run('el("label")'));
    group.lastChild.append(radio);
    radio.validity = {valueMissing: true};
    assert.equal(run("reviewIssueText")(radio), "生年月日を選んでください。");
    const imported = run('recordForm("patient", PATIENT_FORM, {patient_id: 88, name: "合成 新規", preferred_contact: "patient", awaiting_phone: true}, () => {})');
    assert.equal(imported.querySelector('[name="phone"]').getAttribute("aria-required"), "false");
    const contact = imported.querySelector('[name="preferred_contact"]');
    contact.value = "facility"; contact.listeners.change();
    assert.equal(imported.querySelector('[name="contact_phone"]').getAttribute("aria-required"), "true");
    field("preferred_contact").value = "keyperson"; field("preferred_contact").listeners.change();
    assert.equal(field("kp-phone").getAttribute("aria-required"), "true");
    assert.equal(field("phone").getAttribute("aria-required"), "false");
    field("name").value = "合成 患者";
    field("kp-name").value = "合成 太郎"; field("kp-phone").value = "000";
    form.querySelector(".hc-keyperson-editor").querySelectorAll("button").at(-1).onclick();
    const second = key => form.querySelectorAll(`[name="kp-${key}"]`)[1];
    second("note").value = "合成 メモ";
    let writes = 0;
    sandbox.fetch = async (route, options) => {
      writes += 1;
      assert.equal(JSON.parse(options.body).values.keypersons[1].note, "合成 メモ");
      return reply({error: "invalid_fields", batch_index: 2, fields: ["phone"]}, false);
    };
    const summary = form.querySelector(".form-problems");
    await post();
    assert.equal(writes, 0, "a note-only row cannot disappear from a successful creation");
    assert.equal(document.activeElement, summary);
    assert.equal(second("name").getAttribute("aria-invalid"), "true");
    second("name").value = "合成 次郎"; second("phone").value = "abc";
    await post();
    assert.equal(writes, 1);
    assert.equal(second("name").getAttribute("aria-invalid"), null);
    assert.equal(field("phone").getAttribute("aria-invalid"), null);
    assert.equal(second("phone").getAttribute("aria-invalid"), "true");
    assert.ok(second("phone").getAttribute("aria-describedby"));
    assert.match(content(summary), /キーパーソン2番/);
    summary.querySelector("button").click();
    assert.equal(document.activeElement, second("phone"));
    second("phone").value = "111"; form.listeners.input({target: second("phone")});
    assert.equal(summary.hidden, true);
    assert.equal(second("phone").getAttribute("aria-describedby"), null);
    let release;
    sandbox.fetch = () => {writes += 1; return new Promise((_, reject) => {release = reject;});};
    const sending = post();
    await post(); release(new Error("lost answer")); await sending; await post();
    assert.equal(writes, 2, "busy and unknown registration cannot be resubmitted");
    assert.match(content(form), /二重に登録しない/);
    assert.ok(form.dataset.unsaved, "the uncertain registration retains its draft");
    form.isConnected = false;
    run("editingControls(document.body)");
  } finally {sandbox.fetch = before; home.actor = actor;}
}

async function checkMeetingForms() {
  const run = code => vm.runInContext(code, sandbox), before = sandbox.api;
  const prior = run("({staff: hc.staff, meta: hc.meta, assignmentRevision: hc.assignmentRevision})");
  try {
    run('hc.staff = [{staff_id: 7, name: "合成", active: true}, {staff_id: 9, name: "合成", active: false}];' +
        'hc.meta = {...hc.meta, meeting_kinds: {"core.care_team_meeting": "サービス担当者会議", "core.discharge_conference": "退院前カンファレンス"},' +
        'meeting_attendance: {attend: "出席"}, meeting_reasons: {new: "新規"}, visit_kinds: {"core.other": "その他の訪問"}}');
    sandbox.api = async () => {throw new Error("synthetic");};
    const form = run('meetingForm(1, {staff_ids: [9], caremanager_organization_id: 2, kind: "core.care_team_meeting"}, () => {})');
    await settle();
    const field = name => form.querySelector(`[name="${name}"]`);
    assert.equal(field("discharge_planned_on").closest(".hc-group").hidden, true);
    assert.equal(field("attendance").closest(".hc-group").hidden, false);
    assert.equal(field("caremanager_organization_id").value, "2");
    assert.equal(field("caremanager_organization_id").disabled, true);
    field("attendance").value = "attend";
    field("kind").value = "core.discharge_conference"; field("kind").onchange();
    assert.equal(field("discharge_planned_on").closest(".hc-group").hidden, false);
    assert.equal(field("attendance").closest(".hc-group").hidden, false);
    assert.match(content(form), /職員ID 7/);
    field("attendee").checked = true;
    const values = run("formValues")(form, [["staff_ids", "", "attendees"], ["caremanager_organization_id", "", "organization"]]);
    assert.deepEqual([...values.staff_ids], [7, 9]);
    assert.equal(values.caremanager_organization_id, 2);
    const org = field("caremanager_organization_id"), retry = button(form, "もう一度読み込む");
    assert.ok(retry && !retry.hidden && !retry.closest("label"));
    const choices = [{organization_id: 3, name: "合成居宅"}, {organization_id: 4, name: "合成居宅"}];
    sandbox.api = async () => ({items: [...choices, null]});
    await retry.onclick();
    assert.ok(org.disabled && !retry.hidden);
    assert.deepEqual(org.options.map(item => item.value), ["", "2"], "reject a partial list as a whole");
    let finish, reads = 0;
    sandbox.api = kind => {
      assert.equal(kind, "hc/organizations");
      reads++;
      return new Promise(resolve => {finish = resolve;});
    };
    const reading = retry.onclick();
    await retry.onclick();
    assert.equal(reads, 1);
    field("conveyed_note").focus();
    field("conveyed_note").value = "合成の追記";
    finish({items: [...choices, choices[0]]}); await reading;
    assert.equal(document.activeElement, field("conveyed_note"));
    assert.equal(field("conveyed_note").value, "合成の追記");
    assert.equal(org.value, "2");
    assert.ok(!org.disabled && retry.hidden);
    assert.deepEqual(org.options.map(item => item.value), ["", "2", "3", "4"]);
    assert.match(org.options[2].textContent, /事業所ID 3/);
    assert.match(org.options[3].textContent, /事業所ID 4/);
    sandbox.api = async () => ({items: []});
    const empty = run("meetingForm")(1, null, () => {});
    await settle();
    assert.match(content(empty), /選べる事業所はありません/);
    assert.ok(button(empty, "もう一度読み込む").hidden);
    sandbox.api = async () => {throw new Error("synthetic");};
    const stale = run("meetingForm")(1, {caremanager_organization_id: 2}, () => {});
    await settle();
    const oldRetry = button(stale, "もう一度読み込む");
    const note = stale.querySelector('[name="conveyed_note"]');
    note.value = "合成メモ";
    run("hc").assignmentRevision = (prior.assignmentRevision || 0) + 1;
    sandbox.api = async () => {reads++; return {items: choices};};
    oldRetry.focus();
    await oldRetry.onclick();
    assert.equal(reads, 1, "a stale form cannot retry outside its range");
    assert.ok(oldRetry.hidden);
    assert.match(content(document.activeElement), /登録内容を開き直してください/);
    assert.equal(note.value, "合成メモ");
    assert.equal(stale.querySelector('[name="caremanager_organization_id"]').value, "2");
    const review = run('firstVisitReview([], "2026-01-10", [{staff_id: 7, start_time: "09:30", status: "planned", kind: "core.other"}])');
    assert.equal(review.accept, "別の訪問を追加");
    assert.match(review.fields[1][1], /09:30.*合成/);
    assert.equal(review.collect().staff_id, null, "the first staff member is never chosen by default");
    assert.equal(review.controls[0].querySelector('[name="kind"]').required, true);
  } finally {
    Object.assign(run("hc"), prior);
    sandbox.api = before;
  }
}
async function checkConditionAllergyDisplay() {
  const run = code => vm.runInContext(code, sandbox);
  // Active rows show their causes; a checked-and-none kind says so with its day; an unchecked kind says it was never
  // checked (never "なし"), and only an unread state says nothing.
  const allergies = {items: [{kind: "allergy", cause: "合成ペニシリン", symptom: "発疹"}],
                     none: {side_effect: {confirmed_on: "2026-01-15"}}};
  sandbox.__a = allergies;
  const lines = run("allergyLines(__a)");
  assert.match(lines.join(" "), /合成ペニシリン/);
  assert.match(lines.join(" "), /副作用：確認してなし/);
  const empty = run("allergyLines({items: [], none: {}})");
  assert.deepEqual([...empty], ["アレルギー：確認の記録なし", "副作用：確認の記録なし"], "unregistered never claims なし");
  assert.equal(run("allergyLines(undefined)").length, 0, "an unread state is not shown as unchecked");
  assert.equal(run("allergyNotice(undefined)"), null);
  // Every band takes the state from one judgement: a check that found nothing is not a missing check.
  const states = data => {sandbox.__s = data; return [...run("allergyStates(__s)")].map(row => [row.kind, row.state, row.cls]);};
  assert.deepEqual(states(allergies), [["allergy", "registered", "hc-caution"], ["side_effect", "none", "hc-quiet"]]);
  assert.deepEqual(states({items: [], none: {}}), [["allergy", "unchecked", "hc-quiet"], ["side_effect", "unchecked", "hc-quiet"]]);
  assert.deepEqual(states(undefined), []);
  delete sandbox.__s;
  const unchecked = run('allergyNotice({items: [], none: {}}, "visit-caution", "visit-line")');
  assert.equal(unchecked.className, "visit-line", "an unchecked state is stated quietly, not as a warning");
  assert.equal(unchecked.textContent, "アレルギー・副作用：確認の記録なし", "both kinds unchecked take one line");
  const half = run('allergyNotice({items: [], none: {allergy: {confirmed_on: "2026-01-15"}}}, "visit-caution", "visit-line")');
  assert.match(half.textContent, /アレルギー：確認してなし.*／　副作用：確認の記録なし/);
  assert.equal(run('allergyNotice(__a, "visit-caution", "visit-line")').className, "visit-caution");
  const patient = {name: "合成 恵", patient_id: 12};
  const overview = data => run("patientAlerts")({...patient, allergies: data}, []);
  const rowsOf = node => node.children.map(pair => pair.children.map(child => child.textContent));
  assert.equal(overview(undefined), null, "missing information is not an unchecked record");
  const neither = overview({items: [], none: {}});
  assert.deepEqual(rowsOf(neither), [["アレルギー・副作用", "確認の記録なし"]]);
  assert.equal(neither.classList.contains("has-alert"), false);
  const oneKind = overview({items: [], none: allergies.none});
  assert.deepEqual(rowsOf(oneKind)[0], ["アレルギー", "確認の記録なし"]);
  assert.equal(rowsOf(oneKind)[1][0], "副作用");
  assert.match(rowsOf(oneKind)[1][1], /確認してなし.*1\/15/);
  const several = overview({items: [...allergies.items, {kind: "allergy", cause: "合成の成分B", symptom: "合成所見"}],
    none: allergies.none});
  assert.equal(several.classList.contains("has-alert"), true);
  assert.deepEqual(rowsOf(several)[0], ["アレルギー", "合成ペニシリン：発疹\n合成の成分B：合成所見"]);
  assert.deepEqual(rowsOf(several)[1], rowsOf(oneKind)[1], "the date belongs to the other kind");
  // An ended condition can come back: the history row offers to reopen it, the editor's read-only list does not.
  const ended = {condition_id: 3, version: 2, name: "合成既往", source: "other", ended_on: "2026-03-01"};
  const history = run("renderConditions")(patient, [ended], () => {});
  const reopen = history.at(-1).querySelectorAll("button").find(node => node.textContent === "現在の病名に戻す");
  assert.ok(reopen, "a history row has a way back to the current list");
  assert.equal(run("conditionEntry")(patient, ended).querySelectorAll("button").length, 0);
  const groups = run("renderAllergies")(patient, allergies, () => {});
  assert.match(content(groups[0]), /合成ペニシリン/);
  assert.doesNotMatch(content(groups[0]), /確認してなし/);
  assert.match(content(groups[1]), /確認してなし/);
  const prior = sandbox.api;
  let resolve;
  try {
    sandbox.api = () => new Promise(done => {resolve = done;});
    const notice = run("prescriptionAllergies(12)");
    notice.updateFor(13, allergies);
    assert.doesNotMatch(content(notice), /合成ペニシリン/, "copying to another patient never shares the original warning");
    notice.updateFor(12, allergies);
    resolve({patient: {allergies: {items: [], none: {}}}});
    await settle();
    assert.match(content(notice), /合成ペニシリン/, "a slower initial read cannot erase a saved cause");
    notice.updateFor(12, undefined);
    assert.match(content(notice), /読み込めません/);
    assert.doesNotMatch(content(notice), /確認してなし/);
    notice.updateFor(12, {items: [], none: {}});
    assert.match(content(notice), /アレルギー・副作用：確認の記録なし/);
    assert.equal(notice.children.length, 1);
    notice.updateFor(12, {items: [], none: {allergy: {confirmed_on: "2026-12-12"}}});
    assert.equal(notice.children.length, 2);
    assert.match(content(notice), /アレルギー：確認してなし[\s\S]*副作用：確認の記録なし/);
    assert.doesNotMatch(content(notice), /合成ペニシリン/);
  } finally {sandbox.api = prior;}
  // The visit card carries the primary condition and the allergy causes where staff look first.
  const card = run(`visitCard({patient_id: 1, patient_name: "合成 花子", kind: "pharmacy.home_visit", status: "planned",
    staff_name: "", start_time: "10:00", primary_condition: "合成型糖尿病",
    allergies: {items: [{kind: "allergy", cause: "合成ペニシリン", symptom: ""}], none: {}}})`);
  const flat = node => [node.textContent, ...node.children.map(flat)].join("\n");
  const text = flat(card);
  assert.match(text, /主な病名 合成型糖尿病/);
  assert.match(text, /合成ペニシリン/);
}

// A confirmed visit record goes to the chart in two steps (the button and its review). The review shows the items of the
// read that gave the digest; the text arrives only with its output record; the "copied to the chart" mark is set only
// by its own button, with the digest of the copy. A correction and a changed name are told apart, a mark is undone by
// a reversal, a changed record copies nothing, a refused clipboard leaves the text selectable, and a write stops when
// the screen moves to another patient.
async function checkChartCopy() {
  const run = code => vm.runInContext(code, sandbox);
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction, showNotice: sandbox.showNotice,
    navigator: sandbox.navigator};
  const before = run("({actor: hc.actor, staff: hc.staff, patient: hc.patient, meta: hc.meta, readOnly: hc.readOnly})");
  const record = {record_id: 21, patient_id: 1, visit_id: 5, version: 2, status: "confirmed", visit_date: "2026-12-01",
    start_time: "10:00", visit_kind: "pharmacy.home_visit", visit_status: "done", staff_name: "合成 一郎",
    adherence: "朝の飲み忘れが2回", leftover: "", leftover_none: 0, patient_specific: "合成の確認結果"};
  const digest = "c".repeat(64), text = "患者名 合成 花子\n服用の状況: 朝の飲み忘れが2回";
  const review = {header: [["患者名", "合成 花子"], ["訪問日", "2026-12-01"], ["担当", "合成 事務"], ["確定した薬剤師", "合成 一郎"]],
    fields: [["服用の状況", "朝の飲み忘れが2回"], ["患者個別の確認結果", "合成の確認結果"]]};
  const mark = {copy_id: 31, record_id: 21, patient_id: 1, record_version: 2, digest, reverses: null, actor_staff_id: 1,
    created_at: 1797000000, reversed: false};
  let state = {record_id: 21, patient_id: 1, version: 2, status: "confirmed", digest, review, mark: null,
    corrected: false, text_changed: false, changed: false};
  const posts = [], reviews = [], copied = [];
  let refuse = false, onReview = () => true;
  sandbox.api = async (path, params) => {
    assert.equal(path, "hc/pharmacy/chart-copy");
    assert.equal(params.id, 21);
    return {record: structuredClone(state)};
  };
  sandbox.hcPost = async (op, body, options = {}) => {
    posts.push([op, JSON.parse(JSON.stringify(body))]);
    let answer;
    if (op === "pharmacy/chart-copy.text") {
      answer = {record: {record_id: body.id, version: body.expected_version, digest: body.expected_digest, text}};
    } else if (op === "pharmacy/chart-copy.mark") {
      state = {...state, mark: {...mark, record_version: body.expected_version, digest: body.expected_digest},
        corrected: false, text_changed: false, changed: false};
      answer = {record: state.mark};
    } else {
      state = {...state, mark: null, corrected: false, text_changed: false, changed: false};
      answer = {record: {...mark, copy_id: 32, reverses: body.id}};
    }
    if (options.verify && !options.verify(answer)) throw Object.assign(new Error("確認できません"), {code: "outcome_unknown", fields: []});
    return answer;
  };
  sandbox.reviewAction = async shown => {reviews.push(shown); return onReview(shown);};
  sandbox.showNotice = () => {};
  sandbox.navigator = {clipboard: {async writeText(value) {if (refuse) throw new Error("NotAllowedError"); copied.push(value);}}};
  run('hc.actor = 1; hc.patient = 1; hc.staff = [{staff_id: 1, name: "合成 一郎", active: true, qualifications: ["pharmacy.pharmacist"]}]');
  const show = async shown => {
    const box = run("pharmacyChartCopy")(shown, async () => {});
    document.body.append(box);
    await settle();
    return box;
  };
  try {
    run('hc.readOnly = false; hc.meta = {...hc.meta, write_level: "read_only"}');
    state = {...state, mark};
    const locked = await show(record);
    assert.match(content(locked), /第2版を薬歴へ写した/);
    assert.match(content(locked), /閲覧のみ/);
    assert.equal(button(locked, "要点を薬歴へ写す"), null);
    assert.equal(button(locked, "印を打ち消す"), null);
    assert.equal(posts.length, 0);
    locked.remove();
    state = {...state, mark: null};
    run('hc.meta.write_level = "nonclinical_write"');
    const box = await show(record);
    assert.match(content(box), /まだ薬歴へ写した印はありません/);
    assert.equal(button(box, "薬歴へ写したことを記録"), null, "nothing to mark before a copy");
    await button(box, "要点を薬歴へ写す").onclick(); await settle();
    assert.equal(reviews.length, 1);
    assert.match(reviews[0].title, /患者名を含めて薬歴へ写しますか/);
    const facts = Object.fromEntries(reviews[0].fields);
    assert.equal(facts["担当"], "合成 事務");
    assert.equal(facts["確定した薬剤師"], "合成 一郎");
    const items = content(reviews[0].controls[0]);
    for (const [, value] of review.fields) assert.ok(items.includes(value), value);
    assert.deepEqual(posts, [["pharmacy/chart-copy.text", {id: 21, expected_version: 2, expected_digest: digest}]]);
    assert.deepEqual(copied, [text]);
    assert.match(content(box), /「薬歴へ写したことを記録」を押してください/);
    assert.match(content(box), /まだ薬歴へ写した印はありません/, "copying never marks");

    // The mark names the copy: the text that was copied, even when the read now holds another one.
    state = {...state, digest: "e".repeat(64)};
    await button(box, "薬歴へ写したことを記録").onclick(); await settle();
    assert.deepEqual(posts.at(-1), ["pharmacy/chart-copy.mark", {id: 21, expected_version: 2, expected_digest: digest}]);
    assert.match(content(box), /第2版を薬歴へ写した/);
    state = {...state, digest};
    const marked = await show(record);
    assert.match(content(marked), /第2版を薬歴へ写した/);
    assert.equal(button(marked, "薬歴へ写したことを記録"), null, "the same content is marked once");

    // A correction and a changed name or day are told apart.
    const corrected = {...record, version: 3};
    state = {...state, version: 3, digest: "d".repeat(64), corrected: true, text_changed: true, changed: true};
    const later = await show(corrected);
    assert.match(content(later), /第2版を薬歴へ写した[\s\S]*この記録が訂正されています/);
    state = {...state, corrected: false};
    const renamed = await show(corrected);
    assert.match(content(renamed), /患者名や訪問日・担当の名前が変わっています/);
    assert.doesNotMatch(content(renamed), /訂正されています/);
    await button(later, "印を打ち消す").onclick(); await settle();
    assert.deepEqual(posts.at(-1), ["pharmacy/chart-copy.reverse", {id: 31}]);
    assert.match(reviews.at(-1).title, /印を打ち消しますか/);
    assert.match(content(later), /まだ薬歴へ写した印はありません/);

    // A record that changed since the screen was drawn copies nothing.
    let count = posts.length;
    state = {...state, version: 4};
    const stale = await show(corrected);
    assert.match(content(stale), /記録が変わりました/);
    assert.equal(button(stale, "要点を薬歴へ写す"), null);
    assert.equal(posts.length, count);

    // The screen moves to another patient while the review is open: nothing is written.
    state = {...state, version: 3};
    const moving = await show(corrected);
    onReview = () => {run("hc.patient = 2"); return true;};
    await button(moving, "要点を薬歴へ写す").onclick(); await settle();
    assert.equal(posts.length, count);
    assert.match(content(moving), /表示する患者や範囲が変わったため、操作を止めました/);
    run("hc.patient = 1");
    onReview = () => true;

    // A refused clipboard leaves the recorded text to select by hand.
    refuse = true;
    const manual = await show(corrected);
    manual.querySelector(".chart-copy-output").getClientRects = () => [{}];
    await button(manual, "要点を薬歴へ写す").onclick(); await settle();
    assert.equal(manual.querySelector("textarea").value, text);
    assert.match(content(manual), /クリップボードに入れられませんでした[\s\S]*出力は記録済みです/);

    // Another operator takes over: what the previous one copied, the text left to select and the mark offered for
    // that copy are dropped; the mark is for the operator who copied, and nothing is written for the new one.
    const offered = button(manual, "薬歴へ写したことを記録");
    assert.ok(offered, "the operator who copied may mark");
    count = posts.length;
    run('hc.actor = 2; hc.staff = [...hc.staff, {staff_id: 2, name: "合成 二郎", active: true, qualifications: ["pharmacy.pharmacist"]}]');
    manual.refreshActor(); await settle();
    assert.equal(manual.querySelector("textarea"), null, "the text to select by hand is gone");
    assert.equal(manual.querySelector(".chart-copy-output").childElementCount, 0);
    assert.equal(button(manual, "薬歴へ写したことを記録"), null, "no mark is offered to the new operator");
    await offered.onclick(); await settle();
    assert.equal(posts.length, count, "the old button writes nothing");
    assert.ok(button(manual, "要点を薬歴へ写す"), "the new operator can copy again");
    // A late rejection must not restore the old text even if the first operator has already returned.
    let rejectCopy;
    sandbox.navigator.clipboard.writeText = () => new Promise((resolve, reject) => {rejectCopy = reject;});
    const pending = button(manual, "要点を薬歴へ写す").onclick();
    await settle();
    run("hc.actor = 1");
    manual.refreshActor();
    run("hc.actor = 2");
    manual.refreshActor();
    rejectCopy(new Error("NotAllowedError"));
    await pending;
    await settle();
    assert.equal(manual.querySelector("textarea"), null);
    assert.equal(button(manual, "薬歴へ写したことを記録"), null);
    assert.doesNotMatch(content(manual), /クリップボードに入れられませんでした/);
    run("hc.actor = 1");
    for (const node of [box, marked, later, renamed, stale, moving, manual]) node.remove();
  } finally {
    Object.assign(sandbox, saved);
    if (!saved.navigator) delete sandbox.navigator;
    Object.assign(run("hc"), before);
  }
}

// Without permission to write, an absence and the record of its bulk cancellation are still read. Nothing offers to undo it.
async function checkReadOnlyAbsences() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home}, saved = {api: sandbox.api, hcPost: sandbox.hcPost};
  const box = document.createElement("div"), reads = [];
  const absence = {absence_id: 3, kind: "hospital", started_on: "2026-12-10", ended_on: null, version: 4, note: "合成の記録"};
  document.body.append(box);
  try {
    sandbox.hcPost = async () => {throw new Error("nothing is written");};
    sandbox.api = async (kind, params) => {
      reads.push([kind, {...params}]);
      if (kind === "hc/patient") return {patient: {patient_id: 7, name: "合成 例"}, absences: [absence]};
      if (kind === "hc/visit-batches") return {items: [{absence_id: 3, batch_id: 9, at: 1793491200, item_count: 2, status: "confirmed"}]};
      if (kind === "hc/history/batch") return {kind: "core.absence", kind_label: "不在のまとめての取り消し", visits: [1, 2], entries: []};
      throw new Error("unexpected " + kind);
    };
    const show = async attrs => {
      Object.assign(home, {actor: 1, scope: "all", scopeResolved: null, ...attrs});
      const data = await sandbox.api("hc/patient", {patient: 7});
      const {section} = run("patientAbsenceSection")(7, data, () => true);
      box.replaceChildren(section);
      await settle();
      return ["＋ 不在期間を登録する", "訂正", "最終日を記録", "期間内の予定を取り消す", "元に戻す"].filter(name => button(box, name));
    };
    for (const attrs of [{readOnly: false, meta: {...home.meta, write_level: "read_only"}}, {readOnly: true, meta: {...home.meta, write_level: "nonclinical_write"}}]) {
      assert.deepEqual(await show(attrs), []);
      assert.match(content(box), /入院[\s\S]*現在[\s\S]*合成の記録[\s\S]*2件取り消し/);
      reads.length = 0;
      const record = box.querySelectorAll("details").find(node => /^この取り消しの記録（操作番号 9）/.test(content(node).trim()));
      record.open = true;
      await record.ontoggle();
      assert.deepEqual(reads, [["hc/history/batch", {id: 9}]]);
      assert.match(content(record), /対象の訪問番号\s*1、2/);
    }
    // The intended path stays with those who may write.
    assert.deepEqual(await show({readOnly: false, meta: {...home.meta, write_level: "nonclinical_write"}}),
      ["＋ 不在期間を登録する", "訂正", "最終日を記録", "期間内の予定を取り消す", "元に戻す"]);
  } finally {
    box.remove();
    Object.assign(sandbox, saved);
    for (const key of Object.keys(home)) if (!(key in before)) delete home[key];
    Object.assign(home, before);
  }
}

// 患者情報の編集。大分類は登録内容と同じ目次で、どの区分も画面に残る。
async function withProfileEditor(section, check) {
  const run = code => vm.runInContext(code, sandbox), hc = run("hc"), before = {...hc};
  const saved = {hcPost: sandbox.hcPost, active: document.activeElement};
  const schema = {pages: [
    {key: "basic", title: "本人・連絡先", groups: [{title: "依頼元", rows: [[
      {key: "requester_phone", label: "依頼元の電話", kind: "tel", limit: 40}]]}]},
    {key: "medication", title: "服薬", groups: [{title: "残薬", rows: [[
      {key: "remaining_until", label: "残薬の最終日", kind: "date"}, {key: "remaining_note", label: "残薬のメモ", kind: "textarea", limit: 400}]]}]},
    {key: "living", title: "生活", groups: [{title: "住まい", rows: [[
      {key: "living_note", label: "住まいのメモ", kind: "text", limit: 100}]]}]},
  ]};
  const patient = {patient_id: 9, name: "合成 花子", version: 2, status: "active", profile: {}, conditions: [],
    allergies: {items: [], none: {}}};
  Object.assign(hc, {actor: 1, patient: 9, readOnly: false, enabled: true, scope: "all"});
  const editor = run("patientEditor")(patient, schema, () => true, section);
  document.body.append(editor);
  try {
    await check({editor, hc, schema, form: editor.querySelector("form")});
  } finally {
    for (const control of sandbox.editingControls(editor)) sandbox.trackEditor(control, false);
    editor.remove();
    sandbox.hcPost = saved.hcPost;
    document.activeElement = saved.active;
    for (const key of Object.keys(hc)) if (!(key in before)) delete hc[key];
    Object.assign(hc, before);
  }
}

async function checkProfileIndex() {
  await withProfileEditor("living", async ({editor}) => {
    document.activeElement = document.body;
    await runTimers();
    assert.equal(content(document.activeElement).trim(), "生活", "the chosen part is where the editor starts");
    assert.equal(editor.querySelectorAll(".tab").length, 0);
    const parts = editor.querySelectorAll(".profile-section");
    assert.deepEqual(parts.map(part => part.querySelector("h3").textContent), ["本人・連絡先", "服薬", "生活"]);
    assert.ok(parts.every(part => !part.hidden && !part.parentNode.hidden), "every part stays on the page");
    const index = editor.querySelector(".ledger-index");
    assert.match(content(index.querySelector("summary")), /患者情報の目次/);
    const note = editor.querySelector('[name="profile-living_note"]');
    note.value = "合成の入力";
    index.open = true;
    button(index, "服薬").click();
    assert.equal(index.open, false);
    assert.ok(document.activeElement === parts[1].querySelector("h3"));
    assert.equal(note.value, "合成の入力");
  });
  for (const [focused, moves] of [["body", true], ["input", false]]) await withProfileEditor("", async ({editor}) => {
    document.activeElement = focused === "body" ? document.body : editor.querySelector('[name="name"]');
    await runTimers();
    assert.equal(document.activeElement === editor.querySelector(".ledger-index").querySelector("summary"), moves);
  });
}

// 閉じた区分の欄が保存で断られたら、入力を残したまま区分を開いてその欄へ移る。
async function checkHiddenProfileProblem() {
  await withProfileEditor("", async ({editor, form}) => {
    await runTimers();
    const field = name => editor.querySelector(`[name="profile-${name}"]`);
    const type = (input, value) => {input.value = value; input.dispatchEvent(new StubEvent("input", {bubbles: true}));};
    const until = field("remaining_until"), group = until.closest("details"), posts = [];
    const save = async error => {
      sandbox.hcPost = async (op, body) => {posts.push([op, body]); throw Object.assign(new Error("合成の拒否"), error);};
      await form.onsubmit({preventDefault() {}});
      await settle();
    };
    type(field("remaining_note"), "合成の残薬メモ");
    type(field("living_note"), "合成の住まい");
    type(until, "2026-02-01");
    group.tagName = "DETAILS"; // The browser's tagName used by revealEditorField.
    group.open = false;
    editor.querySelector('[type="submit"]')?.focus();
    await save({code: "invalid_fields", fields: ["profile_remaining_until"]});
    assert.equal(posts.length, 1);
    assert.equal(group.open, true, "the closed part opens");
    assert.ok(document.activeElement === until, "the focus is on the refused field");
    assert.equal(until.getAttribute("aria-invalid"), "true");
    const summary = editor.querySelector(".form-problems");
    assert.equal(summary.hidden, false, "the list of every problem stays");
    assert.match(content(summary), /服薬.*残薬の最終日.*確認してください/s);
    assert.deepEqual(["remaining_note", "living_note", "remaining_until"].map(name => field(name).value),
      ["合成の残薬メモ", "合成の住まい", "2026-02-01"]);
    assert.equal(form.dataset.unsaved, "true");
    // 基本情報の欄も同じ。直せばエラーは消え、ほかの入力は残る。
    type(until, "2026-02-02");
    assert.equal(summary.hidden, true);
    await save({code: "invalid_fields", fields: ["name"]});
    assert.ok(document.activeElement === editor.querySelector('[name="name"]'));
    assert.equal(field("living_note").value, "合成の住まい");
  });
  // ほかの記録のフォームは、今まで通りエラーの一覧へ移る。
  const original = sandbox.hcPost, hc = vm.runInContext("hc", sandbox), actor = hc.actor;
  // 訪問のフォームも誤りへ移るボタンを持つが、自動では移らない。
  // 移るかどうかは記録の種類ではなく、呼び出す画面が選ぶ。
  for (const [kind, options, moves] of [["organization", {}, false], ["organization", {arrange: () => {}}, false],
    ["patient", {arrange: () => {}}, false], ["organization", {arrange: () => {}, openProblem: true}, true]]) {
    const form = vm.runInContext("recordForm", sandbox)(kind, [["name", "名称（必須）", "text"]], null, () => {}, options);
    document.body.append(form);
    try {
      hc.actor = 1;
      sandbox.hcPost = async () => {throw Object.assign(new Error("合成の拒否"), {code: "invalid_fields", fields: ["name"]});};
      await form.onsubmit({preventDefault() {}});
      await settle();
      assert.ok(document.activeElement === form.querySelector(moves ? '[name="name"]' : ".form-problems"));
    } finally {
      sandbox.trackEditor(form, false);
      form.remove();
      sandbox.hcPost = original;
      hc.actor = actor;
    }
  }
}

module.exports = [
  direct(checkFacilityKindForm),
  direct(checkKeypersonContacts),
  direct(checkRecordProblems),
  direct(checkMeetingForms),
  direct(checkInitialConditions),
  direct(checkPatientProfile),
  direct(checkPatientFiles),
  collected("the patient editor lists its parts in the register's table of contents", checkProfileIndex),
  collected("a refused field inside a closed part of the patient editor opens and keeps every input", checkHiddenProfileProblem),
  direct(checkRecordActions),
  direct(checkSheetPrescriptions),
  direct(checkRegisterNavigation),
  direct(checkDeferredRegisterReads),
  direct(checkConditionAllergyDisplay),
  whenPharmacy(direct(checkChartCopy)),
  collected("V5-10 書込みを許可していない構成では不在の記録を読むだけにする", checkReadOnlyAbsences),
];
