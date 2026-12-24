"use strict";
const vm = require("node:vm"), assert = require("node:assert/strict");
const {document, sandbox, button, content, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");

async function reportOutputs() {
  const hc = vm.runInContext("hc", sandbox), before = {...hc};
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction,
    showPrintPreview: sandbox.showPrintPreview};
  const host = document.createElement("div");
  document.body.append(host);
  const row = (n, contact = 2) => ({patient_name: "合成 " + n, patient_id: n, visit_id: n, document_id: n,
    organization_id: 1, contact_id: contact, recipient: "合成 宛先", status: "confirmed", version: 4,
    confirmed_version: 2, digest: "合成" + n, message: "出力の記録が見つかりません", chart_copied: true,
    chart_copied_on: "2026-12-01"});
  const response = ({from, to}, rows) => ({from, to, items: rows.map(item => ({...item, visit_date: from})),
    missing_visit_count: rows.length});
  let rows = [row(1), row(2), row(3, 3)], prints = 0, fail = "version_conflict", sent, review;
  try {
    Object.assign(hc, {actor: 1, enabled: true, readOnly: false, officeWide: true, scope: "all", printSheet: null});
    sandbox.api = async (route, params) => response(params, rows);
    sandbox.reviewAction = async request => {review = request; return true;};
    sandbox.hcPost = async (op, body, {verify}) => {
      assert.equal(op, "document.output-bundle");
      sent = Array.from(body.documents, item => item.id);
      if (fail) throw Object.assign(new Error(), {code: fail, batchIndex: 2});
      const records = sent.map(id => ({...rows[id - 1], output_id: id, current: true, kind: "pharmacy.visit_report",
        form: [], values: {}, recipient: {organization_id: 1, contact_id: 2}}));
      assert.ok(verify({records}));
      assert.ok(!verify({records: records.slice(1)}));
      assert.ok(!verify({records: records.map(r => ({...r, recipient: {organization_id: 1, contact_id: 3}}))}));
      return {records};
    };
    sandbox.showPrintPreview = (title, trigger, ...papers) => {prints++; assert.equal(papers.length, 2);};
    const panel = sandbox.pharmacyReportOutputs("2026-12");
    host.append(panel);
    await settle();
    assert.match(content(panel), /薬歴へ写した日/);
    const daily = button(panel, "1日ぶんの印刷");
    await daily.onclick();
    assert.equal(panel.querySelectorAll(".report-group").length, 2);
    const print = button(panel, "選択した報告を確認");
    await print.onclick();
    assert.deepEqual(sent, [1, 2]);
    assert.match(review.title, /2件/);
    assert.equal(prints, 0);
    assert.match(content(panel.querySelector(".record-result")), /文書 2.*変わりました/);
    fail = "check_required";
    await print.onclick();
    assert.equal(prints, 0);
    assert.match(content(panel.querySelector(".record-result")), /文書 2.*1件ずつ/);
    assert.ok(button(panel.querySelector(".record-result"), "文書 2 を開く"));
    fail = false;
    await Promise.all([print.onclick(), print.onclick()]);
    assert.equal(prints, 1);
    rows = Array.from({length: 31}, (_, i) => row(i + 1));
    await daily.onclick();
    const many = button(panel, "選択した報告を確認");
    assert.equal(many.disabled, true);
    const first = panel.querySelector(".report-group").querySelector("input");
    first.checked = false; first.onchange();
    assert.equal(many.disabled, false);
    rows = [];
    await daily.onclick();
    assert.match(content(panel), /確定した訪問記録はありません/);
    hc.officeWide = false;
    await daily.onclick();
    assert.match(content(panel), /範囲外/);
    sandbox.api = async () => {throw new Error("合成");};
    await daily.onclick();
    assert.match(content(panel), /読み込めません/);
    let finish;
    sandbox.api = (route, params) => new Promise(resolve => {finish = () => resolve(response(params, [row(9)]));});
    const pending = daily.onclick();
    sandbox.api = async (route, params) => response(params, []);
    await button(panel, "月の確認").onclick();
    finish(); await pending;
    assert.doesNotMatch(content(panel), /合成 9/);
    sandbox.api = (route, params) => new Promise(resolve => {finish = () => resolve(response(params, [row(7)]));});
    const oldScope = daily.onclick();
    hc.scope = "mine";
    finish(); await oldScope;
    assert.doesNotMatch(content(panel), /合成 7/);
    hc.actor = 2; panel.refreshActor();
    assert.equal(panel.children.length, 0);
  } finally {host.remove(); Object.assign(hc, before); Object.assign(sandbox, saved);}
}

module.exports = [whenPharmacy(collected("visit report month, recipient bundles and stale reads", reportOutputs))];
