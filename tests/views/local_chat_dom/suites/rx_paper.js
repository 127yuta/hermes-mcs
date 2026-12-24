"use strict";
const assert = require("node:assert/strict");
const {sandbox, content, button, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");

async function receiptStates() {
  const row = {patient_id: 1, receipt_id: 1, channel: "fax", received_at: "2026-12-10T09:00", version: 1};
  const draw = props => sandbox.receiptEntry({...row, ...props}, () => {});
  const pending = draw({});
  assert.match(content(pending), /未確認/);
  assert.match(content(draw({residual_instruction: "reduce_inform"})), /減量した上で/);
  assert.match(content(draw({residual_instruction: "inform"})), /以前の様式/);
  assert.match(content(draw({residual_instruction: "none"})), /指示なし/);
  assert.match(content(pending), /FAX・未入力/);
  assert.ok(button(pending, "既存の処方に結ぶ"));
  button(pending, "受取を取り消す").onclick();
  await settle();
  assert.match(content(pending), /理由（必須）/);
  assert.match(content(draw({prescription_id: 1, voided_at: 1})), /処方は取消済み/);
  assert.equal(button(draw({cancelled_at: 1}), "既存の処方に結ぶ"), null);
}
module.exports = [whenPharmacy(collected("436 receipt states", receiptStates))];

async function inquiryStates() {
  const row = {patient_id: 1, inquiry_id: 1, kind: "inquiry", status: "sent", channel: "phone",
    content: "合成の照会", category: "other", sent_at: "2026-12-10T09:00", version: 2};
  const draw = props => sandbox.inquiryEntry({...row, ...props}, () => {});
  const sent = draw({});
  assert.match(content(sent), /照会済/);
  assert.ok(button(sent, "回答を記録"));
  assert.equal(button(sent, "結果を確定"), null);
  const answered = draw({answered_at: "2026-12-10T09:30", answer: "合成の回答"});
  assert.ok(button(answered, "回答を訂正"));
  const model = require("node:vm").runInContext("hc", sandbox);
  const old = {staff: model.staff, actor: model.actor, resident: model.resident};
  try {
    const person = {staff_id: 1, active: true, qualifications: ["core.clerk"]};
    Object.assign(model, {actor: 1, resident: true, staff: [person]});
    const control = button(answered, "結果を確定").parentNode;
    control.refreshActor();
    assert.equal(control.hidden, true);
    person.qualifications = ["pharmacy.pharmacist"];
    control.refreshActor();
    assert.equal(control.hidden, false);
  } finally {Object.assign(model, old);}
  assert.match(content(sandbox.rxInquiryLinks({patient_id: 1, prescription_id: 2, inquiry_count: 3})), /3件/);
  assert.match(content(draw({reflected_voided_at: 1})), /反映先の処方は取消済み/);
  const final = draw({status: "partial", reflected_prescription_id: 2, reflected_scope: "合成薬A"});
  assert.match(content(final), /一部反映/);
  assert.ok(button(final, "反映した処方を開く"));
  assert.equal(button(final, "記録を取り消す"), null);
}
module.exports.push(whenPharmacy(collected("436 inquiry states", inquiryStates)));

function residualCounts() {
  const draw = quantity => sandbox.residualEntry({patient_id: 1, item_key: 2, drug_name: "合成薬A",
    quantity, unit: "錠", version: 1}, () => {});
  assert.match(content(draw(null)), /未計数/);
  assert.match(content(draw(0)), /0錠/);
  assert.equal(button(draw(0), "持ち帰り・返納を記録"), null);
  assert.ok(button(draw(7), "持ち帰り・返納を記録"));
}
module.exports.push(whenPharmacy(collected("436 residual counts", residualCounts)));

function residualUseDetails() {
  assert.match(sandbox.residualPeriod({suggested_days: null}), /計算できません/);
  assert.match(sandbox.residualPeriod({suggested_days: 7, started_on: "2026-12-10", suggested_end: "2026-12-16"}), /7日分.*12-16/);
  const row = {patient_id: 1, item_key: 1, version: 2, quantity: 14, remaining: 0, unit: "錠", drug_name: "合成薬A",
    reuse: 1, uses: [{used_quantity: 14, prescription_id: 1, suggested_days: 7}]};
  const node = sandbox.residualEntry(row, () => {});
  assert.match(content(node), /残り 0錠/);
  assert.equal(button(node, "使った残薬を記録"), null);
  assert.ok(button(node, "処方と服用期間を確認"));
  const older = sandbox.residualEntry({...row, remaining: 4, recounted_on: "2026-12-08"}, () => {});
  assert.match(content(older), /12月8日に数え直しています/);
  assert.equal(button(older, "使った残薬を記録"), null);
  const cancelled = sandbox.residualEntry({...row, remaining: 4, visit_cancelled: true}, () => {});
  assert.match(content(cancelled), /取り消した訪問の記録/);
  assert.equal(button(cancelled, "使った残薬を記録"), null);
}
module.exports.push(whenPharmacy(collected("436 residual uses", residualUseDetails)));

async function visitPaperInputs() {
  const {document} = require("../runtime");
  const hc = require("node:vm").runInContext("hc", sandbox);
  const old = {actor: hc.actor, staff: hc.staff};
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction};
  const host = document.createElement("div");
  document.body.append(host);
  try {
    Object.assign(hc, {actor: 1, staff: [{staff_id: 1, active: true, name: "合成 担当"}]});
    const visit = {patient_id: 7, visit_id: 5, visit_date: "2026-12-10"};
    let changes = 0, sent, episode = null;
    const changed = () => {changes++;};
    sandbox.api = async (path, params) => {
      if (params.patient === 8) return {items: [visit]};
      assert.equal(params.patient, 7);
      if (path === "hc/pharmacy/episodes") return {episode};
      if (path === "hc/pharmacy/work-items") return {items: [{...visit, episode_id: 2, status: "open", kind: "entry",
        title: "入力", work_item_id: 3, version: 2}]};
      if (path === "hc/pharmacy/visit-run") return {visit, planned_calls: [{organization: "合成医院"}]};
      if (path === "hc/pharmacy/prescriptions") return {items: [{patient_id: 7, institution: "合成医院", prescriber: "合成医"}]};
      if (path === "hc/files") return {items: [{patient_id: 7, file_id: 6, title: "合成書類"}]};
      if (path === "hc/visits") return params.offset ? {items: [{...visit, visit_id: 99}]} :
        {items: Array.from({length: 11}, (_, i) => ({...visit, visit_id: i + 1})), more: true};
      assert.equal(params.visit, 5);
      return {items: []};
    };
    const choices = await sandbox.rxPaperChoices(7, true);
    const select = sandbox.rxPaperField(["visit_id", "訪問", "select", choices], 11);
    assert.ok(choices[11] && !choices[99]);
    await button(select, "候補をさらに表示").onclick();
    assert.ok(choices[99]);
    assert.equal(select.querySelector("select").value, "11");
    sandbox.reviewAction = async () => true;
    sandbox.hcPost = async (op, body, options) => {
      sent = {op, body};
      const record = op === "pharmacy/work_item.assign" ?
        {...visit, episode_id: 2, work_item_id: 3, version: 3, assignee_staff_id: body.staff_id, kind: "entry"} :
        {...body.values, version: 1, receipt_id: 2, inquiry_id: 3, status: "draft"};
      assert.ok(options.verify({record}));
      return {record};
    };
    const receipts = sandbox.visitReceipts(visit, () => true, changed);
    host.append(receipts);
    await settle();
    assert.equal(button(host, "入力担当への引継ぎ"), null);
    assert.equal(host.querySelector('[name="prescriber"]').value, "合成医");
    button(host, "患者・家族から").click();
    const form = host.querySelector("form");
    assert.equal(form.dataset.unsaved, "true");
    await button(host, "ファイルを選ぶ").onclick();
    form.querySelector('[name="file_id"]').value = "6";
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(changes, 1);
    assert.equal(sent.op, "pharmacy/receipt.record");
    assert.equal(sent.body.values.channel, "visit_family");
    assert.equal(sent.body.values.visit_id, 5);
    assert.equal(sent.body.values.file_id, 6);
    assert.match(content(host), /未入力の処方箋/);
    episode = {...visit, episode_id: 2};
    host.replaceChildren(sandbox.visitReceipts(visit, () => true, changed));
    await settle();
    const handoff = button(host, "入力担当への引継ぎ").closest("form");
    handoff.querySelector('[name="staff_id"]').value = "1";
    await handoff.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(sent.op, "pharmacy/work_item.assign");
    assert.equal(sent.body.expected_version, 2);
    assert.equal(changes, 2);
    host.replaceChildren(sandbox.visitProposals(visit, () => true, changed));
    await settle();
    const draft = host.querySelector("form");
    draft.querySelector('[name="category"]').value = "other";
    draft.querySelector('[name="content"]').value = "合成の提案";
    await draft.onsubmit({preventDefault() {}});
    assert.equal(sent.op, "pharmacy/inquiry.save");
    assert.equal(sent.body.values.visit_id, 5);
    assert.equal(changes, 3);
    await assert.rejects(sandbox.rxPaperChoices(8, true));
    await settle();

    // A cancelled visit cannot be linked to a new proposal. An existing link survives a draft edit.
    sandbox.api = async path => ({items: path === "hc/visits" ? [{...visit, status: "cancelled"}] : []});
    const residual = {...visit, visit_cancelled: true, item_key: 31, drug_name: "合成薬A", version: 1};
    host.replaceChildren(sandbox.residualEntry(residual, () => {}));
    button(host, "残薬から提案を作る").onclick();
    await settle();
    const proposal = host.querySelector("form");
    assert.equal(proposal.querySelector('[name="visit_id"]').value, "");
    assert.equal(proposal.querySelector('[name="target_drug"]').value, residual.drug_name);
    proposal.querySelector('[name="content"]').value = "合成の残薬調整案";
    await proposal.onsubmit({preventDefault() {}});
    assert.equal(sent.op, "pharmacy/inquiry.save");
    assert.equal(sent.body.values.visit_id, null);
    assert.equal(sent.body.values.residual_item_key, 31);
    host.replaceChildren(sandbox.inquiryEntry({...sent.body.values, ...visit, inquiry_id: 4, version: 1,
      status: "draft"}, () => {}));
    button(host, "下書きを直す").onclick();
    await settle();
    assert.equal(host.querySelector('[name="visit_id"]').value, "5");
  } finally {
    host.remove();
    Object.assign(sandbox, saved);
    Object.assign(hc, old);
  }
}
module.exports.push(whenPharmacy(collected("436 visit paper inputs", visitPaperInputs)));

async function removalReferences() {
  const api = sandbox.api;
  try {
    const row = {patient_id: 7, item_key: 31, drug_name: "合成薬A", quantity: 3, unit: "錠",
      removals: [{order_id: 4, order_version: 6}]};
    const removal = {item_key: 31, drug: row.drug_name, quantity: 1, unit: "錠", disposition: "store"};
    sandbox.api = async (path, params) => {
      if (path === "hc/pharmacy/residuals") {
        assert.equal(params.patient, 7);
        assert.equal(params.id, 31);
        return {items: [row]};
      }
      assert.equal(path, "hc/pharmacy/dispensing.order");
      assert.equal(params.id, 4);
      return {record: {order_id: 4, patient_id: 7, prescription_id: 12, events: [
        {order_version: 5, at: 1, action: "removal", removal, reason: "別の記録"},
        {order_version: 6, at: 2, action: "removal", removal, reason: "合成の理由"}]}};
    };
    const [target] = sandbox.removalTargets(7, removal);
    button(target, "残薬を開く（番号 31）").onclick();
    await settle();
    assert.match(content(target), /合成薬A.*3錠/);
    const entry = sandbox.residualEntry(row, () => {});
    button(entry, "この薬を取り外した記録（指図 4 ・ 第6版）").onclick();
    await settle();
    assert.match(content(entry), /合成の理由/);
    assert.doesNotMatch(content(entry), /別の記録/);
  } finally {sandbox.api = api;}
}
module.exports.push(whenPharmacy(collected("436 removal references", removalReferences)));
