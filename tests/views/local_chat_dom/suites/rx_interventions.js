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
async function visitRecordReview() {
  const h = rxWorkspaceHarness({pharmacist: true}), wide = h.model.officeWide;
  h.model.officeWide = true;
  const view = sandbox.myInterventions(summary.end);
  document.body.append(view);
  try {
    const panel = view.querySelector("details");
    panel.open = true;
    panel.ontoggle();
    const anchor = {patient_id: 1, record_id: 14, record_version: 2};
    const use = {...anchor, outcome_id: 3, version: 1, kind: "use", source_kind: "direct", result: "used",
      observed_at: "2026-12-10", evidence: "合成の確認", drug_name: "合成薬"};
    const visit = {...anchor, name: row.name, round_id: row.round_id, implemented_on: row.implemented_on,
      purpose: "合成の指導", category: "pending", state: "done", due: "unknown"};
    const result = {...data, items: [row, visit], total: 2, count: 2, counts: {...summary.counts, pending: 1, unknown: 1}};
    h.answers[route] = p => p.detail ? {...result, detail: {...visit, history: [use], goals: [], reasons: []}} : result;
    await panel.querySelector("form").onsubmit({preventDefault() {}});
    panel.querySelectorAll(".round-item")[1].click();
    await settle();
    assert.equal(h.reads.at(-1)[1].source, "record");
    assert.match(content(panel), /訪問記録14/);
    assert.doesNotMatch(content(panel), /提案undefined/);
    const original = panel.querySelector(".actor-restricted");
    h.answers["hc/pharmacy/outcomes"] = {items: [{...anchor, visit_date: "2026-12-10", history: [use], lines: []}],
      count: 1, plans: [], more: false};
    original.open = true;
    await original.ontoggle();
    assert.equal(h.reads.at(-1)[1].record, 14);
    assert.match(content(original), /合成の確認/);
    button(panel, "絞り込んだ一覧に戻る").click();
    await settle();
    assert.equal(h.reads.at(-1)[1].source, undefined);
    assert.deepEqual(h.posts, []);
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
async function positionInReview(mode) {
  const h = rxWorkspaceHarness({pharmacist: true}), wide = h.model.officeWide;
  h.model.officeWide = true;
  const view = sandbox.myInterventions(summary.end), elsewhere = sandbox.el("button", "別の作業");
  document.body.append(view, elsewhere);
  try {
    const panel = view.querySelector("details");
    panel.open = true;
    panel.ontoggle();
    const current = panel.querySelector("form"), queries = [];
    let release, failure = null;
    h.answers[route] = p => {
      queries.push(p);
      const page = {...data, total: 21, count: 21, counts: {...data.counts, assessed: 21}, offset: p.offset || 0,
        more: !p.offset, items: p.offset ? [row] : Array.from({length: 20}, (_, i) => ({...row, round_id: 100 + i}))};
      if (failure === "delay") return new Promise(resolve => {release = () => resolve(page);});
      if (failure === "wrong-version") return {...page, revision: 24,
        detail: {...row, name: "別版の患者", reasons: [], history: [], goals: []}};
      if (failure) throw Object.assign(new Error(), failure);
      return p.detail ? {...page, detail: {...row, reasons: [], history: [], goals: []}} : page;
    };
    const press = node => {node.focus(); return node.onclick();};
    const submit = form => {form.querySelector("button").focus(); return form.onsubmit({preventDefault() {}});};
    if (mode === "date") {
      failure = "delay";
      const pending = submit(current);
      const date = current.querySelector('[name="to"]');
      date.focus();
      release();
      await pending;
      assert.ok(!current.hidden && document.activeElement === date);
      return;
    }
    await submit(current);
    const filter = panel.querySelector(".round-filter").querySelector("form");
    filter.querySelector('[name="filter"]').value = "assessed";
    await submit(filter);
    if (mode === "focus") assert.match(content(document.activeElement), /絞り込み結果[\s\S]*21回のうち 1〜20回目/);
    if (mode === "moved" || mode === "period") {
      failure = "delay";
      const pending = press(button(panel, "次の20回"));
      if (mode === "moved") elsewhere.focus();
      else press(button(panel, "実施期間・基準日を変更"));
      release();
      await pending;
      if (mode === "moved") assert.ok(document.activeElement === elsewhere);
      else {
        assert.equal(current.hidden, false);
        assert.ok(document.activeElement === current.querySelector("input"));
        assert.equal(panel.querySelector(".round-item"), null);
      }
      return;
    }
    await press(button(panel, "次の20回"));
    if (mode === "focus") assert.match(content(document.activeElement), /21〜21回目/);
    else failure = {offline: {code: "connection_failed"}, changed: {code: "version_conflict", status: 409},
      forbidden: {status: 403}, "wrong-version": "wrong-version",
      "denied-cut": {status: 403, code: "connection_failed"}, "changed-cut": {status: 409, code: "connection_failed"}}[mode];
    await press(panel.querySelector(".round-item"));
    if (failure) {
      const retry = button(panel, "もう一度読み込む");
      assert.ok(document.activeElement === retry);
      assert.doesNotMatch(content(panel), /合成 患者|別版の患者/);
      failure = null;
      await press(retry);
      await settle();
      const request = queries.at(-1);
      assert.equal(request.filter, "assessed");
      if (mode !== "offline") {
        for (const key of ["patient", "detail", "revision", "offset"]) assert.equal(request[key], undefined);
        return;
      }
      assert.equal(request.patient, 1);
      assert.equal(request.detail, 8);
      assert.equal(request.revision, 23);
      assert.equal(request.offset, 20);
    }
    await press(button(panel, "絞り込んだ一覧に戻る"));
    assert.ok(document.activeElement === panel.querySelector(".round-item"));
    assert.equal(queries.at(-1).offset, 20);
    assert.equal(panel.querySelector('[name="filter"]').value, "assessed");
  } finally {
    view.remove(); elsewhere.remove(); h.model.officeWide = wide; h.restore();
    assert.deepEqual(h.posts, []);
  }
}
module.exports = [whenPharmacy(collected("1598 同じ回番号の訪問記録から該当する使用回へ戻る", visitRecordReview)),
  whenPharmacy(collected("1598 separates aggregate, named review and staff change", individualReview)),
  whenPharmacy(collected("1598 same name, distinct IDs, pending deadlines and closures", distinguishPatientsAndDeadlines))];
for (const mode of ["focus", "moved", "period", "date", "offline", "changed", "forbidden", "wrong-version",
  "denied-cut", "changed-cut"]) {
  module.exports.push(whenPharmacy(collected("1598 絞り込んだ介入のページと移動先を区別する " + mode,
    () => positionInReview(mode))));
}
