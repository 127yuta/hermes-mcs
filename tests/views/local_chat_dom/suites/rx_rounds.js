"use strict";
const assert = require("node:assert/strict");
const {document, sandbox, content, button, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxWorkspaceHarness} = require("../rx_support");
const route = "hc/pharmacy/intervention-rounds";
const anchor = {patient_id: 1, inquiry_id: 9, inquiry_version: 2, version: 1};
const use = {...anchor, outcome_id: 6, observed_at: "2026-11-30T20:00", drug_name: "合成薬A"};
const sample = {...anchor, revision: 0, history_version: 1, uses: [use], assessments: [], items: []};
async function explicitRound() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const view = sandbox.interventionRounds(anchor, () => true);
  document.body.append(view);
  try {
    h.answers[route] = sample;
    assert.deepEqual(h.reads, []);
    view.open = true;
    await view.ontoggle();
    button(view, "介入回を記録").click();
    await settle();
    const form = view.querySelector("form");
    const input = key => form.querySelector('[name="' + key + '"]');
    input("effective_on").value = "2026-11-30";
    input("state").value = "partial";
    input("purpose").value = "合成の支援";
    assert.equal(input("by_1").checked, false);
    await form.onsubmit({preventDefault() {}});
    assert.match(content(form), /担当した薬剤師/);
    assert.deepEqual(h.posts, []);
    input("by_1").checked = true;
    input("use_6").checked = true;
    h.writes["pharmacy/round.record"] = () => ({ok: true, data: {record: {...anchor, round_id: 5, actor: 1}}});
    await form.onsubmit({preventDefault() {}});
    await settle();
    const [path, body] = h.posts[0];
    assert.equal(path, "api/hc/pharmacy/round.record");
    assert.equal(body.values.state, "partial");
    assert.equal(body.values.use_ids.join(), "6");
    assert.equal(body.values.performers.join(), "1");
    assert.equal(body.history_version, 1);
    assert.equal(body.expected_version, 0);
  } finally {view.remove(); h.restore();}
}
module.exports = [whenPharmacy(collected("1598 no implicit performer or dose", explicitRound))];
