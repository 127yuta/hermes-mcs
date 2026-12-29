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

async function linkedPrescription() {
  const model = vm.runInContext("hc", sandbox), previous = {...model}, api = sandbox.patientApi;
  const problem = {problem_id: 4, title: "合成の服用時点", version: 5, status: "tracking"};
  const ref = {kind: "prescription", source_id: 6, row_key: 2, source_version: "3"};
  const link = {...ref, link_id: 9, relation: "prescription", situation: "合成薬", occurred: "2026-01-01"};
  const line = {position: 2, drug_name: "合成薬", dose: "2錠", usage: "夕食後", days: 14};
  const original = {patient_id: 1, prescription_id: 6, version: 3, issued_on: "2026-01-01", institution: "合成医院",
    lines: [{...line, position: 1, usage: "朝食後"}, line], rp_numbers: [1, 2]};
  const target = {...original, position: 2, line};
  const item = {change_kind: "stop", reason_kind: "explicit", confirmation: "confirmed", state: "current",
    prescription_version: 3, position: 2, pair: {before: target, after: null}, created_at: 1795018700, recorder: "合成記録者",
    cause_id: 8, target_version: 4, source_field: "note", source_quote: "合成の変更理由", speaker: "合成話者", stated_on: "2026-01-01"};
  const reasons = {items: [item], sources: [{cause_id: 8, version: 4, visit_id: 7, visit_date: "2026-01-01",
    fields: {note: "合成の変更理由を確認した。"}}]};
  const source = {...ref, original, linked_at: 1795018702, change_reasons: reasons};
  const reads = [];
  let answer = source;
  sandbox.patientApi = async (route, params) => {
    reads.push({route, ...params});
    if (route === "hc/pharmacy/problems") return {items: [problem], closed_count: 0};
    if (route === "hc/pharmacy/problem") return {problem, items: [link], confirmed_at: 1795018702};
    return {source: answer};
  };
  Object.assign(model, {patient: 1, actor: 1, scope: "all", resident: true, readOnly: true,
    staff: [{staff_id: 1, active: true, qualifications: ["pharmacy.pharmacist"]}],
    patientIdentity: {patient_id: 1, caution_note: "現在だけの注意"}});
  const box = sandbox.pharmacyProblems(1, () => true);
  document.body.append(box);
  try {
    await button(box, "課題を開く").onclick();
    await button(box, problem.title).onclick();
    assert.match(content(box), /処方6・第3版・2行目/);
    assert.doesNotMatch(content(box), /合成の変更理由/);
    const open = button(box, "原文を開く");
    await open.onclick();
    assert.equal(reads.length, 3);
    assert.deepEqual(reads[2], {route: "hc/pharmacy/problem-sources", patient: 1, id: 4, version: 5, link: 9});
    const detail = box.querySelector(".hc-form-row");
    assert.match(content(detail), /関連付けた処方行.*第3版.*2行目.*夕食後.*変更理由.*関連付け時.*合成の変更理由.*合成話者/s);
    assert.match(content(detail), /訪問メモの原文.*変更理由に戻る.*現在の患者の注意事項.*現在だけの注意.*朝食後/s);
    assert.equal(button(detail, "変更理由を追加"), null);
    assert.equal(button(detail, "この理由を撤回"), null);
    button(detail, "経過に戻る").onclick();
    assert.equal(document.activeElement, open);
    assert.doesNotMatch(content(box), /合成の変更理由/);
    for (const [change_reasons, expected] of [[{items: [], sources: []}, /変更理由.*記録なし/s],
      [{...reasons, items: [{...item, reason_kind: "related", source_field: null, source_quote: null}]},
        /変更理由.*記録なし.*関連する出来事のみ/s],
      [null, /変更理由を参照できません/], [{...reasons, items: [{...item, state: "unavailable"}]}, /再確認が必要/],
      [{...reasons, items: [{...item, state: "withdrawn"}]}, /撤回済み/]]) {
      answer = {...source, change_reasons};
      await open.onclick();
      const row = content(box.querySelector(".hc-form-row"));
      assert.match(row, expected);
      assert.doesNotMatch(row, /合成の変更理由|合成話者|訪問メモの原文/);
      button(box, "経過に戻る").onclick();
    }
    answer = source;
    await open.onclick();
    model.staff[0].qualifications = [];
    box.refreshActorRead();
    assert.doesNotMatch(content(box), /合成の変更理由|合成話者/);
    model.staff[0].qualifications = ["pharmacy.pharmacist"];
    for (const patch of [{row_key: 1}, {original: {...original, patient_id: 2}}, {original: {...original, version: 4}},
      {change_reasons: {...reasons, items: [{...item, created_at: source.linked_at + 1}]}}]) {
      assert.throws(() => sandbox.problemOriginal({...source, ...patch}, 1, link), {code: "version_conflict"});
    }
  } finally {
    box.remove();
    sandbox.patientApi = api;
    Object.assign(model, previous);
  }
}
module.exports.push(whenPharmacy(collected("1580 処方の同じ版・行で関連付け時の理由と未記録、参照不可を分ける", linkedPrescription)));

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
