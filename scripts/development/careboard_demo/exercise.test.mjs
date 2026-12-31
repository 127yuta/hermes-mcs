import assert from "node:assert/strict";
import {EventEmitter} from "node:events";
import {readFileSync} from "node:fs";
import test from "node:test";
import vm from "node:vm";
import {assetName, board, chatLabels, checkPreviousDoSaved, explain, observe, previousDoOrigin, shows} from "./exercise.mjs";
import {fromFiles} from "./site.mjs";
import {release} from "./site_fixture.test.mjs";

const site = fromFiles(release()), home = "https://demo.invalid/hermes-mcs/";
const map = [...site.assets.keys()].find(name => site.role(name) === "map");

function watched(...sites) {
  const context = Object.assign(new EventEmitter(), {setDefaultTimeout() {}});
  const seen = observe(context, home, ...sites);
  const request = (url, method = "GET") => context.emit("request", {url: () => url, method: () => method});
  return {context, seen, request};
}

test("a screen is expected from the release that introduced it", () => {
  assert.deepEqual(["v1.5.1", "v1.5.2", "v1.10.0", "HEAD"].map(tag => shows("search", tag)), [false, true, true, true]);
  assert.deepEqual(["v1.5.1", "v1.5.2", "HEAD"].map(tag => shows("narrowLayout", tag)), [false, true, true]);
  assert.deepEqual(["v1.5.2", "v1.5.3", "v1.10.0", "HEAD"].map(tag => shows("mcsChat", tag)), [false, true, true, true]);
  assert.deepEqual(["v1.5.1", "v1.5.2", "HEAD"].map(tag => shows("conversation", tag)), [false, true, true]);
});

test("the compact chat button keeps its full accessible name and the heading follows the release", () => {
  const previous = chatLabels("v1.5.2");
  assert.match("チャット", previous.button);
  assert.doesNotMatch("MCS チャット", previous.button);
  assert.doesNotMatch("MCSチャット", previous.button);
  assert.equal(previous.heading, "チャット");

  for (const release of ["v1.5.3", "HEAD"]) {
    const chat = chatLabels(release);
    assert.match("MCS チャット", chat.button);
    assert.match("MCSチャット", chat.button);
    for (const other of ["チャット", "MCS", "MCSチャットで投稿を見る"]) assert.doesNotMatch(other, chat.button);
    assert.equal(chat.heading, "MCSチャット");
  }
});

test("previous Do only recognizes the verified date and exact full-copy edition for this release", () => {
  const today = "2026-12-30", source = {issued_on: "2026-12-15", version: 12};
  const legacy = "前回 12/15(火) から作成", current = legacy + "（全行・第12版）";
  assert.match(current, previousDoOrigin("HEAD", source, today, true));
  assert.doesNotMatch(legacy, previousDoOrigin("HEAD", source, today, true));
  for (const release of ["v1.5.2", "v1.5.3", "HEAD", "v1.5.4", "v1.6.0"]) {
    const match = previousDoOrigin(release, source, today);
    assert.equal(match.test(legacy), ["v1.5.2", "v1.5.3", "HEAD"].includes(release), release);
    assert.equal(match.test(current), !["v1.5.2", "v1.5.3"].includes(release), release);
    for (const invalid of [
      "手入力", "登録済みの処方を訂正", "履歴指定　12/15(火)の処方から作成（第12版）",
      "前回の定期　12/15(火)・第12版から1薬", "前回 12/15(火) から作成（定期のみ・第12版）",
      "前回の処方を確認できないため写していません。", "前回 12/15(火) のエラーから作成",
      "前回 12/16(水) から作成（全行・第12版）", "前回 12/15(水) から作成",
      "前回 2026/12/15(火) から作成", "前回 12/15(火) から作成（全行・第1版）",
      legacy + "（全行・第0版）", legacy + "（全行・第-12版）", legacy + "（全行・第012版）",
      legacy + "（全行・第12.0版）", legacy + "（全行・第１２版）", legacy + "（全行・第版）",
      legacy + " ", legacy + "\n", current + "（エラー）", current + "\n", "別の患者 " + current,
    ]) assert.doesNotMatch(invalid, match, release + ": " + JSON.stringify(invalid));
  }
});

test("a previous-year source names the year and the source date and edition must themselves be valid", () => {
  const earlier = {issued_on: "2024-02-29", version: 1};
  const match = previousDoOrigin("HEAD", earlier, "2026-12-30");
  assert.match("前回 2024/2/29(木) から作成", match);
  assert.match("前回 2024/2/29(木) から作成（全行・第1版）", match);
  assert.doesNotMatch("前回 2/29(木) から作成", match);
  for (const issued_on of ["2025-02-29", "2026-04-31", "2026-2-1", undefined]) {
    assert.throws(() => previousDoOrigin("HEAD", {...earlier, issued_on}, "2026-12-30"), /invalid previous prescription date/);
  }
  for (const version of [0, -1, 1.5, "1", NaN, Infinity, undefined]) {
    assert.throws(() => previousDoOrigin("HEAD", {...earlier, version}, "2026-12-30"), /invalid previous prescription version/);
  }
});

test("saving the new prescription must preserve the original history and the actual previous Do source", () => {
  const before = [3, 2, 1].map(prescription_id => ({
    prescription_id, patient_id: 1, issued_on: "2026-12-15", version: prescription_id + 1,
    copied_from: null, copy_origin: null, voided_at: null,
  }));
  const source = before[0];
  const created = {...source, prescription_id: 4, version: 1, issued_on: "2026-12-30", copied_from: source.prescription_id,
    copy_origin: {kind: "previous_do", source_version: source.version}};
  assert.doesNotThrow(() => checkPreviousDoSaved(before, [created, ...before], "v1.5.4", true));
  assert.doesNotThrow(() => checkPreviousDoSaved(before, [{...created, copy_origin: null}, ...before], "v1.5.2", false));
  for (const bad of [
    {...created, prescription_id: source.prescription_id},
    {...created, prescription_id: undefined}, {...created, version: 2},
    {...created, patient_id: 2}, {...created, copied_from: 2},
    {...created, copy_origin: {kind: "history", source_version: source.version}},
    {...created, copy_origin: {kind: "previous_do", source_version: source.version - 1}},
    {...created, copy_origin: null},
  ]) assert.throws(() => checkPreviousDoSaved(before, [bad, ...before], "HEAD", true));
  assert.throws(() => checkPreviousDoSaved(before, [created, {...source, version: source.version + 1}, ...before.slice(1)],
    "v1.5.4", true), /previous prescriptions were changed/);
  assert.throws(() => checkPreviousDoSaved(before, [{...created, copy_origin: null}, ...before], "v1.5.3", false),
    /incorrect previous prescription copy kind/);
});

test("addPrescription uses the source matcher and verifies the saved copy without changing the timeout", async () => {
  const today = new Intl.DateTimeFormat("sv-SE", {timeZone: "Asia/Tokyo"}).format(new Date());
  const before = [3, 2, 1].map(prescription_id => ({prescription_id, patient_id: 1,
    issued_on: "2024-02-29", version: 2, copied_from: null, copy_origin: null, voided_at: null}));
  const prior = before[0], copy = {...prior, prescription_id: 4, version: 1, issued_on: today,
    copied_from: prior.prescription_id, copy_origin: {kind: "previous_do", source_version: prior.version}};
  const label = "前回 " + (today.startsWith("2024") ? "" : "2024/") + "2/29(木) から作成（全行・第2版）";
  const emulate = text => {
    let saved = false, reads = 0, waited = false;
    const stub = {
      first() {return this;}, nth() {return this;}, getByRole() {return this;},
      getByText: () => ({count: async () => 1}),
      count: async () => 1, click: async () => {}, fill: async () => {}, waitFor: async () => {},
      inputValue: async () => "見本錠", innerText: async () => "みほん在宅クリニック",
    };
    const page = {
      getByRole: (_, {name}) => name === "処方を登録" ? {...stub, click: async () => {saved = true;}} : stub,
      getByPlaceholder: () => stub, getByLabel: () => stub,
      locator: selector => selector === ".rx-origin-note" ? {
        filter: ({hasText}) => ({waitFor: async options => {
          assert.deepEqual(options, {state: "attached"});
          assert.match(text, hasText, "the wrong copy origin was accepted");
          waited = true;
        }, textContent: async () => text}),
      } : selector.includes(".rx-history") ? {...stub, count: async () => saved ? 4 : 3} : stub,
      // Playwright evaluates in the browser and serializes the return into this process.
      evaluate: async fn => JSON.parse(JSON.stringify(await vm.runInNewContext("(" + fn.toString() + ")()", {fetch: async (...args) => {
        assert.deepEqual(args, ["api/hc/pharmacy/prescriptions?patient=1"]);
        reads++;
        return {ok: true, json: async () => ({items: saved ? [copy, ...before] : before})};
      }}))),
    };
    return {run: () => board(page, {tag: "HEAD"}).addPrescription(), outcome: () => [saved, reads, waited]};
  };
  const happy = emulate(label);
  await happy.run();
  assert.deepEqual(happy.outcome(), [true, 2, true]);
  for (const invalid of [label.replace("第2版", "第3版"), label.replace("（全行・第2版）", ""), label + "（エラー）"]) {
    const rejected = emulate(invalid);
    await assert.rejects(rejected.run(), /wrong copy origin/);
    assert.deepEqual(rejected.outcome(), [false, 1, false]);
  }
});

test("only plain requests for published files have a name", () => {
  assert.equal(assetName(home, home, site), "index.html");
  assert.equal(assetName(home + map, home, site), map);
  for (const url of [home + map + "?q=1", home + "_headers", home + "api/session", home + "none.js", "https://demo.invalid/" + map,
    "https://other.invalid/hermes-mcs/" + map]) assert.equal(assetName(url, home, site), null, url);
});

test("other addresses and methods are counted as problems without keeping what was sent", () => {
  const {seen, request} = watched(site);
  request(home + map);
  request("blob:https://demo.invalid/1");
  assert.deepEqual([seen.errors, seen.requests("map"), seen.requests("seed")], [[], 1, 0]);
  request(home + "?name=synthetic-marker");
  request("https://other.invalid/synthetic-marker");
  request(home, "POST");
  assert.equal(seen.errors.length, 3);
  assert(!seen.errors.join().includes("synthetic-marker"));
});

test("a browser can use two releases during an update", () => {
  const next = fromFiles(release({contents: {map: "new roads"}})), {seen, request} = watched(site, next);
  request(home + map);
  request(home + [...next.assets.keys()].find(name => next.role(name) === "map"));
  assert.deepEqual([seen.errors, seen.requests("map")], [[], 2]);
});

test("refused answers and lost connections are noted, cancelled or blocked or third-party ones are not", () => {
  const failed = (url, errorText) => ({url: () => url, failure: () => ({errorText})});
  for (const [event, value, expected] of [
    ["response", {status: () => 200}, false],
    ["response", {status: () => 404}, false],
    ["response", {status: () => 403}, true],
    ["response", {status: () => 503}, true],
    ["requestfailed", failed(home + map, "net::ERR_ABORTED"), false],
    ["requestfailed", failed(home + map, "net::ERR_CONNECTION_RESET"), true],
    ["requestfailed", failed(home + map, "net::ERR_BLOCKED_BY_CSP"), false],
    ["requestfailed", failed(home + map, "net::ERR_BLOCKED_BY_CLIENT"), false],
    ["requestfailed", failed(home + map, "net::ERR_BLOCKED_BY_RESPONSE"), false],
    ["requestfailed", failed("https://other.invalid/leak.js", "net::ERR_CONNECTION_RESET"), false],
    ["requestfailed", failed(home + "api/session", "net::ERR_CONNECTION_RESET"), false],
  ]) {
    const {context, seen} = watched(site);
    context.emit(event, value);
    assert.equal(seen.interrupted, expected, `${event}:${value.failure?.().errorText ?? value.status?.()}`);
  }
});

function demoPage(paths = [], layout = null) {
  const element = () => ({
    hidden: false, disabled: false, open: false, textContent: "", returnValue: "",
    dataset: {},
    classList: {toggle() {}},
    contains() { return false; },
    setAttribute() {},
    addEventListener() {},
    focus() {},
    querySelector: () => ({textContent: ""}),
    querySelectorAll: () => [],
    showModal() { this.open = true; },
    close() { this.open = false; },
    getBoundingClientRect: () => ({bottom: 0}),
  });
  const ids = Object.fromEntries(["demo-welcome", "demo-status", "demo-start", "demo-confirm", "demo-help", "demo-reset",
    "demo-retry", "demo-open", "demo-close", "demo-notice", "demo-notice-text", "demo-notice-action", "demo-notice-close", "demo-map",
    "demo-course", "demo-guide", "demo-hint", "demo-prev", "demo-next", "demo-pause", "demo-omitted", "demo-download"]
    .map(id => [id, element()]));
  const choices = Object.fromEntries(paths.map(path => [path,
    {...element(), dataset: {path}, querySelector: () => ({textContent: path})}]));
  if (layout) ids["page-head"] = layout.heading;
  ids["demo-start"].querySelectorAll = () => Object.values(choices);
  const listeners = new Map(), sent = [], counts = {reloads: 0, terminated: 0}, clock = {now: 0, tick: null};
  let worker;
  class FakeWorker {
    constructor() { worker = this; }
    postMessage(message) { sent.push(message); }
    terminate() { counts.terminated++; }
  }
  const sandbox = {
    URL, Headers, Response, Uint8Array, atob, setTimeout: () => 1, clearTimeout() {},
    setInterval: fn => { clock.tick = fn; return 1; }, clearInterval() { clock.tick = null; },
    performance: {now: () => clock.now}, requestAnimationFrame: fn => { fn(); return 1; }, cancelAnimationFrame() {},
    Worker: FakeWorker,
    location: {href: "https://demo.invalid/hermes-mcs/", hash: "", search: "", reload() { counts.reloads++; }},
    history: {replaceState() {}},
    addEventListener(type, fn) { (listeners.get(type) ?? listeners.set(type, []).get(type)).push(fn); },
    document: {
      currentScript: {src: "https://demo.invalid/hermes-mcs/assets/shell/demo.js", dataset: {worker: "worker.js", manifest: "manifest.json"}},
      getElementById: id => ids[id],
      querySelector: selector => selector === ".demo-bar" ? layout?.bar ?? element() : {href: ""},
      querySelectorAll: () => [],
      addEventListener() {},
    },
  };
  if (layout) {
    sandbox.document.body = layout.body;
    sandbox.matchMedia = () => layout.compact;
    sandbox.ResizeObserver = class {observe() {}};
    sandbox.MutationObserver = class {
      constructor(changed) {this.changed = changed;}
      observe(target, options) {
        if (target === layout.body && options.attributeFilter.includes("data-mode")) layout.change = this.changed;
      }
    };
  }
  sandbox.globalThis = sandbox;
  const context = vm.createContext(sandbox);
  vm.runInContext(readFileSync(new URL("./demo.js", import.meta.url), "utf8"), context);
  const at = ms => { clock.now = ms; clock.tick?.(); };
  return {ids, choices, listeners, sent, counts, clock, at, worker, fetch: vm.runInContext("fetch", context)};
}

test("the demo bar leaves the dispensing row even when both screen titles have the same height", () => {
  const parent = () => ({prepend(node) {node.parentElement = this; node.previousElementSibling = null;}});
  const site = parent(), heading = {...parent(), offsetHeight: 44};
  function after(node) {node.parentElement = this.parentElement; node.previousElementSibling = this;}
  const app = {parentElement: site, after};
  site.querySelector = selector => selector === ".app-bar" ? app : null;
  const bar = {parentElement: site, contains: () => false, after,
    getBoundingClientRect: () => ({bottom: 44})};
  const layout = {body: {dataset: {mode: "patients"}}, heading, bar,
    compact: {matches: true, addEventListener(_, fn) {this.change = fn;}}};
  const {ids} = demoPage([], layout);
  const check = target => {
    assert.equal(bar.parentElement, target);
    assert.equal(ids["demo-notice"].parentElement, target);
    assert.equal(ids["demo-notice"].previousElementSibling, bar);
  };
  check(heading);
  layout.body.dataset.mode = "pharmacy.dispensing";
  layout.change();
  check(site);
  assert.equal(bar.previousElementSibling, app);
  layout.compact.matches = false;
  layout.compact.change();
  check(site);
  assert.equal(bar.previousElementSibling, null);
  layout.compact.matches = true;
  layout.compact.change();
  check(site);
  assert.equal(bar.previousElementSibling, app);
  layout.body.dataset.mode = "patients";
  layout.change();
  check(heading);
  layout.compact.matches = false;
  layout.compact.change();
  check(site);
});

// The notice appends the QR-specific reason last; compare the whole sentence, not just an old product name.
function qrUnavailableReason(text) {
  return text.split("　").at(-1);
}

function assertQrReaderUnavailable(text) {
  assert.equal(qrUnavailableReason(text), "処方せんQRと電子お薬手帳QRの両方を読み取れる版で試せます。");
}

test("the QR reader notice requires both exact reader names and the supported-version condition", () => {
  const prefix = "この版では次の操作を試せません。「qr」　";
  assertQrReaderUnavailable(prefix + "処方せんQRと電子お薬手帳QRの両方を読み取れる版で試せます。");
  for (const wrong of [
    "処方箋とお薬手帳の両方を読み取れる版で試せます。",
    "処方せんQRを読み取れる版で試せます。",
    "電子お薬手帳QRを読み取れる版で試せます。",
    "処方せんQRと電子お薬手帳の両方を読み取れる版で試せます。",
    "QRの両方を読み取れる版で試せます。",
    "処方せんQRと電子お薬手帳QRの両方を読み取れます。",
    "処方せんQRと電子お薬手帳QRの両方を読み取れる版で試せます。補足",
    "合成QR解析と文書ドラフトの見本に対応していません。",
  ]) {
    assert.throws(() => assertQrReaderUnavailable(prefix + wrong), {code: "ERR_ASSERTION"});
  }
});

test("the QR practice is hidden unless its sample and version are supported, with a separate reason for unavailable readers", async () => {
  const readerNote = "処方せんQRと電子お薬手帳QRの両方を読み取れる版で試せます。";
  const sampleNote = "合成QR解析と文書ドラフトの見本に対応していません。";
  for (const [example, expectedReason] of [
    [{qr_practice_unavailable: "qr_reader_unavailable"}, readerNote],
    [{}, sampleNote],
    [{qr_practice_unavailable: "unknown"}, sampleNote],
    [{qr_practice: {sample: "other", version: 1}}, sampleNote],
    [{qr_practice: {sample: "rx-qr-review", version: 2}}, sampleNote],
    [{qr_practice: {sample: "rx-qr-review", version: "1"}}, sampleNote],
    [{qr_practice: {sample: "rx-qr-review", version: 1}}, null],
  ]) {
    const {ids, choices, sent, worker, fetch} = demoPage(["qr", "rx", "memo"]);
    worker.onmessage({data: {type: "ready", actor: 1, example, mapBytes: 16000000}});
    const chats = fetch("api/chats");
    await new Promise(setImmediate);
    worker.onmessage({data: {type: "response", id: sent.at(-1).id, result: {status: 200, body: "{}"}}});
    assert.equal((await chats).status, 200);
    const note = ids["demo-omitted"].textContent;
    assert.equal(choices.qr.hidden, expectedReason !== null);
    assert.equal(choices.qr.disabled, expectedReason !== null);
    for (const name of ["rx", "memo"]) assert(!choices[name].hidden && !choices[name].disabled);
    if (expectedReason === null) {
      assert(!note.includes(readerNote) && !note.includes(sampleNote));
    } else {
      assert(note.includes("「qr」"));
      assert.equal(qrUnavailableReason(note), expectedReason);
      assert(!note.includes(expectedReason === readerNote ? sampleNote : readerNote));
    }
  }
});

test("a board without replay data keeps free use and prescription history, and retries maps only on demand", async () => {
  const {ids, choices, listeners, sent, worker, fetch} = demoPage(["conversation", "admission", "qr", "rx", "memo"]);
  const example = {qr_practice_unavailable: "qr_reader_unavailable", conversation_unavailable: "transcription"};
  worker.onmessage({data: {type: "ready", actor: 1, example, mapBytes: 16000000}});
  const chats = fetch("api/chats");
  await new Promise(setImmediate);
  worker.onmessage({data: {type: "response", id: sent.at(-1).id, result: {status: 200, body: "{}"}}});
  assert.equal((await chats).status, 200);
  for (const name of ["qr", "admission", "conversation"]) {
    assert(choices[name].hidden && choices[name].disabled);
    assert(ids["demo-omitted"].textContent.includes(name));
  }
  assertQrReaderUnavailable(ids["demo-omitted"].textContent);
  for (const name of ["rx", "memo"]) assert(!choices[name].hidden && !choices[name].disabled);
  assert(!ids["demo-open"].hidden);
  ids["demo-open"].onclick();
  assert(!ids["demo-welcome"].open);
  worker.onmessage({data: {type: "map", state: "failed", reason: "network"}});
  assert.match(ids["demo-notice-text"].textContent, /約16 MB.*予定とメモは使えます/);
  for (const show of listeners.get("pageshow")) show({persisted: true});
  ids["demo-help"].onclick();
  assert(!choices.memo.disabled);
  assert(!sent.some(message => message.type === "map"));
  ids["demo-open"].onclick();
  ids["demo-notice-action"].onclick();
  assert.equal(sent.filter(message => message.type === "map").length, 1);
});

test("pageshow with persisted true shows the stopped screen when the worker is gone", () => {
  const {ids, listeners, counts} = demoPage();
  const pageshow = event => { for (const fn of listeners.get("pageshow") ?? []) fn(event); };

  ids["demo-welcome"].close();
  ids["demo-retry"].hidden = true;
  ids["demo-open"].hidden = false;
  pageshow({persisted: true});
  assert.equal(ids["demo-welcome"].open, false);
  assert.equal(ids["demo-retry"].hidden, true);

  ids["demo-confirm"].returnValue = "reset";
  ids["demo-confirm"].onclose();
  assert.deepEqual([counts.terminated, counts.reloads], [1, 1]);

  pageshow({persisted: false});
  assert.equal(ids["demo-welcome"].open, false);

  pageshow({persisted: true});
  assert.equal(ids["demo-welcome"].open, true);
  assert.equal(ids["demo-status"].hidden, false);
  assert.match(ids["demo-status"].textContent, /体験版が止まりました/);
  assert.equal(ids["demo-retry"].hidden, false);
  assert.equal(ids["demo-open"].hidden, true);
});

test("a worker that stops answering ends the wait instead of hanging the page", async () => {
  const {ids, sent, clock, at, worker, fetch} = demoPage();
  ids["demo-welcome"].close();
  worker.onmessage({data: {type: "ready", actor: "synthetic"}});
  const settled = request => request.then(response => response.status, error => error.message);

  const first = settled(fetch("api/today"));
  await new Promise(setImmediate);
  assert.equal(sent.at(-1).type, "request");
  at(10000);
  assert.equal(sent.at(-1).type, "ping");
  worker.onmessage({data: {type: "pong"}});
  worker.onmessage({data: {type: "response", id: sent.at(-2).id, result: {status: 200, headers: {}, body: "{}"}}});
  assert.equal(await first, 200);
  at(20000);
  assert.equal(clock.tick, null);

  const second = settled(fetch("api/today"));
  await new Promise(setImmediate);
  at(30000);
  assert.equal(sent.at(-1).type, "ping");
  // A throttled background tab ticks late. The worker gets another chance once the page runs again.
  at(200000);
  assert.equal(ids["demo-welcome"].open, false);
  for (let ms = 210000; ms <= 260000; ms += 10000) at(ms);
  assert.equal(ids["demo-welcome"].open, false);
  at(270000);
  assert.equal(ids["demo-welcome"].open, true);
  assert.match(ids["demo-status"].textContent, /体験版が止まりました/);
  assert.equal(await second, "demo_stopped");
  assert.equal(clock.tick, null);
});

test("a failure names the action and numbers, but not addresses or typed text", () => {
  const error = new Error("page.goto: failed at https://demo.invalid/x\nCall log:\n  fill(\"synthetic-marker\")");
  error.step = "saveMemo";
  const text = explain(error);
  assert.match(text, /^saveMemo \/ page\.goto: failed at \(URL\) \/ exercise\.test\.mjs:\d+$/);
  try { assert.equal(3, 4, "wrong number of prescriptions"); } catch (failure) {
    assert.match(explain(failure), /^wrong number of prescriptions \(3、期待 4\)/);
  }
});
