"use strict";
const assert = require("node:assert/strict");
const {content, settle} = require("../runtime");
const {rxWorkspaceHarness, rxPreviousRecord} = require("../rx_support");
const {whenPharmacy, collected} = require("../registry");

const issued = "2026-12-17", dispensed = "2026-12-18";
const book = {entry_method: "read", read_source_kind: "techo", read_source_version: "08", dispensed_on: dispensed};
const paper = {entry_method: "read", read_source_kind: "rx", read_source_version: "11", dispensed_on: null};

async function checkIssueHistory() {
  const h = rxWorkspaceHarness();
  try {
    const day = h.run("dayLabel");
    const rate = {amount: "0.25", numerator_unit: "mg", per_kg: true, time_unit: "hour"};
    const summary = h.run("rxSummary")(rxPreviousRecord({instructions: [
      {kind: "continuous_infusion", status: "confirmed", value: {rate}},
      {kind: "narcotic_pca", status: "confirmed", value: {basal_rate: {...rate, time_unit: "minute"}}},
      {kind: "continuous_infusion", status: "confirmed", value: {rate: {...rate, per_kg: false}}},
      {kind: "processing", status: "confirmed", value: {method: "crush", confirmation: {status: "confirmed"}}},
      {kind: "packing", status: "unknown", value: {}},
    ]}));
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
      assert.ok(info.includes("定期 ／ 読み取り（お薬手帳）"));
    }
    for (const [basis, label] of [["rx_51", "処方箋のコード"], ["corrected", "訂正"]]) {
      const info = await read({...paper, issued_on_basis: basis});
      assert.ok(info.includes("交付日　" + day(issued) + "（" + label + "）"));
      assert.ok(info.includes("定期 ／ 読み取り（処方箋）"));
      assert.doesNotMatch(info.join(" "), /調剤日/);
    }
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {h.restore();}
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
      assert.doesNotMatch(legacy, /同日|お薬手帳|処方箋|訂正|手入力|受付/);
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

module.exports = [whenPharmacy(collected("1608 checkIssueHistory", checkIssueHistory)),
  whenPharmacy(collected("1608 checkLegacyIssueHistory", checkLegacyIssueHistory))];
