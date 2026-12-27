"use strict";
const assert = require("node:assert/strict");
const {sandbox, document, content, button, settle} = require("../runtime");
const {rxWorkspaceHarness} = require("../rx_support");
const {whenPharmacy, collected} = require("../registry");

const fixture = require("../../../fixtures/rx_read_scan.json");

async function checkScan() {
  const h = rxWorkspaceHarness(), navigator = sandbox.navigator;
  try {
    const history = () => h.run("rxHistory")(1, () => true, null);
    h.answers["hc/settings"] = {settings: {"pharmacy.read.enabled": {value: false}}};
    const off = history();
    await settle();
    assert.ok(button(off, "お薬手帳・処方箋のQR").hidden);
    assert.ok(button(off, "＋ 処方を受け付ける"));
    h.answers["hc/settings"].settings["pharmacy.read.enabled"].value = true;
    h.model.resident = false;
    const manual = history();
    await settle();
    assert.ok(!button(manual, "お薬手帳・処方箋のQR") && button(manual, "＋ 処方を受け付ける"));
    h.model.resident = true;
    const on = history();
    await settle();
    assert.ok(!button(on, "お薬手帳・処方箋のQR").hidden);
    const calls = [], drafts = [];
    const open = () => h.run("openScan")(1, (_, rows) => drafts.push(rows), () => true, () => {});
    const send = (panel, size = 20) => {
      const input = panel.querySelector("input");
      input.files = [{size}];
      return input.onchange();
    };
    let answer = fixture.waiting;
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
    await send(panel, 12 * 1024 * 1024 + 1);
    assert.equal(calls.length, 0);
    await send(panel, 12 * 1024 * 1024);
    assert.match(content(panel), /対象外1個.*あと1個です/);
    assert.equal(drafts.length, 0);
    assert.equal(calls[0].options.binary, true);
    assert.equal(calls[0].options.scanPatient, 1);
    answer = {...fixture.complete, scan_id: fixture.waiting.scan_id};
    await send(panel);
    assert.equal(calls[1].options.scanId, fixture.waiting.scan_id);
    assert.equal(calls.length, 2);
    assert.deepEqual(drafts[0], fixture.complete.drafts);
    assert.match(content(panel), /この写真で検出1個.*処方1件・RP2・薬品3行/);
    assert.equal(drafts.length, 1);
    await button(panel, "やめる").onclick();
    assert.ok(calls.at(-1).path.endsWith("scan-discard"));
    const refused = open();
    answer = fixture.patient_mismatch;
    await send(refused);
    assert.match(content(refused), /生年月日が一致しません/);
    assert.doesNotMatch(content(refused), /氏名/);
    refused.leave();
    const tailOnly = open();
    answer = {...fixture.head, missing: [1]};
    await send(tailOnly);
    assert.match(content(tailOnly), /先頭のコードを撮ってください/);
    assert.doesNotMatch(content(tailOnly), /あと\d+個/);
    answer = fixture.mixed;
    await send(tailOnly);
    assert.equal(calls.at(-1).options.scanId, fixture.head.scan_id);
    assert.match(content(tailOnly), /読めなかったコード1個.*資料を分けて/);
    for (const [reason, guidance] of [["unsupported_version", /この版.*手入力/], ["malformed", /内容.*原本/],
      ["unreadable", /反射やぼけ/], ["too_large", /量を超え/], ["too_many_lines", /行数が上限/]]) {
      answer = {...fixture.mixed, reason};
      await send(tailOnly);
      assert.equal(calls.at(-1).options.scanId, "");
      assert.match(content(tailOnly), guidance);
    }
    answer = {...fixture.mixed, reason: "unrelated", ignored: 1, unreadable: 0, logical_count: 0, detected: 1};
    await send(tailOnly);
    assert.match(content(tailOnly), /対象外1個.*お薬手帳か処方箋/);
    answer = {...answer, reason: "no_codes", ignored: 0, detected: 0};
    await send(tailOnly);
    assert.match(content(tailOnly), /コードが見つかりません/);
    for (const stale of [fixture.head, fixture.waiting, fixture.mixed]) {
      answer = {...stale, reason: undefined, drafts: fixture.complete.drafts};
      await send(tailOnly);
      assert.ok(calls.at(-1).path.endsWith("scan-discard"));
      assert.equal(calls.at(-1).body.scan_id, stale.scan_id);
      assert.equal(drafts.length, 1);
    }
    tailOnly.leave();
    const card = document.createElement("section"), list = document.createElement("div"), done = open();
    card.className = "card";
    list.className = "rx-history";
    card.append(list, done);
    const item = document.createElement("details"), summary = document.createElement("summary");
    item.append(summary);
    list.showOlderRecord = async ({key}, valid) => {
      assert.ok(valid());
      item.dataset.registerRecord = key;
      list.append(item);
    };
    answer = fixture.already_registered;
    await send(done);
    assert.doesNotMatch(content(done), /撮り直す/);
    await button(done, "登録済みの処方を開く（交付日 2024-12-01）").onclick();
    assert.equal(item.dataset.registerRecord, "1:prescription_id:1");
    assert.ok(item.open);
    assert.equal(document.activeElement, summary);
    answer = {...answer, drafts: [{...answer.drafts[0], duplicate: null}]};
    await send(done);
    assert.doesNotMatch(content(done), /登録済みの処方を開く/);
    done.leave();
    let resolve;
    answer = new Promise(done => {resolve = done;});
    const cancelled = open(), sending = send(cancelled);
    const signal = calls.at(-1).options.signal;
    await button(cancelled, "やめる").onclick();
    assert.equal(signal.aborted, false);
    resolve({scan_id: "cancelled", missing: [1], drafts: []});
    await sending;
    assert.ok(calls.at(-1).path.endsWith("scan-discard"));
    assert.equal(calls.at(-1).body.scan_id, "cancelled");
    answer = new Promise(done => {resolve = done;});
    const late = open(), sent = send(late);
    h.model.patient = 2;
    late.leave();
    assert.equal(calls.at(-1).options.signal.aborted, false);
    resolve({scan_id: "late", missing: [], drafts: [{read_id: "two", record: {}}]});
    await sent;
    await settle();
    assert.equal(drafts.length, 1);
    assert.equal(calls.at(-1).body.scan_id, "late");
    // Neither setup nor scanning may save a prescription. Check both stubs through the late discard.
    assert.equal(h.created().length, 0);
    assert.equal(h.updated().length, 0);
    const scanPath = "api/hc/pharmacy/prescription.scan";
    for (const {path, body, options} of calls) {
      assert.equal(path, options?.binary ? scanPath : scanPath + "-discard", "scanning may only upload or discard");
      assert.ok(options?.binary ? body?.size > 0 : body?.scan_id, "expected an image or a scan to discard");
    }
  } finally {if (navigator === undefined) delete sandbox.navigator; else sandbox.navigator = navigator; h.restore();}
}
module.exports = [whenPharmacy(collected("1429 checkScan", checkScan))];
