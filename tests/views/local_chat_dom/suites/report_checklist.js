"use strict";
const vm = require("node:vm"), assert = require("node:assert/strict");
const {sandbox, content, button} = require("../runtime");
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
    Object.assign(row, {can_approve: true, effective_from: "2026-06-01"});
    hc.staffAdmin = false;
    await button(box, "点検表を読み直す").onclick();
    assert.ok(!button(box, "この行を承認"));
    hc.staffAdmin = true;
    await button(box, "点検表を読み直す").onclick();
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
    await button(box, "点検表を読み直す").onclick();
    await button(box, "この行を停止").onclick();
    assert.equal(writes[1][1].state, "stopped");
    assert.equal(writes[1][1].expected_decision_id, 1);
  } finally {
    Object.assign(sandbox, prior);
    Object.assign(hc, model);
  }
}

module.exports = [whenPharmacy(collected("1417 checkReportChecklist", checkReportChecklist))];
