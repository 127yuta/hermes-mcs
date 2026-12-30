"use strict";
const assert = require("node:assert/strict");
const {document, content, button, settle} = require("../runtime");
const {rxWorkspaceHarness, rxPreviousRecord} = require("../rx_support");
const {collected, whenPharmacy} = require("../registry");

const route = "hc/pharmacy/residuals";
function evidence(rx) {
  const {patient_id, prescription_id, version} = rx;
  const lines = rx.lines.map((l, i) => ({...l, ordinal: i + 1, position: i + 4, line_key: "rx:7:pos:" + (i + 4), unit: l.dosage.unit}));
  const identity = {patient_id, prescription_id};
  const basis = {...identity, original_prescription: {prescription_id, version, voided: false, lines},
    effective_after_inquiry: {lines: lines.map(l => ({...l, conflict: false}))},
    dispensing_plan: lines.map(l => ({...l, recheck_required: false})), explicit_deliveries: [], dispensing_records: []};
  const use = {line_key: lines[0].line_key, line_no: 1, prescription_id, current_version: version,
    drug_system: lines[0].code_system, drug_key: lines[0].drug_code, use_id: 31, state: "active", cancelled_at: null,
    item_key: "synthetic", current_item_version: 2, used_quantity: 7, unit: "錠"};
  const item = {item_key: use.item_key, version: 2, candidate_lines: [1], unit: "錠", drug_code: use.drug_key,
    code_system: use.drug_system, remaining: 0, reasons: ["in_use"], visit_date: "2026-11-20", storage: "合成保管場所"};
  return {...identity, version, counts: [item], reconciliation: {basis, uses: [use],
    lines: lines.map((l, i) => ({line_key: l.line_key, position: l.position, use_id: i ? null : 31,
      effective_days: l.days, double_reduction_guard: !i, reasons: []}))}};
}
async function checkEvidence() {
  const h = rxWorkspaceHarness({pharmacist: true}), prior = document.activeElement;
  try {
    const rx = rxPreviousRecord();
    rx.lines[1].drug_name = rx.lines[0].drug_name;
    const form = h.run("rxForm")(1, rx, () => {});
    document.body.append(form);
    await settle();
    button(form, "処方内容").click();
    const [first, second] = form.grid.rows();
    const area = first.moreBox, before = form.grid.collect().lines;
    first.openMore();
    const load = button(area, "残薬調整を確認");
    assert.ok(load && !load.parentNode.hidden);
    assert.equal(h.reads.filter(([r]) => r === route).length, 0);
    const data = h.answers[route] = evidence(rx), rec = data.reconciliation;
    await load.onclick();
    assert.deepEqual(h.reads.filter(([r]) => r === route), [[route, {patient: 1, prescription: 7, part: "evidence"}]]);
    assert.match(content(area), /処方　28日分.*交付案　28日分.*手持ち（使用後）　0錠.*使用記録あり　7錠/s);
    assert.doesNotMatch(content(area), /交付実績|7日分/);
    // Competing 28→21 and 28→14 day answers leave the original 28 days in force.
    const conflict = h.answers[route] = evidence(rx);
    const {basis, lines} = conflict.reconciliation;
    conflict.counts = [];
    conflict.reconciliation.uses = [];
    Object.assign(lines[0], {use_id: null, double_reduction_guard: false, prior_inquiry_id: null});
    Object.assign(basis.effective_after_inquiry.lines[0], {conflict: true, conflicting_inquiry_ids: [11, 12]});
    Object.assign(basis.dispensing_plan[0], {days: null, recheck_required: true});
    await load.onclick();
    assert.match(content(area), /1行目.*要確認.*照会の回答.*処方　28日分/s);
    assert.doesNotMatch(content(area), /見つかりません|交付案|照会後の処方|根拠|使用記録あり/);
    second.openMore();
    await button(second.moreBox, "残薬調整を確認").onclick();
    assert.match(content(second.moreBox), /見つかりません/);
    assert.doesNotMatch(content(second.moreBox), /要確認|手持ち|使用記録あり/);
    h.answers[route] = data;
    rec.lines[0].reasons = ["residual_item_unconfirmed"];
    data.counts[0].remaining = null;
    rec.basis.dispensing_plan[0].days = null;
    await load.onclick();
    assert.match(content(area), /要確認.*照会の回答/s);
    assert.doesNotMatch(content(area), /0錠|交付案　\d|交付実績/);
    rec.lines[0].reasons = [];
    rec.lines[0].prior_inquiry_id = 11;
    rec.lines[0].effective_days = rec.basis.dispensing_plan[0].days = 7;
    Object.assign(rec.basis.effective_after_inquiry.lines[0], {applied_inquiry_id: 11, days: 7, reason: "合成の反映理由"});
    rec.uses[0].used_quantity = 21;
    data.counts[0].remaining = 0;
    await load.onclick();
    assert.match(content(area), /処方　28日分.*照会後の処方　7日分.*交付案　7日分.*手持ち（使用後）　0錠.*使用記録あり　21錠/s);
    assert.doesNotMatch(content(area), /交付実績|要確認/);
    rec.lines[0].effective_days = rec.basis.dispensing_plan[0].days = 21;
    rec.basis.effective_after_inquiry.lines[0].days = 21;
    rec.uses[0].used_quantity = 7;
    rec.basis.explicit_deliveries.push({line_key: "rx:7:pos:4", position: 4, days: 20});
    await load.onclick();
    assert.match(content(area), /照会後の処方　21日分.*合成の反映理由.*交付案　21日分.*交付実績　20日分/s);
    for (const change of [d => d.patient_id++, d => d.prescription_id++, d => d.version++,
      d => d.reconciliation.basis.original_prescription.voided = true,
      d => d.reconciliation.basis.original_prescription.lines[0].drug_code = rx.lines[1].drug_code,
      d => d.reconciliation.lines.push(d.reconciliation.lines[0]), d => d.reconciliation.lines[0].position++,
      d => d.reconciliation.uses[0].line_no++, d => d.reconciliation = {unavailable: true}]) {
      const mismatch = h.answers[route] = evidence(rx);
      change(mismatch);
      await load.onclick();
      assert.match(content(area), /照合できません/);
      assert.doesNotMatch(content(area), /使用記録あり|交付実績/);
    }
    let finish;
    h.answers[route] = () => new Promise(resolve => {finish = resolve;});
    const old = load.onclick();
    const cancelled = h.answers[route] = evidence(rx);
    cancelled.reconciliation.uses[0].state = "cancelled";
    Object.assign(cancelled.reconciliation.lines[0], {use_id: null, double_reduction_guard: false});
    await load.onclick();
    finish(data);
    await old;
    assert.match(content(area), /見つかりません/);
    assert.doesNotMatch(content(area), /使用記録あり|交付実績/);
    for (const [object, key, value] of [[h.model, "patient", 2], [h.model, "actor", 2], [rx, "version", 4],
      [first.inputs.drug_code, "value", rx.lines[1].drug_code], [second, "loadedPosition", 1]]) {
      const original = object[key];
      h.answers[route] = () => new Promise(resolve => {finish = resolve;});
      const pending = load.onclick();
      object[key] = value;
      finish(data);
      await pending;
      assert.doesNotMatch(content(area), /使用記録あり|交付実績|確認しています/);
      object[key] = original;
      load.parentNode.refreshActor();
    }
    h.answers[route] = data;
    const closing = load.onclick();
    first.parts.detail.click();
    await closing;
    assert.doesNotMatch(content(area), /使用記録あり|交付実績|確認しています/);
    first.openMore();
    h.model.staff[0].qualifications = [];
    load.parentNode.refreshActor();
    assert.ok(load.parentNode.hidden);
    const priorReads = h.reads.length;
    await load.onclick();
    assert.equal(h.reads.length, priorReads);
    h.model.staff[0].qualifications = ["pharmacy.pharmacist"];
    const copy = h.run("rxForm")(1, rx, () => {}, {copiedFrom: {id: 7, version: 3, issued_on: rx.issued_on}});
    copy.grid.rows()[0].openMore();
    assert.doesNotMatch(content(copy), /残薬調整を確認/);
    assert.deepEqual(form.grid.collect().lines, before);
    assert.equal(h.posts.length, 0);
    form.remove();

    // The saved prescription was edited while the inquiry was still pending.
    const edited = rxPreviousRecord();
    Object.assign(edited.lines[0], {days: 7, ended_on: "2026-11-26"});
    const pendingForm = h.run("rxForm")(1, edited, () => {});
    document.body.append(pendingForm);
    await settle();
    button(pendingForm, "処方内容").click();
    const [row] = pendingForm.grid.rows();
    row.openMore();
    const pending = h.answers[route] = evidence(edited);
    pending.reconciliation.uses[0].used_quantity = 21;
    pending.reconciliation.basis.effective_after_inquiry.applied_inquiry_ids = [];
    Object.assign(pending.reconciliation.lines[0], {prior_inquiry_id: null, reasons: ["residual_item_unconfirmed"]});
    await button(row.moreBox, "残薬調整を確認").onclick();
    assert.match(content(row.moreBox), /要確認.*照会の回答.*処方　7日分.*交付案　7日分.*使用記録あり　21錠/s);
    assert.doesNotMatch(content(row.moreBox), /照会後の処方|根拠|交付実績|交付案　0日分/);
    assert.equal(h.posts.length, 0);
    pendingForm.remove();
  } finally {
    document.activeElement = prior;
    h.restore();
  }
}
module.exports = [whenPharmacy(collected("訂正元の薬だけに残薬調整と根拠を表示し、取消・別版・遅延で旧値を残さない", checkEvidence))];
