"use strict";
const assert = require("node:assert/strict");
const {document, sandbox, content, button, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxWorkspaceHarness} = require("../rx_support");
const route = "hc/pharmacy/intervention-rounds";
const anchor = {patient_id: 1, inquiry_id: 9, inquiry_version: 2, version: 1};
const use = {...anchor, outcome_id: 6, observed_at: "2026-11-30T20:00", drug_name: "合成薬A"};
const sample = {...anchor, revision: 0, history_version: 1, uses: [use], assessments: [], items: []};
async function explicitRound() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const view = sandbox.interventionRounds(anchor, () => true);
  document.body.append(view);
  try {
    h.answers[route] = sample;
    assert.deepEqual(h.reads, []);
    view.open = true;
    await view.ontoggle();
    button(view, "介入回を記録").click();
    await settle();
    const form = view.querySelector("form");
    const input = key => form.querySelector('[name="' + key + '"]');
    input("effective_on").value = "2026-11-30";
    input("state").value = "partial";
    input("purpose").value = "合成の支援";
    assert.equal(input("by_1").checked, false);
    await form.onsubmit({preventDefault() {}});
    assert.match(content(form), /担当した薬剤師/);
    assert.deepEqual(h.posts, []);
    input("by_1").checked = true;
    input("use_6").checked = true;
    h.writes["pharmacy/round.record"] = () => ({ok: true, data: {record: {...anchor, round_id: 5, actor: 1}}});
    await form.onsubmit({preventDefault() {}});
    await settle();
    const [path, body] = h.posts[0];
    assert.equal(path, "api/hc/pharmacy/round.record");
    assert.equal(body.values.state, "partial");
    assert.equal(body.values.use_ids.join(), "6");
    assert.equal(body.values.performers.join(), "1");
    assert.equal(body.history_version, 1);
    assert.equal(body.expected_version, 0);
  } finally {view.remove(); h.restore();}
}
module.exports = [whenPharmacy(collected("1598 no implicit performer or dose", explicitRound))];

async function updatedRoundHeading(mode = "saved") {
  const h = rxWorkspaceHarness({pharmacist: true});
  const panel = sandbox.proposalOutcomeList(1, () => true);
  document.body.append(panel);
  const routeList = "hc/pharmacy/outcomes";
  const event = {...use, kind: "use", result: "used", source_kind: "direct", review_on: "", evidence: "合成の記録"};
  const row = {...anchor, status: "sent", target_drug: "合成薬A・合成薬B", content: "合成の支援",
    sent_at: "2026-11-30T12:00", round_revision: "first", lines: [], history: [event]};
  const page = {items: [row], plans: [], count: 1};
  try {
    h.answers[route] = {...sample, round_revision: "first"};
    h.answers[routeList] = page;
    panel.open = true;
    await panel.ontoggle();
    const headline = () => content(panel.querySelector(".rx-headline"));
    assert.match(headline(), /確認予定日なし/);
    const entry = panel.querySelector(".rx-record");
    entry.open = true;
    const rounds = () => [...panel.querySelectorAll(".actor-restricted")].find(node =>
      content(node.querySelector("summary")).includes("介入回と実施者"));
    const child = rounds();
    child.open = true;
    await child.ontoggle();
    button(child, "介入回を記録").click();
    await settle();
    const form = child.querySelector("form"), input = key => form.querySelector('[name="' + key + '"]');
    input("state").value = "done";
    input("purpose").value = "合成の支援";
    input("effective_on").value = "2026-12-01";
    input("review_on").value = "2026-12-02";
    input("by_1").checked = input("use_6").checked = true;
    form.dispatchEvent(new sandbox.Event("input"));
    if (mode === "denied") {
      let release;
      h.writes["pharmacy/round.record"] = () => new Promise(resolve => {
        release = () => resolve({ok: false, status: 403, data: {error: "project_not_allowed"}});
      });
      const writing = form.onsubmit({preventDefault() {}});
      await settle();
      panel.open = false;
      await panel.ontoggle();
      release();
      await writing;
      await settle();
      assert.doesNotMatch(content(panel), /合成薬A|合成の記録/);
      assert.match(content(panel), /閲覧権限/);
      assert.equal(panel.querySelector("form"), null);
      assert.equal(h.posts.length, 1);
      return;
    }
    h.writes["pharmacy/round.record"] = body => {
      const update = {...event, round_review_on: body.values.review_on};
      h.answers[routeList] = {...page, items: [{...row, history: [update]}]};
      if (mode === "lost") return {unknown: true, data: {}};
      if (mode === "conflict") return {ok: false, status: 409, data: {error: "version_conflict"}};
      return {ok: true, data: {record: {...anchor, round_id: 4, actor: 1}}};
    };
    await form.onsubmit({preventDefault() {}});
    await settle();
    if (mode === "lost" || mode === "conflict") {
      assert.equal(h.reads.filter(([name]) => name === routeList).length, 1);
      await button(form, "画面を更新する").onclick();
      await settle();
    }
    assert.equal(h.reads.filter(([name]) => name === routeList).length, 2);
    assert.match(headline(), /介入回の確認予定日　2026-12-02/);
    assert.doesNotMatch(headline(), /確認予定日なし/);
    assert.ok(panel.querySelector(".rx-record").open);
    assert.ok(rounds().open);
    if (mode === "mixed") {
      h.answers[route] = {...sample, round_revision: "updated", revision: 3, items: [{review_on: "2026-12-12"}]};
      await rounds().ontoggle();
      assert.doesNotMatch(content(panel), /2026-12-02|2026-12-12/);
      assert.match(content(panel), /介入回か使用・評価の記録が変わりました/);
      assert.equal(button(panel, "介入回を記録"), null);
      return;
    }
    const excluded = {...event, outcome_id: 7, kind: "assessment", use_id: 6, result: "better", item: "合成の観察"};
    h.answers[routeList] = {...page, items: [{...row, history: [{...event, round_review_on: "2026-12-03"}, excluded]}]};
    await panel.ontoggle();
    assert.match(headline(), /介入回は未評価・使用記録の評価　改善/);
    assert.match(content(panel.querySelector(".outcome-line")), /介入回は未評価.*使用記録の評価　改善/s);
    h.answers[routeList] = {...page, items: [{...row, history: [event, excluded]}]};
    await panel.ontoggle();
    assert.match(headline(), /評価対象　合成薬A・改善/);
    assert.doesNotMatch(headline(), /介入回は未評価/);
    assert.equal(h.posts.length, 1);
  } finally {panel.remove(); h.restore();}
}
module.exports.push(whenPharmacy(collected("1598 介入回の確認日と使用記録の評価を別々に更新", updatedRoundHeading)));

for (const mode of ["lost", "conflict", "mixed", "denied"]) {
  module.exports.push(whenPharmacy(collected("1598 介入回の再照会で提案も更新 " + mode, () => updatedRoundHeading(mode))));
}

async function distinctAssessments() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const panel = sandbox.proposalOutcomeList(1, () => true);
  document.body.append(panel);
  const a = {...use, prescription_id: 8, position: 1, kind: "use", result: "used", source_kind: "direct",
    review_on: "", round_review_on: "2026-12-02", evidence: "合成の記録"};
  const b = {...a, drug_name: "合成薬B", outcome_id: 7, position: 2, round_review_on: ""};
  const review = {...b, kind: "assessment", result: "better", outcome_id: 8, use_id: null};
  const show = async (...history) => {
    const row = {...anchor, status: "sent", content: "合成の支援", sent_at: "2026-11-30T12:00", lines: [], history: [a, ...history]};
    h.answers["hc/pharmacy/outcomes"] = {items: [row], plans: [], count: 1};
    await panel.ontoggle();
    const heading = content(panel.querySelector(".rx-headline"));
    assert.match(heading, /介入回は未評価/);
    assert.doesNotMatch(heading, /改善/);
    return [heading, ...[...panel.querySelectorAll(".outcome-line")].map(line => content(line))];
  };
  try {
    panel.open = true;
    const [title, first, second] = await show(review);
    assert.match(title, /未評価の使用記録 1件.*使用回未特定の再評価あり/);
    assert.match(first, /合成薬A.*使用記録の評価　未評価/s);
    assert.doesNotMatch(first, /改善/);
    assert.match(second, /合成薬B.*使用回未特定　改善/s);
    const [same, detail] = await show({...review, position: 1, drug_name: a.drug_name});
    assert.match(same, /使用記録も未評価.*使用回未特定/);
    assert.match(detail, /使用記録の評価　未評価.*使用回未特定　改善/s);
    const [both, , other] = await show(b, {...review, use_id: b.outcome_id});
    assert.match(both, /未評価の使用記録 1件.*再評価済みの使用記録 1件/);
    assert.match(other, /合成薬B.*改善/s);
    assert.doesNotMatch(other, /使用回未特定/);
    const [wrong] = await show({...review, use_id: a.outcome_id});
    assert.match(wrong, /未評価の使用記録 1件/);
    const [repeated, uses] = await show({...b, position: 1, drug_name: a.drug_name},
      {...review, position: 1, drug_name: a.drug_name, use_id: b.outcome_id});
    assert.match(repeated, /未評価の使用記録 1件.*再評価済みの使用記録 1件/);
    assert.match(uses, /使用記録 6　未評価.*使用記録 7　改善/s);
    assert.equal(h.posts.length, 0);
  } finally {panel.remove(); h.restore();}
}
module.exports.push(whenPharmacy(collected("1598 別の薬や使用回の評価を介入回に混ぜない", distinctAssessments)));

async function recordAnchoredRound() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const recAnchor = {patient_id: 1, record_id: 14, record_version: 2, version: 1, round_revision: "rec-r0"};
  const recUse = {patient_id: 1, record_id: 14, record_version: 2, outcome_id: 51,
    observed_at: "2026-12-10T10:30", drug_name: "合成外用薬X"};
  const view = sandbox.interventionRounds(recAnchor, () => true);
  document.body.append(view);
  try {
    h.answers[route] = {patient_id: 1, record_id: 14, record_version: 2, revision: 0, history_version: 1,
      round_revision: "rec-r0", uses: [recUse], assessments: [], items: []};
    view.open = true;
    await view.ontoggle();
    assert.deepEqual(h.reads[0], [route, {patient: 1, record: 14, record_version: 2}]);
    button(view, "介入回を記録").click();
    await settle();
    const form = view.querySelector("form");
    const input = key => form.querySelector('[name="' + key + '"]');
    assert.ok(!input("state").options.some(opt => opt.value === "proposal"));
    input("effective_on").value = "2026-12-10";
    input("state").value = "done";
    input("purpose").value = "合成の訪問記録介入";
    input("by_1").checked = true;
    input("use_51").checked = true;
    h.writes["pharmacy/round.record"] = () => ({ok: true, data: {
      record: {patient_id: 1, record_id: 14, record_version: 2, version: 1, round_id: 12, actor: 1}}});
    await form.onsubmit({preventDefault() {}});
    await settle();
    const [, body] = h.posts[0];
    assert.equal(body.record, 14);
    assert.equal(body.record_version, 2);
    assert.equal(body.inquiry, undefined);
    assert.deepEqual(body.values.use_ids, [51]);
  } finally {view.remove(); h.restore();}
}
module.exports.push(whenPharmacy(collected("1581 確定訪問記録に結ぶ介入回を記録する", recordAnchoredRound)));
