"use strict";
// The resident screen's session: expiry, renewal, the shared workstation, sign-out and the connection band.
const fs = require("node:fs"), vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, document, timers, sandbox, realApi, content, runTimers, buttonTexts} = require("../runtime");
const {residentSession} = require("../resident_support");
const {direct} = require("../registry");

async function checkResidentExpiry() {
  const run = code => vm.runInContext(code, sandbox);
  const {fetch, location, window} = sandbox, {title, documentElement} = document;
  const paths = [];
  residentSession();
  // These checks stub fetch below api(). A partial run may arrive directly from the chat stub.
  sandbox.api = realApi;
  const saved = run("state.generation");
  try {
    document.documentElement = {hidden: false};
    sandbox.window = {removeEventListener: () => {}};
    sandbox.location = {replace: path => paths.push(path)};
    const denied = required => ({status: 403, ok: false,
      headers: {get: key => required && key === "X-MCS-Session" ? "required" : null},
      json: async () => {throw new SyntaxError("not JSON");}});
    run('state.generation = "g"');
    sandbox.fetch = async () => denied(false);
    await run("checkSnapshotGeneration()");
    sandbox.fetch = async () => {throw new Error("offline");};
    await run("checkSnapshotGeneration()");
    assert.deepEqual(paths, []);
    assert.equal(document.documentElement.hidden, false);
    sandbox.fetch = async () => denied(true);
    run('collabState.pendingReplies.set("fixture", {text: "合成の送信待ち"})');
    await run("checkSnapshotGeneration()");
    assert.equal(run("collabState.pendingReplies.size"), 0, "the closed session drops all retry data");
    assert.equal(document.documentElement.hidden, true);
    const result = await run('csrfPost("api/hc/patient.update", {}, hc.csrf)');
    assert.equal(result.unknown, false);
    assert.deepEqual(paths, ["./enroll#expired"], "concurrent refusals close the screen once");
    run("closingSession = false; state.generation = null");
    paths.length = 0;
    sandbox.fetch = async () => ({status: 200, ok: true, json: async () => ({resident: true, authenticated: false})});
    await run("checkSnapshotGeneration()");
    assert.deepEqual(paths, ["./enroll#expired"], "check staff even without an open snapshot");
    // On a shared PC, the server's answer that the login ended also drops the local unlock value.
    const {history, clearTimeout} = sandbox, {cookie, body} = document, empty = body.replaceChildren;
    try {
      sandbox.history = {replaceState() {}};
      sandbox.clearTimeout = () => {};
      body.replaceChildren = () => {};
      run('closingSession = false; state.generation = "g"; hc.device = {mode: "shared", session: "s1", idle_seconds: 300}');
      paths.length = 0;
      document.cookie = "__Host-mcs_unlocked=s1.proof";
      sandbox.fetch = async () => denied(true);
      await run("checkSnapshotGeneration()");
      assert.match(document.cookie, /Max-Age=0/);
      assert.deepEqual(paths, ["./enroll#expired"]);
    } finally {
      Object.assign(sandbox, {history, clearTimeout});
      Object.assign(document, {cookie});
      body.replaceChildren = empty;
      run("hc.device = null; state.generation = null");
    }
  } finally {
    Object.assign(sandbox, {fetch, location, window});
    Object.assign(document, {title, documentElement});
    run("closingSession = false");
    run("state").generation = saved;
  }
}
async function checkClosedStartup() {
  const run = code => vm.runInContext(code, sandbox);
  const home = run("hc"), snapshot = {...home}, closing = run("closingSession");
  const {api, watchResidentSession, patientUnavailable, fail, loadSections} = sandbox;
  const attempts = [];
  try {
    run("closingSession = false");
    sandbox.api = async path => {
      attempts.push(path);
      return {homecare: true, resident: true, user: {staff_id: 1, name: "合成 職員"}};
    };
    // An invalid shared clock closes and empties the document during the initial session read.
    sandbox.watchResidentSession = () => run("closingSession = true");
    sandbox.loadSections = () => attempts.push("sections");
    sandbox.patientUnavailable = () => attempts.push("error page");
    sandbox.fail = () => attempts.push("message");
    await run("initHomecare()");
    assert.deepEqual(attempts, ["session"], "nothing more is mounted or read after the screen closes");
    run("closingSession = false");
    sandbox.api = async () => {run("closingSession = true"); throw Error("synthetic closed session");};
    await run("initHomecare()");
    assert.deepEqual(attempts, ["session"], "a late error must not redraw the closed workspace");
  } finally {
    Object.assign(home, snapshot);
    Object.assign(sandbox, {api, watchResidentSession, patientUnavailable, fail, loadSections});
    run("closingSession = " + closing);
  }
}

async function checkWriteDestinations() {
  const run = code => vm.runInContext(code, sandbox);
  const {fetch} = sandbox;
  const sent = [];
  try {
    sandbox.fetch = async (path, init) => {
      sent.push(path);
      assert.equal(init.mode, init.method === "POST" ? "cors" : "same-origin");
      assert.equal(init.referrerPolicy, "no-referrer");
      assert.equal(init.credentials, "same-origin");
      assert.equal(init.redirect, "error");
      assert.equal(init.cache, "no-store");
      return {ok: true, status: 200};
    };
    const reader = run("workspaceFetch");
    for (const path of ["https://other.invalid/api/hc/file.upload", "//other.invalid/", "/api/hc/output",
      "../api/hc/output", "api/hc/../output", "api/ops/%2e%2e/output", "api/hc/patient.update?target=1",
      "api/hc/a\\b", "api/other/action", "api/session", ["api/hc/output"]]) {
      await assert.rejects(reader(path, {method: "POST"}), /操作先/);
    }
    await assert.rejects(reader("api/hc/output", {method: "PUT"}), /操作先/);
    assert.equal(sent.length, 0);
    const paths = ["api/hc/file.upload", "api/hc/pharmacy/prescription.preview", "api/hc/patient-organization.link", "api/ops/request.preview"];
    for (const path of paths) await reader(path, {method: "POST", redirect: "follow", credentials: "include"});
    await reader("api/generation");
    assert.deepEqual(sent, [...paths, "api/generation"]);
  } finally {
    sandbox.fetch = fetch;
  }
}

// The first publish reaches the screen however it is seen first, and a failed probe is retried.
async function checkFirstSnapshotProbe() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const {fetch, pollNotifications} = sandbox;
  residentSession();
  const member = run("hc"), before = {...member}, saved = {...run("state")};
  const profile = {resident: true, login: "staff@example.invalid", user: member.user, read_only: false,
    personal_viewer: false, staff_admin: false, homecare: true, csrf: "synthetic"};
  const answer = payload => ({status: 200, ok: true, headers: {get: () => null}, json: async () => payload});
  const probes = [];
  let ready = false, probe = "fail";
  try {
    Object.assign(member, {login: profile.login, readOnly: false, personalViewer: false, staffAdmin: false,
      enabled: true, device: undefined, mode: "patients", patientView: "unified", snapshotReady: null});
    sandbox.pollNotifications = () => {};
    run("state.generation = null; state.snapshotReady = null; state.awaitingFirstSnapshot = false; pendingSnapshot(null)");
    sandbox.fetch = async path => {
      if (path.startsWith("api/session?")) return answer({...profile, snapshot_ready: ready});
      assert.equal(path, "api/generation?");
      probes.push(probe);
      if (probe === "fail") throw new TypeError("Failed to fetch");
      return answer({generation_id: "first", generated_at: 1797000000});
    };
    await run("checkSnapshotGeneration()");
    assert.deepEqual(probes, [], "no probe before the first publish");
    assert.equal(run("state.awaitingFirstSnapshot"), true);
    // Another check (a tab switch, another tab, a renewal) sees the publish before the timer.
    ready = true;
    await run('api("session")');
    assert.equal(run("initialSnapshotPending()"), false);
    await run("checkSnapshotGeneration()");
    assert.deepEqual(probes, ["fail"], "the timer still probes after another check saw the publish");
    assert.equal(byId("snapshot-update").hidden, true);
    probe = "ok";
    await run("checkSnapshotGeneration()");
    assert.deepEqual(probes, ["fail", "ok"], "a failed probe is retried on the next tick");
    assert.equal(byId("snapshot-update").hidden, false);
    assert.equal(run("state.awaitingFirstSnapshot"), false);
    await run("checkSnapshotGeneration()");
    assert.equal(probes.length, 2, "a seen first publish stops the extra probes");
    // A ledger fault is never worded as the first-day wait; the server's first-day code is.
    run("state.snapshotReady = false; hc.snapshotReady = false");
    sandbox.fetch = async () => ({status: 503, ok: false, headers: {get: () => null}, json: async () => ({error: "closing_unavailable"})});
    const fault = await run('api("ops/closing.history")').catch(error => error);
    assert.equal(fault.initialSnapshotPending, false);
    assert.equal(fault.code, "closing_unavailable");
    sandbox.fetch = async () => ({status: 503, ok: false, headers: {get: () => null}, json: async () => ({error: "closing_not_ready"})});
    const firstDay = await run('api("ops/closing.history")').catch(error => error);
    assert.equal(firstDay.initialSnapshotPending, true);
    assert.equal(firstDay.message, run("INITIAL_SNAPSHOT_NOTE"));
  } finally {
    Object.assign(sandbox, {fetch, pollNotifications});
    Object.assign(member, before);
    Object.assign(run("state"), saved);
    run("pendingSnapshot(null)");
  }
}
async function checkResidentRenewal() {
  const run = code => vm.runInContext(code, sandbox);
  const {fetch, history, location, window, BroadcastChannel} = sandbox, {title, documentElement} = document;
  residentSession();
  const member = run("hc"), before = {...member};
  const profile = {resident: true, login: "staff@example.invalid", user: member.user,
    read_only: false, personal_viewer: false, staff_admin: true, homecare: true, csrf: "replacement"};
  const paths = [], requests = [];
  let info = profile;
  try {
    document.documentElement = {hidden: false};
    sandbox.window = {removeEventListener: () => {}};
    sandbox.history = {replaceState: (_state, _title, path) => paths.push(path)};
    sandbox.location = {reload: () => paths.push("reloaded")};
    Object.assign(member, {login: profile.login, readOnly: false, personalViewer: false, staffAdmin: true, enabled: true});
    const reply = (status, payload, signal = null) => ({status, ok: status === 200,
      headers: {get: key => key === "X-MCS-Session" ? signal : null}, json: async () => payload});
    sandbox.fetch = async (path, init) => {
      const token = init.headers?.["X-MCS-CSRF"];
      requests.push([path, init.method || "GET", token]);
      if (path.startsWith("api/session?")) return reply(200, info);
      if (token === "replacement") return reply(200, {ok: true});
      return reply(403, {error: "screen_changed"}, "refresh");
    };
    const result = await run('csrfPost("api/hc/patient.update", {}, hc.csrf)');
    assert.equal(result.unknown, false);
    assert.equal(result.data.error, "screen_changed");
    assert.deepEqual(requests, [["api/hc/patient.update", "POST", "synthetic"], ["api/session?", "GET", undefined]]);
    assert.equal(member.csrf, profile.csrf);
    assert.equal((await run('csrfPost("api/hc/patient.update", {}, hc.csrf)')).ok, true);
    requests.length = 0;
    member.csrf = "old";
    await Promise.all([run('workspaceFetch("api/hc/staff")'), run('workspaceFetch("api/generation")')]);
    assert.equal(requests.length, 5);
    assert.equal(requests.filter(([url]) => url === "api/session?").length, 1);
    assert.equal(requests.filter(([, method, token]) => method === "GET" && token === "replacement").length, 2);
    // Another tab's message and a restored page must use the cookie after that event.
    const pending = [], previous = sandbox.fetch;
    let show;
    sandbox.fetch = path => {
      assert.equal(path, "api/session?");
      return new Promise(resolve => pending.push(value => resolve(reply(200, value))));
    };
    sandbox.window.addEventListener = (event, fn) => {if (event === "pageshow") show = fn;};
    sandbox.BroadcastChannel = class {};
    run("watchResidentSession()");
    const old = run("checkResidentSession()");
    const recent = run('sessionChannel.onmessage({data: "registered"})');
    assert.equal(pending.length, 2);
    pending[1]({...profile, csrf: "current"});
    assert.equal(await recent, true, "a hint alone never ends a valid session");
    pending[0]({authenticated: false});
    assert.equal(await old, false);
    assert.equal(member.csrf, "current");
    assert.equal(document.documentElement.hidden, false);
    const earlier = run("checkResidentSession()");
    show({persisted: false});
    assert.equal(pending.length, 3);
    show({persisted: true});
    pending[2](profile);
    assert.equal(await earlier, false);
    const latest = run("checkResidentSession()");
    assert.equal(pending.length, 4, "the old check must not clear the one after restore");
    pending[3]({...profile, csrf: "restored"});
    assert.equal(await latest, true);
    assert.equal(member.csrf, "restored");
    sandbox.fetch = previous;
    member.csrf = "still-old";
    info = {resident: true, user: profile.user, csrf: "incomplete"};
    assert.equal(await run("checkResidentSession()"), false);
    assert.equal(member.csrf, "still-old");
    assert.deepEqual(paths, []);
    for (const change of [{staff_admin: false}, {personal_viewer: true}, {read_only: true}, {homecare: false},
                          {login: "other@example.invalid"}, {user: {staff_id: 2}}]) {
      info = {...profile, ...change};
      run("closingSession = false");
      paths.length = 0;
      document.documentElement.hidden = false;
      assert.equal(await run("checkResidentSession()"), false);
      assert.equal(document.documentElement.hidden, true);
      assert.deepEqual(paths, ["./", "reloaded"]);
      assert.equal(member.csrf, "still-old");
    }
  } finally {
    Object.assign(sandbox, {fetch, history, location, window, BroadcastChannel});
    Object.assign(document, {title, documentElement});
    run("closingSession = false; sessionChannel = null");
    for (const key of Object.keys(member)) if (!(key in before)) delete member[key];
    Object.assign(member, before);
  }
}
async function checkSharedWorkstation() {
  // Each tab owns a separate document. A failed sign-out must still close both patient views.
  const code = fs.readFileSync(process.argv.slice(2).find(path => path.endsWith("resident_session.js")), "utf8");
  const delays = new Map(), writes = [], visited = [];
  let time = 100000, notify;
  function tab() {
    const body = new Element("body"), events = {};
    body.append("合成 投稿");
    const doc = {body, documentElement: new Element("html"), cookie: "__Host-mcs_unlocked=one.proof",
      addEventListener: (name, fn) => {events[name] = fn;}};
    const state = {resident: true, user: {staff_id: 1}, csrf: "synthetic", device: {mode: "shared", session: "one", idle_seconds: 300}};
    const context = vm.createContext({document: doc, hc: state, closingSession: false, Date: {now: () => time}, AbortController, el: sandbox.el, URLSearchParams,
      location: {replace: path => visited.push(path)}, history: {replaceState() {}},
      setTimeout: (fn, ms) => {delays.set(fn, ms); return fn;}, clearTimeout: id => delays.delete(id),
      window: {removeEventListener() {}, addEventListener() {}}, guardPageLeave() {},
      BroadcastChannel: class {postMessage(data) {notify?.(data);}},
      leaveEditors: (_root, proceed) => proceed(),
      csrfPost: async (route, body, token) => {
        writes.push([route, body.delay_ms, token]);
        return {ok: true, data: {idle_seconds: 300 - body.delay_ms / 1000}};
      },
      csrfPostRaw: async (route, body, token, options) => {
        assert.equal(doc.documentElement.hidden, true);
        assert.match(doc.cookie, /Max-Age=0/);
        writes.push([route, options.keepalive, token]);
        return {ok: false, unknown: true};
      }});
    vm.runInContext(code, context);
    context.installDeviceButton = () => {};
    context.watchResidentSession();
    return {doc, events, context, channel: vm.runInContext("sessionChannel", context)};
  }
  {
    // The lock warning shows a countdown to the eye but speaks only twice: at 30 and at 10 seconds.
    const warned = tab(), start = time;
    time = start + 275000;
    warned.context.updateSharedWarn();
    const banner = warned.doc.body.children[0];
    assert.equal(banner.className, "shared-idle-warning");
    assert.equal(banner.hidden, false);
    const [text, count, voice] = banner.children;
    assert.match(text.textContent, /まもなく画面をロックします。続けるには画面に触れてください/);
    assert.equal(count.textContent, "あと25秒");
    assert.equal(count.getAttribute("aria-hidden"), "true");
    assert.match(voice.textContent, /まもなく画面をロック/);
    voice.textContent = "heard";
    for (const remain of [24000, 15000, 11000]) {
      time = start + 300000 - remain;
      warned.context.updateSharedWarn();
      assert.equal(voice.textContent, "heard", "the countdown itself is not announced");
    }
    assert.equal(count.textContent, "あと11秒");
    time = start + 291000;
    warned.context.updateSharedWarn();
    assert.match(voice.textContent, /あと10秒で画面をロック/);
    voice.textContent = "heard";
    time = start + 295000;
    warned.context.updateSharedWarn();
    assert.equal(voice.textContent, "heard");
    warned.context.stopSharedClock();
    assert.equal(banner.hidden, true);
    time = start;
  }
  const other = tab(), active = tab();
  notify = data => other.channel.onmessage({data});
  assert.equal(delays.get(active.context.verifySharedScreen), 300000);
  active.events.click({isTrusted: false});
  assert.deepEqual(writes, [], "a synthetic event cannot extend the login");
  active.events.pointerdown({isTrusted: true});
  await new Promise(resolve => setImmediate(resolve));
  time += 1000;
  active.events.keydown({isTrusted: true});
  const delayed = [...delays].find(([_fn, delay]) => delay === 9000);
  assert.ok(delayed, "a burst should produce one delayed confirmation");
  time += 9000;
  await delayed[0]();
  assert.deepEqual(writes, [["api/hc/session.activity", 0, "synthetic"], ["api/hc/session.activity", 9000, "synthetic"]]);
  assert.equal(delays.get(active.context.verifySharedScreen), 291000);
  active.doc.hidden = true;
  active.events.visibilitychange();
  assert.equal(active.doc.documentElement.hidden, true);
  active.events.click({isTrusted: true});
  assert.equal(writes.length, 2);
  active.doc.hidden = false;
  active.context.api = async () => ({...active.context.hc, login: "shared", read_only: false,
    staff_admin: false, personal_viewer: false, homecare: true, csrf: "renewed"});
  Object.assign(active.context.hc, {login: "shared", readOnly: false, staffAdmin: false, personalViewer: false, enabled: true});
  await active.events.visibilitychange();
  assert.equal(active.doc.documentElement.hidden, false);
  const fresh = active.context.api;
  let stale;
  active.context.api = () => new Promise(resolve => {stale = resolve;});
  const oldVerification = active.context.verifySharedScreen();
  active.context.api = fresh;
  await active.context.verifySharedScreen();
  stale({authenticated: false});
  await oldVerification;
  assert.equal(active.doc.documentElement.hidden, false, "a stale failure must not hide the verified session");
  assert.equal(active.doc.cookie, "__Host-mcs_unlocked=one.proof");
  assert.deepEqual(visited, []);
  // The real leave guard must not wait for the deletion of a draft belonging to the departing session.
  vm.runInContext(fs.readFileSync(process.argv.slice(2).find(path => path.endsWith("record_forms.js")), "utf8"), active.context);
  const editing = new Element("textarea");
  active.doc.body.append(editing);
  active.context.shell = {openList() {}};
  active.context.trackEditor(editing, true, "合成の入力");
  let accept = false, drops = 0;
  active.context.reviewAction = async options => {
    assert.match(options.description, /各タブをロック/);
    assert.match(options.description, /未保存の入力/);
    return accept;
  };
  active.context.clearEditorDraft = async () => {drops++; return false;};
  await active.context.switchStaff();
  assert.equal(active.doc.documentElement.hidden, false);
  assert.equal(active.doc.cookie, "__Host-mcs_unlocked=one.proof");
  assert.equal(active.context.hasEditors(active.doc.body), true);
  assert.deepEqual(visited, []);
  accept = true;
  await active.context.switchStaff();
  assert.equal(drops, 0, "a failed, delayed or conflicted drop cannot block the lock");
  assert.deepEqual(writes.at(-1), ["api/hc/session.signout", true, "renewed"]);
  assert.deepEqual(visited, ["./enroll#expired", "./enroll#signed-out"]);
  for (const view of [active, other]) {
    assert.equal(view.doc.documentElement.hidden, true);
    assert.equal(view.doc.body.children.length, 0);
  }
  const restored = tab();
  restored.doc.cookie = "__Host-mcs_unlocked=two.other";
  restored.context.api = async () => ({authenticated: false, resident: true});
  await restored.context.verifySharedScreen();
  assert.equal(restored.doc.body.children.length, 0);
  assert.equal(restored.doc.cookie, "__Host-mcs_unlocked=two.other", "a stale page cannot lock the next user");
  // An update restart or a stalled reply is not a sign-out: stay hidden, keep the unlock value and ask again.
  const stalled = tab();
  stalled.doc.title = "合成 | まちそい";
  stalled.context.api = (_kind, _args, {signal}) => new Promise((_resolve, reject) => {
    signal.addEventListener("abort", () => reject(Error("session timeout")));
  });
  visited.length = 0;
  const verification = stalled.context.verifySharedScreen();
  assert.equal(stalled.doc.documentElement.hidden, true);
  const timeout = [...delays].find(([_fn, delay]) => delay === 10000);
  assert.ok(timeout, "a stalled shared screen check must have a deadline");
  timeout[0]();
  await verification;
  assert.equal(stalled.doc.cookie, "__Host-mcs_unlocked=one.proof", "no answer must not erase the unlock value");
  assert.equal(stalled.doc.documentElement.hidden, true);
  assert.equal(stalled.doc.body.children.length, 1);
  // Body (the patient content) stays hidden; only a note outside body, without any patient text, is shown.
  const waitRoot = stalled.doc.documentElement;
  assert.equal(waitRoot.classList.contains("connection-waiting"), true);
  const waitNote = waitRoot.children.find(node => node.className === "connection-wait");
  assert.ok(waitNote, "the waiting shared PC tells the operator what is happening");
  assert.match(content(waitNote), /サーバーとの接続を待っています。つながると自動で戻ります/);
  assert.match(content(waitNote), /事業所のネットワークを確認/);
  assert.doesNotMatch(content(waitNote), /合成/);
  assert.equal(stalled.doc.title, "接続を待っています | まちそい");
  assert.deepEqual(visited, []);
  assert.equal(delays.get(stalled.context.verifySharedScreen), 5000, "the hidden screen asks again by itself");
  stalled.context.api = async () => {throw Error("offline");};
  await stalled.context.verifySharedScreen();
  assert.equal(stalled.doc.cookie, "__Host-mcs_unlocked=one.proof");
  assert.equal(delays.get(stalled.context.verifySharedScreen), 5000);
  Object.assign(stalled.context.hc, {login: "shared", readOnly: false, staffAdmin: false, personalViewer: false, enabled: true});
  stalled.context.api = async () => ({...stalled.context.hc, login: "shared", read_only: false,
    staff_admin: false, personal_viewer: false, homecare: true, csrf: "after-restart"});
  await stalled.context.verifySharedScreen();
  assert.equal(stalled.doc.documentElement.hidden, false, "a valid login reappears after the restart");
  assert.equal(waitRoot.classList.contains("connection-waiting"), false);
  assert.equal(waitRoot.children.length, 0);
  assert.equal(stalled.doc.title, "合成 | まちそい");
  assert.equal(stalled.context.hc.csrf, "after-restart");
  assert.equal(delays.get(stalled.context.verifySharedScreen), 300000);
  // If the outage lasts past the shared-PC idle deadline, the browser lock cannot wait for the server:
  // the unlock value and the rendered patient document are discarded locally.
  const offlineExpired = tab();
  time += 300001;
  offlineExpired.context.api = async () => {throw Error("offline");};
  await offlineExpired.context.verifySharedScreen();
  assert.match(offlineExpired.doc.cookie, /Max-Age=0/);
  assert.equal(offlineExpired.doc.body.children.length, 0, "the previous member's document is discarded");
  assert.equal(offlineExpired.doc.documentElement.classList.contains("connection-waiting"), true);
  const lockedNote = offlineExpired.doc.documentElement.children.find(node => node.className === "connection-wait");
  assert.match(content(lockedNote), /画面をロックしました/);
  assert.match(content(lockedNote), /もう一度ログイン/);
  assert.doesNotMatch(content(lockedNote), /合成/);
  assert.equal(offlineExpired.doc.title, "画面をロックしました | まちそい");
  // Only the server's answer that the login ended erases the unlock value before that deadline.
  const ended = tab();
  ended.context.api = async () => {throw Error("offline");};
  await ended.context.verifySharedScreen();
  assert.equal(ended.doc.cookie, "__Host-mcs_unlocked=one.proof");
  assert.equal(ended.doc.documentElement.classList.contains("connection-waiting"), true);
  ended.context.api = async () => ({authenticated: false, resident: true});
  await ended.context.verifySharedScreen();
  assert.match(ended.doc.cookie, /Max-Age=0/);
  assert.equal(ended.doc.documentElement.classList.contains("connection-waiting"), false);
  assert.equal(ended.doc.documentElement.children.length, 0);
  assert.equal(ended.doc.body.children.length, 0);
  assert.deepEqual(visited, ["./enroll#expired"]);
  {
    // An expired screen hands its position (screen keys only, no free text) and its member to the sign-in page.
    const kept = tab();
    kept.context.location.hash = "#screen=patients&patient=12&station=合成の地名&scope=unit:3&patient=13";
    kept.context.api = async () => ({authenticated: false, resident: true});
    visited.length = 0;
    await kept.context.verifySharedScreen();
    assert.deepEqual(visited, ["./enroll#expired&back=" + encodeURIComponent("#screen=patients&patient=12&scope=unit%3A3") + "&staff=1"]);
    const left = tab();
    left.context.location.hash = "#screen=patients&patient=12";
    visited.length = 0;
    await left.context.switchStaff();
    assert.deepEqual(visited, ["./enroll#signed-out"], "a staff switch starts the next member from the first screen");
    visited.length = 0;
  }
  // The server answered, even without X-MCS-Session or with a reply that is not JSON: lock as before, after an
  // earlier unanswered check too. Only a proxy's 502/504 while the board is stopped, or the board's 503 while
  // its ledger is briefly unavailable, counts as no answer.
  const answers = [Object.assign(Error("refused"), {code: "login_not_allowed", status: 403}),
                   Object.assign(Error("not JSON"), {status: 200}), Object.assign(Error("not JSON"), {status: 500})];
  for (const answer of answers) {
    const refused = tab();
    visited.length = 0;
    for (const status of [502, 503]) {
      refused.context.api = async () => {throw Object.assign(Error("unavailable"), {status});};
      await refused.context.verifySharedScreen();
      assert.equal(refused.doc.cookie, "__Host-mcs_unlocked=one.proof", `a ${status} does not end the session`);
      assert.equal(delays.get(refused.context.verifySharedScreen), 5000);
      assert.deepEqual(visited, []);
    }
    refused.context.api = async () => {throw answer;};
    await refused.context.verifySharedScreen();
    assert.match(refused.doc.cookie, /Max-Age=0/, answer.message);
    assert.equal(refused.doc.body.children.length, 0, answer.message);
    assert.deepEqual(visited, ["./enroll#expired"], answer.message);
  }
  // api() marks an error the server answered with its status; a lost connection carries none.
  const savedFetch = sandbox.fetch;
  try {
    for (const [answer, status, code] of [
      [{ok: false, status: 403, headers: {get: () => null}, json: async () => ({error: "login_not_allowed"})}, 403, "login_not_allowed"],
      [{ok: true, status: 200, headers: {get: () => null}, json: async () => {throw new SyntaxError("not JSON");}}, 200, undefined],
      // A rejected read remains rejected even when the body is lost.
      ...[403, 409, 503].map(status => [{ok: false, status, headers: {get: () => null},
        json: async () => {throw new TypeError("network error");}}, status, "connection_failed"]),
      // A successful header without a complete body has no status, so a shared PC waits instead of locking.
      [{ok: true, status: 200, headers: {get: () => null}, json: async () => {throw new TypeError("network error");}}, undefined, "connection_failed"]]) {
      sandbox.fetch = async () => answer;
      const error = await vm.runInContext('api("session")', sandbox).then(() => null, failure => failure);
      assert.deepEqual([error?.status, error?.code], [status, code]);
    }
    sandbox.fetch = async () => ({ok: true, status: 200, headers: {get: () => null},
                                  json: async () => {throw new DOMException("aborted", "AbortError");}});
    const cut = await vm.runInContext('api("session")', sandbox).then(() => null, failure => failure);
    assert.deepEqual([cut?.name, cut?.status], ["AbortError", undefined], "a cancelled body is not an answer");
  } finally {sandbox.fetch = savedFetch;}

  // Slow replies may span several input bursts. Send only the last real input, with its age.
  for (const outcome of ["active", "hidden", "idle"]) {
    const slow = tab(), ages = [];
    let finish;
    slow.context.csrfPost = async (_route, body) => {
      ages.push(body.delay_ms);
      if (ages.length === 1) await new Promise(resolve => {finish = resolve;});
      return {ok: true, data: {idle_seconds: 300 - body.delay_ms / 1000}};
    };
    slow.events.pointerdown({isTrusted: true});
    time += 230000;
    if (outcome !== "idle") slow.events.keydown({isTrusted: true});
    time += 9000;
    if (outcome !== "idle") slow.events.click({isTrusted: true});
    if (outcome === "hidden") {
      slow.doc.hidden = true;
      slow.events.visibilitychange();
    }
    assert.deepEqual(ages, [0], "activity requests must not overlap");
    time += 6000;
    finish();
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(ages, outcome === "active" ? [0, 6000] : [0], outcome);
    assert.equal(delays.get(slow.context.verifySharedScreen), outcome === "active" ? 294000 : 55000);
  }
}
async function checkSignOutRecovery() {
  residentSession();
  const saved = {fetch: sandbox.fetch, reviewAction: sandbox.reviewAction,
    checkResidentSession: sandbox.checkResidentSession, closeResidentScreen: sandbox.closeResidentScreen};
  const button = document.createElement("button"), visits = [];
  let allow = 2;
  try {
    sandbox.reviewAction = async review => {visits.push(review.accept); return allow-- > 0;};
    sandbox.checkResidentSession = async () => {visits.push("checked"); return true;};
    sandbox.closeResidentScreen = reason => visits.push(reason);
    const signOut = () => sandbox.signOut({currentTarget: button});
    // A success-shaped reply alone must not lock or repeat an operation on a shared device.
    for (const data of [{ok: true}, {revoked: false}, null]) {
      visits.length = 0; allow = 2;
      sandbox.fetch = async () => {
        visits.push("sent");
        if (!data) throw new Error("offline");
        return {ok: true, status: 200, json: async () => data};
      };
      await signOut();
      assert.deepEqual(visits, ["ログアウト", "sent", "状態を確認", "checked", "ログアウト"]);
      assert.equal(button.disabled, false);
    }
    visits.length = 0; allow = 1;
    sandbox.fetch = async () => {visits.push("sent"); return {ok: true, status: 200, json: async () => ({revoked: true})};};
    await signOut();
    assert.deepEqual(visits, ["ログアウト", "sent", "signed-out"]);
  } finally {Object.assign(sandbox, saved);}
}
// An update restart: one band that waits and retries, a re-read once the server answers, and a reload offer for a newer build.
async function checkCancelledWorkspaceReads() {
  const {hc, connection} = vm.runInContext("({hc, connection})", sandbox);
  const previous = {...connection}, {resident, user} = hc;
  const {fetch, checkResidentSession, endResidentSession} = sandbox;
  const route = "api/hc/pharmacy/onsite-checks";
  const reply = (status, session) => ({status, headers: {get: key => key === "X-MCS-Session" ? session : null}});
  let ended = 0, checked = 0;
  try {
    Object.assign(hc, {resident: true, user: {staff_id: 1}});
    sandbox.endResidentSession = () => {ended++;};
    sandbox.checkResidentSession = async () => {checked++; return true;};
    for (const result of [new TypeError(), reply(502), reply(504), reply(403, "required"), reply(403, "refresh"), reply(200)]) {
      const controller = new AbortController();
      const lost = result.status === 200;
      Object.assign(connection, {lost, missedRead: lost, recovery: lost ? {} : null, timeouts: 1});
      const before = {...connection};
      // The response or error was already queued when the operator moved on.
      sandbox.fetch = async () => {if (result instanceof Error) throw result; return result;};
      const pending = sandbox.workspaceFetch(route, {signal: controller.signal});
      controller.abort();
      await assert.rejects(pending, {name: "AbortError"});
      assert.deepEqual({...connection}, before);
      assert.deepEqual([checked, ended], [0, 0]);
    }
    Object.assign(connection, {lost: false, missedRead: false, recovery: null, timeouts: 0});
    const deadline = new AbortController();
    sandbox.fetch = async () => {
      deadline.abort(Object.assign(new Error(), {name: "TimeoutError"}));
      throw deadline.signal.reason;
    };
    await assert.rejects(sandbox.workspaceFetch(route, {signal: deadline.signal}), {name: "TimeoutError"});
    assert.equal(connection.timeouts, 1);
    const old = new AbortController();
    let calls = 0;
    sandbox.fetch = async () => {calls++; return reply(403, "refresh");};
    sandbox.checkResidentSession = async () => {old.abort(); return true;};
    await assert.rejects(sandbox.workspaceFetch(route, {signal: old.signal}), {name: "AbortError"});
    assert.equal(calls, 1, "a completed renewal must not replay the old read");
    for (const status of [401, 403]) {
      sandbox.fetch = async () => reply(status);
      assert.equal((await sandbox.workspaceFetch(route)).status, status);
    }
    assert.equal(ended, 0);
    sandbox.fetch = async () => reply(403, "required");
    await sandbox.workspaceFetch(route);
    assert.equal(ended, 1);
    const write = new AbortController();
    const pending = sandbox.workspaceFetch("api/hc/pharmacy/onsite.save", {method: "POST", signal: write.signal});
    write.abort();
    assert.equal((await pending).status, 403);
    assert.equal(ended, 2, "a write response still belongs to its submitter");
  } finally {
    Object.assign(connection, previous);
    Object.assign(hc, {resident, user});
    Object.assign(sandbox, {fetch, checkResidentSession, endResidentSession});
  }
}
async function checkConnectionBand() {
  const run = code => vm.runInContext(code, sandbox);
  const saved = {fetch: sandbox.fetch, restoreScreenFromHash: sandbox.restoreScreenFromHash, readingSnapshot: sandbox.readingSnapshot,
    hasEditors: sandbox.hasEditors, leaveEditors: sandbox.leaveEditors, location: sandbox.location};
  const residentBefore = run("hc.resident"), mode = document.body.dataset.mode, rereads = [], reloads = [];
  const band = () => document.getElementById("connection-band");
  const session = build => async () => ({ok: true, status: 200, json: async () => ({authenticated: true, resident: false, build})});
  try {
    run("hc.resident = false; Object.assign(connection, {lost: false, missedRead: false, timer: null, build: null, newer: false, timeouts: 0})");
    timers.splice(0);
    document.body.dataset.mode = "patients";
    band().hidden = true;
    sandbox.restoreScreenFromHash = async () => {rereads.push("screen");};
    sandbox.readingSnapshot = () => false;
    sandbox.hasEditors = () => false;
    sandbox.location = {reload: () => reloads.push("reload")};
    sandbox.fetch = session("b1");
    await run('api("session")');
    assert.equal(band().hidden, true, "a healthy connection shows no band");
    sandbox.fetch = async () => {throw Object.assign(new Error("synthetic timeout"), {name: "TimeoutError"});};
    await assert.rejects(run('api("timeline")'), error => error?.name === "TimeoutError");
    assert.equal(band().hidden, true, "one bounded read timeout is not a stopped server");
    await assert.rejects(run("generationProbe()"), /generation_unavailable/);
    assert.equal(band().hidden, false, "repeated timeouts mean the connection is waiting");
    assert.match(content(band()), /接続を待っています/);
    run("Object.assign(connection, {lost: false, missedRead: false, timer: null, build: null, newer: false, timeouts: 0})");
    timers.splice(0);
    band().hidden = true;
    sandbox.fetch = async () => {throw new TypeError("Failed to fetch");};
    await assert.rejects(run('api("timeline")'));
    await assert.rejects(run('api("counts")'));
    assert.equal(band().hidden, false);
    assert.match(content(band()), /接続を待っています/);
    assert.deepEqual(buttonTexts(band()), ["今すぐ再試行"]);
    assert.equal(timers.length, 1, "one retry timer for any number of failed reads");
    await runTimers();
    assert.equal(timers.length, 1, "still away: try again later");
    sandbox.fetch = session("b1");
    await runTimers();
    assert.deepEqual(rereads, []);
    await runTimers();
    assert.deepEqual(rereads, ["screen"], "the failed reads are repeated once the server answers");
    assert.equal(band().hidden, true);
    // An offline browser is named, and the operator can ask at once instead of waiting for the timer.
    const savedNavigator = sandbox.navigator;
    try {
      sandbox.navigator = {onLine: false};
      sandbox.fetch = async () => {throw new TypeError("Failed to fetch");};
      await assert.rejects(run('api("timeline")'));
      assert.match(content(band()), /この端末がオフラインです。電波やWi-Fiを確認してください/);
      const retry = band().children.find(child => child.tagName === "button");
      assert.equal(retry.textContent, "今すぐ再試行");
      const attempt = retry.onclick();
      assert.equal(retry.disabled, true, "one retry at a time");
      await attempt;
      assert.match(content(band()), /オフライン/, "still away: the band stays and offers the retry again");
      sandbox.navigator = {onLine: true};
      sandbox.fetch = session("b1");
      await band().children.find(child => child.tagName === "button").onclick();
      await runTimers();
      assert.equal(band().hidden, true, "a retry that reaches the server needs no timer");
      assert.deepEqual(rereads, ["screen", "screen"]);
      rereads.splice(1);
    } finally {
      if (savedNavigator) sandbox.navigator = savedNavigator; else delete sandbox.navigator;
    }
    // An open entry is never re-read behind the operator's back.
    sandbox.hasEditors = () => true;
    sandbox.fetch = async () => {throw new TypeError("Failed to fetch");};
    await assert.rejects(run('api("timeline")'));
    sandbox.fetch = session("b1");
    await runTimers();
    await runTimers();
    assert.deepEqual(rereads, ["screen"]);
    assert.match(content(band()), /接続が戻りました。入力中の内容はそのまま残しています。/);
    assert.deepEqual(buttonTexts(band()), ["もう一度読み込む"]);
    const prior = run("connection.recovery");
    await run('api("counts")');
    assert.equal(band().hidden, false, "background success is not a screen refresh");
    run("connectionFailed(true); connectionRestored()");
    run("screenReadSucceeded")(prior);
    await runTimers();
    assert.equal(band().hidden, false, "a late render cannot dismiss a later outage");
    const form = new Element("form"), review = sandbox.reviewAction;
    document.body.append(form);
    run("trackEditor")(form, true, "合成");
    try {
      let asked = false;
      sandbox.reviewAction = async () => {asked = true; run("connectionFailed(true)"); return true;};
      await band().querySelector("button").onclick();
      assert.ok(asked);
      assert.ok(run("changedEditors").has(form), "a disconnect during confirmation must retain draft protection");
      assert.deepEqual(rereads, ["screen"]);
    } finally {
      sandbox.reviewAction = review;
      run("trackEditor")(form, false);
      form.remove();
    }
    run("connectionRestored()");
    await runTimers();
    run("screenReadSucceeded(connection.recovery)");
    assert.equal(band().hidden, true);
    run("connectionFailed(true); connectionRestored(); screenReadSucceeded(connection.recovery)");
    await runTimers();
    assert.equal(band().hidden, true, "deferred recovery must not resurrect the notice");
    assert.deepEqual(rereads, ["screen"], "the editor was not reloaded");
    sandbox.hasEditors = () => false;
    sandbox.readingSnapshot = () => true;
    run("connectionFailed(true); connectionRestored()");
    await runTimers();
    assert.match(content(band()), /接続が戻りました/);
    assert.doesNotMatch(content(band()), /入力中/, "reading a post is not editing it");
    const hc = run("hc"), state = run("state");
    const before = [hc.mode, hc.patientView, state.panel, state.query];
    try {
      [hc.mode, hc.patientView, state.panel, state.query] = ["patients", "mcs", "", ""];
      await band().querySelector("button").onclick();
      assert.deepEqual(rereads, ["screen", "screen"]);
      assert.equal(band().hidden, false, "resolving navigation without drawing the patient timeline is not recovery");
    } finally {[hc.mode, hc.patientView, state.panel, state.query] = before;}
    run("screenReadSucceeded(connection.recovery)");
    assert.equal(band().hidden, true, "rendering the current patient timeline finishes recovery");
    // A newer build only offers a reload, through the unsaved-input guard.
    sandbox.fetch = session("b2");
    await run('api("session")');
    assert.match(content(band()), /新しい版に更新されました。「再読み込み」を押すと/);
    assert.deepEqual(buttonTexts(band()), ["再読み込み"]);
    assert.deepEqual(reloads, [], "never reload by itself");
    let guarded = 0;
    sandbox.leaveEditors = async (_root, proceed, options) => {guarded++; assert.equal(options.reloading, true); return proceed();};
    await band().children.find(child => child.tagName === "button").onclick();
    assert.equal(guarded, 1);
    assert.deepEqual(reloads, ["reload"]);
    sandbox.fetch = async () => {throw new TypeError("Failed to fetch");};
    await assert.rejects(run('api("timeline")'));
    assert.match(content(band()), /新しい版/, "the reload offer stays while the server is away again");
  } finally {
    Object.assign(sandbox, saved);
    run(`hc.resident = ${residentBefore}; Object.assign(connection, {recovery: null, lost: false, missedRead: false, timer: null, build: null, newer: false, timeouts: 0})`);
    timers.splice(0);
    document.body.dataset.mode = mode;
    band().hidden = true;
  }
}

module.exports = [
  direct(checkWriteDestinations),
  direct(checkResidentExpiry),
  direct(checkClosedStartup),
  direct(checkFirstSnapshotProbe),
  direct(checkResidentRenewal),
  direct(checkSharedWorkstation),
  direct(checkSignOutRecovery),
  direct(checkCancelledWorkspaceReads),
  direct(checkConnectionBand),
];
