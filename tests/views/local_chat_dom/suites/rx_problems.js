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
    const plan = button(box, "確定した指導計画を読む");
    assert.equal(seen.length, 3);
    const current = {plan_id: 7, patient_id: 1, version: 2, status: "confirmed", confirmed_at: 1795018702, guidance: "合成の指導"};
    replies.push({plan: current});
    await plan.onclick();
    assert.deepEqual(seen[3], {route: "hc/pharmacy/problem", patient: 1, id: 2, version: 4, plan: 1});
    assert.match(content(box), /この患者の直近の確定計画.*合成の指導/s);
    assert.equal(button(box, "見直す"), null);
    assert.equal(button(box, "下書きを保存"), null);
    button(box, "計画を閉じる").onclick();
    assert.equal(document.activeElement, plan);
    assert.doesNotMatch(content(box), /合成の指導/);
    for (const mismatch of [{patient_id: 2}, {status: "draft"}]) {
      replies.push({plan: {...current, ...mismatch}});
      await plan.onclick();
      assert.doesNotMatch(content(box), /合成の指導/);
      button(box, "計画を閉じる").onclick();
    }
    plan.onclick();
    button(box, "計画を閉じる").onclick();
    pending.shift()({plan: current});
    await settle();
    assert.doesNotMatch(content(box), /合成の指導/);
    origin.onclick();
    model.actor = 2;
    box.refreshActorRead();
    model.actor = 1;
    box.refreshActorRead();
    pending.shift()({source: {kind: "post", situation: "切替前の原文"}});
    await settle();
    assert.doesNotMatch(content(box), /家族の記録|切替前の原文/);
    const closed = {...problem, status: "closed", reason: "合成の終了理由"};
    replies.push({items: [], closed_count: 1}, {items: [closed], closed_count: 1},
      {problem: closed, confirmed_at: 1795018702, items: [], outstanding: 1, next_check: "終了済みの予定"},
      {items: [{...problem, action: "create", updated_at: 1795018702, assessment: "終了前の評価"}]});
    await button(box, "課題を開く").onclick();
    button(box, "終了した課題を表示（1件）").onclick();
    await settle();
    await button(box, closed.title).onclick();
    assert.match(content(box), /合成の終了理由/);
    assert.doesNotMatch(content(box), /終了済みの予定|申し送りを表示|次に確認すること|確定した指導計画を読む/);
    await button(box, "評価履歴").onclick();
    assert.match(content(box), /終了前の評価/);
    model.actor = 2;
    box.refreshActorRead();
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

async function lateProblemRead(mode) {
  const model = vm.runInContext("hc", sandbox), previous = {...model}, api = sandbox.patientApi;
  const problem = {problem_id: 3, title: "合成の課題", version: 2, status: "tracking"};
  const items = [1, 2].map(link_id => ({link_id, kind: "post", relation: "observation",
    occurred: "2026-12-01", situation: "関連付けた抜粋" + link_id}));
  const reads = [];
  let finish;
  sandbox.patientApi = async (route, params) => {
    reads.push(route);
    if (route === "hc/pharmacy/problems") return {items: [problem], closed_count: 0};
    if (route === "hc/pharmacy/problem") return {problem, items, confirmed_at: 1795018702};
    if (params.link === 2) return {source: {kind: "post", situation: "後から開いた原文"}};
    return new Promise((resolve, reject) => {
      finish = () => mode === "success" ? resolve({source: {kind: "post", situation: "最初の原文"}}) :
        reject(Object.assign(new Error(), {offline: {status: 503}, changed: {code: "version_conflict"},
          removed: {status: 404}, qualification: {code: "not_qualified"}}[mode] || {status: 403}));
    });
  };
  Object.assign(model, {patient: 1, scope: "all", actor: 1, resident: false});
  const box = sandbox.pharmacyProblems(1, () => true);
  const outside = sandbox.el("button", "別の操作");
  document.body.append(box, outside);
  try {
    await button(box, "課題を開く").onclick();
    await button(box, problem.title).onclick();
    const [first, second] = box.querySelectorAll("button").filter(b => content(b) === "原文を開く");
    const pending = first.onclick();
    const original = box.querySelector(".hc-form-row").children[0];
    await second.onclick();
    // remove() in the synthetic DOM detaches only the row. Its cell also
    // loses isConnected in the browser.
    assert.ok(!box.contains(original));
    original.isConnected = false;
    assert.match(content(box), /後から開いた原文/);
    if (mode === "outside") outside.focus();
    if (mode === "patient") model.patient = 2;
    if (mode === "operator") model.actor = 2;
    if (mode === "list") await button(box, "課題の一覧").onclick();
    finish();
    await pending;
    assert.doesNotMatch(content(box), /最初の原文/);
    if (mode === "list") {
      assert.match(content(box), /追跡中の課題/);
      assert.equal(button(box, "もう一度読み込む"), null);
      return;
    }
    assert.equal(reads.length, 4);
    if (["patient", "operator", "success", "offline"].includes(mode)) {
      assert.match(content(box), /後から開いた原文/);
      assert.equal(button(box, "もう一度読み込む"), null);
      return;
    }
    assert.doesNotMatch(content(box), /関連付けた抜粋|後から開いた原文/);
    assert.equal(button(box, "原文を開く"), null);
    const retry = button(box, "もう一度読み込む");
    assert.ok(retry);
    assert.equal(document.activeElement, mode === "outside" ? outside : retry);
    await retry.onclick();
    assert.equal(reads.length, 5);
    assert.match(content(box), /追跡中の課題/);
  } finally {
    box.remove(); outside.remove();
    sandbox.patientApi = api;
    Object.assign(model, previous);
  }
}
for (const mode of ["denied", "changed", "removed", "qualification", "outside", "success", "offline", "list", "patient", "operator"]) {
  module.exports.push(whenPharmacy(collected("1580 原文を続けて開いたときの遅延応答 " + mode, () => lateProblemRead(mode))));
}
