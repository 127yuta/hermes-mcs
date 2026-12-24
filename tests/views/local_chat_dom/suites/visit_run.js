"use strict";
const vm = require("node:vm"), assert = require("node:assert/strict");
const {document, sandbox, content, button} = require("../runtime");
const {collected} = require("../registry");

async function checkVisitRun() {
  const run = code => vm.runInContext(code, sandbox), hc = run("hc");
  const saved = {meta: hc.meta, staff: hc.staff, actor: hc.actor, readOnly: hc.readOnly};
  const box = document.createElement("div");
  document.body.append(box);
  try {
    Object.assign(hc, {readOnly: false, actor: 1, staff: [{staff_id: 1, active: true, qualifications: []}],
      meta: {modules: [], visit_kinds: {care: "訪問"}, done_requires: {care: ["qualified"]}}});
    const visit = {visit_id: 5, patient_id: 7, status: "planned", kind: "care", visit_date: "2026-12-23"};
    const start = run("visitRunButton")(visit, () => {}, {name: "合成 花子"});
    box.append(start);
    await start.onclick();
    assert.match(content(box), /合成 花子/);
    button(box, "現地へ").onclick();
    assert.match(document.activeElement.textContent, /現地/);
    button(box, "後工程へ").onclick();
    assert.equal(box.querySelector("form").hidden, true);
    button(box, "戻る").onclick();
    assert.match(document.activeElement.textContent, /現地/);
    await button(box, "閉じる").onclick();
    assert.equal(document.activeElement, start);
    assert.equal(run("visitRunButton")({...visit, status: "done"}), null);
  } finally {box.remove(); Object.assign(hc, saved);}
}
module.exports = [collected("visit stages and qualification", checkVisitRun)];
