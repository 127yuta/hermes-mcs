"use strict";
const assert = require("node:assert/strict");
const {document, sandbox, content, button, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxWorkspaceHarness} = require("../rx_support");

const route = "hc/pharmacy/outcomes";
const proposal = {patient_id: 1, inquiry_id: 3, inquiry_version: 4, version: 0, status: "partial",
  content: "合成の処方日数を調整", target_drug: "合成薬A・合成薬B", sent_at: "2026-12-10T10:00",
  answered_at: "2026-12-10T11:00", answer: "合成の回答", answer_source: "合成医から電話",
  reflected_prescription_id: 6, target_version: null, reflection_version: 2, reflected_version: 2, reflected_scope: "合成薬A",
  lines: [1, 2].map(position => ({prescription_id: 6, position, drug_name: position === 1 ? "合成薬A" : "合成薬B"})),
  history: []};
const sample = {items: [proposal], count: 1, more: false, plans: [{patient_id: 1, carryover_id: 7, visit_date: "2026-12-10", body: "合成の確認"}]};

async function outcomeRead() {
  const h = rxWorkspaceHarness({pharmacist: true}), host = document.createElement("div");
  document.body.append(host);
  try {
    h.answers[route] = sample;
    const panel = sandbox.proposalOutcomeList(1, () => true, [7]);
    host.append(panel);
    assert.deepEqual(h.reads, []);
    panel.open = true;
    await panel.ontoggle();
    assert.deepEqual(h.reads, [[route, {patient: 1, filter: "all", planned: "previsit", carryovers: "7", offset: 0}]]);
    assert.match(content(panel.querySelector(".rx-headline")), /確認予定日なし/);
    assert.match(content(panel), /一部反映/);
    assert.match(content(panel), /未評価/);
    assert.match(content(panel), /実施の記録なし/);
    const filter = panel.querySelector('[name="filter"]');
    filter.value = "worse";
    filter.onchange();
    await settle();
    assert.equal(h.reads.at(-1)[1].filter, "worse");
    panel.open = false;
    await panel.ontoggle();
    assert.doesNotMatch(content(panel), /合成の回答/);
    let finish;
    h.answers[route] = () => new Promise(resolve => {finish = resolve;});
    panel.open = true;
    const loading = panel.ontoggle();
    h.model.patient = 2;
    finish(sample);
    await loading;
    assert.doesNotMatch(content(panel), /合成の回答/);
    h.model.patient = 1;
    h.answers[route] = sample;
    await panel.ontoggle();
    assert.match(content(panel), /合成の回答/);
    h.model.actor = 2;
    panel.refreshActor();
    assert.doesNotMatch(content(panel), /合成の回答/);
    assert.deepEqual(h.posts, []);
  } finally {host.remove(); h.restore();}
}

async function previsitPlan() {
  const h = rxWorkspaceHarness({pharmacist: true}), host = document.createElement("div");
  document.body.append(host);
  try {
    const item = {...sample.plans[0], state: "open", from_visit_id: 6, from_visit_date: "2026-12-10",
      target_id: 8, target_version: 1, order: "earlier"};
    h.answers["hc/visit-carryovers"] = {items: [item]};
    const use = {patient_id: 1, inquiry_id: 3, kind: "use", result: "unknown", outcome_id: 8, carryover_id: 7,
      observed_at: "2026-12-10", precision: "day", review_on: "2026-12-11", ...proposal.lines[0]};
    h.answers[route] = {...sample, items: [{...proposal, history: [use]}]};
    const view = sandbox.previsitCarryovers(1, {visit_id: 8, visit_date: "2026-12-22", kind: "pharmacy.home_visit"}, () => true, e => {throw e;});
    host.append(view.box);
    await view.ready;
    assert.equal(h.reads.length, 1);
    const panels = view.box.querySelectorAll("details");
    assert.equal(panels.length, 2);
    panels[0].open = true;
    await panels[0].ontoggle();
    assert.equal(h.reads[1][1].carryovers, "7");
    assert.match(content(view.box), /確認予定日　2026-12-11/);
    assert.match(content(view.box), /未評価/);
    assert.doesNotMatch(content(view.box), /不変/);
    h.answers["hc/visit-carryovers"] = {items: [{...item, from_visit_date: "2026-12-23", order: "exclude"}]};
    h.answers[route] = {...sample, plans: [], items: [{...proposal, history: [
      {...use, carryover_id: null}, {...use, outcome_id: 9, review_on: "2026-12-16", carryover_id: null},
      {...use, outcome_id: 10, review_on: "2026-12-01", stale: true}]}]};
    const dated = sandbox.previsitCarryovers(1, {visit_id: 8, visit_date: "2026-12-22", kind: "pharmacy.home_visit"}, () => true, e => {throw e;});
    host.replaceChildren(dated.box);
    await dated.ready;
    assert.equal(h.reads.length, 3, "opening the visit does not fetch any outcomes");
    assert.match(content(dated.box), /未確認の申し送りはありません/);
    const [panel, records] = dated.box.querySelectorAll("details");
    panel.open = true;
    await panel.ontoggle();
    assert.deepEqual(h.reads[3], [route, {patient: 1, filter: "all", planned: "previsit", offset: 0}]);
    assert.match(content(panel.querySelector(".rx-headline")), /確認予定日　2026-12-11 ほか1日/);
    assert.doesNotMatch(content(panel.querySelector(".rx-headline")), /2026-12-01/);
    const anchor = {patient_id: 1, record_id: 14, record_version: 2};
    h.answers[route] = {items: [{...anchor, visit_date: "2026-12-10", lines: [], history: [
      {...anchor, kind: "use", result: "used", source_kind: "direct", drug_name: "合成薬", observed_at: "2026-12-10",
        outcome_id: 1, review_on: "2026-12-16"}]}], count: 1, plans: [], more: false};
    records.open = true;
    await records.ontoggle();
    assert.deepEqual(h.reads[4], [route, {patient: 1, source: "record", filter: "all", planned: "previsit", offset: 0}]);
    assert.match(content(records), /訪問記録14[\s\S]*未評価[\s\S]*2026-12-16/);
    assert.deepEqual(h.posts, []);
  } finally {host.remove(); h.restore();}
}

async function outcomeWrite() {
  const h = rxWorkspaceHarness({pharmacist: true}), host = document.createElement("div");
  document.body.append(host);
  try {
    h.answers[route] = sample;
    let saved = 0;
    const panel = sandbox.proposalOutcomes({...proposal, version: 4}, null, () => true, () => {saved++;});
    host.append(panel);
    panel.open = true;
    await panel.ontoggle();
    assert.equal(saved, 0);
    button(panel, "再評価を記録").click();
    await settle();
    const form = panel.querySelector("form");
    const values = {target: "6:2", result: "uncertain", item: "合成の痛み", informant: "本人", source_kind: "direct",
      evidence: "合成の聴取", observed_at: "2026-12-11T09:50", review_on: "2026-12-16", carryover_id: "7"};
    for (const [key, value] of Object.entries(values)) form.querySelector('[name="' + key + '"]').value = value;
    h.writes["pharmacy/outcome.record"] = body => ({ok: true, data: {record: {
      ...body.values, patient_id: 1, actor: 1, inquiry_id: 3, version: 1, inquiry_version: 4, outcome_id: 22}}});
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(saved, 1);
    assert.equal(h.posts.length, 1);
    const [path, body] = h.posts[0];
    assert.equal(path, "api/hc/pharmacy/outcome.record");
    assert.equal(body.id, 3);
    assert.equal(body.inquiry_version, 4);
    assert.equal(body.expected_version, 0);
    assert.equal(body.carryover_id, 7);
    assert.equal(body.values.review_on, "2026-12-16");
    assert.equal(body.values.position, 2);
    assert.equal(body.values.result, "uncertain");
    assert.equal(body.values.use_id, null);
    assert.equal(body.values.kind, "assessment");
  } finally {host.remove(); h.restore();}
}

async function refusedAssessment(code, lostOnRead = false) {
  const h = rxWorkspaceHarness({pharmacist: true});
  const panel = sandbox.proposalOutcomes({...proposal, version: 4});
  const invalid = [];
  panel.onReferenceInvalid = error => invalid.push(error);
  document.body.append(panel);
  try {
    h.answers[route] = sample;
    panel.open = true;
    await panel.ontoggle();
    button(panel, "再評価を記録").click();
    await settle();
    const form = panel.querySelector("form");
    for (const [key, value] of Object.entries({target: "6:1", result: "uncertain", source_kind: "direct",
      item: "合成の痛み", informant: "本人", evidence: "合成の再評価の根拠", observed_at: "2026-12-12T12:00"})) {
      form.querySelector('[name="' + key + '"]').value = value;
    }
    form.dispatchEvent(new sandbox.Event("input"));
    assert.ok(sandbox.hasEditors(panel));
    h.writes["pharmacy/outcome.record"] = () => {
      if (code === "http") panel.open = false; // closing while the server is deciding must not keep the denied editor
      return code === "outcome_unknown" ? {unknown: true, data: {}} :
        {ok: false, status: code === "http" ? 403 : 409, data: {error: code}};
    };
    await form.onsubmit({preventDefault() {}});
    await settle();
    const writes = () => h.posts.filter(([path]) => path.endsWith("outcome.record")).length;
    const history = () => h.reads.filter(([path]) => path === route).length;
    assert.equal(writes(), 1);
    if (["outcome_unknown", "version_conflict"].includes(code)) {
      assert.equal(invalid.length, 0);
      assert.equal(history(), 1);
      if (code === "outcome_unknown") {
        assert.match(content(form), /保存結果を確認できません/);
        assert.doesNotMatch(content(form), /保存できていません/);
      }
      assert.equal(form.querySelector('[name="evidence"]').value, "合成の再評価の根拠");
      await form.onsubmit({preventDefault() {}});
      assert.equal(writes(), 1);
      h.review(() => false);
      await button(form, "画面を更新する").onclick();
      assert.ok(form.isConnected && sandbox.hasEditors(panel));
      h.review(() => true);
      if (lostOnRead) h.answers[route] = () => {throw Object.assign(new Error(), {code: "project_not_allowed"});};
      await button(form, "画面を更新する").onclick();
      await settle();
      assert.equal(history(), 2);
    }
    assert.equal(panel.querySelector("form"), null);
    assert.ok(!sandbox.hasEditors(panel));
    if (lostOnRead || !["outcome_unknown", "version_conflict"].includes(code)) {
      assert.equal(invalid.length, 1);
      assert.doesNotMatch(content(panel), /合成薬|合成の再評価の根拠/);
      assert.equal(button(panel, "再評価を記録"), null);
    }
    assert.equal(writes(), 1);
  } finally {panel.remove(); h.restore();}
}

async function outcomeInvalidation() {
  const h = rxWorkspaceHarness({pharmacist: true}), host = document.createElement("div");
  document.body.append(host);
  try {
    h.answers[route] = sample;
    const panel = sandbox.proposalOutcomes({...proposal, version: 4});
    host.append(panel);
    panel.open = true;
    await panel.ontoggle();
    button(panel, "実施確認を記録").click();
    await settle();
    const form = panel.querySelector("form");
    for (const [key, value] of Object.entries({target: "6:1", result: "unused", precision: "unknown",
      informant: "本人", source_kind: "direct", evidence: "合成の聴取"})) form.querySelector('[name="' + key + '"]').value = value;
    h.review(() => {h.model.actor = 2; return true;});
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.deepEqual(h.posts, []);
    panel.refreshActor();
    assert.equal(panel.querySelector("form"), null);
    h.model.actor = 1;
    h.model.staff[0].qualifications = ["core.clerk"];
    panel.open = true;
    await panel.ontoggle();
    assert.equal(button(panel, "再評価を記録"), null);
    assert.match(content(panel), /実施の記録なし/);
    h.answers[route] = {...sample, items: [{...proposal, inquiry_version: 5}]};
    await panel.ontoggle();
    assert.doesNotMatch(content(panel), /実施の記録なし/);
  } finally {host.remove(); h.restore();}
}

async function specificUse() {
  const h = rxWorkspaceHarness({pharmacist: true}), host = document.createElement("div");
  document.body.append(host);
  try {
    const use = {patient_id: 1, inquiry_id: 3, inquiry_version: 4, version: 1, outcome_id: 21,
      prescription_id: 6, position: 1, drug_name: "合成薬A", observed_at: "2026-12-10T23:55", source_kind: "direct",
      kind: "use", result: "used", evaluator: "合成職員", informant: "本人", evidence: "合成の根拠"};
    const scope = {...use, outcome_id: 19, kind: "scope", result: "included", evidence: "同じ行の反映"};
    const other = {...scope, outcome_id: 20, position: 2, result: "excluded", evidence: "別の処方行"};
    const row = {...proposal, version: 1, history: [scope, other, {...use, review_on: "2026-12-13", round_review_on: "2026-12-15"}]};
    h.answers[route] = {...sample, items: [row]};
    const panel = sandbox.proposalOutcomes({patient_id: 1, inquiry_id: 3, version: 4}, use);
    host.append(panel);
    panel.open = true;
    await panel.ontoggle();
    assert.match(content(panel), /同じ行の反映/);
    assert.doesNotMatch(content(panel), /別の処方行|反映範囲未確認/);
    assert.match(content(panel), /確認予定日　2026-12-13/);
    assert.match(content(panel), /介入回の確認予定日　2026-12-15/);
    button(panel, "この使用回を再評価").click();
    await settle();
    const form = panel.querySelector("form");
    for (const [key, expected] of [["target", "6:1"], ["use_id", "21"]]) {
      const input = form.querySelector('[name="' + key + '"]');
      assert.equal(input.value, expected);
      assert.equal(input.disabled, true);
    }
    h.answers[route] = {...sample, items: [{...row, history: [{...use, replaced_by: 22}]}]};
    await panel.ontoggle();
    assert.equal(button(panel, "この使用回を再評価"), null);
    assert.match(content(panel), /使用回を選び直して/);
    assert.deepEqual(h.posts, []);
  } finally {host.remove(); h.restore();}
}

async function repeatedUses(kind) {
  const h = rxWorkspaceHarness({pharmacist: true}), host = document.createElement("div");
  document.body.append(host);
  try {
    const line = {...proposal.lines[0], line_kind: kind};
    const first = {...line, patient_id: 1, inquiry_id: 3, inquiry_version: 4, version: 1, outcome_id: 21,
      observed_at: "2026-12-10T23:55", source_kind: "direct", kind: "use", result: "used",
      evaluator: "合成薬剤師", informant: "本人", evidence: "合成の根拠"};
    const second = {...first, version: 2, outcome_id: 22, observed_at: "2026-12-11T00:25"};
    const general = {...second, kind: "assessment", version: 3, outcome_id: 23, result: "better", observed_at: "2026-12-11T00:40"};
    const linked = {...general, version: 4, outcome_id: 24, result: "same", use_id: 22};
    const quote = {...second, version: 5, outcome_id: 25, source_kind: "quote", use_id: 21};
    const row = {...proposal, version: 5, lines: [line], history: [first, second, general, linked, quote]};
    h.answers[route] = {...sample, items: [row]};
    const panel = sandbox.proposalOutcomeList(1, () => true);
    host.append(panel);
    panel.open = true;
    await panel.ontoggle();
    const title = panel.querySelector(".rx-headline");
    assert.equal(!!button(panel, "訪問前の1枚で頓用の経過を確認"), kind === "prn");
    assert.equal(title.children.length, 4, "the last desktop column belongs to the disclosure arrow");
    assert.match(content(title), /未評価の使用記録 1件・再評価済み 1件・使用回未特定の再評価あり/);
    assert.doesNotMatch(content(title), /改善|不変/);
    assert.match(content(panel), /使用記録 21　未評価[\s\S]*使用記録 22　不変[\s\S]*使用回未特定　改善/);
    const rows = [...panel.querySelectorAll(".work-history")];
    assert.equal(rows.filter(item => button(item, "この使用回を再評価")).length, 1);
    const entry = rows.find(item => content(item.querySelector("summary")).includes("23:55"));
    button(entry, "この使用回を再評価").click(); await settle();
    const form = entry.querySelector("form");
    const field = key => form.querySelector('[name="' + key + '"]');
    assert.equal(field("use_id").disabled, true);
    assert.equal(field("use_id").value, "21");
    assert.equal(field("target").value, "6:1");
    assert.equal(field("result").value, "");
    const values = {result: "uncertain", item: "合成の観察", informant: "本人", source_kind: "direct",
      evidence: "合成の聴取", observed_at: "2026-12-11T01:10"};
    for (const [key, value] of Object.entries(values)) field(key).value = value;
    h.writes["pharmacy/outcome.record"] = body => ({ok: true, data: {record: {
      ...body.values, patient_id: 1, actor: 1, inquiry_id: 3, version: 6, inquiry_version: 4, outcome_id: 26}}});
    await form.onsubmit({preventDefault() {}}); await settle();
    assert.equal(h.posts.length, 1);
    const [, body] = h.posts[0];
    assert.equal(body.expected_version, 5);
    assert.equal(body.values.use_id, 21);
    assert.equal(body.values.result, "uncertain");
  } finally {host.remove(); h.restore();}
}

async function outcomeProblem() {
  const h = rxWorkspaceHarness({pharmacist: true}), host = document.createElement("div");
  document.body.append(host);
  try {
    const source = {kind: "inquiry", source_id: 3, source_version: "4", proposal_id: 3};
    const original = sandbox.problemOriginal(source, 1);
    host.append(original);
    const panel = original.querySelector("details");
    h.answers[route] = sample;
    panel.open = true;
    await panel.ontoggle();
    assert.match(content(panel), /未評価/);
    assert.equal(button(panel, "再評価を記録"), null);
    assert.equal(sandbox.problemOriginal({...source, proposal_id: null}, 1).querySelector("details"), null);
    assert.deepEqual(h.posts, []);
  } finally {host.remove(); h.restore();}
}

async function recordAnchoredOutcome() {
  const h = rxWorkspaceHarness({pharmacist: true}), host = document.createElement("div");
  document.body.append(host);
  try {
    const rec = {patient_id: 1, record_id: 14, record_version: 2, version: 0, visit_id: 9,
      visit_date: "2026-12-10", summary: "合成の指導", source_kind: "visit_record", cancelled: false,
      lines: [], history: []};
    h.answers[route] = {items: [rec], count: 1, more: false, plans: sample.plans};
    const panel = sandbox.recordOutcomes({patient_id: 1, record_id: 14, version: 2});
    host.append(panel);
    panel.open = true;
    await panel.ontoggle();
    assert.deepEqual(h.reads[0], [route, {patient: 1, filter: "all", record: 14, offset: 0}]);
    assert.match(content(panel), /訪問記録14/);
    assert.equal(button(panel, "反映範囲を記録"), null);
    button(panel, "実施確認を記録").click();
    await settle();
    const form = panel.querySelector("form");
    for (const [key, value] of Object.entries({drug_name: "合成外用薬X", result: "used", precision: "minute",
      observed_at: "2026-12-10T10:30", informant: "本人", source_kind: "direct", evidence: "合成の現認",
      review_on: "2026-12-15"})) form.querySelector('[name="' + key + '"]').value = value;
    h.writes["pharmacy/outcome.record"] = body => ({ok: true, data: {record: {
      ...body.values, patient_id: 1, actor: 1, record_id: 14, record_version: 2, version: 1, outcome_id: 51}}});
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.posts.length, 1);
    const [, body] = h.posts[0];
    assert.equal(body.record_id, 14);
    assert.equal(body.record_version, 2);
    assert.equal(body.id, undefined);
    assert.equal(body.values.drug_name, "合成外用薬X");
    assert.equal(body.values.kind, "use");
    // 訪問記録の版がずれたら照合エラーで表示を拒否する
    h.answers[route] = {items: [{...rec, record_version: 3}], count: 1, more: false, plans: []};
    await panel.ontoggle();
    assert.match(content(panel), /訪問記録の版を照合できません/);
  } finally {host.remove(); h.restore();}
}

module.exports = [
  ...["project_not_allowed", "not_qualified", "http", "version_conflict", "outcome_unknown"].map(code =>
    whenPharmacy(collected("1581 保存結果と権限の再照合 " + code, () => refusedAssessment(code)))),
  whenPharmacy(collected("1581 再照会での権限失効", () => refusedAssessment("outcome_unknown", true))),
  whenPharmacy(collected("1581 postponed visit keeps one uncompleted review", previsitPlan)),
  whenPharmacy(collected("1581 linked problem is read-only", outcomeProblem)),
  whenPharmacy(collected("1581 outcome patient and actor scope", outcomeRead)),
  whenPharmacy(collected("1581 stale proposal and revoked actor", outcomeInvalidation)),
  whenPharmacy(collected("1581 only linked assessments complete a PRN use", () => repeatedUses("prn"))),
  whenPharmacy(collected("1581 repeated regular doses keep independent reviews", () => repeatedUses("regular"))),
  whenPharmacy(collected("1581 one use stays pinned until corrected", specificUse)),
  whenPharmacy(collected("1581 explicit assessment for one selected row", outcomeWrite)),
  whenPharmacy(collected("1581 confirmed visit record anchored intervention", recordAnchoredOutcome))];
