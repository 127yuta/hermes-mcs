"use strict";
// 依頼の記録と月ごとの数字（#669）のDOM検査 — 完全合成。
const vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, document, sandbox, settle, content} = require("../runtime");
const {collected} = require("../registry");

const run = code => vm.runInContext(code, sandbox);

function harness() {
  const home = run("hc"), before = {...home};
  const saved = Object.fromEntries(["api", "hcPost", "reviewAction", "hcMain"].map(name => [name, sandbox[name]]));
  const host = new Element("div");
  document.body.append(host);
  const h = {home, host, asked: [], answers: {}, posted: []};
  Object.assign(home, {enabled: true, actor: 1, scope: "all",
    staff: [{staff_id: 1, name: "合成 管理者", active: true, admin: true}],
    meta: {qualifications: {}, roles: {}, visit_kinds: {}, modules: [], write_level: "clinical_confirm"}});
  sandbox.api = async (route, params) => {
    h.asked.push([route, {...params}]);
    const answer = h.answers[route];
    if (answer instanceof Error) throw answer;
    return answer?.(params) ?? {};
  };
  sandbox.hcPost = async (op, body) => { h.posted.push({op, body}); return {ok: true, record: {}}; };
  sandbox.reviewAction = async () => true;
  h.restore = () => {
    host.remove();
    Object.keys(home).forEach(key => { if (!(key in before)) delete home[key]; });
    Object.assign(home, before);
    for (const [name, value] of Object.entries(saved)) sandbox[name] = value;
  };
  return h;
}

const ITEMS = {items: [
  {referral_id: 1, name: "合成 相談者", source_org: "見本病院", referral_date: "2026-06-01", stage: "consultation",
    version: 1, decline_reason: null},
  {referral_id: 2, name: "合成 見送り", source_org: "", referral_date: "2026-05-01", stage: "declined",
    version: 2, decline_reason: "capacity"},
], declined_matches: []};

const MONTHLY = {basis: "台帳の今の記録から数えた数", missing_source: 3, months: [
  {month: "2026-06", new_patients: 2, ended_patients: 1, active_patients: 20, visits_done: 30, visits_home: 22,
    visits_facility: 8, referrals_received: 2, referrals_by_source: {"見本病院": 2}, started: 1,
    days_to_start: {median: 10, count: 1}, visits_by_kind: {}},
]};

async function showOffice(h) {
  h.answers["hc/referrals"] = () => ITEMS;
  h.answers["hc/office-monthly"] = () => MONTHLY;
  const shown = [];
  sandbox.hcMain = node => { h.home.page = node; shown.push(node); };
  sandbox.shell = sandbox.shell || {};
  sandbox.shell.heading = () => {};
  await run("showReferralsOffice")();
  await settle();
  await settle();
  return shown[0];
}

async function checkInquiriesAndNumbers() {
  const h = harness();
  try {
    const page = await showOffice(h);
    assert(page, "the office page is drawn");
    const text = content(page);
    assert.match(text, /合成 相談者/, "the open inquiry is shown");
    assert.match(text, /見本病院から/, "the source is named");
    assert.match(text, /合成 見送り/, "the declined inquiry is kept visible");
    assert.match(text, /受け入れ不能/, "the decline reason is told");
    assert.match(text, /相談の段階では患者の一覧に入りません/, "the patient-table separation is told");
    assert.match(text, /新規 2人 ・ 終了 1人 ・ 活動中 20人/, "the monthly numbers are shown");
    assert.match(text, /職員ごとの数字は出しません/, "per-staff numbers are absent by design");
    assert.match(text, /未入力/, "patients without a referral count as missing, not sourceless");
  } finally { h.restore(); }
}

async function checkDeclineNeedsAReasonAndCreatePosts() {
  const h = harness();
  try {
    const page = await showOffice(h);
    const decline = Array.from(page.querySelectorAll("button")).find(one => one.textContent === "見送りにする");
    assert(decline, "the decline button exists");
    assert.equal(decline.disabled, true, "no decline without choosing a reason");
    // create form posts only the inquiry fields; it never makes a patient
    const form = page.querySelector("form");
    const input = form.querySelector("input");
    input.value = "合成 新規依頼";
    form.onsubmit?.({preventDefault() {}});
    await settle();
    const created = h.posted.find(one => one.op === "referral.create");
    assert(created, "the create write is posted");
    assert.equal(created.body.values.name, "合成 新規依頼");
    assert(!("patient_id" in created.body.values), "no patient is created or bound here");
  } finally { h.restore(); }
}

module.exports = [
  collected("referral inquiries and monthly numbers", checkInquiriesAndNumbers),
  collected("decline needs a reason and create posts inquiry only", checkDeclineNeedsAReasonAndCreatePosts),
];
