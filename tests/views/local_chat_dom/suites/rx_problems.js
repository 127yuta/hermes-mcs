"use strict";
// #1580 — a closed panel reads nothing; a page and its original belong to one patient and reader.
const assert = require("node:assert/strict"), vm = require("node:vm");
const {document, sandbox, content, button, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");

async function checkPharmacyProblems() {
  const model = vm.runInContext("hc", sandbox);
  const before = {...model}, api = sandbox.patientApi;
  const seen = [], problem = {problem_id: 2, title: "合成の確認事項", version: 4, assignee_name: "合成の担当",
    status: "tracking", assessment: "次回の確認", started_on: "2026-02"};
  const pending = [];
  const replies = [
    {items: [problem], closed_count: 3}, {problem, next_check: "次の合成申し送り", confirmed_at: 1795018702, items: [
      {kind: "post", relation: "observation", link_id: 5, recorded: "2026-02-02T10:15", occurred: "", situation: "家族の記録"},
      {kind: "visit", relation: "action", link_id: 8, occurred: "2026-01-01", situation: "合成の訪問"},
      {kind: "inquiry", relation: "action", link_id: 6, stale: true},
      {kind: "record", relation: "action", link_id: 7, stale: true, version_change: {linked: "2:4", current: "3:5"}}]},
    {source: {kind: "post", situation: "確認した原文"}},
  ];
  sandbox.patientApi = (route, query) => {
    seen.push({route, ...query});
    return replies.length ? Promise.resolve(replies.shift()) : new Promise(resolve => pending.push(resolve));
  };
  Object.assign(model, {patient: 1, scope: "all", actor: 1, resident: false});
  const box = sandbox.pharmacyProblems(1, () => true);
  document.body.append(box);
  try {
    assert.equal(seen.length, 0);
    await button(box, "課題を開く").onclick();
    assert.equal(seen.length, 1);
    assert.equal(seen[0].patient, 1);
    assert.equal(seen[0].status, "tracking");
    assert.match(content(box), /終了した課題を表示（3件）/);
    assert.equal(button(box, "課題を登録"), null);
    await button(box, problem.title).onclick();
    assert.match(content(box), /最終評価.*次に確認すること.*次の合成申し送り.*経過/s);
    assert.match(content(box), /訪問記録は関連付け時に第2版、現在は第3版/);
    assert.match(content(box), /訪問は関連付け時に第4版、現在は第5版/);
    assert.match(content(box), /訂正・取消し・閲覧範囲の変更/);
    assert.match(content(box), /時点不明/);
    assert.match(content(box), /再確認が必要/);
    assert.doesNotMatch(content(box), /確認した原文/);
    assert.equal(button(box, "課題を訂正"), null);
    const origin = box.querySelectorAll("button").filter(node => content(node).includes("原文を開く")).at(-1);
    await origin.onclick();
    assert.deepEqual(seen[2], {route: "hc/pharmacy/problem-sources", patient: 1, id: 2, version: 4, link: 5});
    assert.match(content(box), /確認した原文/);
    button(box, "経過に戻る").onclick();
    assert.equal(document.activeElement, origin);
    assert.doesNotMatch(content(box), /確認した原文/);
    origin.onclick();
    model.actor = 2;
    box.refreshActorRead();
    model.actor = 1;
    box.refreshActorRead();
    pending.shift()({source: {kind: "post", situation: "切替前の原文"}});
    await settle();
    assert.doesNotMatch(content(box), /家族の記録|切替前の原文/);
    button(box, "課題を開く").onclick();
    model.patient = 2;
    pending.shift()({items: [problem]});
    await settle();
    assert.doesNotMatch(content(box), /合成の確認事項/);
  } finally {
    sandbox.patientApi = api;
    box.remove();
    Object.assign(model, before);
  }
}

module.exports = [whenPharmacy(collected("1580 課題の根拠を開いて戻り、患者・職員の切替で破棄する", checkPharmacyProblems))];
