"use strict";
const assert = require("node:assert/strict");
const {content, document, settle} = require("../runtime");
const {rxWorkspaceHarness, rxPreviousRecord, rxElectronicLine} = require("../rx_support");
const {whenPharmacy, collected} = require("../registry");

const issued = "2026-12-17", dispensed = "2026-12-18";
const book = {entry_method: "read", read_source_kind: "techo", read_source_version: "08", dispensed_on: dispensed};
const paper = {entry_method: "read", read_source_kind: "rx", read_source_version: "11", dispensed_on: null};

async function checkIssueHistory() {
  const h = rxWorkspaceHarness();
  try {
    const day = h.run("dayLabel");
    const rate = {amount: "0.25", numerator_unit: "mg", per_kg: true, time_unit: "hour"};
    const instructions = [
      {kind: "continuous_infusion", status: "confirmed", value: {rate}},
      {kind: "narcotic_pca", status: "confirmed", value: {basal_rate: {...rate, time_unit: "minute"}}},
      {kind: "continuous_infusion", status: "confirmed", value: {rate: {...rate, per_kg: false}}},
      {kind: "processing", status: "confirmed", value: {method: "crush", confirmation: {status: "confirmed"}}},
      {kind: "packing", status: "unknown", value: {}},
    ];
    const summary = h.run("rxSummary")(rxPreviousRecord({instructions}));
    const entries = summary.querySelector(".rx-ix-summary-list").children.map(content);
    assert.match(entries[0], /^持続注射.*0\.25mg\/kg\/時間/);
    assert.match(entries[1], /^麻薬PCA.*基礎 0\.25mg\/kg\/分.*未確認/);
    assert.match(entries[2], /^持続注射.*0\.25mg\/時間/);
    assert.match(entries[3], /　粉砕　薬剤師確認済み/);
    assert.match(entries[4], /不明（要確認）/);
    assert.doesNotMatch(entries.join(" "), /crush|unknown|hour|minute/);
    const read = async fields => {
      const row = rxPreviousRecord({received_at: "2026-12-19T10:00", issued_on: issued, ...fields});
      h.answers["hc/pharmacy/prescriptions"] = {items: [row], previous: [], more: false};
      const history = h.run("rxHistory")(1, () => true);
      await settle();
      const entry = history.querySelector(".rx-record");
      entry.open = true;
      entry.ontoggle();
      await settle();
      const info = view => view.querySelector(".rx-entry-info").querySelector(".rx-read-meta").children.map(content);
      const shown = info(entry);
      for (const view of [entry, h.run("rxSheetEntry")(row, true)]) {
        const panel = view.querySelector(".rx-history-instructions");
        if (!row.instructions) assert.ok(!panel);
        else {
          assert.equal(content(panel), content(h.run("rxSummary")(row).querySelector(".rx-history-instructions")));
          assert.match(content(panel), /0\.5mg\/kg\/時間.*未確認.*不明（要確認）/s);
          assert.doesNotMatch(content(panel), /0\.25mg\/kg\/時間/);
          assert.equal(content(panel).includes("取消し済み"), Boolean(row.voided_at));
          assert.doesNotMatch(content(view), /undefined/);
        }
      }
      assert.deepEqual(info(h.run("rxSummary")(row)), shown);
      assert.deepEqual(info(h.run("rxSheetEntry")(row, true)), shown);
      assert.ok(shown.includes("受付　2026-12-19 10:00（日本時間）"));
      return shown;
    };
    for (const [date, basis, label] of [[issued, "manual", "手入力"], [dispensed, "manual", "手入力"],
      [dispensed, "same_as_dispensed", "調剤日と同日を指定"], [issued, "corrected", "訂正"]]) {
      const info = await read({...book, issued_on: date, issued_on_basis: basis});
      assert.ok(info.includes("交付日　" + day(date) + "（" + label + "）"));
      assert.ok(info.includes("調剤日　" + day(dispensed)));
      assert.ok(info.includes("定期 ／ 読み取り（電子お薬手帳QR）"));
    }
    for (const [basis, label] of [["rx_51", "処方せんQR"], ["corrected", "訂正"]]) {
      const info = await read({...paper, issued_on_basis: basis});
      assert.ok(info.includes("交付日　" + day(issued) + "（" + label + "）"));
      assert.ok(info.includes("定期 ／ 読み取り（処方せんQR）"));
      assert.doesNotMatch(info.join(" "), /調剤日/);
    }
    const corrected = [{...instructions[0], value: {rate: {...rate, amount: "0.5"}}}, ...instructions.slice(1)];
    await read({version: 4, instructions: corrected});
    await read({version: 5, instructions: corrected, voided_at: 1798012800, void_kind: "entry_error"});
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {h.restore();}
}

async function checkSheetPaperReads() {
  const h = rxWorkspaceHarness(), route = "hc/pharmacy/prescriptions";
  const paperRow = (prescription_id, issued_on) => rxPreviousRecord({prescription_id, issued_on, version: 2,
    paper_origin: {version: 1, trace: null}, rp_numbers: [1], prep_groups: [], mixes: [],
    lines: [rxElectronicLine("合成錠", {timings: ["morning"], started_on: issued_on, days: 7})]});
  const prescriptions = [paperRow(8, "2026-11-19"), paperRow(7, "2026-11-18")];
  h.answers[route] = ({id, part, on}) => {
    const rx = prescriptions.find(item => item.prescription_id === id);
    const {patient_id, prescription_id, version} = rx, header = {patient_id, prescription_id, version};
    if (part === "medication-changes") return {...header, current_version: version, on, historical: false, voided: false,
      events: [], withdrawals: [], lines: [{prescription_id, version, position: 1, line: rx.lines[0]}]};
    const {dosage, direction, ...line} = rx.lines[0];
    const lines = [{...line, ...dosage, position: 1, form: direction.form, usage_code: direction.code}];
    return {items: [{...rx, three_layer: {layers: {paper_origin: {present: true, lines},
      registered: {present: true, header, lines}}}}], more: false};
  };
  const reads = () => h.reads.splice(0).filter(([kind]) => kind === route).map(([, p]) => [p.id, p.part || "paper"]);
  const comparison = row => row.querySelector(".rx-med-details");
  let sheet;
  const draw = async () => {
    const state = sheet && h.run("sheetDetailsState")(sheet);
    sheet?.remove();
    sheet = h.model.modules.pharmacy.sheet({label: "最近の処方", prescriptions}, () => h.run("el")("button"));
    document.body.append(sheet);
    if (state) h.run("restoreSheetDetails")(sheet, state);
    // The browser dispatches these after the synchronous restoration, including the initial open.
    for (const row of sheet.querySelectorAll(".rx-record")) {
      if (row.open) row.ontoggle();
      if (comparison(row)?.open) await comparison(row).ontoggle();
    }
    await settle();
    return sheet.querySelectorAll(".rx-record");
  };
  try {
    let [latest, older] = await draw();
    assert.deepEqual([latest.open, older.open], [true, false]);
    assert.ok(latest.querySelector(".rx-three-layer"));
    assert.deepEqual(reads(), [[8, "paper"]]);
    latest.open = false;
    latest.ontoggle();
    older.open = true;
    older.ontoggle();
    comparison(older).open = true;
    await comparison(older).ontoggle();
    await settle();
    assert.deepEqual(reads(), [[7, "paper"], [7, "medication-changes"]]);
    [latest, older] = await draw();
    assert.deepEqual([latest.open, older.open, comparison(older).open], [false, true, true]);
    assert.ok(older.querySelector(".rx-three-layer"));
    assert.ok(comparison(older).querySelector(".rx-med-fields"));
    assert.match(content(comparison(older)), /処方7・第2版/);
    assert.deepEqual(reads(), [[7, "paper"], [7, "medication-changes"]]);
    older.open = false;
    older.ontoggle();
    [latest, older] = await draw();
    assert.deepEqual([latest.open, older.open], [false, false]);
    assert.deepEqual(reads(), [], "a hidden comparison and a closed latest paper row cost no reads");
    latest.open = true;
    latest.ontoggle();
    await settle();
    assert.ok(latest.querySelector(".rx-three-layer"));
    assert.deepEqual(reads(), [[8, "paper"]]);
    const pending = h.run("rxSheetEntry")(prescriptions[0], true);
    sheet.append(pending);
    h.model.actor = 2;
    pending.ontoggle();
    assert.deepEqual(reads(), [], "a queued initial toggle cannot fetch for another operator");
    assert.equal(h.posts.length, 0);
  } finally {sheet?.remove(); h.restore();}
}

async function checkInjectionReview() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const quantity = (amount, meaning) => ({amount, unit: "単位", basis: "potency", meaning});
  const supply = {count: 2, unit: "本", per_unit: quantity("300", "container"), total_quantity: quantity("600", "total")};
  const item = {kind: "injection", status: "confirmed", targets: [{scope: "line", number: 1}], origin: {kind: "manual"},
    value: {route: "subcutaneous", technique: "self_injection", dispensed_units: supply, dose: quantity("10", "single")}};
  const line = rxElectronicLine("合成注射薬", {form: "5", route: "subcutaneous", unit: "本", amount: "2",
    administration: "合成指示", entry: {name: "合成注射用法", code: "3071000000000011", per_day: 1}});
  const record = rxPreviousRecord({lines: [line], rp_numbers: [1], mixes: [], prep_groups: [], instructions: [item]});
  const form = h.run("rxForm")(1, record, () => {});
  document.body.append(form);
  try {
    await settle();
    h.review(() => false);
    h.type(form, "合成訂正", form.querySelector('[name="note"]'));
    await form.onsubmit({preventDefault() {}});
    await settle();
    const fields = h.reviews.at(-1).fields;
    const expected = /交付2本.*1本.*力価 300単位.*交付総量.*力価 600単位.*1回10単位/;
    assert.match(fields.find(([label]) => label === "追加指示1")[1], expected);
    const panel = h.run("rxReadView")(record).querySelector(".rx-history-instructions");
    assert.match(content(panel), /1行目 合成注射薬/);
    assert.match(content(panel), expected);
    assert.equal(h.updated().length, 0);
    const summary = dispensed_units => h.run("rxInstructionSummary")({...item, value: {...item.value, dispensed_units}});
    assert.doesNotMatch(summary({count: 2, unit: "本", per_unit: supply.per_unit}), /交付総量|600単位/);
    assert.doesNotMatch(summary({count: 2, unit: "本", total_quantity: supply.total_quantity}), /1本|300単位/);
    const legacy = {...supply, per_unit: supply.total_quantity};
    assert.doesNotMatch(summary(legacy), /1本あたり/);
    assert.match(summary(legacy), /要確認.*全量.*600単位.*交付総量.*600単位/);
    const historic = {...item, value: {...item.value, dispensed_units: legacy}};
    const prior = h.run("rxReadView")({...record, instructions: [historic]});
    assert.doesNotMatch(content(prior.querySelector(".rx-history-instructions")), /1本あたり/);
    assert.equal(legacy.per_unit.meaning, "total");
  } finally {form.remove(); h.restore();}
}

function checkLegacyIssueHistory() {
  const h = rxWorkspaceHarness();
  try {
    const info = fields => content(h.run("rxEntryInfo")({issued_on: issued, ...fields}));
    const day = h.run("dayLabel")(issued);
    for (const extra of [{}, {dispensed_on: issued}, {issued_on_basis: null, read_source_kind: null}]) {
      const legacy = info({entry_method: "read", ...extra});
      assert.ok(legacy.includes("交付日　" + day + "（由来の記録なし）"));
      assert.match(legacy, /読取元の記録なし/);
      assert.doesNotMatch(legacy, /同日|お薬手帳|処方箋|処方せんQR|訂正|手入力|受付/);
      assert.equal(legacy.includes("調剤日　" + day), Boolean(extra.dispensed_on));
    }
    for (const [method, label] of [["manual", "手入力"], ["copy", "複製"]]) {
      const text = info({entry_method: method, issued_on_basis: "manual"});
      assert.ok(text.includes("交付日　" + day + "（手入力）"));
      assert.ok(text.includes("定期・臨時　未入力 ／ " + label));
      assert.doesNotMatch(text, /調剤日|読取元|受付/);
    }
  } finally {h.restore();}
}

module.exports = [whenPharmacy(collected("checkInjectionReview", checkInjectionReview)),
  whenPharmacy(collected("V5-08 checkSheetPaperReads", checkSheetPaperReads)),
  whenPharmacy(collected("1608 checkIssueHistory", checkIssueHistory)),
  whenPharmacy(collected("1608 checkLegacyIssueHistory", checkLegacyIssueHistory))];
