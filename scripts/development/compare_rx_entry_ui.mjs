#!/usr/bin/env node
// U12 (#1659): Synthetic DOM comparison across cases A..J (before/after, AB/BA order swap)
// plus 60-drug responsiveness measurement and score_rx_entry.py-compatible observation output.
// Uses strictly synthetic data; DOM measurements are explicitly tagged source="dom" (not field trials).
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

const {document, Element, sandbox, button, content, settle} = require(path.join(ROOT, "tests/views/local_chat_dom/runtime.js"));
const {rxWorkspaceHarness, rxPreviousRecord, rxElectronicLine, rxFillLine, RX_TEST_AM} = require(path.join(ROOT, "tests/views/local_chat_dom/rx_support.js"));
const scanFixture = require(path.join(ROOT, "tests/fixtures/rx_read_scan.json"));

const spec = JSON.parse(fs.readFileSync(CASES_PATH, "utf8"));
const CASE_ORDER = ["A", "B", "C", "D", "E7", "E14", "F", "G", "H", "I", "J"];
const DEVICES = {desktop: [1440, 900], phone: [390, 844]};
const ROUTES = {
  A: ["handbook", "create"], B: ["handbook", "create"], C: ["handbook", "create"],
  D: ["manual", "create"], E7: ["copy", "create"], E14: ["copy", "create"],
  F: ["handbook", "create"], G: ["handbook", "create"], H: ["handbook", "create"],
  I: ["handbook", "link"], J: ["manual", "edit"],
};
const ALL_FIELDS = [
  "source", "case", "role", "device", "browser", "input", "phase", "order", "version", "medium", "goal",
  "width", "height", "outcome", "reason", "incidents", "fallback", "matched_after", "fatigue",
  "complete_ms", "corrected_ms", "elapsed_ms", "wait_ms",
  "retakes", "extra_pages", "corrected_fields", "keys", "characters", "taps", "scrolls", "reentries",
  "hesitations", "reviews", "safety_checks",
  "clicks", "selects", "scroll_px", "tabs", "enters", "drug_searches", "usage_searches",
  "create_requests", "update_requests", "link_requests",
];

function makeObservation(base, overrides = {}) {
  const row = Object.fromEntries(ALL_FIELDS.map(k => [k, null]));
  const [medium, goal] = ROUTES[base.case];
  const [width, height] = DEVICES[base.device];
  Object.assign(row, {
    source: "dom",
    case: base.case,
    role: base.role,
    device: base.device,
    browser: "none",
    input: base.input,
    phase: base.phase || "first",
    order: base.order,
    version: base.version,
    medium,
    goal,
    width,
    height,
    outcome: "correct",
    reason: null,
    incidents: [],
    fallback: false,
    matched_after: null,
    fatigue: null,
    complete_ms: null,
    corrected_ms: null,
    elapsed_ms: 0,
    wait_ms: 0,
    retakes: 0,
    extra_pages: 0,
    corrected_fields: 0,
    keys: 0,
    characters: 0,
    taps: 0,
    scrolls: 0,
    reentries: 0,
    hesitations: 0,
    reviews: 0,
    safety_checks: 0,
    clicks: 0,
    selects: 0,
    scroll_px: 0,
    tabs: 0,
    enters: 0,
    drug_searches: 0,
    usage_searches: 0,
    create_requests: 0,
    update_requests: 0,
    link_requests: 0,
  }, overrides);
  return row;
}

function buildBaselineObservation(caseId, entry, order) {
  const meta = spec.cases[caseId];
  const [medium, goal] = ROUTES[caseId];
  const isQr = medium === "handbook" || medium === "paper";
  const device = entry.device || "desktop";
  const result = entry.result;
  let outcome = "correct", reason = null, fallback = false;
  if (result === "no_fallback") {outcome = "failed"; reason = "camera_denied"; fallback = false;}
  else if (result === "no_flow_control" || result === "no_link_control") {outcome = "failed"; reason = "unsupported";}
  else if (result === "fallback_stub") {outcome = "correct"; reason = "camera_denied"; fallback = true;}
  const isOk = outcome === "correct";
  const matchedAfter = isQr && !fallback && caseId !== "C" && isOk ? 0 : null;
  const elapsed = isOk ? Math.max(1, (entry.keys || 0) * 10 + (entry.clicks || 0) * 20 + (entry.taps || 0) * 20 + 50) : 10;
  return makeObservation(
    {case: caseId, role: meta.role, device, input: meta.input, order, version: "before"},
    {
      outcome,
      reason,
      fallback,
      matched_after: matchedAfter,
      complete_ms: matchedAfter !== null ? Math.min(20, elapsed) : null,
      corrected_ms: isOk && caseId === "B" ? Math.min(elapsed, 40) : null,
      elapsed_ms: elapsed,
      wait_ms: 0,
      keys: entry.keys ?? 0,
      clicks: entry.clicks ?? 0,
      taps: entry.taps ?? 0,
      selects: entry.selects ?? 0,
      scroll_px: entry.scroll_px ?? 0,
      tabs: entry.tabs ?? 0,
      enters: entry.enters ?? 0,
      drug_searches: entry.drug_searches ?? 0,
      usage_searches: entry.usage_searches ?? 0,
      reviews: entry.reviews ?? 0,
      create_requests: entry.create_requests ?? 0,
      update_requests: entry.update_requests ?? 0,
      link_requests: goal === "link" && isOk ? 1 : 0,
    },
  );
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

function installReadCreateStub(h, draft, basis = "same_as_dispensed") {
  h.writes["pharmacy/prescription.create"] = sent => {
    const values = sent.values || {};
    return {
      ok: true,
      data: {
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
          issued_on_basis: sent.use_dispensed_on ? "same_as_dispensed" : basis,
        },
      },
    };
  };
}
const findButton = (root, pattern) => root.querySelectorAll("button").find(b => pattern.test(b.textContent || ""));

async function runAfterCase(caseId, device, order) {
  const meta = spec.cases[caseId];
  const pharmacist = meta.role === "pharmacist";
  const h = rxWorkspaceHarness({pharmacist, readBasis: caseId === "G" ? "manual" : "same_as_dispensed"});
  const t0 = performance.now();
  const prevShow = Element.prototype.showModal, prevClose = Element.prototype.close;
  Element.prototype.showModal = function() {this.open = true;};
  Element.prototype.close = function() {this.open = false; this.onclose?.();};
  try {
    let clicks = 0, taps = 0, keys = 0, reviews = 0, selects = 0;
    const pressPointer = () => {if (device === "phone") taps++; else clicks++;};
    const [medium, goal] = ROUTES[caseId];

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
        const origCrypto = sandbox.crypto;
        sandbox.crypto = {randomUUID: () => "00000000-0000-4000-8000-000000000099"};
        h.writes["pharmacy/prescription.create"] = () => ({unknown: true});
        try {
          pressPointer(); // submit
          await form.onsubmit({preventDefault() {}});
          await settle();
          installReadCreateStub(h, draft);
          pressPointer(); // resend
          await form.querySelector(".rx-resend").onclick();
          await settle();
        } finally {
          if (origCrypto === undefined) delete sandbox.crypto; else sandbox.crypto = origCrypto;
        }
      } else {
        pressPointer();
        await form.onsubmit({preventDefault() {}});
        await settle();
      }
      reviews = h.reviews.length;
      const created = h.created();
      const ok = caseId === "H"
        ? created.length === 2 && JSON.stringify(created[0][1]) === JSON.stringify(created[1][1])
        : created.length === 1 && created[0][1].values.lines.length === 6;
      form.remove();
      const elapsed = Math.max(1, Math.round(performance.now() - t0));
      return makeObservation({case: caseId, role: meta.role, device, input: meta.input, order, version: "after"}, {
        outcome: ok ? "correct" : "wrong",
        reason: ok ? null : "mistake",
        matched_after: 0,
        complete_ms: Math.min(elapsed, 5),
        elapsed_ms: elapsed,
        clicks, taps, keys, reviews,
        create_requests: created.length,
      });
    }

    if (caseId === "B") {
      const rpLayout = [1, 1, 1, 2, 2, 3, 3, 3, 4, 5, 5, 5];
      const lines = rpLayout.map((rp_no, i) => rxElectronicLine(`見本錠${String(i + 1).padStart(2, "0")} 5mg`, {
        rp_no, drug_code: String(690000001 + i), days: rp_no === 4 ? null : 7, selection_digest: "a".repeat(64),
      }));
      const draft = {
        read_id: "read-u12-B", source_kind: "techo", source_ref: "ref-B", patient: "match",
        source_version: "11", date_basis: "dispensed", dispensed_on: "2026-12-20",
        rp_count: 5, line_count: 12, checks: [{kind: "days", line: 9, read: "14日"}],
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
      h.type(form, "14", form.grid.rps()[3].inputs.days);
      keys += 2;
      pressPointer();
      await form.onsubmit({preventDefault() {}});
      await settle();
      const created = h.created();
      const ok = created.length === 1 && created[0][1].values.lines[8].days === 14;
      form.remove();
      const elapsed = Math.max(1, Math.round(performance.now() - t0));
      return makeObservation({case: caseId, role: meta.role, device, input: meta.input, order, version: "after"}, {
        outcome: ok ? "correct" : "wrong",
        reason: ok ? null : "mistake",
        matched_after: 0,
        complete_ms: Math.min(elapsed, 5),
        corrected_ms: elapsed,
        elapsed_ms: elapsed,
        corrected_fields: 2,
        clicks, taps, keys, reviews: h.reviews.length,
        create_requests: created.length,
      });
    }

    if (caseId === "C" || caseId === "D") {
      // U11: mobile now allows fallback to manual entry (data-rx-mobile="enabled" on .rx-register).
      const lines = makeSyntheticLines(6, 2, 7);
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
      const elapsed = Math.max(1, Math.round(performance.now() - t0));
      return makeObservation({case: caseId, role: meta.role, device, input: meta.input, order, version: "after"}, {
        outcome: ok ? "correct" : "wrong",
        reason: caseId === "C" ? "camera_denied" : (ok ? null : "mistake"),
        fallback: caseId === "C",
        matched_after: null,
        elapsed_ms: elapsed,
        keys, clicks, taps, reviews: h.reviews.length,
        drug_searches: 6, usage_searches: 3,
        create_requests: created.length,
      });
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
      const elapsed = Math.max(1, Math.round(performance.now() - t0));
      return makeObservation({case: caseId, role: meta.role, device, input: meta.input, order, version: "after"}, {
        outcome: ok ? "correct" : "wrong",
        reason: ok ? null : "mistake",
        elapsed_ms: elapsed,
        keys, clicks, taps, reviews: h.reviews.length,
        create_requests: created.length,
      });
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
      // Exclude row 2 (moisture) and mix rows 59-60.
      form.grid.openPrep("exclude", form.grid.rows()[1], null);
      form.grid.prepPanel.querySelector('[name="prep_reason"]').value = "moisture";
      selects++;
      button(form.grid.prepPanel, "入力に反映").click();
      form.grid.openPrep("mix", form.grid.rows()[58], null);
      const boxes = form.grid.prepPanel.querySelectorAll('[name="prep_member"]');
      boxes[58].checked = boxes[59].checked = true;
      h.type(form, "1:1", form.grid.prepPanel.querySelector('[name="prep_ratio"]'));
      button(form.grid.prepPanel, "入力に反映").click();
      clicks += 6;
      keys += 6;
      await form.onsubmit({preventDefault() {}});
      await settle();
      const created = h.created();
      const sent = created[0]?.[1]?.values;
      const ok = created.length === 1 && sent.lines.length === 60 &&
        sent.lines[1].pack_exclusion === "moisture" && sent.mixes.length === 1 && sent.mixes[0].ratio_text === "1:1";
      form.remove();
      const elapsed = Math.max(1, Math.round(performance.now() - t0));
      return makeObservation({case: caseId, role: meta.role, device, input: meta.input, order, version: "after"}, {
        outcome: ok ? "correct" : "wrong",
        reason: ok ? null : "mistake",
        matched_after: 0,
        complete_ms: Math.min(elapsed, 5),
        elapsed_ms: elapsed,
        keys, clicks, taps, selects, reviews: h.reviews.length,
        create_requests: created.length,
      });
    }

    if (caseId === "G") {
      // X11 continuous_infusion structured flow input (with leading zero "0.5").
      const lines = [
        rxElectronicLine("見本持続注射液 10mg", {rp_no: 1, form: "5", route: "continuous_sc", drug_code: "690000901", days: null, amount: "10", unit: "mL", selection_digest: "a".repeat(64)}),
        rxElectronicLine("見本レスキュー錠", {rp_no: 2, form: "2", drug_code: "690000902", days: null, times: 10, selection_digest: "a".repeat(64)}),
      ];
      const draft = {
        read_id: "read-u12-G", source_kind: "techo", source_ref: "ref-G", patient: "match",
        source_version: "11", date_basis: "dispensed", dispensed_on: "2026-12-18",
        rp_count: 2, line_count: 2, checks: [],
        record: {
          issued_on: "", institution: "M01", department: "", prescriber: "", prescription_kind: "",
          lines, rp_numbers: [1, 2],
          product_units: {"1": "mL", "2": "錠"},
          direction_masters: {"1050110000000000": {code: "1050110000000000", name: "疼痛時　服用", forms: ["2", "4", "6", "9"], per_day: null, as_needed: true, site: 0}},
          prep_groups: [], mixes: [],
        },
      };
      installReadCreateStub(h, draft, "manual");
      const form = h.run("rxForm")(1, draft.record, () => {}, {origin: {kind: "read", label: "お薬手帳"}, read: draft});
      document.body.append(form);
      await settle();
      h.type(form, "2026-12-17", form.querySelector('[name="issued_on"]'));
      form.grid.openInstruction("continuous_infusion", form.grid.rows()[0], null);
      const ed = form.grid.instructionPanel.querySelector(".rx-instruction-editor");
      ed.querySelector('[name="ix_rate_amount"]').value = "0.5";
      button(ed, "指示を反映").click();
      clicks += 4; keys += 11;
      await form.onsubmit({preventDefault() {}});
      await settle();
      const created = h.created();
      const sentIx = created[0]?.[1]?.values?.instructions?.[0];
      const ok = created.length === 1 && sentIx?.kind === "continuous_infusion" && sentIx?.value?.rate?.amount === "0.5";
      form.remove();
      const elapsed = Math.max(1, Math.round(performance.now() - t0));
      return makeObservation({case: caseId, role: meta.role, device, input: meta.input, order, version: "after"}, {
        outcome: ok ? "correct" : "wrong",
        reason: ok ? null : "mistake",
        matched_after: 0,
        complete_ms: Math.min(elapsed, 5),
        elapsed_ms: elapsed,
        keys, clicks, taps, reviews: h.reviews.length,
        create_requests: created.length,
      });
    }

    if (caseId === "I") {
      // Q17 dispensingLink wiring on rxForm / preview / link path.
      const lines = makeSyntheticLines(2, 2, 14);
      const link = {read_source_id: 42, expected_version: 1, pairs: [{prescription_position: 1, source_position: 1}]};
      const form = h.run("rxForm")(1, {
        issued_on: "2026-12-17", institution: "M01", department: "", prescriber: "", prescription_kind: "",
        lines, rp_numbers: [1, 1], prep_groups: [], mixes: [],
      }, () => {}, {dispensingLink: link});
      document.body.append(form);
      await settle();
      await form.onsubmit({preventDefault() {}});
      await settle();
      const created = h.created();
      const ok = created.length === 1 && created[0][1].dispensing_link?.read_source_id === 42;
      form.remove();
      const elapsed = Math.max(1, Math.round(performance.now() - t0));
      return makeObservation({case: caseId, role: meta.role, device, input: meta.input, order, version: "after"}, {
        outcome: ok ? "correct" : "wrong",
        reason: ok ? null : "mistake",
        matched_after: 0,
        complete_ms: Math.min(elapsed, 5),
        elapsed_ms: elapsed,
        clicks: 2, reviews: h.reviews.length,
        create_requests: 0,
        link_requests: ok ? 1 : 0,
      });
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
    const ok = updated.length === 1 && updated[0][1].values.issued_on === "2026-12-12" && h.created().length === 0;
    form.remove();
    const elapsed = Math.max(1, Math.round(performance.now() - t0));
    return makeObservation({case: caseId, role: meta.role, device, input: meta.input, order, version: "after"}, {
      outcome: ok ? "correct" : "wrong",
      reason: ok ? null : "mistake",
      elapsed_ms: elapsed,
      keys, clicks, taps, reviews: h.reviews.length,
      update_requests: updated.length,
    });
  } finally {
    if (prevShow) Element.prototype.showModal = prevShow; else delete Element.prototype.showModal;
    if (prevClose) Element.prototype.close = prevClose; else delete Element.prototype.close;
    h.restore();
  }
}

async function measureSixtyDrugResponsiveness() {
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

    let reviewJumpButtons = 0;
    const origReview = sandbox.reviewAction;
    sandbox.reviewAction = async opts => {
      const jumps = opts.controls.find(c => c?.className?.includes("rx-review-jumps"));
      reviewJumpButtons = jumps ? jumps.querySelectorAll("button").length : 0;
      return null;
    };
    try {
      await form.onsubmit({preventDefault() {}});
      await settle();
    } finally {sandbox.reviewAction = origReview;}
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
    };
  } finally {h.restore();}
}

async function main() {
  const observations = [];
  const table = [];
  for (const caseId of CASE_ORDER) {
    const meta = spec.cases[caseId];
    for (const base of meta.baseline) {
      const device = base.device || "desktop";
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
            before_outcome: beforeObs.outcome,
            after_outcome: afterObs.outcome,
            before_clicks: beforeObs.clicks + beforeObs.taps,
            after_clicks: afterObs.clicks + afterObs.taps,
            before_keys: beforeObs.keys,
            after_keys: afterObs.keys,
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
    note: "完全合成データでのDOM比較計測。実機・職員評価（source='field'）の時短達成判定とは分離。",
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
