"use strict";
const assert = require("node:assert/strict");
const {document, sandbox, content, button, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxWorkspaceHarness} = require("../rx_support");
const route = "hc/pharmacy/wish-goals";
const anchor = {problem: 6, version: 3};
const wish = {wish_id: 7, version: 1, quote: "薬を自分で準備したい"};
const problem = {problem_id: 6, version: 3, title: "合成の服薬管理"};
const plan = {revision_id: 8, plan_id: 2, version: 2, current_version: 2, policy: "自己管理の継続"};
const sample = {patient_id: 1, revision: 1, editable: true, items: [{patient_id: 1, goal: "一緒に確認する", goal_id: 1,
  version: 1, wish_id: 7, review_on: "2026-12-22", wish, problem, plan, author: "合成職員", created_at: 1797200000,
  reports: [{respondent: "pharmacist", words: "数値が改善", author: "合成職員", observed_on: "2026-12-11"}]}]};
async function goalReport() {
  const h = rxWorkspaceHarness({pharmacist: true}), view = sandbox.wishGoals(1, anchor);
  document.body.append(view);
  try {
    h.answers[route] = sample;
    assert.deepEqual(h.reads, []);
    view.open = true;
    await view.ontoggle();
    assert.match(content(view.querySelector(".goal-summary")), /見直し予定　2026-12-22[\s\S]*本人の実感は未聴取/);
    assert.match(content(view.querySelector(".goal-voice")), /薬剤師の評価[\s\S]*数値が改善/);
    assert.match(content(view), /数値が改善/);
    assert.doesNotMatch(content(view), /達成済み/);
    assert.deepEqual(h.posts, []);
    button(view, "経過を記録").click();
    await settle();
    const form = view.querySelector("form");
    for (const [key, value] of Object.entries({respondent: "patient", observed_on: "2026-12-12", words: "不変"}))
      form.querySelector('[name="' + key + '"]').value = value;
    h.writes["pharmacy/goal.report"] = () => ({ok: true, data: {record: {patient_id: 1, actor: 1, report_id: 5, version: 2}}});
    await form.onsubmit({preventDefault() {}});
    await settle();
    const [path, body] = h.posts[0];
    assert.equal(path, "api/hc/pharmacy/goal.report");
    assert.equal(body.values.respondent, "patient");
    assert.equal(body.goal_id, 1);
    assert.equal(body.expected_version, 1);
    assert.equal(body.values.words, "不変");
  } finally {view.remove(); h.restore();}
}

async function goalChoice() {
  const h = rxWorkspaceHarness({pharmacist: true}), view = sandbox.wishGoals(1, anchor);
  document.body.append(view);
  try {
    h.answers[route] = p => p.select ? {...sample, wishes: [wish], problems: [problem], plans: [plan], uses: []} : sample;
    view.open = true;
    await view.ontoggle();
    button(view, "目標を結ぶ").click();
    await settle();
    const form = view.querySelector("form");
    assert.equal(form.querySelector('[name="problem_id"]').disabled, true);
    for (const [key, value] of Object.entries({wish_id: "7", revision_id: "8", goal: "記録する", review_on: "2026-12-25"}))
      form.querySelector('[name="' + key + '"]').value = value;
    h.model.patient = 9;
    await form.onsubmit({preventDefault() {}});
    assert.deepEqual(h.posts, []);
    h.model.patient = 1;
    h.answers[route] = {...sample, editable: false, items: [{unavailable: true, goal_id: 1, patient_id: 1}]};
    await view.ontoggle();
    assert.doesNotMatch(content(view), /薬を自分で準備したい|数値が改善/);
  } finally {view.remove(); h.restore();}
}
module.exports = [whenPharmacy(collected("1594 outcomes do not infer a patient response", goalReport)),
  whenPharmacy(collected("1594 goal permissions and switched patient", goalChoice))];
