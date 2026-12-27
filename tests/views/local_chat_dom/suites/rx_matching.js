"use strict";
// The chart and operator can change while a post or a save confirmation is open.
const assert = require("node:assert/strict");
const {document, sandbox, content, button, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxWorkspaceHarness} = require("../rx_support");

const route = "hc/pharmacy/matching";
const row = {patient_id: 1, inquiry_id: 5, version: 2, kind: "inquiry", category: "other",
  content: "合成の照会", channel: "ict", status: "sent", sent_at: "2026-02-03T10:00", to_whom: "合成医師"};
const origin = {at: row.sent_at, by: "合成薬局", text: "合成薬Ａの照会", key: "r"};
const item = {key: "a".repeat(64), kind: "answer", at: "2026-02-03T10:12", by: "合成医師", text: "合成薬Ａを減量しました。",
  answered_at: "2026-02-03T10:12", answer_source: "MCS 投稿 12（合成医師）"};
const linked = {patient_id: 1, inquiry_id: 5, version: 2, state: "ok", days: 1, origin, choices: [origin],
  items: [{at: row.sent_at, by: "合成看護師", text: "承知しました。", kind: "receipt"}, item]};
const pick = "回答欄に日時と根拠を入れる";

async function replyForm() {
  const h = rxWorkspaceHarness({pharmacist: true}), root = sandbox.inquiryEntry(row, () => {});
  document.body.append(root);
  try {
    const panel = root.querySelector(".review-evidence");
    h.answers[route] = params => params.key ? {patient_id: 1, inquiry_id: 5, item} : linked;
    assert.deepEqual(h.reads, []);
    panel.open = true;
    await panel.ontoggle();
    assert.match(content(panel), /受け取りの記載あり.*回答の候補/s);
    assert.equal(panel.querySelectorAll("button").filter(b => content(b) === pick).length, 1);
    button(panel, pick).click();
    await settle();
    const form = panel.querySelector("form");
    for (const key of ["answered_at", "answer_source"]) {
      const input = form.querySelector('[name="' + key + '"]');
      assert.equal(input.readOnly, true);
      assert.equal(input.value, item[key]);
    }
    const answer = form.querySelector('[name="answer"]');
    assert.equal(answer.value, "");
    await form.onsubmit({preventDefault() {}});
    assert.deepEqual(h.reviews, []);
    assert.deepEqual(h.posts, []);
    answer.value = "合成の要点";
    h.review(() => {h.model.patient = 2; return true;});
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.reviews.length, 1);
    assert.deepEqual(h.posts, []);
    h.model.patient = 1;
    h.review(() => {h.model.actor = 2; return true;});
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.reviews.length, 2);
    assert.deepEqual(h.posts, []);
    panel.refreshActor();
    assert.doesNotMatch(content(panel), /合成の要点|合成薬Ａを減量/);
  } finally {root.remove(); h.restore();}
}

async function matchingDelayedResult() {
  const h = rxWorkspaceHarness({pharmacist: true}), root = document.createElement("div");
  document.body.append(root);
  try {
    const panel = sandbox.rxMentionReview(1);
    root.append(panel);
    assert.deepEqual(h.reads, []);
    let release;
    h.answers[route] = () => new Promise(resolve => {release = resolve;});
    panel.open = true;
    const pending = panel.ontoggle();
    h.model.scope = "mine";
    release({patient_id: 1, latest: {issued_on: "2026-02-03"}, items: [
      {name: "合成薬Ｂ", reason: "stop", matches: [], decision: "other"}]});
    await pending;
    assert.doesNotMatch(content(panel), /合成薬Ｂ/);
    h.model.scope = "all";
    h.answers[route] = {patient_id: 1, state: "missing", items: []};
    await panel.ontoggle();
    assert.doesNotMatch(content(panel), /合成薬Ｂ/);
    const saved = sandbox.inquiryReplyEvidence({...row, version: 3});
    root.append(saved);
    h.answers[route] = {patient_id: 1, inquiry_id: 5, version: 3, state: "ok", item};
    saved.open = true;
    await saved.ontoggle();
    assert.match(content(saved), /合成薬Ａを減量/);
    h.answers[route] = {patient_id: 1, inquiry_id: 5, version: 3, state: "changed"};
    await saved.ontoggle();
    assert.match(content(saved), /照合できません/);
    assert.doesNotMatch(content(saved), /合成薬Ａを減量/);
    assert.deepEqual(h.posts, []);
  } finally {root.remove(); h.restore();}
}

module.exports = [
  whenPharmacy(collected("717 reply source and chart guard", replyForm)),
  whenPharmacy(collected("715 717 stale medication and reply evidence", matchingDelayedResult)),
];
