"use strict";
const assert = require("node:assert/strict");
const {sandbox, document, content, button, settle, listeners} = require("../runtime");
const {rxWorkspaceHarness} = require("../rx_support");
const {whenPharmacy, collected} = require("../registry");

const fixture = require("../../../fixtures/rx_read_scan.json");
const scanPath = "api/hc/pharmacy/prescription.scan";
const send = (panel, size = 20) => {
  const input = panel.querySelector("input");
  input.files = [{size}];
  return input.onchange();
};

async function checkScan() {
  const h = rxWorkspaceHarness(), navigator = sandbox.navigator;
  try {
    const history = () => h.run("rxHistory")(1, () => true, null);
    h.answers["hc/settings"] = {settings: {"pharmacy.read.enabled": {value: false}}};
    const off = history();
    await settle();
    assert.ok(button(off, "QRを読む").hidden);
    assert.ok(button(off, "手入力"));
    h.answers["hc/settings"].settings["pharmacy.read.enabled"].value = true;
    h.model.resident = false;
    const manual = history();
    await settle();
    assert.ok(!button(manual, "QRを読む") && button(manual, "手入力"));
    h.model.resident = true;
    const on = history();
    await settle();
    assert.ok(!button(on, "QRを読む").hidden);
    const calls = [], drafts = [];
    const open = () => h.run("openScan")(1, (_, rows) => drafts.push(rows), () => true, () => {});
    let answer = fixture.waiting;
    sandbox.csrfPost = async (path, body, csrf, options) => {
      calls.push({path, body, options});
      if (path === scanPath + "-start") return {ok: true, data: {ok: true}};
      if (path === scanPath + "-discard") return {ok: true, data: {}};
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
    assert.equal(drafts.length, 0);
    assert.match(content(panel), /この写真で検出1個.*処方1件・RP2・薬品3行/);
    const enter = button(panel, "処方入力へ");
    assert.equal(document.activeElement, enter);
    await enter.onclick();
    assert.deepEqual(JSON.parse(JSON.stringify(drafts[0])), fixture.complete.drafts);
    assert.equal(drafts.length, 1);
    assert.equal(calls[2].path, scanPath + "-start");
    assert.deepEqual(JSON.parse(JSON.stringify(calls[2].body)), {patient_id: 1, scan_id: fixture.waiting.scan_id,
      read_ids: fixture.complete.drafts.map(d => d.read_id)});
    await send(panel);
    await enter.onclick();
    assert.equal(calls.length, 3, "no photo can replace the editor");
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
    for (const {path, body, options} of calls) {
      if (path === scanPath + "-start") continue;
      assert.equal(path, options?.binary ? scanPath : scanPath + "-discard", "scanning may only upload, start or discard");
      assert.ok(options?.binary ? body?.size > 0 : body?.scan_id, "expected an image or a scan to discard");
    }
  } finally {if (navigator === undefined) delete sandbox.navigator; else sandbox.navigator = navigator; h.restore();}
}

// Exercise the real upload and start boundary, including a lost start reply and a late upload.
function scanHarness() {
  const h = rxWorkspaceHarness(), calls = [], opened = [];
  const panel = h.run("openScan")(1, (_, drafts) => opened.push(drafts), () => true, () => {});
  const next = {scan: {ok: true, data: fixture.complete}, start: {ok: true, data: {ok: true}}};
  sandbox.csrfPost = async (path, body, csrf, options) => {
    calls.push({path, body: JSON.parse(JSON.stringify(body)), options});
    if (path === scanPath) return next.scan;
    if (path === scanPath + "-start") return next.start;
    return {ok: true, data: {}};
  };
  const uploads = () => calls.filter(c => c.path === scanPath);
  const starts = () => calls.filter(c => c.path === scanPath + "-start");
  const discarded = () => calls.filter(c => c.path === scanPath + "-discard").map(c => c.body.scan_id);
  const photo = data => {next.scan = {ok: true, data}; return send(panel);};
  const restore = () => {panel.leave(); h.restore();};
  return {panel, next, opened, uploads, starts, discarded, photo, restore, model: h.model};
}

async function checkScanStart() {
  const {panel, next, opened, uploads, starts, discarded, photo, restore} = scanHarness();
  const first = fixture.complete, base = first.drafts[0];
  const repeated = {...base, record: {...base.record, prescriber: ""}, restore_prescriber: true, read_id: "new-id"};
  const second = {...repeated, source_ref: "different-source", read_id: "second-id"};
  const combined = {...first, drafts: [second, ...fixture.already_registered.drafts, repeated],
    prescription_count: 3, rp_count: 6, line_count: 9};
  try {
    await photo(first);
    await photo({...fixture.waiting, scan_id: first.scan_id, missing: [], missing_unknown: true});
    assert.equal(uploads().at(-1).options.scanId, first.scan_id);
    assert.doesNotMatch(content(panel.querySelector(".state-note")), /あと\d+個/);
    assert.ok(button(panel, "処方入力へ").hidden);
    await button(panel, "処方入力へ").onclick();
    assert.equal(starts().length, 0);
    await photo(combined);
    assert.match(content(panel), /この写真で検出1個.*累計　処方3件・RP6・薬品9行/);
    assert.match(content(panel), /登録済みの処方を開く/);
    assert.deepEqual(uploads().map(c => c.options.scanId), ["", first.scan_id, first.scan_id]);
    let resolve;
    next.start = new Promise(done => {resolve = done;});
    const enter = button(panel, "処方入力へ"), start = enter.onclick();
    await enter.onclick();
    await send(panel);
    assert.equal(starts().length, 1);
    assert.equal(opened.length, 0);
    assert.equal(uploads().length, 3);
    assert.deepEqual(starts()[0].body, {patient_id: 1, scan_id: first.scan_id, read_ids: ["second-id", "new-id"]});
    resolve({ok: false, unknown: true, data: {}});
    await start;
    assert.equal(starts().length, 1);
    assert.ok(button(panel, "続けて撮る").hidden && button(panel, "写真を選ぶ").hidden && button(panel, "別の紙を撮る").hidden);
    assert.equal(document.activeElement, button(panel, "入力開始を再確認"));
    await send(panel);
    assert.equal(uploads().length, 3);
    next.start = {ok: true, data: {ok: true}};
    await enter.onclick();
    assert.deepEqual(starts().map(c => c.body), [starts()[0].body, starts()[0].body]);
    assert.equal(opened.length, 1);
    assert.deepEqual(Array.from(opened[0], d => [d.read_id, d.record.prescriber]),
      [["second-id", ""], ["new-id", base.record.prescriber]]);
    assert.equal(repeated.record.prescriber, "", "restoring the name must not mutate the reply");
    await send(panel);
    await enter.onclick();
    assert.equal(uploads().length, 3);
    assert.equal(starts().length, 2);
    panel.leave();
    assert.deepEqual(discarded(), [first.scan_id]);
  } finally {restore();}
}

async function checkScanReset() {
  const first = fixture.complete, base = first.drafts[0];
  for (const change of ["new-paper", "expiry", "different-id"]) {
    const {panel, next, opened, starts, discarded, uploads, photo, restore} = scanHarness();
    try {
      await photo(first);
      if (change === "new-paper") button(panel, "別の紙を撮る").onclick();
      if (change === "expiry") {
        next.start = {ok: false, data: {error: "scan_expired"}};
        await button(panel, "処方入力へ").onclick();
        assert.match(content(panel), /期限が切れました/);
        assert.equal(starts().length, 1);
        assert.equal(opened.length, 0);
        next.start = {ok: true, data: {ok: true}};
      }
      const different = {...first, scan_id: "another-scan", drafts: [
        {...base, restore_prescriber: true, record: {...base.record, prescriber: ""}}]};
      await photo(different);
      if (change === "different-id") {
        assert.deepEqual(discarded(), [different.scan_id, first.scan_id]);
        assert.ok(button(panel, "処方入力へ").hidden);
        assert.equal(opened.length, 0);
      } else {
        assert.equal(uploads().at(-1).options.scanId, "");
        assert.deepEqual(discarded(), [first.scan_id]);
        await button(panel, "処方入力へ").onclick();
        assert.equal(opened[0][0].record.prescriber, "", "never transfer prescribers to a new scan");
      }
    } finally {restore();}
  }
  for (const invalid of [{missing: [1]}, {needs_head: true}, {missing_unknown: true}, {unreadable: 1},
    {reason: "mixed"}, {reason: undefined}, {drafts: [{...base, read_id: ""}]}]) {
    const {panel, opened, starts, discarded, photo, restore} = scanHarness();
    try {
      await photo({...first, ...invalid});
      const enter = button(panel, "処方入力へ");
      assert.ok(enter.hidden);
      await enter.onclick();
      assert.equal(starts().length, 0);
      assert.equal(opened.length, 0);
      assert.deepEqual(discarded(), [first.scan_id]);
    } finally {restore();}
  }
}

async function checkScanLateResponse() {
  const before = {hidden: document.hidden, listeners: new Set(listeners.visibilitychange)};
  const changed = () => listeners.visibilitychange.filter(handler => !before.listeners.has(handler));
  const hide = () => {
    document.hidden = true;
    for (const handler of changed()) handler();
    document.hidden = false;
  };
  try {
    for (const action of ["hidden", "cancel", "patient", "scope", "readOnly", "actor"]) {
      const {model, panel, next, opened, starts, discarded, photo, restore} = scanHarness();
      try {
        await photo(fixture.complete);
        let resolve;
        next.start = new Promise(done => {resolve = done;});
        const waiting = button(panel, "処方入力へ").onclick();
        if (action === "hidden") hide();
        else if (action === "cancel") await button(panel, "やめる").onclick();
        else if (action === "patient") model.patient = 2;
        else if (action === "scope") model.scope = "assigned";
        else if (action === "actor") model.actor = 2;
        else model.readOnly = true;
        resolve({ok: true, data: {ok: true}});
        await waiting;
        assert.ok(starts()[0].options.signal.aborted, action);
        assert.equal(opened.length, 0, action);
        assert.deepEqual(discarded(), [fixture.complete.scan_id], action);
      } finally {restore();}
    }
    const {panel, next, opened, uploads, discarded, restore} = scanHarness();
    try {
      let oldReply, currentReply;
      next.scan = new Promise(done => {oldReply = done;});
      const first = send(panel);
      hide();
      next.scan = new Promise(done => {currentReply = done;});
      const second = send(panel);
      oldReply({ok: true, data: fixture.complete});
      await first;
      assert.deepEqual(discarded(), [fixture.complete.scan_id]);
      assert.ok(button(panel, "写真を選ぶ").disabled);
      await send(panel);
      assert.equal(uploads().length, 2, "an older reply must not unlock the next upload");
      currentReply({ok: true, data: fixture.waiting});
      await second;
      assert.ok(!button(panel, "続けて撮る").disabled);
      assert.equal(opened.length, 0);
      panel.leave();
      assert.deepEqual(discarded(), [fixture.complete.scan_id, fixture.waiting.scan_id]);
    } finally {restore();}
  } finally {
    if (before.hidden === undefined) delete document.hidden; else document.hidden = before.hidden;
    assert.deepEqual(changed(), [], "no camera listener after leaving");
  }
}

async function checkScanCamera() {
  const navigator = sandbox.navigator, create = document.createElement;
  const {panel, uploads, restore} = scanHarness();
  const video = panel.querySelector("video");
  let reply, canvas;
  const preferences = [], stopped = [];
  try {
    sandbox.navigator = {mediaDevices: {async getUserMedia(request) {
      preferences.push(request);
      if (preferences.length === 1) throw Object.assign(new Error(), {name: "OverconstrainedError"});
      return {getTracks: () => [1, 2].map(n => ({stop: () => stopped.push(n)}))};
    }}};
    video.play = async () => {};
    video.videoWidth = 1440;
    video.videoHeight = 0;
    const camera = button(panel, "コードを撮る");
    await camera.onclick();
    assert.equal(preferences.length, 2);
    assert.equal(preferences[0].audio, false);
    assert.equal(preferences[0].video.facingMode.ideal, "environment");
    assert.ok(preferences[0].video.width.ideal && preferences[0].video.height.ideal);
    assert.deepEqual(Object.keys(preferences[1].video), ["facingMode"]);
    assert.ok(camera.disabled && !button(panel, "写真を選ぶ").disabled);
    await camera.onclick();
    assert.equal(uploads().length, 0);
    video.videoHeight = 1080;
    video.listeners.resize();
    assert.ok(!camera.disabled && document.activeElement === camera);
    document.createElement = tag => {
      const node = create(tag);
      if (tag !== "canvas") return node;
      canvas = node;
      node.getContext = () => ({drawImage: (...args) => {node.frame = args;}});
      node.toBlob = (done, mime, quality) => {reply = done; node.compression = [mime, quality];};
      return node;
    };
    const waiting = camera.onclick();
    assert.deepEqual([canvas.width, canvas.height], [1440, 1080]);
    assert.deepEqual(canvas.frame, [video, 0, 0]);
    assert.deepEqual(canvas.compression, ["image/jpeg", 0.93]);
    assert.deepEqual(stopped, [1, 2]);
    await camera.onclick();
    await send(panel);
    await button(panel, "やめる").onclick();
    reply({size: 20});
    await waiting;
    assert.equal(uploads().length, 0, "an encoded frame cannot be sent after leaving");
    assert.deepEqual([canvas.width, canvas.height], [0, 0]);
    assert.deepEqual(stopped, [1, 2]);
  } finally {
    if (navigator === undefined) delete sandbox.navigator; else sandbox.navigator = navigator;
    document.createElement = create;
    restore();
  }
}

async function checkScanAlternatives() {
  const h = rxWorkspaceHarness(), navigator = sandbox.navigator;
  try {
    h.answers["hc/settings"] = {settings: {"pharmacy.read.enabled": {value: true}}};
    const card = h.run("rxHistory")(1, () => true, null);
    await settle();
    button(card, "QRを読む").onclick();
    h.model.actor = 2;
    card.rxStart.refresh();
    h.model.actor = 1;
    card.rxStart.refresh();
    assert.equal(card.querySelector(".rx-scan"), null, "returning to the former operator cannot restore the scan");
    button(card, "QRを読む").onclick();
    const panel = card.querySelector(".rx-scan"), camera = button(panel, "コードを撮る");
    let calls = 0;
    sandbox.navigator = {mediaDevices: {async getUserMedia() {
      calls++;
      throw Object.assign(new Error(), {name: "NotAllowedError"});
    }}};
    await camera.onclick();
    await camera.onclick();
    assert.equal(calls, 1, "no retry on permission denial");
    assert.equal(document.activeElement, button(panel, "写真を選ぶ"));
    const copy = button(panel, "前回Doに切り替える");
    assert.ok(copy.hidden);
    card.rxStart.sources([{patient_id: 1}]);
    assert.ok(!copy.hidden);
    card.rxStart.sources([]);
    assert.ok(copy.hidden);
    await button(panel, "手入力に切り替える").onclick();
    assert.ok(!card.querySelector(".rx-scan"));
    assert.ok(card.querySelector(".rx-workspace"));
  } finally {
    if (navigator === undefined) delete sandbox.navigator; else sandbox.navigator = navigator;
    h.restore();
  }
}

module.exports = [whenPharmacy(collected("1429 checkScan", checkScan)),
  whenPharmacy(collected("1603 checkScanStart", checkScanStart)),
  whenPharmacy(collected("1603 checkScanReset", checkScanReset)),
  whenPharmacy(collected("1603 checkScanLateResponse", checkScanLateResponse)),
  whenPharmacy(collected("1603 checkScanCamera", checkScanCamera)),
  whenPharmacy(collected("1603 checkScanAlternatives", checkScanAlternatives))];
