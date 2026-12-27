"use strict";
const vm = require("node:vm"), assert = require("node:assert/strict");
const {document, sandbox, content, button, settle, realApi, reply, listeners} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {visitParts} = require("./visit_parts");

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
    sandbox.api = async () => ({items: [{patient_id: 7, state: "open", body: "合成の申し送り", from_visit_date: "2026-12-22"}]});
    let updated, sent;
    sandbox.visitWork = () => ({
      control: (row, reload, afterSave) => {updated = afterSave; return null;},
      review: async () => null,
    });
    const start = run("visitRunButton")(visit, () => {}, {name: "合成 花子", phone: "000-1111"});
    box.append(start);
    await start.onclick();
    parts.keep(box.querySelector(".visit-voice"));
    await settle();
    assert.match(content(box), /合成 花子/);
    assert.match(content(box), /合成の目的、合成の一言/);
    assert.match(content(box), /関係機関で連携先 1件を確認/);
    assert.match(content(box), /合成の申し送り/);
    assert.match(content(box), /電話\s*000-1111/);
    assert.equal(box.querySelector(".visit-carryovers").querySelector("input"), null);
    button(box, "現地へ").onclick();
    assert.match(document.activeElement.textContent, /現地/);
    button(box, "後工程へ").onclick();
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
    assert.match(document.activeElement.textContent, /現地/);
    await button(box, "閉じる").onclick();
    assert.equal(document.activeElement, start);
    assert.equal(run("visitRunButton")({...visit, status: "done"}), null);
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

async function checkRegisterDraftChoices() {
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
  } finally {
    finishRun(host, () => {Object.assign(hc, old); Object.assign(sandbox, saved); document.activeElement = active;}, parts);
  }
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
    assert.equal(opened, ref);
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

module.exports = [
  whenPharmacy(collected("hidden drafts pause and revalidate the same inference", checkDraftVisibility)),
  whenPharmacy(collected("visit records respect the launch level before editing", checkRunAccess)),
  whenPharmacy(collected("visit progress, missing fields and protected writes", checkPharmacyRun)),
  whenPharmacy(collected("conversation candidates keep references and require insertion", checkConversationDraft)),
  whenPharmacy(collected("visit residual counts, identity and explicit none", checkRunResiduals)),
  whenPharmacy(collected("visit handovers save separately from selected prescription changes", checkVisitTodo)),
  whenPharmacy(collected("saved memo fills empty fields and preserves existing input", checkMemoDraft)),
  collected("visit stages and qualification", checkVisitRun),
  whenPharmacy(collected("explicit visit choices and previous selection", checkVisitChoices)),
  whenPharmacy(collected("draft survives a failed double tap", checkChoiceDraft)),
  whenPharmacy(collected("register draft choices on demand", checkRegisterDraftChoices)),
];

async function checkRunAccess() {
  const hc = vm.runInContext("hc", sandbox);
  const old = {meta: hc.meta, readOnly: hc.readOnly}, api = sandbox.api, requests = [];
  const visit = {patient_id: 3, visit_id: 7, version: 4};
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
        prescription_diff: {state: "ok", items: ["合成の処方差分"]}}};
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
      ["hc/pharmacy/previsit-sheet", {patient: 3, part: "prescription_diff"}],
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

async function checkVisitTodo() {
  const old = {api: sandbox.api, hcPost: sandbox.hcPost}, writes = [];
  const visit = {visit_id: 7, patient_id: 3, visit_date: "2026-12-20", version: 4};
  const item = {patient_id: 3, from_visit_id: 2, from_visit_date: "2026-12-19", carryover_id: 5, carried: 2,
    state: "open", body: "合成の申し送り"};
  const form = document.createElement("form"), input = document.createElement("textarea");
  input.name = "guidance"; input.maxLength = 500;
  form.append(input);
  const host = document.createElement("div");
  document.body.append(host);
  try {
    let diff = {state: "ok", items: ["合成の変更A", "合成の変更B"]};
    sandbox.api = async route => route === "hc/visit-carryovers" ?
      {items: [item, {...item, state: "checked"}, {...item, from_visit_date: visit.visit_date}]} :
      {sheet: {patient_id: 3, prescription_diff: diff}};
    sandbox.hcPost = async (op, body, options) => {
      writes.push({op, body});
      assert.ok(options.verify({mark: {carryover_id: 5, visit_id: 7, action: "checked"}}));
    };
    const draw = () => sandbox.pharmacyRunDiff(visit, () => true, form);
    const carry = sandbox.visitRunCarryovers(visit, () => true), changes = draw();
    host.append(carry, changes, form);
    await settle();
    assert.equal(carry.querySelectorAll("input").length, 1);
    assert.ok([...host.querySelectorAll("input")].every(check => !check.checked));
    assert.equal(input.value, "");
    const mark = carry.querySelector("input");
    mark.checked = true;
    await Promise.all([mark.onchange(), mark.onchange()]);
    assert.equal(carry.querySelectorAll("input").length, 0);
    assert.equal(writes[0].op, "visit_carryover.mark");
    assert.equal(writes[0].body.expected_version, 3);
    assert.equal(writes[0].body.expected_visit_version, 4);
    const check = changes.querySelector("input");
    check.checked = true; check.onchange();
    assert.match(input.value, /合成の変更A/);
    assert.doesNotMatch(input.value, /合成の変更B/);
    assert.equal(writes.length, 1);
    check.checked = false; check.onchange();
    assert.equal(input.value, "");
    for (const [state, pattern] of [["no_change", /違いはありません/], ["unreadable_direction", /原本/]]) {
      diff = {state, items: []};
      const box = draw();
      host.append(box);
      await settle();
      assert.match(content(box), pattern);
    }
  } finally {
    finishRun(host, () => Object.assign(sandbox, old));
  }
}

async function checkRunResiduals() {
  const hc = vm.runInContext("hc", sandbox), actor = hc.actor;
  const old = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction};
  const visit = {patient_id: 3, visit_id: 5, visit_date: "2026-12-20"};
  const drug = {drug_name: "合成薬A", code_system: "synthetic", drug_code: "abc", quantity_unit: "錠"};
  const rx = {patient_id: 3, issued_on: "2026-12-19", lines: [drug, {...drug}, {drug_name: "合成薬B", total_unit: "包"}]};
  const rows = sandbox.residualDrugRows(visit, rx, [{...drug, item_key: 6, quantity: 0, unit: "錠"}]);
  assert.equal(rows.length, 2);
  assert.equal(rows[0].item_key, 6);
  assert.equal(rows[0].quantity, 0);
  assert.equal(rows[1].quantity, null);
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
    assert.equal(button(box, "前回と同じ"), null);
    const [first, second] = box.querySelectorAll("form");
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
    const retry = button(posts, "投稿だけ読み直す");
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
      assert.ok(button(posts, "投稿だけ読み直す"));
    }
    state.generation = snapshot.generation_id;
    response = () => ({...result, data: {...data, since: 1}});
    await posts.ontoggle();
    assert.doesNotMatch(content(posts), /合成の返信待ち/);
    response = () => result;
    await button(posts, "投稿だけ読み直す").onclick();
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
      assert.doesNotMatch(content(stopped), /合成の返信待ち|投稿だけ読み直す/);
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
        assert.doesNotMatch(content(discarded), /合成の別室|投稿だけ読み直す/);
        await button(host, "閉じる").onclick();
      }
      sandbox.api = stub;
      const newer = await start();
      sandbox.api = realApi;
      for (const id of [3, " ", "different"]) {
        sandbox.fetch = async () => reply({...result, snapshot: {generation_id: id}});
        await newer.ontoggle();
        assert.equal(state.generation, null);
        assert.ok(button(newer, "投稿だけ読み直す"));
      }
      state.generation = "visit-2";
      sandbox.fetch = async () => reply({error: "cursor_scope_or_generation_changed"}, false, 409);
      await newer.ontoggle();
      assert.ok(button(newer, "投稿だけ読み直す"));
      let reads = 0;
      sandbox.fetch = async () => {reads++; return reply(result);};
      await newer.ontoggle(); await newer.ontoggle();
      assert.equal(reads, 1);
      assert.match(content(newer), /「更新」/);
      assert.doesNotMatch(content(newer), /合成の返信待ち|投稿だけ読み直す/);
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

async function checkPharmacyRun() {
  const sample = require("../../../fixtures/visit_run_reply.json");
  const hc = vm.runInContext("hc", sandbox), before = {...hc};
  const keys = ["api", "hcPost", "reviewAction", "visitWork", "visitVoiceBorrow", "visitProposals", "visitReceipts",
    "documentOpener", "openRegisterSearchHit", "setScreen", "indexedDB", "caches"];
  const saved = new Map(keys.map(key => [key, Object.getOwnPropertyDescriptor(sandbox, key)]));
  const uses = require("../runtime").storageUses, count = uses.length;
  const host = document.createElement("div");
  document.body.append(host);
  const row = {...sample.visit, patient_id: 7, visit_date: "2026-12-23", staff_id: 1};
  let run = sample, writes = [], failure, release, receiptChanged;
  const open = async () => {
    const start = sandbox.visitRunButton(row, () => {}, {name: "合成 花子", project_id: 17});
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
      modules: {pharmacy: {visitRun: {open: sandbox.pharmacyVisitRun}}},
      meta: {modules: [{name: "pharmacy"}], visit_kinds: {[row.kind]: "合成訪問"}, write_level: "clinical_confirm"}});
    sandbox.visitWork = () => null;
    sandbox.visitVoiceBorrow = () => ({node: document.createElement("div"), giveBack() {}});
    sandbox.visitReceipts = (visit, current, changed) => {receiptChanged = changed; return document.createElement("div");};
    sandbox.visitProposals = () => document.createElement("div");
    sandbox.reviewAction = async () => true;
    sandbox.api = async (route, params) => {
      assert.equal(route, "hc/pharmacy/visit-run");
      assert.equal(params.patient, 7); assert.equal(params.visit, 41);
      return run;
    };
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
      assert.ok(!verify({run: {...run, visit: {...run.visit, created_at: row.created_at + 1}}, record}));
      return {run, record};
    };
    await open();
    assert.match(document.activeElement.textContent, /3 .*現地/);
    await tap("処方箋へ");
    await tap("後工程へ");
    const work = [...host.querySelectorAll(".visit-run-work")].map(node => [node.tagName, content(node)]);
    assert.ok(work.some(([tag, text]) => tag === "button" && /調剤・監査\s*まだ/.test(text)));
    const step = name => [...host.querySelectorAll(".visit-run-work")].find(node => content(node).trimStart().startsWith(name));
    const actions = [];
    sandbox.setScreen = (screen, options) => actions.push([screen, {...options}]);
    await step("調剤・監査").onclick();
    const [screen, {workTarget, ...selection}] = actions.pop();
    assert.deepEqual([screen, selection], ["pharmacy.dispensing", {patient: 7, visit: 41, order: 12}]);
    assert.equal(workTarget.date, row.visit_date);
    assert.equal(workTarget.created, sample.visit.created_at);
    assert.ok(workTarget.current());
    sandbox.setScreen = (screen, options) => actions.push([screen, options.patient, options.section]);
    sandbox.openRegisterSearchHit = (item, section, context) =>
      actions.push([item.source, item.patient_id, item.record_id, section, context?.documentsForVisit]);
    sandbox.documentOpener = () => null;
    await step("報告書").onclick();
    assert.deepEqual(actions.pop(), ["patients", 7, "reports"]);
    sandbox.documentOpener = kind => kind === "pharmacy.visit_report" ? () => {} : null;
    await step("薬歴").onclick();
    assert.deepEqual(actions.pop(), ["records", 7, 9, "records", null]);
    assert.match(content(host), /足りない記録/);
    assert.equal(button(host, "実施として記録").disabled, true);
    const form = button(host, "実施として記録").closest("form");
    form.querySelector('[name="staff_id"]').value = "1";
    await submit(form);
    assert.equal(writes.length, 0);
    await tap("処方箋を受け取ったか");
    assert.equal(document.activeElement, button(host, "受け取りなし"));
    await Promise.all([tap("受け取りなし"), tap("受け取りなし")]);
    assert.equal(writes.length, 1);
    assert.equal(writes[0].body.expected_episode_version, 4);
    assert.equal(writes[0].body.expected_visit_version, 3);
    await receiptChanged();
    await tap("後工程へ");
    assert.equal(button(host, "実施として記録").disabled, false);
    await submit(form);
    assert.equal(writes[1].op, "pharmacy/visit-run.finish");
    assert.equal(writes[1].body.expected_episode_version, 5);
    assert.ok(!Object.hasOwn(writes[1].body.values, "status"));
    assert.match(content(host), /実施済み/);
    await step("報告書").onclick();
    assert.deepEqual(actions.pop(), ["records", 7, 9, "records", 41]);
    await tap("閉じる");
    // A report can predate completion, or belong to a visit changed back to planned.
    // Read the set for that visit even if the office has since disabled new-form creation.
    hc.meta.documents = {"pharmacy.visit_report": [1]};
    run = {...sample, followup: sample.followup.map(item => item.kind === "report" ? {...item, ids: [12]} : item)};
    await open();
    await tap("処方箋へ");
    await tap("後工程へ");
    for (const enabled of [false, true]) {
      sandbox.documentOpener = () => enabled ? () => {} : null;
      await step("報告書").onclick();
      assert.deepEqual(actions.pop(), ["records", 7, 9, "records", 41]);
    }
    await tap("閉じる");
    // Never treat an untyped report number as a document or another visit's record.
    for (const ids of [[], [9, 10]]) {
      run = {...sample, followup: sample.followup.map(item => item.kind === "drug_history" ? {...item, ids} :
        item.kind === "report" ? {...item, ids: [9]} : item)};
      await open();
      await tap("処方箋へ");
      await tap("後工程へ");
      await step("報告書").onclick();
      assert.deepEqual(actions.pop(), ["patients", 7, "records"]);
      await tap("閉じる");
    }
    run = {...sample, episode: null, accompany: {...sample.accompany, state: "unknown"}};
    await open();
    await tap("出発を記録して次へ");
    assert.equal(writes[2].body.expected_episode_version, null);
    assert.equal(writes[2].body.to, "departed");
    await tap("13:30 合成 医院の往診に同行する");
    assert.equal(writes[3].body.accompany.external_id, 5);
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
    await tap("閉じる");
    run = {...sample, episode: {...sample.episode, phase: "departed"}};
    await open();
    assert.match(document.activeElement.textContent, /2 .*同行/);
    await tap("現地へ");
    failure = "hold";
    const pending = tap("到着を記録");
    await tap("閉じる");
    release(); await pending;
    assert.equal(host.querySelector(".visit-run"), null);
    run = {...sample, episode: null, missing: ["accompany", "receipt"], accompany: {state: "unknown"}};
    const priorWrites = writes.length;
    await checkPreparationPosts(host, open);
    await tap("記録せずに次へ");
    await tap("現地へ");
    assert.ok(button(host, "到着を記録"));
    assert.equal(writes.length, priorWrites);
    await tap("閉じる");
    run = {supported: false, visit: sample.visit};
    await open();
    assert.match(document.activeElement.textContent, /1 .*3.*準備/);
    assert.ok(button(host, "現地へ"));
    await tap("閉じる");
    run = sample;
    const editor = await open();
    hc.actor = 2;
    editor.refreshActor();
    assert.match(content(editor), /開き直して/);
    assert.equal(uses.length, count);
  } finally {
    finishRun(host, () => {
      Object.assign(hc, before);
      for (const [key, descriptor] of saved) {
        if (descriptor) Object.defineProperty(sandbox, key, descriptor);
        else delete sandbox[key];
      }
    });
  }
}
