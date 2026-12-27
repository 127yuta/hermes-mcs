"use strict";
// Synthetic visits, no fetches or writes outside this harness.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {sandbox, content, settle, find, findAll, document} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxWorkspaceHarness} = require("../rx_support");
const run = code => vm.runInContext(code, sandbox);

async function checkDischargeRead() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const data = {patient_id: 1, counts: {pending: 1, unassigned: 1}, items: [
      {root_id: 2, entry_id: 2, version: 1, patient_id: 1, state: "inquiring", transition_id: 1, stale: true,
        details: {drug: "合成の旧規格", observed: "合成薬あり", used: "未使用", remaining: "0", unit: "錠"}},
      {root_id: 1, entry_id: 1, version: 1, patient_id: 1, state: "schedule", details: {hospital: "合成病院"}},
    ]};
    const panel = run("pharmacyDischarge")(1, () => true, {...data.counts, verify_posts: 2});
    assert.match(content(panel), /投稿の再照合待ち 2件/);
    assert.match(content(panel), /未解決 1件.*担当未定 1件/);
    assert.deepEqual(h.reads, []);
    h.answers["hc/pharmacy/discharge"] = data;
    panel.open = true;
    await panel.ontoggle();
    assert.match(content(panel), /合成の旧規格.*再確認が必要/s);
    assert.match(content(panel), /実際の使い方.*未使用/s);
    assert.doesNotMatch(content(panel), /投稿の再照合待ち/);
    h.answers["hc/pharmacy/discharge"] = {patient_id: 1, meetings: [{meeting_id: 3, version: 4, meeting_date: "2026-12-23"}],
      posts: {state: "ok", items: [{kind: "post", source_id: 8, row_key: 11, source_version: "new",
        recorded: "2026-12-25T12:00", situation: "合成の資料"}]}};
    const choices = await run("dischargeSources")(1, {post_stale: true, details: {meeting_id: 3, meeting_version: 2}});
    assert.equal(choices.defaults.message, "pending");
    assert.equal(choices.defaults.meeting, "pending");
    assert.equal(choices.references.get("11:8").source_version, "new");
    panel.open = false;
    await panel.ontoggle();
    assert.doesNotMatch(content(panel), /合成の旧規格/);
    let resolve;
    h.answers["hc/pharmacy/discharge"] = () => new Promise(done => {resolve = done;});
    panel.open = true;
    const late = panel.ontoggle();
    await settle();
    panel.refreshActorRead();
    resolve(data);
    await late;
    assert.doesNotMatch(content(panel), /合成の旧規格|担当未定 1件/);
    assert.deepEqual(h.posts, []);
  } finally {h.restore();}
}
async function checkDischargeInquiryOwner() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    h.answers["hc/pharmacy/prescriptions"] = {items: []};
    h.answers["hc/pharmacy/inquiries"] = {items: [{patient_id: 1, inquiry_id: 7, version: 3,
      status: "sent", target_drug: "合成薬", answer: "元の退院の回答"}]};
    h.answers["hc/pharmacy/discharge"] = {patient_id: 1, items: [], inquiry_owners: [{inquiry_id: 7, transition_id: 1, root_id: 2}]};
    for (const [header, line, allowed] of [[1, 2, true], [1, 3, false], [4, 5, false]]) {
      const choices = await run("dischargeChoices")(1, {root_id: line, details: {}}, {root_id: header, version: 1});
      const list = choices.spec.find(([key]) => key === "inquiry")[3];
      assert.equal(Object.hasOwn(list, "7:3"), allowed);
    }
    assert.deepEqual(h.posts, []);
  } finally {h.restore();}
}

async function checkSymptoms() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const timeline = JSON.parse(JSON.stringify(require("../../../fixtures/drug_timeline_reply.json").reply));
    const {from, to} = timeline, patient_id = 1;
    const base = {patient_id, source: "outcome", version: 1, recorded_at: 1798359000, drug_key: timeline.rows[0].key,
      drug_name: "合成薬", route: "経口", day: from, observed_at: from + "T23:55", kind: "use", result: "used",
      source_kind: "direct", outcome_id: 11, inquiry_id: 19, inquiry_version: 2, reference: "current", text: "合成の確認"};
    const items = [base, {...base, source_kind: "quote", day: to, observed_at: to, outcome_id: 12, use_id: 11, excluded: "quote"},
      {...base, day: to, observed_at: to, outcome_id: 13, kind: "assessment", item: "痛み", scale: "NRS", value: "0",
        result: "better"}, {...base, day: to, observed_at: to, outcome_id: 14, kind: "assessment", item: "痛み",
        scale: "合成尺度", value: "3", unit: "点", result: "same", use_id: 11}];
    const data = {patient_id, from, to, items, timeline, uses_available: true,
      coverage: {state: "partial", pending: 1, attachments: 2, as_of: 1798359000}};
    const panel = run("pharmacySymptoms")(1, () => true);
    const route = "hc/pharmacy/symptoms";
    assert.deepEqual(h.reads, []);
    h.answers[route] = p => p.detail ? {patient_id, reference: p.detail, text: "合成の原文"} : data;
    panel.open = true;
    await panel.ontoggle();
    assert.match(content(panel), /未解析の投稿 1件.*未解析の添付 2件/s);
    assert.match(content(panel), /実使用 1回.*引用 1件/s);
    assert.match(content(panel), /NRS 0.*対象の使用回は不明.*合成尺度 3 点.*対象の使用/s);
    assert.match(content(panel), /処方の記録が無い期間/);
    assert.match(content(panel), /この使用回の再評価/);
    const [drug, date] = findAll(panel, n => n.tagName === "select");
    drug.value = base.drug_key; date.value = from; date.onchange();
    assert.doesNotMatch(content(panel), /NRS 0/);
    const origin = find(panel, n => n.tagName === "summary" && n.textContent === "元の記録");
    origin.focus();
    origin.parentNode.open = true; await origin.parentNode.ontoggle();
    assert.match(content(panel), /合成の原文/);
    assert.deepEqual(h.reads.at(-1), [route, {patient: 1, from, to, detail: "current"}]);
    origin.parentNode.open = false; await origin.parentNode.ontoggle();
    assert.doesNotMatch(content(panel), /合成の原文/);
    assert.equal(document.activeElement, origin);
    assert.equal(drug.value, base.drug_key);
    assert.equal(date.value, from);
    h.answers[route] = () => Promise.reject(Object.assign(new Error("拒否"), {code: "project_not_allowed"}));
    origin.parentNode.open = true; await origin.parentNode.ontoggle();
    assert.doesNotMatch(content(panel), /実使用 1回|合成の確認/);
    let finish;
    h.answers[route] = () => new Promise(resolve => {finish = resolve;});
    panel.open = true;
    const pending = panel.ontoggle();
    await settle();
    run("hc.patient = 2");
    finish(data); await pending;
    assert.doesNotMatch(content(panel), /実使用 1回|合成の確認/);
    assert.deepEqual(h.posts, []);
  } finally {h.restore();}
}

async function checkAcrossMidnight() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const from = "2026-12-26", to = "2026-12-27";
    const base = {patient_id: 1, source: "outcome", drug_name: "合成錠", drug_key: "name:合成錠", day: from,
      outcome_id: 1, observed_at: from + "T23:55", version: 1, precision: "minute", kind: "use", result: "used"};
    const next = {...base, day: to, observed_at: to + "T00:12", use_id: 1, use_version: 1,
      use_observed_at: base.observed_at, use_precision: "minute"};
    const items = [base, {...base, observed_at: from, outcome_id: 2, precision: "day"},
      {...base, observed_at: from + "T16:00", outcome_id: 3},
      {...base, kind: "instruction", excluded: "instruction", source: "prescription", outcome_id: null},
      {...next, outcome_id: 4, kind: "assessment", result: "better", value: "0", scale: "NRS"},
      {...next, outcome_id: 5, excluded: "quote"}, {...next, outcome_id: 6, excluded: "quote", use_id: null, review_needed: true}];
    const data = {patient_id: 1, from, to, items, uses_available: true, coverage: {state: "missing"},
      timeline: {prescriptions: [], rows: [], absences: [], today: to}};
    const panel = run("pharmacySymptoms")(1, () => true);
    h.answers["hc/pharmacy/symptoms"] = p => p.from === to ? {...data, from: to, items: items.slice(4)} : data;
    panel.open = true;
    await panel.ontoggle();
    assert.match(content(panel), /実使用 3回.*時刻まで確認 2回.*日付のみ 1回/s);
    assert.match(content(panel), /指示のみ・実使用未確認 1件.*引用 1件.*要確認 1件.*引用元の使用回を未特定/s);
    const [, day] = findAll(panel, n => n.tagName === "select");
    day.value = to; day.onchange();
    assert.doesNotMatch(content(panel), /実使用 [0-9]+回/);
    assert.match(content(panel), /頓用の実使用は未確認.*NRS 0.*対象の使用 2026-12-26 23:55/s);
    assert.equal(h.reads.length, 1);
    day.value = ""; day.onchange();
    assert.match(content(panel), /実使用 3回/);
    find(panel, n => n.type === "date").value = to;
    find(panel, n => n.tagName === "form").onsubmit({preventDefault() {}});
    await settle();
    assert.doesNotMatch(content(panel), /実使用 [0-9]+回/);
    assert.match(content(panel), /頓用の実使用は未確認.*対象の使用 2026-12-26 23:55（使用記録 1 ・ 第1版 ・ 期間外・回数外）/s);
    assert.deepEqual(h.posts, []);
  } finally {h.restore();}
}

function checkUseGaps() {
  const render = (rows, available = true) => content(run("symptomSummary")({uses_available: available}, rows, ""));
  const unused = {kind: "use", excluded: "unused", observed_at: "2026-12-26", source_kind: "direct", line_kind: "prn"};
  assert.match(render([], false), /実使用の記録は未取得/);
  const a = {...unused, drug_name: "合成薬A", day: "2026-12-26", observed_at: "2026-12-26T23:55", precision: "minute"};
  const b = {kind: "instruction", excluded: "instruction", drug_name: "合成薬B", day: "2026-12-27"};
  for (const rows of [[unused], [a], [a, b], [a, {...b, day: a.day}], [a, {...b, drug_name: a.drug_name}]]) {
    assert.match(render(rows), /頓用の実使用は未確認.*未使用 1件/s);
    assert.doesNotMatch(render(rows), /実使用 0回/);
  }
  assert.match(render([a, b]), /指示のみ・実使用未確認 1件/);
  const detail = row => content(run("symptomEvents")({items: [row]}, [row], {}));
  assert.match(detail(a), /23:55.*この記録で未使用を確認.*合成薬A/s);
  assert.doesNotMatch(detail({...a, source_kind: "reported"}), /未使用を確認/);
  for (const rows of [[], [{kind: "instruction", excluded: "instruction"}], [{...unused, line_kind: "regular"}],
    [{...unused, observed_at: ""}], [{...unused, source_kind: "unknown"}], [unused, {kind: "mention", review_needed: true}]]) {
    assert.match(render(rows), /実使用は未確認/);
    assert.doesNotMatch(render(rows), /実使用 0回/);
  }
}

async function checkOutcomeRefresh() {
  const h = rxWorkspaceHarness({pharmacist: true}), host = document.createElement("div");
  document.body.append(host);
  try {
    const day = "2026-12-21", patient_id = 1, inquiry_id = 3, inquiry_version = 2;
    const use = {patient_id, inquiry_id, inquiry_version, prescription_id: 6, position: 1,
      drug_name: "合成薬", version: 1, outcome_id: 11, day, source: "outcome", kind: "use", result: "used",
      precision: "minute", observed_at: day + "T09:00", source_kind: "direct", informant: "本人", evidence: "合成の確認",
      review_on: "", actor: 1, evaluator: "合成職員", use_id: null, text: "合成の確認"};
    const review = {...use, kind: "assessment", version: 2, outcome_id: 12, result: "better", use_id: 11,
      use_valid: true, observed_at: day + "T10:00", item: "痛み", scale: "NRS", value: "1"};
    const row = {...use, scene: "prn", timing: "prn", prescription_version: 1, events: [], observations: []};
    const timeline = {rows: [], prescriptions: [], absences: [], today: day};
    const entry = {inquiry_id, inquiry_version, patient_id, prescription_id: 6, status: "sent", sent_at: day + "T08:00",
      content: "合成の提案", target_version: 1, lines: [{...use, line_kind: "prn"}], history: [use, review], version: 2};
    const daily = "hc/pharmacy/life-timeline", symptoms = "hc/pharmacy/symptoms";
    h.answers["hc/pharmacy/outcomes"] = () => ({items: [entry], count: 1, plans: []});
    h.answers[daily] = () => ({day, patient_id, rules: [], exceptions: [], unmatched: [],
      items: [{...row, uses: entry.history[0].result === "used" ? [use] : [], reports: entry.history.slice(1)}]});
    h.answers[symptoms] = () => ({patient_id, from: day, to: day, uses_available: true, timeline,
      coverage: {state: "missing"}, items: entry.history});
    h.writes["pharmacy/outcome.record"] = body => {
      const index = entry.history.findIndex(e => e.outcome_id === body.supersedes);
      const record = {...entry.history[index], ...body.values, outcome_id: 13 + h.posts.length, version: ++entry.version};
      if (record.result === "unused") record.excluded = "unused";
      entry.history[index] = record;
      return {ok: true, data: {record}};
    };
    const left = run("pharmacyLifeTimeline")(patient_id, () => true), right = run("pharmacySymptoms")(patient_id, () => true);
    host.append(left, right);
    for (const panel of [left, right]) {panel.open = true; await panel.ontoggle();}
    assert.match(content(right), /NRS 1/);
    const save = async (parent, name, label, result, value) => {
      const child = find(parent, n => n.tagName === "summary" && n.textContent === name).parentNode;
      child.open = true; await child.ontoggle();
      find(child, n => n.tagName === "button" && n.textContent === label).click();
      await settle();
      const form = child.querySelector("form");
      form.querySelector('[name="result"]').value = result;
      form.querySelector('[name="reason"]').value = "合成の訂正";
      if (value) form.querySelector('[name="value"]').value = value;
      await form.onsubmit({preventDefault() {}});
      await settle();
    };
    await save(right, "この使用回の再評価", "記録12を訂正", "worse", "6");
    for (const panel of [left, right]) {
      assert.match(content(panel), /NRS 6/);
      assert.doesNotMatch(content(panel), /NRS 1/);
    }
    await save(left, "この提案の実施確認・再評価", "記録11を訂正", "unused");
    assert.match(content(left.querySelector(".life-use")), /実際の使用.*未確認/s);
    assert.match(content(right), /頓用の実使用は未確認/);
    assert.equal(h.posts.length, 2);
    for (const route of [daily, symptoms]) assert.equal(h.reads.filter(([r]) => r === route).length, 3);
  } finally {host.remove(); h.restore();}
}

module.exports = [
  whenPharmacy(collected("930 refreshes both open timelines after a linked correction", checkOutcomeRefresh)),
  whenPharmacy(collected("930 distinguishes unavailable, unknown and direct nonuse", checkUseGaps)),
  whenPharmacy(collected("930 separates daily counts, ambiguous reposts and earlier use references", checkAcrossMidnight)),
  whenPharmacy(collected("930 symptoms preserve evidence and reject stale responses", checkSymptoms)),
  whenPharmacy(collected("929 discharge inquiry owner", checkDischargeInquiryOwner)),
  whenPharmacy(collected("929 discharge releases old records", checkDischargeRead)),
];
