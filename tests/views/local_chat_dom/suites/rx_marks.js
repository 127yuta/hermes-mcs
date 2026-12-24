"use strict";
const assert = require("node:assert/strict");
const {content, settle} = require("../runtime");
const {rxWorkspaceHarness, rxPreviousRecord, rxChecked} = require("../rx_support");
const {whenPharmacy, collected} = require("../registry");

async function checkRxMarks() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, rxPreviousRecord(), () => {});
    await settle();
    const grid = form.grid, [first, second] = grid.rows();
    const field = {key: "days", label: "日数", before: "14", after: "28"};
    const marks = {lines: [{position: 1, state: "changed", fields: [field]}, {position: 2, state: "uncertain", fields: []}],
      missing: [{position: 3, state: "missing", text: "今回の処方に記載なし 合成錠"}],
      groups: [{number: 1, positions: [1], state: "added", fields: []}], mixes: []};
    h.writes["pharmacy/prescription.preview"] = sent => rxChecked(sent, {previous: {issued_on: "2026-11-01"}, marks, differences: ["合成差分"]});
    const amount = first.more.comment;
    h.type(form, "2", amount);
    h.flush(); await settle();
    assert.match(content(grid.rps()[0].querySelector(".rx-days")), /変更 日数 14 → 28/);
    assert.match(content(second.querySelector(".rx-c-name")), /対応未確定/);
    assert.match(content(grid.legend), /追加/);
    assert.match(content(first.parts.prep), /追加/);
    assert.match(content(grid.missing), /記載なし/);
    h.type(form, "1", amount);
    assert.equal(form.querySelectorAll(".rx-diff").length, 0);
    h.writes["pharmacy/prescription.preview"] = sent => rxChecked(sent);
    h.flush(); await settle();
    assert.equal(form.querySelectorAll(".rx-diff").length, 0);
    assert.doesNotMatch(content(form.querySelector(".rx-outlook")), /変更なし/);
  } finally {h.restore();}
}
module.exports = [whenPharmacy(collected("1423 checkRxMarks", checkRxMarks))];
