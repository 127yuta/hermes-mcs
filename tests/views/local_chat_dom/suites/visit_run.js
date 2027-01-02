"use strict";
const vm = require("node:vm"), assert = require("node:assert/strict");
const {document, sandbox, content, button, settle, realApi, reply, listeners, withoutTags, runTimers} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {visitParts, assertPendingVisitDraft} = require("./visit_parts");

// The synthetic DOM does not mark descendants disconnected when their container is removed.
function discardRunEditors(host, parts = visitParts()) {
  for (const editor of sandbox.editingControls(host)) sandbox.trackEditor(editor, false);
  parts.keep(host);
  parts.close();
}

// A failure to unregister a visit must not leave the next check using this actor or API.
function finishRun(host, restore, parts = visitParts()) {
  try {
    discardRunEditors(host, parts);
  } catch (error) {
    // A partial close may have left one of our controls registered. Keep the first failure.
    try {parts.close();} catch (cleanup) {
      throw new AggregateError([error, cleanup], [error.message, cleanup.message].join("\n"));
    }
    throw error;
  } finally {
    host.remove();
    restore();
  }
}

async function checkDisabledVisitQualification() {
  const hc = vm.runInContext("hc", sandbox), before = {...hc}, host = document.createElement("div");
  document.body.append(host);
  const patient = {patient_id: 7, name: "合成 花子"}, kind = "nursing.visit";
  const visit = {visit_id: 5, patient_id: 7, patient_name: patient.name, version: 3, status: "planned", kind,
    visit_date: "2026-12-23", staff_id: 2};
  const clerk = {staff_id: 1, active: true, name: "合成 事務", qualifications: ["core.clerk"]};
  const nurse = {staff_id: 2, active: true, name: "合成 看護", qualifications: ["nursing.nurse"]};
  try {
    Object.assign(hc, {enabled: true, readOnly: false, actor: 1, staff: [clerk, nurse], scope: "all",
      meta: {modules: [{name: "core"}], visit_kinds: {"core.other": "その他の訪問"},
        visit_kind_labels: {[kind]: "訪問看護", "nursing.carry": "事務連絡"}, done_requires: {},
        known_done_requires: {[kind]: ["nursing.nurse"]}, write_level: "clinical_confirm"}});
    const area = sandbox.visitRunCompletion(visit, host, () => {}, null, () => true, () => {}, () => {});
    const editor = row => sandbox.patientVisitForm(patient, row, () => {});
    const planned = editor(visit), completed = editor({...visit, status: "done"});
    const status = form => form.querySelector('[name="status"]');
    const option = (form, value) => [...status(form).children].find(row => row.value === value);
    const round = (row, staff = 2) => sandbox.roundCard({round_id: 3, round_date: visit.visit_date, version: 1,
      visits_digest: "synthetic", staff_id: staff, status: "planned", facility_id: 8, facility_name: "合成施設", visits: [row]});
    const batch = round(visit), complete = button(batch, "巡回を実施済みにする");
    host.append(area, planned, completed, batch);
    const finish = area.querySelector("form");
    assert.ok(finish.hidden);
    assert.ok(option(planned, "done").hidden && option(planned, "done").disabled);
    assert.equal(option(planned, "cancelled").disabled, false);
    assert.equal(status(completed).value, "done");
    assert.equal(option(completed, "done").hidden, false, "the stored status stays readable");
    assert.ok(option(completed, "cancelled").disabled);
    assert.ok(complete.hidden);
    const issue = batch.querySelector(".schedule-buttons").querySelector(".state-note");
    assert.equal(issue.hidden, false);
    assert.equal(button(batch, "巡回を取り消す").hidden, false);
    assert.equal(sandbox.canChangeDoneVisit("nursing.carry"), true, "a disabled kind may be unrestricted");
    assert.equal(planned.draftAccept(new Map([[status(planned), "done"]])), false);
    assert.equal([...editor(null).querySelector('[name="kind"]').children].some(item => item.value === kind), false);
    assert.equal(editor(visit).querySelector('[name="kind"]').value, kind);

    hc.actor = 2;
    for (const control of [finish, status(planned), status(completed), complete, issue]) control.refreshActor();
    assert.equal(finish.hidden, false);
    assert.equal(option(planned, "done").disabled, false);
    assert.equal(option(completed, "cancelled").disabled, false);
    assert.equal(complete.hidden, false);
    assert.equal(issue.hidden, true);
    assert.ok(planned.draftAccept(new Map([[status(planned), "done"]])));
    assert.equal(sandbox.canChangeDoneVisit(kind, clerk), false, "the performer must also qualify");
    assert.ok(button(round({...visit, staff_id: null}, 1), "巡回を実施済みにする").hidden);
    assert.equal(button(round({...visit, status: "done", staff_id: 1}), "巡回を実施済みにする").hidden, false);
    hc.meta.write_level = "clinical_draft";
    finish.refreshActor();
    assert.ok(finish.hidden);
    assert.equal(sandbox.canChangeDoneVisit("core.other"), true);
  } finally {
    finishRun(host, () => Object.assign(hc, before));
  }
}

async function checkVisitRun() {
  const run = code => vm.runInContext(code, sandbox), hc = run("hc");
  const saved = {meta: hc.meta, staff: hc.staff, actor: hc.actor, readOnly: hc.readOnly, enabled: hc.enabled, scope: hc.scope};
  const savedActions = {visitWork: sandbox.visitWork, reviewAction: sandbox.reviewAction, hcPost: sandbox.hcPost, api: sandbox.api};
  const box = document.createElement("div"), parts = visitParts();
  document.body.append(box);
  try {
    Object.assign(hc, {enabled: true, scope: "all", readOnly: false, actor: 1, staff: [{staff_id: 1, active: true, qualifications: []}],
      meta: {modules: [], visit_kinds: {care: "訪問"}, done_requires: {care: ["qualified"]}, write_level: "clinical_confirm"}});
    hc.meta.visit_purposes = {sample: "合成の目的"};
    const visit = {visit_id: 5, patient_id: 7, version: 3, status: "planned", kind: "care", visit_date: "2026-12-23",
      member_review: {patient_id: 7, count: 1, valid_for_seconds: 60, valid_until: run("Date.now()") / 1000 + 60},
      purposes: ["sample"], purpose_note: "合成の一言"};
    sandbox.api = withoutTags(async () => ({items: [{patient_id: 7, state: "open", body: "合成の申し送り",
      from_visit_id: 4, from_visit_date: "2026-12-22", target_id: 5, target_version: 3, order: "earlier"}]}));
    let updated, sent;
    sandbox.visitWork = () => ({
      control: (row, reload, afterSave) => {updated = afterSave; return null;},
      review: async () => null,
    });
    const start = run("visitRunButton")(visit, () => {}, {name: "合成 花子", phone: "000-1111", caution_note: "合成の注意",
      allergies: {items: []}});
    box.append(start);
    await start.onclick();
    parts.keep(box.querySelector(".visit-voice"));
    await settle();
    assert.match(content(box), /合成 花子/);
    // Allergies and the caution belong to the head: they stay in sight at every stage.
    const safety = box.querySelector(".visit-run-head").querySelector(".visit-run-safety");
    assert.match(content(safety), /アレルギー・副作用：確認の記録なし[\s\S]*注意事項　合成の注意/, "an unrecorded check is said, not left out");
    assert.equal(box.querySelector(".visit-run-body").querySelector(".visit-run-safety"), null);
    assert.match(content(box), /合成の目的、合成の一言/);
    assert.match(content(box), /関係機関で連携先 1件を確認/);
    assert.match(content(box), /合成の申し送り/);
    // Opening the already selected visit must not add another worklist row or read behind the visit.
    assert.equal(box.querySelector(".change-action"), null);
    assert.equal(box.querySelector(".contact-replies"), null);
    assert.match(content(box), /電話\s*000-1111/);
    assert.equal(box.querySelector(".visit-carryovers").querySelector("input"), null);
    const steps = box.querySelector(".visit-run-body").querySelector(".tabs");
    assert.equal(steps.getAttribute("aria-label"), "訪問の工程");
    const [prepare, onsite, followup] = steps.children;
    assert.deepEqual([...steps.children].map(tab => tab.textContent), ["行く前", "訪問中", "終えたら"]);
    assert.equal(prepare.getAttribute("aria-selected"), "true");
    assert.equal(followup.getAttribute("aria-disabled"), "true");
    followup.onclick();
    assert.equal(prepare.getAttribute("aria-selected"), "true", "cannot jump over the onsite checks");
    button(box, "訪問中へ").onclick();
    assert.match(document.activeElement.textContent, /訪問中/);
    assert.equal(onsite.getAttribute("aria-selected"), "true");
    assert.equal(followup.getAttribute("aria-disabled"), "false");
    button(box, "訪問を終える").onclick();
    assert.equal(followup.getAttribute("aria-selected"), "true");
    assert.equal(box.querySelector("form").hidden, true);
    hc.staff[0].qualifications.push("qualified");
    const form = box.querySelector("form");
    form.refreshActor();
    assert.equal(form.hidden, false);
    // Submit the same valid visit twice so missing input cannot mask a missing permission check.
    const sequence = [];
    sandbox.reviewAction = async () => {sequence.push("review"); return true;};
    sandbox.hcPost = async (op, body) => {sequence.push(op); sent = body; throw new Error("合成の失敗");};
    form.querySelector('[name="staff_id"]').value = "1";
    form.querySelector('[name="actual_start_time"]').value = "09:30";
    updated({visit_id: 5, version: 4, visit_tasks: {}});
    hc.meta.write_level = "clinical_draft";
    form.refreshActor();
    assert.equal(form.hidden, true);
    assert.equal(form.querySelector('[name="staff_id"]').value, "1");
    await form.onsubmit({preventDefault() {}});
    assert.deepEqual(sequence, [], "draft access must reach neither review nor submission");
    assert.equal(run("canChangeDoneVisit('other')"), true);
    hc.meta.write_level = "read_only";
    assert.equal(run("canChangeDoneVisit('other')"), false);
    assert.equal(run("visitRunButton")(visit, () => {}), null);
    hc.meta.write_level = "nonclinical_write";
    assert.ok(run("visitRunButton")(visit, () => {}));
    assert.equal(run("canChangeDoneVisit('care')"), false);
    hc.meta.write_level = "clinical_confirm";
    form.refreshActor();
    await form.onsubmit({preventDefault() {}});
    assert.deepEqual(sequence, ["review", "visit.update"]);
    assert.deepEqual([sent.id, sent.values.staff_id, sent.values.status], [5, 1, "done"]);
    assert.equal(sent.expected_version, 4);
    assert.equal(sent.values.actual_start_time, "09:30");
    assert.equal(form.querySelector('[name="actual_start_time"]').value, "09:30");
    button(box, "戻る").onclick();
    assert.match(document.activeElement.textContent, /訪問中/);
    await button(box, "閉じる").onclick();
    assert.equal(document.activeElement, start);
    assert.equal(run("visitRunButton")({...visit, status: "done"}), null);
    // Without a table (an older server) the completion stays; a table without the change leaves only its reason.
    const completion = transitions => {
      hc.meta.transitions = transitions;
      return run("visitRunCompletion")(visit, box, () => {}, null, () => true, () => {}, () => {});
    };
    for (const table of [undefined, {"core.visit": {planned: ["done", "cancelled"]}}])
      assert.ok(button(completion(table), "実施として記録"));
    const refused = completion({"core.visit": {planned: ["cancelled"]}});
    assert.equal(button(refused, "実施として記録"), null);
    assert.match(content(refused), /実施として記録できません/);
    // An open contact asks for a record or a reason; it never stops the completion.
    delete hc.meta.transitions;
    hc.meta.contact_skip_reasons = {urgent: "急な訪問"};
    const ask = run("visitRunCompletion")({...visit, version: 4, contact: {state: "none", ask_before_done: true}},
      box, () => {}, null, () => true, () => {}, () => {});
    discardRunEditors(box);
    box.replaceChildren(ask);
    const last = ask.querySelector("form"), before = sent;
    assert.match(content(ask), /訪問前の連絡の確定が記録されていません/);
    last.querySelector('[name="staff_id"]').value = "1";
    await last.onsubmit({preventDefault() {}});
    assert.match(content(last), /このまま実施する理由を選んでください/);
    assert.equal(sent, before);
    last.querySelector('[name="contact_skip"]').value = "urgent";
    await last.onsubmit({preventDefault() {}});
    assert.equal(sent.contact_skip, "urgent");
    assert.equal(completion(undefined).querySelector('[name="contact_skip"]'), null);
  } finally {
    finishRun(box, () => {Object.assign(hc, saved); Object.assign(sandbox, savedActions);}, parts);
  }
}

function checkVisitChoices() {
  const render = vm.runInContext("pharmacyChoiceField", sandbox);
  const data = {single: ["condition_change"], conflicts: {storage: [["proper", "scattered"]]}, fields: {
    storage: [{code: "proper", label: "適切"}, {code: "scattered", label: "散在している"}],
    condition_change: [{code: "changed", label: "変化あり"}, {code: "unchanged", label: "変化なし（本人の申告）"}]},
    choices: {}, previous: {visit_date: "2026-12-01", choices: {storage: ["proper"], condition_change: ["changed"]}}};
  const choices = {}, input = document.createElement("textarea");
  input.maxLength = 500;
  const area = render("storage", "保管", input, data, choices);
  assert.equal(button(area, "適切").getAttribute("aria-pressed"), "false");
  button(area, "前回と同じ").click();
  assert.equal(input.value, "適切");
  assert.equal(choices.storage[0], "proper");
  assert.match(content(area), /2026-12-01/);
  button(area, "散在している").click();
  assert.equal(input.value, "散在している");
  assert.equal(button(area, "適切").getAttribute("aria-pressed"), "false");
  button(area, "適切").click();
  assert.equal(input.value, "適切");
  button(area, "適切").click();
  assert.equal(input.value, "");
  assert.equal(choices.storage, undefined);
  // An intact line outside a range remains removable. Replacing it with identical prose releases the code.
  for (const [start, end, text, remainder] of [
    [0, 2, "合成の訪問メモ\n適切", null],
    [0, 2, "適切", null],
    [1, 2, "適切", null],
    [2, 2, "適切です\n適切", null],
    [0, 0, "適切\nやや適切", null],
    [null, null, "合成の訪問メモ\n適切", null],
    [0, 0, "合成の訪問メモ\n適切", "合成の訪問メモ"],
    [2, 2, "適切\n合成の訪問メモ", "合成の訪問メモ"],
  ]) {
    const field = document.createElement("textarea"), codes = {};
    field.maxLength = 500;
    const controls = render("storage", "保管", field, data, codes);
    button(controls, "前回と同じ").click();
    if (start !== null) {
      field.setSelectionRange(start, end);
      field.dispatchEvent(new sandbox.Event("beforeinput", {bubbles: true}));
    }
    field.value = text;
    field.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    assert.equal(button(controls, "適切").getAttribute("aria-pressed"), String(remainder !== null));
    if (remainder === null) {
      assert.equal(codes.storage, undefined);
      assert.match(content(controls), /入力した文を残して選択を外しました/);
    }
    button(controls, "適切").click();
    assert.equal(field.value, remainder ?? text);
    assert.equal(codes.storage, undefined);
  }
  // A second paragraph can repeat a label. Neither occurrence is safe to delete automatically.
  for (const text of ["適切\n\n合成の追記\n適切", "適切\n合成の追記\n\n適切"]) {
    const field = document.createElement("textarea"), codes = {};
    field.maxLength = 500;
    const controls = render("storage", "保管", field, data, codes);
    button(controls, "前回と同じ").click();
    field.value = text;
    field.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    assert.equal(codes.storage, undefined);
    assert.match(content(controls), /文を残して選択を外しました/);
    button(controls, "適切").click();
    assert.equal(field.value, text);
    assert.equal(codes.storage, undefined);
    assert.equal(button(controls, "適切").getAttribute("aria-pressed"), "false");
    field.value = "合成の追記\n適切";
    field.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    button(controls, "適切").click();
    assert.equal(field.value, "合成の追記\n適切");
    assert.equal(codes.storage, undefined);
  }
  const reopened = document.createElement("textarea"), restored = {};
  reopened.maxLength = 500;
  reopened.value = "適切\n合成の追記\n適切";
  const duplicate = render("storage", "保管", reopened, {...data, choices: {storage: ["proper"]}}, restored);
  assert.equal(restored.storage, undefined);
  button(duplicate, "散在している").click();
  assert.equal(reopened.value, "適切\n合成の追記\n適切\n散在している");
  const condition = render("condition_change", "体調", input, data, choices);
  assert.equal(button(condition, "前回と同じ"), null);
  button(condition, "変化あり").click();
  button(condition, "変化なし（本人の申告）").click();
  assert.equal(input.value, "変化なし（本人の申告）");
  input.value = "合成の追記";
  button(condition, "変化なし（本人の申告）").click();
  assert.equal(input.value, "合成の追記");
  assert.equal(button(render("storage", "保管", input, {...data, previous: null}, {}), "前回と同じ"), null);
}

async function withVisitChoiceDraft(test) {
  const run = code => vm.runInContext(code, sandbox), hc = run("hc"), parts = visitParts();
  const old = {actor: hc.actor, meta: hc.meta, scope: hc.scope, readOnly: hc.readOnly, view: hc.view};
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction};
  const host = document.createElement("div"), active = document.activeElement;
  document.body.append(host);
  try {
    Object.assign(hc, {actor: 2, scope: "all", readOnly: false,
      meta: {visit_kinds: {"pharmacy.home_visit": "合成訪問"}, write_level: "clinical_draft"}});
    const limits = Object.fromEntries(run("PHARMACY_RECORD_FIELDS").map(([key]) => [key, 500]));
    const draft = {...Object.fromEntries(Object.keys(limits).map(key => [key, ""])), leftover_none: 0,
      patient_id: 4, visit_id: 3, visit_created_at: 20, visit_date: "2026-12-02", visit_version: 7,
      visit_status: "planned", visit_kind: "pharmacy.home_visit", record_id: 12, version: 5, status: "draft",
      patient_specific: "合成の確認", support: "合成の追記", storage: "適切"};
    const data = {patient_id: 4, visit_id: 3, visit_created_at: 20, visit_version: 7, record_version: 5,
      fields: {storage: [{code: "proper", label: "適切"}], support: [{code: "family", label: "家族へ説明"}]},
      choices: {storage: ["proper"]}, single: [], previous: {visit_date: "2026-12-01", choices: {support: ["family"]}}};
    await test({hc, draft, data, limits, host, parts});
  } finally {
    finishRun(host, () => {Object.assign(hc, old); Object.assign(sandbox, saved); document.activeElement = active;}, parts);
  }
}

async function checkRegisterDraftChoices() {
  await withVisitChoiceDraft(async ({hc, draft, data, limits, host, parts}) => {
    const requests = [], writes = [];
    sandbox.api = async (kind, params) => {
      if (kind === "hc/pharmacy/visit-choices") return new Promise((resolve, reject) => requests.push({params: {...params}, resolve, reject}));
      if (kind === "hc/visits") return {items: [{patient_id: 4, visit_id: 3, created_at: 20, version: 7, status: "planned"}]};
      return {recordings: []};
    };
    sandbox.reviewAction = async () => true;
    sandbox.hcPost = async (op, body) => {writes.push({op, body: JSON.parse(JSON.stringify(body))}); throw new Error("合成の通信失敗");};
    async function edit(extra = {}) {
      const entry = sandbox.pharmacyRecordEntry({...draft, ...extra}, limits, () => {});
      host.append(entry);
      entry.open = true;
      entry.ontoggle();
      button(entry, extra.status === "confirmed" ? "訂正する" : "下書きを編集").click();
      await settle();
      parts.keep(entry);
      return entry;
    }
    const load = root => button(root, "選択肢を表示");
    for (const extra of [{visit_status: "cancelled"}, {visit_kind: "pharmacy.task.entry"}, {visit_kind: "care"}])
      assert.equal(load(await edit(extra)), null);
    hc.meta.write_level = "clinical_confirm";
    assert.equal(load(await edit({status: "confirmed"})), null);
    hc.meta.write_level = "clinical_draft";
    const entry = await edit(), form = entry.querySelector("form"), input = form.querySelector('[name="support"]');
    const submit = () => form.onsubmit({preventDefault() {}});
    assert.equal(requests.length, 0);
    assert.ok(load(form), "a register draft offers choices on demand");
    const show = load(form);
    const folded = show.onclick();
    entry.open = false;
    entry.dispatchEvent(new sandbox.Event("toggle"));
    entry.open = true;
    requests.at(-1).resolve(data);
    await folded;
    assert.equal(button(form, "前回と同じ"), null);
    for (const change of [{patient_id: 5}, {visit_id: 4}, {visit_created_at: 21}, {visit_version: 8}, {record_version: 6}]) {
      const pending = show.onclick();
      requests.at(-1).resolve({...data, ...change});
      await pending;
      assert.equal(button(form, "前回と同じ"), null);
    }
    const failed = show.onclick();
    requests.at(-1).reject(new Error("合成"));
    await failed;
    assert.match(content(form), /選択肢を読み込めませんでした/);
    const reading = show.onclick();
    const type = value => {input.value = value; input.dispatchEvent(new sandbox.Event("input", {bubbles: true}));};
    type("合成の手入力");
    requests.at(-1).resolve(data);
    await reading;
    assert.equal(button(form, "前回と同じ"), null);
    assert.equal(input.value, "合成の手入力");
    assert.equal(form.dataset.unsaved, "true");
    assert.match(content(form), /選択肢の読み込みを中止/);
    const beforeDirty = requests.length;
    await show.onclick();
    assert.equal(requests.length, beforeDirty);
    assert.match(content(form), /下書きに保存してから/);
    await submit();
    assert.equal("choices" in writes[0].body, false);
    type(draft.support);
    for (const [key, value] of [["actor", 3], ["scope", "mine"], ["readOnly", true], ["view", hc.view + 1], ["patient", 99]]) {
      const before = hc[key], wait = show.onclick();
      hc[key] = value;
      requests.at(-1).resolve(data);
      await wait;
      hc[key] = before;
      assert.equal(button(form, "前回と同じ"), null, key);
    }
    const cancelled = show.onclick();
    await submit();
    requests.at(-1).resolve(data);
    await cancelled;
    assert.equal(button(form, "前回と同じ"), null);
    assert.equal(writes.length, 1);
    const count = requests.length;
    const last = show.onclick();
    await show.onclick();
    assert.equal(requests.length, count + 1);
    assert.deepEqual(requests.at(-1).params, {patient: 4, visit: 3});
    requests.at(-1).resolve(data);
    await last;
    assert.equal(form.querySelector('[name="support"]'), input);
    assert.equal(form.dataset.unsaved, undefined);
    assert.equal(button(form, "適切").getAttribute("aria-pressed"), "true");
    button(form, "前回と同じ").click();
    assert.equal(input.value, "合成の追記\n家族へ説明");
    sandbox.reviewAction = async () => false;
    await submit();
    assert.equal(writes.length, 1);
    assert.equal(form.dataset.unsaved, "true");
    sandbox.reviewAction = async () => true;
    await submit();
    assert.equal(writes[1].op, "pharmacy/visit-record.update");
    assert.deepEqual(writes[1].body.choices, {support: ["family"], storage: ["proper"]});
    assert.equal(writes[1].body.expected_version, 5);
    assert.equal(writes[1].body.expected_visit_version, 7);
    button(form, "適切").click();
    button(form, "家族へ説明").click();
    await submit();
    assert.deepEqual(writes[2].body.choices, {});
    assert.equal(input.value, draft.support);

    // The wording is unchanged, but the original tap was removed and the line was typed instead.
    const storage = form.querySelector('[name="storage"]');
    storage.value = draft.storage;
    storage.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    assert.equal(form.dataset.unsaved, "true", "selection-only changes participate in the leave guard");
    await submit();
    assert.deepEqual(writes[3].body.choices, {});
    assert.equal(writes[3].body.values.storage, draft.storage);

    // Matching prose in an earlier save is not a selection, even after repeating a previous answer.
    const typed = await edit({support: "家族へ説明"});
    const display = load(typed).onclick();
    requests.at(-1).resolve(data);
    await display;
    for (const label of ["前回と同じ", "家族へ説明"]) {
      button(typed, label).click();
      assert.equal(typed.querySelector('[name="support"]').value, "家族へ説明");
      assert.equal(button(typed, "家族へ説明").getAttribute("aria-pressed"), "false");
      assert.match(content(typed), /同じ文が入力済み/);
    }
    assert.equal(typed.querySelector("form").dataset.unsaved, undefined);
  });
}

async function checkOnsiteDraftChoices() {
  await withVisitChoiceDraft(async ({draft, data, limits, host, parts}) => {
    const writes = [];
    // The on-site checklist uses the same choice controls and borrows the visit's recording list.
    const visit = {patient_id: 4, visit_id: 3, created_at: 20, version: 7, status: "planned", kind: draft.visit_kind, visit_date: "2026-12-20"};
    const voice = document.createElement("div"), reads = [];
    host.append(voice);
    sandbox.api = async (kind, params) => {
      reads.push([kind, {...params}]);
      if (kind === "hc/pharmacy/visit-records") return {records: [{...draft, support: "家族へ説明"}], limits};
      if (kind === "hc/pharmacy/visit-choices") return data;
      if (kind === "hc/pharmacy/previsit-sheet") return {sheet: {patient_id: 4, prescription_diff: {state: "ok", items: []},
        comparison_visit: {visit_id: 3, version: 7, visit_date: "2026-12-20", start_time: null, actual_start_time: null}}};
      return {items: [visit], recordings: []};
    };
    voice.append(sandbox.visitTranscript(visit, {patient_id: 4}).box);
    const onsite = sandbox.pharmacyRunRecord(visit, () => true, null, sandbox.visitRecordChecklist, voice);
    host.append(onsite);
    await settle();
    parts.keep(host);
    assert.equal(reads.filter(([kind]) => kind === "hc/transcript").length, 1);
    assert.deepEqual(reads.find(([kind]) => kind === "hc/pharmacy/visit-records")[1], {patient_id: 4, visit: 3});
    const list = onsite.querySelector(".record-checklist");
    button(list, "前回と同じ").click();
    button(list, "家族へ説明").click();
    assert.equal(list.querySelector('[name="support"]').value, "家族へ説明");
    assert.equal(list.needsSave(), false);
    const held = list.querySelector('[name="storage"]');
    button(list, "適切").click();
    held.value = draft.storage;
    held.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    assert.ok(list.needsSave());
    sandbox.hcPost = async (op, body) => {
      writes.push({op, body});
      return {record: {...draft, ...body.values, version: draft.version + 1}};
    };
    await list.saveNow();
    assert.equal(writes.length, 1);
    assert.equal(writes[0].op, "pharmacy/visit-record.update");
    assert.equal(writes[0].body.values.storage, draft.storage);
    assert.deepEqual({...writes[0].body.choices}, {});
    assert.equal(list.needsSave(), false);

    // A different tablet can save the same words with different taps. A lost receipt must not clear this edit.
    let ledger, stored;
    sandbox.hcPost = async (op, body) => {
      writes.push({op, body});
      ledger = {...draft, ...body.values, version: body.expected_version + 1};
      throw Object.assign(new Error("合成の通信断"), {code: "outcome_unknown"});
    };
    sandbox.api = async (kind, params) => {
      if (kind === "hc/pharmacy/visit-records") {
        assert.deepEqual({...params}, {patient_id: 4, visit: 3, verify_writer: 2});
        return {records: [ledger], saved_by_actor: true};
      }
      if (kind === "hc/pharmacy/visit-choices" && stored) return {...data, record_version: ledger.version, choices: stored};
      throw new Error("合成の確認失敗");
    };
    const points = list.querySelector('[name="points"]');
    points.value = "合成の追記";
    points.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    await list.saveNow();
    assert.ok(list.needsSave(), "a lost choice read is not a receipt");
    stored = {};
    await list.saveNow();
    assert.equal(list.needsSave(), false);
    assert.equal(writes.length, 2, "reading the matching taps resolves the receipt without resending");
    stored = {storage: ["proper"]};
    points.value = "合成の次の入力";
    points.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    await list.saveNow();
    assert.equal(writes.length, 3);
    assert.doesNotMatch(content(list.querySelector(".record-check-status")), /下書き保存済み/);
    assert.equal(list.dataset.unsaved, "true");
  });
}

async function checkChoiceDraft() {
  const run = code => vm.runInContext(code, sandbox), hc = run("hc");
  const old = {actor: hc.actor, meta: hc.meta}, saved = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction};
  const formHost = document.createElement("div");
  document.body.append(formHost);
  try {
    hc.actor = 2;
    hc.meta = {visit_kinds: {"pharmacy.home_visit": "合成訪問"}};
    const row = {visit_id: 3, patient_id: 4, kind: "pharmacy.home_visit", status: "planned",
      visit_date: "2026-12-02", version: 1, actual_start_time: null};
    const data = {fields: {support: [{code: "family", label: "家族へ説明"}]}, choices: {}, single: [],
      previous: {visit_date: "2026-12-01", choices: {support: ["family"]}}};
    const limits = Object.fromEntries(run("PHARMACY_RECORD_FIELDS").map(([key]) => [key, 500]));
    sandbox.api = async () => ({items: [row]});
    const form = run("visitRecordForm")(4, row, null, limits, () => {}, data);
    formHost.append(form);
    const writes = [];
    sandbox.reviewAction = async () => true;
    sandbox.hcPost = async (op, body) => {writes.push({op, body}); throw new Error("合成の通信失敗");};
    assert.equal([...form.querySelectorAll("button")].filter(node => node.textContent === "前回と同じ").length, 1);
    button(form, "前回と同じ").click();
    const submit = () => form.onsubmit({preventDefault() {}});
    await Promise.all([submit(), submit()]);
    assert.equal(writes.length, 1);
    assert.equal(writes[0].op, "pharmacy/visit-record.create");
    assert.equal(writes[0].body.choices.support[0], "family");
    assert.equal(writes[0].body.values.leftover_none, 0);
    assert.equal(writes[0].body.values.patient_specific, "");
    assert.equal(form.querySelector('[name="support"]').value, "家族へ説明");
    assert.match(content(form), /保存できていません/);
  } finally {
    finishRun(formHost, () => {Object.assign(hc, old); Object.assign(sandbox, saved);});
  }
}

async function checkMemoDraft() {
  const run = code => vm.runInContext(code, sandbox), hc = run("hc");
  const old = {actor: hc.actor, meta: hc.meta};
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, pollUntil: sandbox.pollUntil, reviewAction: sandbox.reviewAction};
  const host = document.createElement("div"), parts = visitParts();
  document.body.append(host);
  try {
    hc.actor = 1;
    hc.meta = {visit_kinds: {"pharmacy.home_visit": "合成訪問"}};
    const row = {visit_id: 3, patient_id: 4, kind: "pharmacy.home_visit", status: "planned",
      visit_date: "2026-12-02", version: 1, actual_start_time: null,
      memo: {latest: {memo_id: 8, body: "合成。残り。"}}};
    const limits = Object.fromEntries(run("PHARMACY_RECORD_FIELDS").map(([key]) => [key, 500]));
    const form = () => parts.keep(sandbox.visitRecordForm(4, row, null, limits, () => {}));
    const label = "メモを項目に分ける";
    sandbox.api = async () => ({memo_id: 8, marks: [{start: 0, end: 2, kind: "drug", match: false}]});
    const manual = form();
    host.append(manual);
    await settle();
    assert.equal(button(manual, label), null);
    assert.match(content(manual), /メモを見ながら入力できます/);
    assert.equal(manual.querySelector("mark").textContent, "合成");
    assert.match(content(manual), /残り。/);
    manual.remove();
    hc.meta.ready_inferences = ["pharmacy.visit_memo"];
    const item = {start: 0, end: 3, text: "合成。"};
    let state = "done", poll, cancelled = false, sent;
    sandbox.reviewAction = async () => true;
    sandbox.pollUntil = step => {poll = step;};
    sandbox.api = async path => path === "hc/visits" ? {items: [row]} :
      {state, request: 2, run: "sample", value: {storage: [item], guidance: [item], support: [item], points: [item], unplaced: [{text: "残り。"}]}};
    sandbox.hcPost = async (op, body) => {
      if (op === "pharmacy/visit-record.create") {sent = body; throw new Error("合成の通信失敗");}
      if (op === "inference.cancel") {cancelled = true; return {};}
      assert.equal(body.id, 8);
      return {run: "sample", request: 2, state: "running"};
    };
    const editor = form();
    host.append(editor);
    const storage = editor.querySelector('[name="storage"]'), guidance = editor.querySelector('[name="guidance"]');
    await button(editor, label).onclick();
    storage.value = "記入済み";
    editor.querySelector('[name="points"]').value = "あ".repeat(500);
    await poll(0);
    assert.equal(storage.value, "記入済み");
    assert.equal(guidance.value, "合成。");
    assert.equal(editor.querySelector('[name="support"]').value, "合成。");
    guidance.value = "";
    assert.match(content(editor), /振り分けていないメモ/);
    button(editor, "保管の状況に追加").click();
    assert.equal(storage.value, "記入済み\n合成。");
    assert.equal(guidance.value, "");
    button(editor, "今後の留意点に追加").click();
    assert.equal(editor.querySelector('[name="points"]').value.length, 500);
    assert.match(content(editor), /追加できません/);
    await editor.onsubmit({preventDefault() {}});
    assert.equal(sent.inference_request[0].request, 2);
    assert.equal(sent.inference_request[0].fields.storage, "accepted");
    assert.equal(sent.inference_request[0].fields.guidance, "rejected");
    assert.equal(sent.inference_request[0].fields.support, "accepted");
    assert.equal(sent.values.storage, "記入済み\n合成。");
    assert.equal(storage.value, sent.values.storage);
    assert.equal(sent.values.guidance, "");
    assert.equal(sent.values.support, "合成。");
    storage.value = "記入済み";
    editor.querySelector('[name="support"]').value = "合成を修正。";
    await editor.onsubmit({preventDefault() {}});
    assert.equal(sent.inference_request[0].fields.storage, "rejected");
    assert.equal(sent.inference_request[0].inserted, undefined);
    assert.equal(sent.inference_request[0].fields.support, "edited");
    assert.equal(sent.inference_request[0].fields.guidance, "rejected");
    run("trackEditor")(editor, false);
    for (state of ["busy", "stale", "unavailable"]) {
      const next = form();
      discardRunEditors(host);
      host.replaceChildren(next);
      await button(next, label).onclick();
      await poll(0);
      assert.match(content(next), state === "stale" ? /更新されました/ : /入力できます/);
    }
    const next = form();
    discardRunEditors(host);
    host.replaceChildren(next);
    await button(next, label).onclick();
    button(next, "やめる").click();
    assert.ok(cancelled);
    assert.equal(await poll(1), true);
    assert.equal(document.activeElement, button(next, label));
    state = "done";
    await button(next, label).onclick();
    next.remove();
    assert.equal(await poll(2), true);
    assert.equal(button(next, "保管の状況に追加"), null);
  } finally {
    finishRun(host, () => {Object.assign(hc, old); Object.assign(sandbox, saved);}, parts);
  }
}

async function checkDraftVisibility() {
  const run = code => vm.runInContext(code, sandbox), hc = run("hc");
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, setTimeout: sandbox.setTimeout,
    MutationObserver: sandbox.MutationObserver, AbortController: sandbox.AbortController};
  const old = {actor: hc.actor, scope: hc.scope}, hidden = document.hidden;
  const host = document.createElement("div"), watchers = new Set(), timers = [], reads = [], writes = [];
  const observed = () => [...watchers].forEach(watch => watch());
  const visibility = listeners.visibilitychange?.length || 0;
  const tab = value => {
    document.hidden = value;
    for (const next of (listeners.visibilitychange || []).slice(visibility)) next();
  };
  const memo = {memo_id: 8, body: "合成"};
  const row = {visit_id: 3, patient_id: 4, memo: {latest: memo}};
  const input = document.createElement("textarea");
  const draft = visit => {
    const {box} = sandbox.visitRecordDraft(visit, 4, new Map([["storage", input]]), {}, {storage: 100}, false, true);
    host.append(box);
    return box;
  };
  const start = box => button(box, "メモを項目に分ける").onclick();
  const job = {run: "synthetic", request: 9, state: "running"};
  const done = {...job, state: "done", value: {storage: [{start: 0, end: 2, text: "合成"}]}};
  const released = () => {
    assert.equal(watchers.size, 0);
    assert.equal(listeners.visibilitychange.length, visibility);
  };
  document.body.append(host);
  try {
    document.hidden = false;
    hc.actor = 1;
    sandbox.AbortController = AbortController;
    sandbox.MutationObserver = class {
      constructor(watch) {this.watch = watch;}
      observe(node, options) {assert.ok(!options.subtree); watchers.add(this.watch);}
      disconnect() {watchers.delete(this.watch);}
    };
    sandbox.setTimeout = step => timers.push(step);
    sandbox.hcPost = async op => {writes.push(op); return job;};
    let marks = 0;
    sandbox.api = async (route, params, options) => {
      if (route === "hc/visits") return {items: [row]};
      if (route === "hc/pharmacy/conversation-marks") {marks++; return {};}
      return new Promise(resolve => reads.push({route, params: {...params}, signal: options?.signal, resolve}));
    };
    const abandoned = draft({visit_id: 3, patient_id: 4});
    abandoned.remove();
    await settle();
    assert.equal(marks, 0, "a detached memo does not trigger a dictionary lookup");
    const editor = draft(row);
    await start(editor);
    assert.equal(reads.length, 1);
    host.hidden = true; observed();
    reads[0].resolve(done);
    await settle();
    assert.equal(input.value, "", "a late reply cannot fill an invisible form");
    assert.ok(reads[0].signal.aborted);
    assert.equal(timers.length, 0);
    assert.equal(reads.length, 1);
    host.hidden = false; observed(); await settle();
    assert.equal(reads.length, 2);
    tab(true); tab(false);
    reads[1].resolve(done);
    await settle();
    assert.equal(input.value, "", "even a quick switch back needs a fresh read");
    assert.equal(reads.length, 3);
    reads[2].resolve(job); await settle();
    assert.equal(timers.length, 1);
    tab(true);
    timers.shift()(); await settle();
    assert.equal(reads.length, 3);
    assert.equal(timers.length, 0, "no repeated hidden timers");
    tab(false); await settle();
    assert.equal(reads.length, 4);
    for (const {route, params} of reads) {
      assert.equal(route, "hc/inference-run");
      assert.deepEqual(params, {actor: 1, patient: 4, run: job.run});
    }
    reads[3].resolve(done); await settle();
    assert.equal(input.value, "合成");
    assert.deepEqual(writes, ["inference.start"]);
    released();
    for (const cause of ["remove", "scope", "stop"]) {
      const box = draft(row);
      await start(box);
      reads.at(-1).resolve(job); await settle();
      assert.equal(timers.length, 1);
      if (cause === "remove") box.remove();
      if (cause === "scope") hc.scope = "person:77";
      if (cause === "stop") button(box, "やめる").onclick();
      observed();
      released();
      hc.scope = old.scope;
      timers.shift()(); await settle();
    }
    assert.equal(reads.length, 7);
    assert.deepEqual(writes, [...Array(4).fill("inference.start"), "inference.cancel"]);
  } finally {
    host.remove();
    Object.assign(hc, old);
    document.hidden = hidden;
    Object.assign(sandbox, saved);
  }
}

async function checkConversationDraft() {
  const run = code => vm.runInContext(code, sandbox), hc = run("hc");
  const old = {actor: hc.actor, meta: hc.meta};
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, pollUntil: sandbox.pollUntil,
    reviewAction: sandbox.reviewAction, visitTranscriptFor: sandbox.visitTranscriptFor, visitTranscript: sandbox.visitTranscript};
  const host = document.createElement("div");
  document.body.append(host);
  try {
    hc.actor = 1;
    hc.meta = {visit_kinds: {"pharmacy.home_visit": "合成訪問"}};
    const visit = {visit_id: 3, patient_id: 4, kind: "pharmacy.home_visit", status: "planned",
      visit_date: "2026-12-02", version: 1, actual_start_time: null};
    const limits = Object.fromEntries(run("PHARMACY_RECORD_FIELDS").map(([key]) => [key, 500]));
    const form = record => run("visitRecordForm")(4, visit, record, limits, () => {});
    sandbox.api = async path => path === "hc/transcript"
      ? {visit_id: 3, patient_id: 4, recordings: [{audio_id: 2, version: 1, state: "ready", segment_count: 1,
          created_at: 3600, samples: 32000, has_gap: false, playable: false, message: "", retryable: false}]}
      : path === "hc/transcript-segments"
        ? {items: [{n: 0, start_sample: 0, end_sample: 16000, text: "合成の会話文字"}], next: null}
        : path === "hc/pharmacy/conversation-marks" ? {marks: {}} : {items: [visit]};
    const label = "会話から下書きを作る";
    const manual = form();
    host.append(manual);
    await settle();
    assert.equal(button(manual, label), null);
    assert.match(content(manual), /合成の会話文字/);
    assert.equal(run("visitTranscriptFor")(3).box, manual.querySelector(".visit-transcript"));
    manual.hidden = true; // 閉じた訪問行は画面から外れても DOM に残る。
    assert.equal(run("visitTranscriptFor")(3), null);
    hc.meta.ready_inferences = ["pharmacy.visit_conversation"];
    const confirmed = form({status: "confirmed"});
    host.append(confirmed);
    await settle();
    assert.equal(button(confirmed, label), null);
    assert.match(content(confirmed), /合成の会話文字/);
    assert.equal(run("visitTranscriptFor")(3).box, confirmed.querySelector(".visit-transcript"));
    discardRunEditors(host);
    manual.remove();
    confirmed.remove();
    const ref = {created_at: 3600, start_sample: 32000, audio_id: 2, version: 1, segment: 3, start: 0, end: 2};
    let opened, origin, sent, poll, state = "running";
    sandbox.visitTranscript = () => {throw new Error("一覧の重複");};
    sandbox.visitTranscriptFor = () => ({box: document.createElement("div"), open(r) {
      opened = r; origin = document.activeElement;
    }});
    sandbox.pollUntil = step => {poll = step;};
    sandbox.reviewAction = async () => true;
    sandbox.hcPost = async (op, body) => {
      if (op === "pharmacy/visit-record.create") {sent = body; throw new Error("合成の通信失敗");}
      assert.equal(body.id, 3);
      assert.equal(body.purpose, "pharmacy.visit_conversation");
      return {run: "sample", request: 8, state: "running"};
    };
    const item = {field: "storage", refs: [ref], text: "箱に保管", verbatim: true,
      unmatched: [{start: 0, end: 2, kind: "drug", match: false}]};
    sandbox.api = async path => path === "hc/visits" ? {items: [visit]} : ({state, request: 8, run: "sample", total: 3, completed: 1,
      value: {fields: [item, {...item, field: "interactions", text: "除外"}],
        omissions: [{...ref, quote: "3包", match: false}, {...ref, quote: "2錠", match: true}],
        related: [ref], more: true, incomplete: true,
        issues: [{audio_id: 2, created_at: 3600, state: "gap"}]}});
    const editor = form();
    host.append(editor);
    const storage = editor.querySelector('[name="storage"]');
    await button(editor, label).onclick();
    assert.equal(await poll(0), false);
    assert.match(content(editor), /1 \/ 3/);
    state = "done";
    await poll(1);
    assert.equal(storage.value, "");
    assert.match(content(editor), /発言のまま/);
    assert.match(content(editor), /処方と一致しない語　箱に/);
    assert.match(content(editor), /3包（処方と一致しません）/);
    assert.match(content(editor), /2錠/);
    assert.doesNotMatch(content(editor), /2錠（処方と一致しません）/);
    assert.match(content(editor), /届かなかった/);
    assert.match(content(editor), /10:00 からの録音/);
    assert.match(content(editor), /00:02/);
    assert.doesNotMatch(content(editor), /録音 2/);
    assert.doesNotMatch(content(editor), /除外/);
    button(editor, "元の発言").click();
    // The draft is made from the corrected text, so its positions are not converted again.
    assert.equal(JSON.stringify(opened), JSON.stringify({...ref, confirmed: true}));
    assert.equal(origin, storage);
    button(editor, "この欄に入れる").click();
    assert.equal(storage.value, "箱に保管");
    storage.value = "保管は箱";
    await editor.onsubmit({preventDefault() {}});
    assert.equal(sent.inference_request[0].fields.storage, "edited");
    assert.equal(sent.inference_request[0].request, 8);
    assert.equal(sent.inference_request[0].inserted, true);
    editor.querySelector('[name="guidance"]').value = storage.value;
    storage.value = "";
    await editor.onsubmit({preventDefault() {}});
    assert.equal(sent.values.guidance, "保管は箱");
    assert.equal(sent.inference_request[0].fields.storage, "rejected");
    assert.equal(sent.inference_request[0].inserted, true);
    discardRunEditors(host);
    const declined = form();
    host.replaceChildren(declined);
    await button(declined, label).onclick();
    await poll(0);
    button(declined, "この候補を見送る").click();
    await declined.onsubmit({preventDefault() {}});
    assert.equal(sent.inference_request[0].fields.storage, "rejected");
    assert.equal(sent.inference_request[0].inserted, undefined);
    state = "busy";
    discardRunEditors(host);
    host.replaceChildren(form());
    await button(host, label).onclick();
    await poll(0);
    assert.match(content(host), /会話を見ながら入力できます/);
  } finally {
    finishRun(host, () => {Object.assign(hc, old); Object.assign(sandbox, saved);});
  }
}

async function withCandidateEditor(make, test) {
  const run = code => vm.runInContext(code, sandbox), hc = run("hc");
  const old = {actor: hc.actor, meta: hc.meta, staff: hc.staff, readOnly: hc.readOnly};
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction,
    transcriptCandidatesPanel: sandbox.transcriptCandidatesPanel, visitRecordDrafts: sandbox.visitRecordDrafts};
  const host = document.createElement("div");
  document.body.append(host);
  try {
    hc.actor = 1;
    hc.staff = [{staff_id: 1, active: true, qualifications: ["pharmacy.pharmacist"]}];
    hc.readOnly = false;
    hc.meta = {visit_kinds: {"pharmacy.home_visit": "合成訪問"}, write_level: "clinical_confirm",
      ready_inferences: ["pharmacy.visit_conversation"]};
    const visit = {visit_id: 3, patient_id: 4, kind: "pharmacy.home_visit", status: "planned",
      visit_date: "2026-12-02", version: 1, actual_start_time: null};
    const limits = Object.fromEntries(run("PHARMACY_RECORD_FIELDS").map(([key]) => [key, 500]));
    limits.points = 14; // Code points, including the two supplementary characters and the newlines below.
    let navigate, conversation;
    sandbox.visitRecordDrafts = (...args) => {
      const drafts = saved.visitRecordDrafts(...args);
      conversation = drafts.conversation;
      return drafts;
    };
    sandbox.reviewAction = async () => true;
    sandbox.transcriptCandidatesPanel = (_patient, _visit, _audio, options) => {
      navigate = options.onNavigate;
      return document.createElement("div");
    };
    sandbox.api = async path => path === "hc/transcript"
      ? {visit_id: 3, patient_id: 4, recordings: [{audio_id: 2, version: 1, state: "ready", segment_count: 1,
          created_at: 3600, samples: 32000, has_gap: false, playable: false, message: "", retryable: false}]}
      : path === "hc/transcript-segments"
        ? {items: [{n: 0, start_sample: 0, end_sample: 16000, text: "合成の会話文字"}], next: null}
        : path === "hc/pharmacy/conversation-marks" ? {marks: {}} : {items: [visit]};
    const editor = make(4, visit, undefined, limits, () => {});
    host.append(editor);
    await settle();
    const details = [...editor.querySelectorAll("details")].find(node => node.firstChild.textContent === "会話から確認候補を見る");
    details.open = true;
    await details.ontoggle();
    await test(editor, navigate, conversation);
  } finally {
    finishRun(host, () => {Object.assign(hc, old); Object.assign(sandbox, saved);});
  }
}

async function checkCandidateQuotePlace() {
  await withCandidateEditor(sandbox.visitRecordForm, async (editor, navigate, conversation) => {
    let sent;
    sandbox.hcPost = async (op, body) => {
      if (op === "pharmacy/visit-record.create") sent = body;
      throw new Error("合成の通信失敗");
    };
    const points = editor.querySelector('[name="points"]');
    points.value = "𠮷の職員メモ";
    // The words sit at 30 in the statement, and after the staff's 7 characters and a line break in the field.
    navigate({candidate_kind: "other", segment_n: 0, char_start: 30, char_end: 34, quote: "合成引用"});
    navigate({candidate_kind: "other", segment_n: 1, correction_version: 3, char_start: 40, char_end: 42, quote: "𠮷も"});
    navigate({candidate_kind: "other", segment_n: 2, correction_version: 5, char_start: 1, char_end: 2, quote: "超"});
    assert.equal(points.value, "𠮷の職員メモ\n合成引用\n𠮷も");
    await editor.onsubmit({preventDefault() {}});
    const chars = Array.from(points.value);
    assert.deepEqual(Array.from(sent.transcript_refs, ref => [ref.field, ref.span_start, ref.span_end]), [["points", 7, 11], ["points", 12, 14]]);
    assert.deepEqual(Array.from(sent.transcript_refs, ref => [ref.segment_n, ref.correction_version]), [[0, 0], [1, 3]]);
    for (const ref of sent.transcript_refs) assert.equal(chars.slice(ref.span_start, ref.span_end).join(""), ref.excerpt);
    assert.equal(conversation.transcriptRefs().length, 2, "a refused form write keeps the sources");
    let retried;
    sandbox.hcPost = async (op, body) => {
      retried = body;
      return {record: {...body.values, record_id: 9, version: 1, status: "draft"}};
    };
    await editor.onsubmit({preventDefault() {}});
    assert.deepEqual(retried.transcript_refs, sent.transcript_refs);
    assert.equal(conversation.transcriptRefs().length, 0, "a committed form write releases its sources");
  });
}

async function checkCandidateAutosave() {
  await withCandidateEditor(sandbox.visitRecordChecklist, async (editor, navigate) => {
    const writes = [];
    let release;
    sandbox.hcPost = async (op, body) => {
      writes.push(body);
      if (writes.length === 1) throw new Error("合成の通信失敗");
      if (writes.length === 2) await new Promise(resolve => {release = resolve;});
      return {record: {...body.values, visit_id: 3, patient_id: 4, record_id: 9,
        version: (body.expected_version || 0) + 1, status: "draft"}};
    };
    navigate({segment_n: 4, correction_version: 1, quote: "合成の引用"});
    await editor.saveNow();
    assert.equal(editor.dataset.unsaved, "true");
    const saving = editor.saveNow();
    await settle();
    assert.deepEqual(writes[1].transcript_refs, writes[0].transcript_refs);
    navigate({segment_n: 5, correction_version: 3, quote: "追加の引用"});
    release();
    await saving;
    assert.deepEqual(Array.from(writes[2].transcript_refs, ref => ref.segment_n), [5]);
    assert.equal(writes[2].expected_version, 1);
    assert.equal(editor.dataset.unsaved, undefined);
    await editor.saveNow();
    assert.equal(writes.length, 3, "acknowledging a source does not itself dirty the draft");
    const other = editor.querySelector('[name="storage"]');
    other.value = "合成の別欄";
    other.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    await editor.saveNow();
    assert.equal(writes[3].expected_version, 2);
    assert.equal(writes[3].transcript_refs, undefined, "saved sources carry over even after other devices correct them");
  });
}

// #1978 訪問中の処方行の入口から、その薬の残薬の計数欄へ直接移動する。
async function checkResidualJumpFromSheet() {
  const hc = vm.runInContext("hc", sandbox), actor = hc.actor;
  const old = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction};
  const visit = {patient_id: 3, visit_id: 5, visit_date: "2026-12-20"};
  const rx = {patient_id: 3, issued_on: "2026-12-19",
    lines: [{drug_name: "合成薬A", quantity_unit: "錠", drug_code: "111"}, {drug_name: "合成薬B", drug_code: "222"}]};
  try {
    hc.actor = 1;
    sandbox.api = async route => {
      if (route === "hc/pharmacy/prescriptions") return {items: [rx]};
      return {items: [], check: {...visit, state: "unchecked", declared: "unchecked", version: 0}};
    };
    sandbox.reviewAction = async () => true;
    sandbox.hcPost = async () => {throw new Error("no writes in this test");};
    const record = document.createElement("div");
    record.className = "visit-run-record";
    const sheet = sandbox.visitPrescriptionSheet(rx);
    const box = sandbox.visitResiduals(visit, () => true, true);
    record.append(sheet, box);
    document.body.append(record);
    box.open = true;
    box.ontoggle();
    await settle();
    const counters = box.querySelectorAll(".residual-counter");
    assert.equal(counters.length, 2, "both medicines have a counter");
    const jumps = sheet.querySelectorAll(".rx-residual-jump");
    assert.equal(jumps.length, 2, "every prescription row offers the jump");
    assert.match(jumps[1].getAttribute("aria-label"), /合成薬B/);
    jumps[1].click();
    for (let step = 0; step < 5; step++) {
      await runTimers();
      if (document.activeElement === counters[1].querySelector('[name="quantity"]')) break;
    }
    await settle();
    const target = counters[1].querySelector('[name="quantity"]');
    assert.ok(document.activeElement === target, "the jump focuses the matching medicine quantity field");
    assert.notEqual(document.activeElement, counters[0].querySelector('[name="quantity"]'), "the other medicine is not focused");
    // 戻る先は薬の名前ではなく押した行。ページ送りで隠れていれば、その行のページを開く。
    const back = box.querySelector(".residual-return"), shown = [];
    sheet.querySelectorAll("tr").forEach(row => {if (row.contains(jumps[1])) row.revealRow = () => shown.push(row);});
    back.click();
    assert.equal(shown.length, 1);
    assert.ok(document.activeElement === jumps[1]);
    assert.equal(box.querySelector(".residual-return"), null);
    // 計数の対象にない薬でも、一覧へ移った先から同じ行へ戻れる。
    for (const counter of counters) counter.dataset.drugKey = "別の薬";
    jumps[0].click();
    for (let step = 0; step < 60 && !box.querySelector(".residual-return"); step++) {await runTimers(); await settle();}
    assert.ok(document.activeElement === box.querySelector("summary"));
    box.querySelector(".residual-return").click();
    assert.ok(document.activeElement === jumps[0]);
    record.remove();
  } finally {
    Object.assign(sandbox, old);
    hc.actor = actor;
  }
}

// 狭い画面では選んだ表示以外が隠れる。隠れた欄はフォーカスを受け取れないので、移動より先に表示を切り替える。
async function checkResidualJumpPanes() {
  const old = {api: sandbox.api, actor: vm.runInContext("hc", sandbox).actor}, hc = vm.runInContext("hc", sandbox);
  const visit = {patient_id: 3, visit_id: 5, visit_date: "2026-12-20"};
  const rx = {patient_id: 3, issued_on: "2026-12-19", lines: [{drug_name: "合成薬A", quantity_unit: "錠", drug_code: "111"}]};
  const split = document.createElement("div");
  try {
    hc.actor = 1;
    sandbox.api = async route => route === "hc/pharmacy/prescriptions" ? {items: [rx]} :
      {items: [], check: {...visit, state: "unchecked", declared: "unchecked", version: 0}};
    const sheet = sandbox.visitPrescriptionSheet(rx), box = sandbox.visitResiduals(visit, () => true, true);
    split.className = "visit-run-split";
    const main = sandbox.el("div", null, "visit-run-main",
      sandbox.el("div", null, "visit-run-record", sandbox.el("section", null, "visit-run-rx", sheet), box));
    split.append(main);
    let blocked = false, asked = 0;
    const proceed = move => {asked++; return blocked ? undefined : move();};
    const group = sandbox.visitRunViews(split, () => {}, proceed, vm.runInContext("PHARMACY_VISIT_LAYOUT", sandbox));
    document.body.append(split, group);
    box.open = true;
    box.ontoggle();
    await settle();
    const quantity = box.querySelector(".residual-counter").querySelector('[name="quantity"]');
    const jump = sheet.querySelector(".rx-residual-jump");
    const panes = [], focus = quantity.focus;
    quantity.focus = function() {panes.push(split.dataset.visitPane); focus.call(this);};
    const press = async () => {
      jump.click();
      for (let step = 0; step < 5; step++) await runTimers();
      await settle();
    };
    jump.focus();
    blocked = true;
    await press();
    assert.deepEqual([split.dataset.visitPane, panes.length], ["rx", 0], "unsaved input blocks the link like the view's own button");
    assert.ok(document.activeElement === jump);
    blocked = false;
    await press();
    assert.deepEqual(panes, ["notes"], "the counter is visible before it takes the focus");
    assert.equal(group.children[2].getAttribute("aria-pressed"), "true");
    assert.ok(document.activeElement === quantity);
    // 押した行へ1操作で戻る。数は入れず、書きもしない。
    const back = () => box.querySelectorAll(".residual-return");
    assert.equal(back().length, 1);
    assert.match(back()[0].getAttribute("aria-label"), /合成薬A.*処方の行へ戻る/);
    const returned = [], focusJump = jump.focus;
    jump.focus = function() {returned.push(split.dataset.visitPane); focusJump.call(this);};
    blocked = true;
    back()[0].click();
    assert.deepEqual([split.dataset.visitPane, returned.length, back().length], ["notes", 0, 1], "an unsaved count is not left behind");
    blocked = false;
    back()[0].click();
    assert.deepEqual(returned, ["rx"], "the row is visible before it takes the focus");
    assert.ok(document.activeElement === jump);
    assert.equal(back().length, 0);
    assert.equal(quantity.value, "", "going there and back leaves the medicine uncounted");
    jump.focus = focusJump;
    await press();
    assert.equal(back().length, 1, "only the latest row is offered");
    // 処方を読み直して元の行もタブも無くなったら、処方の欄そのものへ移る。
    const rxPart = sheet.parentNode;
    sheet.remove();
    jump.isConnected = false; // The stub's remove() marks only the removed root.
    back()[0].click();
    assert.equal(split.dataset.visitPane, "rx");
    assert.ok(document.activeElement === rxPart);
    assert.deepEqual([rxPart.tabIndex, back().length], [-1, 0]);
    rxPart.append(sheet);
    await press();
    // 処方の欄も無ければ、押しても動かないボタンを残さない。
    rxPart.remove();
    jump.isConnected = false;
    back()[0].click();
    assert.equal(back().length, 0);
    main.querySelector(".visit-run-record").prepend(rxPart);
    await press();
    panes.length = 1;
    // 広い画面は全部の表示が並ぶので、未保存の入力があっても今まで通り直接移動する。
    split.selectPane("rx");
    group.offsetParent = null;
    blocked = true;
    asked = 0;
    await press();
    assert.deepEqual([asked, panes.length], [0, 2]);
    assert.ok(document.activeElement === quantity);
  } finally {
    discardRunEditors(split);
    split.remove();
    sandbox.api = old.api;
    hc.actor = old.actor;
  }
}

module.exports = [
  whenPharmacy(collected("hidden drafts pause and revalidate the same inference", checkDraftVisibility)),
  whenPharmacy(collected("visit records respect the launch level before editing", checkRunAccess)),
  whenPharmacy(collected("visit progress, missing fields and protected writes", checkPharmacyRun)),
  whenPharmacy(collected("a lost answer is read back before anything is sent again", checkLostRunAnswer)),
  whenPharmacy(collected("中断した訪問は再出発の記録だけで続け、中断は理由と版を付けて1回だけ送る", checkRunInterruption)),
  whenPharmacy(collected("closing a visit reads the day's rows again only when its progress may have changed", checkRunRowsReadBack)),
  collected("the next visit of today for the same staff member", checkNextVisit),
  whenPharmacy(collected("conversation candidates keep references and require insertion", checkConversationDraft)),
  whenPharmacy(collected("a quoted candidate keeps its place in the field", checkCandidateQuotePlace)),
  whenPharmacy(collected("autosave acknowledges only the candidate sources it stored", checkCandidateAutosave)),
  whenPharmacy(collected("saved counts survive a failed prescription read and keep their original units", checkResidualSource)),
  whenPharmacy(collected("compare only the conflicted residual row and resume its edition", checkResidualComparison)),
  whenPharmacy(collected("visit residual counts, identity and explicit none", checkRunResiduals)),
  whenPharmacy(collected("residual counts inside the draft save by themselves", checkRunResidualsInDraft)),
  whenPharmacy(collected("the prescription row jumps straight to that medicine's residual counter", checkResidualJumpFromSheet)),
  whenPharmacy(collected("the residual link shows the hidden counter before moving into it", checkResidualJumpPanes)),
  whenPharmacy(collected("blank, counted zero and delayed autosave during a visit", checkRunResidualDelay)),
  whenPharmacy(collected("a lost residual write cannot take over a different operator's count", checkRunResidualAuthor)),
  whenPharmacy(collected("visit handovers save separately from selected prescription changes", checkVisitTodo)),
  whenPharmacy(collected("saved memo fills empty fields and preserves existing input", checkMemoDraft)),
  collected("visit stages and qualification", checkVisitRun),
  collected("disabled visit kinds retain the completion qualification for the actor and performer", checkDisabledVisitQualification),
  whenPharmacy(collected("申し送りを手動で再確認した項目だけを最新の取得成功時に解除する", checkCarryoverReadIntent)),
  whenPharmacy(collected("配達の申し送りは保存中の復帰を最後の保存後に一度だけ反映する", checkSavingCarryovers)),
  whenPharmacy(collected("the visible stage refreshes handovers through a single reader", checkReturningCarryovers)),
  whenPharmacy(collected("explicit visit choices and previous selection", checkVisitChoices)),
  whenPharmacy(collected("draft survives a failed double tap", checkChoiceDraft)),
  whenPharmacy(collected("register draft choices on demand", checkRegisterDraftChoices)),
  whenPharmacy(collected("on-site draft keeps hand-written lines and verifies taps after a lost receipt", checkOnsiteDraftChoices)),
];

async function checkRunAccess() {
  const hc = vm.runInContext("hc", sandbox);
  const old = {meta: hc.meta, readOnly: hc.readOnly}, api = sandbox.api, requests = [];
  const visit = {patient_id: 3, visit_id: 7, version: 4, visit_date: "2026-12-20"};
  const record = {patient_id: 3, visit_id: 7, visit_version: 4, version: 1, record_id: 2,
    status: "draft", patient_specific: "合成の記録"};
  const host = document.createElement("div");
  document.body.append(host);
  try {
    Object.assign(hc, {meta: {...hc.meta, write_level: "nonclinical_write"}, readOnly: false});
    sandbox.api = async (route, params) => {
      requests.push([route, structuredClone(params)]);
      if (route === "hc/pharmacy/visit-records") return {records: [record]};
      if (route === "hc/pharmacy/previsit-sheet") return {sheet: {patient_id: 3,
        prescription_diff: {state: "ok", items: ["合成の処方差分"]},
        comparison_visit: {visit_id: 7, version: 4, visit_date: "2026-12-20", start_time: null, actual_start_time: null}}};
      throw new Error("unexpected read");
    };
    const draw = async () => {
      host.replaceChildren(sandbox.pharmacyRunRecord(visit, () => true));
      await settle();
    };
    await draw();
    assert.match(content(host), /合成の処方差分/);
    assert.match(content(host), /下書き保存済み.*合成の記録.*ログイン/s);
    assert.equal(host.querySelector("form"), null);
    assert.equal(host.querySelector("input"), null);
    assert.deepEqual(requests, [
      ["hc/pharmacy/visit-records", {patient_id: 3, visit: 7}],
      ["hc/pharmacy/previsit-sheet", {patient: 3, part: "prescription_diff", visit: 7, visit_version: 4}],
    ]);
    visit.created_at = 120;
    record.visit_created_at = 121;
    await draw();
    assert.match(content(host), /予定が変わりました/);
    assert.doesNotMatch(content(host), /合成の記録/);
    record.visit_created_at = visit.created_at;
    record.visit_version++;
    await draw();
    assert.match(content(host), /予定が変わりました/);
    assert.doesNotMatch(content(host), /合成の記録/);
    hc.meta.write_level = "clinical_draft";
    sandbox.api = async route => route.endsWith("visit-records") ? {records: []} :
      {patient_id: 3, visit_id: 7, visit_version: 4, visit_created_at: 121, record_version: null};
    await draw();
    assert.match(content(host), /予定が変わりました/);
    assert.equal(host.querySelector("form"), null);
    const draft = sandbox.pharmacyConfirmation(record, () => {});
    assert.match(content(draft), /合成の記録.*ログイン/s);
    assert.equal(button(draft, "記録を確定する"), null);
  } finally {host.remove(); Object.assign(hc, old); sandbox.api = api;}
}

async function checkReturningCarryovers() {
  const hc = vm.runInContext("hc", sandbox), before = {...hc}, query = document.querySelectorAll;
  const previous = {api: sandbox.api, visitWork: sandbox.visitWork, visitVoiceBorrow: sandbox.visitVoiceBorrow,
    previsitCheck: sandbox.previsitCheck, visitTagLine: sandbox.visitTagLine, hcPost: sandbox.hcPost};
  const host = document.createElement("div");
  document.body.append(host);
  try {
    Object.assign(hc, {actor: 1, user: {staff_id: 1}, patient: 7, enabled: true, scope: "all", readOnly: false,
      staff: [{staff_id: 1, active: true, qualifications: ["pharmacy.pharmacist"]}],
      modules: {pharmacy: {onsiteChecks: sandbox.pharmacyOnsiteChecks}}, meta: {modules: [{name: "pharmacy"}], visit_purposes: {},
        visit_kinds: {"pharmacy.home_visit": "訪問", "pharmacy.delivery": "配達"}, done_requires: {}, write_level: "clinical_confirm"}});
    sandbox.visitVoiceBorrow = () => ({node: document.createElement("div"), giveBack() {}});
    sandbox.previsitCheck = sandbox.visitTagLine = () => document.createElement("div");
    sandbox.visitWork = () => null;
    document.querySelectorAll = selector => host.querySelectorAll(selector);
    const tap = async text => {await button(host.querySelector(".visit-run-foot"), text).onclick(); await settle();};
    for (const staff of [2, 1]) for (const kind of ["pharmacy.home_visit", "pharmacy.delivery"]) {
      const row = {visit_id: 5, patient_id: 7, staff_id: staff, version: 3, kind, status: "planned", visit_date: "2026-12-23"};
      const item = {patient_id: 7, from_visit_id: 4, from_visit_date: "2026-12-22", from_visit_version: 2, version: 1,
        carryover_id: 8, state: "open", target_id: 5, target_version: 3, order: "earlier", body: "合成の申し送り"};
      let done = false, writes = 0;
      const reads = [];
      sandbox.hcPost = async () => {writes++;};
      sandbox.api = async route => {
        reads.push(route);
        if (route === "hc/pharmacy/onsite-checks") return {visit: row, items: [], missing: []};
        return {items: [{...item, state: done ? "checked" : "open"}]};
      };
      const start = sandbox.visitRunButton(row, () => {}, {name: "合成 花子"});
      host.append(start);
      await start.onclick(); await settle();
      await tap("訪問中へ");
      const stage = host.querySelectorAll(".visit-run-stage")[1], box = stage.querySelector(".visit-carryovers");
      assert.ok(box.querySelector("input"));
      await tap("訪問を終える");
      const form = host.querySelectorAll(".visit-run-stage")[2].querySelector("form");
      const time = form.querySelector('[name="actual_start_time"]');
      time.value = "10:05"; time.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
      done = true;
      reads.length = 0;
      sandbox.resumeVisitCarryovers();
      assert.equal(reads.length, 0, "a hidden stage does not read its handovers");
      await tap("戻る");
      assert.deepEqual(reads, [staff === 1 ? "hc/pharmacy/onsite-checks" : "hc/visit-carryovers"]);
      assert.equal(time.value, "10:05");
      assert.ok(sandbox.hasEditors(form));
      if (staff !== 1) {
        assert.equal(box.querySelector("input"), null);
        assert.match(content(box), /未確認の申し送りはありません/);
        sandbox.api = async () => {throw new Error("合成の通信断");};
        sandbox.resumeVisitCarryovers(); await settle();
        assert.match(content(box), /読み込めませんでした/);
        assert.doesNotMatch(content(box), /未確認の申し送りはありません/);
        sandbox.api = async () => ({items: [item]});
        await button(box, "もう一度読み込む").onclick();
        assert.ok(box.querySelector("input"));
        const waiting = [];
        sandbox.api = () => new Promise(resolve => waiting.push(resolve));
        sandbox.resumeVisitCarryovers();
        sandbox.resumeVisitCarryovers();
        waiting[1]({items: []}); await settle();
        waiting[0]({items: [item]}); await settle();
        assert.equal(box.querySelector("input"), null);
        sandbox.resumeVisitCarryovers();
        hc.actor = 3;
        waiting[2]({items: [item]}); await settle();
        assert.doesNotMatch(content(box), /合成の申し送り/);
        hc.actor = 1;
      }
      assert.equal(writes, 0);
      discardRunEditors(host);
      host.replaceChildren();
    }
  } finally {
    document.querySelectorAll = query;
    if (!Object.hasOwn(before, "readOnly")) delete hc.readOnly;
    finishRun(host, () => {Object.assign(hc, before); Object.assign(sandbox, previous);});
  }
}

async function checkCarryoverReadIntent() {
  const hc = vm.runInContext("hc", sandbox), before = {...hc}, old = {api: sandbox.api, hcPost: sandbox.hcPost};
  const host = document.createElement("div");
  document.body.append(host);
  try {
    Object.assign(hc, {actor: 1, readOnly: false, patient: 7, meta: {write_level: "clinical_confirm"}});
    const visit = {visit_id: 5, patient_id: 7, version: 3, kind: "pharmacy.delivery", visit_date: "2026-12-23"};
    for (const mode of ["busy", "conflict", "retry", "overtake", "both"]) {
      const items = [8, 9, 10, 11].map(id => ({patient_id: 7, from_visit_id: 4, from_visit_date: "2026-12-22",
        from_visit_version: 2, version: 1, carryover_id: id, state: "open", target_id: 5, target_version: 3,
        order: "earlier", body: "合成の申し送り" + id}));
      const writes = [];
      let reads = 0, release;
      sandbox.api = async () => {
        reads++;
        if (reads === 2 && mode === "retry") throw new Error("合成の通信断");
        if (reads === 2 && mode === "overtake") return new Promise(resolve => {release = resolve;});
        return {items: items.map(item => ({...item}))};
      };
      sandbox.hcPost = (op, data) => new Promise((resolve, reject) => {
        writes.push(code => {
          if (code) return reject(Object.assign(new Error("合成の保存結果"), {code}));
          items.find(item => item.carryover_id === data.carryover).state = "checked";
          resolve();
        });
      });
      const box = sandbox.visitRunCarryovers(visit, () => true);
      host.replaceChildren(box);
      await settle();
      const mark = input => {input.checked = true; return input.onchange();};
      const [a, , c, d] = box.querySelectorAll("input");
      const first = mark(a), last = mark(c), another = mark(d);
      items[1].state = "checked";
      writes[0](mode === "conflict" ? "version_conflict" : "outcome_unknown");
      writes[2]("version_conflict");
      await Promise.all([first, another]);
      const update = "申し送りの表示を更新する";
      const stale = button(box, update);
      if (mode === "retry" || mode === "overtake") {
        writes[1](); await last;
        const manual = stale.onclick();
        if (mode === "overtake") {
          await box.resumeCarryovers();
          release({items: []});
        }
        await manual;
        if (mode === "retry") await button(box, "もう一度読み込む").onclick();
        assert.equal(reads, 3);
      } else {
        await box.resumeCarryovers();
        await stale.onclick();
        if (mode === "both") await box.querySelectorAll("button")[1].onclick();
        assert.equal(reads, 1);
        writes[1](); await last;
        assert.equal(reads, 2);
      }
      assert.doesNotMatch(content(box), /合成の申し送り(9|10)/);
      const [ready, other] = box.querySelectorAll("input");
      assert.ok(!ready.disabled, mode);
      assert.equal(Boolean(other.disabled), mode !== "both", mode);
      assert.equal(writes.length, 3);
      const next = mark(ready);
      writes[3]("outcome_unknown");
      await next;
      await stale.onclick();
      await box.resumeCarryovers();
      assert.equal(box.querySelector("input").disabled, true, "a later failure needs a new review");
      assert.equal(writes.length, 4);
    }
  } finally {
    host.remove();
    Object.assign(sandbox, old);
    Object.assign(hc, before);
  }
}

async function checkSavingCarryovers() {
  const hc = vm.runInContext("hc", sandbox), before = {...hc}, host = document.createElement("div");
  const old = {api: sandbox.api, hcPost: sandbox.hcPost};
  document.body.append(host);
  try {
    for (const mode of ["resume", "normal", "actor", "patient", "version", "level", "closed", "hidden",
      "failed", "outcome_unknown", "version_conflict", "already_checked"]) {
      Object.assign(hc, {actor: 1, readOnly: false, patient: 7, meta: {write_level: "clinical_confirm"}});
      const visit = {visit_id: 5, patient_id: 7, version: 3, kind: "pharmacy.delivery", visit_date: "2026-12-23"};
      const items = [8, 9, 10].map(id => ({patient_id: 7, from_visit_id: 4, from_visit_date: "2026-12-22",
        from_visit_version: 2, version: 1, carryover_id: id, state: "open", target_id: 5, target_version: 3,
        order: "earlier", body: "合成の申し送り" + id}));
      const waiting = [];
      let reads = 0, current = true;
      sandbox.api = async route => {
        assert.equal(route, "hc/visit-carryovers");
        reads++;
        return {items: items.map(item => ({...item}))};
      };
      sandbox.hcPost = (op, data) => new Promise((resolve, reject) => {
        assert.equal(op, "visit_carryover.mark");
        waiting.push(() => {
          if (mode === "failed") return reject(new Error("合成の通信断"));
          if (data.carryover === 8 && ["outcome_unknown", "version_conflict", "already_checked"].includes(mode)) {
            if (mode === "already_checked") items[0].state = "checked";
            return reject(Object.assign(new Error("合成の保存結果"), {
              code: mode === "already_checked" ? "outcome_unknown" : mode}));
          }
          items.find(item => item.carryover_id === data.carryover).state = "checked";
          resolve();
        });
      });
      const box = sandbox.visitRunCarryovers(visit, () => current), memo = document.createElement("textarea");
      host.replaceChildren(box, memo);
      await settle();
      const [a, b, c] = box.querySelectorAll("input");
      a.checked = true;
      const first = a.onchange();
      c.checked = true;
      const second = c.onchange();
      memo.value = "入力中"; memo.focus();
      items[1].state = "checked";
      if (mode !== "normal") await Promise.all([box.resumeCarryovers(), box.resumeCarryovers()]);
      assert.equal(reads, 1);
      waiting[1](); await second;
      assert.equal(reads, 1);
      assert.ok(box.contains(b));
      if (mode === "actor") hc.actor++;
      if (mode === "patient") hc.patient++;
      if (mode === "version") visit.version++;
      if (mode === "level") hc.meta.write_level = "read";
      if (mode === "closed") current = false;
      if (mode === "hidden") box.hidden = true;
      waiting[0](); await first; await settle();
      const locked = ["outcome_unknown", "version_conflict"].includes(mode);
      const refreshed = locked || ["resume", "failed", "already_checked"].includes(mode);
      assert.equal(reads, refreshed ? 2 : 1, mode);
      assert.equal(waiting.length, 2);
      assert.equal(memo.value, "入力中");
      if (refreshed) {
        assert.equal(document.activeElement, memo);
        assert.equal(box.querySelectorAll("input").length, mode === "failed" ? 2 : locked ? 1 : 0);
        if (mode === "failed") {
          assert.match(content(box), /申し送りを保存できていません。合成の通信断/);
          assert.ok(box.querySelectorAll("input").every(control => !control.disabled));
        }
        if (mode === "already_checked") {
          assert.match(content(box), /保存結果を確認できません/);
          assert.doesNotMatch(content(box), /合成の申し送り8/);
        }
        if (locked) {
          assert.match(content(box), mode === "version_conflict" ? /更新され/ : /保存結果を確認できません/);
          const retry = box.querySelector("input");
          assert.equal(retry.disabled, true);
          retry.checked = true;
          await retry.onchange();
          await box.resumeCarryovers();
          assert.equal(box.querySelector("input").disabled, true);
          await button(box, "申し送りの表示を更新する").onclick();
          assert.ok(!box.querySelector("input").disabled);
          assert.equal(waiting.length, 2);
        }
        assert.doesNotMatch(content(box), /合成の申し送り9/);
      }
    }
  } finally {
    host.remove();
    Object.assign(sandbox, old);
    Object.assign(hc, before);
  }
}

async function checkVisitTodo() {
  const old = {api: sandbox.api, hcPost: sandbox.hcPost}, writes = [];
  const hc = vm.runInContext("hc", sandbox), prior = {actor: hc.actor, readOnly: hc.readOnly};
  const visit = {visit_id: 7, patient_id: 3, visit_date: "2026-12-20", version: 4, start_time: "13:00",
    status: "done", actual_start_time: "13:00", actual_end_time: "14:00"};
  const item = {patient_id: 3, from_visit_id: 2, from_visit_date: "2026-12-19", carryover_id: 5, carried: 2,
    state: "open", body: "合成の申し送り", order: "earlier", target_id: 7, target_version: 4, version: 3};
  const form = document.createElement("form"), input = document.createElement("textarea");
  input.name = "guidance"; input.maxLength = 500;
  form.append(input);
  const host = document.createElement("div");
  document.body.append(host);
  try {
    Object.assign(hc, {actor: 1, readOnly: false});
    const {rxPreviousRecord} = require("../rx_support");
    const recent = rxPreviousRecord({patient_id: 3, prescription_id: 8});
    const earlier = rxPreviousRecord({patient_id: 3, note: "合成の前回処方"});
    let diff = {state: "ok", items: ["合成の変更A", "合成の変更B"], evidence: [recent, earlier]};
    sandbox.api = async (route, params) => route === "hc/pharmacy/prescriptions" ?
      {items: [params.id === 7 ? earlier : recent]} : route === "hc/visit-carryovers" ?
      {items: [{...item, from_visit_version: 3, state: writes.length ? "checked" : "open"}, {...item, state: "checked"},
        {...item, from_visit_date: visit.visit_date, body: "時刻が不明な訪問", order: "unknown", order_reason: "完了待ち"},
        {...item, from_visit_date: visit.visit_date, from_visit_status: "done", from_actual_start_time: "09:00",
          from_actual_end_time: "10:00", from_visit_version: 2, carryover_id: 6, body: "午前中に確かめた別件",
          recheck: true, carried: 0, version: 4}]} :
      {sheet: {patient_id: 3, prescription_diff: diff, comparison_visit: {visit_id: 7, version: 4,
        visit_date: "2026-12-20", start_time: "13:00", actual_start_time: "13:00"}}};
    sandbox.hcPost = async (op, body, options) => {
      writes.push({op, body});
      const mark = {carryover_id: body.carryover, visit_id: 7, action: "checked", mark_id: 1,
        actor: 1, source_version: body.expected_source_version, visit_version: 4};
      assert.ok(options.verify({mark}));
      for (const key of ["actor", "visit_id", "carryover_id", "visit_version", "source_version", "mark_id"])
        assert.ok(!options.verify({mark: {...mark, [key]: null}}), key);
      return {mark};
    };
    const draw = () => sandbox.pharmacyRunDiff(visit, () => true, form);
    const carry = sandbox.visitRunCarryovers(visit, () => true), changes = draw();
    host.append(carry, changes, form);
    await settle();
    changes.querySelector(".tabs").lastElementChild.click();
    await settle();
    assert.equal(carry.querySelectorAll("input").length, 2);
    assert.match(content(carry), /午前中に確かめた別件[\s\S]*順序未確認[\s\S]*時刻が不明な訪問/);
    assert.ok([...host.querySelectorAll("input")].every(check => !check.checked));
    assert.equal(input.value, "");
    const mark = carry.querySelector("input");
    mark.focus();
    mark.checked = true;
    await Promise.all([mark.onchange(), mark.onchange(), carry.resumeCarryovers()]);
    assert.equal(carry.querySelectorAll("input").length, 1);
    assert.equal(document.activeElement, carry.querySelector("input"));
    assert.equal(writes[0].body.expected_source_version, 3);
    assert.equal(writes[0].op, "visit_carryover.mark");
    assert.equal(writes[0].body.expected_version, 3);
    assert.equal(writes[0].body.expected_visit_version, 4);
    const check = changes.querySelector("input");
    check.checked = true; check.onchange();
    assert.match(input.value, /合成の変更A/);
    assert.doesNotMatch(input.value, /合成の変更B/);
    assert.equal(writes.length, 1);
    const reopened = carry.querySelector("input");
    assert.match(content(carry), /実績を再確認[\s\S]*完了待ち/);
    hc.actor = 2;
    reopened.checked = true;
    await reopened.onchange();
    assert.equal(writes.length, 1);
    hc.actor = 1;
    await reopened.onchange();
    assert.equal(writes.length, 2);
    assert.equal(writes[1].body.expected_version, 4, "invalidated marks still advance the revision");
    assert.equal(writes[1].body.expected_source_version, 2);
    check.checked = false; check.onchange();
    assert.equal(input.value, "");
    for (const [state, pattern] of [["no_change", /違いはありません/], ["unreadable_direction", /原本/]]) {
      diff = {state, items: []};
      const box = draw();
      host.append(box);
      await settle();
      assert.match(content(box), pattern);
    }
    const reads = [];
    diff = {state: "ok", items: ["合成の変更C"], evidence: [recent, earlier]};
    let response = recent;
    sandbox.api = async (route, params) => {
      assert.equal(params.patient, visit.patient_id);
      if (route === "hc/pharmacy/previsit-sheet") return {sheet: {patient_id: 3, prescription_diff: diff,
        comparison_visit: {visit_id: 7, version: 4, visit_date: "2026-12-20", start_time: "13:00", actual_start_time: "13:00"}}};
      assert.equal(route, "hc/pharmacy/prescriptions");
      reads.push(params.id ?? "history");
      return {items: params.offset === 0 ? [recent, earlier] : [params.id === 7 ? earlier : response], more: false};
    };
    const panel = draw();
    host.append(panel);
    await settle();
    const [now, before, history, differences] = panel.querySelector(".tabs").children;
    assert.deepEqual(reads, [8]);
    assert.equal(now.getAttribute("aria-selected"), "true");
    assert.match(content(panel), /見本錠A/);
    assert.doesNotMatch(content(panel), /合成の前回処方/);
    before.onclick(); await settle();
    assert.match(content(panel), /合成の前回処方/);
    history.onclick(); await settle();
    assert.equal(panel.querySelectorAll(".rx-record").length, 2);
    differences.onclick();
    const choice = panel.querySelector("input");
    choice.checked = true; choice.onchange();
    assert.match(input.value, /合成の変更C/);
    now.onclick(); before.onclick(); differences.onclick(); await settle();
    assert.equal(panel.querySelector("input"), choice);
    assert.ok(choice.checked);
    assert.deepEqual(reads, [8, 7, "history"], "changing panels preserves each loaded prescription and its place");
    assert.equal(writes.length, 2);
    for (const change of [{version: 4}, {patient_id: 4}, {prescription_id: 9}, {voided_at: 1}]) {
      response = {...recent, ...change};
      const changed = draw();
      host.append(changed);
      await settle();
      assert.doesNotMatch(content(changed), /見本錠A/);
      assert.match(content(changed), /処方が変わりました/);
    }
  } finally {
    Object.assign(hc, prior);
    finishRun(host, () => Object.assign(sandbox, old));
  }
}

async function checkResidualSource() {
  const hc = vm.runInContext("hc", sandbox), before = {...hc};
  const old = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction};
  const visit = {patient_id: 3, visit_id: 5, visit_date: "2026-12-20", version: 4};
  const item = {...visit, item_key: 8, version: 1, drug_name: "合成薬A", drug_code: "a", code_system: "synthetic",
    unit: "包", quantity: 14, count_revision: "v1"};
  const rx = {...visit, prescription_id: 4, issued_on: "2026-12-19", lines: [{...item, quantity_unit: "錠"}]};
  for (const code of ["a", ""]) {
    for (const unit of ["包", ""]) {
      const stored = {...item, unit, drug_code: code, code_system: code ? "synthetic" : ""};
      const rows = sandbox.residualDrugRows(visit, rx, [stored]);
      assert.equal(rows[0], stored);
      assert.equal(rows[1].unit_conflict, true);
      assert.equal(rows[1].conflicting_items[0], stored);
    }
  }
  const reverse = sandbox.residualDrugRows(visit, {...rx, lines: [{...item, quantity_unit: "包"}]}, [{...item, unit: "錠"}]);
  assert.equal(reverse[1].unit_conflict, true);
  const repeated = sandbox.residualDrugRows(visit, {...rx, lines: [...rx.lines, ...rx.lines]}, []);
  assert.equal(repeated.length, 1);
  assert.equal(repeated[0].rx_position, null, "a repeated RP must not preselect one observation");
  const another = {...rx.lines[0], drug_name: "合成薬B", drug_code: "b"};
  const multiple = sandbox.residualDrugRows(visit, {...rx, lines: [...rx.lines, another, ...rx.lines, another]}, []);
  assert.ok(multiple.every(row => row.rx_position === null));
  assert.equal(new Set(multiple.map(sandbox.residualDrugKey)).size, 2, "draft identity separates repeated drugs of the same unit");
  const unnamed = {drug_name: "合成薬D", quantity_unit: "本"};
  for (const saved of [[], [{...item, drug_name: unnamed.drug_name, drug_code: "", code_system: "", unit: "本"}]]) {
    const held = sandbox.residualDrugRows(visit, {lines: [unnamed, unnamed], rp_numbers: [2, 3]}, saved);
    assert.deepEqual(Array.from(held.filter(row => row.unit_conflict), row => row.source_rp), [2, 3]);
    if (saved.length) assert.equal(held[0], saved[0]);
  }
  const box = sandbox.visitResiduals(visit, () => true, true), writes = [];
  const enter = (input, value) => {input.value = value; input.dispatchEvent(new sandbox.Event("input", {bubbles: true}));};
  let failed = true, observationReads = 0;
  try {
    Object.assign(hc, {actor: 1, patient: 3, scope: "all"});
    sandbox.reviewAction = async () => true;
    sandbox.api = async (route, params) => {
      if (route === "hc/pharmacy/prescriptions") {
        if (failed) throw new Error("合成の通信断");
        return {items: [rx]};
      }
      if (route === "hc/pharmacy/home-observations") {
        observationReads++;
        const observation = {...visit, observation_id: 7, version: 1, recorded_visit_date: visit.visit_date,
          targets: [{prescription_id: 4, prescription_version: 4, position: 1, drug_name: "合成薬A"}],
          current: true, source: "direct", place: "合成の棚", place_kind: "bag", result: "set", timing: "unknown"};
        return {patient_id: 3, items: [observation, {...observation, visit_id: 6, place: "別訪問の合成棚"}]};
      }
      assert.equal(params.visit, 5);
      return {items: [item], check: {...visit, state: "present", version: 0}};
    };
    sandbox.hcPost = async (op, body) => {
      writes.push(body);
      return {record: {...item, ...body.values, version: item.version + 1, actor_staff_id: 1, count_revision: "v2"}};
    };
    document.body.append(box);
    box.open = true;
    box.ontoggle();
    await settle();
    assert.match(content(box), /処方からの残薬候補を読み込めません/);
    const editor = box.querySelector(".residual-counter"), unit = editor.querySelector('[name="unit"]');
    const count = editor.querySelector('[name="quantity"]');
    enter(unit, "錠");
    await runTimers();
    assert.match(content(editor), /前の実測は14包/);
    assert.equal(writes.length, 0, "old quantity cannot silently change unit");
    failed = false;
    await button(box, "もう一度読み込む").onclick();
    await settle();
    assert.equal(box.querySelector(".residual-counter"), editor);
    assert.equal(unit.value, "錠");
    assert.equal(box.querySelectorAll(".residual-counter").length, 1);
    assert.match(content(box), /14包（明細 8）/);
    button(box, "保存済みの明細 8へ").click();
    assert.equal(document.activeElement, count);
    assert.equal(observationReads, 0);
    const panel = [...box.querySelectorAll("details")].find(d => content(d.firstChild) === "この訪問の現物確認");
    panel.open = true;
    await panel.ontoggle();
    assert.match(content(panel), /処方時の現物確認[\s\S]*合成の棚/);
    assert.doesNotMatch(content(panel), /別訪問の合成棚/);
    assert.equal(observationReads, 1);
    assert.equal(writes.length, 0);
    enter(count, "14");
    await editor.saveNow();
    assert.deepEqual([writes.length, writes[0].item_key, writes[0].count_revision, writes[0].values.quantity_confirmed],
      [1, 8, "v1", true]);
    assert.equal(unit.value, "錠");
    assert.equal(button(box, "保存済みの明細 8へ"), null);
    assert.match(content(panel), /合成の棚/);
    assert.equal(observationReads, 1);
    const form = await sandbox.residualForm(3, () => {}, item, {visit, refresh() {}});
    box.append(form);
    enter(form.querySelector('[name="unit"]'), "錠");
    await form.onsubmit({preventDefault() {}});
    assert.equal(writes.length, 1);
    enter(form.querySelector('[name="quantity"]'), "14");
    await form.onsubmit({preventDefault() {}});
    assert.deepEqual([writes.length, writes[1].item_key, writes[1].values.quantity_confirmed], [2, 8, true]);
    const free = await sandbox.residualForm(3, () => {}, {visit_id: 5}, {visit, free: true, items: [item], refresh() {}});
    box.append(free);
    const set = (name, value) => enter(free.querySelector('[name="' + name + '"]'), value);
    set("drug_name", item.drug_name);
    set("quantity", "0.5");
    set("unit", "錠");
    await free.onsubmit({preventDefault() {}});
    assert.equal(writes.length, 2, "manual entry cannot bypass the unit conflict");
    set("drug_name", "合成持参薬");
    set("stock_ref", "合成の別包");
    set("counted_at", "2026-12-20T09:00");
    await free.onsubmit({preventDefault() {}});
    assert.deepEqual([writes.length, writes[2].values.visit_id, writes[2].expected_visit_version, writes[2].values.quantity,
      writes[2].values.stock_ref, writes[2].values.counted_at], [3, 5, 4, 0.5, "合成の別包", "2026-12-20T09:00"]);
    enter(form.querySelector('[name="counted_at"]'), "2026-12-20T09:01");
    await form.onsubmit({preventDefault() {}});
    assert.equal(writes[3].values.quantity_confirmed, false, "editing the time alone is not another measurement");
    for (const automatic of [false, true]) for (const unit of ["錠", "包"]) {
      const view = sandbox.visitResiduals(visit, () => true, automatic);
      box.append(view);
      sandbox.api = async route => route.endsWith("prescriptions") ?
        {items: [{...rx, lines: [{drug_name: item.drug_name, quantity_unit: "錠"}]}]} :
        {items: [], check: {...visit, state: "present", version: 0}};
      let posts = 0;
      sandbox.hcPost = async (op, body) => {
        posts++;
        return {record: {...body.values, item_key: 10, version: 1, actor_staff_id: 1, count_revision: "v1"}};
      };
      view.open = true;
      await view.ontoggle();
      await settle();
      const previous = view.querySelector('[name="quantity"]');
      assert.ok(previous);
      button(view, "候補にない薬を記録").click();
      await settle();
      const extra = view.querySelector('[name="drug_name"]').closest("form");
      for (const [key, value] of Object.entries({drug_name: item.drug_name, quantity: "2", unit}))
        enter(extra.querySelector('[name="' + key + '"]'), value);
      await extra.onsubmit({preventDefault() {}});
      await settle();
      assert.equal(view.contains(previous), false, "a new saved entry retires the untouched candidate");
      const saved = [...view.querySelectorAll('[name="quantity"]')].filter(input => String(input.value) === "2");
      assert.equal(saved.length, 1);
      button(view, "保存済みの明細 10へ").click();
      assert.equal(document.activeElement, saved[0]);
      assert.equal(posts, 1);
      view.remove();
    }
  } finally {
    finishRun(box, () => {Object.assign(hc, before); Object.assign(sandbox, old);});
  }
}

async function checkResidualComparison() {
  const hc = vm.runInContext("hc", sandbox), before = {...hc};
  const old = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction};
  const visit = {patient_id: 3, visit_id: 5, visit_date: "2026-12-20", version: 4};
  const item = {...visit, item_key: 8, version: 1, drug_name: "合成薬A", drug_code: "a", code_system: "synthetic",
    unit: "錠", quantity: 2, count_revision: "v1", reuse: true, stock_ref: "合成の棚"};
  const host = document.createElement("div"), writes = [];
  const enter = (input, value) => {input.value = value; input.dispatchEvent(new sandbox.Event("input", {bubbles: true}));};
  const tap = (node, label) => button(node, label).onclick();
  let latest = {...item, quantity: 0, available_quantity: 0, version: 2, count_revision: "v2", actor_staff_id: 2};
  const read = () => ({check: {...visit, visit_version: 4}, items: [latest]});
  const conflict = async (op, body) => {
    writes.push(body);
    throw Object.assign(new Error("合成の版競合"), {code: "version_conflict"});
  };
  try {
    Object.assign(hc, {actor: 1, patient: 3, scope: "all"});
    sandbox.hcPost = conflict;
    sandbox.reviewAction = async () => true;
    document.body.append(host);
    const create = async () => {
      const editor = sandbox.residualCount(3, visit, item, () => true);
      host.append(editor);
      enter(editor.querySelector('[name="quantity"]'), "14");
      await editor.saveNow();
      return editor;
    };
    const editor = await create(), quantity = editor.querySelector('[name="quantity"]');
    const other = sandbox.residualCount(3, visit, {...item, item_key: 9, drug_name: "合成薬B", drug_code: "b"}, () => true);
    host.append(other);
    const unit = other.querySelector('[name="unit"]');
    unit.dispatchEvent(new sandbox.Event("compositionstart", {bubbles: true}));
    enter(unit, "ほ");
    enter(quantity, "13");
    await runTimers();
    assert.equal(writes.length, 1);
    assert.match(content(editor), /入力中（未保存） 13錠/);
    sandbox.api = async () => {throw new Error("合成の通信断");};
    await tap(editor, "保存内容を照合");
    assert.match(content(editor), /確認できません/);
    assert.equal(button(editor, "保存済みを採用"), null);
    sandbox.api = async route => {assert.equal(route, "hc/pharmacy/residuals"); return read();};
    await tap(editor, "保存内容を照合");
    assert.match(content(editor), /保存済み 0錠/);
    assert.equal(quantity.value, "13", "comparison alone never replaces input");
    latest = {...latest, version: 3, quantity: 13, count_revision: "v3"};
    await tap(editor, "保存済みを採用");
    assert.match(content(editor), /照合中に内容が変わりました/);
    assert.ok(sandbox.hasEditors(editor));
    assert.doesNotMatch(content(editor), /保存しました/);
    await tap(editor, "保存済みを採用");
    assert.ok(!sandbox.hasEditors(editor));
    assert.equal(document.activeElement, quantity);
    assert.equal(unit.value, "ほ");
    assert.ok(sandbox.hasEditors(other));
    assert.equal(writes.length, 1);
    unit.value = "錠";
    unit.dispatchEvent(new sandbox.Event("compositionend", {bubbles: true}));
    enter(quantity, "9");
    await editor.saveNow();
    latest = {...latest, version: 4, quantity: 7, count_revision: "v4"};
    await tap(editor, "保存内容を照合");
    await tap(editor, "数え直して訂正");
    await editor.saveNow();
    assert.equal(writes.length, 2, "resuming alone cannot replay the unsaved count");
    sandbox.hcPost = async (op, body) => {
      writes.push(body);
      return {record: {...latest, ...body.values, version: 5, actor_staff_id: 1, count_revision: "v5"}};
    };
    enter(quantity, "6");
    await editor.saveNow();
    assert.deepEqual([writes.length, writes[2].item_key, writes[2].expected_version, writes[2].count_revision,
      writes[2].values.quantity], [3, 8, 4, "v4", 6]);
    sandbox.hcPost = conflict;
    const blocked = await create(), fresh = latest;
    for (const changes of [{recounted_on: "2026-12-21"}, {used_quantity: 3, uses: [{used_quantity: 3}]},
      {taken_at: "2026-12-20T14:00", taken_quantity: 2}, {item_key: 99}, {visit_id: 8}, {patient_id: 4},
      {removed: true}, {unit: "包"}, {stock_ref: "別の合成棚"}, {drug_code: "z"}, {count_revision: null}]) {
      latest = {...fresh, ...changes};
      await tap(blocked, "保存内容を照合");
      assert.equal(button(blocked, "数え直して訂正"), null, JSON.stringify(changes));
    }
    assert.equal(writes.length, 4);
    latest = {...fresh, recounted_on: "2026-12-21", related_item_keys: [28]};
    const linked = {...item, visit_id: 6, quantity: 0, item_key: 28, related_item_keys: [8]};
    sandbox.api = async (_route, params) => params.id ? {items: [linked], more: false} : read();
    await tap(blocked, "保存内容を照合");
    const related = [...blocked.querySelectorAll("details")].find(n => content(n.firstChild).includes("関連する実測"));
    related.open = true;
    await related.ontoggle();
    assert.match(content(related), /実測 0錠/);
    const second = {...fresh, stock_ref: "別の合成棚", item_key: 10};
    sandbox.api = async () => ({...read(), items: [second, fresh]});
    assert.equal(await sandbox.residualHeld(3, visit, item, () => true), fresh);
    assert.equal(await sandbox.residualHeld(3, visit, {...second, item_key: null}, () => true), second);
    const manual = await sandbox.residualForm(3, () => {}, item, {visit, refresh() {}});
    host.append(manual);
    latest = fresh;
    const field = manual.querySelector('[name="quantity"]');
    enter(field, "0.5");
    assert.match(content(manual), /1未満です/);
    await manual.onsubmit({preventDefault() {}});
    await tap(manual, "保存内容を照合");
    await tap(manual, "保存済みを採用");
    assert.equal(field.value, "7");
    assert.doesNotMatch(content(manual), /1未満です/);
    assert.ok(!sandbox.hasEditors(manual));
    const correction = await sandbox.residualForm(3, () => {}, item, {visit, refresh() {}});
    host.append(correction);
    const original = correction.querySelector('[name="quantity"]');
    enter(original, "5");
    await correction.onsubmit({preventDefault() {}});
    await tap(correction, "保存内容を照合");
    await tap(correction, "数え直して訂正");
    enter(original, "2");
    assert.ok(sandbox.hasEditors(correction), "the original two tablets differ from the newly saved seven");
    enter(original, "7");
    assert.ok(!sandbox.hasEditors(correction));
    for (const code of ["residual_duplicate", "outcome_unknown"]) {
      const candidate = {...item, item_key: null, version: 0, quantity: null, count_revision: null};
      const form = await sandbox.residualForm(3, () => {}, candidate, {visit, refresh() {}});
      host.append(form);
      let posted = 0;
      sandbox.hcPost = async () => {posted++; throw Object.assign(new Error(code), {code});};
      const quantity = form.querySelector('[name="quantity"]');
      if (code === "outcome_unknown") {
        enter(form.querySelector('[name="unit"]'), "包");
        sandbox.api = async () => ({...read(), items: [{...fresh, unit: "包", quantity: 3}]});
      }
      enter(quantity, "3");
      await form.onsubmit({preventDefault() {}});
      await tap(form, "保存内容を照合");
      assert.equal(quantity.value, "3");
      await tap(form, "保存済みを採用");
      assert.equal(quantity.value, code === "outcome_unknown" ? "3" : "7");
      assert.equal(form.querySelector('[name="unit"]').value, code === "outcome_unknown" ? "包" : "錠");
      assert.equal(form.querySelector("fieldset").disabled, false);
      assert.equal(posted, 1);
    }
    let attempts = 0, adopted;
    const free = await sandbox.residualForm(3, () => {}, {visit_id: 5},
      {visit, free: true, items: [], refresh: record => {adopted = record;}});
    host.append(free);
    sandbox.hcPost = async () => {attempts++; throw Object.assign(new Error("重複"), {code: "residual_duplicate"});};
    sandbox.api = async () => ({...read(), items: [{...fresh, drug_code: "", code_system: ""}]});
    for (const [name, value] of Object.entries({drug_name: item.drug_name, quantity: "2", unit: "錠", stock_ref: item.stock_ref}))
      enter(free.querySelector('[name="' + name + '"]'), value);
    await free.onsubmit({preventDefault() {}});
    await free.onsubmit({preventDefault() {}});
    await tap(free, "保存内容を照合");
    await tap(free, "入力を破棄して保存済みを採用");
    assert.equal(adopted.item_key, item.item_key);
    assert.equal(attempts, 1);
    let shown;
    const another = await sandbox.residualForm(3, () => {}, {visit_id: 5},
      {visit, free: true, items: [], showCandidate: row => {shown = row;}, refresh: () => {}});
    host.append(another);
    sandbox.hcPost = async () => {
      attempts++;
      throw Object.assign(new Error("重複"), {code: "residual_duplicate",
        residualCandidates: [{item_key: fresh.item_key, version: fresh.version}]});
    };
    sandbox.api = async () => ({...read(), items: [fresh]});
    for (const [name, value] of Object.entries({drug_name: item.drug_name, quantity: "2", unit: "錠", stock_ref: item.stock_ref}))
      enter(another.querySelector('[name="' + name + '"]'), value);
    await another.onsubmit({preventDefault() {}});
    await tap(another, "保存内容を照合");
    assert.equal(button(another, "入力を破棄して保存済みを採用"), null);
    await tap(another, "保存済みの明細 8へ");
    assert.equal(shown.item_key, 8);
    await tap(another, "別の現物として数え直す");
    assert.equal(document.activeElement, another.querySelector('[name="stock_ref"]'));
    enter(another.querySelector('[name="stock_ref"]'), "合成の別包");
    await another.onsubmit({preventDefault() {}});
    assert.equal(attempts, 2, "a distinct reference still needs a fresh count");
    enter(another.querySelector('[name="quantity"]'), "3");
    await another.onsubmit({preventDefault() {}});
    assert.equal(attempts, 3);
    let resume;
    sandbox.api = () => new Promise(resolve => {resume = resolve;});
    const pending = tap(blocked, "保存内容を照合");
    hc.patient = 4;
    resume(read());
    await pending;
    assert.equal(blocked.querySelector('[name="quantity"]'), null);
    assert.doesNotMatch(content(blocked), /合成の棚|保存済み 7錠/);
    assert.equal(writes.length, 6);
  } finally {
    finishRun(host, () => {Object.assign(hc, before); Object.assign(sandbox, old);});
  }
}

async function checkRunResiduals() {
  const hc = vm.runInContext("hc", sandbox), actor = hc.actor;
  const old = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction};
  const visit = {patient_id: 3, visit_id: 5, visit_date: "2026-12-20"};
  const drug = {drug_name: "合成薬A", code_system: "synthetic", drug_code: "abc", quantity_unit: "錠"};
  const rx = {patient_id: 3, issued_on: "2026-12-19", prescription_kind: "temporary", lines: [drug, {...drug}, {drug_name: "合成薬B", total_unit: "包"}]};
  const rows = sandbox.residualDrugRows(visit, rx, [{...drug, item_key: 6, quantity: 0, unit: "錠"}]);
  assert.equal(rows.length, 2);
  assert.equal(rows[0].item_key, 6);
  assert.equal(rows[0].quantity, 0);
  assert.equal(rows[1].quantity, null);
  const conflicting = unitFirst => ({patient_id: 3, lines: [
    {drug_name: "合成薬C", code_system: "synthetic", drug_code: "same", quantity_unit: unitFirst},
    {drug_name: "合成薬C", code_system: "synthetic", drug_code: "same", quantity_unit: unitFirst === "錠" ? "包" : "錠"},
    {drug_name: "合成薬C", code_system: "synthetic", drug_code: "same", quantity_unit: unitFirst}]});
  for (const first of ["錠", "包"]) {
    const held = sandbox.residualDrugRows(visit, conflicting(first), []);
    assert.deepEqual(Array.from(held, row => row.unit).sort(), ["包", "錠"]);
    assert.deepEqual(Array.from(held, row => !!row.unit_conflict), [true, true], "same-unit duplicates count once, different units are held");
    const loose = sandbox.residualDrugRows(visit, {patient_id: 3, lines: [
      {drug_name: "合成薬D", quantity_unit: first}, {drug_name: "合成薬D", quantity_unit: first},
      {drug_name: "合成薬D", quantity_unit: first === "錠" ? "包" : "錠"}]}, []);
    assert.deepEqual([loose.length, loose.every(row => row.unit_conflict)], [2, true]);
    const savedUnit = {...drug, drug_name: "合成薬C", drug_code: "same", item_key: 7, version: 1, quantity: 2, unit: first};
    const kept = sandbox.residualDrugRows(visit, conflicting(first), [savedUnit]);
    assert.equal(kept.find(row => row.unit === first).item_key, 7);
    assert.equal(kept.find(row => row.unit === first).unit_conflict, undefined, "an exact saved record stays editable");
    assert.equal(kept.find(row => row.unit !== first).unit_conflict, true);
  }
  const savedOnly = sandbox.residualDrugRows(visit, null, [{...drug, item_key: 8, quantity: 2, unit: "錠"}]);
  assert.deepEqual([savedOnly.length, savedOnly[0].item_key], [1, 8], "saved residuals do not depend on a prescription candidate");
  const pageRx = (id, day, extra = {}) => ({patient_id: 3, prescription_id: id, issued_on: day,
    prescription_kind: id % 2 ? "temporary" : "regular", lines: [], ...extra});
  const latestOf = async (pages, day = visit.visit_date) => {
    const reads = [];
    sandbox.api = async (route, params) => {
      assert.equal(route, "hc/pharmacy/prescriptions");
      reads.push(params.offset);
      return pages[params.offset / 20] || {items: [], more: false};
    };
    return {latest: await sandbox.residualLatestRx(3, () => true, day), reads};
  };
  const future = Array.from({length: 20}, (_, index) => pageRx(100 + index, "2026-12-21"));
  const sameDayVoided = pageRx(80, "2026-12-20", {voided_at: 1});
  const sameDay = pageRx(79, "2026-12-20");
  const earlier = pageRx(70, "2026-12-06");
  let found = await latestOf([{items: future, more: true}, {items: [sameDayVoided, sameDay, earlier], more: false}]);
  assert.deepEqual(found.reads, [0, 20], "a page of twenty future prescriptions does not stop the search");
  assert.equal(found.latest.record.prescription_id, 79);
  assert.equal(found.latest.skippedFuture, true);
  found = await latestOf([{items: [pageRx(90, "2026-12-20"), pageRx(89, "2026-12-20")], more: false}]);
  assert.equal(found.latest.record.prescription_id, 90, "same-day order is the register's order, not a merge");
  found = await latestOf([{items: future, more: false}]);
  assert.deepEqual([found.latest.record, found.latest.skippedFuture], [null, true]);
  sandbox.api = async () => {throw new Error("must not read");};
  found = {latest: await sandbox.residualLatestRx(3, () => true, "unknown")};
  assert.equal(found.latest.unknownVisitDate, true);
  const wrongPatient = async () => {
    sandbox.api = async () => ({items: [{...pageRx(1, "2026-12-20"), patient_id: 4}], more: false});
    try {
      await sandbox.residualLatestRx(3, () => true, visit.visit_date);
      return false;
    } catch {return true;}
  };
  assert.equal(await wrongPatient(), true, "a late-arriving row for another patient is rejected");
  const box = sandbox.visitResiduals(visit, () => true);
  document.body.append(box);
  const writes = [];
  let reviews = 0;
  try {
    hc.actor = 1;
    sandbox.api = async (route, params) => {
      assert.equal(params.patient, 3);
      if (route === "hc/pharmacy/prescriptions") return params.offset ?
        {items: [rx]} : {items: [{patient_id: 3, voided_at: 1}], more: true};
      assert.equal(params.visit, 5);
      return {items: [], check: {...visit, state: "unchecked", declared: "unchecked", version: 0}};
    };
    sandbox.reviewAction = async () => {reviews++; return true;};
    sandbox.hcPost = async (op, body, options) => {
      writes.push({op, body});
      const answer = {record: {...body.values, item_key: 9, version: (body.expected_version || 0) + 1}};
      assert.ok(options.verify(answer));
      return answer;
    };
    box.open = true;
    box.ontoggle();
    await settle();
    assert.match(content(box), /12\/19\(.\)の臨時処方から表示しています/);
    assert.match(sandbox.residualRxScope({record: null, skippedFuture: true}), /訪問後の処方は候補にせず/);
    assert.match(sandbox.residualRxScope({record: null, unknownVisitDate: true}), /候補は推定しません/);
    const heldDraft = sandbox.residualCount(3, visit, {drug_name: "合成薬C", unit: "錠", unit_conflict: true}, () => true);
    box.append(heldDraft);
    const heldCount = heldDraft.querySelector('[name="quantity"]');
    heldCount.value = "0";
    heldCount.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    await runTimers();
    assert.equal(writes.length, 0, "an unresolved unit cannot create even an explicit zero by autosave");
    assert.match(content(heldDraft), /確認するまで保存しません/);
    const heldManual = await sandbox.residualForm(3, () => {}, {drug_name: "合成薬C", unit: "錠", unit_conflict: true},
      {visit, refresh() {}});
    box.append(heldManual);
    heldManual.querySelector('[name="quantity"]').value = "0";
    await heldManual.onsubmit({preventDefault() {}});
    assert.equal(writes.length, 0, "manual save is held before review or network traffic");
    assert.match(content(heldManual), /この候補からは保存しません/);
    assert.equal(button(box, "前回と同じ"), null);
    const [first, second] = [...box.querySelectorAll("form")].filter(form => !content(form).includes("合成薬C"));
    const input = first.querySelector('[name="quantity"]');
    assert.equal(input.value, "");
    const submit = form => form.onsubmit({preventDefault() {}});
    await submit(first);
    assert.equal(writes.length, 0);
    const decrease = button(first, "−");
    const nativeKey = (key, options = {}) => input.dispatchEvent(Object.assign(
      new sandbox.Event("keydown", {bubbles: true, cancelable: true}), {key, ...options}));
    assert.equal(nativeKey("ArrowDown"), false, "down must not turn an unknown quantity into a counted zero");
    assert.equal(nativeKey("ArrowDown", {repeat: true}), false);
    assert.ok(nativeKey("ArrowUp"));
    assert.ok(nativeKey("ArrowDown", {isComposing: true}));
    assert.ok(nativeKey("ArrowDown", {keyCode: 229}));
    input.validity = {badInput: true};
    assert.equal(nativeKey("ArrowDown"), false);
    assert.equal(nativeKey("ArrowUp"), false, "preserve a partially typed decimal");
    assert.ok(nativeKey("ArrowLeft"));
    button(first, "＋").click();
    assert.equal(input.value, "");
    input.validity = {badInput: false};
    for (let i = 0; i < 10; i++) decrease.click();
    assert.equal(input.value, "", "a medicine that has not been counted must stay blank");
    assert.equal(document.activeElement, input);
    assert.equal(sandbox.hasEditors(first), false);
    await submit(first);
    assert.equal(reviews, 0);
    assert.equal(writes.length, 0);
    button(first, "＋").click();
    assert.equal(input.value, "1");
    assert.ok(nativeKey("ArrowDown"), "allow a counted quantity to reach zero");
    assert.ok(nativeKey("ArrowUp"));
    input.value = "0.5";
    input.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    assert.match(content(first), /合成薬A（錠）は1未満です。数を直接入力してください。/);
    assert.equal(nativeKey("ArrowDown"), false, "the keyboard keeps a fractional count instead of making it zero");
    assert.equal(nativeKey("ArrowDown", {repeat: true}), false, "a held key follows the same rule");
    input.value = "0.25";
    input.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    assert.equal(nativeKey("ArrowDown"), false);
    input.value = "0.5";
    input.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    let inputEvents = 0;
    input.addEventListener("input", () => inputEvents++);
    decrease.click();
    assert.deepEqual([input.value, inputEvents], ["0.5", 0], "the button keeps the value and emits no autosave input");
    input.value = "1.5";
    input.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    decrease.click();
    assert.equal(input.value, "0.5", "one and a half steps down to one half");
    input.value = "1";
    input.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    decrease.click();
    assert.equal(input.value, "0", "one explicitly steps down to zero");
    const emitted = inputEvents;
    decrease.click();
    assert.equal(inputEvents, emitted, "repeating a no-op at zero emits no input");
    input.value = "9999";
    input.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    button(first, "＋").click();
    assert.deepEqual([input.value, inputEvents], ["9999", emitted + 1], "the upper bound does not emit another input");
    for (const invalid of ["-1", "9999.5"]) {
      input.value = invalid;
      assert.equal(nativeKey("ArrowDown"), false);
      assert.equal(nativeKey("ArrowUp"), false);
      decrease.click();
      button(first, "＋").click();
      assert.deepEqual([input.value, inputEvents], [invalid, emitted + 1]);
    }
    input.value = "1";
    input.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    decrease.click();
    assert.equal(input.value, "0");
    button(second, "＋").click();
    await Promise.all([submit(first), submit(first)]);
    assert.equal(reviews, 1);
    assert.equal(writes.length, 1);
    assert.equal(writes[0].op, "pharmacy/residual.save");
    assert.equal(writes[0].body.values.quantity, 0);
    assert.equal(writes[0].body.values.drug_code, "abc");
    assert.equal(second.querySelector('[name="quantity"]').value, "1");
    await submit(button(box, "残薬なし").closest("form"));
    assert.equal(writes.length, 1, "other quantities are still pending");
    button(second, "−").click();
    await submit(second);
    await submit(button(box, "残薬なし").closest("form"));
    assert.equal(writes[2].op, "pharmacy/residual.check");
    assert.equal(writes[2].body.values.state, "none");
    assert.equal(writes[2].body.expected_version, 0);
  } finally {
    finishRun(box, () => {hc.actor = actor; Object.assign(sandbox, old);});
  }
}

// Inside the visit record's draft a count has no button and no review: it is kept like the rest of the draft.
async function checkRunResidualDelay() {
  const hc = vm.runInContext("hc", sandbox), actor = hc.actor;
  const old = {api: sandbox.api, hcPost: sandbox.hcPost};
  const visit = {patient_id: 3, visit_id: 5, version: 4};
  const counter = sandbox.residualCount;
  const host = document.createElement("div"), writes = [];
  let release;
  try {
    hc.actor = 1;
    const row = counter(3, visit, {drug_name: "合成薬A錠 5mg", unit: "錠"}, () => true);
    const other = counter(3, visit, {drug_name: "合成薬B錠 5mg", unit: "錠"}, () => true);
    host.append(row, other);
    document.body.append(host);
    const input = row.querySelector('[name="quantity"]'), unit = row.querySelector('[name="unit"]');
    sandbox.hcPost = async (op, body) => {
      writes.push(body);
      if (writes.length === 1) await new Promise(resolve => {release = resolve;});
      return {record: {...body.values, item_key: 9, version: writes.length}};
    };
    // IME may start before the first input event or any change in the field's value.
    const review = sandbox.reviewAction;
    let left = false, asked = 0;
    try {
      sandbox.reviewAction = async () => {asked++; return false;};
      unit.dispatchEvent(new sandbox.Event("compositionstart", {bubbles: true}));
      await sandbox.leaveEditors(host, () => {left = true;}, {closing: true});
      assert.deepEqual([asked, left, row.needsSave(), writes.length], [1, false, true, 0]);
      assert.equal(document.activeElement, unit);
      unit.dispatchEvent(new sandbox.Event("compositionend", {bubbles: true}));
      assert.ok(!sandbox.hasEditors(host) && !row.needsSave(), "cancelled conversion leaves the unchanged row clean");
    } finally {sandbox.reviewAction = review;}
    button(row, "−").click();
    await runTimers();
    assert.deepEqual([input.value, writes.length], ["", 0]);
    button(row, "＋").click();
    button(row, "−").click();
    await runTimers();
    assert.equal(writes[0].expected_visit_version, 4);
    assert.equal(writes[0].values.quantity, 0);
    unit.dispatchEvent(new sandbox.Event("compositionstart", {bubbles: true}));
    input.value = "3";
    input.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    release();
    await settle();
    assertPendingVisitDraft(row, input, "3");
    assert.equal(other.querySelector('[name="quantity"]').value, "");
    unit.value = "ほ";
    unit.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    await sandbox.settleDrafts(host, () => {});
    assert.equal(writes.length, 1, "leaving cannot publish a half-converted unit to the ledger");
    assert.ok(sandbox.hasEditors(host) && row.needsSave());
    unit.value = "包";
    unit.dispatchEvent(new sandbox.Event("compositionend", {bubbles: true}));
    await sandbox.settleDrafts(host, () => {});
    await runTimers();
    assert.deepEqual(writes.map(body => [body.values.quantity, body.expected_version]), [[0, undefined], [3, 1]]);
    assert.equal(writes[1].values.unit, "包");
    assert.ok(!sandbox.hasEditors(host));
    assert.match(content(row), /保存しました/);
    // Clearing a new count before its timer fires sends neither a zero nor an empty row.
    const quantity = other.querySelector('[name="quantity"]');
    button(other, "＋").click();
    quantity.value = "";
    quantity.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    await runTimers();
    assert.equal(writes.length, 2);
    assert.equal(other.needsSave(), false);
    sandbox.hcPost = async () => {writes.push(null); throw Object.assign(new Error("合成の通信断"), {code: "outcome_unknown"});};
    sandbox.api = async () => ({check: visit, items: [{...visit, visit_id: 6, drug_name: "合成薬B錠 5mg"}]});
    button(other, "＋").click();
    await other.saveNow();
    await other.saveNow();
    assert.equal(writes.length, 3, "a response containing another visit is not evidence of an absent save");
    assert.match(content(other), /保存できたか確認できていません/);
    let reply;
    sandbox.api = () => new Promise(resolve => {reply = resolve;});
    const otherUnit = other.querySelector('[name="unit"]');
    button(other, "＋").click();
    await runTimers();
    otherUnit.dispatchEvent(new sandbox.Event("compositionstart", {bubbles: true}));
    otherUnit.value = "ほ";
    otherUnit.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    reply({check: visit, items: []});
    await settle();
    assert.equal(writes.length, 3, "rechecking a lost save must not send a unit still being composed");
    assert.ok(other.needsSave());
    sandbox.hcPost = async (op, body) => {
      writes.push(body);
      return {record: {...body.values, item_key: 12, version: 1}};
    };
    otherUnit.value = "包";
    otherUnit.dispatchEvent(new sandbox.Event("compositionend", {bubbles: true}));
    await runTimers();
    await sandbox.settleDrafts(host, () => {});
    assert.deepEqual([writes.length, writes.at(-1).values.quantity, writes.at(-1).values.unit], [4, 2, "包"]);
    assert.ok(!sandbox.hasEditors(host));
  } finally {
    finishRun(host, () => {hc.actor = actor; Object.assign(sandbox, old);});
  }
}

async function checkRunResidualAuthor() {
  const hc = vm.runInContext("hc", sandbox), actor = hc.actor;
  const old = {api: sandbox.api, hcPost: sandbox.hcPost};
  const visit = {patient_id: 3, visit_id: 5, version: 4};
  const drug = {drug_name: "合成薬A", unit: "錠", code_system: "synthetic", drug_code: "A"};
  const host = document.createElement("div");
  document.body.append(host);
  try {
    hc.actor = 1;
    for (const change of [{actor_staff_id: 2}, {actor_staff_id: undefined}, {drug_name: "別の薬名"}, {taken_at: "2026-12-20T10:00"}]) {
      const row = sandbox.residualCount(3, visit, drug, () => true);
      host.replaceChildren(row);
      const count = row.querySelector('[name="quantity"]');
      const record = {...visit, ...drug, version: 1, item_key: 9, quantity: 2, actor_staff_id: 1};
      let writes = 0, reads = 0, verify;
      sandbox.hcPost = async (op, body, options) => {
        writes++;
        verify = options.verify;
        throw Object.assign(new Error("応答なし"), {code: "outcome_unknown"});
      };
      sandbox.api = async () => {
        reads++;
        count.value = "3";
        count.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
        return {check: visit, items: [{...record, ...change}]};
      };
      count.value = "2";
      count.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
      await sandbox.settleDrafts(host, () => {});
      await runTimers();
      assert.equal(verify({record}), true);
      assert.equal(verify({record: {...record, ...change}}), false);
      assert.deepEqual([reads, writes, count.value, sandbox.hasEditors(host)], [1, 1, "3", true]);
      assert.match(content(row), /再送を止めました/);
      if (change.actor_staff_id === 2) assert.match(content(row), /別の職員/);
      assert.doesNotMatch(content(row), /保存しました/);
      sandbox.trackEditor(row, false);
    }
  } finally {
    finishRun(host, () => {hc.actor = actor; Object.assign(sandbox, old);});
  }
}

async function checkRunResidualsInDraft() {
  const hc = vm.runInContext("hc", sandbox), actor = hc.actor;
  const old = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction};
  const visit = {patient_id: 3, visit_id: 5, visit_date: "2026-12-20"};
  const rx = {patient_id: 3, issued_on: "2026-12-19", lines: [{drug_name: "合成薬A", quantity_unit: "錠"}, {drug_name: "合成薬B"}]};
  const writes = [], other = document.createElement("textarea");
  let reviews = 0, version = 0, answer = null, ledger = [], reads = 0, offline = false;
  const lost = () => {throw Object.assign(new Error("応答なし"), {code: "outcome_unknown"});};
  const open = async () => {
    const box = sandbox.visitResiduals(visit, () => true, true);
    document.body.append(box, other);
    box.open = true;
    box.ontoggle();
    await settle();
    return box;
  };
  const type = (input, value) => {
    input.value = value;
    input.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
  };
  let box;
  try {
    hc.actor = 1;
    sandbox.api = async route => {
      if (route === "hc/pharmacy/prescriptions") return {items: [rx]};
      reads++;
      if (offline) throw new Error("圏外");
      return {items: ledger, check: {...visit, state: "unchecked", declared: "unchecked", version}};
    };
    sandbox.reviewAction = async () => {reviews++; return true;};
    sandbox.hcPost = async (op, body, options) => {
      writes.push({op, body: JSON.parse(JSON.stringify(body))});
      if (answer) return answer(body, options);
      const reply = {record: {...body.values, actor_staff_id: hc.actor, item_key: 9, version: (body.expected_version || 0) + 1}};
      assert.ok(options.verify(reply));
      return reply;
    };
    box = await open();
    const [first, second] = box.querySelectorAll(".residual-counter");
    const count = first.querySelector('[name="quantity"]');
    assert.equal(first.dataset.autosave, "true");
    assert.deepEqual([count.getAttribute("aria-label"), first.querySelector('[name="unit"]').getAttribute("aria-label")],
      ["合成薬Aの数量", "合成薬Aの単位"], "each field says which medicine it counts");
    assert.equal(button(first, "残薬を保存"), null, "there is no button to press for each medicine");
    assert.equal(button(box, "残薬なし"), null, "the draft's own mark says there are none");
    assert.match(content(box), /自動で保存します/);
    assert.equal(first.needsSave(), false);
    button(first, "＋").click();
    button(first, "＋").click();
    assert.equal(first.needsSave(), true);
    assert.equal(writes.length, 0, "a count still being stepped is not sent for every press");
    const checked = reads;
    await runTimers();
    assert.deepEqual([writes.length, reviews, writes[0].op, writes[0].body.values.quantity, writes[0].body.values.unit],
      [1, 0, "pharmacy/residual.save", 2, "錠"]);
    assert.ok(reads > checked, "the result for the whole visit is read again");
    assert.equal(first.needsSave(), false);
    assert.ok(!sandbox.hasEditors(box));
    assert.match(content(first), /保存しました/);
    // A change made while a write is under way is sent next, and leaving waits for both. The fields stay usable.
    let release;
    answer = async (body, options) => {
      await new Promise(resolve => {release = resolve;});
      answer = null;
      return {record: {...body.values, item_key: 9, version: body.expected_version + 1}};
    };
    button(first, "−").click();
    const leaving = sandbox.settleDrafts(box, () => "left");
    await settle();
    assert.equal(writes.length, 2);
    assert.ok(!count.disabled, "counting goes on while the write is on its way");
    other.focus();
    type(count, "5");
    release();
    assert.equal(await leaving, "left");
    assert.deepEqual(writes.slice(1).map(({body}) => [body.values.quantity, body.expected_version, body.item_key]), [[1, 1, 9], [5, 2, 9]]);
    assert.equal(document.activeElement, other, "a save never takes the focus from another field");
    assert.ok(!sandbox.hasEditors(box));
    // A count without a unit is not kept, and says why; leaving still asks.
    button(second, "＋").click();
    await runTimers();
    assert.equal(writes.length, 3);
    assert.match(content(second), /数量の単位を入力してください/);
    assert.ok(sandbox.hasEditors(box));
    // A refused write keeps the count and offers the same write again.
    answer = () => {throw Object.assign(new Error("合成の失敗"), {code: "unavailable"});};
    type(second.querySelector('[name="unit"]'), "包");
    await runTimers();
    assert.equal(writes.length, 4);
    assert.match(content(second), /保存できていません（合成の失敗）/);
    assert.ok(second.needsSave());
    answer = null;
    await button(second, "もう一度保存").onclick();
    assert.deepEqual([writes.length, writes[4].body.values.unit, second.needsSave()], [5, "包", false]);
    // A count that was saved cannot go back to not counted here; the text says where a record is taken back.
    type(count, "");
    await runTimers();
    assert.equal(writes.length, 5);
    assert.match(content(first), /空欄に戻せません[\s\S]*患者の「処方」の「残薬」で取り消します/);
    // No answer: the ledger is read before anything is sent again. Out of reach the fields stay open and the focus stays.
    answer = lost;
    offline = true;
    type(count, "7");
    other.focus();
    await runTimers();
    assert.equal(writes.length, 6);
    assert.match(content(first), /保存できたか確認できていません/);
    assert.equal(document.activeElement, other);
    assert.ok(!count.disabled && first.needsSave());
    type(count, "8");
    await runTimers();
    assert.equal(writes.length, 6, "nothing more is sent until the ledger has been read");
    // The ledger holds the first write: the later count goes out as the next version.
    offline = false;
    answer = null;
    ledger = [{...visit, item_key: 9, version: 4, drug_name: "合成薬A", quantity: 7, unit: "錠",
      code_system: "", drug_code: "", actor_staff_id: 1}];
    await button(first, "保存できたか確かめる").onclick();
    assert.deepEqual([writes.length, writes[6].body.values.quantity, writes[6].body.expected_version], [7, 8, 4]);
    assert.ok(!first.needsSave());
    // It never arrived: the same count may be sent again, guarded by the version.
    answer = lost;
    ledger = [{...visit, item_key: 9, version: 5, drug_name: "合成薬A", quantity: 8, unit: "錠"}];
    type(count, "9");
    await runTimers();
    assert.match(content(first), /保存できていません（応答がありませんでした）/);
    answer = null;
    await button(first, "もう一度保存").onclick();
    assert.deepEqual([writes.length, writes[8].body.values.quantity, writes[8].body.expected_version], [9, 9, 5]);
    // The ledger holds something else: nothing more is sent from here.
    answer = lost;
    ledger = [{...visit, item_key: 9, version: 9, drug_name: "合成薬A", quantity: 1, unit: "錠"}];
    type(count, "3");
    await runTimers();
    assert.match(content(first), /台帳の記録と一致しません[\s\S]*開き直し/);
    type(count, "4");
    await runTimers();
    assert.equal(writes.length, 10);
    assert.equal(reviews, 0);
    // A count taken back while its result was unknown: once the ledger is read and nothing arrived, the question goes away.
    const third = second;
    answer = lost;
    offline = true;
    type(third.querySelector('[name="quantity"]'), "6");
    await runTimers();
    assert.match(content(third), /保存できたか確認できていません/);
    type(third.querySelector('[name="quantity"]'), "1");
    offline = false;
    answer = null;
    ledger = [{...visit, item_key: 9, version: 1, drug_name: "合成薬B", quantity: 1, unit: "包"}];
    const sentBefore = writes.length;
    await third.saveNow();
    assert.equal(writes.length, sentBefore);
    assert.match(content(third), /保存しました/);
    assert.doesNotMatch(content(third), /確認できていません/);
    assert.ok(!third.needsSave());
    box.remove();
    // Reopening uses the ledger's versions. Only a newly changed medicine has anything to send.
    ledger = [{...visit, item_key: 9, version: 9, drug_name: "合成薬A", quantity: 0, unit: "錠"},
      {...visit, item_key: 10, version: 2, drug_name: "合成薬B", quantity: 1, unit: "包"}];
    box = await open();
    const resumed = box.querySelectorAll(".residual-counter");
    assert.deepEqual(resumed.map(row => String(row.querySelector('[name="quantity"]').value)), ["0", "1"]);
    await sandbox.settleDrafts(box, () => {});
    assert.equal(writes.length, sentBefore);
    button(resumed[0], "＋").click();
    await sandbox.settleDrafts(box, () => {});
    await runTimers();
    assert.deepEqual(writes.slice(sentBefore).map(({body}) =>
      [body.item_key, body.expected_version, body.values.quantity]), [[9, 9, 1]]);
    assert.ok(!sandbox.hasEditors(box));
    box.remove();
    // A result recorded apart from the draft keeps its own control.
    version = 2;
    ledger = [];
    box = await open();
    assert.ok(button(box, "残薬なし"));
    const delayed = box.querySelector(".residual-counter");
    answer = lost;
    offline = true;
    type(delayed.querySelector('[name="quantity"]'), "5");
    await delayed.saveNow();
    const total = writes.length;
    let releaseRead;
    sandbox.api = () => new Promise(resolve => {releaseRead = resolve;});
    const checking = button(delayed, "保存できたか確かめる").onclick();
    hc.actor = 2;
    releaseRead({items: [], check: visit});
    await checking;
    assert.equal(writes.length, total, "a change of operator during the second read cannot resend the count");
    assert.match(content(delayed), /再送を止めました/);
    assert.equal(delayed.querySelector("input"), null);
  } finally {
    other.remove();
    finishRun(box, () => {hc.actor = actor; Object.assign(sandbox, old);});
  }
}

async function checkPreparationPosts(host, open) {
  const state = vm.runInContext("state", sandbox), generation = state.generation, api = sandbox.api;
  const snapshot = {generation_id: "visit-1"};
  const mcs = {project_id: 17, since: null, kind: "facility_group"};
  const data = {snapshot, since: null, sections: [{key: "replies", title: "合成の返信待ち", items: []},
    {key: "background", title: "合成の別の欄", items: []}]};
  const result = {patient_id: 7, snapshot, mcs, data};
  const start = async () => {
    await open();
    const posts = host.querySelector(".sheet-brief").closest("details");
    assert.equal(posts.closest(".visit-run").dataset.keepSnapshot, "1", "reconnection must preserve the open visit");
    posts.open = true;
    return posts;
  };
  let briefs = 0, response;
  sandbox.api = async (route, params) => {
    if (route !== "hc/sheet-brief") return api(route, params);
    briefs++;
    assert.deepEqual([params.patient, params.project], [7, 17]);
    return response();
  };
  try {
    state.generation = snapshot.generation_id;
    const posts = await start(), summary = posts.querySelector("summary");
    assert.equal(briefs, 0);
    response = () => {throw new TypeError("offline");};
    await posts.ontoggle();
    assert.equal(briefs, 1);
    assert.match(content(posts), /投稿を確認できません/);
    const retry = button(posts, "投稿だけ更新する");
    assert.ok(retry, "a failed preparation read must offer a local retry");
    retry.focus();
    let resume;
    response = () => new Promise(resolve => {resume = resolve;});
    const reading = retry.onclick();
    assert.equal(document.activeElement, summary);
    assert.equal(posts.querySelector("[aria-busy]"), null);
    let prevented = false;
    summary.onkeydown({key: "Enter", repeat: true, preventDefault() {prevented = true;}});
    assert.ok(prevented);
    posts.open = false; await posts.ontoggle();
    posts.open = true; await posts.ontoggle();
    assert.equal(briefs, 2);
    resume(result); await reading;
    await posts.ontoggle();
    assert.equal(briefs, 2);
    assert.match(content(posts), /合成の返信待ち/);
    assert.doesNotMatch(content(posts), /合成の別の欄/);
    assert.equal(content(posts).split("施設で共有する").length, 2);
    const other = button(host, "閉じる");
    other.focus();
    state.generation = "visit-2";
    for (const broken of [result, {}, {...result, patient_id: "7"}, {...result, snapshot: null},
      {...result, snapshot: {generation_id: "visit-2"}}, {...result, snapshot: {generation_id: "visit-2"},
        data: {...data, snapshot: {generation_id: "visit-2"}, sections: [null]}}]) {
      response = () => broken;
      await posts.ontoggle();
      assert.doesNotMatch(content(posts), /合成の返信待ち|施設で共有する/);
      assert.ok(button(posts, "投稿だけ更新する"));
    }
    state.generation = snapshot.generation_id;
    response = () => ({...result, data: {...data, since: 1}});
    await posts.ontoggle();
    assert.doesNotMatch(content(posts), /合成の返信待ち/);
    response = () => result;
    await button(posts, "投稿だけ更新する").onclick();
    assert.equal(document.activeElement, other);
    assert.match(content(posts), /合成の返信待ち/);
    assert.equal(content(posts).split("施設で共有する").length, 2);
    await other.onclick();
    for (const refused of [() => ({...result, patient_id: 8}), () => ({...result, mcs: {...mcs, project_id: 18}}),
      () => {throw Object.assign(new Error(), {code: "project_not_allowed"});}]) {
      const stopped = await start(), before = briefs;
      response = refused;
      await stopped.ontoggle();
      await stopped.ontoggle();
      assert.equal(briefs, before + 1);
      assert.doesNotMatch(content(stopped), /合成の返信待ち|投稿だけ更新する/);
      assert.match(content(stopped), /訪問を開き直し/);
      await button(host, "閉じる").onclick();
    }
    const fetch = sandbox.fetch, stub = sandbox.api;
    try {
      // Go through the shared decoder: a bad first reply must not pin the whole screen to its generation.
      const closed = await start();
      sandbox.api = realApi;
      state.generation = null;
      let release;
      sandbox.fetch = () => new Promise(resolve => {release = resolve;});
      const pending = closed.ontoggle();
      await settle();
      await button(host, "閉じる").onclick();
      release(reply(result)); await pending;
      assert.equal(state.generation, null, "a closed visit cannot choose the next visit's snapshot");
      for (const invalid of [{...result, patient_id: 8}, {...result, mcs: {...mcs, project_id: 18}},
        {...result, data: {...data, sections: [{...data.sections[0], items: [{project_id: 18, text: "合成の別室"}]}]}},
        {...result, data: {...data, project_ids: [17, 23]}},
        {...result, mcs: {...mcs, project_ids: [17, 19]}, data: {...data, project_ids: [17, 23]}}]) {
        sandbox.api = stub;
        const discarded = await start();
        sandbox.api = realApi;
        sandbox.fetch = async () => reply(invalid);
        await discarded.ontoggle();
        assert.equal(state.generation, null, "check the patient and the rendered rooms before adopting a snapshot");
        assert.match(content(discarded), /丸い矢印/);
        assert.doesNotMatch(content(discarded), /合成の別室|投稿だけ更新する/);
        await button(host, "閉じる").onclick();
      }
      sandbox.api = stub;
      const newer = await start();
      sandbox.api = realApi;
      for (const id of [3, " ", "different"]) {
        sandbox.fetch = async () => reply({...result, snapshot: {generation_id: id}});
        await newer.ontoggle();
        assert.equal(state.generation, null);
        assert.ok(button(newer, "投稿だけ更新する"));
      }
      state.generation = "visit-2";
      sandbox.fetch = async () => reply({error: "cursor_scope_or_generation_changed"}, false, 409);
      await newer.ontoggle();
      assert.ok(button(newer, "投稿だけ更新する"));
      let reads = 0;
      sandbox.fetch = async () => {reads++; return reply(result);};
      await newer.ontoggle(); await newer.ontoggle();
      assert.equal(reads, 1);
      assert.match(content(newer), /「更新」/);
      assert.doesNotMatch(content(newer), /合成の返信待ち|投稿だけ更新する/);
      state.generation = snapshot.generation_id;
      await newer.ontoggle();
      assert.equal(reads, 2);
      assert.match(content(newer), /合成の返信待ち/);
    } finally {sandbox.api = stub; sandbox.fetch = fetch;}
    await button(host, "閉じる").onclick();
    const reopened = await start(), before = briefs;
    response = () => null;
    await reopened.ontoggle();
    reopened.open = false; await reopened.ontoggle();
    response = () => result;
    reopened.open = true; await reopened.ontoggle();
    await reopened.ontoggle();
    assert.equal(briefs, before + 2);
    assert.match(content(reopened), /合成の返信待ち/);
  } finally {sandbox.api = api; state.generation = generation;}
}

async function checkNextVisit() {
  const run = code => vm.runInContext(code, sandbox), hc = run("hc"), before = {...hc};
  const saved = {api: sandbox.api, setScreen: sandbox.setScreen}, host = document.createElement("div");
  document.body.append(host);
  const date = run("siteToday()"), moves = [];
  const visit = (id, start, attrs = {}) => ({visit_id: id, patient_id: id, patient_name: "合成 " + id, visit_date: date,
    start_time: start, staff_id: 1, kind: "care", status: "planned", version: 1, created_at: 10, ...attrs});
  const done = visit(5, "10:00", {status: "done", version: 2});
  let answer, reads = 0;
  const show = async (rows, record = done) => {
    answer = rows;
    const box = run("visitRunNext")(record, () => true);
    host.replaceChildren(...[box].filter(Boolean));
    await settle();
    return content(host);
  };
  try {
    Object.assign(hc, {actor: 1, scope: "all", staff: [{staff_id: 1, name: "合成 一", active: true}]});
    sandbox.setScreen = (screen, options) => moves.push([screen, options]);
    sandbox.api = async (route, params) => {
      assert.equal(route, "hc/schedule");
      assert.equal(params.view, "overview"); assert.equal(params.date, date);
      reads++;
      if (answer instanceof Error) throw answer;
      return {visits: answer};
    };
    const text = await show([visit(1, "09:00"), done, visit(2, "10:30", {staff_id: 2}), visit(3, "10:40", {status: "done"}),
      visit(4, "11:00"), visit(6, null)]);
    assert.match(text, /次の訪問\s+11:00\s+合成 4（患者ID 4）/);
    assert.equal(host.querySelectorAll("button").length, 1);
    host.querySelector("button").onclick();
    assert.equal(moves[0][0], "visits");
    assert.equal(moves[0][1].todayTarget.next.visit_id, 4);
    assert.ok(moves[0][1].todayTarget.current());
    assert.doesNotMatch(JSON.stringify(moves[0]), /合成/);
    assert.match(await show([done, visit(7, "10:00")]), /合成 7/, "another resident at the same time comes next");
    assert.match(await show([visit(1, "09:00"), done, visit(6, null)]), /時刻未定\s+合成 6/);
    assert.match(await show([visit(1, "09:00"), done]), /合成 1/, "an earlier visit still planned is not lost");
    assert.match(await show([done]), /残っていません/);
    assert.match(await show(new Error("合成の失敗")), /読み込めませんでした/);
    answer = [visit(4, "11:00")];
    await button(host, "もう一度読み込む").onclick();
    await settle();
    assert.match(content(host), /合成 4/);
    const count = reads;
    assert.equal(await show([], {...done, visit_date: "2020-01-01"}), "");
    assert.equal(reads, count, "another day has no next visit to look for");
  } finally {host.remove(); Object.assign(hc, before); Object.assign(sandbox, saved);}
}

async function checkLostRunAnswer() {
  const sample = require("../../../fixtures/visit_run_reply.json");
  const hc = vm.runInContext("hc", sandbox), before = {...hc};
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, visitReceipts: sandbox.visitReceipts, visitProposals: sandbox.visitProposals};
  const row = {...sample.visit, visit_date: "2026-12-23", staff_id: 1}, host = document.createElement("div");
  document.body.append(host);
  const lost = () => Object.assign(new Error("保存結果を確認できませんでした。"), {code: "outcome_unknown"});
  let run, writes, after;
  const open = async () => {
    run = {...sample, episode: {...sample.episode, phase: "departed"}};
    writes = [];
    const stops = [];
    const flow = await sandbox.pharmacyVisitRun(row, () => true, text => stops.push(text));
    const section = document.createElement("div");
    section.className = "visit-run-stage";
    section.append(flow.stage("onsite", () => {}));
    host.replaceChildren(section);
    flow.shown("onsite", section);
    await button(host, "到着を記録").onclick();
    return stops;
  };
  try {
    hc.actor = 1;
    sandbox.visitReceipts = sandbox.visitProposals = () => document.createElement("div");
    sandbox.api = async () => {if (run instanceof Error) throw run; return run;};
    sandbox.hcPost = async (op, body) => {writes.push(body); run = after(run); throw lost();};
    const arrived = data => ({...data, episode: {...data.episode, version: 5, phase: "onsite"}});
    after = arrived;
    assert.deepEqual(await open(), [], "the read shows the current state, not who recorded it");
    assert.match(content(host), /最新の記録を表示しています.*到着を記録済み/s);
    assert.doesNotMatch(content(host), /保存しました/);
    assert.equal(writes.length, 1);
    assert.equal(writes[0].expected_patient_version, sample.visit.patient_version);
    after = data => data;
    assert.deepEqual(await open(), []);
    assert.match(content(host), /保存できていません。もう一度お試しください/);
    after = arrived;
    await button(host, "到着を記録").onclick();
    assert.equal(writes[1].expected_episode_version, 4, "the second try carries the same version");
    assert.equal(writes[1].expected_patient_version, sample.visit.patient_version);
    assert.match(content(host), /到着を記録済み/);
    for (const change of [data => ({...data, episode: {...data.episode, version: 5, phase: "blocked"}}),
      data => ({...arrived(data), visit: {...data.visit, patient_version: data.visit.patient_version + 1}}),
      () => new Error("合成の切断")]) {
      after = change;
      const stops = await open();
      assert.equal(stops.length, 1);
      assert.equal(stops[0], "保存結果を確認できませんでした。");
      assert.doesNotMatch(content(host), /保存しています|保存結果を確認しています/);
      assert.equal(writes.length, 1);
    }
  } finally {host.remove(); Object.assign(hc, before); Object.assign(sandbox, saved);}
}

// An interrupted visit goes on only through a recorded departure. Interrupting is its own write, with a reason.
async function checkRunInterruption() {
  const sample = require("../../../fixtures/visit_run_reply.json");
  const hc = vm.runInContext("hc", sandbox), before = {...hc};
  const saved = Object.fromEntries(["api", "hcPost", "visitWork", "visitVoiceBorrow", "visitReceipts", "visitProposals",
    "reviewAction", "audioRecordingState", "MutationObserver"].map(key => [key, sandbox[key]]));
  const host = document.createElement("div");
  document.body.append(host);
  const lost = () => Object.assign(new Error("保存結果を確認できませんでした。"), {code: "outcome_unknown"});
  const phase = (name, more = {}) => ({...sample, missing: [], receipt: {...sample.receipt, state: "no"},
    episode: {...sample.episode, phase: name, blocked_reason: name === "blocked" ? "合成の体調不良" : null, ...more}});
  let run, writes, reloads, reviews, answer, reply, recording;
  // The ledger of the server: a resumed visit starts again with its own times.
  const store = (op, body) => {
    const version = run.episode.version + (run.episode.phase === "blocked" && body.to === "departed" ? 2 : 1);
    const episode = op.endsWith(".block") ? {phase: "blocked", blocked_reason: body.reason} :
      body.to === "departed" ? {phase: "departed", blocked_reason: null, departed_at: 1781060000, onsite_at: null} : {phase: body.to};
    run = {...run, episode: {...run.episode, ...episode, version}};
    return {run};
  };
  const open = async () => {
    writes = []; reviews = [];
    const start = sandbox.visitRunButton({...sample.visit, visit_date: "2026-12-23"},
      unchanged => reloads.push(unchanged), {patient_id: 7, version: sample.visit.patient_version, name: "合成 花子"});
    host.replaceChildren(start);
    await start.onclick();
    return host.querySelector(".visit-run");
  };
  const tap = label => button(host, label).onclick();
  const stage = slot => host.querySelectorAll(".visit-run-stage").find(node => !node.hidden)?.id === "visit-run-" + slot;
  const steps = () => host.querySelector(".visit-run-body").querySelector(".tabs").children;
  const interrupted = reason => {
    assert.ok(stage("prepare"));
    assert.match(content(host.querySelector(".visit-run-interrupted")), new RegExp("中断しています.*中断の理由　" + reason, "s"));
    for (const label of ["記録せずに次へ", "到着を記録", "訪問を中断"]) assert.equal(button(host, label), null);
    assert.ok(button(host, "再出発を記録して訪問中へ"));
    assert.equal(steps()[1].getAttribute("aria-disabled"), "true");
    assert.equal(steps()[2].getAttribute("aria-disabled"), "true");
  };
  try {
    Object.assign(hc, {readOnly: false, actor: 1, scope: "all", staff: [{staff_id: 1, active: true, qualifications: []}],
      modules: {pharmacy: {visitRun: {open: sandbox.pharmacyVisitRun,
        onsite: () => sandbox.el("div", null, "record-checklist", sandbox.el("textarea", null, "", {name: "memo"}))}}},
      meta: {modules: [{name: "pharmacy"}], visit_kinds: {[sample.visit.kind]: "合成訪問"}, write_level: "clinical_confirm"}});
    sandbox.visitWork = () => null;
    sandbox.visitVoiceBorrow = () => ({node: document.createElement("div"), giveBack() {}});
    sandbox.visitReceipts = sandbox.visitProposals = () => document.createElement("div");
    sandbox.MutationObserver = undefined;
    sandbox.audioRecordingState = () => recording;
    sandbox.reviewAction = async review => {reviews.push(review); return answer;};
    sandbox.api = withoutTags(async () => run);
    sandbox.hcPost = async (op, body, {verify}) => {
      writes.push([op, structuredClone(body)]);
      const data = await reply(op, body);
      if (!verify(data)) throw lost();
      return data;
    };
    reloads = []; reply = store; recording = null; answer = "合成の体調不良";

    // 1. Opened again while interrupted: neither the tab, nor a skip, nor a stale control sends or moves on.
    run = phase("blocked");
    await open();
    interrupted("合成の体調不良");
    await steps()[1].onclick?.();
    await steps()[2].onclick?.();
    assert.ok(stage("prepare"));
    assert.deepEqual(writes, []);
    // Coming back from a post to a later step finds the interruption, not the step.
    await tap("閉じる");
    const listed = {...sample.visit, visit_date: "2026-12-23"}, start = sandbox.visitRunButton(listed, unchanged => reloads.push(unchanged), {name: "合成 花子"});
    host.replaceChildren(start);
    await start.resumeRun({valid: () => true, patient: 7, run: {staff: 1, date: listed.visit_date, next: sandbox.dayVisitRef(listed), slot: "onsite"}});
    assert.ok(host.querySelector(".visit-run"));
    interrupted("合成の体調不良");
    await tap("再出発を記録して訪問中へ");
    assert.deepEqual(writes, [["pharmacy/visit-run.progress", {visit: 41, expected_patient_version: 8, expected_visit_version: 3,
      expected_episode_version: 4, to: "departed"}]]);
    assert.ok(stage("onsite"));
    await tap("到着を記録");
    assert.equal(writes[1][1].expected_episode_version, 6, "a resumed visit is two recorded steps on");
    await tap("戻る");
    assert.equal(host.querySelector(".visit-run-interrupted")?.hidden, true);
    assert.equal(button(host, "再出発を記録して訪問中へ"), null);
    await tap("閉じる");
    assert.deepEqual(reloads.splice(0), [true]);

    // 2. Interrupted on the way and at the patient's. The reason goes once, and the visit shows where it stands.
    for (const from of ["departed", "onsite"]) {
      run = phase(from);
      await open();
      await Promise.all([tap("訪問を中断"), tap("訪問を中断")]);
      assert.deepEqual(writes, [["pharmacy/visit-run.block", {visit: 41, expected_patient_version: 8, expected_visit_version: 3,
        expected_episode_version: 4, reason: "合成の体調不良"}]]);
      assert.equal(reviews[0].reason.limit, 500);
      assert.match(JSON.stringify(reviews[0].fields), /合成 花子.*患者ID 7/);
      assert.doesNotMatch(reviews[0].description, /録音/);
      interrupted("合成の体調不良");
      await tap("再出発を記録して訪問中へ");
      assert.equal(writes[1][1].expected_episode_version, 5);
      assert.ok(button(host, "到着を記録"), "the next attempt has its own arrival");
      await tap("閉じる");
      assert.deepEqual(reloads.splice(0), [true], "interrupted and resumed: the row's times moved even in the same phase");
    }
    // The final form stays mounted. Only a time taken from the first arrival should follow the second one.
    const arrival = clock => Date.parse("2026-12-23T" + clock + ":00+09:00") / 1000;
    for (const manual of [null, "09:07", ""]) {
      run = phase("onsite", {onsite_at: arrival("09:00")});
      await open();
      await tap("訪問を終える");
      const start = host.querySelector('[name="actual_start_time"]');
      assert.equal(start.value, "09:00");
      if (manual !== null) {
        start.value = manual;
        start.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
      }
      await tap("戻る");
      await tap("訪問を中断");
      await tap("再出発を記録して訪問中へ");
      reply = (op, body) => {
        const result = store(op, body);
        result.run.episode.onsite_at = arrival("10:15");
        return result;
      };
      await tap("到着を記録");
      reply = store;
      await tap("訪問を終える");
      assert.equal(start.value, manual ?? "10:15");
      assert.equal(sandbox.hasEditors(start.closest("form")), manual !== null);
      await tap("閉じる");
      reloads.length = 0;
    }
    // Not before leaving, and not once it is over.
    run = phase("planned");
    await open();
    assert.ok(button(host, "記録せずに次へ"), "an ordinary visit can still skip the record");
    await tap("記録せずに次へ");
    assert.equal(button(host, "訪問を中断"), null);
    assert.deepEqual(writes, []);
    await tap("閉じる");
    for (const change of [{episode: {...sample.episode, phase: "visit_finished"}}, {visit: {...sample.visit, status: "done", version: 4}}]) {
      run = {...phase("onsite"), ...change};
      await open();
      assert.match(content(host), /訪問の進みを確認できませんでした/);
      assert.equal(button(host, "訪問を中断"), null);
      await tap("閉じる");
    }
    reloads = [];

    // 3. No reason, no operator, or input that is not saved yet: nothing is sent.
    run = phase("onsite");
    await open();
    answer = null;
    await tap("訪問を中断");
    assert.ok(stage("onsite"));
    hc.actor = null;
    await tap("訪問を中断");
    assert.equal(reviews.length, 1, "without an operator the reason is not asked for");
    hc.actor = 1; answer = "合成の体調不良";
    const memo = host.querySelector('[name="memo"]');
    sandbox.trackEditor(memo, true, "合成の記録");
    await tap("訪問を中断");
    assert.equal(reviews.length, 1);
    assert.match(content(host), /入力した内容を先に保存してください/);
    sandbox.trackEditor(memo, false);
    assert.deepEqual(writes, []);

    // 4. A recording belongs to its own control. Interrupting says that it goes on and does not stop it.
    recording = "recording";
    await tap("訪問を中断");
    assert.match(reviews[1].description, /録音は続きます/);
    assert.equal(writes.length, 1);
    interrupted("合成の体調不良");
    recording = null;
    await tap("閉じる");

    // 5. Refused: the reason stays for the next try with the same version.
    run = phase("onsite");
    await open();
    reply = () => {throw Object.assign(new Error("合成の失敗"), {code: "unavailable"});};
    await tap("訪問を中断");
    assert.match(content(host), /保存できていません。合成の失敗/);
    assert.ok(stage("onsite"));
    reply = store;
    await tap("訪問を中断");
    assert.equal(reviews[1].reason.value, "合成の体調不良");
    assert.deepEqual(writes.map(([, body]) => body.expected_episode_version), [4, 4]);
    interrupted("合成の体調不良");
    await tap("閉じる");

    // 6. Another operator may have recorded the same reason. Show the current state without attributing the write.
    run = phase("onsite");
    await open();
    reply = () => {run = phase("blocked", {version: 5}); throw lost();};
    await tap("訪問を中断");
    assert.equal(writes.length, 1);
    interrupted("合成の体調不良");
    assert.match(content(host), /今回の保存結果は不明です。最新の記録を表示しています/);
    assert.doesNotMatch(content(host), /保存しました/);
    reply = () => {throw lost();};
    await tap("再出発を記録して訪問中へ");
    assert.match(content(host), /保存できていません。もう一度お試しください/);
    interrupted("合成の体調不良");
    assert.equal(writes.length, 2);
    await tap("閉じる");
    const elsewhere = [
      () => {run = phase("blocked", {version: 5, blocked_reason: "合成の別の理由"}); throw lost();},
      () => {run = phase("onsite", {version: 5}); throw lost();},
      () => {run = {...phase("blocked", {version: 5}), visit: {...sample.visit, staff_id: 2}}; throw lost();},
      () => {throw Object.assign(new Error("合成の競合"), {code: "version_conflict"});},
      // An answer about another visit, another version, or without the interruption is no success.
      (op, body) => {const data = store(op, body); run = phase("onsite", {version: 6}); return {run: {...data.run, visit: {...data.run.visit, visit_id: 42}}};},
      (op, body) => {const data = store(op, body); run = phase("onsite", {version: 6}); return {run: {...data.run, episode: {...data.run.episode, version: 4}}};},
      (op, body) => {const data = store(op, body); run = phase("onsite", {version: 6}); return {run: {...data.run, episode: {...data.run.episode, phase: "onsite"}}};},
    ];
    for (const change of elsewhere) {
      run = phase("onsite"); reloads = [];
      await open();
      reply = change;
      await tap("訪問を中断");
      assert.match(content(host), /開き直して/);
      assert.doesNotMatch(content(host), /保存しました|保存しています|保存結果を確認しています/);
      assert.equal(writes.length, 1);
      await tap("閉じる");
      assert.deepEqual(reloads, [true]);
    }

    // 7. The operator changes while the reason is written or the answer is awaited: nothing more is sent or shown.
    reply = store;
    for (const during of ["review", "write"]) {
      run = phase("onsite");
      hc.actor = 1;
      const editor = await open();
      const change = () => {hc.actor = 2; editor.refreshActor();};
      if (during === "review") sandbox.reviewAction = async () => {change(); return "前の職員の理由";};
      else {
        sandbox.reviewAction = async () => "前の職員の理由";
        reply = (op, body) => {const data = store(op, body); change(); return data;};
      }
      await tap("訪問を中断");
      assert.equal(writes.length, during === "review" ? 0 : 1);
      assert.match(content(editor), /開き直して/);
      assert.doesNotMatch(content(editor), /前の職員の理由|合成 花子/);
    }
    // The next operator reads the interrupted visit again from the ledger.
    reply = store;
    await open();
    interrupted("前の職員の理由");
  } finally {
    finishRun(host, () => {Object.assign(hc, before); Object.assign(sandbox, saved);});
  }
}

// The day's rows show the recorded progress, so closing a visit whose progress may have changed reads them again, once.
async function checkRunRowsReadBack() {
  const sample = require("../../../fixtures/visit_run_reply.json");
  const hc = vm.runInContext("hc", sandbox), before = {...hc};
  const saved = Object.fromEntries(["api", "hcPost", "visitWork", "visitVoiceBorrow", "visitReceipts", "visitProposals"]
    .map(key => [key, sandbox[key]]));
  const host = document.createElement("div");
  document.body.append(host);
  const dialog = document.createElement("dialog");
  let runs, reads, failure, release;
  const rows = () => {
    runs = {}; reads = []; failure = null;
    const starts = [41, 42].map(id => {
      const visit = {...sample.visit, visit_id: id};
      runs[id] = {...sample, visit, episode: null, accompany: {...sample.accompany, state: "unknown"}};
      const wrap = document.createElement("div");
      wrap.className = "visit-wrap";
      wrap.append(sandbox.visitRunButton({...visit, visit_date: "2026-12-23", staff_id: 1},
        unchanged => {reads.push([id, unchanged]);}, {name: "合成 花子"}));
      return wrap;
    });
    host.replaceChildren(...starts);
    return starts.map(wrap => wrap.firstChild);
  };
  const depart = () => button(host, "出発を記録して訪問中へ").onclick();
  const close = () => button(host.querySelector(".visit-run"), "閉じる").onclick();
  try {
    Object.assign(hc, {readOnly: false, actor: 1, scope: "all", staff: [{staff_id: 1, active: true, qualifications: []}],
      modules: {pharmacy: {visitRun: {open: sandbox.pharmacyVisitRun}}},
      meta: {modules: [{name: "pharmacy"}], visit_kinds: {[sample.visit.kind]: "合成訪問"}, write_level: "clinical_confirm"}});
    sandbox.visitWork = () => null;
    sandbox.visitVoiceBorrow = () => ({node: document.createElement("div"), giveBack() {}});
    sandbox.visitReceipts = sandbox.visitProposals = () => document.createElement("div");
    sandbox.api = withoutTags(async (route, params) => runs[params.visit]);
    sandbox.hcPost = async (op, body) => {
      if (failure === "hold") await new Promise(resolve => {release = resolve;});
      else if (failure) throw Object.assign(new Error("合成の失敗"), {code: failure});
      runs[body.visit] = {...runs[body.visit], episode: {...sample.episode, version: 1, phase: body.to}};
      return {run: runs[body.visit]};
    };
    let [first] = rows(), second, pending;
    await first.onclick(); await close();
    assert.deepEqual(reads, [], "a visit that was only looked at changes no row");

    [first, second] = rows();
    await first.onclick(); await depart(); await second.onclick();
    assert.deepEqual(reads, [], "a read now would remove the visit that is being opened");
    assert.equal(host.querySelectorAll(".visit-run").length, 1);
    assert.equal(host.querySelector(".visit-run").parentNode, second.parentNode);
    await close();
    assert.deepEqual(reads, [[42, true]], "the row left behind is read when the next visit closes");

    [first] = rows(); failure = "hold";
    await first.onclick(); pending = depart(); await close();
    assert.deepEqual(reads, [], "a read before the reply can still return the old progress");
    assert.equal(first.disabled, true);
    assert.match(content(first), /保存結果を確認中/);
    release(); await pending; await settle();
    assert.deepEqual(reads, [[41, true]]);

    [first] = rows(); failure = "hold";
    const typing = document.createElement("input");
    host.append(typing);
    await first.onclick(); pending = depart(); await close();
    sandbox.trackEditor(typing, true, "合成の入力");
    release(); await pending; await settle();
    assert.deepEqual(reads, [], "a late reply does not interrupt what is being typed elsewhere");
    assert.equal(first.disabled, false);
    assert.match(content(first), /訪問予定を更新する/);
    await first.onclick();
    assert.deepEqual(reads, [[41, true]], "the row's button reads when asked");
    sandbox.trackEditor(typing, false);

    [first] = rows(); failure = "hold";
    await first.onclick(); pending = depart(); await close();
    dialog.open = true;
    document.body.append(dialog);
    release(); await pending; await settle();
    assert.deepEqual(reads, [], "a late reply does not redraw the rows behind an open confirmation");
    assert.match(content(first), /訪問予定を更新する/);
    dialog.remove();
    await first.onclick();
    assert.deepEqual(reads, [[41, true]]);

    [first, second] = rows(); failure = "hold";
    await first.onclick(); pending = depart(); await second.onclick();
    release(); await pending; await settle();
    assert.deepEqual(reads, [], "a late reply does not remove the visit opened in the meantime");
    assert.match(content(first), /開いている訪問を閉じてから更新する/);
    await first.onclick();
    assert.deepEqual(reads, [], "pressing the row left behind does not remove the open visit either");
    assert.equal(host.querySelector(".visit-run").parentNode, second.parentNode);
    await close();
    assert.deepEqual(reads, [[42, true]]);
    await first.onclick();
    assert.deepEqual(reads, [[42, true], [41, true]], "the row can still be read by hand if that read failed");
    assert.match(content(first), /訪問予定を更新する/);

    [first] = rows(); failure = "version_conflict";
    await first.onclick(); await depart();
    assert.match(content(host), /開き直して/);
    await close();
    assert.deepEqual(reads, [[41, true]], "another screen's record stopped this one, so the row may be old");
  } finally {
    discardRunEditors(host); host.remove(); dialog.remove();
    Object.assign(hc, before); Object.assign(sandbox, saved);
  }
}

async function checkRunReviewChanges(host, open, tap, submit, writes) {
  const original = {visitWork: sandbox.visitWork, api: sandbox.api, reviewAction: sandbox.reviewAction};
  const before = writes.length;
  let release, reviews = 0;
  try {
    sandbox.visitWork = () => ({control: () => null,
      review: (patient, visit) => sandbox.paymentReview(patient, visit, {collection: "pending"})});
    sandbox.api = async (route, params) => {
      if (route !== "hc/pharmacy/coverage-on") return original.api(route, params);
      assert.equal(params.patient, 7);
      return new Promise(resolve => {release = resolve;});
    };
    sandbox.reviewAction = async () => {reviews++; return true;};
    await open();
    await tap("訪問を終える");
    const tabs = host.querySelector(".visit-run-body").querySelector(".tabs").children;
    const form = button(host, "実施として記録").closest("form");
    form.querySelector('[name="staff_id"]').value = "1";
    const doctor = host.querySelector('[name="doctor"]'), name = doctor.value;
    const edit = value => {
      doctor.value = value;
      doctor.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    };
    const reading = submit(form);
    await tabs[1].onclick();
    edit("合成 別医師");
    assert.ok(sandbox.hasEditors(doctor.closest("form")));
    release({billing: {}});
    await reading;
    assert.equal(reviews, 0, "a late billing read must not ask to complete the visit behind the editor");
    assert.ok(host.contains(doctor));
    assert.equal(doctor.value, "合成 別医師");
    edit(name);
    await tabs[2].onclick();
    release = null;
    const roundTrip = submit(form);
    await tap("戻る");
    await tap("訪問を終える");
    release({billing: {}});
    await roundTrip;
    assert.equal(reviews, 0, "returning to the same step cannot revive the earlier review");
    assert.match(content(form), /工程を移動したため/);
    // The payment check has finished. A new edit during approval must still block the write.
    sandbox.api = original.api;
    sandbox.visitWork = original.visitWork;
    sandbox.reviewAction = async () => {edit("合成 変更後"); return true;};
    await submit(form);
    assert.match(content(form), /ほかの入力を先に保存/);
    edit(name);
    const start = form.querySelector('[name="actual_start_time"]');
    sandbox.reviewAction = async () => {start.value = "09:45"; return true;};
    await submit(form);
    assert.match(content(form), /実施内容が変わりました/);
    assert.equal(start.value, "09:45");
    assert.equal(writes.length, before);
  } finally {Object.assign(sandbox, original);}
  await tap("閉じる");
}

async function checkRunPreparationDraft(host, row, tap) {
  const stage = host.querySelector(".visit-run-stage");
  const tabs = host.querySelector(".visit-run-body").querySelector(".tabs").children;
  const observation = sandbox.homeEditor({patient_id: row.patient_id, visits: [row], targets: []}, () => true, () => {}, {visit: row});
  stage.append(observation);
  await tap("新しい観察を記録");
  const place = observation.querySelector('[name="place"]');
  const edit = value => {
    place.value = value;
    place.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
  };
  const initial = place.value;
  edit("合成の置き場所");
  for (const next of [() => tabs[1].onclick(), () => tap("記録せずに次へ"), () => tap("出発を記録して訪問中へ")]) {
    await next();
    assert.equal(tabs[0].getAttribute("aria-selected"), "true");
    assert.match(content(host), /入力した内容を先に保存/);
    assert.equal(document.activeElement, place);
    assert.equal(place.value, "合成の置き場所");
  }
  edit(initial);
  assert.ok(!sandbox.hasEditors(stage));
  const auto = document.createElement("div");
  stage.append(auto);
  auto.dataset.autosave = "true";
  auto.needsSave = () => true;
  let release;
  auto.saveNow = () => new Promise(resolve => {release = resolve;});
  const pending = tabs[1].onclick();
  assert.equal(tabs[0].getAttribute("aria-selected"), "true");
  release();
  await pending;
  assert.equal(tabs[1].getAttribute("aria-selected"), "true");
  auto.remove();
  await runTimers();
  await tabs[0].onclick();
}

async function checkPharmacyRun() {
  const sample = require("../../../fixtures/visit_run_reply.json");
  const hc = vm.runInContext("hc", sandbox), before = {...hc};
  const keys = ["api", "hcPost", "reviewAction", "visitWork", "visitVoiceBorrow", "visitProposals", "visitReceipts",
    "documentOpener", "openRegisterSearchHit", "setScreen", "indexedDB", "caches", "MutationObserver"];
  const saved = new Map(keys.map(key => [key, Object.getOwnPropertyDescriptor(sandbox, key)]));
  const uses = require("../runtime").storageUses, count = uses.length;
  const host = document.createElement("div");
  document.body.append(host);
  const row = {...sample.visit, patient_id: 7, visit_date: "2026-12-23", staff_id: 1};
  let run = sample, writes = [], reloads = [], failure, release, receiptChanged, notified = 0, receiptForms = 0;
  const proto = host.constructor.prototype;
  const attributeWrites = {setAttribute: proto.setAttribute, removeAttribute: proto.removeAttribute};
  const open = async () => {
    // The visits in a patient's chart take their patient version from the chart header.
    const {patient_version, ...listed} = row;
    const start = sandbox.visitRunButton(listed, unchanged => reloads.push(unchanged),
      {patient_id: row.patient_id, version: patient_version, name: "合成 花子", project_id: 17});
    host.replaceChildren(start);
    await start.onclick();
    return host.querySelector(".visit-run");
  };
  const tap = label => button(host, label).onclick();
  const submit = form => form.onsubmit({preventDefault() {}});
  try {
    for (const name of ["indexedDB", "caches"]) Object.defineProperty(sandbox, name, {configurable: true,
      get() {uses.push(name); throw new Error(name);}});
    Object.assign(hc, {readOnly: false, actor: 1, scope: "all", staff: [{staff_id: 1, active: true, qualifications: []}],
      modules: {pharmacy: {visitRun: {open: sandbox.pharmacyVisitRun,
        onsite: () => sandbox.el("div", null, "visit-run-record",
          sandbox.el("div", null, "visit-run-rx", sandbox.el("button", "今回")),
          sandbox.el("div", null, "record-checklist", sandbox.el("textarea"), sandbox.el("input", null, "", {name: "quantity"}),
            sandbox.el("p", null, "record-check-status", {tabIndex: -1}, sandbox.el("button", "もう一度保存"))))}}},
      meta: {modules: [{name: "pharmacy"}], visit_kinds: {[row.kind]: "合成訪問"}, write_level: "clinical_confirm"}});
    sandbox.visitWork = () => null;
    sandbox.visitVoiceBorrow = () => ({node: document.createElement("div"), giveBack() {}});
    sandbox.visitReceipts = (visit, current, changed) => {receiptChanged = changed; receiptForms++; return document.createElement("div");};
    sandbox.visitProposals = () => document.createElement("div");
    sandbox.reviewAction = async () => true;
    sandbox.api = withoutTags(async (route, params) => {
      assert.equal(route, "hc/pharmacy/visit-run");
      assert.equal(params.patient, 7); assert.equal(params.visit, 41);
      return run;
    });
    sandbox.hcPost = async (op, body, {verify}) => {
      writes.push({op, body});
      if (failure === "hold") await new Promise(resolve => {release = resolve;});
      else if (failure) throw Object.assign(new Error("合成の失敗"), {code: failure});
      const done = op.endsWith(".finish");
      const record = done ? {...row, ...body.values, status: "done", version: 4} : null;
      const episode = {...sample.episode, version: (run.episode?.version || 0) + 1,
        phase: done ? "visit_finished" : body.to || run.episode?.phase || "planned"};
      run = {...run, episode, visit: record || run.visit, accompany: body.accompany || run.accompany,
        receipt: body.receipt ? {...run.receipt, state: body.receipt} : run.receipt,
        missing: body.receipt === "no" ? [] : run.missing};
      assert.ok(verify({run, record}));
      assert.ok(!verify({run: {...run, visit: {...run.visit, visit_id: 42}}, record}));
      assert.ok(!verify({run: {...run, visit: {...run.visit, patient_version: row.patient_version + 1}}, record}));
      assert.ok(!verify({run: {...run, visit: {...run.visit, created_at: row.created_at + 1}}, record}));
      return {run, record};
    };
    run = {...sample, instruction_summary: {prescription_id: 64, prescription_version: 3, issued_on: "2026-12-22",
      previous_prescription_id: 51, previous_prescription_version: 2,
      visit_sheet: {requires_attention: true, items: [{kind: "continuous_infusion", label: "持続注射",
        status: "different", changed_axes: ["rate"], targets: [{scope: "line", number: 2}], check_required: true,
        summary: "持続注射：変更あり（rate）"}]}}};
    await open();
    assert.match(document.activeElement.textContent, /2 .*訪問中/);
    const notice = host.querySelector(".rx-visit-instruction-changes");
    assert.equal(notice.parentNode, host.querySelector(".visit-run-split"), "a narrow screen starts in the prescription pane");
    assert.match(content(notice), /2行目[\s\S]*持続注射：流量に変更あり/);
    const originalOpen = sandbox.openRegisterSearchHit, opened = [];
    sandbox.openRegisterSearchHit = (item, section, {workTarget, expectedVersion, line}) =>
      opened.push([item.patient_id, item.prescription_id, section, workTarget.sourceOnly, expectedVersion, line]);
    button(notice, "処方ID 64 第3版を確認").onclick();
    button(notice, "処方ID 51 第2版を確認").onclick();
    button(notice, "2行目を開く").click();
    assert.deepEqual(opened, [[7, 64, "prescriptions", true, 3, null], [7, 51, "prescriptions", true, 2, null],
      [7, 64, "prescriptions", true, 3, 2]]);
    assert.equal(writes.length, 0);
    sandbox.openRegisterSearchHit = originalOpen;
    run = sample;
    // The visit has three parts. Going along and the prescription are folded beside the record, with their state.
    const split = host.querySelector(".visit-run-split"), folds = [...host.querySelectorAll(".visit-run-fold")];
    assert.ok(split.querySelector(".visit-run-side") && folds.length === 2);
    assert.match(content(folds[0].querySelector("summary")), /往診への同行/);
    assert.match(content(folds[1].querySelector("summary")), /未記録\s*処方箋の受け取り/);
    assert.ok(!folds[1].open);
    const views = () => host.querySelector(".visit-run-views");
    assert.deepEqual([...views().children].map(button => button.textContent), ["到着・受取", "処方", "聞き取り"]);
    assert.equal(views().children[1].getAttribute("aria-pressed"), "true");
    const visitShell = host.querySelector(".visit-run"), visitBody = host.querySelector(".visit-run-body");
    visitShell.scrollTop = 250;
    visitBody.scrollTop = 80;
    await views().children[2].onclick();
    assert.equal(split.dataset.visitPane, "notes");
    assert.equal(visitShell.scrollTop, 0);
    assert.equal(visitBody.scrollTop, 0);
    // Focus follows a tap or the Tab key. The narrow layout hides every pane other than the selected one.
    const focusIn = (field, pane) => {
      field.dispatchEvent(new sandbox.Event("focusin", {bubbles: true}));
      assert.equal(split.dataset.visitPane, pane);
      assert.equal([...views().children].findIndex(tab => tab.getAttribute("aria-pressed") === "true"),
        ["events", "rx", "notes"].indexOf(pane));
    };
    focusIn(split.querySelector(".record-checklist").querySelector("textarea"), "notes");
    focusIn(split.querySelector(".visit-run-rx").querySelector("button"), "rx");
    // Prescription changes and notes share the draft. Its status and retry belong to both views.
    const status = split.querySelector(".record-check-status");
    focusIn(status, "rx");
    focusIn(status.querySelector("button"), "rx");
    focusIn(split.querySelector('[name="quantity"]'), "notes");
    focusIn(status, "notes");
    focusIn(status.querySelector("button"), "notes");
    focusIn(folds[0].querySelector("summary"), "events");
    await views().children[0].onclick();
    assert.equal(split.dataset.visitPane, "events");
    assert.equal(host.querySelectorAll(".visit-run-fold")[1], folds[1]);
    await views().children[1].onclick();
    assert.equal(writes.length, 0, "switching views of a visit records no event");
    visitShell.scrollTop = 180;
    await tap("訪問を終える");
    assert.equal(visitShell.scrollTop, 0);
    assert.equal(host.querySelector('[name="actual_start_time"]').value, "", "an arrival of another day is not this visit's start");
    const work = [...host.querySelectorAll(".visit-run-work")].map(node => [node.tagName, content(node)]);
    assert.ok(work.some(([tag, text]) => tag === "button" && /調剤・監査\s*まだ/.test(text)));
    const step = name => [...host.querySelectorAll(".visit-run-work")].find(node => content(node).trimStart().startsWith(name));
    const actions = [];
    sandbox.setScreen = (screen, options) => actions.push([screen, {...options}]);
    // A visit listed for its own day can belong to someone today's scope cannot open.
    const {enabled, scope, scopeResolved} = hc;
    Object.assign(hc, {enabled: true, scope: "facility:5", scopeResolved: {patients: [], projects: []}});
    await step("薬歴").onclick();
    assert.deepEqual(actions, []);
    assert.match(content(host), /いまの範囲に入らない患者です。「患者の範囲」を「全体」にすると開けます。/);
    Object.assign(hc, {enabled, scope, scopeResolved});
    await step("調剤・監査").onclick();
    const [screen, {workTarget, ...selection}] = actions.pop();
    assert.deepEqual([screen, selection], ["pharmacy.dispensing", {patient: 7, visit: 41, order: 12}]);
    assert.equal(workTarget.date, row.visit_date);
    assert.equal(workTarget.created, sample.visit.created_at);
    assert.ok(workTarget.current());
    sandbox.setScreen = (screen, options) => actions.push([screen, options.patient, options.section,
      options.workTarget.visit, options.workTarget.created]);
    sandbox.openRegisterSearchHit = (item, section, context) =>
      actions.push([item.source, item.patient_id, item.record_id, section, context?.workTarget.visit, context?.workTarget.created]);
    sandbox.documentOpener = () => null;
    await step("報告書").onclick();
    assert.deepEqual(actions.pop(), ["patients", 7, "reports", 41, sample.visit.created_at]);
    sandbox.documentOpener = kind => kind === "pharmacy.visit_report" ? () => {} : null;
    await step("報告書").onclick();
    assert.deepEqual(actions.pop(), ["patients", 7, "reports", 41, sample.visit.created_at]);
    await step("薬歴").onclick();
    assert.deepEqual(actions.pop(), ["records", 7, 9, "records", 41, sample.visit.created_at]);
    assert.match(content(host), /足りない記録/);
    assert.equal(button(host, "実施として記録").disabled, true);
    const form = button(host, "実施として記録").closest("form");
    form.querySelector('[name="staff_id"]').value = "1";
    await submit(form);
    assert.equal(writes.length, 0);
    assert.equal(receiptForms, 0, "the form for a receipt is not made before it is opened");
    await tap("処方箋を受け取ったか");
    assert.equal(views().children[0].getAttribute("aria-pressed"), "true");
    assert.ok(host.querySelectorAll(".visit-run-fold")[1].open, "the missing record is opened where it is entered");
    assert.equal(receiptForms, 1);
    assert.equal(document.activeElement, button(host, "受け取りなし"));
    await Promise.all([tap("受け取りなし"), tap("受け取りなし")]);
    assert.equal(writes.length, 1);
    assert.equal(writes[0].body.expected_episode_version, 4);
    assert.equal(writes[0].body.expected_visit_version, 3);
    assert.equal(writes[0].body.expected_patient_version, row.patient_version);
    await receiptChanged();
    await tap("訪問を終える");
    assert.equal(button(host, "実施として記録").disabled, false);
    await submit(form);
    assert.equal(writes[1].op, "pharmacy/visit-run.finish");
    assert.equal(writes[1].body.expected_episode_version, 5);
    assert.equal(writes[1].body.expected_patient_version, row.patient_version);
    assert.ok(!Object.hasOwn(writes[1].body.values, "status"));
    assert.match(content(host), /実施済み/);
    await step("報告書").onclick();
    assert.deepEqual(actions.pop(), ["patients", 7, "reports", 41, sample.visit.created_at]);
    await tap("閉じる");
    // A report can predate completion, or belong to a visit changed back to planned.
    // Read the set for that visit even if the office has since disabled new-form creation.
    hc.meta.documents = {"pharmacy.visit_report": [1]};
    run = {...sample, followup: sample.followup.map(item => item.kind === "report" ? {...item, ids: [12]} : item)};
    await open();
    await tap("訪問を終える");
    for (const enabled of [false, true]) {
      sandbox.documentOpener = () => enabled ? () => {} : null;
      await step("報告書").onclick();
      assert.deepEqual(actions.pop(), ["patients", 7, "reports", 41, sample.visit.created_at]);
    }
    await tap("閉じる");
    // Never treat an untyped report number as a document or another visit's record.
    for (const ids of [[], [9, 10]]) {
      run = {...sample, followup: sample.followup.map(item => item.kind === "drug_history" ? {...item, ids} :
        item.kind === "report" ? {...item, ids: [9]} : item)};
      await open();
      await tap("訪問を終える");
      await step("報告書").onclick();
      assert.deepEqual(actions.pop(), ["patients", 7, "reports", 41, sample.visit.created_at]);
      await tap("閉じる");
    }
    run = {...sample, episode: null, accompany: {...sample.accompany, state: "unknown"}};
    await open();
    await tap("出発を記録して訪問中へ");
    assert.equal(writes[2].body.expected_episode_version, null);
    assert.equal(writes[2].body.expected_patient_version, row.patient_version);
    assert.equal(writes[2].body.to, "departed");
    // An opened receipt form is made again once the doctor who was joined is known; one that was never opened is not made.
    const fold = host.querySelectorAll(".visit-run-fold")[1], made = receiptForms;
    fold.open = true;
    fold.ontoggle();
    fold.ontoggle();
    assert.equal(receiptForms, made + 1, "opening twice makes one form");
    await tap("13:30 合成 医院の往診に同行する");
    assert.equal(writes[3].body.accompany.external_id, 5);
    assert.equal(receiptForms, made + 2);
    assert.equal(fold.querySelectorAll("div").length, 2, "the earlier form is replaced, not kept beside the new one");
    const doctor = host.querySelector('[name="doctor"]');
    doctor.value = "合成 一郎";
    doctor.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    failure = "unavailable";
    await submit(doctor.closest("form"));
    assert.equal(doctor.value, "合成 一郎");
    assert.match(content(host), /保存できていません/);
    failure = "version_conflict";
    await submit(doctor.closest("form"));
    assert.match(content(host), /開き直して/);
    assert.doesNotMatch(content(host), /保存しています/);
    assert.equal(doctor.value, "合成 一郎");
    const attemptsBeforeRefresh = writes.length;
    await submit(doctor.closest("form"));
    assert.equal(writes.length, attemptsBeforeRefresh, "a conflict locks writes until the visit has been reopened");
    const read = reloads.length;
    await tap("閉じる");
    assert.deepEqual(reloads.slice(read), [true], "the row that still shows the old progress is read again");
    run = {...sample, episode: {...sample.episode, phase: "departed"}};
    await open();
    assert.match(document.activeElement.textContent, /2 .*訪問中/);
    // The refusal to move on with unsaved input goes away with the save it asked for.
    const watchers = [], waiting = /入力した内容を先に保存してください/;
    sandbox.MutationObserver = class {
      constructor(callback) {this.callback = callback; watchers.push(this);}
      observe(target, options) {Object.assign(this, {target, options});}
      disconnect() {this.target = null;}
    };
    // Only the attribute writes of the page itself notify, after the running code, as in a browser.
    for (const name of Object.keys(attributeWrites)) proto[name] = function(attribute, ...value) {
      attributeWrites[name].call(this, attribute, ...value);
      for (const watcher of watchers) {
        if (!watcher.target?.contains(this) || !watcher.options.attributeFilter.includes(attribute)) continue;
        queueMicrotask(() => {if (watcher.target) {notified++; watcher.callback();}});
      }
    };
    const refuse = async () => {
      const joined = host.querySelector('[name="doctor"]');
      await views().children[0].onclick();
      joined.value = "合成 二郎";
      joined.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
      await views().children[1].onclick();
      assert.equal(views().children[0].getAttribute("aria-pressed"), "true");
      assert.match(content(host), waiting);
      assert.equal(joined.value, "合成 二郎");
      await tap("訪問を終える");
      assert.match(content(host), waiting);
      return joined.closest("form");
    };
    await refuse();
    await tap("閉じる");
    assert.ok(watchers.length && watchers.every(watcher => !watcher.target), "closing the visit stops the watch");
    await open();
    const joinedForm = await refuse();
    failure = "unavailable";
    await submit(joinedForm);
    await settle();
    assert.ok(notified, "the failed save was noticed");
    assert.match(content(host), waiting, "the input is still unsaved");
    failure = null;
    await submit(joinedForm);
    await settle();
    assert.doesNotMatch(content(host), waiting);
    assert.ok(watchers.every(watcher => !watcher.target));
    failure = "hold";
    const pending = tap("到着を記録");
    await tap("閉じる");
    release(); await pending;
    assert.equal(host.querySelector(".visit-run"), null);
    run = {...sample, episode: null, missing: ["accompany", "receipt"], accompany: {state: "unknown"}};
    const priorWrites = writes.length;
    await checkPreparationPosts(host, open);
    await checkRunPreparationDraft(host, row, tap);
    await tap("記録せずに次へ");
    assert.ok(button(host, "到着を記録"));
    assert.equal(writes.length, priorWrites);
    const tabs = host.querySelector(".visit-run-body").querySelector(".tabs").children;
    await tabs[0].onclick();
    await tabs[1].onclick();
    assert.equal(tabs[1].getAttribute("aria-selected"), "true");
    assert.equal(writes.length, priorWrites, "a tab change alone does not record departure or arrival");
    await tap("閉じる");
    // The arrival recorded on the day of the visit is offered as the actual start, without counting as unsaved input.
    run = {...sample, episode: {...sample.episode, onsite_at: Date.UTC(2026, 11, 23, 1, 15) / 1000}};
    await open();
    await tap("訪問を終える");
    const begun = host.querySelector('[name="actual_start_time"]');
    assert.equal(begun.value, "10:15");
    assert.match(content(begun.closest("form")), /到着の記録から入れました/);
    assert.ok(!sandbox.hasEditors(begun.closest("form")));
    begun.value = "10:05";
    begun.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    await tap("戻る");
    await tap("訪問を終える");
    assert.equal(begun.value, "10:05", "a time someone entered is kept");
    assert.doesNotMatch(content(begun.closest("form")), /到着の記録から入れました/);
    begun.value = "";
    begun.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    await tap("戻る");
    await tap("訪問を終える");
    assert.equal(begun.value, "", "an intentionally cleared start is not repopulated from arrival");
    await tap("閉じる");
    // A different staff assignment or a second visit on the same day may not take this editor over.
    for (const change of [{staff_id: 2}, {visit_id: 42}, {patient_id: 8},
      {patient_version: row.patient_version + 1}, {patient_version: undefined}]) {
      run = {...sample, visit: {...sample.visit, ...change}};
      await open();
      assert.match(content(host), /訪問の進みを確認できませんでした/);
      assert.equal(button(host, "訪問を終える"), null);
      await tap("閉じる");
    }
    const ready = {...sample, missing: [], receipt: {...sample.receipt, state: "no"}};
    run = ready;
    failure = null;
    await checkRunReviewChanges(host, open, tap, submit, writes);
    // The terminal lost its receipt. Show the state held by the ledger and leave the submit control disabled.
    await open();
    await tap("訪問を終える");
    const lostForm = button(host, "実施として記録").closest("form");
    lostForm.querySelector('[name="staff_id"]').value = "1";
    failure = "outcome_unknown";
    run = {...run, visit: {...sample.visit, version: 4, status: "done"},
      episode: {...sample.episode, phase: "visit_finished", version: 5}};
    const attempts = writes.length;
    const verifyLocked = async () => {
      const steps = host.querySelector(".visit-run-body").querySelector(".tabs").children;
      const back = button(host, "戻る");
      assert.equal(steps[1].getAttribute("aria-disabled"), "true");
      assert.equal(back.disabled, true);
      await steps[1].onclick();
      await back.onclick();
      assert.equal(steps[2].getAttribute("aria-selected"), "true");
      assert.equal(host.querySelector(".visit-run-split").hidden, true);
    };
    const api = sandbox.api;
    release = null;
    sandbox.api = async (route, params) => {
      assert.equal(route, "hc/pharmacy/visit-run");
      await new Promise(resolve => {release = resolve;});
      return api(route, params);
    };
    const lost = submit(lostForm);
    await settle();
    assert.match(content(lostForm), /保存結果を確認しています/);
    assert.equal(button(lostForm, "画面を更新する").disabled, true);
    await verifyLocked();
    release();
    await lost;
    sandbox.api = api;
    assert.match(content(lostForm), /台帳ではこの訪問は実施済み/);
    await verifyLocked();
    const refresh = button(lostForm, "画面を更新する");
    assert.ok(refresh && !refresh.disabled);
    await submit(lostForm);
    assert.equal(writes.length, attempts + 1);
    const reads = reloads.length;
    await refresh.onclick();
    assert.equal(reloads.length, reads + 1);
    await tap("閉じる");
    // A read that cannot establish completion and a known version conflict both require a fresh visit.
    for (const [code, notice, changedPatient] of [["outcome_unknown", /保存結果を確認できません/],
      ["outcome_unknown", /保存結果を確認できません/, true], ["version_conflict", /確認中に内容が変わりました/]]) {
      run = ready;
      await open();
      await tap("訪問を終える");
      const stale = button(host, "実施として記録").closest("form");
      stale.querySelector('[name="staff_id"]').value = "1";
      failure = code;
      if (changedPatient) run = {...ready, visit: {...sample.visit, version: 4, status: "done", patient_version: row.patient_version + 1},
        episode: {...sample.episode, phase: "visit_finished", version: 5}};
      const count = writes.length;
      await submit(stale);
      await verifyLocked();
      assert.match(content(stale), notice);
      assert.ok(button(stale, "画面を更新する"));
      await submit(stale);
      assert.equal(writes.length, count + 1);
      await tap("閉じる");
    }
    run = {supported: false, visit: sample.visit};
    await open();
    assert.match(document.activeElement.textContent, /1 .*3.*行く前/);
    assert.ok(button(host, "訪問中へ"));
    await tap("閉じる");
    run = sample;
    const editor = await open();
    hc.actor = 2;
    editor.refreshActor();
    assert.match(content(editor), /開き直して/);
    assert.doesNotMatch(content(editor), /合成 花子|合成 一郎/);
    assert.equal(editor.querySelector(".visit-run-stage"), null);
    assert.equal(uses.length, count);
  } finally {
    Object.assign(proto, attributeWrites);
    finishRun(host, () => {
      Object.assign(hc, before);
      for (const [key, descriptor] of saved) {
        if (descriptor) Object.defineProperty(sandbox, key, descriptor);
        else delete sandbox[key];
      }
    });
  }
}
