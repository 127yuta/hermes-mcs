"use strict";
// 単一建物の人数の見える化（#577）のDOM検査 — 完全合成。
const vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, document, sandbox, settle, content} = require("../runtime");
const {collected} = require("../registry");

const run = code => vm.runInContext(code, sandbox);

function harness() {
  const home = run("hc"), before = {...home};
  const saved = Object.fromEntries(["api", "hcPost", "reviewAction", "hcMain"].map(name => [name, sandbox[name]]));
  const host = new Element("div");
  document.body.append(host);
  const h = {home, host, answers: {}};
  Object.assign(home, {enabled: true, actor: 1, scope: "all",
    staff: [{staff_id: 1, name: "合成 管理者", active: true, admin: true}],
    meta: {qualifications: {}, roles: {}, visit_kinds: {}, modules: [], write_level: "clinical_confirm"}});
  sandbox.api = async (route, params) => {
    const answer = h.answers[route];
    if (answer instanceof Error) throw answer;
    return answer?.(params) ?? {};
  };
  sandbox.hcPost = async () => ({ok: true});
  sandbox.reviewAction = async () => true;
  h.restore = () => {
    host.remove();
    Object.keys(home).forEach(key => { if (!(key in before)) delete home[key]; });
    Object.assign(home, before);
    for (const [name, value] of Object.entries(saved)) sandbox[name] = value;
  };
  return h;
}

const DATA = {month: "2026-06", kinds: ["pharmacy.home_visit"], previous: {5: 8},
  items: [{facility_id: 5, name: "合成施設", residents: 9, planned: 3, done: 6, tier: "2〜9人",
    to_next_tier: 1, patient_ids: [1, 2]}],
  mid_month_changes: [{patient_id: 1, facility_id: 5, kind: "入居", "on": "2026-06-15"}],
  note: "区分の人数は参考の表示です。"};

async function showOffice(h, answer) {
  h.answers["hc/building-counts"] = () => answer;
  const shown = [];
  sandbox.hcMain = node => { h.home.page = node; shown.push(node); };
  sandbox.shell = sandbox.shell || {};
  sandbox.shell.heading = () => {};
  await run("showBuildingCountsOffice")();
  await settle();
  await settle();
  return shown[0];
}

async function checkCountsAndTiers() {
  const h = harness();
  try {
    const page = await showOffice(h, DATA);
    const text = content(page);
    assert.match(text, /合成施設 — 9人（2〜9人の区分）/, "人数と区分");
    assert.match(text, /あと1人で次の区分/, "境目までの人数");
    assert.match(text, /実施 6人 ・ 予定 3人/, "実施と予定を分ける");
    assert.match(text, /前の月は 8人/, "前月との違い");
    assert.match(text, /算定の可否はレセコンと人が確かめます/, "算定を断定しない");
    assert.match(text, /入居の予定・記録あり/, "月の途中の入退去");
  } finally { h.restore(); }
}

async function checkEmptyAndUndeclared() {
  const h = harness();
  try {
    const empty = await showOffice(h, {...DATA, items: [], mid_month_changes: []});
    assert.match(content(empty), /この月に訪問のある建物はありません/, "0件の表示");
  } finally { h.restore(); }
  const h2 = harness();
  try {
    const page = await showOffice(h2, {...DATA, kinds: []});
    assert.match(content(page), /宣言がありません/, "宣言なしでは数えない");
  } finally { h2.restore(); }
}

module.exports = [
  collected("building counts show tiers and split planned from done", checkCountsAndTiers),
  collected("empty month and no declaration", checkEmptyAndUndeclared),
];
