"use strict";
const assert = require("node:assert/strict");
const {sandbox, content, button, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");

async function receiptStates() {
  const row = {patient_id: 1, receipt_id: 1, channel: "fax", received_at: "2026-12-10T09:00", version: 1};
  const draw = props => sandbox.receiptEntry({...row, ...props}, () => {});
  const pending = draw({});
  assert.match(content(pending), /FAX・未入力/);
  assert.ok(button(pending, "既存の処方に結ぶ"));
  button(pending, "受取を取り消す").onclick();
  await settle();
  assert.match(content(pending), /理由（必須）/);
  assert.match(content(draw({prescription_id: 1, voided_at: 1})), /処方は取消済み/);
  assert.equal(button(draw({cancelled_at: 1}), "既存の処方に結ぶ"), null);
}
module.exports = [whenPharmacy(collected("436 receipt states", receiptStates))];
