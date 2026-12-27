"use strict";
const assert = require("node:assert/strict");
const {document, sandbox, content, button, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxWorkspaceHarness} = require("../rx_support");

const route = "hc/pharmacy/change-reasons";
const selected = {prescription_id: 2, version: 3, position: 1, issued_on: "2026-10-03", institution: "合成医院",
  line: {drug_name: "合成薬10mg", dose: "1錠", usage: "朝", days: 7}};
const past = {...selected, version: 1, line: {...selected.line, drug_name: "合成薬5mg"}};
const old = {reason_id: 1, version: 1, prescription_version: 1, reason_kind: "explicit", change_kind: "start",
  confirmation: "confirmed", pair: {before: null, after: past}, state: "historical", speaker: "合成医師", stated_on: "2026-10-02",
  source_field: "answer", source_quote: "合成の理由", cause_id: 4, target_version: 2, recorder: "合成薬剤師", created_at: 1796000000};
const data = {patient_id: 1, prescription_id: 2, version: 3, current_version: 3, selected, items: [], head: 1,
  earlier: true, choices: [], sources: [{cause_id: 4, version: 2, inquiry_id: 3, answered_at: "2026-10-02T10:10",
    fields: {answer: "合成の理由で開始"}}], observations: [{kind: "use", result: "used", source_kind: "reported", informant: "合成家族"}]};
async function open(panel) {panel.open = true; await panel.ontoggle();}

async function pastReason() {
  const h = rxWorkspaceHarness({pharmacist: true}), panel = sandbox.rxChangeReasons(1, 2, 3, 1);
  document.body.append(panel);
  try {
    h.answers[route] = params => params.position ? data : {...data, items: [old], current_lines: [selected],
      past_observations: [{...data.observations[0], prescription_version: 1, position: 1, drug_name: "合成薬5mg", evidence: "当時の伝聞"}]};
    assert.deepEqual(h.reads, []);
    await open(panel);
    assert.match(content(panel), /理由は見つかりません.*回答日時.*実施の記載.*合成家族/s);
    assert.doesNotMatch(content(panel), /合成の理由|合成薬5mg/);
    await open(panel.querySelector("details"));
    assert.match(content(panel), /当時の変更理由.*合成医師.*合成薬5mg.*合成の理由で開始.*現在の処方.*合成薬10mg/s);
    assert.match(content(panel), /旧版の実施確認と再評価.*第1版・1行目.*合成薬5mg.*当時の伝聞/s);
    assert.equal(h.reads.length, 2);
    assert.deepEqual(h.posts, []);
  } finally {panel.remove(); h.restore();}
}

async function editReason() {
  const h = rxWorkspaceHarness({pharmacist: true}), panel = sandbox.rxChangeReasons(1, 2, 3, 1);
  document.body.append(panel);
  try {
    h.answers[route] = {...data, choices: [1, 2].map(version => ({...past, ...past.line, version}))};
    await open(panel);
    button(panel, "変更理由を追加").click();
    await settle();
    const form = panel.querySelector("form");
    const fill = (key, value) => {form.querySelector('[name="' + key + '"]').value = value;};
    const submit = () => form.onsubmit({preventDefault() {}});
    for (const [key, value] of Object.entries({change_kind: "start", reason_kind: "explicit", confirmation: "pending",
      basis: "4:answer", source_quote: "推測", speaker: "合成医師", stated_on: "2026-10-02"})) fill(key, value);
    await submit();
    assert.deepEqual(h.reviews, []);
    fill("source_quote", "合成の理由");
    fill("change_kind", "decrease");
    fill("previous", "2:1:1");
    h.review(() => {h.model.actor = 2; return true;});
    await submit();
    assert.equal(h.reviews.length, 1);
    assert.match(Object.fromEntries(h.reviews[0].fields)["変更前"], /処方2・第1版/);
    assert.deepEqual(h.posts, []);
  } finally {panel.remove(); h.restore();}
}

module.exports = [
  whenPharmacy(collected("1596 exact prior line, observation and quote", pastReason)),
  whenPharmacy(collected("1596 original wording and pharmacist handoff", editReason)),
];
