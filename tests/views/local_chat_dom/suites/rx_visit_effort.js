"use strict";
const vm = require("node:vm"), assert = require("node:assert/strict");
const {sandbox, document, content} = require("../runtime");
const {whenPharmacy, collected} = require("../registry");

async function compare() {
  const hc = vm.runInContext("hc", sandbox), previous = {...hc}, api = sandbox.api;
  Object.assign(hc, {actor: 1, scope: "all", enabled: true, meta: {visit_kinds: {}}, staff: []});
  const visit = {visit_id: 10, version: 2, patient_id: 5, patient_name: "合成 患者", kind: "pharmacy.home_visit",
    status: "planned", planned_minutes: 15, visit_date: "2026-12-03", start_time: "11:00", visit_history: {
      status: "history", median: 18, low: 12, high: 24, source: "actual", count: 3, excluded: {missing: 2},
      from: "2025-12-03", before: "2026-12-03T11:00", work: {initial: true, physical: 1, discharge: 0, present: true}}};
  const calls = [];
  sandbox.api = async route => {calls.push(route); throw new Error();};
  const details = sandbox.pharmacyVisitEffort(visit);
  document.body.append(details);
  try {
    assert.match(content(details), /初回の聞き取り.*現物の未確認 1件.*同席の指定あり.*過去の中央値 18分/);
    details.open = true;
    details.ontoggle();
    assert.match(content(details), /予定\s+15分/);
    assert.match(content(details), /12～24分/);
    assert.match(content(details), /実績の不足 2件/);
    assert.equal(calls.length, 0);
    assert.equal(visit.planned_minutes, 15);
    assert.equal(sandbox.pharmacyVisitEffort({...visit, status: "done"}), null);
    const first = sandbox.pharmacyVisitEffort({...visit, visit_history: {...visit.visit_history, status: "insufficient"}});
    assert.match(content(first), /初回の聞き取り.*実績不足/);
    assert.doesNotMatch(content(first), /中央値/);
    for (const present of [null, false]) {
      const work = {physical: 0, discharge: 0, present};
      const pane = sandbox.pharmacyVisitEffort({...visit, visit_history: {...visit.visit_history, work}});
      document.body.append(pane);
      pane.open = true;
      pane.ontoggle();
      assert.match(content(pane), /集計開始日.*2025-12-03.*集計の締切.*2026-12-03 11:00/s);
      if (present === null) {
        assert.match(content(pane), /同席の指定は未取得/);
        assert.doesNotMatch(content(pane), /該当する指定はありません/);
      } else assert.match(content(pane), /該当する指定はありません/);
      pane.remove();
    }
    const incomplete = work => {
      const pane = sandbox.pharmacyVisitEffort({...visit, visit_history: {...visit.visit_history, work}});
      document.body.append(pane);
      pane.open = true;
      pane.ontoggle();
      assert.doesNotMatch(content(pane), /該当する指定はありません/);
      return pane;
    };
    const failure = incomplete({physical: null, discharge: null, present: null, failed: ["physical", "discharge"]});
    assert.match(content(failure), /同席の指定は未取得/);
    assert.match(content(failure), /現物、退院後の照合を取得できませんでした/);
    assert.match(content(failure), /予定表を更新/);
    failure.remove();
    const support = incomplete({physical: 0, discharge: 0, present: null, verify_presence: true});
    assert.match(content(support), /同席の要否は訪問前に確認.*同席の要否と訪問の用件を確認/s);
    assert.doesNotMatch(content(support), /同席の指定あり|同席の指定は未取得/);
    support.remove();
    const pending = incomplete({physical: 0, discharge: 0, present: false, verify_posts: 1});
    assert.match(content(pending), /退院時の投稿は再照合待ち/);
    assert.match(content(pending), /退院時の薬の照合.*投稿の再照合待ち 1件/);
    assert.deepEqual(calls, []);
    pending.remove();
    hc.actor = 2;
    details.ontoggle();
    assert.match(content(details), /画面を更新/);
  } finally {details.remove(); sandbox.api = api; Object.assign(hc, previous);}
}
module.exports = [whenPharmacy(collected("visit effort keeps recorded times separate from plans", compare))];
