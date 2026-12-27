"use strict";
const assert = require("node:assert/strict");
const {document, sandbox, content, button, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxWorkspaceHarness} = require("../rx_support");
const route = "hc/pharmacy/my-interventions";
const summary = {start: "2026-12-01", end: "2026-12-23", as_of: "2026-12-23", total: 1,
  counts: {pending: 0, closed: 0, difficult: 0, assessed: 1, overdue: 0, unknown: 0, upcoming: 0}};
const row = {round_id: 8, name: "合成 患者", patient_id: 1, inquiry_id: 7, inquiry_version: 3, category: "assessed",
  implemented_on: "2026-12-10", purpose: "自分で準備", state: "done"};
const data = {...summary, actor: 1, items: [row], revision: 23, count: 1, offset: 0};
async function individualReview() {
  const h = rxWorkspaceHarness({pharmacist: true}), wide = h.model.officeWide;
  h.model.officeWide = true;
  const view = sandbox.myInterventions(summary.end);
  document.body.append(view);
  try {
    const panel = view.querySelector("details");
    panel.open = true;
    panel.ontoggle();
    assert.deepEqual(h.reads, []);
    const form = panel.querySelector("form");
    h.answers[route] = summary;
    await form.onsubmit({preventDefault() {}});
    assert.match(content(panel), /実施した介入/);
    assert.doesNotMatch(content(panel), /合成 患者|一覧を絞り込む/);
    h.answers[route] = params => !params.detail ? data : {...data, detail: {...row, reasons: [], history: [],
      goals: [{goal: "合成目標", wish_id: 1, quote: "本人の希望", reports: []},
        {goal: "合成の旧目標", previous: true, wish_id: 1, quote: "本人の希望",
          reports: [{respondent: "patient", words: "準備しにくい"}]}]}};
    await form.onsubmit({preventDefault() {}});
    const choice = panel.querySelector(".round-item");
    assert.match(content(choice), /合成 患者（患者ID 1）[\s\S]*2026-12-10[\s\S]*自分で準備[\s\S]*評価あり/);
    assert.equal(!!panel.querySelector(".round-filter").open, false);
    assert.equal(form.hidden, true);
    choice.click();
    await settle();
    assert.equal(panel.querySelector(".round-detail").querySelector("h4").textContent, "合成 患者（患者ID 1）");
    assert.match(content(view), /現在の目標について、基準日までに本人の実感の記録はありません/);
    assert.match(content(view), /変更前の目標　合成の旧目標\s*準備しにくい/);
    assert.equal(content(view).split("本人の希望").length - 1, 2);
    assert.doesNotMatch(content(view), /確認できません/);
    button(panel, "絞り込んだ一覧に戻る").click();
    await settle();
    assert.match(content(view), /一覧を絞り込む/);
    assert.deepEqual(h.posts, []);
    button(panel, "実施期間・基準日を変更").click();
    assert.equal(form.hidden, false);
    h.model.actor = 3;
    view.refreshActorRead();
    assert.doesNotMatch(content(view), /合成 患者|本人の希望|実施した介入　1回/);
  } finally {view.remove(); h.model.officeWide = wide; h.restore();}
}
async function distinguishPatientsAndDeadlines() {
  const picked = [];
  const overdue = {...row, category: "pending", next_day: "2026-12-12", due: "overdue"};
  const items = [overdue, {...overdue, round_id: 9, patient_id: 2}, {...row, round_id: 10, category: "difficult"},
    {...row, round_id: 11, category: "closed", closed_on: "2026-12-12", closure: "hospital", next_day: "2026-12-16"}];
  const list = sandbox.roundList({...data, items, count: items.length}, {}, params => picked.push(params));
  const [first, second, difficult, closed] = list.querySelectorAll(".round-item");
  assert.match(content(first), /患者ID 1[\s\S]*未評価[\s\S]*確認予定日 2026-12-12 ・ 期限超過/);
  assert.match(content(second), /患者ID 2/);
  assert.match(content(difficult), /評価困難のみ/);
  assert.match(content(closed), /評価なく追跡終了[\s\S]*入院/);
  assert.doesNotMatch(content(closed), /確認予定日|2026-12-16/);
  second.click();
  assert.equal(picked[0].patient, 2);
  assert.equal(picked[0].detail, 9);
}
module.exports = [whenPharmacy(collected("1598 separates aggregate, named review and staff change", individualReview)),
  whenPharmacy(collected("1598 same name, distinct IDs, pending deadlines and closures", distinguishPatientsAndDeadlines))];
