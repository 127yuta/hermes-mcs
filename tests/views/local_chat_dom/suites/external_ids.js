"use strict";
// 外部番号の照合（#634）: 保留の記録と候補の提示、確定の書込みのDOM検査 — 完全合成。
const vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, document, sandbox, settle, content} = require("../runtime");
const {collected} = require("../registry");

const run = code => vm.runInContext(code, sandbox);

function harness(attrs = {}) {
  const home = run("hc"), before = {...home};
  const saved = Object.fromEntries(["api", "hcPost", "reviewAction", "hcMain"].map(name => [name, sandbox[name]]));
  const host = new Element("div");
  document.body.append(host);
  const h = {home, host, asked: [], answers: {}};
  Object.assign(home, {enabled: true, actor: 1, scope: "all",
    staff: [{staff_id: 1, name: "合成 管理者", active: true, admin: true}],
    meta: {qualifications: {}, roles: {}, visit_kinds: {}, modules: [], write_level: "clinical_confirm"}, ...attrs});
  sandbox.api = async (route, params) => {
    h.asked.push([route, {...params}]);
    const answer = h.answers[route];
    if (answer instanceof Error) throw answer;
    return answer?.(params) ?? {};
  };
  sandbox.hcPost = async () => ({ok: true, record: {}});
  sandbox.reviewAction = async () => true;
  h.restore = () => {
    host.remove();
    Object.keys(home).forEach(key => { if (!(key in before)) delete home[key]; });
    Object.assign(home, before);
    for (const [name, value] of Object.entries(saved)) sandbox[name] = value;
  };
  return h;
}

function payload() {
  return {items: [
    {intake_id: 5, source: "nsips:本店", external_number: "X-100", payload_key: "f1",
      name: "合成 花子", kana: "ゴウセイ ハナコ", birth_date: "1950-01-02",
      state: "open", resolved_patient_id: null, note: "", version: 1,
      candidates: [
        {patient_id: 11, name: "合成 花子", kana: "ゴウセイ ハナコ", birth_date: "1950-01-02",
          status: "active", grade: "strong", birth_match: "exact", selected: false},
        {patient_id: 12, name: "合成 花子", kana: "ゴウセイ ハナコ", birth_date: "1950-01-02",
          status: "active", grade: "strong", birth_match: "exact", selected: false}],
      bound: [], ambiguous: true},
    {intake_id: 6, source: "nsips:本店", external_number: "X-200", payload_key: "f2",
      name: "誰もいない", kana: "", birth_date: null,
      state: "open", resolved_patient_id: null, note: "", version: 1,
      candidates: [], bound: [], ambiguous: true},
  ]};
}

async function showOffice(h, data) {
  h.answers["hc/external-intakes"] = () => data;
  const shown = [];
  sandbox.hcMain = node => { h.home.page = node; shown.push(node); };
  sandbox.shell = sandbox.shell || {};
  sandbox.shell.heading = () => {};
  await run("showExternalIdsOffice")();
  await settle();
  return shown[0];
}

async function checkIntakeListAndNoPreselection() {
  const h = harness();
  try {
    const page = await showOffice(h, payload());
    assert(page, "the office page is drawn");
    const text = content(page);
    assert.match(text, /2件の記録が照合を待っています/, "the open records are counted");
    assert.match(text, /X-100（nsips:本店）/, "the number and its source are shown");
    assert.match(text, /候補が複数あります/, "an ambiguous match is told apart");
    assert.match(text, /確かめるまでどれも選ばれていません/, "nothing is preselected");
    assert.match(text, /氏名・かな・生年月日が一致/, "the grade is explained in words");
    assert.match(text, /台帳に一致する患者がいません/, "a record without candidates points at registration");
    const selected = page.querySelectorAll("[name]").filter(node => node.checked);
    assert.equal(selected.length, 0, "no candidate is checked beforehand");
  } finally { h.restore(); delete sandbox.hcMain; }
}

async function checkConfirmIsReviewedWrite() {
  const h = harness();
  try {
    const page = await showOffice(h, payload());
    const picks = page.querySelectorAll("button").filter(node => node.textContent.includes("この患者に結ぶ"));
    assert.equal(picks.length, 2, "each candidate offers its own explicit choice");
    const ops = [];
    sandbox.hcPost = async (op, body) => { ops.push({op, body}); return {ok: true, record: {}}; };
    picks[0].onclick();
    await settle();
    const submitted = ops.find(one => one?.op === "external-id.confirm");
    assert(submitted, "the binding is written with external-id.confirm");
    assert.equal(submitted.body.intake_id, 5);
    assert.equal(submitted.body.patient_id, 11);
    assert.equal(submitted.body.expected_version, 1, "the write carries the read version");
  } finally { h.restore(); delete sandbox.hcMain; }
}

async function checkDismissIsReviewedWrite() {
  const h = harness();
  try {
    const page = await showOffice(h, payload());
    const buttons = page.querySelectorAll("button").filter(node => node.textContent.includes("対象外にする"));
    assert(buttons.length > 0, "a record can be set aside without binding");
    const ops = [];
    sandbox.hcPost = async (op, body) => { ops.push({op, body}); return {ok: true, record: {}}; };
    buttons[0].onclick();
    await settle();
    const submitted = ops.find(one => one?.op === "external-intake.dismiss");
    assert(submitted, "dismissing is a reviewed write");
    assert.equal(submitted.body.intake_id, 5);
  } finally { h.restore(); delete sandbox.hcMain; }
}

async function checkReadFailure() {
  const h = harness();
  try {
    const page = await showOffice(h, null);
    assert.match(content(page), /読み込めませんでした/, "a failed read is shown as one");
    assert(!/照合を待っている記録はありません/.test(content(page)), "a failure never claims nothing waits");
  } finally { h.restore(); delete sandbox.hcMain; }
}

module.exports = [
  collected("external ids list and no preselection", checkIntakeListAndNoPreselection),
  collected("external id confirm is a reviewed write", checkConfirmIsReviewedWrite),
  collected("external intake dismiss is a reviewed write", checkDismissIsReviewedWrite),
  collected("external ids read failure", checkReadFailure),
];
