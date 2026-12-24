"use strict";
const assert = require("node:assert/strict");
const {sandbox, content, button, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");

async function receiptStates() {
  const row = {patient_id: 1, receipt_id: 1, channel: "fax", received_at: "2026-12-10T09:00", version: 1};
  const draw = props => sandbox.receiptEntry({...row, ...props}, () => {});
  const pending = draw({});
  assert.match(content(pending), /未確認/);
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
  assert.ok(button(answered, "結果を確定"));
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
