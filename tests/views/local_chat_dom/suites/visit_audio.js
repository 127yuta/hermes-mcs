"use strict";
// Visit recording (#1421): the microphone opens only when the server says the visit may be recorded, one tap opens it
// once, and every way a recording ends (stop, a closed row, a lost microphone, leaving the page, a refused piece)
// closes it, tells the Mac why, and says in the band fixed to the screen what reached the board. A piece without an
// answer is sent again, holding at most 10 seconds. The consent form preselects nothing a person did not choose.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {document, listeners, sandbox, content, find, findAll, button, pharmacyLoaded, settle, realApi, reply, withoutTags} = require("../runtime");
const {collected} = require("../registry");
const {visitParts} = require("./visit_parts");

const run = code => vm.runInContext(code, sandbox);
const VISIT = {visit_id: 41, patient_id: 7, visit_date: "2026-12-24", start_time: "10:00", kind: "visit", status: "planned"};
const PATIENT = {patient_id: 7, name: "合成 花子"};
const status = (extra = {}) => ({visit_id: 41, patient_id: 7, visit_version: 3, consent_id: 9, recording_enabled: true,
  blocked: null, can_start: true, live: null, segments: [], piece_max_samples: 16000, sample_rate: 16000, idle_seconds: 15,
  hold_pieces: 10, ...extra});
// The band fixed to the screen: one per page, so each check reads what it says now.
const band = () => run("audioBand()").node;
const KEYS = ["AudioContext", "AudioWorkletNode", "isSecureContext", "URL", "btoa", "setInterval", "clearInterval",
  "navigator", "api", "hcPost", "reviewAction", "audioNow", "visitTranscriptStop", "AbortController", "setTimeout", "clearTimeout"];

// A check may replace its microphone several times. Keep each browser so tracks granted after setup are included.
async function withAudio(check, {stop = false} = {}) {
  const hc = run("hc"), parts = visitParts(), browsers = [], errors = [];
  const recorder = (visit = VISIT) => parts.keep(sandbox.visitRecorder(visit, PATIENT));
  const browser = (...args) => {
    const made = fakeBrowser(...args);
    browsers.push(made);
    return made;
  };
  const owns = owner => owner && browsers.some(made => made.contexts.includes(owner.prep?.context));
  const saved = {parts, recorder, browser, cleanup: null, release: null, statusReads: [], watches: [...run("audioWatches")],
    values: Object.fromEntries(KEYS.filter(key => key in sandbox).map(key => [key, sandbox[key]])),
    baseURI: document.baseURI, visibility: document.visibilityState, notice: hc.notice, page: hc.page};
  try {
    // Only advance this visit's clock. Earlier screens may still have real reconnect work queued.
    saved.clock = audioTimers();
    await check(saved);
    // Checks that intentionally finish while recording use the button only on success.
    const owner = stop && run("audioOwner");
    if (owner?.audioId && owns(owner)) {
      await button(band(), "録音を止める").onclick();
      await settle();
    }
  } catch (error) {errors.push(error);}
  // A normal stop clears the handler. Report a missed stop before interrupting only our own live tracks.
  const endings = [];
  const missedStop = () => {
    if (!errors.length) errors.push(new Error("the recording must finish before leaving the check"));
  };
  const interrupt = async track => {
    try {await track.onended();} catch (error) {errors.push(error);}
  };
  // A permission requested elsewhere can be granted through the browser installed by this check.
  const owner = run("audioOwner");
  for (const track of browsers.flatMap(made => made.tracks)) {
    if (!track.onended || (owner && !owns(owner))) continue;
    missedStop();
    if (!track.stopped) endings.push(interrupt(track));
  }
  // End a deliberately pending permission or reply only if the owner is still ours.
  try {
    if (endings.length) await settle();
    if (saved.release && owns(run("audioOwner"))) {
      missedStop();
      await saved.release();
    }
    if (endings.length) await Promise.all(endings);
  } catch (error) {errors.push(error);}
  try {saved.cleanup?.();} catch (error) {errors.push(error);}
  try {restore(saved);} catch (error) {errors.push(error);}
  if (errors.length > 1) throw new AggregateError(errors, errors.map(error => error?.message || String(error)).join("\n"));
  if (errors.length) throw errors[0];
}
function restore(saved) {
  for (const key of KEYS) {
    if (key in saved.values) sandbox[key] = saved.values[key]; else delete sandbox[key];
  }
  document.baseURI = saved.baseURI; document.visibilityState = saved.visibility;
  const hc = run("hc");
  hc.page?.querySelector(".hc-notice")?.remove();
  Object.assign(hc, {notice: saved.notice, page: saved.page});
  saved.parts.close();
  assert.equal(run("audioOwner"), null, "the recording must finish before leaving the check");
  assert.deepEqual([...run("audioWatches")], saved.watches);
  // The page turns a rejected status read into a missing status. Compare outside that catch.
  for (const read of saved.statusReads) assert.deepEqual(read, ["hc/audio-status", {visit: 41}]);
}
// A browser with a microphone. Everything the page does to it is written to log.
function fakeBrowser(log, {deny = false, onPrompt = null} = {}) {
  const made = {tracks: [], contexts: [], nodes: [], clocks: []};
  class AudioContext {
    constructor() {made.contexts.push(this); log.push("context");}
    async resume() {}
    async close() {this.closed = true; log.push("context.close");}
    get audioWorklet() {return {addModule: async url => {log.push(`module ${url}`);}};}
    createMediaStreamSource() {return {connect() {}};}
  }
  class AudioWorkletNode {
    constructor(_context, name, options) {this.name = name; this.options = options; this.port = {onmessage: null}; made.nodes.push(this);}
  }
  const getUserMedia = async () => {
    log.push("getUserMedia");
    onPrompt?.();
    if (deny) throw new Error("NotAllowedError");
    const track = {stop() {this.stopped = true; log.push("track.stop");}};
    made.tracks.push(track);
    return {getTracks: () => [track], getAudioTracks: () => [track]};
  };
  Object.assign(sandbox, {AudioContext, AudioWorkletNode, isSecureContext: true, URL,
    btoa: text => Buffer.from(text, "binary").toString("base64"),
    setInterval: step => {made.clocks.push(step); return made.clocks.length;}, clearInterval: () => {},
    navigator: {mediaDevices: {getUserMedia}}});
  document.baseURI = "https://board.invalid/";
  return made;
}
// The board seals a complete recording and marks an interrupted one with a gap.
function fakeBoard(saved, posts, {piece = null} = {}) {
  sandbox.api = async (path, query) => {
    saved.statusReads.push([path, {...query}]);
    if (path !== "hc/audio-status") throw new Error(`unexpected ${path}`);
    return status();
  };
  sandbox.hcPost = async (op, body) => {
    posts.push({op, body: {...body}});
    if (op === "audio.start") return {segment: {audio_id: 5, visit_id: body.visit, patient_id: PATIENT.patient_id,
      state: "recording", samples: 0, next_seq: 0}};
    if (op === "audio.piece") {
      if (piece) piece(body);
      return {audio_id: 5, next_seq: body.seq + 1};
    }
    if (op === "audio.stop") {
      const gap = body.reason === "interrupted";
      return {segment: {audio_id: 5, state: gap ? "interrupted" : "sealed", has_gap: gap,
        samples: (body.last_seq + 1) * 16000}};
    }
    return {};
  };
}
const second = () => run("new Int16Array(16000)");
const opened = async box => {await button(box, "録音を始める").onclick(); await settle();};

async function checkRecorderWaitsForTheServer() {
  await withAudio(async saved => {
    const log = [], posts = [];
    saved.browser(log);
    sandbox.hcPost = async op => {posts.push(op); return {};};
    for (const blocked of ["no_consent", "refused", "disabled", "visit_closed", "not_today"]) {
      sandbox.api = async () => status({blocked, can_start: false});
      const box = saved.recorder();
      await settle();
      assert.equal(box.hidden, true, `${blocked}: nothing is offered`);
      assert.equal(find(box, node => node.tagName === "button"), null, blocked);
    }
    // A recording made before the consent ended stays visible while it is kept, with nothing to start.
    sandbox.api = async () => status({blocked: "no_consent", can_start: false,
      segments: [{audio_id: 3, state: "sealed", seconds: 61, has_gap: true}]});
    const kept = saved.recorder();
    await settle();
    assert.equal(kept.hidden, false);
    assert.match(content(kept), /この訪問の録音 01:01（届いていない区間があります）/);
    assert.equal(find(kept, node => node.tagName === "button"), null);
    // Deleted sound is called gone only once its file is removed; until then it is waiting.
    for (const [purged, text] of [[null, /音声の削除待ちです。/], [1700, /録音は消しました。/]]) {
      sandbox.api = async () => status({blocked: "no_consent", can_start: false,
        segments: [{audio_id: 3, state: "deleted", seconds: 0, has_gap: false, purged_at: purged}]});
      const gone = saved.recorder();
      await settle();
      assert.match(content(gone), text);
      if (!purged) assert.doesNotMatch(content(gone), /消しました/);
    }
    // A visit open to recording that cannot start now says why in one line, with no start.
    for (const [extra, text] of [[{blocked: "transcription_not_ready"}, /会話を文字にする準備ができていない/],
      [{caller_blocked: "not_assigned"}, /この訪問は担当の職員だけが録音できます。/],
      [{caller_blocked: "unassigned"}, /担当の職員が決まっていない訪問は録音できません。/]]) {
      sandbox.api = async () => status({can_start: false, ...extra});
      const shown = saved.recorder();
      await settle();
      assert.match(content(shown), text);
      assert.equal(button(shown, "録音を始める"), null);
    }
    sandbox.api = async () => {throw new TypeError("Failed to fetch");};
    const unread = saved.recorder();
    await settle();
    assert.equal(unread.hidden, false, "an unread state can be retried in place");
    assert.match(content(unread), /録音の状態を読み込めませんでした/);
    assert.equal(button(unread, "録音を始める"), null);
    assert.equal(button(unread, "今回は録音しない"), null);
    sandbox.api = async () => status({blocked: "no_consent", can_start: false});
    await button(unread, "もう一度読み込む").onclick();
    assert.equal(unread.hidden, true, "a confirmed exclusion still hides the recorder");
    assert.deepEqual(log, [], "the microphone is never asked for");
    assert.deepEqual(posts, []);
  });
}

async function checkMeetingRecorderReadsAgain() {
  await withAudio(async saved => {
    const log = [], reads = [];
    saved.browser(log);
    const meeting = {meeting_id: 12, patient_id: 7, kind: "conference", meeting_date: VISIT.visit_date};
    const live = {audio_id: 8, seconds: 2, state: "recording"};
    sandbox.api = async (path, query) => {
      reads.push([path, {...query}]);
      if (reads.length === 1) throw new TypeError("Failed to fetch");
      return status({meeting_id: 12, meeting_version: 3, segments: [live],
        can_start: reads.length > 2, live: reads.length === 2 ? live : null});
    };
    const box = saved.parts.keep(sandbox.meetingRecorder(meeting, PATIENT));
    await settle();
    const retry = button(box, "もう一度読み込む");
    await Promise.all([retry.onclick(), retry.onclick()]);
    assert.match(content(box), /別の端末でこのカンファレンスを録音しています/);
    assert.equal(button(box, "ここから録音を始める"), null);
    assert.equal(button(box, "今回は録音しない"), null);
    const refresh = button(box, "録音の状態を更新する");
    live.state = "sealed";
    await Promise.all([refresh.onclick(), refresh.onclick()]);
    assert.doesNotMatch(content(box), /別の端末|読み込めませんでした/);
    assert.ok(button(box, "ここから録音を始める"));
    assert.deepEqual(reads, Array(3).fill(["hc/audio-status", {meeting: 12}]));
    assert.deepEqual(log, [], "rechecking never opens the microphone");
  });
}

async function checkRecorderPermissionDenied() {
  await withAudio(async saved => {
    const log = [], posts = [];
    saved.browser(log, {deny: true});
    fakeBoard(saved, posts);
    const box = saved.recorder();
    await settle();
    await opened(box);
    assert.deepEqual(log, ["context", "getUserMedia", "context.close"]);
    assert.deepEqual(posts, [], "no recording starts without a microphone");
    assert.match(content(box), /マイクを使えませんでした。訪問のメモは手入力で書けます。/);
    assert.ok(button(box, "録音を始める"), "the person can try again");
  });
}

async function checkRecorderStartRefused() {
  await withAudio(async saved => {
    const log = [], posts = [];
    const made = saved.browser(log);
    fakeBoard(saved, posts);
    const answer = sandbox.hcPost;
    sandbox.hcPost = async (op, body) => {
      if (op === "audio.start") {
        posts.push({op});
        throw Object.assign(new Error(run("HC_ERRORS.audio_not_allowed")), {code: "audio_not_allowed"});
      }
      return answer(op, body);
    };
    // The consent ended while the permission prompt was open: the microphone closes and nothing is recorded.
    const box = saved.recorder();
    await settle();
    await opened(box);
    assert.deepEqual(posts.map(post => post.op), ["audio.start"]);
    assert.equal(made.tracks[0].stopped, true);
    assert.equal(made.contexts[0].closed, true);
    assert.equal(box.classList.contains("is-recording"), false);
    assert.match(content(box), /この訪問はいま録音できません/);
  });
}

async function checkRecorderStartLostToAnotherDevice(statusLost = false) {
  await withAudio(async saved => {
    const made = saved.browser([]), posts = [];
    const active = {audio_id: 7, state: "recording", seconds: 2};
    let latest = status();
    sandbox.api = async () => latest;
    sandbox.hcPost = async op => {
      posts.push(op);
      latest = statusLost ? null : status({can_start: false, live: active, segments: [active]});
      throw Object.assign(new Error(run("HC_ERRORS.audio_not_allowed")), {code: "audio_not_allowed"});
    };
    const box = saved.recorder();
    await settle();
    await opened(box);
    assert.ok(made.tracks[0].stopped);
    assert.match(content(box), statusLost ? /録音の状態を読み込めませんでした/ : /別の端末でこの訪問を録音しています/);
    assert.equal(button(box, "ここから録音を始める"), null);
    latest = status({segments: [{...active, state: "sealed"}]});
    await button(box, statusLost ? "もう一度読み込む" : "録音の状態を更新する").onclick();
    assert.ok(button(box, "ここから録音を始める"));
    assert.doesNotMatch(content(box), /別の端末|この訪問はいま録音できません/);
    assert.deepEqual(posts, ["audio.start"]);
  });
}

async function checkRecorderStartReadsAgainAndWatchesTheScreen() {
  await withAudio(async saved => {
    const log = [], posts = [];
    let made = saved.browser(log);
    fakeBoard(saved, posts);
    // The row was drawn when a start was possible; by the tap the consent was taken back: no microphone.
    let reads = 0;
    sandbox.api = async () => (++reads === 1 ? status() : status({blocked: "no_consent", can_start: false}));
    const box = saved.recorder();
    await settle();
    await opened(box);
    assert.deepEqual(log, ["context", "context.close"], "the state is read again before the microphone");
    assert.deepEqual(posts, []);
    // The page goes out of sight while the permission prompt is open: the microphone closes, nothing starts.
    log.length = 0;
    made = saved.browser(log, {onPrompt: () => {document.visibilityState = "hidden";}});
    fakeBoard(saved, posts);
    const hidden = saved.recorder();
    await settle();
    await opened(hidden);
    document.visibilityState = "visible";
    assert.equal(made.tracks[0].stopped, true);
    assert.equal(made.contexts[0].closed, true);
    assert.deepEqual(posts, [], "a hidden page never starts a recording");
    // The start names the visit and consent this screen showed (a browser whose prompt hides nothing).
    saved.browser(log);
    const shown = saved.recorder();
    await settle();
    await opened(shown);
    assert.deepEqual(posts.map(post => [post.op, post.body.expected_visit_version, post.body.consent_id]),
      [["audio.start", 3, 9]]);
  }, {stop: true});
}

async function checkRecorderSendsAndStops() {
  await withAudio(async saved => {
    const log = [], posts = [];
    const made = saved.browser(log);
    fakeBoard(saved, posts);
    const box = saved.recorder();
    await settle();
    const start = button(box, "録音を始める");
    await Promise.all([start.onclick(), start.onclick()]);
    await settle();
    assert.equal(log.filter(entry => entry === "getUserMedia").length, 1, "a second tap opens nothing more");
    assert.deepEqual(posts.map(post => post.op), ["audio.start"]);
    assert.ok(log.includes("module https://board.invalid/visit_audio.js"));
    assert.equal(made.nodes[0].name, "visit-audio-pcm");
    assert.equal(made.nodes[0].options.processorOptions.target, 16000);
    assert.equal(box.classList.contains("is-recording"), true);
    // The clock and the stop button sit in the band fixed to the screen; the clock is not a live region.
    assert.equal(band().hidden, false);
    assert.match(content(band()), /会話を録音中/);
    const clock = find(band(), node => node.className === "visit-audio-clock");
    assert.equal(clock.textContent, "00:00");
    assert.equal(clock.role, undefined, "the clock is never announced every second");
    assert.equal(button(box, "録音を止める"), null);
    assert.match(content(box), /画面の下の帯で止められます/);
    made.nodes[0].port.onmessage({data: second()});
    await settle();
    made.nodes[0].port.onmessage({data: run("new Int16Array(8000)")});
    // The redraw after stopping still sees the segment as recording (the stop is not visible yet): it is ours.
    const segment = {audio_id: 5, state: "recording", seconds: 1};
    sandbox.api = async () => status({can_start: false, live: segment, segments: [segment]});
    const answer = sandbox.hcPost;
    let release;
    sandbox.hcPost = async (op, body) => {
      const response = await answer(op, body);
      await new Promise(resolve => {release = resolve;});
      return response;
    };
    const stop = button(band(), "録音を止める");
    const stopped = Promise.all([stop.onclick(), stop.onclick()]);
    await settle();
    assert.equal(made.tracks[0].stopped, true, "release the microphone immediately");
    assert.match(content(band()), /マイクを切りました。Macに録音を保存できたか確認しています/);
    assert.equal(band().classList.contains("is-recording"), false);
    for (const op of ["audio.piece", "audio.stop"]) {
      assert.equal(posts.at(-1).op, op);
      assert.ok(sandbox.hasEditors(box), "the visit cannot finish while " + op + " is pending");
      assert.equal(box.getAttribute("aria-busy"), "true");
      release();
      await settle();
    }
    await stopped;
    await settle();
    assert.equal(sandbox.hasEditors(box), false);
    assert.equal(box.getAttribute("aria-busy"), null);
    assert.doesNotMatch(content(box), /別の端末/);
    assert.match(content(box), /録音の停止がまだ反映されていません/);
    assert.equal(button(box, "ここから録音を始める"), null);
    sandbox.api = async () => status({segments: [{...segment, state: "sealed"}]});
    await button(box, "録音の状態を更新する").onclick();
    assert.ok(button(box, "ここから録音を始める"));
    assert.doesNotMatch(content(box), /まだ反映されていません/);
    assert.deepEqual(posts.map(post => post.op), ["audio.start", "audio.piece", "audio.piece", "audio.stop"]);
    assert.deepEqual(posts.slice(1, 3).map(post => [post.body.seq, Buffer.from(post.body.pcm, "base64").length]),
      [[0, 32000], [1, 16000]], "the last half second is sent before stopping");
    assert.deepEqual([posts[3].body.last_seq, posts[3].body.reason], [1, "stopped"]);
    assert.equal(made.tracks[0].stopped, true);
    assert.equal(made.contexts[0].closed, true);
    assert.equal(box.classList.contains("is-recording"), false);
    assert.match(content(band()), /録音を止めました。Macに録音を保存しました。訪問記録の保存は別です。/);
  });
}

async function checkVisitCompletionWaitsForRecorder() {
  await withAudio(async saved => {
    const hc = run("hc"), before = {...hc}, host = document.createElement("div");
    document.body.append(host);
    saved.cleanup = () => {host.remove(); Object.assign(hc, before);};
    Object.assign(hc, {enabled: true, readOnly: false, actor: 1, scope: "all",
      staff: [{staff_id: 1, name: "合成 職員", active: true, qualifications: []}],
      meta: {modules: [], visit_kinds: {visit: "合成訪問"}, write_level: "clinical_confirm"}});
    const posts = [], reviews = [];
    saved.browser([]);
    fakeBoard(saved, posts);
    const answer = sandbox.hcPost;
    let release;
    sandbox.hcPost = async (op, body) => {
      const receipt = await answer(op, body);
      await new Promise(resolve => {release = resolve;});
      return receipt;
    };
    sandbox.reviewAction = async review => {reviews.push(review.title); return false;};
    const row = {...VISIT, staff_id: 1, version: 3};
    const box = saved.recorder(row);
    host.append(box, sandbox.visitRunCompletion(row, host, () => {}, null, () => true, () => {}, () => {}));
    const form = button(host, "実施として記録").closest("form");
    form.querySelector('[name="staff_id"]').value = "1";
    const complete = () => form.onsubmit({preventDefault() {}});
    await settle();
    const start = opened(box);
    await settle();
    const same = saved.recorder(row);
    assert.equal(same.recordingState(), "starting");
    await complete();
    assert.match(content(form), /録音の準備が終わるまで/);
    release();
    await start;
    assert.equal(same.recordingState(), "recording");
    assert.equal(sandbox.audioRecordingState(42), null);
    assert.equal(sandbox.audioRecordingState(row.visit_id, true), null);
    await complete();
    assert.match(content(form), /画面の下の帯で録音を止めて/);
    const stopped = button(band(), "録音を止める").onclick();
    await settle();
    await complete();
    assert.match(content(form), /Macに録音を保存できたか確認しています。確認が終わったら、もう一度「実施として記録」/);
    assert.doesNotMatch(content(band()), /会話を録音中/);
    assert.deepEqual(reviews, []);
    release();
    await stopped;
    await complete();
    assert.deepEqual(reviews, ["訪問を実施として記録しますか？"]);
    assert.deepEqual(posts.map(post => post.op), ["audio.start", "audio.stop"]);
  });
}

async function checkReopenedVisitWaitsForRecorder() {
  await withAudio(async saved => {
    const hc = run("hc"), before = {...hc}, host = document.createElement("div");
    document.body.append(host);
    saved.cleanup = () => {host.remove(); Object.assign(hc, before);};
    Object.assign(hc, {enabled: true, readOnly: false, actor: 1, scope: "all", mode: "visits",
      staff: [{staff_id: 1, name: "合成 職員", active: true, qualifications: []}],
      meta: {modules: [], visit_kinds: {visit: "合成訪問"}, write_level: "clinical_confirm"}});
    const posts = [], reviews = [], made = saved.browser([]);
    fakeBoard(saved, posts);
    const active = {audio_id: 5, state: "recording", seconds: 1};
    let latest = status(), release;
    const answer = sandbox.hcPost;
    sandbox.api = withoutTags(async path => path === "hc/audio-status" ? latest : {recordings: []});
    sandbox.hcPost = async (op, body) => {
      const receipt = await answer(op, body);
      if (op === "audio.start") latest = status({can_start: false, live: active, segments: [active]});
      else await new Promise(resolve => {release = resolve;});
      return receipt;
    };
    sandbox.reviewAction = async review => {
      reviews.push(review.accept);
      return review.accept === "結果を待たずに閉じる";
    };
    const start = sandbox.visitRunButton({...VISIT, staff_id: 1, version: 3}, () => {}, PATIENT);
    host.append(start);
    const open = async () => {
      await start.onclick();
      await settle();
      return saved.parts.keep(host.querySelector(".visit-run"));
    };
    const first = await open();
    await opened(first);
    made.nodes[0].port.onmessage({data: run("new Int16Array(3200)")});
    const stopped = button(band(), "録音を止める").onclick();
    await settle();
    await first.closeRun();
    assert.equal(first.isConnected, false);
    const reopened = await open();
    const box = reopened.querySelector(".visit-audio");
    button(reopened, "訪問中へ").onclick();
    button(reopened, "訪問を終える").onclick();
    const form = button(reopened, "実施として記録").closest("form");
    form.querySelector('[name="staff_id"]').value = "1";
    const complete = () => form.onsubmit({preventDefault() {}});
    for (const op of ["audio.piece", "audio.stop"]) {
      assert.equal(posts.at(-1).op, op);
      assert.equal(box.recordingState(), "stopping");
      assert.doesNotMatch(content(box), /別の端末/);
      await complete();
      assert.match(content(form), /Macに録音を保存できたか確認しています。確認が終わったら、もう一度「実施として記録」/);
      assert.deepEqual(reviews, ["結果を待たずに閉じる"]);
      release();
      await settle();
    }
    await stopped;
    assert.equal(box.recordingState(), null);
    assert.match(content(box), /録音の停止がまだ反映されていません/);
    assert.doesNotMatch(content(box), /別の端末/);
    await complete();
    assert.deepEqual(reviews, ["結果を待たずに閉じる", "実施として記録"]);
    assert.deepEqual(posts.map(post => post.op), ["audio.start", "audio.piece", "audio.stop"]);
  });
}

async function checkRecorderClosedRowStopsAsAPersonWould() {
  await withAudio(async saved => {
    const log = [], posts = [];
    const made = saved.browser(log);
    fakeBoard(saved, posts);
    const table = document.createElement("tbody");
    saved.cleanup = () => {table.remove();};
    // The recorder sits in a real visit row of the list; closing the row only hides it.
    const box = saved.recorder();
    table.append(run("expandRow")(["合成の訪問"], () => box, 1));
    document.body.append(table);
    const [row, formRow] = table.children;
    row.onclick({target: row});
    await settle();
    assert.equal(run("audioShown")(box), true);
    await opened(box);
    made.nodes[0].port.onmessage({data: run("new Int16Array(4000)")});
    // The visit row closes: what was recorded is sent, then it stops as "closed".
    row.onclick({target: row});
    assert.equal(formRow.hidden, true);
    assert.equal(box.isConnected, true, "the row is hidden, not removed");
    assert.equal(run("audioShown")(box), false);
    // Closing the row stops it there and then; no tick of the clock is needed (a quick close and reopen is not missed).
    row.onclick({target: row});
    await settle();
    assert.deepEqual(posts.map(post => post.op), ["audio.start", "audio.piece", "audio.stop"]);
    assert.deepEqual([posts[2].body.last_seq, posts[2].body.reason], [0, "closed"]);
    assert.equal(made.tracks[0].stopped, true);
    assert.match(content(band()), /訪問の画面を閉じたので、録音を止めました。/);
  });
}

async function checkRecorderStartGoesOnWhileShown() {
  await withAudio(async saved => {
    const log = [], posts = [];
    let made = null;
    // The start's watch ticks while the permission prompt is open; the part stays in view, so the start goes on.
    made = saved.browser(log, {onPrompt: () => {for (const tick of made.clocks) tick();}});
    fakeBoard(saved, posts);
    const box = saved.recorder();
    await settle();
    await opened(box);
    assert.ok(made.clocks.length >= 1, "the start watched the screen");
    assert.deepEqual(posts.map(post => post.op), ["audio.start"]);
    assert.equal(box.classList.contains("is-recording"), true);
    assert.equal(made.tracks[0].stopped, undefined);
    await button(band(), "録音を止める").onclick();
    await settle();
  });
}

async function checkRecorderFailedHandoffReleasesMicrophone() {
  await withAudio(async saved => {
    for (const fault of ["missing", "invalid", "closed", "setup"]) {
      const made = saved.browser([]), posts = [];
      fakeBoard(saved, posts);
      const post = sandbox.hcPost;
      sandbox.hcPost = async (op, body) => {
        if (op === "audio.start") {
          if (fault === "missing") return {};
          if (fault === "invalid") return {segment: {audio_id: 0, state: "recording"}};
          if (fault === "closed") return {segment: {audio_id: 5, state: "sealed"}};
        }
        return post(op, body);
      };
      if (fault === "setup") {
        const grant = sandbox.navigator.mediaDevices.getUserMedia;
        sandbox.navigator.mediaDevices.getUserMedia = async () => ({...await grant(),
          getAudioTracks() {throw new Error("合成の失敗");}});
      }
      const box = saved.recorder();
      await settle();
      await opened(box);
      assert.equal(made.tracks[0].stopped, true, fault);
      assert.equal(made.contexts[0].closed, true, fault);
      assert.equal(run("audioOwner"), null, fault);
      assert.equal(run("audioWatches.size"), 0, fault);
      if (fault === "setup") assert.equal(posts.at(-1).body.reason, "interrupted");
      assert.ok(button(box, "録音を始める"), fault);
    }
  });
}

// In the browser a rejected request resumes before the next timer runs, even at the same deadline.
function audioTimers() {
  const pending = new Set();
  let now = 0;
  sandbox.audioNow = () => now;
  sandbox.setTimeout = (step, ms) => {
    const ticket = {step, due: now + ms};
    pending.add(ticket);
    return ticket;
  };
  sandbox.clearTimeout = ticket => pending.delete(ticket);
  return {pending, async advance(ms) {
    now += ms;
    for (const ticket of [...pending]) {
      if (ticket.due > now || !pending.delete(ticket)) continue;
      ticket.step();
      await settle();
    }
  }};
}

async function checkStopDeadline() {
  await withAudio(async saved => {
    const posts = [];
    saved.browser([]);
    fakeBoard(saved, posts);
    const timers = saved.clock, answer = sandbox.hcPost;
    saved.release = () => timers.advance(10000);
    const box = saved.recorder();
    await settle();
    await opened(box);
    await button(band(), "録音を止める").onclick();
    await settle();
    assert.doesNotMatch(content(band()), /Macに録音を保存しました/, "a sealed empty segment is not saved sound");
    const deadlines = timers.pending.size;
    let late;
    await opened(box);
    sandbox.hcPost = (op, body) => {
      if (op !== "audio.stop") return answer(op, body);
      posts.push({op, body});
      return new Promise(resolve => {late = resolve;});
    };
    const stop = button(band(), "録音を止める").onclick();
    await timers.advance(10000);
    await stop;
    assert.equal(posts.filter(p => p.op === "audio.stop").length, 2, "one stop per recording, none past its deadline");
    assert.equal(deadlines, 0, "a completed stop releases the deadline");
    assert.equal(run("audioOwner"), null);
    assertUnknownStop();
    late({segment: {audio_id: 5, state: "sealed", has_gap: false, samples: 16000}});
    await settle();
    assertUnknownStop();
  });
}

async function checkMicrophoneLostBeforeStart() {
  await withAudio(async saved => {
    const posts = [];
    const made = saved.browser([]);
    fakeBoard(saved, posts);
    const answer = sandbox.hcPost;
    let started;
    sandbox.hcPost = (op, body) => op === "audio.start" ?
      new Promise(resolve => {started = () => resolve(answer(op, body));}) : answer(op, body);
    const box = saved.recorder();
    await settle();
    const starting = opened(box);
    await settle();
    made.tracks[0].onended?.();
    assert.equal(made.contexts[0].closed, true, "a disconnected microphone closes before the receipt");
    assert.equal(run("audioOwner"), null);
    started();
    await starting;
    assert.deepEqual(posts.map(p => p.op), ["audio.start", "audio.stop"]);
    assert.equal(posts[1].body.reason, "interrupted");
    assert.equal(run("audioWatches.size"), 0);
  });
}

async function checkLateStartReceipt() {
  await withAudio(async saved => {
    const posts = [], hc = run("hc"), actor = hc.actor;
    saved.cleanup = () => {hc.actor = actor;};
    const made = saved.browser([]);
    fakeBoard(saved, posts);
      const answer = sandbox.hcPost, timers = saved.clock;
    const box = saved.recorder();
    await settle();
    const original = {audio_id: 4, visit_id: 41, patient_id: 7, state: "recording", samples: 0, next_seq: 0};
    for (const [segment, switched] of [[original], [{...original, audio_id: 5}], [{...original, visit_id: 42}],
      [{...original, patient_id: 8}], [{...original, samples: 400, next_seq: 1}], [original, true]]) {
      let release;
      sandbox.hcPost = (op, body) => op === "audio.start" ?
        new Promise(resolve => {release = resolve;}) : answer(op, body);
      const start = opened(box);
      await settle();
      await timers.advance(10000);
      await start;
      assert.equal(run("audioOwner"), null);
      assert.equal(made.tracks.at(-1).stopped, true);
      sandbox.hcPost = answer;
      await opened(box);
      const owner = run("audioOwner");
      assert.ok(owner);
      posts.length = 0;
      if (switched) hc.actor = actor === 2 ? 1 : 2;
      release({segment});
      await settle();
      hc.actor = actor;
      assert.deepEqual(posts.map(p => [p.op, p.body.visit, p.body.audio, p.body.last_seq, p.body.reason]),
        segment === original && !switched ? [["audio.stop", 41, 4, -1, "interrupted"]] : []);
      assert.equal(run("audioOwner"), owner);
      assert.ok(!made.tracks.at(-1).stopped);
      await button(band(), "録音を止める").onclick();
      await settle();
    }
  });
}

async function checkRunStopsBeforeReturningToAnOpenRow() {
  await withAudio(async saved => {
    const hc = run("hc"), before = {readOnly: hc.readOnly, meta: hc.meta};
    const host = document.createElement("div"), posts = [];
    document.body.append(host);
    saved.cleanup = () => {
      run("transcriptPlayer.stop()");
      for (const editor of sandbox.editingControls(host)) sandbox.trackEditor(editor, false);
      host.remove();
      Object.assign(hc, before);
    };
    Object.assign(hc, {readOnly: false, meta: {modules: [], visit_kinds: {visit: "合成訪問"}}});
    sandbox.reviewAction = async () => true;
    sandbox.AbortController = AbortController;
    fakeBoard(saved, posts);
    const made = saved.browser([]);
    const reads = [];
    const transcript = ["hc/transcript", {patient: 7, visit: 41}];
    const audio = {patient: 7, visit: 41, audio: 5, version: 2};
    const statements = [transcript, ["hc/transcript-segments", {...audio, after: null}]];
    if (pharmacyLoaded) statements.push(["hc/pharmacy/conversation-marks", audio]);
    const checkReads = count => {
      assert.deepEqual(reads.filter(([path]) => path === "hc/audio-status"),
        Array(count).fill(["hc/audio-status", {visit: 41}]));
      assert.deepEqual(reads.splice(0).filter(([path]) => path !== "hc/audio-status"), statements);
    };
    let clip, clipSignal;
    sandbox.api = withoutTags(async (path, query, options) => {
      reads.push([path, {...query}]);
      if (path === "hc/audio-status") return status();
      if (path === "hc/transcript") return {recordings: [{audio_id: 5, version: 2, state: "ready",
        created_at: 1700000000, samples: 16000, playable: true}]};
      if (path === "hc/transcript-segments") return {items: [{n: 0, start_sample: 0, end_sample: 16000, text: "合成"}]};
      if (path === "hc/pharmacy/conversation-marks") return {marks: {}};
      if (path === "hc/audio-clip") {
        clipSignal = options.signal;
        return new Promise(resolve => {clip = resolve;});
      }
      throw new Error(`unexpected ${path}`);
    });
    const voice = saved.parts.keep(sandbox.visitVoice(VISIT, PATIENT));
    const start = run("visitRunButton")(VISIT, () => {}, PATIENT);
    host.append(start, voice);
    await settle();
    checkReads(1);
    const open = async () => {
      await start.onclick();
      const root = host.querySelector(".visit-run");
      assert.equal(root.querySelector(".visit-voice"), voice);
      return root;
    };
    const playing = await open();
    const play = button(voice, "00:00 から聞く");
    const sound = play.onclick();
    await settle();
    assert.equal(play.textContent, "止める");
    await playing.closeRun();
    assert.equal(made.contexts[0].closed, true);
    assert.equal(play.textContent, "00:00 から聞く");
    assert.equal(clipSignal.aborted, true);
    assert.deepEqual(reads.splice(0), [["hc/audio-clip", {...audio, segment: 0, offset: 0}]]);
    clip(null);
    await sound;
    const recording = await open();
    await opened(voice);
    await recording.closeRun();
    await settle();
    assert.equal(voice.parentNode, host);
    assert.equal(made.tracks[0].stopped, true);
    assert.equal(posts.at(-1).body.reason, "closed");
    checkReads(2);
    const waiting = await open();
    let grant;
    const allow = sandbox.navigator.mediaDevices.getUserMedia;
    sandbox.navigator.mediaDevices.getUserMedia = () => new Promise(resolve => {grant = () => resolve(allow());});
    saved.release = () => {
      // A permission still pending has no track. Hide our own control and tick only its active preparation watch.
      voice.remove();
      const watches = run("audioWatches");
      for (const tick of made.clocks) if (watches.has(tick)) tick();
    };
    const pending = button(voice, "録音を始める").onclick();
    await settle();
    await waiting.closeRun();
    assert.equal(run("audioOwner"), null);
    grant();
    await pending;
    assert.equal(made.tracks[1].stopped, true);
    assert.equal(posts.filter(post => post.op === "audio.start").length, 1);
    await settle();
    checkReads(2);
    assert.equal(sandbox.visitTranscriptFor(41).box, voice.querySelector(".visit-transcript"));
  });
}

async function checkRecorderLeftWhilePreparingClosesAtOnce() {
  await withAudio(async saved => {
    const log = [], posts = [];
    const made = saved.browser(log);
    sandbox.AudioContext.prototype.resume = () => new Promise(() => {});
    fakeBoard(saved, posts);
    const box = saved.recorder();
    await settle();
    const before = new Set(listeners.visibilitychange || []);
    button(box, "録音を始める").onclick();
    await settle();
    // Granted, now waiting for the sound to resume; the page goes out of sight.
    assert.equal(made.tracks.length, 1);
    document.visibilityState = "hidden";
    for (const handler of (listeners.visibilitychange || []).filter(handler => !before.has(handler))) handler({type: "visibilitychange"});
    document.visibilityState = "visible";
    // No wait runs out first: the microphone is closed and the page's one recording released at once.
    assert.equal(made.tracks[0].stopped, true);
    assert.equal(made.contexts[0].closed, true);
    assert.equal(run("audioOwner"), null);
    assert.deepEqual(posts, []);
    await saved.clock.advance(10000);
    assert.deepEqual(posts, [], "the timed-out wait afterwards changes nothing");
  });
}

async function checkRecorderStartGivenUpOnceHidden() {
  await withAudio(async saved => {
    const log = [], posts = [];
    let before = null;
    // The page goes out of sight and comes back while the permission prompt is open: the start is given up for good.
    const made = saved.browser(log, {onPrompt: () => {
      document.visibilityState = "hidden";
      for (const handler of listeners.visibilitychange || []) if (!before.has(handler)) handler({type: "visibilitychange"});
      document.visibilityState = "visible";
    }});
    fakeBoard(saved, posts);
    const box = saved.recorder();
    await settle();
    before = new Set(listeners.visibilitychange || []);
    await opened(box);
    assert.equal(made.tracks[0].stopped, true, "a microphone granted after the page was hidden closes at once");
    assert.equal(made.contexts[0].closed, true);
    assert.deepEqual(posts, [], "nothing starts");
    assert.deepEqual((listeners.visibilitychange || []).filter(handler => !before.has(handler)), [],
      "the start stops watching once it gave up");
    // A context that never resumes does not hold the start: it gives up after the wait and closes the microphone.
    const stuck = saved.browser(log);
    sandbox.AudioContext.prototype.resume = () => new Promise(() => {});
    const later = saved.recorder();
    await settle();
    button(later, "録音を始める").onclick();
    await settle();
    await saved.clock.advance(10000);
    assert.equal(stuck.tracks[0].stopped, true);
    assert.deepEqual(posts, []);
    assert.ok(button(later, "録音を始める"), "the person can try again");
  });
}

async function checkOneRecordingAtATimeOnThisDevice() {
  await withAudio(async saved => {
    const log = [], posts = [];
    const made = saved.browser(log);
    fakeBoard(saved, posts);
    sandbox.api = async (path, query) => status({visit_id: query.visit});
    const first = saved.recorder();
    const other = saved.recorder({...VISIT, visit_id: 42});
    await settle();
    await opened(first);
    // The other visit's start was drawn before: tapping it says why and asks for no microphone.
    await button(other, "録音を始める").onclick();
    await settle();
    assert.equal(log.filter(entry => entry === "getUserMedia").length, 1);
    assert.match(content(other), /ほかの訪問を録音しています。止めてから始めてください。/);
    // Drawn while the first records, a visit offers no start at all.
    const third = saved.recorder({...VISIT, visit_id: 43});
    await settle();
    assert.equal(button(third, "録音を始める"), null);
    assert.match(content(third), /ほかの訪問を録音しています。/);
    // The first ends: the parts already on screen are drawn again and offer their start.
    await button(band(), "録音を止める").onclick();
    await settle();
    assert.ok(button(third, "録音を始める"));
    assert.doesNotMatch(content(other), /ほかの訪問を録音しています。/);
    await opened(other);
    assert.equal(made.tracks.length, 2);
    assert.deepEqual(posts.filter(post => post.op === "audio.start").map(post => post.body.visit), [41, 42]);
  }, {stop: true});
}

function assertUnknownStop() {
  assert.match(content(band()), /マイクを切りました。Macでの録音の停止と保存を確認できませんでした/);
  assert.doesNotMatch(content(band()), /届いていない区間|録音を止めました|保存しました/);
}

async function checkAStopWithoutAConnectionStillEnds() {
  await withAudio(async saved => {
    const log = [], posts = [];
    const made = saved.browser(log);
    fakeBoard(saved, posts);
    const answer = sandbox.hcPost, timers = saved.clock;
    const reachDeadline = () => timers.advance(10000);
    saved.release = reachDeadline;
    const box = saved.recorder();
    await settle();
    await opened(box);
    // Every piece is lost; the stop itself goes through.
    sandbox.hcPost = async (op, body) => {
      if (op === "audio.piece") {posts.push({op}); throw new TypeError("Failed to fetch");}
      return answer(op, body);
    };
    made.nodes[0].port.onmessage({data: second()});
    await settle();
    button(band(), "録音を止める").onclick();
    await settle();
    await timers.advance(1000);
    assert.equal(posts.filter(post => post.op === "audio.stop").length, 0, "within the wait it is sent again");
    // Past the wait, the stop is sent as interrupted but its reply is still unknown.
    await reachDeadline();
    assert.deepEqual(posts.filter(post => post.op === "audio.stop").map(post => post.body.reason), ["interrupted"]);
    assertUnknownStop();
    assert.equal(run("audioOwner"), null);
    // Hidden with nothing left to send while the last piece is still on its way: its lost answer ends it.
    posts.length = 0;
    let lose;
    sandbox.hcPost = async (op, body) => {
      if (op === "audio.piece") {posts.push({op}); return new Promise((_resolve, reject) => {lose = reject;});}
      return answer(op, body);
    };
    const away = saved.recorder();
    await settle();
    const before = new Set(listeners.visibilitychange || []);
    await opened(away);
    made.nodes[1].port.onmessage({data: second()});
    await settle();
    document.visibilityState = "hidden";
    for (const handler of (listeners.visibilitychange || []).filter(handler => !before.has(handler))) {
      handler({type: "visibilitychange"});
    }
    document.visibilityState = "visible";
    await settle();
    lose(new TypeError("Failed to fetch"));
    await settle();
    assert.deepEqual(posts.map(post => post.op).filter(op => op !== "audio.start"), ["audio.piece", "audio.stop"]);
    // A piece whose answer never comes does not hold the end either: past the wait it ends with a gap.
    posts.length = 0;
    sandbox.hcPost = async (op, body) => {
      if (op === "audio.piece") {posts.push({op}); return new Promise(() => {});}
      return answer(op, body);
    };
    const hung = saved.recorder();
    await settle();
    await opened(hung);
    made.nodes[2].port.onmessage({data: second()});
    await settle();
    let over = false;
    button(band(), "録音を止める").onclick().then(() => {over = true;});
    await settle();
    assert.equal(posts.filter(post => post.op === "audio.stop").length, 0, "within the wait it waits for the answer");
    await reachDeadline();
    assert.deepEqual(posts.filter(post => post.op === "audio.stop").map(post => post.body.reason), ["interrupted"]);
    assert.equal(over, true, "the stop goes on");
    assert.equal(run("audioOwner"), null);
    // A stop that never answers either: past the wait the screen ends it (band, ownership), whatever comes later.
    posts.length = 0;
    sandbox.hcPost = async (op, body) => {
      if (op === "audio.stop") {posts.push({op}); return new Promise(() => {});}
      return answer(op, body);
    };
    const silent = saved.recorder();
    await settle();
    await opened(silent);
    button(band(), "録音を止める").onclick();
    await settle();
    assert.equal(posts.filter(post => post.op === "audio.stop").length, 1);
    assert.match(content(band()), /保存できたか確認しています/);
    await reachDeadline();
    assert.equal(run("audioOwner"), null);
    assert.equal(silent.classList.contains("is-recording"), false);
    assert.equal(sandbox.hasEditors(silent), false);
    assert.equal(silent.getAttribute("aria-busy"), null);
    assertUnknownStop();
    assert.equal(posts.filter(post => post.op === "audio.stop").length, 1, "the stop is not sent again past the wait");
  });
}

async function checkRecorderEndsWithAHole() {
  await withAudio(async saved => {
    const log = [], posts = [];
    const made = saved.browser(log);
    let refuse = false;
    fakeBoard(saved, posts, {piece: () => {
      if (refuse) throw Object.assign(new Error(run("HC_ERRORS.audio_not_allowed")), {code: "audio_not_allowed"});
    }});
    // The microphone goes away (unplugged, taken by a call).
    const lost = saved.recorder();
    await settle();
    await opened(lost);
    made.nodes[0].port.onmessage({data: second()});
    await settle();
    made.tracks[0].onended();
    await settle();
    assert.deepEqual(posts.map(post => post.op), ["audio.start", "audio.piece", "audio.stop"]);
    assert.deepEqual([posts[2].body.last_seq, posts[2].body.reason], [0, "interrupted"],
      "a lost microphone keeps a gap even when the last piece arrived");
    assert.equal(made.tracks[0].stopped, true);
    assert.match(content(band()), /届いていない区間があります/);
    // The page goes out of sight (screen locked, another app): the microphone closes and the listener goes with it.
    posts.length = 0;
    const away = saved.recorder();
    await settle();
    const before = new Set(listeners.visibilitychange || []);
    await opened(away);
    const mine = (listeners.visibilitychange || []).filter(handler => !before.has(handler));
    assert.equal(mine.length, 1, "the recording listens while it records");
    document.visibilityState = "hidden";
    mine[0]({type: "visibilitychange"});
    await settle();
    assert.equal((listeners.visibilitychange || []).includes(mine[0]), false, "and stops listening when it ends");
    document.visibilityState = "visible";
    assert.deepEqual(posts.map(post => post.op), ["audio.start", "audio.stop"]);
    assert.deepEqual([posts[1].body.last_seq, posts[1].body.reason], [-1, "interrupted"], "nothing reached the board");
    assert.equal(made.tracks[1].stopped, true);
    assert.equal(made.contexts[1].closed, true);
    assert.match(content(band()), /画面が隠れたので録音を止めました。届いていない区間があります。/);
    // The board refuses a piece (the consent was taken back meanwhile): it stops and says why.
    posts.length = 0;
    refuse = true;
    const refused = saved.recorder();
    await settle();
    await opened(refused);
    made.nodes[2].port.onmessage({data: second()});
    await settle();
    assert.deepEqual(posts.map(post => post.op), ["audio.start", "audio.piece", "audio.stop"]);
    assert.equal(posts[2].body.reason, "interrupted");
    assert.equal(made.tracks[2].stopped, true);
    assert.match(content(band()), /この訪問はいま録音できません/);
  });
}

async function checkRecorderDuringReconnect() {
  await withAudio(async saved => {
    const home = run("hc"), state = run("connection"), before = {...state};
    const banner = document.getElementById("connection-band"), children = [...banner.children], hidden = banner.hidden;
    const {resident} = home, {fetch} = sandbox, reads = [], posts = [];
    saved.cleanup = () => {
      Object.assign(state, before);
      home.resident = resident;
      sandbox.fetch = fetch;
      banner.replaceChildren(...children);
      banner.hidden = hidden;
    };
    home.resident = false;
    Object.assign(state, {lost: false, missedRead: false, timer: null, build: null, newer: false, recovery: null});
    const made = saved.browser([]);
    fakeBoard(saved, posts);
    const readAudio = sandbox.api;
    sandbox.api = (path, ...args) => path === "session" ? realApi(path) : readAudio(path, ...args);
    sandbox.fetch = async url => {
      reads.push(url);
      return reply({authenticated: true, resident: false});
    };
    const box = saved.recorder();
    await settle();
    await opened(box);
    sandbox.connectionFailed(false);
    assert.equal(state.lost, true);
    await saved.clock.advance(5000);
    await saved.clock.advance(0);
    assert.deepEqual(reads, ["api/session?"]);
    assert.equal(state.lost, false);
    assert.equal(banner.hidden, true);
    assert.ok(saved.statusReads.length);
    assert.deepEqual(posts.map(item => item.op), ["audio.start"]);
    assert.equal(made.tracks[0].stopped, undefined);
    await button(band(), "録音を止める").onclick();
    await settle();
    assert.deepEqual(posts.map(item => item.op), ["audio.start", "audio.stop"]);
    assert.equal(made.tracks[0].stopped, true);
  });
}

async function checkRecorderSendsAPieceAgainAfterALostAnswer() {
  await withAudio(async saved => {
    const log = [], posts = [];
    const made = saved.browser(log);
    fakeBoard(saved, posts);
    const answer = sandbox.hcPost;
    const box = saved.recorder();
    await settle();
    await opened(box);
    // The first answer is lost; the same piece goes again and the recording goes on.
    let lose = 1;
    sandbox.hcPost = async (op, body) => {
      if (op === "audio.piece" && lose-- > 0) {posts.push({op, body: {...body}}); throw new TypeError("Failed to fetch");}
      return answer(op, body);
    };
    made.nodes[0].port.onmessage({data: second()});
    await settle();
    await saved.clock.advance(1000);
    const pieces = posts.filter(post => post.op === "audio.piece");
    assert.equal(pieces.length, 2);
    assert.deepEqual([pieces[0].body.seq, pieces[1].body.seq], [0, 0]);
    assert.equal(pieces[0].body.pcm, pieces[1].body.pcm, "the same piece, so the Mac keeps it once");
    assert.equal(made.tracks[0].stopped, undefined, "still recording");
  }, {stop: true});
}

async function checkRecorderKeepsItsEndWhenTheBoardIsGone() {
  await withAudio(async saved => {
    const log = [], posts = [];
    const made = saved.browser(log);
    fakeBoard(saved, posts);
    const answer = sandbox.hcPost;
    const box = saved.recorder();
    await settle();
    await opened(box);
    // The connection stays down: pieces, the stop and the next read of the state all fail.
    sandbox.hcPost = async (op, body) => {
      if (op === "audio.piece" || op === "audio.stop") {posts.push({op}); throw new TypeError("Failed to fetch");}
      return answer(op, body);
    };
    sandbox.api = async () => {throw new TypeError("Failed to fetch");};
    // Ten seconds wait in memory; the eleventh is a gap and the recording stops.
    for (let piece = 0; piece < 11; piece++) {
      made.nodes[0].port.onmessage({data: second()});
      await settle();
    }
    assert.equal(made.tracks[0].stopped, true);
    assert.deepEqual(posts.filter(post => post.op === "audio.stop").length, 2, "the stop is tried again once");
    assert.equal(box.hidden, false);
    assertUnknownStop();
    assert.match(content(box), /停止と保存を確認できませんでした/);
    assert.doesNotMatch(content(box), /保存できたか確認しています/);
    sandbox.api = async () => status({segments: [{audio_id: 5, state: "interrupted", seconds: 1, has_gap: true}]});
    await button(box, "もう一度読み込む").onclick();
    assert.ok(button(box, "ここから録音を始める"));
    assert.doesNotMatch(content(box), /読み込めませんでした/);
    assert.match(content(box), /届いていない区間があります/);
    assert.equal(made.tracks.length, 1, "recovery needs a new start by the person");
  });
}

async function checkRecorderRefusal() {
  await withAudio(async saved => {
    const log = [], posts = [];
    saved.browser(log);
    fakeBoard(saved, posts);
    const reviews = [];
    let answer = false;
    sandbox.reviewAction = async options => {reviews.push(options.title); return answer;};
    const box = saved.recorder();
    await settle();
    await button(box, "今回は録音しない").onclick();
    assert.deepEqual(posts, [], "going back records nothing");
    answer = true;
    await button(box, "今回は録音しない").onclick();
    await settle();
    assert.deepEqual(reviews, ["この訪問では録音しませんか", "この訪問では録音しませんか"]);
    assert.deepEqual(posts.map(post => [post.op, post.body.visit]), [["audio.refuse", 41]]);
    assert.deepEqual(log, [], "refusing never opens the microphone");
    assert.match(content(box), /この訪問では録音しないと記録しました。/);
  });
}

async function checkRecorderCallerAndConsentLine() {
  await withAudio(async saved => {
    const log = [], posts = [];
    saved.browser(log);
    fakeBoard(saved, posts);
    const reviews = [];
    sandbox.reviewAction = async options => {reviews.push(options); return false;};
    // The visit may be recorded but this sign-in may not: one line says why, and no start is offered.
    sandbox.api = async () => status({caller_blocked: "auth_required", can_start: false, consent_agreed: true});
    const box = saved.recorder();
    await settle();
    assert.equal(box.hidden, false);
    assert.equal(button(box, "録音を始める"), null);
    assert.match(content(box), /この端末のサインインでは録音できません。/);
    assert.deepEqual(log, [], "the microphone is never asked for");
    // The withdrawal sits on the consent line, never among the recording buttons, and says what disappears first.
    const line = box.querySelector(".visit-audio-consent"), controls = box.querySelector(".schedule-buttons");
    assert.equal(line.hidden, false);
    assert.ok(button(line, "同意を取り消す"));
    assert.equal(button(controls, "同意を取り消す"), null);
    assert.ok(button(controls, "今回は録音しない"));
    sandbox.api = async path => path === "hc/audio-consent"
      ? {consent: {version: 2, recording: "agreed", explained_on: "2026-12-01"}, choices: {}}
      : status({consent_agreed: true});
    await button(line, "同意を取り消す").onclick();
    await settle();
    assert.equal(reviews.length, 1);
    assert.equal(reviews[0].estimate.textContent, "この患者さんの保存中の録音をすべて消します。文字にしたものは残ります。");
    assert.deepEqual(posts, [], "going back takes nothing away");
  });
}

async function checkBandRevokeStopsTheRecordingFirst() {
  await withAudio(async saved => {
    const log = [], posts = [];
    const made = saved.browser(log);
    fakeBoard(saved, posts);
    const board = sandbox.api;
    const order = [];
    sandbox.reviewAction = async () => {order.push("review"); return false;};
    const box = saved.recorder();
    await settle();
    await opened(box);
    sandbox.api = async (path, query) => path === "hc/audio-consent"
      ? {consent: {version: 2, recording: "agreed", explained_on: "2026-12-01"}, choices: {}} : board(path, query);
    const answer = sandbox.hcPost;
    sandbox.hcPost = async (op, body) => {order.push(op); return answer(op, body);};
    await button(band(), "同意を取り消す").onclick();
    await settle();
    assert.deepEqual(order, ["audio.stop", "review"], "the microphone is closed before the question");
    assert.equal(made.tracks[0].stopped, true);
  });
}

async function checkRevokeWithoutRecordingKeepsTheBandClosable() {
  await withAudio(async saved => {
    const posts = [];
    fakeBoard(saved, posts);
    const board = sandbox.api;
    // 取り消す同意がある画面にする。
    sandbox.api = async (path, query) => path === "hc/audio-consent"
      ? {consent: {version: 2, recording: "agreed", explained_on: "2026-12-01"}, choices: {}}
      : {...await board(path, query), consent_agreed: true};
    const box = saved.recorder();
    await settle();
    sandbox.reviewAction = async () => "2026-12-24";
    await button(box, "同意を取り消す").onclick();
    await settle();
    assert.match(content(band()), /録音の同意を取り消しました。/);
    await button(band(), "閉じる").onclick();
    assert.equal(band().hidden, true);
  });
}

async function checkConsentFormPreselectsNothing() {
  await withAudio(async saved => {
    const posts = [];
    const choices = {recipient: {self: "本人", family: "家族", other: "その他"},
      recording: {agreed: "同意する", declined: "同意しない"}};
    const reads = [];
    sandbox.api = async (path, query) => {
      reads.push([path, {...query}]);
      if (path !== "hc/audio-consent") throw new Error(`unexpected ${path}`);
      const consent = posts.length ? {version: 1, recipient: "family", recording: "agreed", explained_on: run("siteToday()")} : null;
      return {patient_id: 7, consent, history: [], recording_enabled: false, choices};
    };
    let pick = null;
    sandbox.reviewAction = async ({controls, collect}) => {
      // Arrays made inside the page are copied out, so the comparison sees values and not the page's own Array.
      const radios = Array.from(controls).slice(1).map(group => Array.from(findAll(group, node => node.tagName === "input")));
      assert.deepEqual(radios.map(group => group.filter(radio => radio.checked).map(radio => radio.value)),
        [[], []], "no choice starts selected");
      pick(radios);
      const shown = [];
      return collect({show: items => {shown.push(...items); return items.length > 0;}}) ?? (shown.length ? null : false);
    };
    sandbox.hcPost = async (op, body) => {posts.push({op, body: JSON.parse(JSON.stringify(body))}); return {record: {}};};
    const previousActor = run("hc.actor");
    run("hc.actor = 1");
    saved.cleanup = () => {run(`hc.actor = ${JSON.stringify(previousActor)}`);};
    const box = run("audioConsentCard")(PATIENT, () => true);
    await settle();
    assert.deepEqual(reads.splice(0), [["hc/audio-consent", {patient: 7}]]);
    assert.match(content(box), /未記録/);
    assert.match(content(box), /録音はいま設定で使わないことになっています。同意の記録と取消しはできます。/);
    assert.equal(button(box, "同意を取り消す"), null, "nothing to take back yet");
    pick = ([recipient, recording]) => {
      recipient.find(radio => radio.value === "family").checked = true;
      recording.find(radio => radio.value === "agreed").checked = true;
    };
    await button(box, "同意を記録する").onclick();
    await settle();
    assert.deepEqual(posts, [{op: "audio-consent.record", body: {patient: 7, expected_version: 0,
      values: {explained_on: run("siteToday()"), recipient: "family", recording: "agreed"}}}]);
    assert.deepEqual(reads, [["hc/audio-consent", {patient: 7}]], "read the saved consent once");
    assert.ok(button(box, "同意を記録し直す"));
  });
}

// What was explained about the live uses (#2093) is asked and shown only where the office uses them.
async function checkConsentFormsAskAboutLiveUses() {
  await checkConsentLiveUses(false);
  await checkConsentLiveUses(true);
}

async function checkConsentLiveUses(offered) {
  await withAudio(async saved => {
    const hc = run("hc"), prior = {actor: hc.actor, patient: hc.patient, scope: hc.scope};
    Object.assign(hc, {actor: 1, patient: 7, scope: "all"});
    saved.cleanup = () => Object.assign(hc, prior);
    const today = run("siteToday()"), posts = [], recipient = {self: "本人"};
    const recording = {version: 2, recording: "agreed", recipient: "self", explained_on: today, created_at: 1};
    const speaker = {patient_id: 7, version: 1, decision: "agreed", recipient: "self", explained_on: today,
      explanation_version: "v1"};
    sandbox.api = async path => path === "hc/audio-consent"
      ? {patient_id: 7, recording_enabled: true, consent: recording, history: [recording, {...recording, version: 1}],
        choices: {recipient, recording: {agreed: "同意する", declined: "同意しない"}},
        ...(offered && {live_preview_explained_versions: [1]})}
      : {patient_id: 7, consent: speaker, diarization_enabled: true, pending_diarizations: 0,
        choices: {recipient, decision: {agreed: "同意する", declined: "同意しない"}},
        ...(offered && {live_speaker_explained_versions: [1]})};
    sandbox.hcPost = async (op, body) => {
      posts.push([op, JSON.parse(JSON.stringify(body)).values]);
      return {record: {}, pending_diarizations: 0};
    };
    let answer = "agreed", tick = false;
    sandbox.reviewAction = async ({controls, collect}) => {
      const nodes = Array.from(controls);
      const inputs = nodes.flatMap(node => Array.from(findAll(node, el => el.tagName === "input")));
      const boxes = inputs.filter(el => el.type === "checkbox");
      assert.equal(boxes.length, offered ? 1 : 0);
      // A person's choice, then the change the group hears from its radios.
      const pick = value => {
        const chosen = inputs.find(el => el.type === "radio" && el.value === value);
        for (const radio of inputs.filter(el => el.type === "radio" && el.name === chosen.name)) {
          radio.checked = radio === chosen;
        }
        for (const node of nodes) node.onchange?.();
      };
      pick("self");
      if (offered) {
        assert.equal(boxes[0].checked, false, "nothing starts ticked");
        boxes[0].checked = true;
        pick("declined");
        assert.deepEqual([boxes[0].checked, boxes[0].disabled], [false, true], "a refusal carries no scope");
        pick("agreed");
        assert.equal(boxes[0].disabled, false);
        boxes[0].checked = tick;
      }
      pick(answer);
      const version = inputs.find(el => el.type === "text");
      if (version) version.value = "v2.1";
      return collect();
    };
    const card = run("audioConsentCard")(PATIENT, () => true);
    await settle();
    const panel = find(card, node => node.tagName === "details" && content(node).includes("話者分離の同意"));
    panel.open = true;
    await panel.ontoggle();
    await settle();
    if (offered) {
      assert.match(content(card), /録音中の仮の文字表示\s+説明していない/);
      assert.match(content(card), /同意する　仮の文字表示も説明/);
      assert.match(content(panel), /録音中の話者表示\s+説明した/);
    } else assert.doesNotMatch(content(card), /仮の文字表示|録音中の話者表示/);
    // What is sent: the person's tick with an agreement, and nothing at all with a refusal or where nothing was asked.
    const rounds = offered ? [["agreed", false, false], ["agreed", true, true], ["declined", true, undefined]]
      : [["agreed", false, undefined]];
    for (const [choice, ticked, sent] of rounds) {
      answer = choice;
      tick = ticked;
      posts.length = 0;
      await button(card, "同意を記録し直す").onclick();
      await settle();
      await button(panel, "話者分離の同意を記録し直す").onclick();
      await settle();
      assert.deepEqual(posts.map(([op, values]) => [op, values.live_preview_explained, values.live_speaker_explained]),
        [["audio-consent.record", sent, undefined], ["audio-diarization-consent.record", undefined, sent]]);
      assert.equal(posts.some(([, values]) => Object.keys(values).some(key => key.endsWith("_explained"))),
        sent !== undefined);
    }
  });
}

async function checkConsentWithdrawalStopsListeningFirst() {
  await withAudio(async saved => {
    const order = [];
    sandbox.api = async () => ({patient_id: 7, consent: {version: 2, recording: "agreed", explained_on: "2026-12-01"},
      history: [], recording_enabled: true, choices: {recipient: {self: "本人"}, recording: {agreed: "同意する"}}});
    sandbox.reviewAction = async () => "2026-12-24";
    // The sound could not be removed at once: the answer says it waits, and the screen warns instead of reading again.
    sandbox.hcPost = async op => {order.push(op); return {record: {}, pending_segments: 1};};
    sandbox.visitTranscriptStop = () => order.push("stop listening");
    const previousActor = run("hc.actor");
    run("hc.actor = 1");
    saved.cleanup = () => {run(`hc.actor = ${JSON.stringify(previousActor)}`);};
    const box = run("audioConsentCard")(PATIENT, () => true);
    await settle();
    await button(box, "同意を取り消す").onclick();
    await settle();
    assert.deepEqual(order, ["audio-consent.revoke", "stop listening"]);
    assert.match(content(box), /音声の削除待ちです。/);
  });
}

async function checkIndependentDiarizationConsent() {
  await checkDiarizationWithdrawal(true);
  await checkDiarizationWithdrawal(false);
  await checkDiarizationWithdrawal(false, {expiresBeforeWithdrawal: true});
}

async function checkDiarizationWithdrawal(reopenBeforeResponse, {expiresBeforeWithdrawal = false} = {}) {
  await withAudio(async saved => {
    const hc = run("hc"), prior = {actor: hc.actor, patient: hc.patient, scope: hc.scope};
    Object.assign(hc, {actor: 1, patient: 7, scope: "all"});
    saved.cleanup = () => Object.assign(hc, prior);
    const today = run("siteToday()"), reads = [], posts = [];
    let wrong = true, stopped = false, consent = null, pending = 0;
    sandbox.visitTranscriptStop = () => {stopped = true;};
    sandbox.api = async (path, query) => {
      reads.push([path, query.patient]);
      if (path === "hc/audio-consent") return {patient_id: 7, recording_enabled: true, history: [],
        consent: {recording: "agreed", recipient: "self", version: 8, explained_on: today},
        choices: {recipient: {self: "本人"}, recording: {agreed: "同意する"}}};
      return {patient_id: wrong ? 9 : 7, consent, diarization_enabled: false, pending_diarizations: pending,
        choices: {recipient: {self: "本人", family: "家族"}, decision: {agreed: "同意する", declined: "同意しない"}}};
    };
    sandbox.hcPost = async (op, body, {verify}) => {
      posts.push([op, JSON.parse(JSON.stringify(body))]);
      consent = body.values ? {patient_id: 7, version: 1, ...body.values}
        : {...consent, decision: "revoked", revoked_on: body.revoked_on, version: 2};
      assert.ok(verify({record: consent}));
      assert.equal(verify({record: {...consent, patient_id: 8}}), false);
      assert.equal(verify({record: {...consent, version: body.expected_version}}), false);
      if (!body.values) {
        panel.open = false;
        await panel.ontoggle();
        if (reopenBeforeResponse) {
          panel.open = true;
          await panel.ontoggle();
        }
        pending = expiresBeforeWithdrawal ? 0 : 1;
      }
      return {record: consent, pending_diarizations: pending};
    };
    const card = run("audioConsentCard")(PATIENT, () => true);
    await settle();
    assert.deepEqual(reads, [["hc/audio-consent", 7]]);
    const panel = find(card, node => node.tagName === "details" && content(node).includes("話者分離の同意"));
    panel.open = true;
    await panel.ontoggle();
    assert.match(content(panel), /読み込めませんでした/);
    assert.equal(button(panel, "話者分離の同意を記録する"), null);
    wrong = false;
    await button(panel, "もう一度読み込む").onclick();
    assert.match(content(panel), /設定はオフ/);
    sandbox.reviewAction = async ({controls, collect}) => {
      const inputs = Array.from(controls).flatMap(node => findAll(node, el => el.tagName === "input"));
      const radios = inputs.filter(el => el.type === "radio");
      assert.equal(radios.length, 4);
      assert.equal(radios.some(el => el.checked), false);
      radios.find(el => el.value === "family").checked = true;
      radios.find(el => el.value === "agreed").checked = true;
      const version = inputs.find(el => el.type === "text");
      assert.equal(version.value, "");
      version.value = "v2.1";
      return collect();
    };
    await button(panel, "話者分離の同意を記録する").onclick();
    assert.deepEqual(posts, [["audio-diarization-consent.record", {patient: 7, expected_version: 0,
      values: {explained_on: today, explanation_version: "v2.1", recipient: "family", decision: "agreed"}}]]);
    assert.match(content(panel), /v2\.1/);
    const summary = find(panel, node => node.tagName === "summary");
    if (expiresBeforeWithdrawal) {
      pending = 1;
      panel.open = false;
      await panel.ontoggle();
      panel.open = true;
      await panel.ontoggle();
      assert.match(content(summary), /削除待ち/);
      assert.match(content(panel), /同意する/);
    }
    const revoke = button(panel, "話者分離の同意を取り消す");
    sandbox.reviewAction = async () => {hc.patient = 9; return today;};
    await revoke.onclick();
    assert.equal(posts.length, 1, "a patient change during confirmation prevents withdrawal");
    hc.patient = 7;
    sandbox.reviewAction = async ({description, collect}) => {
      assert.match(description, /音声、会話の文字はそのまま残ります/);
      return collect();
    };
    await revoke.onclick();
    assert.deepEqual(posts.slice(1), [["audio-diarization-consent.revoke", {patient: 7, expected_version: 1, revoked_on: today}]]);
    assert.equal(panel.open, reopenBeforeResponse);
    if (expiresBeforeWithdrawal) {
      assert.doesNotMatch(content(summary), /削除待ち/);
      assert.equal(reads.length, 5, "the closed heading reflects the withdrawal receipt without a GET");
      panel.open = true;
      await panel.ontoggle();
      assert.match(content(panel), /取り消し済み/);
      assert.doesNotMatch(content(panel), /削除待ち/);
      assert.ok(button(card, "同意を取り消す"));
      assert.equal(posts.length, 2);
      return;
    }
    assert.match(content(summary), /削除待ち/);
    assert.match(content(panel), /取り消し済み/);
    assert.doesNotMatch(content(panel), /同意する/);
    assert.equal(reads.length, 4, "reopening during the write cannot start another read");
    if (reopenBeforeResponse) await button(panel, "画面を更新する").onclick();
    else {
      panel.open = true;
      await panel.ontoggle();
    }
    assert.match(content(summary), /削除待ち/);
    assert.match(content(panel), /取り消し済み/);
    panel.open = false;
    await panel.ontoggle();
    assert.match(content(summary), /削除待ち/);
    pending = 0;
    panel.open = true;
    await panel.ontoggle();
    assert.match(content(panel), /取り消し済み/);
    assert.doesNotMatch(content(panel), /削除待ち/);
    assert.equal(posts.length, 2);
    assert.ok(button(card, "同意を取り消す"), "recording consent is unchanged");
    assert.equal(stopped, false);
    assert.deepEqual(reads.slice(1), Array(5).fill(["hc/audio-diarization-consent", 7]));
  });
}

async function checkARefusalIsSaidWhereItStaysReadable() {
  await withAudio(async saved => {
    const log = [], posts = [];
    saved.browser(log);
    fakeBoard(saved, posts);
    const page = document.createElement("main");
    document.body.append(page);
    run("hc").page = page;
    sandbox.reviewAction = async () => true;
    saved.cleanup = () => {page.remove();};
    const box = saved.recorder();
    page.append(box);
    await settle();
    // After the refusal the visit offers nothing more, so the part hides; the result stays on the page and holds focus.
    sandbox.api = async () => status({blocked: "refused", can_start: false});
    await button(box, "今回は録音しない").onclick();
    await settle();
    assert.equal(box.hidden, true);
    const notice = page.querySelector(".hc-notice");
    assert.match(content(notice), /この訪問では録音しないと記録しました。/);
    assert.equal(document.activeElement, notice);
  });
}

async function checkRecorderLeftThePageIsForgotten() {
  await withAudio(async saved => {
    const posts = [], signals = [];
    saved.browser([]);
    fakeBoard(saved, posts);
    sandbox.AbortController = AbortController;
    sandbox.api = async (path, query, {signal}) => {
      signals.push(signal);
      return status({visit_id: query.visit});
    };
    const holder = document.createElement("div");
    saved.cleanup = () => {holder.remove();};
    document.body.append(holder);
    const first = saved.recorder();
    holder.append(first);
    await settle();
    first.remove();
    run("audioRecheck()");
    assert.equal(run("audioRecorders.size"), 0, "the previous patient is released without opening another visit");
    // A response after removal must not put the old controls back on the page's list.
    const late = saved.recorder({...VISIT, visit_id: 43});
    holder.append(late);
    late.remove();
    run("audioRecheck()");
    assert.equal(signals.at(-1).aborted, true);
    await settle();
    assert.equal(run("audioRecorders.size"), 0);
    const second = saved.recorder({...VISIT, visit_id: 42});
    holder.append(second);
    await settle();
    assert.deepEqual([...run("audioRecorders")].map(item => item.visitId), [42]);
  });
}

async function checkBandTracksVisibleAreaAndRestoresOnClose() {
  const prevRoot = document.documentElement;
  const prevWatch = sandbox.watchVisibleArea;
  const root = document.createElement("html");
  let emit = null, aborted = 0, watchCount = 0;
  document.documentElement = root;
  sandbox.watchVisibleArea = onChange => {
    watchCount += 1;
    emit = onChange;
    onChange({height: 844, bottom: 0});
    return {abort() {aborted += 1;}};
  };
  try {
    const state = run("audioBand()");
    const node = state.node;
    node.offsetHeight = 139;
    const contextLine = find(node, item => item.className === "visit-audio-band-context");
    const notice = find(node, item => item.className === "visit-audio-notice");
    state.recording({
      stop() {},
      revoke() {},
      contextLabel: "訪問",
      subjectSummary: "長谷川 慶喜左衛門・在宅療養対象者甲（患者ID 101） ・ 2026年12月31日(木) 10:30〜11:00",
    });
    assert.equal(watchCount, 1);
    assert.equal(node.dataset.tight, undefined);
    assert.equal(root.style["--visit-audio-keyboard"], undefined);
    assert.equal(root.style["--visit-audio-height"], "139px");
    assert.equal(node.style["--visit-audio-context-max-h"], "92px");
    assert.equal(node.style["--visit-audio-notice-max-h"], "84px");

    // Simulate a shrinking visualViewport (e.g. on-screen keyboard) and overflowing context text.
    contextLine.scrollHeight = 180;
    contextLine.clientHeight = 52;
    notice.scrollHeight = 10;
    notice.clientHeight = 52;
    emit({height: 480, bottom: 364});
    assert.equal(node.dataset.tight, "true");
    assert.equal(root.style["--visit-audio-keyboard"], "364px");
    assert.equal(node.style["--visit-audio-context-max-h"], "52px");
    assert.equal(node.style["--visit-audio-notice-max-h"], "52px");
    assert.equal(contextLine.getAttribute("tabindex"), "0");
    assert.equal(notice.getAttribute("tabindex"), null);

    // Stopping keeps the band watched until dismissed; closing clears every property and aborts the watcher.
    state.ended("録音を止めました。Macに録音を保存しました。訪問記録の保存は別です。");
    assert.equal(aborted, 0);
    button(node, "閉じる").onclick();
    assert.equal(node.hidden, true);
    assert.equal(aborted, 1);
    assert.equal(node.dataset.tight, undefined);
    assert.equal(root.style["--visit-audio-height"], undefined);
    assert.equal(root.style["--visit-audio-keyboard"], undefined);
    assert.equal(node.style["--visit-audio-context-max-h"], undefined);
    assert.equal(node.style["--visit-audio-notice-max-h"], undefined);
    assert.equal(contextLine.getAttribute("tabindex"), null);
    assert.equal(notice.getAttribute("tabindex"), null);
  } finally {
    if (prevRoot === undefined) delete document.documentElement;
    else document.documentElement = prevRoot;
    if (prevWatch === undefined) delete sandbox.watchVisibleArea;
    else sandbox.watchVisibleArea = prevWatch;
  }
}

async function checkStopSummaryRefreshAndLifecycle() {
  await withAudio(async saved => {
    const hc = run("hc"), prevActor = hc.actor;
    const posts = [], stopSummaryReads = [];
    let summaryAnswer = null, holdSummary = null, segmentState = null, blocked = null;
    saved.browser([]);
    fakeBoard(saved, posts);
    sandbox.AbortController = AbortController;
    const origApi = sandbox.api;
    const origPost = sandbox.hcPost;
    sandbox.hcPost = async (op, body) => {
      if (op === "audio.stop") segmentState = "sealed";
      return origPost(op, body);
    };
    sandbox.api = async (path, query, opts) => {
      if (path === "hc/audio-stop-summary") {
        stopSummaryReads.push({query: {...query}, signal: opts?.signal});
        if (holdSummary) {
          return new Promise((resolve, reject) => {
            const answer = summaryAnswer;
            holdSummary = () => answer instanceof Error ? reject(answer) : resolve(answer);
          });
        }
        if (summaryAnswer instanceof Error) throw summaryAnswer;
        return summaryAnswer;
      }
      if (path === "hc/audio-status") {
        saved.statusReads.push([path, {...query}]);
        return status({blocked, can_start: !blocked, segments: segmentState ? [{audio_id: 5, state: segmentState, seconds: 1, has_gap: false}] : []});
      }
      return origApi(path, query, opts);
    };
    try {
      hc.actor = 1;
      const box = saved.recorder();
      await settle();
      await opened(box);
      await button(band(), "録音を止める").onclick();
      await settle();
      const details = find(box, n => n.tagName === "details" && n.className.includes("visit-audio-stop-summary"));
      assert.ok(details, "停止後の確認パネルが表示される");
      blocked = "too_long";
      run("audioChanged")(41, {released: {}});
      await settle();
      assert.ok(box.contains(details), "録音上限でも保存した区間を確認できる");
      assert.equal(button(box, "録音を始める"), null);
      assert.equal(stopSummaryReads.length, 0, "展開するまで hc/audio-stop-summary は呼ばれない");

      // 期限経過の待機状態で展開 → 再取得ボタン表示、二重押下は1回のみ。
      const pastSec = Math.floor(Date.now() / 1000) - 120;
      summaryAnswer = {
        visit_id: 41, patient_id: 7, audio_id: 5, audio_state: "sealed", sample_rate: 16000,
        received_samples: 16000, received_seconds: 1, client_sent_samples: 16000, unconfirmed_samples: 0, has_gap: false,
        transcript_state: "queued", job_stage: "deferred", deferred_reason: "audio_deferred_update",
        next_attempt_at: pastSec, marks_visible: true, marks: [],
      };
      details.open = true;
      details.ontoggle();
      await settle();
      assert.equal(stopSummaryReads.length, 1);
      assert.match(content(details), /更新中のため一時待機/);
      assert.match(content(details), /再試行の目安を過ぎています/);

      // 再取得中の二重押下は二重リクエストせず、失敗時は古い待機表示を消去する。
      summaryAnswer = new Error("offline");
      holdSummary = true;
      const firstRefresh = button(details, "最新の状態を確認").onclick();
      button(details, "最新の状態を確認").onclick();
      assert.equal(stopSummaryReads.length, 2, "再取得中の二重押下で増えない");
      holdSummary();
      holdSummary = null;
      await firstRefresh;
      assert.match(content(details), /最新の状態を読み込めませんでした/);
      assert.doesNotMatch(content(details), /更新中のため一時待機/, "再取得失敗時に古い待機情報を残さない");

      // 完了に遷移すると再取得ボタンが消える。
      summaryAnswer = {
        visit_id: 41, patient_id: 7, audio_id: 5, audio_state: "sealed", sample_rate: 16000,
        received_samples: 16000, received_seconds: 1, client_sent_samples: 16000, unconfirmed_samples: 0, has_gap: false,
        transcript_state: "ready", job_stage: "done", deferred_reason: null, next_attempt_at: null,
        marks_visible: true, marks: [],
      };
      await button(details, "もう一度確認").onclick();
      assert.match(content(details), /文字化済み（未確認）/);
      assert.equal(button(details, "最新の状態を確認"), null, "完了後は待機用の再取得ボタンを出さない");

      // 初回の読取りが終わる前に閉じて開き直す。中断を無視した古い応答も後から返す。
      details.open = false;
      details.ontoggle();
      holdSummary = true;
      details.open = true;
      details.ontoggle();
      await settle();
      const finishOldRead = holdSummary, oldRead = stopSummaryReads.at(-1);
      const beforeReopen = stopSummaryReads.length;
      details.open = false;
      details.ontoggle();
      assert.equal(oldRead.signal.aborted, true);
      holdSummary = null;
      summaryAnswer = {
        visit_id: 41, patient_id: 7, audio_id: 5, audio_state: "sealed", sample_rate: 16000,
        received_samples: 16000, received_seconds: 1, client_sent_samples: 16000, unconfirmed_samples: 0, has_gap: false,
        transcript_state: "queued", job_stage: "deferred", deferred_reason: "audio_deferred_recovery",
        next_attempt_at: pastSec, marks_visible: true, marks: [],
      };
      details.open = true;
      details.ontoggle();
      await settle();
      assert.equal(stopSummaryReads.length, beforeReopen + 1, "中断した読取りの完了を待たず再取得する");
      assert.match(content(details), /復旧中のため一時待機/);
      finishOldRead();
      await settle();
      assert.match(content(details), /復旧中のため一時待機/);
      assert.doesNotMatch(content(details), /文字化済み（未確認）/);

      // 職員切替後は追加読取なしで待機表示を破棄する。
      hc.actor = 2;
      const beforeScope = stopSummaryReads.length;
      await button(details, "最新の状態を確認").onclick();
      assert.equal(stopSummaryReads.length, beforeScope);
      assert.match(content(details), /表示範囲または職員が変わったため/);
      assert.doesNotMatch(content(details), /復旧中のため一時待機/);

      // 閉じた後の初回読取りにも、更新ボタンと同じ職員・表示範囲の制限をかける。
      hc.actor = 1;
      for (const key of ["actor", "assignmentRevision"]) {
        const before = hc[key];
        details.open = false;
        details.ontoggle();
        holdSummary = true;
        details.open = true;
        details.ontoggle();
        await settle();
        hc[key] = key === "actor" ? 2 : "changed";
        holdSummary();
        holdSummary = null;
        await settle();
        assert.doesNotMatch(content(details), /復旧中のため一時待機|再試行の目安|読み込んでいます/);
        assert.match(content(details), /表示範囲または職員が変わったため/);
        hc[key] = before;
      }

      // 対象録音が削除済みへ変わると停止後確認パネル自体を取り除く。
      hc.actor = 1;
      segmentState = "deleted";
      run("audioChanged")(41, {released: {}});
      await settle();
      assert.equal(find(box, n => n.tagName === "details" && n.className.includes("visit-audio-stop-summary")), null);
    } finally {
      hc.actor = prevActor;
    }
  });
}

module.exports = [
  collected("N08-2 checkStopSummaryRefreshAndLifecycle", checkStopSummaryRefreshAndLifecycle),
  collected("S13-1 checkRunStopsBeforeReturningToAnOpenRow", checkRunStopsBeforeReturningToAnOpenRow),
  collected("S13-2 checkRecorderFailedHandoffReleasesMicrophone", checkRecorderFailedHandoffReleasesMicrophone),
  collected("V4-1 checkRecorderWaitsForTheServer", checkRecorderWaitsForTheServer),
  collected("V4-1b checkMeetingRecorderReadsAgain", checkMeetingRecorderReadsAgain),
  collected("V4-2 checkRecorderPermissionDenied", checkRecorderPermissionDenied),
  collected("V4-2b checkRecorderStartRefused", checkRecorderStartRefused),
  collected("V4-2f checkRecorderStartLostToAnotherDevice", checkRecorderStartLostToAnotherDevice),
  collected("V4-2g checkRecorderRetryAfterStartRefusal", () => checkRecorderStartLostToAnotherDevice(true)),
  collected("V4-2c checkRecorderStartReadsAgainAndWatchesTheScreen", checkRecorderStartReadsAgainAndWatchesTheScreen),
  collected("V4-2d checkMicrophoneLostBeforeStart", checkMicrophoneLostBeforeStart),
  collected("V4-2e checkLateStartReceipt", checkLateStartReceipt),
  collected("V4-3c checkStopDeadline", checkStopDeadline),
  collected("V4-3 checkRecorderSendsAndStops", checkRecorderSendsAndStops),
  collected("V4-3f checkRecorderDuringReconnect", checkRecorderDuringReconnect),
  collected("V4-3d checkVisitCompletionWaitsForRecorder", checkVisitCompletionWaitsForRecorder),
  collected("V4-3e checkReopenedVisitWaitsForRecorder", checkReopenedVisitWaitsForRecorder),
  collected("V4-3b checkRecorderClosedRowStopsAsAPersonWould", checkRecorderClosedRowStopsAsAPersonWould),
  collected("S11-1 checkRecorderStartGoesOnWhileShown", checkRecorderStartGoesOnWhileShown),
  collected("S11-6 checkRecorderLeftWhilePreparingClosesAtOnce", checkRecorderLeftWhilePreparingClosesAtOnce),
  collected("S12-4 checkRecorderLeftThePageIsForgotten", checkRecorderLeftThePageIsForgotten),
  collected("S9-2 checkRecorderStartGivenUpOnceHidden", checkRecorderStartGivenUpOnceHidden),
  collected("S9-3 checkOneRecordingAtATimeOnThisDevice", checkOneRecordingAtATimeOnThisDevice),
  collected("S9-7 checkAStopWithoutAConnectionStillEnds", checkAStopWithoutAConnectionStillEnds),
  collected("V4-4 checkRecorderEndsWithAHole", checkRecorderEndsWithAHole),
  collected("V4-4b checkRecorderKeepsItsEndWhenTheBoardIsGone", checkRecorderKeepsItsEndWhenTheBoardIsGone),
  collected("V4-4c checkRecorderSendsAPieceAgainAfterALostAnswer", checkRecorderSendsAPieceAgainAfterALostAnswer),
  collected("V4-5 checkRecorderRefusal", checkRecorderRefusal),
  collected("V4-5b checkRecorderCallerAndConsentLine", checkRecorderCallerAndConsentLine),
  collected("V4-5c checkBandRevokeStopsTheRecordingFirst", checkBandRevokeStopsTheRecordingFirst),
  collected("V4-5d checkRevokeWithoutRecordingKeepsTheBandClosable", checkRevokeWithoutRecordingKeepsTheBandClosable),
  collected("V4-6 checkConsentFormPreselectsNothing", checkConsentFormPreselectsNothing),
  collected("V4-6b checkConsentFormsAskAboutLiveUses", checkConsentFormsAskAboutLiveUses),
  collected("S9-8 checkConsentWithdrawalStopsListeningFirst", checkConsentWithdrawalStopsListeningFirst),
  collected("VA12 checkIndependentDiarizationConsent", checkIndependentDiarizationConsent),
  collected("S9-10 checkARefusalIsSaidWhereItStaysReadable", checkARefusalIsSaidWhereItStaysReadable),
  collected("P6-1 checkBandTracksVisibleAreaAndRestoresOnClose", checkBandTracksVisibleAreaAndRestoresOnClose),
];
