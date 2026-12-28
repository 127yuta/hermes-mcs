"use strict";
const assert = require("node:assert/strict");
const {content, settle, button} = require("../runtime");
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

    // An instruction-only difference stays on its own drug, as well as in the single review panel.
    const box = grid.instructionComparisonBox;
    const earlier = {issued_on: "2026-11-01"};
    const loneChange = {kind: "schedule", status: "different", changed_axes: ["quantity"],
      current_positions: [2], previous_positions: [1], uncomparable_axes: []};
    const missing = {kind: "processing", status: "uncomparable", changed_axes: [], uncomparable_axes: ["confirmation"],
      previous_positions: [3], current_positions: []};
    h.writes["pharmacy/prescription.preview"] = sent => rxChecked(sent, {previous: earlier,
      marks: {lines: [], missing: [], groups: [], mixes: []}, differences: [],
      instruction_comparison: {status: "different", items: [loneChange, missing]}});
    h.type(form, "合成の変更", amount);
    h.flush(); await settle();
    assert.doesNotMatch(content(form.querySelector(".rx-outlook")), /変更なし/);
    assert.match(content(box), /服用スケジュール（数量）/);
    assert.match(content(box), /前回1行目 → 今回2行目/);
    assert.doesNotMatch(content(first.querySelector(".rx-c-name")), /数量/);
    assert.match(content(second.querySelector(".rx-c-name")), /変更あり（数量）/);
    assert.match(content(grid.missing), /加工.*要確認.*薬剤師確認/);
    const comparison = form.querySelector(".rx-comparison");
    assert.equal(comparison.parentNode, form.querySelector(".rx-lines").parentNode);
    button(form, "差分・確認").click();
    assert.equal(comparison.parentNode, form.querySelector(".rx-rail"));
    assert.equal(form.querySelectorAll(".rx-comparison").length, 1);
    button(form, "処方内容").click();
    assert.equal(comparison.parentNode, form.querySelector(".rx-lines").parentNode);
    loneChange.uncomparable_axes.push("per_day");
    h.type(form, "併存", amount);
    h.flush(); await settle();
    assert.match(content(box), /数量、要確認 1日の回数/);
    assert.match(content(second.querySelector(".rx-c-name")), /変更あり（数量、要確認 1日の回数）/);
    const issued = form.querySelector('[name="issued_on"]');
    h.type(form, "", issued);
    h.flush(); await settle();
    assert.ok(box.hidden);
    assert.doesNotMatch(content(form.querySelector(".rx-outlook")), /11\/01|変更なし/);
    h.type(form, "次の入力", amount);
    assert.ok(box.hidden);
    assert.equal(content(box), "");
    assert.equal(form.querySelectorAll(".rx-diff").length, 0);
    assert.equal(h.created().length, 0);
  } finally {h.restore();}
}
module.exports = [whenPharmacy(collected("1423 checkRxMarks", checkRxMarks))];
