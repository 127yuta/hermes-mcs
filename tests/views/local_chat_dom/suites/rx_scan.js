"use strict";
const assert = require("node:assert/strict");
const {sandbox, document, content, button, settle, listeners} = require("../runtime");
const {rxWorkspaceHarness, rxPreviousRecord, rxElectronicLine, rxFillLine, rxChecked, rxSplitFill, RX_TEST_AM} = require("../rx_support");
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
    assert.equal(noCamera.getAttribute("aria-label"), "処方せんQR・電子お薬手帳QR");
    assert.equal(content(noCamera.querySelector("h3")), "処方せんQR・電子お薬手帳QR");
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
    assert.match(content(tailOnly), /対象外1個.*処方せんQRか電子お薬手帳QR/);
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
    const review = open();
    answer = {...fixture.already_registered, drafts: [{...fixture.already_registered.drafts[0],
      blocked: "legacy_review", duplicate: null, read_id: null, record: null}]};
    await send(review);
    assert.match(content(review), /以前の記録と一部が一致.*登録できません.*原本と処方履歴を照合/);
    assert.doesNotMatch(content(review), /登録済み|処方ID/);
    assert.ok(button(review, "処方入力へ").hidden);
    assert.equal(drafts.length, 1);
    review.leave();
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
    const registered = {...fixture.already_registered.drafts[0], registered_version: 2};
    const fill = rxSplitFill();
    answer = {...fixture.already_registered, prescription_count: 2, drafts: [{...registered,
      scanned_fill: {kind: "refill", refill_count: 2},
      fill: {kind: "split", split: {current: 1, total: 2}, refill_count: 3,
        portions: [{current: 14, total: 28, unit: "日分"}]}},
    {...registered, duplicate: {...registered.duplicate, prescription_id: 8}, fill, scanned_fill: fill.original}]};
    await send(done);
    assert.match(content(done), /分割 全2回の1回目.*今回14日分／全28日分.*リフィル 総使用3回.*何回目かは原本で確認/);
    assert.doesNotMatch(content(done), /撮り直す/);
    assert.match(content(done), /今回読み取った処方せんQR.*総使用2回.*登録済みの指示.*総使用3回/);
    assert.match(content(done), /今回読み取った処方せんQR.*剤1 今回14日分.*登録済みの指示.*訂正後の指示.*剤1 今回8日分.*剤2 今回10日分.*登録 1行目 7日分、2行目 10日分/);
    assert.ok(button(done, "登録済みの処方を開く（交付日 2024-12-01・処方ID 8）"));
    const jump = button(done, "登録済みの処方を開く（交付日 2024-12-01・処方ID 1）");
    for (const version of [1, 3, undefined]) {
      item.registerVersion = version;
      await jump.onclick();
      assert.ok(!item.open && !jump.disabled);
      assert.match(content(done), /同じ版の処方を確認できません.*履歴の表示を更新/);
    }
    item.registerVersion = 2;
    const second = document.createElement("details");
    second.dataset.registerRecord = "1:prescription_id:1";
    second.registerVersion = 2;
    list.append(second);
    await jump.onclick();
    assert.ok(!item.open && !second.open);
    second.remove();
    await jump.onclick();
    assert.equal(item.dataset.registerRecord, "1:prescription_id:1");
    assert.ok(item.open);
    assert.equal(document.activeElement, summary);
    item.open = false;
    answer = {...answer, prescription_count: 1, drafts: [{...answer.drafts[0], registered_version: undefined}]};
    await send(done);
    await button(done, "登録済みの処方を開く（交付日 2024-12-01・処方ID 1）").onclick();
    assert.ok(!item.open);
    assert.match(content(done), /同じ版の処方を確認できません/);
    answer = {...answer, prescription_count: 1, drafts: [{...answer.drafts[0], duplicate: null}]};
    await send(done);
    assert.doesNotMatch(content(done), /登録済みの処方を開く|総使用3回|今回14日分/);
    const scanned = {...fill.original, portions: fill.original.portions.slice(0, 1)};
    const cancelledSplit = {kind: "ordinary", basis: "corrected", original: scanned, split: null, portions: [],
      registered: [{position: 1, days: 14, times: null}]};
    answer = {...fixture.already_registered, drafts: [{...registered, scanned_fill: scanned, fill: cancelledSplit}]};
    await send(done);
    assert.match(content(done), /今回読み取った処方せんQR.*今回14日分／全28日分.*登録済みの指示.*分割・リフィルの記載なし.*登録 14日分/);
    assert.equal(content(done).match(/今回14日分/g).length, 1);
    assert.ok(button(done, "処方入力へ").hidden);
    answer = {...answer, drafts: [{...registered, scanned_fill: scanned, fill: null}]};
    await send(done);
    assert.match(content(done), /登録済みの指示.*指示を確認できません/);
    assert.doesNotMatch(content(done), /分割・リフィルの記載なし|登録 14日分/);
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

async function checkRegisteredScanHistory() {
  const h = rxWorkspaceHarness(), registered = fixture.already_registered, draft = registered.drafts[0];
  const rx = prescription_id => rxPreviousRecord({prescription_id, issued_on: draft.duplicate.issued_on});
  const offsets = [];
  let release;
  const delayed = new Promise(resolve => {release = resolve;});
  h.answers["hc/settings"] = {settings: {"pharmacy.read.enabled": {value: true}}};
  h.answers["hc/pharmacy/prescriptions"] = async ({id, offset}) => {
    if (id === 5) await delayed;
    if (!id) offsets.push(offset);
    const ids = id ? [id] : offset === 0 ? [9] : offset === 1 ? [1, 8] : [5, 4];
    return {items: ids.map(rx), more: !id && offset < 3, history_revision: 1};
  };
  const drafts = [1, 8, 5].map(prescription_id => ({...draft, registered_version: rx(prescription_id).version,
    duplicate: {...draft.duplicate, prescription_id}}));
  h.writes["pharmacy/prescription.scan"] = () => ({ok: true, data: {...registered, drafts, prescription_count: drafts.length}});
  const card = h.run("rxHistory")(1, () => true, null);
  try {
    await settle();
    button(card, "QRを読む").click();
    const panel = card.querySelector(".rx-scan"), list = card.querySelector(".rx-history");
    await send(panel);
    const open = id => button(panel, `登録済みの処方を開く（交付日 ${draft.duplicate.issued_on}・処方ID ${id}）`).onclick();
    const rows = id => list.querySelectorAll('[data-register-record="1:prescription_id:' + id + '"]');
    const more = button(card, "以前の処方を表示");
    await open(1);
    const first = rows(1)[0];
    first.open = false;
    await open(8);
    await more.onclick();
    assert.equal(rows(1).length, 1);
    assert.equal(rows(8).length, 1);
    await open(1);
    assert.ok(first.open);
    assert.equal(document.activeElement, first.querySelector("summary"));
    // The regular page can also arrive before the individual lookup finishes.
    const pending = open(5);
    await more.onclick();
    const paged = rows(5)[0];
    release();
    await pending;
    assert.equal(rows(5).length, 1);
    assert.ok(paged.open);
    assert.equal(document.activeElement, paged.querySelector("summary"));
    assert.equal(rows(4).length, 1);
    assert.deepEqual(offsets, [0, 1, 3]);
    assert.deepEqual(h.posts.map(([path]) => path), [scanPath]);
  } finally {card.querySelector(".rx-scan")?.leave(); h.restore();}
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

async function checkScanDocumentRefusal() {
  const {panel, photo, starts, restore} = scanHarness();
  const empty = {...fixture.complete, drafts: [], prescription_count: 0, rp_count: 0, line_count: 0, information_only_421: 1};
  const status = () => content(panel.querySelector(".state-note"));
  try {
    await photo(empty);
    assert.match(status(), /処方の情報がありません/);
    await photo({...empty, document_blocked: "not_dispensed_here"});
    assert.match(status(), /この薬局が調剤した記録ではありません/);
    assert.doesNotMatch(status(), /処方の情報がありません/);
    assert.ok(button(panel, "処方入力へ").hidden);
    await photo({...empty, prescription_count: 1, rp_count: 1, line_count: 1,
      drafts: [{blocked: "not_dispensed_here", record: null, read_id: null}]});
    assert.match(status(), /この薬局が調剤した記録ではありません/);
    assert.ok(button(panel, "処方入力へ").hidden);
    assert.equal(starts().length, 0);
    const mixed = {...fixture.complete, information_only_421: 1, document_blocked: "not_dispensed_here"};
    await photo(mixed);
    assert.match(status(), /この薬局が調剤した記録ではありません。.*続けて撮ってください/);
    assert.equal(button(panel, "処方入力へ").hidden, false);
    await button(panel, "別の紙を撮る").onclick();
    assert.doesNotMatch(status(), /この薬局が調剤/);
    await photo({...mixed, prescription_count: 3, drafts: [...mixed.drafts,
      {blocked: "not_dispensed_here"}, {blocked: "not_own_pharmacy"}]});
    assert.equal(status().match(/この薬局が調剤/g)?.length, 1);
    assert.match(status(), /別の薬局が調剤/);
    await button(panel, "処方入力へ").onclick();
    assert.deepEqual(starts()[0].body.read_ids, [mixed.drafts[0].read_id]);
  } finally {restore();}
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

async function checkScanCameraPatientSwitch() {
  const focused = document.activeElement;
  const {model, panel, photo, uploads, starts, opened, discarded, restore} = scanHarness();
  const navigator = sandbox.navigator, nextPatient = document.createElement("button");
  const video = panel.querySelector("video"), stopped = [];
  let grant, plays = 0;
  try {
    document.body.append(panel, nextPatient);
    await photo(fixture.waiting);
    sandbox.navigator = {mediaDevices: {getUserMedia: () => new Promise(resolve => {grant = resolve;})}};
    video.play = async () => {plays++;};
    const camera = button(panel, "続けて撮る");
    const pending = camera.onclick();
    assert.ok(camera.disabled);
    model.patient = 2;
    nextPatient.focus();
    grant({getTracks: () => [1, 2].map(id => ({stop: () => stopped.push(id)}))});
    await pending;
    assert.deepEqual(stopped, [1, 2]);
    assert.equal(plays, 0);
    assert.equal(video.srcObject, null);
    assert.ok(!panel.isConnected);
    assert.equal(document.activeElement, nextPatient);
    assert.deepEqual(discarded(), [fixture.waiting.scan_id]);
    assert.equal(uploads().length, 1);
    assert.equal(starts().length + opened.length, 0);
  } finally {
    if (navigator === undefined) delete sandbox.navigator; else sandbox.navigator = navigator;
    nextPatient.remove();
    restore();
    document.activeElement = focused;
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

function scanDraft(key, medium = "rx") {
  const date = "2026-12-" + ({A: "16", B: "17", C: "18"})[key], book = medium === "techo";
  return {read_id: "read-" + key, source_kind: medium, source_ref: "ref-" + key, patient: "match",
    source_version: book ? "08" : "11", date_basis: book ? "dispensed" : "issued",
    rp_count: 1, line_count: 1, checks: [], dispensed_on: book ? date : null,
    record: {issued_on: book ? "" : date, institution: "合成" + key + "医院", department: "見本科", prescriber: "", prescription_kind: "",
      lines: [rxElectronicLine("合成" + key + "錠", {selection_digest: "a".repeat(64)})],
      product_units: {"1": "錠"}, direction_masters: {[RX_TEST_AM.code]: RX_TEST_AM}}};
}
function registered({values}, id = 61) {
  return {ok: true, data: {record: {...values, patient_id: 1, prescription_id: id, version: 1,
    rp_numbers: [1], entry_method: "read", dispensed_on: null, issued_on_basis: "rx_51",
    read_source_kind: "rx", read_source_version: "11"}}};
}
const submitRead = form => form.onsubmit({preventDefault() {}});
async function withRegistration(pharmacist, check) {
  const h = rxWorkspaceHarness({pharmacist, readBasis: "rx_51"}), crypto = sandbox.crypto;
  try {
    let serial = 0;
    sandbox.crypto = {randomUUID: () => "00000000-0000-4000-8000-" + String(++serial).padStart(12, "0")};
    await check(h);
  } finally {if (crypto === undefined) delete sandbox.crypto; else sandbox.crypto = crypto; h.restore();}
}
async function withReads(drafts, check, pharmacist = false, beforeScan = null) {
  await withRegistration(pharmacist, async h => {
    h.answers["hc/settings"] = {settings: {"pharmacy.read.enabled": {value: true}}};
    h.writes["pharmacy/prescription.scan"] = () => ({ok: true, data: {...fixture.complete, drafts,
      prescription_count: drafts.length, rp_count: drafts.length, line_count: drafts.length}});
    h.writes["pharmacy/prescription.scan-start"] = () => ({ok: true, data: {ok: true}});
    h.writes["pharmacy/prescription.scan-discard"] = () => ({ok: true, data: {}});
    const card = h.run("rxHistory")(1, () => true);
    await settle();
    const manual = beforeScan && await beforeScan(h, card);
    button(card, manual ? "別の処方をQRで撮る" : "QRを読む").onclick();
    const panel = card.querySelector(".rx-scan");
    await send(panel);
    await button(panel, "処方入力へ").onclick();
    await settle();
    const action = (key, cls = "select") => panel.querySelectorAll(".rx-read-" + cls)
      .find(b => b.getAttribute("aria-label").includes("合成" + key + "医院"));
    const open = async key => {action(key).onclick(); await settle(); return panel.querySelector(".rx-workspace");};
    const discards = () => h.posts.filter(([path]) => path === scanPath + "-discard").length;
    try {await check({h, panel, card, action, open, discards, manual});}
    finally {panel.leave();}
  });
}

async function checkScanQueue() {
  const a = scanDraft("A");
  a.record.lines[0].days = null;
  await withReads([a, scanDraft("B"), scanDraft("C")], async ({h, card, panel, action, open, discards}) => {
    assert.equal(panel.querySelector("form"), null, "choosing a later prescription does not require opening the first");
    assert.equal(document.activeElement, action("A"));
    assert.match(content(panel), /未保存の処方が3件/);
    assert.match(content(panel), /合成B医院[\s\S]*処方せんQR[\s\S]*交付日 2026-12-17[\s\S]*RP1・薬品1行/);
    assert.equal(h.run("editingControls")(panel).length, 3);
    const first = await open("A"), rp = first.grid.rps()[0];
    h.type(first, "13", rp.inputs.days);
    h.type(first, "2026-12-19", first.querySelector('[name="issued_on"]'));
    h.type(first, "2026-12-20", rp.inputs.started_on);
    first.querySelector(".rx-read-switch").onclick();
    assert.equal(content(action("A")), "入力に戻る");
    assert.equal(h.reviews.length, 0);
    const second = await open("B");
    assert.notEqual(first, second);
    const focused = document.activeElement;
    first.focusEntry();
    first.querySelector(".rx-read-next").onclick();
    assert.ok(document.activeElement === focused, "the parked read cannot take focus from a different prescription");
    assert.equal(second.querySelector('[name="issued_on"]').value, "2026-12-17");
    assert.equal(second.grid.rps()[0].inputs.started_on.value, "");
    assert.equal(h.run("editingControls")(panel).length, 3);
    let finish;
    h.answers["hc/pharmacy/prescriptions"] = () => new Promise(resolve => {finish = resolve;});
    h.writes["pharmacy/prescription.create"] = body => registered(body);
    const saving = submitRead(second);
    await settle();
    assert.equal(h.reviews.length, 1);
    assert.equal(h.created().length, 1);
    assert.equal(h.created()[0][1].read.id, "read-B");
    assert.equal(action("B"), undefined);
    assert.equal(document.activeElement, action("A"));
    assert.match(content(panel), /登録しました。[\s\S]*未保存の処方が2件/);
    assert.equal(card.querySelector(".rx-saved-next").dataset.prescription, "61");
    const third = await open("C");
    finish({items: [], previous: [], more: false});
    await saving;
    assert.equal(panel.querySelector("form"), third);
    assert.equal(third.querySelector('[name="issued_on"]').value, "2026-12-18");
    assert.equal(third.grid.rps()[0].inputs.started_on.value, "");
    third.querySelector(".rx-read-switch").onclick();
    h.review(() => false);
    await action("C", "discard").onclick();
    assert.ok(action("C"), "back from discard keeps this draft");
    h.review(() => true);
    await action("C", "discard").onclick();
    assert.equal(action("C"), undefined);
    assert.equal(h.run("editingControls")(panel).length, 1);
    assert.equal(discards(), 0, "dropping one draft cannot revoke another read");
    assert.equal(await open("A"), first);
    assert.equal(first.querySelector('[name="issued_on"]').value, "2026-12-19");
    assert.equal(first.grid.rps()[0].inputs.days.value, "13");
    assert.equal(first.grid.rps()[0].inputs.started_on.value, "2026-12-20");
    assert.ok(first.querySelector(".rx-read-switch").hidden);
    assert.equal(h.created().length, 1);
    assert.equal(h.updated().length, 0);
    h.review(() => false);
    await button(panel, "やめる").onclick();
    assert.equal(card.querySelector(".rx-scan"), panel);
    h.review(() => true);
    await button(panel, "やめる").onclick();
    assert.equal(discards(), 1);
    assert.equal(card.querySelector(".rx-scan"), null);
  });
}

async function checkScanQueueUncertain() {
  for (const reason of ["timeout", "different", "unused", "noKey"]) {
    await withReads([scanDraft("A"), scanDraft("B")], async ({h, panel, action, open, discards}) => {
      let reply;
      h.writes["pharmacy/prescription.create"] = () => new Promise(resolve => {reply = resolve;});
      const form = await open("B"), back = form.querySelector(".rx-read-switch");
      if (reason === "noKey") delete sandbox.crypto;
      const sent = submitRead(form);
      await settle();
      back.onclick();
      await button(panel, "やめる").onclick();
      assert.equal(discards(), 0);
      assert.equal(panel.querySelector("form"), form);
      const body = h.created()[0][1];
      reply(reason === "different" ? registered({values: {...body.values, institution: "別医院"}}) : {unknown: true});
      await sent;
      assert.match(content(form), reason === "noKey" ? /登録できたか確認できません/ : /登録結果/);
      assert.ok(back.disabled);
      back.onclick();
      if (reason !== "noKey") await button(panel, "やめる").onclick();
      assert.equal(h.reviews.length, 1);
      assert.equal(discards(), 0);
      assert.equal(panel.querySelector("form"), form);
      assert.equal(h.created().length, 1);
      assert.equal(body.read.id, "read-B");
      if (reason === "timeout") {
        h.writes["pharmacy/prescription.create"] = body => registered(body);
        await form.querySelector(".rx-resend").onclick();
        assert.deepEqual(h.created()[1][1], body);
        assert.equal(action("B"), undefined);
        assert.ok(action("A"));
        assert.equal(h.reviews.length, 1);
      } else if (reason === "unused") {
        h.writes["pharmacy/prescription.create"] = () => ({ok: false, data: {
          error: "invalid_fields", fields: ["expected_digest"], request_key_unused: true}});
        await form.querySelector(".rx-resend").onclick();
        assert.deepEqual(h.created()[1][1], body);
        assert.equal(back.disabled, false);
        back.onclick();
        assert.equal(content(action("B")), "入力に戻る");
        assert.equal(document.activeElement, action("A"));
      }
    });
  }
}

async function checkScanQueueUnknownResult() {
  const create = "pharmacy/prescription.create", history = "hc/pharmacy/prescriptions";
  for (const change of ["version", "expired", "range", "duringRead"]) {
    await withReads([scanDraft("A"), scanDraft("B")], async ({h, card, panel, open, action, discards}) => {
      const first = await open("A");
      first.querySelector(".rx-read-switch").onclick();
      const form = await open("B"), next = form.querySelector(".rx-next");
      h.writes[create] = () => ({unknown: true});
      await submitRead(form);
      const retry = next.querySelector(".rx-resend");
      assert.ok(!retry.hidden && !button(next, "入力を終了"));
      const active = document.activeElement;
      for (const control of form.querySelectorAll(".rx-read-prev, .rx-read-next")) {
        assert.ok(control.disabled);
        control.click();
      }
      assert.equal(h.press(form, "F8").defaultPrevented, false);
      assert.ok(document.activeElement === active);
      const restrict = () => Object.assign(h.model, {scope: "assigned", scopeResolved: {patients: [], projects: []}});
      if (change === "range") restrict();
      h.writes[create] = () => ({ok: false, status: 409, data: {error: "version_conflict"}});
      const clock = h.run("Date"), now = clock.now;
      if (change === "expired") clock.now = () => now() + 24 * 3600 * 1000;
      try {await retry.onclick();} finally {clock.now = now;}
      const writes = ["version", "duringRead"].includes(change) ? 2 : 1;
      assert.equal(h.created().length, writes);
      if (writes === 2) assert.deepEqual(h.created()[1][1], h.created()[0][1]);
      if (change === "range") {
        assert.ok(!card.querySelector(".rx-scan"));
        return;
      }
      assert.ok(retry.hidden && form.querySelector(".rx-read-switch").disabled);
      const check = button(next, "処方履歴を確認"), end = button(next, "入力を終了");
      assert.ok(check && end, "a lost result must not trap this chart after resending becomes unsafe");
      assert.match(content(next), /登録結果が不明/);
      await retry.onclick();
      await submitRead(form);
      action("A").onclick();
      assert.equal(panel.querySelector(".rx-workspace"), form);
      const old = card.querySelector(".rx-history");
      h.answers[history] = () => {throw new Error("合成の失敗");};
      await check.onclick();
      assert.equal(card.querySelector(".rx-history"), old);
      assert.match(content(next), /履歴を更新できません/);
      assert.equal(document.activeElement, check);
      let finish;
      h.answers[history] = () => new Promise(resolve => {finish = resolve;});
      const refreshing = check.onclick();
      await settle();
      const requests = h.reads.length;
      await check.onclick();
      assert.equal(h.reads.length, requests);
      if (change === "duringRead") restrict();
      if (change === "expired") end.focus();
      finish({items: [rxPreviousRecord({prescription_id: 61, version: 2})], more: false, previous: []});
      await refreshing;
      assert.equal(h.created().length, writes);
      if (change === "duringRead") {
        assert.ok(!card.querySelector(".rx-scan"));
        assert.equal(card.querySelector(".rx-history"), old);
        return;
      }
      const fresh = card.querySelector(".rx-history");
      assert.ok(fresh !== old);
      assert.equal(document.activeElement, change === "expired" ? end : fresh.querySelector(".rx-headline"));
      assert.doesNotMatch(content(card.querySelector(".rx-saved-next")), /登録しました/);
      const viewed = fresh.querySelector(".rx-record");
      viewed.open = true;
      viewed.ontoggle();
      viewed.querySelector(".rx-resume-entry").onclick();
      assert.equal(document.activeElement, next);
      assert.equal(panel.querySelector(".rx-workspace"), form);
      assert.ok(panel.contains(first));
      assert.equal(discards(), 0);
      h.review(() => false);
      await end.onclick();
      assert.equal(card.querySelector(".rx-scan"), panel);
      assert.match(h.reviews.at(-1).fields[0][1], /登録結果が不明/);
      assert.match(h.reviews.at(-1).description, /入力を残すには「戻る」/);
      assert.doesNotMatch(h.reviews.at(-1).description, /編集を続け/);
      h.review(() => true);
      await (change === "expired" ? button(panel, "やめる") : end).onclick();
      assert.ok(!card.querySelector(".rx-scan"));
      assert.equal(discards(), 1);
      assert.equal(h.created().length, writes);
    });
  }
}

async function checkScanQueueHistory() {
  await withReads([scanDraft("A"), scanDraft("B")], async ({h, card, panel, action, open, discards}) => {
    h.answers["hc/pharmacy/prescriptions"] = () => {throw new Error("合成の読込失敗");};
    h.writes["pharmacy/prescription.create"] = body => registered(body);
    const form = await open("B");
    await submitRead(form);
    const receipt = card.querySelector(".rx-saved-next"), refresh = receipt.querySelector(".read-problem");
    assert.match(content(receipt), /処方ID 61 を登録しました[\s\S]*処方履歴を更新できません/);
    assert.equal(document.activeElement, action("A"));
    const a = await open("A");
    h.answers["hc/pharmacy/prescriptions"] = {items: [], more: false, previous: []};
    await refresh.querySelector("button").onclick();
    assert.equal(receipt.querySelector(".read-problem"), null);
    assert.equal(panel.querySelector("form"), a);
    assert.equal(h.created().length, 1);
    assert.equal(h.created()[0][1].read.id, "read-B");
    assert.equal(h.reviews.length, 1);
    assert.equal(discards(), 0);
  });
}

async function checkScanQueueLifetime() {
  const history = "hc/pharmacy/prescriptions";
  for (const stage of ["preview", "create", "parked"]) {
    await withReads([scanDraft("A"), scanDraft("B")], async ({h, card, panel, open, action, discards}) => {
      const kind = stage === "create" ? "create" : "preview";
      h.writes["pharmacy/prescription." + kind] = () => ({ok: false, status: 409, data: {error: "read_registered"}});
      const form = await open("A"), next = form.querySelector(".rx-next");
      await submitRead(form);
      const check = button(next, "処方履歴を確認"), back = form.querySelector(".rx-read-switch");
      assert.ok(check && !button(next, "入力を終了"));
      assert.match(content(next), /登録済み/);
      assert.match(content(next), /未保存.*消えます/);
      assert.ok(button(form, "登録前に確認").disabled && !back.disabled);
      const old = card.querySelector(".rx-history");
      h.answers[history] = () => {throw new Error("合成の失敗");};
      await check.onclick();
      assert.equal(card.querySelector(".rx-history"), old);
      assert.match(content(next), /履歴を更新できません.*登録済み/);
      let finish;
      h.answers[history] = () => new Promise(resolve => {finish = resolve;});
      const reading = check.onclick();
      await settle();
      const count = h.reads.length;
      await check.onclick();
      assert.equal(h.reads.length, count);
      if (stage === "parked") back.onclick();
      finish({items: [rxPreviousRecord({prescription_id: 71, version: 3})], previous: [], more: false});
      await reading;
      if (stage !== "parked") {
        const fresh = card.querySelector(".rx-history");
        assert.ok(fresh !== old && fresh.contains(document.activeElement));
        assert.doesNotMatch(content(next), /履歴を更新できません/);
        assert.equal(panel.querySelector(".rx-workspace"), form);
        back.onclick();
      }
      assert.equal(document.activeElement, action("B"));
      assert.equal(action("A"), undefined);
      assert.equal(h.created().length, stage === "create" ? 1 : 0);
      assert.equal(discards(), 0);
    });
  }

  // A background preview for a parked form must not overwrite or focus the current one.
  await withReads([scanDraft("A"), scanDraft("B")], async ({h, panel, action, open}) => {
    let expire;
    h.writes["pharmacy/prescription.preview"] = body => body.read.id === "read-A" ?
      new Promise(resolve => {expire = resolve;}) : rxChecked(body);
    const a = await open("A");
    h.flush();
    await settle();
    a.querySelector(".rx-read-switch").onclick();
    const b = await open("B"), field = b.grid.rows()[0].inputs.amount;
    field.focus();
    expire({ok: false, data: {error: "scan_expired"}});
    await settle();
    assert.equal(document.activeElement, field);
    assert.equal(panel.querySelector("form"), b);
    b.querySelector(".rx-read-switch").onclick();
    assert.equal(action("A"), undefined);
    assert.equal(document.activeElement, action("B"));
  });
  for (const error of ["scan_expired", "version_conflict"]) {
    await withReads([scanDraft("A"), scanDraft("B")], async ({h, panel, action, open}) => {
      h.writes["pharmacy/prescription.preview"] = body => body.read.id === "read-A" ?
        {ok: false, data: {error}} : rxChecked(body);
      const a = await open("A");
      await submitRead(a);
      assert.ok(button(a, "登録前に確認").disabled);
      a.querySelector(".rx-read-switch").onclick();
      assert.equal(action("A"), undefined);
      if (error === "scan_expired") {
        assert.match(content(panel), /期限切れ/);
        assert.equal(document.activeElement, action("B"));
        assert.equal((await open("B")).querySelector('[name="issued_on"]').value, "2026-12-17");
      } else assert.equal(action("B"), undefined);
      assert.equal(h.created().length, 0);
    });
  }
  for (const [field, value] of [["patient", 2], ["actor", 2], ["scope", "assigned"], ["readOnly", true], ["resident", false]]) {
    await withReads([scanDraft("A"), scanDraft("B")], async ({h, open}) => {
      const form = await open("A");
      h.model[field] = value;
      // Before the DOM observer or refreshActor has run, the original owner is already invalid.
      await submitRead(form);
      assert.equal(h.reviews.length, 0, field);
      assert.equal(h.created().length, 0, field);
      assert.equal(h.posts.some(([path]) => path.endsWith(".preview")), false, field);
    });
    await withReads([scanDraft("A"), scanDraft("B")], async ({h, card, action, open, discards}) => {
      const stale = action("A"), b = await open("B");
      let reply;
      h.writes["pharmacy/prescription.create"] = () => new Promise(resolve => {reply = resolve;});
      const sent = submitRead(b);
      await settle();
      const previous = h.model[field];
      h.model[field] = value;
      card.rxStart.refresh();
      h.model[field] = previous;
      card.rxStart.refresh();
      stale.onclick();
      reply(registered(h.created()[0][1]));
      await sent;
      assert.equal(discards(), 1, field);
      assert.equal(card.querySelector(".rx-scan"), null, field);
      assert.equal(card.querySelector(".rx-saved-next").dataset.prescription, undefined, field);
      assert.equal(h.created().length, 1);
    });
  }
}

async function checkScanQueueOrigins() {
  await withReads([scanDraft("A", "rx")], async ({h, panel}) => {
    const form = panel.querySelector(".rx-workspace");
    h.type(form, "", form.querySelector('[name="issued_on"]'));
    const name = form.querySelector(".rx-read-next").getAttribute("aria-label");
    assert.match(name, /^交付日へ.*原本の交付日を入力/);
    assert.doesNotMatch(name, /処方日/);
  });
  await withReads([scanDraft("A", "techo"), scanDraft("B")], async ({h, panel, action}) => {
    const form = panel.querySelector(".rx-workspace");
    assert.equal(form.querySelector('[name="institution"]').value, "合成B医院");
    assert.equal(form.querySelector('[name="issued_on"]').value, "2026-12-17");
    assert.match(content(form), /参照のみ[\s\S]*合成A医院[\s\S]*調剤日 2026-12-16/);
    assert.equal(action("A"), undefined);
    assert.equal(action("B"), undefined);
    h.writes["pharmacy/prescription.create"] = body => registered(body);
    await submitRead(form);
    assert.equal(h.created().length, 1);
    assert.equal(h.created()[0][1].read.id, "read-B");
    assert.equal(h.created()[0][1].values.issued_on, "2026-12-17");
    assert.ok(!h.created()[0][1].use_dispensed_on);
    assert.equal(panel.querySelector(".rx-workspace"), null);
  });
  const {panel, photo, starts, opened, restore} = scanHarness();
  try {
    const complete = fixture.complete, a = scanDraft("A");
    await photo({...complete, drafts: [a, a], prescription_count: 2});
    assert.ok(button(panel, "処方入力へ").hidden, "a repeated read ID cannot enter the queue");
    for (const [blocked, expected] of [["creator_unverified", /医療関係者/], ["in_hospital", /院内/],
      ["pharmacy_unverified", /薬局コード/]]) {
      await photo({...complete, drafts: [{record: null, read_id: null, blocked}]});
      assert.match(content(panel), expected);
      assert.ok(button(panel, "処方入力へ").hidden);
    }
    assert.equal(starts().length + opened.length, 0);
  } finally {restore();}
}

async function checkScanTechoOneScreenSelectionAndHistory() {
  const book = scanDraft("A", "techo");
  book.matches = [{kind: "prescription", id: 7, version: 3, reason: "recent_source", conflict: false,
    date_basis: "issued", issued_on: "2026-12-15", dispensed_on: null, institution: "合成A医院", department: "見本科",
    differences: {drug: "same", usage: "unknown", days: "same"}}];
  await withReads([book], async ({h, card, panel}) => {
    h.model.staff = [{staff_id: 1, name: "合成 薬剤師", active: true, qualifications: ["pharmacy.pharmacist"]}];
    // 手帳の初期状態では新規フォームを開かず、1画面で既存確認・保留・照合・新規・調剤資料履歴を選べる。
    assert.equal(panel.querySelector("form"), null);
    assert.ok(button(panel, "既存の処方を確認する"));
    assert.ok(button(panel, "調剤資料として保留"));
    assert.ok(button(panel, "新しい処方として入力する"));
    assert.ok(button(panel, "調剤資料履歴を開く"));

    // 調剤資料履歴を開くと GET hc/pharmacy/dispensing-sources が呼ばれる。
    h.answers["hc/pharmacy/dispensing-sources"] = {
      items: [{read_source_id: 88, patient_id: 1, dispensed_on: "2026-12-16",
        source_institution: "合成A医院", source_department: "見本科", state: "pending", version: 1}],
      revision: "1", more: false,
    };
    button(panel, "調剤資料履歴を開く").onclick();
    await settle();
    assert.match(content(panel), /調剤資料ID 88・第1版/);

    // 調剤資料として保留は確認ダイアログをキャンセルすると送信 0 回、承認で action:"hold" が確定しキューから完了する。
    h.writes["pharmacy/prescription.reconcile-preview"] = () => ({
      ok: true, data: {action: "hold", digest: "f".repeat(64),
        source: {dispensed_on: "2026-12-16", source_institution: "合成A医院", source_department: "見本科", lines: []}},
    });
    h.writes["pharmacy/prescription.reconcile"] = () => ({
      ok: true, data: {record: {read_source_id: 89, patient_id: 1, version: 1, state: "pending"}},
    });
    h.review(() => false);
    await button(panel, "調剤資料として保留").onclick();
    await settle();
    assert.equal(h.posts.filter(([p]) => p.endsWith("prescription.reconcile")).length, 0);
    h.review(() => true);
    await button(panel, "調剤資料として保留").onclick();
    await settle();
    const writes = h.posts.filter(([p]) => p.endsWith("prescription.reconcile"));
    assert.equal(writes.length, 1);
    assert.equal(writes[0][1].action, "hold");
    assert.equal(card.querySelector(".rx-scan"), null);
  });

  // 読取設定が OFF でもカード上の「調剤資料履歴」から既存履歴を開ける。
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    h.answers["hc/settings"] = {settings: {"pharmacy.read.enabled": {value: false}}};
    h.answers["hc/pharmacy/dispensing-sources"] = {
      items: [{read_source_id: 90, patient_id: 1, dispensed_on: "2026-12-16",
        source_institution: "合成停止後医院", source_department: "", state: "stale", version: 2}],
      revision: "2", more: false,
    };
    const card = h.run("rxHistory")(1, () => true);
    document.body.append(card);
    try {
      await settle();
      assert.ok(button(card, "QRを読む").hidden);
      const historyBtn = card.querySelector(".rx-open-dispensing-sources");
      assert.ok(historyBtn);
      historyBtn.onclick();
      await settle();
      assert.match(content(card), /要再照合[\s\S]*合成停止後医院[\s\S]*調剤資料ID 90・第2版/);
    } finally {card.remove();}
  } finally {h.restore();}
}

function comparisonBook(h, held = true) {
  const source = {read_source_id: held ? 81 : null, version: held ? 4 : null, read_source_kind: "techo",
    state: held ? "pending" : "preview", source_institution: "合成医院",
    dispensed_on: "2026-12-18", lines: [{position: 1, drug_name: "合成C錠"}]};
  const other = {...source, patient_id: 1, read_source_id: 82};
  if (held) h.answers["hc/pharmacy/dispensing-sources"] = params => params.id ?
    {record: {...source, patient_id: 1, versions: []}} :
    {revision: String(source.version), more: false, items: [{...source, patient_id: 1}, other]};
  const pair = {source_position: 1, prescription_position: 1};
  h.writes["pharmacy/prescription.preview"] = body => {
    const link = body.dispensing_link, chosen = link?.pairs;
    const book = link?.read_source_id === 82 ? other : {...source};
    if (link?.read_source_id && link.expected_version !== book.version) {
      return {ok: false, status: 409, data: {error: "version_conflict"}};
    }
    const result = rxChecked(body, link ? {digest: chosen ? "c".repeat(64) : null,
      dispensing_link: {source: book, proposals: chosen ? [] : [pair], pairs: chosen || [], unmatched: [],
        comparisons: [{...pair, fields: {days: {status: "different", prescription: 7, source: 10}}}]},
      three_layer: {layers: {dispensed: {present: true, lines: book.lines}}}} : {});
    if (body.read) result.data.header.issued_on_basis = "rx_51";
    return result;
  };
  return {source, pair};
}

async function selectBook(form, key = "held-81") {
  const select = form.querySelector(".rx-dispensing-choice");
  if (key.startsWith("held-")) {
    assert.ok(!select.options.find(option => option.value === "load").disabled);
    select.value = "load";
    await select.onchange();
  }
  assert.ok(!select.options.find(option => option.value === key).disabled);
  select.value = key;
  await select.onchange();
}

function approveBook(h) {
  h.review(async options => {
    const accept = document.createElement("button"), root = document.createElement("div");
    root.append(...options.decision.evidence, options.decision.field, accept);
    document.body.append(root);
    try {
      options.decision.bind(accept);
      await settle();
      assert.equal(accept.disabled, false);
      return options.collect();
    } finally {root.remove();}
  });
}

async function registerBook(h, form, held) {
  approveBook(h);
  h.writes["pharmacy/prescription.create"] = body => {
    const result = registered(body);
    if (!body.read) Object.assign(result.data.record, {entry_method: "manual", issued_on_basis: null});
    result.data.dispensing_source = {read_source_id: 81, patient_id: 1, version: held ? 5 : 2,
      state: "linked", prescription_id: 61, prescription_version: 1};
    return result;
  };
  await submitRead(form);
  assert.equal(h.created().length, 1);
}

async function manualComparison(h, card) {
  button(card, "手入力").click();
  await settle();
  const form = card.querySelector(".hc-adder").firstChild;
  h.type(form, "2026-12-16", form.querySelector('[name="issued_on"]'));
  await rxFillLine(h, form, rxElectronicLine("合成A錠"));
  const book = comparisonBook(h);
  await selectBook(form);
  h.flush(); await settle();
  button(form, "差分・確認").click();
  assert.match(content(form.querySelector(".rx-outlook")), /資料ID 81 第4版/);
  // Parking the form retires its comparison, so keep the button shown before the scan.
  const jump = form.querySelector(".rx-compare-jump");
  assert.match(content(jump.parentNode), /手帳の調剤1行目/);
  return {form, jump, ...book};
}

async function checkBookUsedByOtherPaper(held = false, manualFirst = false) {
  const book = scanDraft("C", "techo"), key = held ? "held-81" : "scan-0";
  const drafts = manualFirst ? [scanDraft("B")] : [scanDraft("A"), scanDraft("B"), held ? scanDraft("C") : book];
  await withReads(drafts, async ({h, open, card, panel, manual}) => {
    const {source, pair} = manual || comparisonBook(h, held);
    const first = manual?.form || await open("A");
    if (!manual) await selectBook(first, key);
    h.flush(); await settle();
    button(first, "差分・確認").click();
    const outlook = first.querySelector(".rx-outlook"), jump = manual?.jump || outlook.querySelector(".rx-compare-jump");
    if (manual) assert.equal(outlook.querySelector(".rx-compare-jump"), null);
    else assert.match(content(jump.parentNode), /手帳の調剤1行目/);
    if (held && !manual) assert.match(content(outlook), /資料ID 81 第4版/);
    if (!manual) first.querySelector(".rx-read-switch").onclick();
    const other = manual ? panel.querySelector(".rx-workspace") : await open("B");
    await selectBook(other, key);
    await registerBook(h, other, held);
    assert.deepEqual(h.created()[0][1].dispensing_link, held ?
      {read_source_id: 81, expected_version: 4, pairs: [pair]} : {read_id: book.read_id, pairs: [pair]});
    const before = [h.reads.length, h.posts.length];
    if (manual) {
      assert.equal(card.querySelector(".rx-scan"), null);
      card.querySelector(".rx-parked-resume").click();
      assert.equal(card.querySelector(".hc-adder").firstChild, first);
    } else assert.equal(await open("A"), first);
    assert.match(content(first), /選んだ手帳は登録済み/);
    assert.equal(outlook.querySelector(".rx-compare-jump"), null);
    assert.doesNotMatch(content(outlook), /手帳の調剤結果|計算し直しています/);
    // Returning to a parked manual form may first go back to the field being entered.
    const stage = first.dataset.stage;
    if (!manual) assert.equal(stage, "review");
    jump.click();
    assert.equal(first.dataset.stage, stage, "a retired comparison button does nothing");
    await submitRead(first);
    h.flush(); await settle();
    assert.deepEqual([h.reads.length, h.posts.length], before);
    assert.equal(h.reviews.length, 1);
    assert.equal(first.grid.rows()[0].inputs.drug_name.value, "合成A錠");
    const select = first.querySelector(".rx-dispensing-choice");
    assert.equal([...select.children].find(option => option.value === select.value).disabled, true);
    if (held) assert.ok(![...select.children].find(option => option.value === "held-82").disabled);
    select.value = "";
    delete h.writes["pharmacy/prescription.preview"];
    await select.onchange(); h.flush(); await settle();
    assert.equal(h.posts.length, before[1] + 1);
    assert.equal(h.posts.at(-1)[1].dispensing_link, undefined);
    assert.equal(h.created().length, 1);
    if (held && !manual) {
      // A later correction can return this source to pending, without reviving the old choice.
      first.querySelector(".rx-read-switch").onclick();
      h.answers["hc/pharmacy/dispensing-sources"] = {revision: "6", more: false,
        items: [{...source, patient_id: 1, version: 6}]};
      const fresh = (await open("C")).querySelector(".rx-dispensing-choice");
      fresh.value = "load";
      await fresh.onchange();
      assert.match(content(fresh), /資料ID 81・第6版/);
      assert.ok(![...fresh.children].find(option => option.value === "held-81").disabled);
    }
  }, true, manualFirst ? manualComparison : null);
}

async function checkBookUsedByManual() {
  await withReads([scanDraft("B")], async ({h, card, panel, manual}) => {
    const form = panel.querySelector(".rx-workspace");
    await selectBook(form);
    h.flush(); await settle();
    const comparison = form.querySelector(".rx-outlook");
    assert.ok(comparison.querySelector(".rx-compare-jump"));
    card.querySelector(".rx-parked-resume").click();
    assert.ok(panel.hidden);
    await registerBook(h, manual.form, true);
    assert.deepEqual(h.created()[0][1].dispensing_link, {read_source_id: 81, expected_version: 4, pairs: [manual.pair]});
    card.querySelector(".rx-parked-scan-resume").click();
    assert.ok(!panel.hidden);
    assert.match(content(comparison), /登録済み/);
    assert.equal(comparison.querySelector(".rx-compare-jump"), null);
    assert.equal(form.grid.rows()[0].inputs.drug_name.value, "合成B錠");
    const count = h.posts.length;
    await submitRead(form);
    assert.equal(h.posts.length, count);
  }, true, manualComparison);
}

function bookHistoryChanges(h, history, source) {
  h.writes["pharmacy/prescription.reconcile-preview"] = body =>
    ({ok: true, data: {action: body.action, digest: "e".repeat(64), reason: body.reason}});
  let complete;
  h.writes["pharmacy/prescription.reconcile"] = body => new Promise(resolve => {
    complete = failure => {
      if (failure) return resolve(failure);
      assert.equal(body.read_source_id, 81);
      assert.equal(body.expected_version, source.version);
      assert.equal(body.reason, body.action === "void" ? "wrong_patient" : "voided_in_error");
      source.state = body.action === "void" ? "voided" : "pending";
      source.version++;
      resolve({ok: true, data: {record: {...source, patient_id: 1}}});
    };
  });
  return async (operation, reason) => {
    complete = null;
    history.querySelector(".rx-dispensing-open").click(); await settle();
    history.querySelector(".rx-reconcile-" + operation).click();
    history.querySelector(`[name="reconcile-${operation}-reason"]`).value = reason;
    history.querySelector(".rx-reconcile-reason-submit").click();
    await settle();
    assert.ok(complete);
    return complete;
  };
}

async function checkBookHistory(inQueue) {
  await withReads([scanDraft("A"), scanDraft("B")], async ({h, card, panel, open, action}) => {
    const {source} = comparisonBook(h);
    const first = await open("A");
    await selectBook(first);
    h.flush(); await settle();
    button(first, "差分・確認").click();
    const outlook = first.querySelector(".rx-outlook"), jump = outlook.querySelector(".rx-compare-jump");
    assert.ok(jump);
    if (inQueue) first.querySelector(".rx-read-switch").click();
    const toggle = inQueue ? panel.querySelector(".rx-dispensing-history-toggle") : card.querySelector(".rx-open-dispensing-sources");
    const history = inQueue ? panel : card.querySelector(".rx-dispensing-entry");
    toggle.click(); await settle();
    const change = bookHistoryChanges(h, history, source);
    let complete = await change("void", "wrong_patient");
    // A parked draft drops its comparison until it returns; the pending write itself retires nothing.
    if (inQueue) {
      assert.ok(!outlook.querySelector(".rx-compare-jump"));
      assert.doesNotMatch(content(outlook), /取り消されました/);
      const choice = first.querySelector(".rx-dispensing-choice");
      assert.equal(choice.value, "held-81");
      assert.ok(!choice.options.find(option => option.value === "held-81").disabled);
    } else assert.ok(outlook.querySelector(".rx-compare-jump") === jump, "a pending write cannot retire the source");
    let rejectOld, checking;
    if (!inQueue) {
      // A confirmed write may finish after closing history, during a check of the old choice.
      toggle.click();
      h.writes["pharmacy/prescription.preview"] = () => new Promise(resolve => {rejectOld = resolve;});
      checking = submitRead(first);
      await settle();
    }
    complete(); await settle();
    assert.equal(source.version, 5);
    assert.equal(outlook.querySelector(".rx-compare-jump"), null);
    if (inQueue) assert.equal(await open("A"), first);
    else {
      rejectOld({ok: false, status: 409, data: {error: "version_conflict"}});
      await checking;
    }
    assert.match(content(outlook), /取り消されました/);
    assert.doesNotMatch(content(outlook), /手帳の調剤結果|登録済み/);
    jump.click();
    assert.equal(first.dataset.stage, "review");
    const count = h.posts.length;
    await submitRead(first);
    h.flush(); await settle();
    assert.equal(h.posts.length, count, "an expired choice must not make a request");
    assert.equal(h.created().length, 0);
    first.querySelector(".rx-read-switch").click();
    assert.ok(action("B"), "a book cancellation does not expire the other prescription");
    const second = await open("B");
    assert.equal(second.grid.rows()[0].inputs.drug_name.value, "合成B錠");
    if (!inQueue) return;
    await selectBook(second, "held-82");
    h.flush(); await settle();
    const other = second.querySelector(".rx-outlook").querySelector(".rx-compare-jump");
    assert.ok(other);
    second.querySelector(".rx-read-switch").click();
    complete = await change("restore", "voided_in_error");
    complete(); await settle();
    assert.equal(source.version, 6);
    assert.ok(!second.querySelector(".rx-outlook").querySelector(".rx-compare-jump"), "the parked draft compares again on return");
    assert.doesNotMatch(content(second.querySelector(".rx-outlook")), /取り消されました/);
    const choice = second.querySelector(".rx-dispensing-choice");
    assert.equal(choice.value, "held-82", "restoring another book keeps this selection");
    assert.ok(!choice.options.find(option => option.value === "held-82").disabled);
    assert.ok(!choice.options.find(option => option.value === "load").disabled);
    assert.equal(await open("B"), second);
    h.flush(); await settle();
    assert.equal(choice.value, "held-82");
    assert.ok(second.querySelector(".rx-outlook").querySelector(".rx-compare-jump"), "the returned draft compares again");
    assert.match(content(second.querySelector(".rx-outlook")), /資料ID 82/);
    assert.doesNotMatch(content(second.querySelector(".rx-outlook")), /取り消されました/);
    second.querySelector(".rx-read-switch").click();
    assert.equal(await open("A"), first);
    assert.equal(outlook.querySelector(".rx-compare-jump"), null, "restoring must not relink the old selection");
    await selectBook(first);
    h.flush(); await settle();
    assert.deepEqual(h.posts.at(-1)[1].dispensing_link, {read_source_id: 81, expected_version: 6});
    assert.match(content(outlook), /資料ID 81 第6版/);
    const fresh = outlook.querySelector(".rx-compare-jump");
    assert.ok(fresh);
    // A delayed reply, or another patient's edition, must not displace the restored book.
    card.rxStart.dispensingVersions.observe([{...source, patient_id: 1, version: 5, state: "voided"},
      {...source, patient_id: 2, version: 7, state: "voided"}]);
    assert.equal(outlook.querySelector(".rx-compare-jump"), fresh);
    // A newer edition seen by the other history is sufficient even without a local write.
    Object.assign(source, {version: 7, state: "voided"});
    card.querySelector(".rx-open-dispensing-sources").click(); await settle();
    assert.equal(outlook.querySelector(".rx-compare-jump"), null);
    assert.match(content(outlook), /取り消されました/);
  }, true);
}

// The history can close, or the QR queue can be parked, while a confirmed cancellation is pending.
async function withBookCancellation(manualFirst, check, creates = 0) {
  await withReads([scanDraft("A"), scanDraft("B")], async ({h, card, panel, open, action, manual}) => {
    const {source} = manual || comparisonBook(h);
    const first = manual?.form || await open("A");
    if (!manual) {
      await selectBook(first);
      h.flush(); await settle();
    }
    const toggle = manual ? panel.querySelector(".rx-dispensing-history-toggle") : card.querySelector(".rx-open-dispensing-sources");
    const history = manual ? panel : card.querySelector(".rx-dispensing-entry");
    toggle.click(); await settle();
    const complete = await bookHistoryChanges(h, history, source)("void", "wrong_patient");
    toggle.click();
    if (manual) card.querySelector(".rx-parked-resume").click();
    await settle();
    await check(h, first, complete);
    assert.equal(h.created().length, creates);
    assert.equal(first.grid.rows()[0].inputs.drug_name.value, "合成A錠");
    if (manual) card.querySelector(".rx-parked-scan-resume").click();
    else first.querySelector(".rx-read-switch").click();
    assert.equal(Boolean(action("B")), !button(first, "登録前に確認").disabled);
    if (action("B")) assert.equal((await open("B")).grid.rows()[0].inputs.drug_name.value, "合成B錠");
  }, true, manualFirst ? manualComparison : null);
}

async function checkBookCreateConflict() {
  const conflict = {ok: false, status: 409, data: {error: "version_conflict", request_key_unused: true}};
  for (const mode of ["conflict-first", "receipt-first", "patient", "patient-receipt", "other", "refused", "unknown",
    "wrong-patient", "old-version", "different-version"]) {
    await withBookCancellation(false, async (h, form, complete) => {
      if (mode === "patient" || mode === "patient-receipt") {
        const review = form.reviewPatient();
        form.reviewPatient = () => ({...review, expected_patient_version: review.expected_patient_version + 1});
      } else if (mode === "other") {
        const select = form.querySelector(".rx-dispensing-choice");
        select.value = "held-82";
        await select.onchange();
      }
      approveBook(h);
      let refuse;
      h.writes["pharmacy/prescription.create"] = () => new Promise(resolve => {refuse = () => resolve(conflict);});
      const saving = submitRead(form);
      await settle(); await settle(); // The joined approval waits for its own comparison.
      assert.equal(h.created().length, 1);
      assert.equal(h.created()[0][1].dispensing_link.expected_version, 4);
      assert.ok(h.created()[0][1].request_key);
      const receiptFirst = mode === "receipt-first" || mode === "patient-receipt";
      if (receiptFirst) {complete(); await settle();}
      refuse(); await settle();
      assert.equal(content(form).includes("患者情報か設定が変わり"), ["other", "patient", "patient-receipt"].includes(mode), mode);
      if (!receiptFirst) {
        await submitRead(form);
        const receipt = (patient_id, version) => ({ok: true, data: {record: {read_source_id: 81, patient_id, version, state: "voided"}}});
        complete({refused: conflict, unknown: {ok: false, unknown: true},
          "wrong-patient": receipt(2, 5), "old-version": receipt(1, 4), "different-version": receipt(1, 6)}[mode]);
      }
      await saving; await settle();
      const changed = mode.endsWith("-first");
      assert.equal(button(form, "登録前に確認").disabled, !changed);
      if (changed) {
        assert.match(content(form.querySelector(".rx-outlook")), /取り消されました/);
        assert.equal(form.querySelector(".rx-compare-jump"), null);
      } else assert.match(content(form), /患者情報か設定が変わり/);
      await submitRead(form);
    }, 1);
  }
}

// The old request can outlive both a confirmed cancellation and a restoration of the same book.
async function checkBookRestoredBeforeRefusal(saving) {
  await withReads([scanDraft("A"), scanDraft("B")], async ({h, card, open, action}) => {
    const {source} = comparisonBook(h), form = await open("A");
    await selectBook(form);
    h.flush(); await settle();
    card.querySelector(".rx-open-dispensing-sources").click(); await settle();
    const change = bookHistoryChanges(h, card.querySelector(".rx-dispensing-entry"), source);
    const cancel = await change("void", "wrong_patient");
    let refuse;
    if (saving) approveBook(h);
    h.writes[saving ? "pharmacy/prescription.create" : "pharmacy/prescription.preview"] = body =>
      new Promise(resolve => {
        assert.equal(body.dispensing_link.expected_version, 4);
        assert.equal(body.expected_patient_version, 2);
        refuse = () => resolve({ok: false, status: 409, data: {error: "version_conflict", request_key_unused: true}});
      });
    const checking = submitRead(form);
    await settle(); await settle();
    assert.ok(refuse);
    h.review(() => true);
    cancel(); await settle();
    const restore = await change("restore", "voided_in_error");
    restore(); await settle();
    assert.equal(source.version, 6);
    refuse(); await checking;
    assert.equal(h.created().length, Number(saving));
    assert.equal(form.querySelector(".rx-compare-jump"), null);
    assert.equal(form.grid.rows()[0].inputs.drug_name.value, "合成A錠");
    form.querySelector(".rx-read-switch").click();
    assert.ok(action("B"), "a refusal of edition 4 after restoring edition 6 must not lock B");
    assert.equal((await open("B")).grid.rows()[0].inputs.drug_name.value, "合成B錠");
  }, true);
}

function bookComparison(source, pair, prescription, pairs) {
  return {action: "link", digest: pairs ? "d".repeat(64) : null, patient_id: 1, patient_version: 2, source,
    prescription, proposals: [pair], pairs: pairs || [], unmatched: [], more_comparisons: false, comparison_count: 1,
    comparisons: [{...pair, fields: {daily: {status: "different", prescription: "1", source: "2"},
      unit: {status: "same", prescription: "錠", source: "錠"}}}]};
}

function prescriptionWithBook(rx, source, pair, version) {
  const header = {read_source_id: source.read_source_id, version, dispensed_on: source.dispensed_on};
  const link = {...header, prescription_id: rx.prescription_id, prescription_version: rx.version,
    layer: {present: true, header, lines: source.lines}, pairs: [pair],
    comparisons: bookComparison(source, pair, rx).comparisons};
  return {...rx, three_layer: {layers: {registered: {present: true, header: rx, lines: rx.lines}}, dispensing_sources: [link]}};
}

async function checkPrescriptionHistoryBook(phase) {
  await withRegistration(true, async h => {
    const {source, pair} = comparisonBook(h);
    source.state = "linked";
    const rx = rxPreviousRecord({has_linked_dispensing: true, lines: [rxElectronicLine("合成A錠", {position: 1})],
      rp_numbers: [1], prep_groups: [], mixes: []});
    const old = prescriptionWithBook(rx, source, pair, 4);
    let finish, latest = old;
    h.answers["hc/pharmacy/prescriptions"] = ({id}) => {
      if (!id) return {items: [phase === "inline" || phase === "folded" ? old : rx], more: false};
      if (phase === "late" && !finish) return new Promise(resolve => {finish = () => resolve({items: [old]});});
      return {items: [latest]};
    };
    const card = h.run("rxHistory")(1, () => true);
    document.body.append(card);
    try {
      await card.registerReady;
      const row = card.querySelector(".rx-record");
      const open = () => {row.open = true; row.ontoggle();};
      const shown = () => content(row.querySelector(".rx-three-layer") || row);
      if (phase !== "folded") {
        open(); await settle();
        if (phase !== "late") {
          assert.match(shown(), /資料ID 81・第4版.*1錠.*2錠/s);
          const layers = row.querySelector(".rx-three-layer");
          card.rxStart.dispensingVersions.observe([{...source, patient_id: 2, version: 6}, {...source, patient_id: 1, version: 4},
            {...source, patient_id: 1, read_source_id: 82, version: 7}]);
          assert.equal(row.querySelector(".rx-three-layer"), layers);
        }
      }
      card.querySelector(".rx-open-dispensing-sources").click(); await settle();
      const history = card.querySelector(".rx-dispensing-entry");
      const done = await bookHistoryChanges(h, history, source)("void", "wrong_patient");
      done(); await settle();
      if (phase === "late") finish();
      if (phase === "folded") open();
      await settle();
      const table = row.querySelector(".rx-table");
      assert.ok(table);
      assert.doesNotMatch(shown(), /資料ID 81・第4版|1錠.*2錠/s);
      assert.match(content(row), /調剤資料が更新/);
      row.open = false; row.ontoggle(); open();
      await button(row, "もう一度読み込む").onclick();
      assert.doesNotMatch(shown(), /資料ID 81・第4版/);
      latest = prescriptionWithBook(rx, source, pair, 7);
      await button(row, "もう一度読み込む").onclick();
      assert.match(shown(), /資料ID 81・第7版/);
      assert.equal(row.querySelector(".rx-table"), table);
      assert.match(content(history), /照合済み.*第7版/s);
      if (phase === "shown") {
        card.rxStart.dispensingVersions.observe([{...source, patient_id: 1, version: 8, state: "voided"}]);
        latest = {...rx};
        delete latest.has_linked_dispensing;
        await button(row, "もう一度読み込む").onclick();
        assert.match(content(row), /比較できる調剤資料は見つかりませんでした/);
        assert.doesNotMatch(content(row), /第7版|照合できません/);
        assert.equal(row.querySelector(".rx-table"), table);
      }
      assert.equal(h.created().length + h.updated().length, 0);
    } finally {card.remove();}
  });
}

async function checkQueueReviewOwner(phase) {
  await withReads([scanDraft("A"), scanDraft("B")], async ({h, card, panel, open}) => {
    const {source, pair} = comparisonBook(h);
    const rx = rxPreviousRecord({has_linked_dispensing: true, lines: [rxElectronicLine("合成A錠", {position: 1})],
      rp_numbers: [1], prep_groups: [], mixes: []});
    const next = prescriptionWithBook(rx, source, pair, phase === "same" ? 4 : 5);
    h.answers["hc/pharmacy/prescriptions"] = ({id}) => ({items: [id ? next : rx], more: false});
    await card.rxStart.refreshHistory();
    panel.querySelector(".rx-dispensing-history-toggle").click(); await settle();
    const doc = panel.querySelector(".rx-dispensing-item");
    if (phase === "candidates") h.answers["hc/pharmacy/prescriptions"] = {items: [next], more: false};
    doc.querySelector(".rx-dispensing-open").click(); await settle();
    if (phase === "candidates") {
      assert.match(content(doc), /照合済み.*第5版/s);
      assert.equal(doc.querySelector(".rx-reconcile-link"), null);
      assert.equal(h.posts.filter(([op]) => op.endsWith("prescription.reconcile")).length, 0);
      return;
    }
    const finishes = [];
    h.writes["pharmacy/prescription.reconcile-preview"] = body => {
      const result = {ok: true, data: bookComparison({...source}, pair, rx, body.pairs)};
      return body.pairs ? new Promise(resolve => finishes.push(() => resolve(result))) : result;
    };
    h.review(() => false);
    await doc.querySelector(".rx-reconcile-link").onclick();
    const confirm = doc.querySelector(".rx-reconcile-link-confirm");
    confirm.click(); await settle();
    assert.equal(finishes.length, 1);
    if (["switch", "return", "again"].includes(phase)) {
      const other = await open("B");
      assert.equal(other.grid.rows()[0].inputs.drug_name.value, "合成B錠");
      if (phase !== "switch") other.querySelector(".rx-read-switch").click();
      if (phase === "again") {
        assert.equal(confirm.disabled, false);
        confirm.click(); await settle();
        assert.equal(finishes.length, 2);
      }
    } else if (phase === "park") {
      assert.ok(panel.park());
      panel.resume();
    } else if (phase === "reopen") {
      doc.querySelector(".rx-dispensing-open").click();
      doc.querySelector(".rx-dispensing-open").click(); await settle();
      assert.ok(doc.querySelector(".rx-reconcile-link"));
    } else if (phase === "away") {
      h.model.patient = 2;
    } else if (phase === "list") {
      h.answers["hc/pharmacy/prescriptions"] = {items: [next], more: false};
      await card.rxStart.refreshHistory();
    } else {
      if (phase === "patient") next.patient_id = 2;
      const row = card.querySelector(".rx-record");
      row.open = true; row.ontoggle();
      await settle();
      if (phase === "patient") assert.doesNotMatch(content(row), /資料ID 81/);
      else assert.match(content(row), /資料ID 81/);
    }
    finishes[0](); await settle();
    if (phase === "away") h.model.patient = 1;
    assert.equal(h.reviews.length, ["same", "patient"].includes(phase) ? 1 : 0);
    if (phase === "again") {
      assert.ok(confirm.disabled, "a late answer must not unlock the new check");
      finishes[1](); await settle();
      assert.equal(h.reviews.length, 1);
      assert.equal(confirm.disabled, false);
    }
    if (phase === "list" || phase === "detail") {
      assert.match(content(doc), /照合済み.*第5版/s);
      assert.equal(doc.querySelector(".rx-reconcile-compare"), null);
      assert.doesNotMatch(content(doc), /1錠.*2錠/);
    }
    assert.equal(h.created().length + h.updated().length, 0);
    assert.equal(h.posts.filter(([op]) => op.endsWith("prescription.reconcile")).length, 0);
  }, true);
}

async function checkBookHistoryRace(phase) {
  await withReads([scanDraft("A"), scanDraft("B")], async ({h, card, panel}) => {
    const {source, pair} = comparisonBook(h);
    const stale = {...source, patient_id: 1};
    const prescription = {patient_id: 1, prescription_id: 7, version: 3, issued_on: "2026-12-16",
      voided_at: null, lines: [{position: 1, drug_name: "合成A錠"}]};
    h.answers["hc/pharmacy/prescriptions"] = {items: [prescription], more: false};
    card.querySelector(".rx-open-dispensing-sources").click();
    panel.querySelector(".rx-dispensing-history-toggle").click(); await settle();
    const cancel = await bookHistoryChanges(h, card.querySelector(".rx-dispensing-entry"), source)("void", "wrong_patient");
    let finish;
    const delay = data => new Promise(resolve => {finish = () => resolve(data);});
    const path = "hc/pharmacy/dispensing-sources", read = h.answers[path];
    if (phase === "detail") h.answers[path] = params => params.id ? delay(read(params)) : read(params);
    if (phase === "candidates") h.answers["hc/pharmacy/prescriptions"] = () => delay({items: [prescription]});
    const doc = panel.querySelector(".rx-dispensing-item");
    doc.querySelector(".rx-dispensing-open").click(); await settle();
    h.writes["pharmacy/prescription.reconcile-preview"] = body => {
      const result = {ok: true, data: bookComparison(stale, pair, prescription, body.pairs)};
      return (body.pairs ? "comparison" : "opening") === phase ? delay(result) : result;
    };
    h.review(() => delay(true));
    if (!finish) {doc.querySelector(".rx-reconcile-link").click(); await settle();}
    const confirm = doc.querySelector(".rx-reconcile-link-confirm");
    if (!finish) {
      assert.match(content(doc), /1錠.*2錠/);
      confirm.click(); await settle();
    }
    assert.ok(finish);
    cancel(); await settle();
    finish(); await settle();
    assert.equal(h.reviews.length, phase === "approval" ? 2 : 1, "only a current edition can open final review");
    assert.equal(doc.querySelector(".rx-reconcile-compare"), null);
    assert.doesNotMatch(content(doc), /1錠.*2錠/);
    assert.match(content(doc), /取消済み.*第5版/s);
    const count = h.posts.length;
    confirm?.click(); await settle();
    assert.equal(h.posts.length, count);
    assert.deepEqual(h.posts.filter(([op]) => op.endsWith("prescription.reconcile")).map(([, b]) => b.action), ["void"]);
    h.answers[path] = read;
    await button(doc, "もう一度読み込む").onclick();
    assert.ok(doc.querySelector(".rx-reconcile-restore"));
  }, true);
}

async function checkBookPendingHistory(mode = "register") {
  await withReads([scanDraft("A"), scanDraft("B")], async ({h, card, panel, open}) => {
    const {source} = comparisonBook(h);
    const inQueue = mode !== "register";
    const toggle = inQueue ? panel.querySelector(".rx-dispensing-history-toggle") : card.querySelector(".rx-open-dispensing-sources");
    toggle.click(); await settle();
    const history = inQueue ? panel : card.querySelector(".rx-dispensing-entry");
    const finish = await bookHistoryChanges(h, history, source)("void", "wrong_patient");
    const other = inQueue && await open("B");
    const writes = () => h.posts.filter(([op]) => op.endsWith("prescription.reconcile")).map(([, body]) => body);
    const observe = (state, version) => card.rxStart.dispensingVersions.observe([{...source, patient_id: 1, state, version}]);
    observe("voided", 5);
    finish({unknown: true}); await settle();
    observe("pending", 6);
    if (other) other.querySelector(".rx-read-switch").click();
    const retry = history.querySelector(".rx-reconcile-resend");
    assert.ok(retry && !retry.hidden && !retry.disabled);
    assert.equal(history.querySelector(".rx-reconcile-void"), null);
    if (mode !== "return") {
      h.model.patient = 2;
      await retry.onclick();
      assert.equal(writes().length, 1);
      h.model.patient = 1;
      if (inQueue) {
        // Changing patient ends this scan, even if the first chart becomes active again.
        await retry.onclick();
        assert.equal(writes().length, 1);
        return;
      }
    }
    h.writes["pharmacy/prescription.reconcile"] = () =>
      ({ok: false, status: 409, data: {error: "version_conflict", request_key_unused: true}});
    await retry.onclick();
    assert.equal(writes().length, 2);
    assert.ok(writes()[0].request_key);
    assert.deepEqual(writes()[1], writes()[0]);
    assert.ok(retry.hidden);
  }, true);
}

async function checkBookSearchConflict() {
  await withReads([scanDraft("A"), scanDraft("B")], async ({h, open}) => {
    const {source} = comparisonBook(h);
    const first = Array.from({length: 20}, (_, i) => ({...source, patient_id: 1, read_source_id: 101 - i}));
    const pages = [];
    let revision = "85";
    h.answers["hc/pharmacy/dispensing-sources"] = params => {
      pages.push([params.offset, params.revision]);
      if (params.offset && params.revision !== revision) {
        throw Object.assign(new Error(), {status: 409, code: "version_conflict"});
      }
      return {revision, more: !params.offset, items: params.offset ? [{...source, patient_id: 1, version: 6}] : first};
    };
    const form = await open("A"), select = form.querySelector(".rx-dispensing-choice");
    const load = () => {select.value = "load"; return select.onchange();};
    await load();
    revision = "86"; // Another device restores the unseen 21st document.
    await load();
    assert.equal(select.options.some(o => o.value.startsWith("held-")), false);
    assert.equal(content(select.options.find(o => o.value === "load")), "保留中の調剤資料を探す");
    assert.equal(select.value, "choose");
    assert.equal(select.disabled, false);
    form.querySelector(".rx-read-switch").click();
    (await open("B")).querySelector(".rx-read-switch").click();
    assert.equal(await open("A"), form);
    await load(); await load();
    assert.deepEqual(pages, [[undefined, undefined], [20, "85"], [undefined, undefined], [20, "86"]]);
    assert.equal(select.options.filter(o => o.value.startsWith("held-")).length, 21);
    assert.match(content(select.options.find(o => o.value === "held-81")), /第6版/);
    assert.equal(select.value, "choose");
    await submitRead(form);
    assert.equal(h.created().length, 0);
  }, true);
}

async function checkBookRestoredDuringSearch() {
  for (const more of [false, true]) await withReads([scanDraft("A"), scanDraft("B")], async ({h, card, open}) => {
    const {source} = comparisonBook(h), path = "hc/pharmacy/dispensing-sources", list = h.answers[path];
    Object.assign(source, {state: "voided", version: 5});
    const form = await open("A"), select = form.querySelector(".rx-dispensing-choice");
    const toggle = card.querySelector(".rx-open-dispensing-sources");
    toggle.click(); await settle();
    const complete = await bookHistoryChanges(h, card.querySelector(".rx-dispensing-entry"), source)("restore", "voided_in_error");
    toggle.click();
    if (more) {
      h.answers[path] = {...list({}), items: list({}).items.slice(0, 1), more: true};
      select.value = "load"; await select.onchange();
    }
    let finish;
    const old = list({});
    h.answers[path] = params => new Promise(resolve => {
      assert.equal(params.offset, more ? 1 : undefined);
      finish = () => resolve({...old, items: old.items.slice(params.offset || 0)});
    });
    select.value = "load";
    const loading = select.onchange();
    assert.ok(select.disabled);
    form.querySelector(".rx-read-switch").click();
    const other = await open("B");
    complete(); await settle();
    h.answers[path] = list;
    other.querySelector(".rx-read-switch").click();
    assert.equal(await open("A"), form);
    if (!more) {finish(); await loading;}
    assert.ok(!select.disabled && !select.options.find(option => option.value === "load").disabled);
    assert.notEqual(select.value, "load", "the same search must fire a native change again");
    await submitRead(form);
    assert.equal(h.created().length, 0, "restoring cannot choose a book or prescription-only registration");
    await selectBook(form);
    assert.equal(h.reads.filter(([key]) => key === path).at(-1)[1].offset, undefined);
    if (more) {finish(); await loading;}
    assert.equal(select.value, "held-81");
    assert.equal(select.options.filter(option => option.value === "held-81").length, 1);
    h.flush(); await settle();
    assert.match(content(form.querySelector(".rx-outlook")), /資料ID 81 第6版/);
    assert.equal(h.created().length, 0);
  }, true);
}

function changeBookScope(h, change) {
  if (change === "qualification") h.model.staff[0].qualifications = [];
  if (change === "inactive") h.model.staff[0].active = false;
  if (change === "missing") h.model.staff = [];
  if (change === "permission") h.model.meta.write_level = "nonclinical_write";
  if (change === "read_only") h.model.meta.write_level = "read_only";
  if (change === "session") h.model.readOnly = true;
  if (change === "patient") h.model.patientIdentity.version = 3;
  if (change === "allergy") h.model.patientIdentity.allergies_digest = "f".repeat(64);
}

async function checkQueueLinkScope(phase, change) {
  await withReads([scanDraft("A"), scanDraft("B")], async ({h, panel}) => {
    h.model.patientIdentity = {...h.patient};
    const {source, pair} = comparisonBook(h);
    const rx = rxPreviousRecord({lines: [rxElectronicLine("合成A錠", {position: 1})]});
    h.answers["hc/pharmacy/prescriptions"] = {items: [rx], more: false};
    let finish;
    const delay = data => new Promise(resolve => {finish = () => resolve(data);});
    h.writes["pharmacy/prescription.reconcile-preview"] = body => {
      const result = {ok: true, data: bookComparison(source, pair, rx, body.pairs)};
      return phase === (body.pairs ? "comparison" : "opening") ? delay(result) : result;
    };
    h.review(() => phase === "approval" ? delay(true) : true);
    panel.querySelector(".rx-dispensing-history-toggle").click(); await settle();
    const item = panel.querySelector(".rx-dispensing-item");
    item.querySelector(".rx-dispensing-open").click(); await settle();
    const open = item.querySelector(".rx-reconcile-link");
    open.click(); await settle();
    const confirm = item.querySelector(".rx-reconcile-link-confirm");
    if (phase !== "opening") {
      assert.ok(item.querySelector(".rx-reconcile-diffs"));
      confirm.click(); await settle();
    }
    assert.ok(finish);
    changeBookScope(h, change);
    finish(); await settle();
    assert.equal(h.reviews.length, Number(phase === "approval"));
    assert.equal(h.posts.filter(([op]) => op.endsWith("prescription.reconcile")).length, 0);
    assert.equal(item.querySelector(".rx-reconcile-diffs"), null);
    assert.match(content(item.querySelector(".rx-reconcile-status")), /もう一度照合/);
    assert.equal(open.disabled, false);
    if (phase === "opening") assert.equal(item.querySelector(".rx-reconcile-compare"), null);
    else {
      assert.equal(item.querySelector('[name="pair-1-1"]').checked, true);
      assert.equal(confirm.disabled, false);
    }
  }, true);
}

async function openBookCorrection(h, card) {
  const {source, pair} = comparisonBook(h);
  source.state = "linked";
  const rx = rxPreviousRecord({has_linked_dispensing: true, lines: [rxElectronicLine("合成A錠", {position: 1, days: 21})],
    rp_numbers: [1], prep_groups: [], mixes: []});
  const projection = (version, days) => {
    const {three_layer: view} = prescriptionWithBook(rx, source, pair, version);
    const [book] = view.dispensing_sources;
    Object.assign(book.comparisons[0].fields, {brand: {status: "same"}, days: {status: "different", prescription: 21, source: days}});
    book.layer.lines = [{...rx.lines[0], days}];
    view.layers.dispensed = book.layer;
    view.comparisons = {registered_vs_dispensed: {rows: [{...pair, status: "different", changed_fields: ["days"]}]}};
    return view;
  };
  h.answers["hc/pharmacy/prescriptions"] = ({id}) => ({items: [id ?
    {...rx, three_layer: projection(4, 14)} : rx], more: false, previous: []});
  await card.rxStart.refreshHistory();
  const row = card.querySelector(".rx-record");
  row.open = true; row.ontoggle(); await settle();
  await button(row, "直す").onclick(); await settle();
  const form = row.querySelector(".rx-workspace");
  const head = () => content(form.grid.rps()[0].head);
  assert.match(head(), /処方21日分／今回交付14日分/);
  const reply = (body, version) => {
    const view = projection(version, 12);
    // An unsaved correction has no version of its own. The link refers to the saved prescription.
    view.layers.registered.header = {prescription_id: rx.prescription_id, version: null};
    return rxChecked(body, {three_layer: view});
  };
  return {form, head, source, reply};
}

async function checkInitialCorrectionDays(phase) {
  await withRegistration(true, async h => {
    h.answers["hc/settings"] = {settings: {"pharmacy.read.enabled": {value: true}}};
    const card = h.run("rxHistory")(1, () => true);
    document.body.append(card);
    try {
      await card.registerReady;
      const {form, source, head, reply} = await openBookCorrection(h, card);
      if (phase === "parked") button(card, "別の処方をQRで撮る").click();
      if (phase === "editing") h.type(form, "合成メモ訂正", form.querySelector('[name="note"]'));
      const versions = card.rxStart.dispensingVersions;
      versions.observe([{...source, patient_id: 2, version: 6}, {...source, patient_id: 1, read_source_id: 90, version: 6}]);
      assert.match(head(), /今回交付14日分/);
      if (phase === "updated") {
        h.writes["pharmacy/prescription.preview"] = body => reply(body, 5);
        h.review(() => false);
        await submitRead(form);
        assert.match(head(), /処方21日分／今回交付12日分/);
        assert.ok(versions.newer(source));
        versions.observe([{...source, patient_id: 1, version: 6, state: "voided"}]);
      } else {
        const toggle = card.querySelector(".rx-open-dispensing-sources");
        toggle.click(); await settle();
        const cancel = await bookHistoryChanges(h, card.querySelector(".rx-dispensing-entry"), source)("void", "wrong_patient");
        cancel(); await settle();
        toggle.click();
        if (phase === "parked") {
          h.writes["pharmacy/prescription.preview"] = body => reply(body, 4);
          card.querySelector(".rx-parked-resume").click();
          await settle();
        }
      }
      assert.equal(card.querySelector(".rx-workspace"), form);
      assert.ok(!form.hidden);
      assert.doesNotMatch(head(), /今回交付|交付差/);
      assert.equal(form.grid.rps()[0].inputs.days.value, "21");
      assert.match(content(form.querySelector(".rx-outlook")), /調剤資料が更新/);
      if (phase === "editing") assert.equal(form.querySelector('[name="note"]').value, "合成メモ訂正");
      const checks = Number(phase === "parked" || phase === "updated");
      assert.equal(h.posts.filter(([path]) => path.endsWith("prescription.preview")).length, checks);
      h.writes["pharmacy/prescription.preview"] = body => rxChecked(body);
      await button(form, "もう一度計算する").onclick();
      assert.equal(h.posts.filter(([path]) => path.endsWith("prescription.preview")).length, checks + 1);
      assert.doesNotMatch(head(), /今回交付|交付差/);
      assert.equal(h.created().length + h.updated().length, 0);
    } finally {card.querySelector(".rx-scan")?.leave(); card.remove();}
  });
}

async function checkCancelledCorrectionBook() {
  for (const mode of ["returned", "preview", "submit", "review"]) await withRegistration(true, async h => {
    const {source, pair} = comparisonBook(h);
    Object.assign(source, {state: "linked", prescription_id: 7, prescription_version: 3});
    const trace = {row_ids: [1, 2, 3, 4], excluded: []};
    const record = rxPreviousRecord({has_linked_dispensing: true, paper_origin: {version: 1, basis: "rx_original", trace}});
    const linked = {...source, layer: {header: {...source}}, pairs: [pair, ...[2, 3, 4].map(prescription_position =>
      ({prescription_position, unmatched_reason: "missing"}))], comparisons: [{...pair, fields: {
      daily: {status: "different", prescription: "1", source: "2"}, unit: {status: "same", prescription: "錠", source: "錠"}}}]};
    // Opening a linked correction rereads that edition, which comes back with its comparison.
    h.answers["hc/pharmacy/prescriptions"] = params => ({items: [params.id ? {...record,
      three_layer: {layers: {registered: {header: record, trace}}, dispensing_sources: [linked]}} : record],
      previous: [], more: false});
    const card = h.run("rxHistory")(1, () => true);
    document.body.append(card);
    try {
      await settle();
      const row = card.querySelector(".rx-record");
      row.open = true; row.ontoggle();
      await button(row, "直す").onclick(); await settle();
      const form = row.querySelector(".rx-workspace"), outlook = form.querySelector(".rx-outlook");
      button(form, "差分・確認").click();
      const toggle = card.querySelector(".rx-open-dispensing-sources");
      const cancel = async () => {
        toggle.click(); await settle();
        const done = await bookHistoryChanges(h, card.querySelector(".rx-dispensing-entry"), source)("void", "wrong_patient");
        toggle.click();
        return done;
      };
      let complete = mode !== "returned" && await cancel(), finish;
      h.writes["pharmacy/prescription.preview"] = body => {
        const reply = rxChecked(body, {paper_origin: body.values.paper_origin,
          three_layer: {layers: {registered: {header: record, trace}}, dispensing_sources: [linked]}});
        return ["preview", "submit"].includes(mode) ? new Promise(resolve => {finish = () => resolve(reply);}) : reply;
      };
      h.review(options => {
        if (options.title !== "処方の変更を確認") return true;
        if (mode === "review") return new Promise(resolve => {finish = () => resolve(options.collect());});
        return false;
      });
      const note = form.querySelector('[name="note"]');
      h.type(form, "メモだけ訂正", note);
      if (mode === "preview") h.type(form, record.issued_on, form.querySelector('[name="issued_on"]'));
      const submitting = mode === "preview" ? h.flush() : submitRead(form);
      await settle();
      if (mode === "returned") complete = await cancel();
      const jump = outlook.querySelector(".rx-compare-jump");
      if (mode === "returned" || mode === "review") {
        assert.ok(jump);
        assert.match(content(outlook), /1錠.*2錠/);
        card.rxStart.dispensingVersions.observe([{...source, patient_id: 2, version: 6, state: "voided"},
          {...source, patient_id: 1, read_source_id: 82, version: 5}, {...source, patient_id: 1, version: 3}]);
        assert.equal(outlook.querySelector(".rx-compare-jump"), jump);
      }
      complete(); await settle();
      if (mode !== "returned") finish();
      await submitting; await settle();
      assert.doesNotMatch(content(outlook), /資料ID 81|1錠.*2錠/);
      assert.equal(outlook.querySelector(".rx-compare-jump"), null);
      jump?.click();
      assert.equal(form.dataset.stage, "review");
      assert.equal(note.value, "メモだけ訂正");
      assert.equal(h.reviews.filter(review => review.title === "処方の変更を確認").length,
        ["returned", "review"].includes(mode) ? 1 : 0);
      assert.equal(h.updated().length + h.created().length, 0);
      assert.ok(!button(form, "保存前に確認").disabled);
      h.writes["pharmacy/prescription.preview"] = body => rxChecked(body, {paper_origin: body.values.paper_origin});
      h.review(() => false);
      await submitRead(form);
      assert.equal(h.reviews.at(-1).title, "処方の変更を確認");
      assert.doesNotMatch(content(outlook), /資料ID 81|1錠.*2錠/);
    } finally {card.remove();}
  });
}

async function checkBookConflictFirst() {
  for (const manual of [false, true]) for (const auto of [false, true]) {
    await withBookCancellation(manual, async (h, form, complete) => {
      const preview = "pharmacy/prescription.preview", inspect = h.writes[preview];
      h.writes[preview] = () => ({ok: false, status: 409, data: {error: "version_conflict"}});
      const before = h.posts.length;
      let checking;
      if (auto) {await form.querySelector(".rx-dispensing-choice").onchange(); h.flush();}
      else checking = submitRead(form);
      await settle();
      assert.equal(h.posts.length, before + 1);
      assert.equal(h.posts.at(-1)[1].dispensing_link.read_source_id, 81);
      assert.equal(h.created().length, 0);
      complete();
      await checking; await settle();
      assert.match(content(form.querySelector(".rx-outlook")), /取り消されました/);
      assert.doesNotMatch(content(form), /患者情報か設定が変わり|患者情報が変わった/);
      assert.ok(!button(form, "登録前に確認").disabled);
      await submitRead(form);
      assert.equal(h.posts.length, before + 1);
      h.writes[preview] = inspect;
      await selectBook(form, "held-82");
      h.flush(); await settle();
      assert.match(content(form.querySelector(".rx-outlook")), /資料ID 82 第4版/);
    });
  }
}

async function checkUnresolvedBookConflict() {
  for (const failure of ["other", "patient", "refused", "unknown"]) await withBookCancellation(false, async (h, form, complete) => {
    const conflict = {ok: false, status: 409, data: {error: "version_conflict"}};
    if (failure === "other") {
      const select = form.querySelector(".rx-dispensing-choice");
      select.value = "held-82";
      await select.onchange();
    } else if (failure === "patient") {
      const review = form.reviewPatient();
      form.reviewPatient = () => ({...review, expected_patient_version: review.expected_patient_version + 1});
    }
    h.writes["pharmacy/prescription.preview"] = () => conflict;
    let checking;
    if (failure === "unknown") {await form.querySelector(".rx-dispensing-choice").onchange(); h.flush();}
    else checking = submitRead(form);
    await settle();
    assert.equal(content(form).includes("患者情報か設定が変わり"), failure === "other" || failure === "patient",
      "only an operation on this book and patient version can delay a conflict");
    complete({refused: conflict, unknown: {ok: false, unknown: true}}[failure]);
    await checking; await settle();
    assert.ok(button(form, "登録前に確認").disabled);
    assert.match(content(form), /患者情報か設定が変わり/);
  });
}

async function checkCancelledBookReview() {
  for (const manual of [false, true]) for (const mode of ["ready", "late", "retired", "conflict"]) {
    await withBookCancellation(manual, async (h, form, complete) => {
      const preview = "pharmacy/prescription.preview", inspect = h.writes[preview];
      let respond, close, review;
      const conflict = {ok: false, status: 409, data: {error: "version_conflict"}};
      h.writes[preview] = body => {
        if (!body.dispensing_link.pairs || mode === "ready") return inspect(body);
        if (mode === "conflict" || mode === "retired") return conflict;
        const result = inspect(body);
        return new Promise(resolve => {respond = () => resolve(result);});
      };
      const root = document.createElement("div"), accept = document.createElement("button");
      h.review(options => new Promise(resolve => {
        close = resolve;
        review = options;
        root.append(...options.decision.evidence, options.decision.field, accept);
        document.body.append(root);
        options.decision.bind(accept);
      }));
      const checking = submitRead(form);
      try {
        await settle();
        assert.ok(review);
        assert.equal(accept.disabled, mode !== "ready");
        if (mode === "ready") assert.match(content(root), /日数 相違/);
        else assert.match(content(root), /照合しています/);
        const pair = root.querySelector('[name="pair-1-1"]');
        complete(mode === "conflict" ? conflict : null); await settle();
        assert.ok(accept.disabled);
        if (mode === "late") {respond(); await settle();}
        const count = h.posts.length;
        pair.onchange(); await settle();
        assert.equal(h.posts.length, count);
        assert.ok(accept.disabled);
        assert.equal(review.collect(), null);
        assert.match(content(root), mode === "conflict" ? /最新の記録/ : /取り消されました.*選び直して/);
        assert.doesNotMatch(content(root), /日数 相違|手帳の調剤結果|調剤資料を一緒に登録/);
      } finally {close?.(null); root.remove(); await checking;}
      assert.equal(button(form, "登録前に確認").disabled, !manual && mode === "conflict");
      if (mode !== "conflict") assert.equal(document.activeElement, form.querySelector(".rx-dispensing-choice"));
      assert.equal(form.querySelector(".rx-compare-jump"), null);
    });
  }
}

async function joinedReadReview() {
  const paper = scanDraft("B"), book = scanDraft("C", "techo");
  paper.record.lines[0].days = 14;
  book.record.lines[0].days = 10;
  for (const mode of ["single", "unknown", "mixed", "held", "stale", "changed", "receipt", "period"]) {
    const alone = ["single", "unknown"].includes(mode), held = mode === "held";
    const drafts = alone ? [{...book, patient: mode === "unknown" ? "unknown" : "match"}] :
      held ? [paper] : [book, paper, scanDraft("A", "techo")];
    await withReads(drafts, async ({h, panel, open}) => {
      const form = alone ? await open("C") : panel.querySelector(".rx-workspace");
      if (alone) h.type(form, "2026-12-17", form.querySelector('[name="issued_on"]'));
      if (mode === "unknown") {
        await submitRead(form);
        assert.equal(h.created().length + h.reviews.length, 0);
        const checkbox = form.querySelector(".rx-confirm-periods").querySelector("input");
        assert.equal(checkbox.checked, false);
        checkbox.checked = true;
        checkbox.onchange();
      }
      if (!alone) {
        const select = form.querySelector(".rx-dispensing-choice");
        assert.equal(select.value, "");
        if (held) {
          h.answers["hc/pharmacy/dispensing-sources"] = {items: [{patient_id: 1, read_source_id: 81,
            version: 4, state: "pending", source_institution: "合成医院", dispensed_on: "2026-12-18"}], revision: "4", more: false};
          select.value = "load";
          await select.onchange();
          assert.match(content(select), /資料ID 81・第4版/);
        }
        select.value = held ? "held-81" : "scan-0";
        await select.onchange();
      }
      if (mode === "period") {
        h.type(form, "2026-12-18", form.querySelector('[name="start_all"]'));
        await settle();
      }
      const source = {read_source_id: held ? 81 : null, version: held ? 4 : null, read_source_kind: "techo",
        state: held ? "pending" : "preview", dispensed_on: "2026-12-18", source_institution: "合成医院",
        lines: [{position: 1, drug_name: "合成後発錠", amount: "2", unit: "錠", quantity: 10, quantity_unit: "日分"}]};
      const pairs = [{source_position: 1, prescription_position: 1}];
      const previews = [];
      h.writes["pharmacy/prescription.preview"] = body => {
        previews.push(body);
        const chosen = body.dispensing_link.pairs;
        const result = rxChecked(body, {digest: chosen ? "c".repeat(64) : null,
          dispensing_link: {source: chosen && mode === "stale" ? {...source, version: 3} : source,
            proposals: chosen ? [] : pairs, pairs: chosen || [], unmatched: [], comparisons: []},
          three_layer: {layers: {dispensed: {present: true, lines: source.lines}}}});
        if (!alone) result.data.header.issued_on_basis = "rx_51";
        return result;
      };
      let checked = false;
      h.review(async opts => {
        const root = document.createElement("div"), accept = document.createElement("button");
        root.append(...opts.decision.evidence, opts.decision.field, accept);
        document.body.append(root);
        try {
          opts.decision.bind(accept);
          assert.equal(accept.disabled, true);
          await settle();
          assert.equal(accept.disabled, mode === "stale");
          if (mode === "period") {
            const box = opts.controls.map(node => node.querySelector('[name="confirm_periods"]')).find(Boolean);
            assert.ok(box.checked && !box.disabled);
            assert.equal(previews.at(-1).confirm_periods, true);
            box.checked = false;
            box.onchange();
            assert.equal(accept.disabled, true);
            await settle();
            assert.ok(!box.checked && !accept.disabled);
            assert.equal(previews.at(-1).confirm_periods, undefined);
          }
          if (mode === "changed") {
            const box = root.querySelector('[name="pair-1-1"]');
            box.checked = false;
            box.onchange();
            assert.equal(accept.disabled, true);
          }
          const choice = opts.collect();
          checked = true;
          return choice;
        } finally {root.remove();}
      });
      h.writes["pharmacy/prescription.create"] = body => {
        const result = registered(body);
        if (alone) Object.assign(result.data.record, {read_source_kind: "techo", read_source_version: "08",
          dispensed_on: book.dispensed_on, issued_on_basis: "manual"});
        result.data.dispensing_source = {read_source_id: 81, patient_id: 1, version: held ? 5 : 2,
          state: "linked", prescription_id: 61, prescription_version: mode === "receipt" ? 2 : 1};
        return result;
      };
      await submitRead(form);
      assert.ok(checked, mode);
      assert.equal(h.reviews.length, 1);
      assert.equal(previews[0].actor, 1);
      assert.equal(previews[0].expected_patient_version, 2);
      assert.equal(previews[0].dispensing_link.pairs, undefined);
      assert.deepEqual(previews[1].dispensing_link.pairs, pairs);
      if (["stale", "changed"].includes(mode)) {
        assert.equal(h.created().length, 0);
        return;
      }
      assert.equal(h.created().length, 1);
      const body = h.created()[0][1];
      assert.equal(body.read.id, alone ? book.read_id : paper.read_id);
      assert.deepEqual(body.dispensing_link, held ? {read_source_id: 81, expected_version: 4, pairs} :
        {read_id: book.read_id, ...(mode === "unknown" ? {patient_confirmed: true} : {}), pairs});
      assert.equal(body.expected_digest, "c".repeat(64));
      assert.equal(body.expected_period_digest, "9".repeat(64));
      assert.equal(body.confirm_periods, undefined);
      if (mode === "receipt") assert.equal(form.dataset.rxStatus, "unknown");
      else assert.equal(panel.querySelector(".rx-workspace"), null);
    }, true);
  }
}

module.exports = [whenPharmacy(collected("1628 joinedReadReview", joinedReadReview)),
  whenPharmacy(collected("1730 checkBookUsedByOtherPaper", checkBookUsedByOtherPaper)),
  whenPharmacy(collected("1730 checkHeldBookUsedByOtherPaper", () => checkBookUsedByOtherPaper(true))),
  whenPharmacy(collected("1730 manualBookUsedByScan", () => checkBookUsedByOtherPaper(true, true))),
  whenPharmacy(collected("1730 checkBookUsedByManual", checkBookUsedByManual)),
  whenPharmacy(collected("1730 checkQueueBookHistory", () => checkBookHistory(true))),
  whenPharmacy(collected("1730 checkRegisterBookHistory", () => checkBookHistory(false))),
  whenPharmacy(collected("1730 checkBookConflictFirst", checkBookConflictFirst)),
  whenPharmacy(collected("1730 checkBookCreateConflict", checkBookCreateConflict)),
  whenPharmacy(collected("1730 checkBookRestoredBeforePreviewRefusal", () => checkBookRestoredBeforeRefusal(false))),
  whenPharmacy(collected("1730 checkBookRestoredBeforeCreateRefusal", () => checkBookRestoredBeforeRefusal(true))),
  ...["detail", "candidates", "opening", "comparison", "approval"].map(phase =>
    whenPharmacy(collected("1730 checkBookHistoryRace " + phase, () => checkBookHistoryRace(phase)))),
  ...["shown", "late", "inline", "folded"].map(phase =>
    whenPharmacy(collected("1730 checkPrescriptionHistoryBook " + phase, () => checkPrescriptionHistoryBook(phase)))),
  ...["list", "detail", "candidates", "same", "patient", "away", "switch", "return", "again", "park", "reopen"].map(phase =>
    whenPharmacy(collected("1730 checkQueueReviewOwner " + phase, () => checkQueueReviewOwner(phase)))),
  whenPharmacy(collected("1730 checkBookPendingHistory", checkBookPendingHistory)),
  ...["return", "patient"].map(mode =>
    whenPharmacy(collected("1730 checkBookPendingHistory QR " + mode, () => checkBookPendingHistory(mode)))),
  whenPharmacy(collected("1730 checkBookSearchConflict", checkBookSearchConflict)),
  whenPharmacy(collected("1730 checkBookRestoredDuringSearch", checkBookRestoredDuringSearch)),
  whenPharmacy(collected("1730 checkCancelledCorrectionBook", checkCancelledCorrectionBook)),
  whenPharmacy(collected("1730 checkUnresolvedBookConflict", checkUnresolvedBookConflict)),
  whenPharmacy(collected("1730 checkCancelledBookReview", checkCancelledBookReview)),
  whenPharmacy(collected("1429 checkScan", checkScan)),
  whenPharmacy(collected("1966 checkRegisteredScanHistory", checkRegisteredScanHistory)),
  whenPharmacy(collected("1798 checkScanDocumentRefusal", checkScanDocumentRefusal)),
  whenPharmacy(collected("1603 checkScanStart", checkScanStart)),
  whenPharmacy(collected("1603 checkScanReset", checkScanReset)),
  whenPharmacy(collected("1603 checkScanLateResponse", checkScanLateResponse)),
  whenPharmacy(collected("1603 checkScanCameraPatientSwitch", checkScanCameraPatientSwitch)),
  whenPharmacy(collected("1603 checkScanCamera", checkScanCamera)),
  whenPharmacy(collected("1603 checkScanAlternatives", checkScanAlternatives)),
  whenPharmacy(collected("1604 checkScanQueue", checkScanQueue)),
  whenPharmacy(collected("1604 checkScanQueueUncertain", checkScanQueueUncertain)),
  whenPharmacy(collected("1611 checkScanQueueUnknownResult", checkScanQueueUnknownResult)),
  whenPharmacy(collected("1604 checkScanQueueHistory", checkScanQueueHistory)),
  whenPharmacy(collected("1604 checkScanQueueLifetime", checkScanQueueLifetime)),
  whenPharmacy(collected("1604 checkScanQueueOrigins", checkScanQueueOrigins)),
  whenPharmacy(collected("1617 checkScanTechoOneScreenSelectionAndHistory", checkScanTechoOneScreenSelectionAndHistory))];

for (const phase of ["opening", "comparison", "approval"]) {
  for (const change of ["qualification", "inactive", "missing", "permission", "read_only", "session", "patient", "allergy"]) {
    module.exports.push(whenPharmacy(collected(`1730 checkQueueLinkScope ${phase} ${change}`, () => checkQueueLinkScope(phase, change))));
  }
}
for (const phase of ["initial", "editing", "parked", "updated"]) {
  module.exports.push(whenPharmacy(collected("1730 checkInitialCorrectionDays " + phase, () => checkInitialCorrectionDays(phase))));
}
