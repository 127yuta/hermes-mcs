"use strict";
// 巡回画面の末尾の戻る部屋（#1954）— 完全合成。
const vm = require("node:vm"), assert = require("node:assert/strict");
const {document, sandbox, content} = require("../runtime");
const {collected} = require("../registry");

const run = code => vm.runInContext(code, sandbox);

function harness() {
  const home = run("hc"), before = {...home};
  Object.assign(home, {enabled: true, actor: 1, csrf: "synthetic",
    staff: [{staff_id: 1, name: "合成 薬剤師", active: true}],
    meta: {qualifications: {}, roles: {}, visit_kinds: {"pharmacy.home_visit": "訪問"}, modules: []}});
  return () => {
    Object.keys(home).forEach(key => { if (!(key in before)) delete home[key]; });
    Object.assign(home, before);
  };
}

function roundWith(returns) {
  return {round_id: 7, version: 3, visits_digest: "a".repeat(64), status: "planned", facility_id: 2, unit_id: 5,
    round_date: "2026-11-24", staff_id: null, start_time: "10:00", facility_name: "見本ホーム", unit_name: "北棟", note: "",
    visits: [
      {visit_id: 1, patient_id: 11, patient_name: "合成 花子", kind: "pharmacy.home_visit", status: "done", room_label: "201", absence_kind: null},
      {visit_id: 2, patient_id: 12, patient_name: "合成 太郎", kind: "pharmacy.home_visit", status: "planned", room_label: "202", absence_kind: null}],
    returns};
}

async function checkReturnListShownInRoomOrder() {
  const restore = harness();
  try {
    const round = roundWith({incomplete: false, followups: 1, items: [
      {visit_id: 1, patient_id: 11, patient_name: "合成 花子", room_label: "201", reason: "unrecorded", status: "done"},
      {visit_id: 2, patient_id: 12, patient_name: "合成 太郎", room_label: "202", reason: "absent", status: "planned"}]});
    const card = run("roundCard")(round);
    document.body.append(card);
    const tail = card.querySelector(".round-returns");
    assert(tail, "the tail section exists");
    const text = content(tail);
    assert.match(text, /戻る部屋 2人/, "counts the people to go back to");
    assert.match(text, /記録がまだ保存されていません/, "unrecorded is told apart");
    assert.match(text, /不在・再訪の判断待ち/, "absent is told apart");
    assert.match(text, /引継ぎのある人が1人/, "the followup is kept apart from revisit decisions");
    const rows = tail.querySelectorAll(".round-return");
    assert.equal(rows.length, 2, "one row per return target");
    assert(rows[0].textContent.includes("合成 花子") && rows[1].textContent.includes("合成 太郎"), "room order is kept");
    // the return button returns to the same place as the patient link: it clicks that very link
    let navigated = null;
    const visits = card.querySelector(".round-visits");
    const first = visits ? visits.querySelector(".round-patient") : null;
    assert(first, "the patient link exists");
    const original = first.onclick;
    first.onclick = () => {navigated = "patient-link"; return false;};
    rows[0].onclick();
    assert.equal(navigated, "patient-link", "one operation returns to the resident's input position");
    first.onclick = original;
    card.remove();
  } finally { restore(); }
}

async function checkNoTailWhenNothingPending() {
  const restore = harness();
  try {
    const card = run("roundCard")(roundWith({incomplete: false, followups: 0, items: []}));
    assert.equal(content(card.querySelector(".round-returns") || run("document.createElement")("div")), "",
      "no new step appears when nobody is left");
    const missing = run("roundCard")({...roundWith(null), returns: undefined});
    assert(!content(missing).includes("戻る部屋"), "older data without the field renders as before");
    card.remove(); missing.remove();
  } finally { restore(); }
}

module.exports = [
  collected("round return list in room order", checkReturnListShownInRoomOrder),
  collected("no return tail when nothing pending", checkNoTailWhenNothingPending),
];
