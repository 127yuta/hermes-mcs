"use strict";
const assert = require("node:assert/strict");
const {document, sandbox, content} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxWorkspaceHarness} = require("../rx_support");

const route = "hc/pharmacy/change-impact";
const ref = {patient_id: 1, prescription_id: 2, version: 3, issued_on: "2026-10-03", institution: "合成医院"};
const item = {id: 8, version: 2, kind: "order", saved_version: 1, reasons: ["changed", "remand"],
  step: "audit", group: "review"};
const page = {...ref, items: [item], revision: "a", origin: {kind: "update", at: 1797000000}};
async function open(panel) {panel.open = true; await panel.ontoggle();}

async function orderEvidence() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const panel = sandbox.rxImpactPanel(1, 2, 3, rx => sandbox.el("p", rx.name));
  document.body.append(panel);
  try {
    h.answers[route] = params => params.detail ? {...ref, item, detail: {
      saved: {...ref, version: 1, name: "合成薬5mg"}, current: {...ref, name: "合成薬10mg"},
      order: {...ref, order_id: 8, version: 2, events: []}}} : page;
    assert.deepEqual(h.reads, []);
    await open(panel);
    assert.match(content(panel), /見直す箇所.*調剤指図.*差し戻し.*第1版/s);
    assert.doesNotMatch(content(panel), /合成薬/);
    await open(panel.querySelector("details"));
    assert.match(content(panel), /当時の処方.*合成薬5mg.*現在の処方.*合成薬10mg/s);
    assert.deepEqual(h.reads[1], [route, {patient: 1, prescription: 2, version: 3, revision: "a", detail: "order", id: 8}]);
    assert.deepEqual(h.posts, []);
    panel.refreshActorRead();
    assert.doesNotMatch(content(panel), /合成薬|調剤指図/);
  } finally {panel.remove(); h.restore();}
}

async function oldPatient() {
  const h = rxWorkspaceHarness({pharmacist: true}), panel = sandbox.rxChangeImpact(1, 2, 3);
  document.body.append(panel);
  try {
    let finish;
    h.answers[route] = () => new Promise(resolve => {finish = resolve;});
    const waiting = open(panel);
    h.model.patient = 4;
    finish(page);
    await waiting;
    assert.doesNotMatch(content(panel), /合成医院|調剤指図/);
    assert.deepEqual(h.posts, []);
  } finally {panel.remove(); h.restore();}
}

module.exports = [
  whenPharmacy(collected("1586 two steps to the original order and prescription", orderEvidence)),
  whenPharmacy(collected("1586 no delayed impact after switching charts", oldPatient)),
];
