"use strict";
const vm = require("node:vm"), assert = require("node:assert/strict");
const {document, sandbox, content, button, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const DAY = "2026-12-23";

async function workday(check) {
  const home = vm.runInContext("hc", sandbox), before = {...home};
  const host = sandbox.el("main"), signal = new AbortController();
  const saved = {api: sandbox.api, AbortController: sandbox.AbortController, openRegisterSearchHit: sandbox.openRegisterSearchHit};
  const calls = [], moves = [], hidden = document.hidden, active = document.activeElement;
  const staff = [{staff_id: 1, active: true, name: "合成 甲", qualifications: ["pharmacy.pharmacist"]}];
  Object.assign(home, {page: host, mode: "today", actor: 1, patient: null, scope: "all", todayPlaces: new Map(),
    readOnly: false, enabled: true, staff, resident: true, meta: {write_level: "clinical_confirm"}});
  sandbox.AbortController = AbortController;
  sandbox.openRegisterSearchHit = (...args) => moves.push(args);
  const rows = [{kind: "order", id: 3, prescription: 8, current_version: 2, label: "旧版で準備", staff: "合成 甲"},
    {kind: "contact", id: 4, label: "折返し", time: "14:00", due: DAY, recipient: "合成A院"},
    {kind: "document", id: 5, label: "提供先の再確認", recipient: "合成B院", organization: 19},
    {kind: "assessment", id: 6, label: "提案後の再評価", inquiry_id: 2, inquiry_version: 2, due: DAY}].map(
    r => ({patient_id: 1, patient: "合成 同姓甲", version: 1, ...r}));
  const reply = items => ({items, patients: 1, total: items.length, date: DAY, visits: 2});
  sandbox.api = async (route, params, {signal}) => {
    assert.equal(route, "hc/pharmacy/change-worklist");
    calls.push({params, signal});
    if (params.visits) return reply(params.visits.split(",").map(id => ({...rows[0], for_visit: +id})));
    return reply(rows.filter(row => params.owner === "mine" ? row.staff : params.owner === "unassigned" ? !row.staff : true));
  };
  document.body.append(host);
  try {await check({home, host, calls, moves, rows, reply, signal: signal.signal});}
  finally {
    signal.abort();
    host.remove();
    Object.assign(home, before);
    Object.assign(sandbox, saved);
    document.hidden = hidden;
    document.activeElement = active;
  }
}

async function worklistBoard() {
  await workday(async ({host, signal, calls, moves}) => {
    const panel = sandbox.todayChangeWork(signal, null, null, sandbox.todayBoardPlace);
    host.append(panel.box);
    await panel.load(DAY);
    assert.equal(calls.length, 1);
    assert.match(content(host), /期限の記録なし/);
    assert.match(content(host), /1人.*作業4件/);
    button(host, "旧版で準備　処方 8").onclick();
    assert.equal(moves[0][0].prescription_id, 8);
    assert.equal(moves[0][0].patient_id, 1);
    button(host, "提供先の再確認　合成B院　文書 5").onclick();
    assert.equal(moves[1][0].document_id, 5);
    assert.equal(moves[1][2].workTarget.organization, 19);
    await button(host, "自分").onclick();
    assert.equal(calls.at(-1).params.owner, "mine");
    assert.match(content(host), /作業1件/);
    assert.doesNotMatch(content(host), /折返し/);
    await button(host, "未割当").onclick();
    assert.match(content(host), /14:00/);
    assert.doesNotMatch(content(host), /旧版で準備/);
    assert.equal(calls.length, 3);
  });
}

async function changeScope() {
  await workday(async ({home, host, signal, calls, rows, reply}) => {
    const panel = sandbox.todayChangeWork(signal, null, null, sandbox.todayBoardPlace);
    host.append(panel.box);
    document.hidden = true;
    await panel.load(DAY);
    assert.equal(calls.length, 0);
    document.hidden = false;
    let finish;
    sandbox.api = () => new Promise(resolve => {finish = resolve;});
    const delayed = panel.load(DAY);
    home.actor = 2;
    await panel.load(DAY);
    finish(reply(rows));
    await delayed;
    assert.doesNotMatch(content(host), /合成|作業4件/);
  });
}

async function visitBatch() {
  await workday(async ({home, host, calls, moves}) => {
    home.mode = "visits";
    for (const id of [3, 4]) sandbox.appendScheduleWork(host,
      {visit_id: id, visit_date: DAY, patient_id: 1, status: "planned"});
    await settle();
    assert.equal(calls.length, 1);
    assert.equal(calls[0].params.visits, "3,4");
    assert.equal(host.querySelectorAll("button").length, 2);
    host.querySelector("button").onclick();
    assert.equal(moves[0][0].prescription_id, 8);
    home.actor = 2;
    host.querySelector("button").onclick();
    assert.equal(moves.length, 1);
  });
}

module.exports = [
  whenPharmacy(collected("1588 正本と期限を読み、担当ごとに再照会して同じ宛先へ戻る", worklistBoard)),
  whenPharmacy(collected("1588 非表示と職員交代を越えて旧患者を表示しない", changeScope)),
  whenPharmacy(collected("1588 同日再訪を一括で読み職員交代後は開かない", visitBatch)),
];
