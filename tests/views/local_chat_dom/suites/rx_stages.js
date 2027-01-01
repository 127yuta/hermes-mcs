"use strict";
const assert = require("node:assert/strict");
const {button, content, document, settle, StubEvent} = require("../runtime");
const {rxWorkspaceHarness, rxPreviousRecord, rxReviewLinks, rxOutlookEditor, rxElectronicLine} = require("../rx_support");
const {whenPharmacy, collected} = require("../registry");

function checkStage(form, key, index) {
  assert.equal(form.dataset.stage, key);
  const tabs = form.querySelector(".rx-tabs").querySelector(".tabs");
  const panels = form.querySelector(".rx-tabs").querySelectorAll(".tabbed-panel");
  assert.equal(tabs.children.length, 3);
  assert.deepEqual([...tabs.children].map(content), ["受付・処方元", "処方内容", "差分・確認"]);
  for (const [i, tab] of [...tabs.children].entries()) {
    assert.equal(tab.type, "button");
    assert.equal(tab.getAttribute("aria-selected"), String(i === index));
    assert.equal(tab.getAttribute("aria-controls"), panels[i].id);
    assert.equal(panels[i].hidden, i !== index);
    assert.equal(panels[i].getAttribute("aria-labelledby"), tab.id);
  }
  assert.equal(form.querySelector(".rx-table-tools").hidden, key !== "lines");
  const context = form.querySelector(".rx-context");
  assert.ok(context.querySelector(".rx-person") && context.querySelector(".rx-allergies"));
  assert.ok(context.querySelector('[name="issued_on"]'));
  return tabs;
}

async function checkPrescriptionStages() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, null, () => assert.fail("moving a tab cannot save"));
    await settle();
    const tabs = checkStage(form, "reception", 0);
    const first = tabs.children[0], drug = form.grid.rows()[0].inputs.drug_name;
    const institution = form.querySelector('[name="institution"]');
    h.type(form, "合成医院", institution);
    tabs.onkeydown({key: "ArrowRight", target: first, preventDefault() {}});
    assert.equal(document.activeElement, tabs.children[1]);
    assert.equal(form.dataset.stage, "reception", "arrow moves focus until activation");
    document.activeElement.click();
    checkStage(form, "lines", 1);
    tabs.children[0].click();
    button(form, "処方内容へ").click();
    assert.equal(document.activeElement, drug);
    const amount = form.grid.rows()[0].inputs.amount;
    amount.focus();
    amount.dispatchEvent(new StubEvent("focusin", {bubbles: true}));
    h.type(form, "0.5", amount);
    tabs.children[2].click();
    checkStage(form, "review", 2);
    button(form, "入力に戻る").click();
    checkStage(form, "lines", 1);
    assert.equal(document.activeElement, amount);
    assert.equal(form.grid.rows()[0].inputs.amount, amount);
    assert.equal(amount.value, "0.5");
    assert.equal(institution.value, "合成医院");
    assert.equal(form.dataset.unsaved, "true");
    assert.equal(h.posts.length, 0);
    assert.equal(h.reviews.length, 0);
  } finally {h.restore();}
}

async function checkCorrectionStages() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, rxPreviousRecord(), () => assert.fail("invalid edit cannot save"));
    await settle();
    // In this DOM stub, assigning className does not populate classList.
    for (const panel of form.querySelectorAll(".tabbed-panel")) panel.classList.add("tabbed-panel");
    const tabs = checkStage(form, "lines", 1);
    const data = JSON.stringify(form.grid.collect());
    const summary = form.querySelector(".rx-entry-summary"), requests = h.posts.length;
    tabs.children[2].click();
    tabs.children[0].click();
    checkStage(form, "reception", 0);
    assert.equal(JSON.stringify(form.grid.collect()), data);
    assert.ok(form.querySelector(".rx-entry-summary") === summary);
    assert.equal(h.posts.length, requests);
    const amount = form.grid.rows()[0].inputs.amount;
    h.type(form, "", amount);
    form.querySelector('[data-rx-view="dose"]').click();
    assert.equal(form.querySelector(".rx-view-body").hidden, false);
    tabs.children[2].click();
    await form.onsubmit({preventDefault() {}});
    const error = form.querySelector(".form-problems").querySelector("button");
    assert.ok(error);
    error.click();
    assert.equal(document.activeElement, amount);
    assert.equal(form.querySelector(".rx-view-body").hidden, true);
    checkStage(form, "lines", 1);
    assert.equal(h.updated().length, 0);
    assert.equal(h.reviews.length, 0);
  } finally {h.restore();}
}

async function checkDoseReviewReturn() {
  for (const changedActor of [false, true]) {
    const h = rxWorkspaceHarness({pharmacist: true});
    try {
      const form = h.run("rxForm")(1, rxPreviousRecord(), () => assert.fail("no save"));
      document.body.append(form);
      await settle();
      h.type(form, "合成の訂正", form.querySelector('[name="note"]'));
      form.querySelector('[data-rx-view="prep"]').click();
      const expected = form.grid.rows()[1].inputs.drug_name;
      h.review(options => {
        const panel = options.controls.find(c => c.className === "rx-dose-table");
        panel.open = true;
        panel.ontoggle();
        panel.querySelector('[data-rx-view="prep"]').click();
        panel.querySelectorAll(".rx-view-drug").find(b => content(b).includes("2行目")).click();
        if (changedActor) h.model.actor = 2;
        return null;
      });
      await form.onsubmit({preventDefault() {}});
      await settle();
      assert.equal(h.reviews.length, 1);
      assert.equal(h.updated().length, 0);
      if (changedActor) assert.notEqual(document.activeElement, expected);
      else {
        assert.equal(document.activeElement, expected);
        assert.equal(form.querySelector(".rx-view-body").hidden, true);
        h.type(form, "修正したコメント", form.grid.rows()[1].more.comment);
        let returning;
        h.review(options => {
          returning = rxReviewLinks(options).filter(link => link.dataset.reviewReturn);
          return null;
        });
        await form.onsubmit({preventDefault() {}});
        assert.equal(returning.length, 1);
        assert.ok(returning[0].textContent.includes(expected.value));
        assert.equal(h.updated().length, 0);
      }
    } finally {h.restore();}
  }
}

async function checkOutsideDraftLeaveReview() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, rxPreviousRecord(), () => assert.fail("no save"));
    document.body.append(form);
    await settle();
    const grid = form.grid;
    assert.equal(form.leaveReview(), null);
    const addInstruction = row => {
      grid.openInstruction("schedule", row, null);
      const editor = grid.instructionPanel.querySelector(".rx-instruction-editor");
      const state = editor.querySelector('[name="ix_status"]');
      state.value = "unknown";
      state.onchange?.();
      button(editor, "指示を反映").click();
      assert.ok(editor.hidden, content(editor));
    };
    addInstruction(grid.rows()[0]);
    assert.equal(form.leaveReview().summary, "追加指示1項目");
    assert.match(content(form.draftSavedNote), /一時保存の対象外　追加指示1項目/);
    let left = false;
    h.review(() => false);
    await h.run("leaveEditors")(form, () => {left = true;});
    assert.equal(left, false);
    assert.equal(grid.instructionInput?.rxItem, grid.instructions[0]);
    button(grid.instructionPanel, "やめる").click();

    addInstruction(grid.rows()[1]);
    assert.equal(form.leaveReview().summary, "追加指示2項目");
    h.review(() => false);
    await h.run("leaveEditors")(form, () => {left = true;});
    assert.equal(left, false);
    assert.equal(document.activeElement, form.querySelector(".rx-person"));
    let offered = 0;
    h.review(options => {
      const choices = options.controls.flatMap(node => [...node.querySelectorAll(".rx-leave-review-choice")]);
      assert.equal(choices.length, 2);
      offered = options.controls.filter(node => String(node.className || "").includes("rx-leave-review-summary") &&
        node.textContent.includes("一時保存の対象外　追加指示2項目")).length;
      choices[1].click();
      return false;
    });
    await h.run("leaveEditors")(form, () => {left = true;});
    assert.equal(left, false);
    assert.equal(offered, 1);
    assert.equal(grid.instructionInput?.rxItem, grid.instructions[1]);
    button(grid.instructionPanel, "やめる").click();

    grid.instructionTarget(2).click();
    button(grid.instructionPanel, "この指示を外す").click();
    assert.equal(form.leaveReview().summary, "追加指示1項目");
    grid.instructionTarget(1).click();
    button(grid.instructionPanel, "この指示を外す").click();
    assert.equal(form.leaveReview(), null);
    assert.doesNotMatch(content(form.draftSavedNote), /一時保存の対象外/);
  } finally {h.restore();}
}

async function checkOnetimeLeaveReview() {
  const h = rxWorkspaceHarness();
  try {
    const {form, grid, toggle} = await rxOutlookEditor(h);
    document.body.append(form);
    toggle();
    const review = form.leaveReview();
    assert.equal(review.summary, "「今回だけ」1項目");
    let left = false;
    h.review(() => false);
    await h.run("leaveEditors")(form, () => {left = true;});
    assert.equal(left, false);
    const active = document.activeElement;
    assert.equal(active.getAttribute("aria-pressed"), "true");
    assert.match(active.getAttribute("aria-label"), /今回だけ/);
    assert.ok(grid.legend.contains(active));
  } finally {h.restore();}
}

async function checkRemovedInstructionLeaveTarget() {
  const h = rxWorkspaceHarness();
  try {
    const record = rxPreviousRecord({instructions: [{kind: "schedule", status: "confirmed", origin: {kind: "manual"},
      targets: [{scope: "line", number: 1}], value: {pattern: "specific_dates", dates: ["2026-12-21"]}}]});
    const form = h.run("rxForm")(1, record, () => assert.fail("no save"));
    document.body.append(form);
    await settle();
    const grid = form.grid;
    assert.equal(form.leaveReview(), null);
    grid.instructionTarget(1).click();
    const editor = grid.instructionPanel.querySelector(".rx-instruction-editor");
    const state = editor.querySelector('[name="ix_status"]');
    state.value = "unknown";
    state.onchange?.();
    button(editor, "指示を反映").click();
    assert.equal(form.leaveReview().summary, "追加指示1項目");
    grid.instructionTarget(1).click();
    button(grid.instructionPanel, "この指示を外す").click();
    const review = form.leaveReview();
    assert.equal(review.summary, "追加指示1項目");
    assert.match(content(review.controls[1]), /対象は外されています/);
    let left = false;
    h.review(() => false);
    await h.run("leaveEditors")(form, () => {left = true;});
    assert.equal(left, false);
    assert.equal(document.activeElement, form.querySelector(".rx-person"));
  } finally {h.restore();}
}


async function checkLastInstructionLeaveTarget() {
  const h = rxWorkspaceHarness();
  try {
    const lines = Array.from({length: 60}, (_, i) => rxElectronicLine(`合成錠${i + 1}`,
      {drug_code: String(690010000 + i), timings: ["morning"]}));
    const record = rxPreviousRecord({lines, rp_numbers: lines.map(() => 1), prep_groups: [], mixes: []});
    const form = h.run("rxForm")(1, record, () => assert.fail("no save"));
    document.body.append(form);
    await settle();
    const grid = form.grid, row = grid.rows()[59];
    grid.openInstruction("schedule", row, null);
    const editor = grid.instructionPanel.querySelector(".rx-instruction-editor");
    const state = editor.querySelector('[name="ix_status"]');
    state.value = "unknown";
    state.onchange?.();
    button(editor, "指示を反映").click();
    assert.equal(form.leaveReview().summary, "追加指示1項目");
    let left = false;
    h.review(() => false);
    await h.run("leaveEditors")(form, () => {left = true;});
    assert.equal(left, false);
    assert.equal(grid.instructionInput?.rxItem, grid.instructions[0]);
    assert.equal(grid.instructionInput?.rxTargets().length, 1);
    assert.equal(grid.instructionInput?.rxTargets()[0].dataset.key, row.dataset.key);
  } finally {h.restore();}
}


async function checkCopiedInstructionCountsBeforeFirstSave() {
  const h = rxWorkspaceHarness();
  try {
    const record = rxPreviousRecord({prescription_id: null, version: null, instructions: [
      {kind: "schedule", status: "unknown", origin: {kind: "manual"}, targets: [{scope: "line", number: 2}], timings: ["morning"]},
    ]});
    const form = h.run("rxForm")(1, record, () => {});
    document.body.append(form);
    await settle();
    assert.equal(form.leaveReview().summary, "追加指示1項目");
  } finally {h.restore();}
}

module.exports = [checkPrescriptionStages, checkCorrectionStages, checkDoseReviewReturn, checkOutsideDraftLeaveReview, checkOnetimeLeaveReview, checkRemovedInstructionLeaveTarget, checkLastInstructionLeaveTarget, checkCopiedInstructionCountsBeforeFirstSave].map(check => whenPharmacy(collected(check.name, check)));
module.exports.push(whenPharmacy(collected("1790 照会回答の変更後も別の薬の未反映の指示へ戻る", require("../rx_split_return"))));
