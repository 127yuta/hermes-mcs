"use strict";
// 災害のときに確かめる患者の一覧（#666）のDOM検査 — 完全合成。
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
  sandbox.hcPost = async (op, body) => { h.posted.push({op, body}); return {ok: true}; };
  sandbox.reviewAction = async () => true;
  h.restore = () => {
    host.remove();
    Object.keys(home).forEach(key => { if (!(key in before)) delete home[key]; });
    Object.assign(home, before);
    for (const [name, value] of Object.entries(saved)) sandbox[name] = value;
  };
  return h;
}

const DISASTERS = {items: [
  {disaster_id: 1, name: "合成地震", kind: "drill", kind_label: "訓練", started_on: "2026-06-01",
    ended_on: null, version: 1},
]};
const ROSTER = {disaster_id: 1, counts: {unconfirmed: 1, reached: 1, unreachable: 0, visited: 0}, total: 2,
  items: [
    {patient_id: 11, name: "患者A", safety: true, tags: [], status: "unconfirmed", status_label: "未確認",
      note: "", contact: "000", keyperson: "", address: "合成町1", annotations: ["入院中"], patient_status: "active"},
    {patient_id: 12, name: "患者B", safety: false, tags: [], status: "reached", status_label: "連絡がついた",
      note: "電話", contact: "111", keyperson: "", address: "合成町2", annotations: [], patient_status: "active"},
  ]};

async function showOffice(h) {
  h.answers["hc/disasters"] = () => DISASTERS;
  h.answers["hc/disaster-roster"] = () => ROSTER;
  const shown = [];
  sandbox.hcMain = node => { h.home.page = node; shown.push(node); };
  sandbox.shell = sandbox.shell || {};
  sandbox.shell.heading = () => {};
  await run("showDisastersOffice")();
  await settle();
  await settle();
  return shown[0];
}

async function checkRosterAndRecord() {
  const h = harness();
  {
    const page = await showOffice(h);
    assert.match(content(page), /合成地震/, "災害の名前が出る");
    const openButtons = page.querySelectorAll(".disaster-open");
    assert.equal(openButtons.length, 1);
    openButtons[0].onclick();
    await settle();
    await settle();
    assert.match(content(page), /未確認 1 ・ 連絡がついた 1/, "件数が出る");
    assert.match(content(page), /安否の結果ではありません/, "未確認を断定しない注記");
    assert.match(content(page), /入院中/, "入院の注記で消さない");
    const reasons = Array.from(page.querySelectorAll("input")).filter(one => one.placeholder === "経緯（必須）");
    const buttons = page.querySelectorAll(".disaster-record");
    assert.ok(buttons.length >= 3, "結果のボタンがある");
    buttons[0].onclick();
    assert.equal(h.posted.length, 0, "経緯なしでは送らない");
    reasons[0].value = "電話で確認";
    buttons[0].onclick();
    await settle();
    assert.equal(h.posted.length, 1);
    assert.equal(h.posted[0].op, "disaster.record");
    assert.equal(h.posted[0].body.values.reason, "電話で確認");
  }
  h.restore();
}

async function checkEmptyList() {
  const h = harness();
  {
    h.answers["hc/disasters"] = () => ({items: []});
    const shown = [];
    sandbox.hcMain = node => { h.home.page = node; shown.push(node); };
    sandbox.shell = sandbox.shell || {};
    sandbox.shell.heading = () => {};
    await run("showDisastersOffice")();
    await settle();
    await settle();
    assert.match(content(shown[0]), /まだ災害・訓練の記録はありません/, "0件の表示");
  }
  h.restore();
}

module.exports = [
  collected("roster counts and record needs a reason", checkRosterAndRecord),
  collected("empty disaster list", checkEmptyList),
];
