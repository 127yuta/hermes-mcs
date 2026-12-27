"use strict";
const assert = require("node:assert/strict");
const {document, sandbox, content, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxWorkspaceHarness} = require("../rx_support");
const route = "hc/pharmacy/problem-candidates";
const source = {kind: "post", source_id: 1, row_key: 11, source_version: "original:1"};
const item = {key: "1".repeat(64), version: 0, source, reasons: ["同じ患者"], excerpt: "朝食は3割"};
const sample = {patient_id: 1, problem_id: 6, problem_version: 3, items: [item, {...item, key: "2".repeat(64),
  excerpt: "昼食は8割", held: true, version: 1}], state: "ok"};
async function chooseReference() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const view = sandbox.problemCandidates(1, {problem_id: 6, version: 3}, () => {}, () => true, {post: "投稿"}, sandbox.problemOriginal);
  document.body.append(view);
  try {
    h.answers[route] = sample;
    assert.deepEqual(h.reads, []);
    view.open = true;
    await view.ontoggle();
    assert.match(content(view), /保留/);
    assert.match(content(view), /昼食は8割/);
    assert.deepEqual(h.posts, []);
    const form = view.querySelector("form");
    form.querySelector("select").value = "hold";
    h.writes["pharmacy/problem.decide"] = () => ({ok: true, data: {record: {patient_id: 1, actor: 1, problem_id: 6,
      problem_version: 3, candidate_key: item.key, version: 1, decision: "hold"}}});
    await form.onsubmit({preventDefault() {}});
    await settle();
    const [path, body] = h.posts[0];
    assert.equal(path, "api/hc/pharmacy/problem.decide");
    assert.equal(body.decision, "hold");
    assert.equal(body.key, item.key);
    assert.equal(body.expected_version, 0);
    h.answers[route] = {...sample, problem_version: 4};
    await view.ontoggle();
    assert.doesNotMatch(content(view), /昼食は8割/);
  } finally {view.remove(); h.restore();}
}
module.exports = [whenPharmacy(collected("1580 holds a single fact without deciding the other", chooseReference))];
