"use strict";
const vm = require("node:vm"), assert = require("node:assert/strict");
const {sandbox, content, button, document, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");

async function checkReportChecklist() {
  const hc = vm.runInContext("hc", sandbox);
  const prior = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction};
  const model = {...hc};
  try {
    Object.assign(hc, {resident: true, actor: 3, staffAdmin: true, user: {staff_id: 3}, readOnly: false,
      staff: [{staff_id: 3, active: true, qualifications: ["pharmacy.pharmacist"]}],
      meta: {visit_kinds: {"pharmacy.home_visit": "定期の訪問"},
        visit_kind_labels: {"pharmacy.home_visit": "定期の訪問", "synthetic.off": "無効な職種の訪問"}}});
    const row = {code: "K2", item: "合成の事項", state: "draft", edition: 1, decision_id: 0, row_digest: "abc",
      source: {title: "合成資料", section: "合成の項", origin: "転載", quotation: "合成の引用", checked_on: "2026-05-01"},
      additional_sources: [], visit_kinds: ["pharmacy.home_visit", "synthetic.off", "synthetic.unknown"], insurances: ["care"], care_levels: [],
      effective_from_notice: "適用開始日は未確認", can_approve: false};
    const box = sandbox.reportChecklistSettings(() => true);
    sandbox.api = async () => {throw new Error();};
    await button(box, "点検表を開く").onclick();
    sandbox.api = async () => ({items: [row]});
    await button(box, "点検表を再読み込み").onclick();
    assert.match(content(box), /適用開始日は未確認/);
    assert.match(content(box), /転載/);
    assert.match(content(box), /定期の訪問[^]*無効な職種の訪問[^]*訪問/);
    assert.doesNotMatch(content(box), /synthetic\./, "a kind is never shown by its code");
    assert.match(content(box), /合成の引用/);
    assert.ok(!button(box, "この行を承認"));
    assert.match(content(box), /一次資料を確認するまで/);
    Object.assign(row, {can_approve: true, effective_from: "2026-06-01", method: "manual"});
    row.source.origin = "一次資料";
    hc.staffAdmin = false;
    await button(box, "点検表を更新する").onclick();
    assert.ok(!button(box, "この行を承認"));
    hc.staffAdmin = true;
    await button(box, "点検表を更新する").onclick();
    assert.match(content(box), /薬剤師が確認/);
    const writes = [];
    sandbox.hcPost = async (op, body) => {writes.push([op, body.values]);};
    sandbox.reviewAction = async () => null;
    await button(box, "この行を承認").onclick();
    assert.equal(writes.length, 0);
    sandbox.reviewAction = async ({controls}) => {
      const until = controls[0].querySelector("input");
      assert.equal(until.min, row.effective_from);
      until.value = "2026-06-30";
      return true;
    };
    await button(box, "この行を承認").onclick();
    assert.equal(writes[0][1].effective_from, "2026-06-01");
    assert.equal(writes[0][1].effective_until, "2026-06-30");
    sandbox.reviewAction = async ({controls}) => {
      assert.equal(controls.length, 0);
      return true;
    };
    Object.assign(row, {state: "approved", decision_id: 1, decision: {effective_until: ""}});
    await button(box, "点検表を更新する").onclick();
    await button(box, "この行を停止").onclick();
    assert.equal(writes[1][1].state, "stopped");
    assert.equal(writes[1][1].expected_decision_id, 1);
  } finally {
    Object.assign(sandbox, prior);
    Object.assign(hc, model);
  }
}

async function checkReportMaterialsIdentity() {
  const run = source => vm.runInContext(source, sandbox);
  const hc = run("hc"), previous = {...hc}, prior = sandbox.api, turn = run("scopeRequest");
  const host = document.createElement("div");
  document.body.append(host);
  try {
    Object.assign(hc, {patient: 3, actor: 1, scope: "all"});
    const record = {patient_id: 3, visit_id: 40, record_id: 70, status: "confirmed"};
    for (const change of ["patient", "visit", "actor", "scope"]) {
      hc.actor = 1;
      sandbox.api = async path => {
        if (path === "hc/pharmacy/visit-records") return {records: [record]};
        assert.equal(path, "hc/pharmacy/visit-report-materials");
        if (change === "actor") hc.actor = 2;
        if (change === "scope") run("++scopeRequest");
        return {record: {...record, patient_id: change === "patient" ? 4 : 3}, visit: {visit_id: change === "visit" ? 41 : 40},
          recipients: [{organization: "対象外の合成事業所"}]};
      };
      const box = sandbox.visitReportMaker({patientId: 3, visitId: 40});
      host.replaceChildren(box);
      await settle();
      assert.doesNotMatch(content(box), /対象外の合成事業所/);
      assert.match(content(box), change === "actor" || change === "scope" ? /開き直してください/ : /選んだ訪問記録と合いません/);
    }
    let retry;
    sandbox.api = async () => ({from: "2026-06-10", to: "2026-06-10", items: []});
    const results = [{relation: "physician", organization_id: 1, document_id: 10, state: "kept", status: "confirmed", problems: ["evidence_corrected"]},
      {relation: "caremanager", organization_id: 2, document_id: 11, state: "failed", code: "version_conflict", attempted: false}];
    const shown = sandbox.visitReportResults(3, results, [], () => {}, {visit_id: 40, visit_date: "2026-06-10"},
      (notice, failed) => {retry = {notice, failed};});
    host.replaceChildren(shown.node);
    await settle();
    assert.match(content(host), /本文は未着手/);
    assert.match(content(host), /元の記録が変わりました/);
    assert.doesNotMatch(content(host), /作っている途中/);
    await button(host, "最新の材料で続きを作る").onclick();
    assert.match(retry.notice, /ケアマネジャー/);
    assert.match(retry.notice, /すべての宛先/);
    assert.equal(retry.failed.length, 1);
    assert.equal(retry.failed[0], results[1]);
  } finally {
    host.remove();
    sandbox.api = prior;
    Object.assign(hc, previous);
    run(`scopeRequest = ${turn}`);
  }
}

module.exports = [whenPharmacy(collected("1417 checkReportChecklist", checkReportChecklist)),
  whenPharmacy(collected("1416 checkReportMaterialsIdentity", checkReportMaterialsIdentity))];
