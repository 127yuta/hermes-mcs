"use strict";
const assert = require("node:assert/strict");
const {button, content, document, settle, StubEvent} = require("../runtime");
const {rxWorkspaceHarness, rxPreviousRecord, rxReviewLinks} = require("../rx_support");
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

module.exports = [checkPrescriptionStages, checkCorrectionStages, checkDoseReviewReturn].map(check => whenPharmacy(collected(check.name, check)));
module.exports.push(whenPharmacy(collected("1790 照会回答の変更後も別の薬の未反映の指示へ戻る", require("../rx_split_return"))));
