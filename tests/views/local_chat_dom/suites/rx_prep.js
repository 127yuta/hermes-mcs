"use strict";
const assert = require("node:assert/strict");
const {document, button, settle} = require("../runtime");
const {rxWorkspaceHarness, rxPreviousRecord, rxElectronicLine} = require("../rx_support");
const {whenPharmacy, collected} = require("../registry");

function workspace(h, record) {
  const form = h.run("rxForm")(1, {...record, period_confirmed_at: null}, () => {});
  const grid = form.grid, panel = grid.prepPanel;
  const menu = (index, key) => {
    grid.rows()[index].inputs.drug_name.focus();
    h.press(form, "ContextMenu");
    h.press(form, key);
  };
  const field = name => panel.querySelector('[name="prep_' + name + '"]');
  const members = () => panel.querySelectorAll('[name="prep_member"]');
  const edit = label => grid.legend.querySelectorAll(".rx-prep-edit").find(node => node.textContent.includes(label)).click();
  const click = label => button(panel, label).click();
  const apply = () => click("入力に反映");
  return {form, grid, panel, menu, field, members, edit, click, apply};
}

async function checkPrepEntry() {
  const h = rxWorkspaceHarness();
  try {
    const record = rxPreviousRecord({prep_groups: [], mixes: []});
    for (const line of record.lines) Object.assign(line, {mixing: null, mix_no: null, one_pack: null});
    const {form, grid, panel, menu, field, members, edit, apply, click} = workspace(h, record);
    await settle();
    menu(0, "g");
    assert.equal(document.activeElement, field("kind"));
    h.press(form, "Escape");
    assert.ok(panel.hidden);
    assert.equal(document.activeElement, grid.rows()[0].inputs.drug_name);
    menu(1, " ");
    menu(0, "G");
    assert.ok(members()[0].checked && members()[1].checked);
    h.type(form, "合成包", field("label"));
    const times = panel.querySelectorAll('[name="prep_timing"]');
    times[0].checked = times[2].checked = true;
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.reviews.length, 0);
    assert.match(form.querySelector(".form-problems").querySelector("button").textContent, /入力に反映/);
    apply();
    assert.equal(document.activeElement, grid.rows()[0].inputs.drug_name);
    edit("合成包");
    h.type(form, "合成指示", field("note"));
    apply();
    menu(1, "x");
    field("reason").value = "other";
    apply();
    assert.match(panel.querySelector(".hc-caution").textContent, /補足/);
    h.type(form, "合成理由", field("note"));
    apply();
    assert.equal(grid.collect().lines[1].one_pack, null);
    menu(2, "c");
    members()[1].checked = false;
    apply();
    assert.match(panel.querySelector(".hc-caution").textContent, /2つ以上/);
    members()[0].checked = true;
    apply();
    assert.match(panel.querySelector(".hc-caution").textContent, /同じ剤/);
    members()[0].checked = false;
    members()[3].checked = true;
    h.type(form, "1:2", field("ratio"));
    apply();
    edit("混合1");
    h.type(form, "2:3", field("ratio"));
    apply();
    const issues = h.run("rxProblems")(form, ["prep_groups.1.label", "mixes.1.ratio_text"]);
    assert.ok(issues.some(issue => issue.input.textContent.includes("合成包") && issue.text.includes("20字")));
    assert.ok(issues.some(issue => issue.input.textContent.includes("混合1") && issue.text.includes("40字")));
    await form.onsubmit({preventDefault() {}});
    await settle();
    const sent = h.updated()[0][1].values;
    assert.deepEqual(sent.prep_groups, [{group_no: 1, kind: "one_pack", label: "合成包", timings: ["evening", "morning"],
      note: "合成指示", positions: [1]}]);
    assert.deepEqual(sent.mixes, [{mix_no: 1, rp_no: 2, ratio_text: "2:3", note: ""}]);
    assert.equal(sent.lines[0].one_pack, true);
    assert.equal(sent.lines[1].pack_exclusion_note, "合成理由");
    assert.equal(sent.lines[1].pack_exclusion, "other");
    assert.ok(sent.lines.slice(2).every(line => line.mixing && line.mix_no === 1));
    assert.equal(JSON.stringify(grid.collect().prep_groups), JSON.stringify(sent.prep_groups));
    edit("包外");
    click("包外を解除");
    assert.equal(grid.collect().lines[1].pack_exclusion_note, "");
    edit("混合1");
    click("混合を解除");
    assert.ok(grid.collect().lines.every(line => line.mix_no === null && line.mixing === null));
    edit("合成包");
    click("まとめを外す");
    assert.equal(grid.collect().lines[0].one_pack, null);
  } finally {h.restore();}
}

async function checkPrepUndoAndSupplement() {
  const h = rxWorkspaceHarness();
  try {
    for (const [index, label, remove] of [[0, "包A", "まとめを外す"], [2, "混合", "混合を解除"]]) {
      const {grid, edit, click} = workspace(h, rxPreviousRecord());
      await settle();
      grid.removeRow(grid.rows()[index]);
      grid.undo();
      assert.equal(grid.rows().length, 4);
      grid.removeRow(grid.rows()[index]);
      edit(label);
      click(remove);
      grid.undo();
      assert.equal(grid.rows().length, 3, "a removed row cannot restore obsolete instructions");
      assert.ok(grid.collect().lines.every(line => index ? !line.mixing && !line.mix_no : !line.one_pack));
    }
    const numbered = workspace(h, rxPreviousRecord({prep_groups: [
      {group_no: 1, kind: "one_pack", positions: [1], timings: [], label: "", note: ""},
      {group_no: 2, kind: "one_pack", positions: [2], timings: [], label: "", note: ""},
    ]})).grid;
    await settle();
    numbered.removeRow(numbered.rows()[0]);
    assert.equal(numbered.collect().prep_groups[0].group_no, 1);
    assert.equal(numbered.prepTarget("prep_groups", 1).textContent, "一包化1");
    numbered.undo();
    assert.equal(numbered.prepTarget("prep_groups", 2).textContent, "一包化2");
    const single = rxElectronicLine("合成錠", {supplements: [{kind: "2", text: "一包化"}]});
    const {grid, panel, menu, field, apply} = workspace(h, rxPreviousRecord({lines: [single], rp_numbers: [1], prep_groups: [], mixes: []}));
    await settle();
    menu(0, "X");
    field("reason").value = "light";
    apply();
    assert.match(panel.querySelector(".hc-caution").textContent, /用法の補足/);
    assert.equal(grid.collect().lines[0].pack_exclusion, "");
    grid.removeRow(grid.rows()[0]);
    apply();
    assert.match(panel.querySelector(".hc-caution").textContent, /並びが変わりました/);
  } finally {h.restore();}
}

module.exports = [
  whenPharmacy(collected("1426 checkPrepEntry", checkPrepEntry)),
  whenPharmacy(collected("1426 checkPrepUndoAndSupplement", checkPrepUndoAndSupplement)),
];
