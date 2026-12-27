"use strict";
const assert = require("node:assert/strict");
const {document, sandbox, content, button, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxWorkspaceHarness} = require("../rx_support");

const route = "hc/pharmacy/wishes";
const fact = {patient_id: 1, version: 1, fact_id: 9, subject: "patient", speaker: "family",
  speaker_name: "合成家族甲", quote: "本人が自分でできると言っていた", certainty: "reported", source_kind: "memo",
  source_id: 6, source_version: 1, visit_id: 3, purposes: ["profile", "plan", "doctor"]};

async function checkWishSources() {
  const h = rxWorkspaceHarness({pharmacist: true}), view = sandbox.pharmacyWishes(1, () => true);
  document.body.append(view);
  try {
    h.answers[route] = {patient_id: 1, revision: 8, items: [{...fact, response: "stated", wish_id: 8, active: true,
      fact_version: 1, author: "合成職員", created_at: 1767800000, sharing: "unknown", purposes: ["profile"]}]};
    const panel = view.querySelector("details");
    assert.deepEqual(h.reads, []);
    panel.open = true;
    await panel.ontoggle();
    assert.match(content(panel), /合成家族甲/);
    assert.match(content(panel), /本人に再確認が必要/);
    assert.doesNotMatch(content(panel), /本人から直接聴取/);
    let finish;
    h.answers[route] = () => new Promise(resolve => {finish = resolve;});
    const pending = panel.ontoggle();
    h.model.actor = 2;
    panel.refreshActor();
    finish({patient_id: 1, revision: 8, items: [fact]});
    await pending;
    assert.doesNotMatch(content(view), /合成家族甲/);
    assert.deepEqual(h.posts, []);
  } finally {view.remove(); h.restore();}
}

async function wishSelection() {
  const h = rxWorkspaceHarness({pharmacist: true}), view = sandbox.pharmacyWishes(1, () => true);
  document.body.append(view);
  try {
    h.answers[route] = p => ({patient_id: 1, revision: 0, items: p.select ? [fact] : []});
    const panel = view.querySelector("details");
    panel.open = true;
    await panel.ontoggle();
    button(panel, "希望を記録").click();
    await settle();
    const form = panel.querySelector("form");
    for (const [key, value] of Object.entries({response: "stated", fact: "9", sharing: "internal"})) {
      const input = form.querySelector('[name="' + key + '"]');
      input.value = value;
      input.dispatchEvent(new sandbox.Event("change", {bubbles: true}));
    }
    const external = form.querySelector('[name="doctor"]');
    assert.equal(external.parentNode.hidden, true);
    form.querySelector('[name="plan"]').checked = true;
    h.writes["pharmacy/wish.record"] = () => ({ok: true, data: {record: {actor: 1, patient_id: 1, wish_id: 21, version: 1}}});
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.posts.length, 1);
    const [path, body] = h.posts[0];
    assert.equal(path, "api/hc/pharmacy/wish.record");
    assert.equal(body.values.fact_id, 9);
    assert.equal(body.values.fact_version, 1);
    assert.deepEqual([...body.values.purposes], ["plan"]);
    assert.equal(body.values.quote, undefined);
    assert.equal(body.values.speaker, undefined);
  } finally {view.remove(); h.restore();}
}

module.exports = [whenPharmacy(collected("1594 wish sources invalidate on actor change", checkWishSources)),
  whenPharmacy(collected("1594 selection cannot broaden permissions", wishSelection))];
