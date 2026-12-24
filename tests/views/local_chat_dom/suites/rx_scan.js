"use strict";
const assert = require("node:assert/strict");
const {sandbox, content, button, settle} = require("../runtime");
const {rxWorkspaceHarness} = require("../rx_support");
const {whenPharmacy, collected} = require("../registry");

async function checkScan() {
  const h = rxWorkspaceHarness(), navigator = sandbox.navigator;
  try {
    const history = () => h.run("rxHistory")(1, () => true, null);
    h.answers["hc/settings"] = {settings: {"pharmacy.read.enabled": {value: false}}};
    const off = history();
    await settle();
    assert.ok(button(off, "お薬手帳QR").hidden);
    assert.ok(button(off, "＋ 処方を受け付ける"));
    h.answers["hc/settings"].settings["pharmacy.read.enabled"].value = true;
    const on = history();
    await settle();
    assert.ok(!button(on, "お薬手帳QR").hidden);
    const calls = [], drafts = [];
    const open = () => h.run("openScan")(1, (_, rows) => drafts.push(rows), () => true, () => {});
    const send = panel => {
      const input = panel.querySelector("input");
      input.files = [{size: 20}];
      return input.onchange();
    };
    let answer = {scan_id: "first", missing: [1], drafts: [], ignored: 2};
    sandbox.csrfPost = async (path, body, csrf, options) => {
      calls.push({path, body, options});
      return {ok: true, data: await answer};
    };
    sandbox.navigator = {mediaDevices: {getUserMedia: async () => {throw new Error("refused");}}};
    const noCamera = open();
    await button(noCamera, "コードを撮る").onclick();
    assert.match(content(noCamera), /カメラを使えません.*手入力/);
    noCamera.leave();
    let stopped = false, allow;
    sandbox.navigator.mediaDevices.getUserMedia = () => new Promise(resolve => {allow = resolve;});
    const waiting = open(), pending = button(waiting, "コードを撮る").onclick();
    waiting.leave();
    allow({getTracks: () => [{stop() {stopped = true;}}]});
    await pending;
    assert.ok(stopped);
    const panel = open();
    await send(panel);
    assert.match(content(panel), /対象外2個.*あと1個です/);
    assert.equal(drafts.length, 0);
    assert.equal(calls[0].options.binary, true);
    assert.equal(calls[0].options.scanPatient, 1);
    answer = {scan_id: "first", missing: [], drafts: [{read_id: "one", record: {}}]};
    await send(panel);
    assert.equal(calls[1].options.scanId, "first");
    assert.equal(drafts.length, 1);
    await button(panel, "やめる").onclick();
    assert.ok(calls.at(-1).path.endsWith("scan-discard"));
    const refused = open();
    answer = {scan_id: "different", missing: [], drafts: [], blocked: "patient_mismatch"};
    await send(refused);
    assert.match(content(refused), /患者が一致しません/);
    refused.leave();
    let resolve;
    answer = new Promise(done => {resolve = done;});
    const late = open(), sent = send(late);
    h.model.patient = 2;
    resolve({scan_id: "late", missing: [], drafts: [{read_id: "two", record: {}}]});
    await sent;
    await settle();
    assert.equal(drafts.length, 1);
    assert.equal(calls.at(-1).body.scan_id, "late");
    assert.equal(h.created().length, 0);
  } finally {sandbox.navigator = navigator; h.restore();}
}
module.exports = [whenPharmacy(collected("1429 checkScan", checkScan))];
