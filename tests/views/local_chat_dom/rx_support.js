"use strict";
// Synthetic prescriptions and the prescription workspace harness.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {StubEvent, document, sandbox, content, settle, button} = require("./runtime");

// Every reply is synthetic. The harness answers every read and write it is asked for, so no await is left pending.
const rxShiftDay = (day, days) => {const date = new Date(day + "T00:00:00Z"); date.setUTCDate(date.getUTCDate() + days); return date.toISOString().slice(0, 10);};
// The forms a check opened leave the page with it. The fake DOM keeps a detached node connected, so the returned
// function marks the editors opened since as the browser would, and the page's own sweep drops their unsaved marks
// (the leave guard is shared by the page).
function leavingEditors() {
  const run = code => vm.runInContext(code, sandbox);
  const before = new Set(run("[...changedEditors.keys()]"));
  return () => {
    for (const control of run("[...changedEditors.keys()]")) if (!before.has(control)) control.isConnected = false;
    run("editingControls")(document.body);
  };
}
// Synthetic prescriptions use official usage codes with fully invented products.
const RX_TEST_AM = {code: "1011000400000000", name: "１日１回朝食後　服用", forms: ["1", "4", "6", "9"], per_day: 1, site: 0};
const RX_TEST_12H = {code: "1022000000000000", name: "１日２回　１２時間毎　服用", forms: ["1", "4", "6", "9"], per_day: 2, site: 0, timings: []};
const RX_TEST_MEALS = {code: "1013044400000000", name: "１日３回朝昼夕食後　服用", forms: ["1", "4", "6", "9"], per_day: 3, site: 0};
const RX_TEST_PRN = {code: "1050110000000000", name: "疼痛時　服用", forms: ["2", "4", "6", "9"], per_day: null, as_needed: true, site: 0};
const RX_TEST_SKIN = {code: "2B72000000000000", name: "１日２回　塗布", forms: ["3", "6", "9"], per_day: 2, site: 3};
function rxOfficial(items = [RX_TEST_AM], shortcuts = []) {
  return {items: shortcuts, more: 0, master: {edition: "20251101", listed: false, items}};
}
function rxElectronicLine(drug_name = "合成錠", fields = {}) {
  const {form = "1", entry = form === "1" ? RX_TEST_AM : form === "2" ? RX_TEST_PRN : form === "3" ? RX_TEST_SKIN :
    {name: "合成指示", code: "0X0XXXXXXXXX0000"}, amount = "1", unit = "錠", potency = "1", portions = [], single = "",
    supplements = form === "3" ? [{kind: "6", text: "合成部位"}] : [], ...extra} = fields;
  return {rp_no: 1, drug_name, drug_code: form === "6" ? "790000001" : "690000001",
    code_system: form === "6" ? "mhlw_material" : "mhlw_medicine", line_kind: ({"1": "regular", "2": "prn", "3": "topical", "5": "injection"})[form] || "other",
    kind_source: "manual", usage: entry.name, per_day: entry.per_day ?? null, timings: [], interval_days: null,
    direction: {code: entry.code, form, form_name: "", edition: "20251101", supplements},
    dosage: {amount, unit, potency, standard_unit: "", conversion: "", portions, single},
    days: form === "1" ? 7 : null, times: form === "2" ? 5 : null, started_on: null, ended_on: null,
    route: "", administration: "", one_pack: null, mixing: null, mix_no: null, pack_exclusion: "", pack_exclusion_note: "",
    comment: "", ...extra};
}
// Enter the required fields through the controls, including a deliberate click on the master result.
async function rxFillLine(h, form, line = rxElectronicLine(), row = form.grid.rows()[0]) {
  const rp = form.grid.rpOf(row);
  for (const key of ["drug_name", "code_system", "drug_code"]) h.type(form, line[key], row.inputs[key]);
  for (const key of ["amount", "unit", "potency"]) {
    if (key === "unit" && row.masterUnitFilled) assert.equal(row.inputs.unit.value, line.dosage.unit);
    else h.type(form, line.dosage[key], row.inputs[key]);
  }
  h.type(form, line.direction.form, rp.inputs.form);
  const control = rp.inputs.usage;
  h.type(form, line.usage, control);
  h.flush();
  await settle();
  const hit = rp.querySelectorAll(".rx-usage-choice").find(item => content(item).includes(line.direction.code));
  assert.ok(hit, "the official usage is a selectable candidate");
  hit.onclick();
  for (const key of ["days", "times"]) if (line[key] != null) h.type(form, String(line[key]), rp.inputs[key]);
  return row;
}
// Ordinary batch exercises wait for the same two reads as the UI. Cases that
// test the schedule itself supply their own conflicts, revisions and dose sets.
function rxBatchProjection(values, {operation, changes}) {
  const lines = values.lines.map(({started_on}, i) => {
    const position = i + 1;
    if (!operation.targets.positions.includes(position)) return {position, decision: "outside_scope"};
    const period = started_on ? {status: "resolved", starts_on: started_on} : {status: "unresolved", starts_on: null};
    const start = changes.find(change => change.position === position)?.started_on;
    const after = start ? {status: "resolved", starts_on: start} : period;
    const input = {before: {unresolved_reasons: started_on ? [] : ["start_missing"]},
      after: {unresolved_reasons: after.starts_on ? [] : ["start_missing"]}};
    return {position, before: period, after, decision: started_on ? "eligible" : "hold",
      reasons: started_on ? [] : ["comparison_unresolved"], input,
      diff: {comparison_status: started_on ? "same" : "unresolved", added_doses: [], removed_doses: []}};
  });
  return {operation, lines, revision: "a".repeat(64),
    validation: {applicable: !lines.some(line => line.decision === "hold"), stale: false, partial_allowed: false}};
}
function rxChecked({values, schedule_preview, read, use_dispensed_on, period_origins, period_context, registration_choice}, fields = {}) {
  if (schedule_preview && !Object.hasOwn(fields, "schedule_preview")) fields = {
    medication_changes: values.medication_changes, medication_withdrawals: values.medication_withdrawals,
    ...fields, schedule_preview: rxBatchProjection(values, schedule_preview),
  };
  if (period_origins && fields.digest !== null) {
    const periods = values.lines.map(({rp_no, started_on, ended_on}, i) =>
      ({rp_no, started_on, ended_on, origin: period_origins[i].origin, previous_end: null, basis: {revision: 1}}));
    const can_confirm = periods.every(p => p.started_on);
    const count = origins => new Set(periods.filter(p => p.started_on && origins.includes(p.origin)).map(p => p.rp_no)).size;
    const period_review = {periods, digest: "9".repeat(64), can_register: true, can_confirm,
      initial_checked: can_confirm && !period_context.auto_used && periods.every(p => p.origin === "manual"),
      previous_rps: count(["auto", "batch_reference"]), individual_rps: count(["manual", "manual_retype_auto"])};
    fields = {period_review, ...(registration_choice ? {digest: "8".repeat(64)} : {}), ...fields};
  }
  const header = {patient_id: values.patient_id || 1};
  if (read) header.issued_on_basis = use_dispensed_on ? "same_as_dispensed" : "manual";
  for (const key of ["issued_on", "received_at", "prescription_kind", "institution", "department", "prescriber", "note"]) {
    header[key] = values[key]?.trim() || (key === "received_at" ? null : "");
  }
  return {ok: true, data: {header, digest: "b".repeat(64), lines: values.lines.map(line => ({...line, timings: [...line.timings].sort()})),
    prep_groups: values.prep_groups, mixes: values.mixes,
    ...(values.instructions?.length ? {instructions: values.instructions} : {}),
    rp_numbers: values.lines.map(line => line.rp_no), unverified_products: [], expected_next: null,
    comparison_state: "none", unchosen: [], previous: null, differences: [], ...fields}};
}
function rxWorkspaceHarness({pharmacist = false, readBasis} = {}) {
  // A staff refresh visits every mounted workspace, including unedited forms
  // absent from changedEditors. Track the creator even when harnesses nest.
  const forms = [];
  const run = code => {
    const value = vm.runInContext(code, sandbox);
    if (code !== "rxForm") return value;
    return (...args) => {
      const form = value(...args);
      forms.push(form);
      return form;
    };
  };
  const model = run("hc");
  const keys = ["enabled", "actor", "csrf", "staff", "meta", "scope", "scopeResolved", "patient", "patientIdentity",
    "patients", "people", "mode", "resident", "readOnly", "notice", "navLoaded"];
  const before = {sandbox: {api: sandbox.api, csrfPost: sandbox.csrfPost, fetch: sandbox.fetch, reviewAction: sandbox.reviewAction,
    setTimeout: sandbox.setTimeout, clearTimeout: sandbox.clearTimeout, Event: sandbox.Event, AbortController: sandbox.AbortController,
    TextDecoder: sandbox.TextDecoder, TextEncoder: sandbox.TextEncoder}, model: Object.fromEntries(keys.map(key => [key, model[key]]))};
  // A signed-in launch: confirming a dosing period is only offered there (#452).
  // Start with the same unmounted navigation as an isolated suite. A navigation fixture tests
  // its own two badge queries separately, including the refresh triggered by a write.
  Object.assign(model, {enabled: true, actor: 1, csrf: "synthetic", scope: "all", scopeResolved: null, patient: 1,
    resident: true, readOnly: false, navLoaded: false,
    patientIdentity: {patient_id: 1, name: "合成 花子"}, patients: [], people: [], notice: null,
    staff: [{staff_id: 1, name: "合成 一郎", active: true, qualifications: [pharmacist ? "pharmacy.pharmacist" : "core.clerk"]}],
    meta: {write_level: "clinical_confirm", qualifications: {}, roles: {}, visit_kinds: {}, modules: [{name: "pharmacy"}],
      delivered_methods: {"pharmacy.emergency_contact_doc": {hand: "手渡し", bag: "薬袋に記載", mail: "郵送", other: "その他"}}}});
  sandbox.Event = StubEvent;
  sandbox.AbortController = AbortController;
  sandbox.TextDecoder = TextDecoder;
  sandbox.TextEncoder = TextEncoder;
  const timers = new Map();
  let serial = 0;
  sandbox.setTimeout = callback => {timers.set(++serial, callback); return serial;};
  sandbox.clearTimeout = id => {timers.delete(id);};
  // Runs the waiting timers once (a debounce that has come due); timers they start wait for the next flush.
  const flush = () => {const due = [...timers.values()]; timers.clear(); for (const callback of due) callback();};
  const reads = [], posts = [], reviews = [], answers = {}, writes = {};
  const patient = {patient_id: 1, name: "合成 花子", version: 2, allergies: {items: [], none: {}}, allergies_digest: "a".repeat(64)};
  sandbox.api = async (kind, params = {}) => {
    reads.push([kind, {...params}]);
    if (Object.hasOwn(answers, kind)) return typeof answers[kind] === "function" ? answers[kind](params) : answers[kind];
    if (kind === "hc/pharmacy/sources") return {items: [], patient_items: [], institutions: []};
    if (kind === "hc/pharmacy/prescriptions") return {items: [], more: false, previous: []};
    if (kind === "hc/patient") return {patient};
    if (kind === "hc/pharmacy/period-end") return {ended_on: rxShiftDay(params.started_on, Number(params.days) - 1)};
    if (kind === "hc/pharmacy/usage-candidates") return rxOfficial();
    if (kind === "hc/pharmacy/drug-search") return {status: "active", items: [], more: 0};
    if (kind === "hc/files") return {items: []};
    throw new Error(`unexpected read ${kind}`);
  };
  sandbox.csrfPost = async (path, body) => {
    const sent = JSON.parse(JSON.stringify(body));
    posts.push([path, sent]);
    const op = path.replace(/^api\/hc\//, "");
    if (Object.hasOwn(writes, op)) return writes[op](sent);
    if (op === "pharmacy/prescription.preview") {
      if (sent.review_carryover) return {ok: true, data: {carryover_review: null}};
      const preview = rxChecked(sent);
      if (sent.read && readBasis) preview.data.header.issued_on_basis = readBasis;
      return preview;
    }
    if (op === "pharmacy/prescription.create" || op === "pharmacy/prescription.update") {
      const values = sent.values || {};
      return {ok: true, data: {record: {...values, prescription_id: sent.id ?? 50, patient_id: 1, version: (sent.expected_version ?? 0) + 1,
        lines: values.lines || [], prep_groups: values.prep_groups || [], mixes: values.mixes || [], rp_numbers: (values.lines || []).map(line => line.rp_no),
        period_confirmed_by: sent.confirm_periods ? 1 : null,
        period_confirmed_at: sent.confirm_periods ? 1797000000 : null, entry_method: values.copied_from ? "copy" : "manual"}}};
    }
    throw new Error(`unexpected write ${op}`);
  };
  let answer = options => options.collect ? options.collect() : true;
  sandbox.reviewAction = async options => {reviews.push(options); return answer(options);};
  // A key press reaches the focused control first and then the workspace, as a bubbling keydown would.
  const press = (root, key, mods = {}) => {
    const event = {key, target: document.activeElement, shiftKey: false, altKey: false, ctrlKey: false, metaKey: false, isComposing: false,
      keyCode: 0, defaultPrevented: false, stopped: false, ...mods,
      preventDefault() {this.defaultPrevented = true;}, stopPropagation() {this.stopped = true;}};
    event.target?.listeners?.keydown?.(event);
    if (!event.stopped) root.listeners?.keydown?.(event);
    return event;
  };
  const type = (root, value, input = document.activeElement) => {
    input.value = value;
    const event = {target: input, isComposing: false};
    input.listeners?.input?.(event);
    root.listeners?.input?.(event);
    return input;
  };
  const applyBatch = async (control, double = false) => {
    await settle();
    flush();
    await settle();
    control.click();
    if (double) control.click();
    await settle();
  };
  const leave = leavingEditors();
  const restore = () => {
    for (const form of forms) if (document.body.contains(form)) form.remove();
    forms.length = 0;
    leave();
    Object.assign(sandbox, before.sandbox);
    Object.assign(model, before.model);
  };
  return {run, model, patient, reads, posts, reviews, answers, writes, flush, applyBatch, press, type, restore,
    review: next => {answer = next;}, created: () => posts.filter(([path]) => path.endsWith("prescription.create")),
    updated: () => posts.filter(([path]) => path.endsWith("prescription.update"))};
}
const rxRps = form => form.querySelectorAll(".rx-rp");

function rxSplitFill() {
  const original = {kind: "split", basis: "rx_original", split: {current: 1, total: 2}, portions: [
    {rp_no: 1, current: 14, total: 28, unit: "日分", positions: [1]},
    {rp_no: 2, current: 10, total: 20, unit: "日分", positions: [2]}]};
  return {...original, basis: "corrected", original, portions: [{...original.portions[0], current: 8}, original.portions[1]],
    registered: [{position: 1, days: 7, times: null}, {position: 2, days: 10, times: null}]};
}

function rxPreviousRecord(extra = {}) {
  const first = {days: 28, timings: ["morning"], started_on: "2026-11-20", ended_on: "2026-12-17", one_pack: true,
    single: "1", daily_quantity: 1, quantity_unit: "錠", dose: "1錠", total_quantity: null, total_unit: "", usage_read: "manual"};
  const second = {rp_no: 2, form: "3", amount: "50", unit: "g", started_on: "2026-11-20", mix_no: 1, mixing: true,
    daily_quantity: null, quantity_unit: "", dose: "", total_quantity: 50, total_unit: "g", usage_read: "manual"};
  return {prescription_id: 7, patient_id: 1, version: 3, issued_on: "2026-11-19", received_at: "2026-11-19T10:00", prescription_kind: "regular",
    institution: "合成クリニック", department: "内科", prescriber: "合成 四郎", note: "合成のメモ", entry_method: "manual",
    period_confirmed_at: 1796000000, period_confirmed_by: 4, voided_at: null,
    lines: [rxElectronicLine("見本錠A 5mg", {...first, comment: "血圧が低いときは連絡"}),
      rxElectronicLine("見本錠B 10mg", {...first, drug_code: "690000002"}),
      rxElectronicLine("見本軟膏L 0.1%", {...second, drug_code: "690000003"}),
      rxElectronicLine("見本クリームM", {...second, drug_code: "690000004"})],
    rp_numbers: [1, 1, 2, 2],
    prep_groups: [{group_no: 1, kind: "one_pack", label: "包A", timings: ["morning"], note: "", positions: [1, 2]}],
    mixes: [{mix_no: 1, rp_no: 2, ratio_text: "1:1", note: ""}], ...extra};
}

// #1887: the optional result belongs to the ordinary preview, never to a write.
function rxOutlookReply(body, overrides = {}) {
  const refs = body.values.lines.map((line, i) => ({position: i + 1, drug_name: line.drug_name,
    timing: line.timings[0], source_ref: null}));
  return {status: "ready", reason: null, owner: "edit", expanded: true, zero_dispense_status: "not_requested",
    current: refs.map(ref => ({...ref, text: "今回の夕は別包。次回は同じ構成なら一包化が候補"})),
    details: refs.map(ref => ({...ref, label: "次回に照合する", classification: "candidate_if_same_composition",
      reference: "dispensing_changed", reasons: ["onetime_restore_if_same_composition"], period_status: "unconfirmed",
      period_confirmed: false, recheck_required: true, confirmation_only: false})), ...overrides};
}
async function rxOutlookEditor(h) {
  const record = rxPreviousRecord({prescription_id: null, period_confirmed_at: null, instructions: [], mixes: [],
    rp_numbers: [1, 1], lines: rxPreviousRecord().lines.slice(0, 2)});
  for (const line of record.lines) {
    line.timings = ["evening"];
    line.usage = "１日１回夕食後　服用";
    line.direction.code = "1011000004000000";
  }
  record.prep_groups[0].timings = ["evening"];
  const form = h.run("rxForm")(1, record, () => {});
  await settle();
  const grid = form.grid;
  grid.prepTarget("prep_groups", 1).click();
  grid.prepPanel.querySelector('[name="prep_kind"]').value = "separate";
  button(grid.prepPanel, "入力に反映").click();
  const node = form.querySelector(".rx-next-regular");
  const toggle = () => grid.legend.querySelector("[aria-pressed]").click();
  const open = () => {node.open = true; return node.ontoggle();};
  return {form, grid, node, toggle, open};
}

// reviewAction renders the field values alongside the table. Preserve the raw
// values for checks that verify the evidence or the outgoing prescription.
function rxReviewLinks({fields, controls}) {
  const values = fields.flatMap(([, , render]) => typeof render === "function" ? [render()] : []);
  return [...values.filter(node => node.matches?.(".rx-review-jump")), ...controls.flatMap(node => node.querySelectorAll(".rx-review-jump"))];
}

// Bind the mixture or instruction to the completed period. Re-entering the same
// days temporarily changes its review state, without editing the instruction.
async function rxBindSecondPeriod(h, form, kind) {
  const {grid} = form, second = grid.rps()[1];
  h.type(form, "2026-12-23", second.inputs.started_on);
  await second.periodRead;
  assert.equal(second.inputs.ended_on.value, "2026-12-29");
  if (kind === "mix") {
    grid.openPrep("mix", grid.rows()[2]);
    grid.prepPanel.querySelectorAll('[name="prep_member"]')[3].checked = true;
    grid.prepPanel.querySelector('[name="prep_ratio"]').value = "1:2";
    button(grid.prepPanel, "入力に反映").click();
    assert.equal(grid.displayRx().mixes[0].change, undefined);
  } else {
    grid.loadInstructions([{kind: "schedule", status: "confirmed", targets: [{scope: "rp", number: 2}],
      origin: {kind: "manual"}, value: {pattern: "weekdays", weekdays: ["mon"]}}]);
    assert.equal(grid.displayRx().instructions[0].stale, "");
  }
  return () => {
    h.type(form, "", second.inputs.days);
    h.type(form, "7", second.inputs.days);
    const view = grid.displayRx();
    assert.equal(second.inputs.ended_on.value, "");
    if (kind === "mix") assert.match(view.mixes[0].change, /期間/);
    else assert.equal(view.instructions[0].stale, "course");
  };
}

module.exports = {rxOutlookEditor, rxOutlookReply, rxReviewLinks, leavingEditors, RX_TEST_AM, RX_TEST_12H, RX_TEST_MEALS, RX_TEST_PRN, RX_TEST_SKIN, rxOfficial, rxElectronicLine, rxBindSecondPeriod,
  rxFillLine, rxChecked, rxWorkspaceHarness, rxRps, rxPreviousRecord, rxSplitFill};
