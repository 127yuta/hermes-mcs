"use strict";
// S09: same facility, same days and same line numbers. No real names, codes or dates of care.
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
// Load the existing test runtime with the full page order, independently of the shared suite runner.
const args = process.argv.slice(2);
const root = join(__dirname, "../../mcs/views/local_chat");
const markup = readFileSync(join(root, "index.html"), "utf8");
const scripts = [...markup.matchAll(/<script src="([^"]+)" defer><\/script>/g)].map(m => join(root, m[1]));
process.argv.splice(2, Infinity, ...scripts);
let rxElectronicLine, rxPreviousRecord;
try {
  ({rxElectronicLine, rxPreviousRecord} = require("./local_chat_dom/rx_support"));
} finally {
  process.argv.splice(2, Infinity, ...args);
}
const visit = 41;

function paper(size) {
  const mixed = "ABCDEGHIJKLMNOPQRSTU"; // #1793: F exists only on the earlier paper.
  const lines = Array.from({length: size}, (_, i) => {
    const key = size === 20 ? mixed[i] : String(i + 1);
    const timings = key === "A" ? ["morning", "evening"] : ["BE".includes(key) ? "evening" : "morning"];
    const days = key === "C" ? 3 : 28;
    return rxElectronicLine("合成薬" + key, {rp_no: size === 60 ? 1 + Math.floor(i / 2) : i + 1,
      drug_code: String(690000001 + i), started_on: "2027-01-10", ended_on: days === 3 ? "2027-01-12" : "2027-02-06",
      days, timings, per_day: timings.length, amount: String(timings.length), daily_quantity: timings.length,
      quantity_unit: "錠", dose: "1錠", usage_read: "manual", single: "1",
      ...(key === "A" && {entry: {code: "1012040400000000", name: "１日２回朝夕食後　服用", per_day: 2}}),
      ...(timings[0] === "evening" && {entry: {code: "1011000004000000", name: "１日１回夕食後　服用", per_day: 1}})});
  });
  const instructions = size === 60 ? Array.from({length: 240}, (_, i) => ({
    kind: "packing", status: "confirmed", targets: [{scope: "line", number: i % size + 1}], timings: ["morning"],
    value: {method: "separate", group_label: "合成包" + (i + 1)}})) : [];
  return rxPreviousRecord({instructions, prescription_id: 9, issued_on: "2027-01-04", received_at: "2027-01-04T09:30",
    period_confirmed_at: null, period_confirmed_by: null, lines, rp_numbers: lines.map(l => l.rp_no), prep_groups: [], mixes: []});
}

function stock(rx, index, {used = 14, id = 31, cancelled = false, conflict = false} = {}) {
  const {patient_id, prescription_id, version} = rx;
  const lines = rx.lines.map((l, i) => ({...l, ordinal: i + 1, position: i + 1,
    line_key: `rx:${prescription_id}:pos:${i + 1}`, unit: l.dosage.unit}));
  const target = lines[index], item_key = "synthetic-41";
  const use = {use_id: id, prescription_id, current_version: version, item_key, current_item_version: 2,
    line_no: target.ordinal, line_key: target.line_key, drug_key: target.drug_code, drug_system: target.code_system,
    state: cancelled ? "cancelled" : "active", cancelled_at: cancelled ? 1799550000 : null, used_quantity: used, unit: "錠"};
  const active = !cancelled && !conflict;
  const basis = {patient_id, prescription_id, original_prescription: {prescription_id, version, voided: false, lines},
    effective_after_inquiry: {lines}, dispensing_plan: lines, explicit_deliveries: [], dispensing_records: []};
  return {patient_id, prescription_id, version, counts: active ? [{item_key, visit_id: visit, visit_date: "2027-01-09",
    candidate_lines: [target.ordinal], version: 2, unit: "錠", drug_code: target.drug_code, code_system: target.code_system,
    remaining: 0, quantity: used, reasons: ["in_use"]}] : [], reconciliation: {basis, uses: conflict ? [] : [use],
    lines: lines.map(l => ({line_key: l.line_key, position: l.position, effective_days: l.days,
      use_id: active && l === target ? id : null, active_days: active && l === target ? used / l.per_day : null,
      reasons: conflict && l === target ? ["delivery_conflict"] : []}))}};
}

function unavailableStock(rx, index, reason) {
  const data = stock(rx, index, {cancelled: true});
  const line = rx.lines[index];
  data.reconciliation.uses = [];
  data.counts = [{item_key: 41, version: 2, visit_id: visit, visit_date: "2027-01-09",
    candidate_lines: [index + 1], drug_name: line.drug_name, drug_code: line.drug_code, code_system: line.code_system,
    quantity: 14, unit: "錠", reuse: true, available_after_reservations: 0,
    ...(reason === "taken" ? {remaining: 0, taken_at: "2027-01-09T10:00", taken_quantity: 14, reasons: ["taken_back"]} :
      {remaining: 14, reserved_quantity: 14, reasons: []})}];
  return data;
}

function report(document_id, visit_id, organization) {
  return {document_id, visit_id, patient_id: 1, kind: "pharmacy.visit_report", status: "confirmed", current: true,
    version: 5, confirmed_version: 2, digest: "synthetic-" + document_id, form: [], values: {visit_date: "2027-01-09", leftover: "残薬なし"},
    header: {patient: {name: "合成 花子"}, recipient: {organization}}};
}

module.exports = {paper, stock, unavailableStock, report, visit};
