"use strict";
const assert = require("node:assert/strict");
const {sandbox, content, button, document, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxWorkspaceHarness} = require("../rx_support");

async function planRecheck() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const plan = {patient_id: 1, plan_id: 3, status: "draft", version: 4,
    management: "🌱朝の希望\n職員の加筆", guidance: "指導の記入",
    hearing_review: [{field: "management", visit_id: 9, visit_date: "2026-12-12", fact_id: 5,
      fact_version: 1, target_version: 2, offset: 1, length: 4}]};
  const host = sandbox.el("div");
  document.body.append(host);
  try {
    const read = sandbox.planReading(plan, () => {}, true);
    host.append(read);
    assert.match(content(read), /薬剤の管理方法.*記録 5 第1版.*計画の第2版で使用/s);
    assert.doesNotMatch(content(read), /計画を確定する|下書きの書面を確認/);
    const input = sandbox.el("textarea", null, "", {value: plan.management});
    let range;
    input.setSelectionRange = (a, b) => {range = input.value.slice(a, b);};
    const review = sandbox.planHearingReview(plan, new Map([["management", input]]));
    host.append(review, input);
    const select = button(review, "引用箇所を選択");
    select.onclick();
    assert.equal(range, "朝の希望");
    input.value += "と追記"; range = null;
    select.onclick();
    assert.equal(range, null);
    assert.match(content(review), /入力を残しました/);
    assert.equal(input.value, plan.management + "と追記");
    input.value = plan.management;
    h.model.actor++;
    select.onclick();
    assert.equal(range, null);
    assert.equal(h.posts.length + h.reads.length, 0);
  } finally {host.remove(); h.restore();}
}

async function historyRead() {
  for (const change of ["patient", "actor", null]) {
    const h = rxWorkspaceHarness({pharmacist: true});
    const plan = {patient_id: 1, plan_id: 3, status: "draft", version: 5, management: "今の案"};
    const revision = {revision_id: 41, version: 2, actor: 1, created_at: 1796000000};
    let release;
    h.answers["hc/pharmacy/care-plan-revisions"] = params => {
      if (!params.revision_id) return {revisions: [revision]};
      return new Promise(resolve => {release = resolve;});
    };
    const history = sandbox.planHistory(plan, () => plan);
    document.body.append(history);
    try {
      await settle();
      assert.equal(h.reads.length, 1);
      const first = history.querySelector("details");
      first.open = true;
      const pending = first.ontoggle();
      assert.deepEqual(h.reads[1][1], {id: 3, patient_id: 1, version: 5, revision_id: 41});
      if (change) h.model[change]++;
      release({revision: {...revision, patient_id: 1, plan_id: 3, fields: {management: "以前の薬箱"}},
        outputs: [{output_id: 31, at: 1796000001, actor_staff_id: 1}]});
      await pending;
      if (change) assert.doesNotMatch(content(history), /以前の薬箱|発行記録 31/);
      else {
        assert.match(content(history), /以前の薬箱.*今の案/s);
        assert.match(content(history), /当時の書面を再現できません.*発行記録 31/s);
      }
      assert.equal(h.posts.length, 0);
    } finally {history.remove(); h.restore();}
  }
}

module.exports = [planRecheck, historyRead].map(test => whenPharmacy(collected("計画の再点検と履歴 " + test.name, test)));
