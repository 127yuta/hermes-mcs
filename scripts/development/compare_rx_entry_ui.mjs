#!/usr/bin/env node
// U12 (#1659): Show recorded Chrome actions alongside synthetic DOM runs.
// AB/BA controls presentation order. Only the DOM runs here.
import fs from "node:fs";
import path from "node:path";
import {fileURLToPath} from "node:url";
import {createRequire} from "node:module";
import {performance} from "node:perf_hooks";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(__dirname, "../..");
const ASSETS = path.join(ROOT, "mcs/views/local_chat");
const CASES_PATH = path.join(ROOT, "evaluation/rx_entry_cases.json");
const require = createRequire(import.meta.url);

const args = process.argv.slice(2);
const jsonlMode = args.includes("--jsonl");

const markup = fs.readFileSync(path.join(ASSETS, "index.html"), "utf8");
const scripts = [...markup.matchAll(/<script src="([^"]+)" defer><\/script>/g)].map(m => path.join(ASSETS, m[1]));
process.argv.splice(2, Infinity, ...scripts);

const {document, Element, sandbox, button, settle} = require(path.join(ROOT, "tests/views/local_chat_dom/runtime.js"));
const {rxWorkspaceHarness, rxPreviousRecord, rxElectronicLine, rxFillLine, rxChecked, RX_TEST_AM} =
  require(path.join(ROOT, "tests/views/local_chat_dom/rx_support.js"));

const spec = JSON.parse(fs.readFileSync(CASES_PATH, "utf8"));
const CASE_ORDER = ["A", "B", "C", "D", "E7", "E14", "F", "G", "H", "I", "J"];
const BASELINE_COUNTS = [
  "keys", "clicks", "taps", "selects", "scroll_px", "tabs", "enters", "drug_searches", "usage_searches",
  "reviews", "create_requests", "update_requests", "link_requests",
];
const ALL_FIELDS = [
  "source", "timing", "case", "role", "device", "browser", "input", "phase", "order", "version", "medium", "goal",
  "width", "height", "outcome", "reason", "incidents", "fallback", "matched_after", "fatigue",
  "complete_ms", "corrected_ms", "elapsed_ms", "wait_ms",
  "retakes", "extra_pages", "corrected_fields", "characters", "scrolls", "reentries",
  "hesitations", "safety_checks", ...BASELINE_COUNTS,
];

function makeObservation(caseId, device, order, observation) {
  const {medium, goal, role, input} = spec.cases[caseId];
  const [width, height] = spec.conditions.devices[device];
  return {
    ...Object.fromEntries(ALL_FIELDS.map(k => [k, null])),
    case: caseId, device, order, role, medium, goal, width, height,
    input: device === "phone" ? "touch" : input,
    phase: "first", incidents: [], fallback: false,
    ...observation,
  };
}

function buildBaselineObservation(caseId, entry, order) {
  const {device, result} = entry;
  const fallback = result === "fallback_stub";
  const denied = result === "no_fallback";
  const unsupported = result === "no_flow_control" || result === "no_link_control";
  if (!fallback && !denied && !unsupported && !["matched_stub", "same_request_stub", "corrected_stub"].includes(result)) {
    throw new Error("Unknown baseline result");
  }
  const matched = spec.cases[caseId].medium === "handbook" && result.endsWith("_stub") && !fallback;
  // The saved sheet contains counts only. Missing observations stay null, including on failure.
  return makeObservation(caseId, device, order, {
    source: "browser", browser: "chrome", version: "before", timing: "unmeasured",
    outcome: denied || unsupported ? "failed" : "correct",
    reason: fallback || denied ? "camera_denied" : unsupported ? "unsupported" : null,
    fallback,
    matched_after: matched ? 0 : null,
    retakes: matched ? 0 : null,
    ...Object.fromEntries(BASELINE_COUNTS.map(k => [k, entry[k] ?? null])),
  });
}

function makeSyntheticLines(count, perRp = 2, days = 7) {
  return Array.from({length: count}, (_, i) => rxElectronicLine(`見本錠${String(i + 1).padStart(2, "0")} 5mg`, {
    rp_no: Math.floor(i / perRp) + 1,
    drug_code: String(690000001 + i),
    amount: "1",
    unit: "錠",
    potency: "1",
    days,
    selection_digest: "a".repeat(64),
  }));
}

// A pharmacist registers the handbook together with the prescription. The second
// preview must cover every line before the existing review allows confirmation.
function installBookReview(h, draft) {
  const source = {
    read_source_id: null, version: null, state: "preview", read_source_kind: "techo", dispensed_on: draft.dispensed_on,
    lines: draft.record.lines.map((line, i) => ({
      position: i + 1, drug_name: line.drug_name, amount: line.dosage.amount, unit: line.dosage.unit,
      quantity: line.days, quantity_unit: "日分",
    })),
  };
  const pairs = source.lines.map(({position}) => ({source_position: position, prescription_position: position}));
  h.writes["pharmacy/prescription.preview"] = body => {
    const chosen = body.dispensing_link.pairs;
    return rxChecked(body, {
      digest: chosen ? "c".repeat(64) : null,
      instructions: body.values.instructions,
      dispensing_link: {source, proposals: chosen ? [] : pairs, pairs: chosen || [], unmatched: [], comparisons: []},
      three_layer: {layers: {dispensed: {present: true, lines: source.lines}}},
    });
  };
  h.review(async opts => {
    const root = document.createElement("div"), accept = document.createElement("button");
    root.append(...opts.decision.evidence, opts.decision.field, accept);
    document.body.append(root);
    try {
      opts.decision.bind(accept);
      await settle();
      return accept.disabled ? null : opts.collect();
    } finally {root.remove();}
  });
}

function installReadCreateStub(h, draft) {
  if (h.run("rxCanConfirmDispensing")()) installBookReview(h, draft);
  h.writes["pharmacy/prescription.create"] = sent => {
    const values = sent.values || {};
    return {
      ok: true,
      data: {
        dispensing_source: sent.dispensing_link && {read_source_id: 81, patient_id: 1, version: 2,
          state: "linked", prescription_id: 50, prescription_version: 1},
        record: {
          ...values,
          prescription_id: 50,
          patient_id: 1,
          version: 1,
          lines: values.lines || [],
          prep_groups: values.prep_groups || [],
          mixes: values.mixes || [],
          rp_numbers: (values.lines || []).map(l => l.rp_no),
          entry_method: "read",
          dispensed_on: draft.dispensed_on,
          read_source_kind: draft.source_kind,
          read_source_version: draft.source_version,
          issued_on_basis: sent.use_dispensed_on ? "same_as_dispensed" : "manual",
        },
      },
    };
  };
}

async function linkExisting(h, expected) {
  const match = {kind: "prescription", id: 7, version: 3, issued_on: expected.issued_on};
  const [drug_code, amount, unit, days] = expected.prescribed;
  const [code, quantity, sourceUnit, duration] = expected.dispensed;
  const pair = {prescription_position: 1, source_position: 1};
  const digest = "e".repeat(64), readId = "read-u12-I";
  h.writes["pharmacy/prescription.reconcile-preview"] = body => ({ok: true, data: {
    action: "link", patient_id: 1, patient_version: 2, digest: body.pairs ? digest : null,
    prescription: {prescription_id: match.id, version: match.version, issued_on: match.issued_on,
      lines: [{position: 1, drug_name: "見本処方錠", drug_code, dosage: {amount, unit}, days}]},
    source: {read_source_id: null, version: null, state: "preview", dispensed_on: expected.dispensed_on,
      lines: [{position: 1, drug_name: "見本調剤錠", drug_code: code, amount: quantity, unit: sourceUnit,
        quantity: duration, quantity_unit: "日分"}]},
    pairs: body.pairs || [], proposals: body.pairs ? [] : [pair], unmatched: [],
    comparisons: [{...pair, fields: {days: {status: "different", prescription: days, source: duration}}}],
    comparison_count: 1, more_comparisons: false,
  }});
  h.writes["pharmacy/prescription.reconcile"] = () => ({ok: true, data: {
    record: {patient_id: 1, read_source_id: 42, version: 2, state: "linked",
      prescription_id: match.id, prescription_version: match.version},
  }});
  let linked = false;
  const box = h.run("rxReconcileActions")({patientId: 1, patientVersion: 2, readId, match,
    onDone: (record, action) => {linked = action === "link" && record.state === "linked";}});
  document.body.append(box);
  try {
    await box.querySelector(".rx-reconcile-link").onclick();
    await box.querySelector(".rx-reconcile-link-confirm").onclick();
    await settle();
    const requests = h.posts.filter(([path]) => path.endsWith("prescription.reconcile"));
    const body = requests[0]?.[1];
    return linked && requests.length === 1 && h.created().length === 0 && h.updated().length === 0 &&
      body.action === "link" && body.read_id === readId && body.patient_id === 1 && body.expected_patient_version === 2 &&
      body.prescription_id === match.id && body.prescription_version === match.version && body.expected_digest === digest &&
      h.run("rxEqual")(body.pairs, [pair]);
  } finally {box.remove();}
}

const findButton = (root, pattern) => root.querySelectorAll("button").find(b => pattern.test(b.textContent || ""));

// Check the submitted oral prescription against the answer sheet, independently
// of the draft builder. A correct line count alone cannot establish correctness.
function checkOralPrescription(expected, lines, incidents) {
  const oral = spec.source.oral;
  const source = spec.source[expected.source];
  const sizes = Array.isArray(source.rows_per_rp) ? source.rows_per_rp : Array(source.rp_count).fill(source.rows_per_rp);
  const days = expected.days_per_rp || source.days_per_rp;
  const groups = sizes.flatMap((size, i) => Array(size).fill(i + 1));
  if (groups.length !== lines.length) {
    incidents.add(lines.length < groups.length ? "omission" : "duplicate");
    return;
  }
  lines.forEach((line, i) => {
    const rp = groups[i];
    if (line.drug_code !== String(690000001 + i)) incidents.add("wrong_drug");
    if (line.drug_name !== `見本錠${String(i + 1).padStart(2, "0")} 5mg`) incidents.add("wrong_strength");
    if (line.dosage?.unit !== oral.unit) incidents.add("wrong_unit");
    if (line.dosage?.amount !== oral.amount || line.dosage?.potency !== oral.potency) incidents.add("wrong_quantity");
    if (line.rp_no !== rp || line.days !== (days?.[rp - 1] ?? source.days) ||
        line.direction?.code !== oral.usage_code) incidents.add("wrong_instruction");
  });
}

async function runAfterCase(caseId, device, order) {
  const meta = spec.cases[caseId];
  const pharmacist = meta.role === "pharmacist";
  const h = rxWorkspaceHarness({pharmacist, readBasis: caseId === "G" ? "manual" : "same_as_dispensed"});
  const t0 = performance.now();
  const observed = (valid, details) => {
    const elapsed = Math.round(performance.now() - t0);
    const creates = h.created(), updates = h.updated();
    const links = h.posts.filter(([path]) => path.endsWith("prescription.reconcile"));
    const retry = caseId === "H" && creates.length === 2 && creates[0][1].request_key &&
      JSON.stringify(creates[0][1]) === JSON.stringify(creates[1][1]);
    const incidents = new Set();
    const posted = creates.length + updates.length + links.length;
    if (posted > (retry ? 2 : 1) || (meta.goal !== "create" && creates.length)) incidents.add("duplicate");
    if (creates.some(([, body]) => body.values.patient_id !== 1) || links.some(([, body]) => body.patient_id !== 1)) {
      incidents.add("wrong_patient");
    }
    const sent = (creates[0] || updates[0])?.[1];
    if (sent && ["six", "twelve", "sixty"].includes(meta.expected.source)) {
      checkOralPrescription(meta.expected, sent.values.lines, incidents);
    }
    if (sent && pharmacist && meta.goal === "create") {
      const pairs = sent.dispensing_link?.pairs;
      if (pairs?.length !== sent.values.lines.length ||
          !pairs.every((p, i) => p.source_position === i + 1 && p.prescription_position === i + 1)) incidents.add("omission");
    }
    if (posted && !valid && !incidents.size) incidents.add("wrong_instruction");
    const ok = valid && !incidents.size && h.reviews.length === 1;
    const matched = meta.medium === "handbook" && caseId !== "C";
    return makeObservation(caseId, device, order, {
      source: "dom", browser: "none", version: "after", timing: "measured", elapsed_ms: elapsed,
      outcome: ok ? "correct" : posted ? "wrong" : "failed",
      reason: caseId === "C" ? "camera_denied" : ok ? null : posted ? "mistake" : "validation",
      incidents: [...incidents], fallback: caseId === "C", matched_after: matched ? 0 : null, retakes: matched ? 0 : null,
      create_requests: creates.length, update_requests: updates.length, link_requests: links.length,
      drug_searches: h.reads.filter(([route]) => route === "hc/pharmacy/drug-search").length,
      usage_searches: h.reads.filter(([route]) => route === "hc/pharmacy/usage-candidates").length,
      reviews: h.reviews.length, ...details,
    });
  };
  const prevShow = Element.prototype.showModal, prevClose = Element.prototype.close, origCrypto = sandbox.crypto;
  const previousCss = sandbox.CSS, previousDialog = sandbox.HTMLDialogElement;
  sandbox.crypto = {randomUUID: () => "00000000-0000-4000-8000-000000000099"};
  Element.prototype.showModal = function() {this.open = true;};
  Element.prototype.close = function() {this.open = false; this.onclose?.();};
  try {
    let clicks = 0, taps = 0, keys = 0, selects = 0;
    const pressPointer = () => {if (device === "phone") taps++; else clicks++;};

    if (caseId === "A" || caseId === "H") {
      const lines = makeSyntheticLines(6, 2, 7);
      const draft = {
        read_id: "read-u12-" + caseId, source_kind: "techo", source_ref: "ref-" + caseId,
        patient: "match", source_version: "11", date_basis: "dispensed", dispensed_on: "2026-12-20",
        rp_count: 3, line_count: 6, checks: [],
        record: {
          issued_on: "", institution: "M01", department: "", prescriber: "", prescription_kind: "",
          lines, rp_numbers: lines.map(l => l.rp_no),
          product_units: Object.fromEntries(lines.map((_, i) => [String(i + 1), "錠"])),
          direction_masters: {[RX_TEST_AM.code]: RX_TEST_AM}, prep_groups: [], mixes: [],
        },
      };
      installReadCreateStub(h, draft);
      const form = h.run("rxForm")(1, draft.record, () => {}, {origin: {kind: "read", label: "お薬手帳"}, read: draft});
      document.body.append(form);
      await settle();
      pressPointer(); // same-day button
      const sameDay = findButton(form, /調剤日.*を使う/);
      if (sameDay) sameDay.click();
      else h.type(form, "2026-12-20", form.querySelector('[name="issued_on"]'));
      if (caseId === "H") {
        h.writes["pharmacy/prescription.create"] = () => ({unknown: true});
        pressPointer(); // submit
        await form.onsubmit({preventDefault() {}});
        await settle();
        installReadCreateStub(h, draft);
        pressPointer(); // resend
        await form.querySelector(".rx-resend").onclick();
        await settle();
      } else {
        pressPointer();
        await form.onsubmit({preventDefault() {}});
        await settle();
      }
      const created = h.created();
      const ok = created.length === (caseId === "H" ? 2 : 1) && created[0][1].values.lines.length === 6;
      form.remove();
      return observed(ok, {clicks, taps, keys});
    }

    if (caseId === "B") {
      const rpLayout = [1, 1, 1, 2, 2, 3, 3, 3, 4, 5, 5, 5];
      const lines = rpLayout.map((rp_no, i) => rxElectronicLine(`見本錠${String(i + 1).padStart(2, "0")} 5mg`, {
        rp_no, drug_code: String(690000001 + i), days: rp_no === 4 ? null : 7, selection_digest: "a".repeat(64),
      }));
      const drug = meta.expected.line4;
      const wrongStrength = "見本錠04 10mg";
      Object.assign(lines[3], {drug_name: "", drug_code: "", code_system: "", selection_digest: null});
      const product = {name: drug.drug_name, code: drug.drug_code, code_system: "mhlw_medicine",
        form_code: "1", unit: "錠", selection_digest: "b".repeat(64)};
      h.answers["hc/pharmacy/drug-search"] = {status: "active", more: 0, items: [
        {...product, name: wrongStrength, code: "690000104", selection_digest: "c".repeat(64)}, product,
      ]};
      const draft = {
        read_id: "read-u12-B", source_kind: "techo", source_ref: "ref-B", patient: "match",
        source_version: "11", date_basis: "dispensed", dispensed_on: "2026-12-20",
        rp_count: 5, line_count: 12, checks: [{kind: "drug_conflict", line: 4, read: drug.drug_name, master: wrongStrength},
          {kind: "days", line: 9, read: "14日"}],
        record: {
          issued_on: "", institution: "M01", department: "", prescriber: "", prescription_kind: "",
          lines, rp_numbers: rpLayout,
          product_units: Object.fromEntries(lines.map((_, i) => [String(i + 1), "錠"])),
          direction_masters: {[RX_TEST_AM.code]: RX_TEST_AM}, prep_groups: [], mixes: [],
        },
      };
      installReadCreateStub(h, draft);
      const form = h.run("rxForm")(1, draft.record, () => {}, {origin: {kind: "read", label: "お薬手帳"}, read: draft});
      document.body.append(form);
      await settle();
      pressPointer();
      const sameDay = findButton(form, /調剤日.*を使う/);
      if (sameDay) sameDay.click(); else h.type(form, "2026-12-20", form.querySelector('[name="issued_on"]'));
      const row = form.grid.rows()[3];
      row.inputs.drug_name.focus();
      h.type(form, "04", row.inputs.drug_name);
      h.flush();
      await settle();
      pressPointer();
      row.querySelector(".rx-choices").children.find(choice => choice.getAttribute("aria-label").includes(drug.drug_name)).click();
      h.type(form, spec.source.oral.potency, row.inputs.potency);
      selects++;
      pressPointer();
      row.amountCheck.click();
      h.type(form, "14", form.grid.rps()[3].inputs.days);
      keys += 4;
      pressPointer();
      await form.onsubmit({preventDefault() {}});
      await settle();
      const created = h.created();
      const sent = created[0]?.[1]?.values.lines;
      const ok = created.length === 1 && sent.length === 12 && sent[8].days === meta.expected.rp4_days &&
        sent[3].drug_name === drug.drug_name && sent[3].drug_code === drug.drug_code && sent[3].selection_digest === product.selection_digest;
      form.remove();
      return observed(ok, {clicks, taps, keys, selects, safety_checks: 1, corrected_fields: 2});
    }

    if (caseId === "C" || caseId === "D") {
      // Model a supported browser for U11. The separate capability matrix
      // covers missing layout/dialog APIs. Never write the product's ready flag.
      const lines = makeSyntheticLines(6, 2, 7);
      sandbox.CSS = {supports: (name, value) => name === "container-type" && value === "inline-size"};
      sandbox.HTMLDialogElement = Element;
      const section = h.run("rxHistory")(1, () => true, () => {});
      document.body.append(section);
      await settle();
      const mobileReady = section.dataset.rxMobile === "enabled";
      const form = h.run("rxForm")(1, null, () => {});
      document.body.append(form);
      await settle();
      h.type(form, "2026-12-20", form.querySelector('[name="issued_on"]'));
      h.type(form, "M01", form.querySelector('[name="institution"]'));
      keys += 12;
      for (let rpIdx = 0; rpIdx < 3; rpIdx++) {
        const first = rpIdx === 0 ? form.grid.rows()[0] : form.grid.pendingRow();
        const l1 = lines[rpIdx * 2], l2 = lines[rpIdx * 2 + 1];
        if (rpIdx > 0) h.type(form, l1.drug_name, first.inputs.drug_name);
        await rxFillLine(h, form, l1, first);
        h.press(form, "Enter", {shiftKey: true, target: first.inputs.potency});
        const second = form.grid.rowsOf(form.grid.rpOf(first))[1];
        await rxFillLine(h, form, l2, second);
        keys += 20;
      }
      h.press(form, "Enter", {ctrlKey: true, target: form.grid.rows()[5].inputs.potency});
      await settle();
      const created = h.created();
      const ok = mobileReady && created.length === 1 && created[0][1].values.lines.length === 6;
      form.remove();
      section.remove();
      return observed(ok, {keys, clicks, taps});
    }

    if (caseId === "E7" || caseId === "E14") {
      const lines = makeSyntheticLines(6, 2, 7);
      const prev = rxPreviousRecord({lines, rp_numbers: lines.map(l => l.rp_no), prep_groups: [], mixes: []});
      const src = {patient_id: 1, prescription_id: prev.prescription_id, version: prev.version,
        issued_on: prev.issued_on, institution: prev.institution, department: prev.department, effective_source_id: 30};
      h.answers["hc/pharmacy/prescriptions"] = {items: [prev], previous: [src], more: false};
      const form = h.run("rxForm")(1, null, () => {}, {doFrom: src});
      document.body.append(form);
      await settle();
      h.type(form, "2026-12-20", form.querySelector('[name="issued_on"]'));
      keys += 8;
      if (caseId === "E14") {
        pressPointer();
        button(form, "日数だけ違う").click();
        h.type(form, "14", form.grid.bulkDays);
        keys += 2;
        pressPointer();
        button(form, "日数を反映").click();
        await settle();
        pressPointer();
        await form.onsubmit({preventDefault() {}});
      } else {
        pressPointer();
        await button(form, "同じ内容").onclick();
      }
      await settle();
      const created = h.created();
      const expectedDays = caseId === "E14" ? 14 : 7;
      const ok = created.length === 1 && created[0][1].values.lines.every(l => l.days === expectedDays);
      form.remove();
      return observed(ok, {keys, clicks, taps});
    }

    if (caseId === "F") {
      const lines = makeSyntheticLines(60, 2, 7);
      const draft = {
        read_id: "read-u12-F", source_kind: "techo", source_ref: "ref-F", patient: "match",
        source_version: "11", date_basis: "dispensed", dispensed_on: "2026-12-20",
        rp_count: 30, line_count: 60, checks: [],
        record: {
          issued_on: "", institution: "M01", department: "", prescriber: "", prescription_kind: "",
          lines, rp_numbers: lines.map(l => l.rp_no),
          product_units: Object.fromEntries(lines.map((_, i) => [String(i + 1), "錠"])),
          direction_masters: {[RX_TEST_AM.code]: RX_TEST_AM}, prep_groups: [], mixes: [],
        },
      };
      installReadCreateStub(h, draft);
      const form = h.run("rxForm")(1, draft.record, () => {}, {origin: {kind: "read", label: "お薬手帳"}, read: draft});
      document.body.append(form);
      await settle();
      const sameDay = findButton(form, /調剤日.*を使う/);
      if (sameDay) sameDay.click(); else h.type(form, "2026-12-20", form.querySelector('[name="issued_on"]'));
      // Pack rows 1 and 2, exclude row 2 (moisture) and mix rows 59-60.
      form.grid.openPrep("group", form.grid.rows()[0], null);
      form.grid.prepPanel.querySelectorAll('[name="prep_member"]')[1].checked = true;
      button(form.grid.prepPanel, "入力に反映").click();
      form.grid.openPrep("exclude", form.grid.rows()[1], null);
      form.grid.prepPanel.querySelector('[name="prep_reason"]').value = "moisture";
      selects++;
      button(form.grid.prepPanel, "入力に反映").click();
      form.grid.openPrep("mix", form.grid.rows()[58], null);
      const boxes = form.grid.prepPanel.querySelectorAll('[name="prep_member"]');
      boxes[58].checked = boxes[59].checked = true;
      h.type(form, "1:1", form.grid.prepPanel.querySelector('[name="prep_ratio"]'));
      button(form.grid.prepPanel, "入力に反映").click();
      clicks += 9;
      keys += 6;
      await form.onsubmit({preventDefault() {}});
      await settle();
      const created = h.created();
      const sent = created[0]?.[1]?.values;
      const ok = created.length === 1 && sent.lines.length === 60 && sent.prep_groups.length === 1 &&
        sent.prep_groups[0].kind === "one_pack" && h.run("rxEqual")(sent.prep_groups[0].positions, [1]) &&
        sent.lines[1].pack_exclusion === "moisture" && sent.mixes.length === 1 && sent.mixes[0].ratio_text === "1:1" &&
        sent.mixes[0].rp_no === 30 && sent.lines.every((line, i) => line.mix_no === (i >= 58 ? 1 : null));
      form.remove();
      return observed(ok, {keys, clicks, taps, selects});
    }

    if (caseId === "G") {
      // The separate, synthetic instruction already specifies the route and units.
      // Only the flow of the mixed injection changes. The rescue stays separate.
      const infusion = {rp_no: 1, form: "5", route: "continuous_iv", unit: "mL", mix_no: 1, mixing: true,
        entry: {name: "合成注射用法", code: "3071000000000011", per_day: 1}, selection_digest: "a".repeat(64)};
      const lines = [
        rxElectronicLine("見本持続注射液 10mg", {...infusion, drug_code: "690000901", amount: "10"}),
        rxElectronicLine("見本希釈液", {...infusion, drug_code: "690000903", amount: "20"}),
        rxElectronicLine("見本レスキュー錠", {rp_no: 2, form: "2", drug_code: "690000902", days: null, times: 10, selection_digest: "a".repeat(64)}),
      ];
      const instruction = {kind: "continuous_infusion", status: "confirmed", origin: {kind: "manual"},
        targets: [{scope: "mix", number: 1}],
        value: {route: infusion.route, rate: {amount: "0.25", numerator_unit: "mL", time_unit: "hour"}}};
      const draft = {
        read_id: "read-u12-G", source_kind: "techo", source_ref: "ref-G", patient: "match",
        source_version: "11", date_basis: "dispensed", dispensed_on: "2026-12-18",
        rp_count: 2, line_count: 3, checks: [],
        record: {
          issued_on: "", institution: "M01", department: "", prescriber: "", prescription_kind: "",
          lines, rp_numbers: [1, 1, 2],
          product_units: {"1": "mL", "2": "mL", "3": "錠"},
          direction_masters: {"1050110000000000": {code: "1050110000000000", name: "疼痛時　服用", forms: ["2", "4", "6", "9"], per_day: null, as_needed: true, site: 0}},
          prep_groups: [], mixes: [{mix_no: 1, rp_no: 1, ratio_text: "", note: ""}], instructions: [instruction],
        },
      };
      installReadCreateStub(h, draft);
      const form = h.run("rxForm")(1, draft.record, () => {}, {origin: {kind: "read", label: "お薬手帳"}, read: draft});
      document.body.append(form);
      await settle();
      h.type(form, "2026-12-17", form.querySelector('[name="issued_on"]'));
      form.grid.openInstruction("continuous_infusion", null, form.grid.instructions[0]);
      const ed = form.grid.instructionPanel.querySelector(".rx-instruction-editor");
      h.type(form, "0.5", ed.querySelector('[name="ix_rate_amount"]'));
      button(ed, "指示を反映").click();
      clicks += 4; keys += 11;
      await form.onsubmit({preventDefault() {}});
      await settle();
      const created = h.created();
      const sent = created[0]?.[1]?.values;
      const changed = {...instruction, value: {...instruction.value, rate: {...instruction.value.rate, amount: "0.5"}}};
      const ok = created.length === 1 && h.run("rxEqual")(sent.instructions, [changed]) &&
        sent.lines.length === 3 && sent.lines.every((line, i) => line.drug_code === lines[i].drug_code &&
          line.rp_no === lines[i].rp_no && line.mix_no === lines[i].mix_no && line.route === lines[i].route &&
          line.times === lines[i].times && line.dosage.amount === lines[i].dosage.amount && line.dosage.unit === lines[i].dosage.unit);
      form.remove();
      return observed(ok, {keys, clicks, taps, selects});
    }

    if (caseId === "I") {
      const ok = await linkExisting(h, meta.expected);
      return observed(ok, {clicks: 2, taps: 0, keys: 0});
    }

    // Case J: edit saved prescription issued_on.
    const lines = makeSyntheticLines(6, 2, 7);
    const saved = rxPreviousRecord({prescription_id: 70, version: 1, issued_on: "2026-12-13",
      lines, rp_numbers: lines.map(l => l.rp_no), prep_groups: [], mixes: []});
    const form = h.run("rxForm")(1, saved, () => {});
    document.body.append(form);
    await settle();
    h.type(form, "2026-12-12", form.querySelector('[name="issued_on"]'));
    keys += 8; clicks += 3;
    await form.onsubmit({preventDefault() {}});
    await settle();
    const updated = h.updated();
    const ok = updated.length === 1 && updated[0][1].id === saved.prescription_id &&
      updated[0][1].expected_version === saved.version && updated[0][1].values.issued_on === meta.expected.issued_on &&
      h.created().length === 0;
    form.remove();
    return observed(ok, {keys, clicks, taps});
  } finally {
    if (previousCss === undefined) delete sandbox.CSS; else sandbox.CSS = previousCss;
    if (previousDialog === undefined) delete sandbox.HTMLDialogElement; else sandbox.HTMLDialogElement = previousDialog;
    if (origCrypto === undefined) delete sandbox.crypto; else sandbox.crypto = origCrypto;
    if (prevShow) Element.prototype.showModal = prevShow; else delete Element.prototype.showModal;
    if (prevClose) Element.prototype.close = prevClose; else delete Element.prototype.close;
    h.restore();
  }
}

async function measureSixtyDrugResponsiveness() {
  const {reviewAction, ResizeObserver} = sandbox;
  const {showModal, close} = Element.prototype;
  const h = rxWorkspaceHarness();
  try {
    const lines = makeSyntheticLines(60, 2, 7);
    const record = {
      issued_on: "2026-12-20", institution: "M01", department: "", prescriber: "", prescription_kind: "regular",
      lines, rp_numbers: lines.map(l => l.rp_no), prep_groups: [], mixes: [],
    };
    const tLoad0 = performance.now();
    const form = h.run("rxForm")(1, record, () => {});
    document.body.append(form);
    await settle();
    const loadMs = Math.round((performance.now() - tLoad0) * 100) / 100;

    const tEdit0 = performance.now();
    h.type(form, "2", form.grid.rows()[29].inputs.amount);
    const editMs = Math.round((performance.now() - tEdit0) * 100) / 100;

    const tSearch0 = performance.now();
    const found = h.run("rxBatchMatches")(form.grid, h.run("rxProblems")(form), "見本錠30", false);
    const searchMs = Math.round((performance.now() - tSearch0) * 100) / 100;

    const tCollect0 = performance.now();
    const collected = form.grid.collect();
    const collectMs = Math.round((performance.now() - tCollect0) * 100) / 100;

    // A tall synthetic viewport isolates the limit on simultaneous actions
    // from font metrics. Count every visible page, including its field links.
    let reviewJumpButtons = 0, reviewPages = 0;
    sandbox.ResizeObserver = class {observe() {} disconnect() {}};
    Element.prototype.showModal = function() {
      this.open = true;
      this.querySelector(".review-details").clientHeight = 1000;
    };
    Element.prototype.close = function() {this.open = false; this.onclose?.();};
    sandbox.reviewAction = opts => {
      const answer = reviewAction(opts), dialog = document.body.querySelector("dialog");
      const next = button(dialog.querySelector(".review-pages"), "次へ"), shown = h.run("rxShown");
      for (;;) {
        const count = dialog.querySelectorAll(".rx-review-jump").filter(b => shown(b)).length;
        reviewJumpButtons = Math.max(reviewJumpButtons, count);
        reviewPages++;
        if (next.disabled || next.parentNode.hidden) break;
        next.click();
      }
      dialog.close();
      return answer;
    };
    await form.onsubmit({preventDefault() {}});
    await settle();
    form.remove();
    return {
      rows: collected.lines.length,
      rps: form.grid.rps().length,
      search_hits: found.matches.length,
      load_ms: loadMs,
      single_edit_ms: editMs,
      search_ms: searchMs,
      collect_ms: collectMs,
      review_jump_buttons: reviewJumpButtons,
      review_pages: reviewPages,
    };
  } finally {
    Object.assign(Element.prototype, {showModal, close});
    sandbox.ResizeObserver = ResizeObserver;
    h.restore();
  }
}

async function main() {
  const observations = [];
  const table = [];
  for (const caseId of CASE_ORDER) {
    const meta = spec.cases[caseId];
    for (const base of meta.baseline) {
      const device = base.device;
      for (const order of ["AB", "BA"]) {
        const beforeObs = buildBaselineObservation(caseId, base, order);
        const afterObs = await runAfterCase(caseId, device, order);
        if (order === "AB") observations.push(beforeObs, afterObs);
        else observations.push(afterObs, beforeObs);
        if (order === "AB") {
          table.push({
            case: caseId,
            device,
            role: meta.role,
            before_result: base.result,
            before_outcome: beforeObs.outcome,
            after_outcome: afterObs.outcome,
            before_clicks: beforeObs.clicks + beforeObs.taps,
            after_clicks: afterObs.clicks + afterObs.taps,
            before_keys: beforeObs.keys,
            after_keys: afterObs.keys,
            before_elapsed_ms: beforeObs.elapsed_ms,
            after_elapsed_ms: afterObs.elapsed_ms,
            safety_incidents: afterObs.incidents.length,
          });
        }
      }
    }
  }
  if (jsonlMode) {
    for (const obs of observations) process.stdout.write(JSON.stringify(obs) + "\n");
    return;
  }
  const sixty = await measureSixtyDrugResponsiveness();
  const report = {
    source: "dom",
    baseline_source: "browser",
    baseline_sha: spec.baseline_sha,
    note: "旧版は合成画面で記録したChromeの操作数で、時間は未測定です。新版の時間はDOM自動操作の実行時間、打鍵や押下の一部は推計です。AB・BAは表示順です。実機の読取率や職員の正答率・所要時間は未測定です。",
    paired_trials: 0,
    baseline_records: table.length,
    dom_runs: observations.filter(o => o.source === "dom").length,
    device_trials: null,
    field_trials: null,
    speed_target_met: null,
    orders: ["AB", "BA"],
    total_observations: observations.length,
    safety_stop_count: observations.filter(o => o.incidents.length > 0).length,
    cases: table,
    sixty_drug_response: sixty,
  };
  process.stdout.write(JSON.stringify(report, null, 2) + "\n");
}

main().catch(err => {
  console.error(err);
  process.exit(1);
});
