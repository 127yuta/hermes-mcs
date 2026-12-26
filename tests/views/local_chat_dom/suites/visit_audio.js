"use strict";
// Visit recording (#1421): the microphone opens only when the server says the visit may be recorded, one tap opens it
// once, and every way a recording ends (stop, a closed row, a lost microphone, leaving the page, a refused piece)
// closes it, tells the Mac why, and says in the band fixed to the screen what reached the board. A piece without an
// answer is sent again, holding at most 10 seconds. The consent form preselects nothing a person did not choose.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {document, listeners, sandbox, content, find, findAll, button, settle, runTimers, withoutTags} = require("../runtime");
const {collected} = require("../registry");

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

function keep() {
  const hc = run("hc");
  return {values: Object.fromEntries(KEYS.filter(key => key in sandbox).map(key => [key, sandbox[key]])),
    baseURI: document.baseURI, visibility: document.visibilityState, notice: hc.notice, page: hc.page};
}
// A check may end with a recording still running: the page's one recording is released, so the next check starts clean.
function restore(saved) {
  for (const key of KEYS) {
    if (key in saved.values) sandbox[key] = saved.values[key]; else delete sandbox[key];
  }
  document.baseURI = saved.baseURI; document.visibilityState = saved.visibility;
  run("audioOwner = null");
  // The parts this check drew leave the page's list, so a later check's release never draws them with its own board.
  run("audioRecorders.clear(); audioWatches.clear()");
  const hc = run("hc");
  hc.page?.querySelector(".hc-notice")?.remove();
  Object.assign(hc, {notice: saved.notice, page: saved.page});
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
// The board's answers to a recording: one segment, every piece taken, stopped without a hole.
function fakeBoard(posts, {piece = null} = {}) {
  sandbox.api = async (path, query) => {
    assert.equal(path, "hc/audio-status");
    assert.equal(query.visit, 41);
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
    if (op === "audio.stop") return {segment: {audio_id: 5, state: "sealed", has_gap: false}};
    return {};
  };
}
const second = () => run("new Int16Array(16000)");
const opened = async box => {await button(box, "録音を始める").onclick(); await settle();};

async function checkRecorderWaitsForTheServer() {
  const saved = keep(), log = [], posts = [];
  fakeBrowser(log);
  sandbox.hcPost = async op => {posts.push(op); return {};};
  try {
    for (const blocked of ["no_consent", "refused", "disabled", "visit_closed", "not_today"]) {
      sandbox.api = async () => status({blocked, can_start: false});
      const box = run("visitRecorder")(VISIT, PATIENT);
      await settle();
      assert.equal(box.hidden, true, `${blocked}: nothing is offered`);
      assert.equal(find(box, node => node.tagName === "button"), null, blocked);
    }
    // A recording made before the consent ended stays visible while it is kept, with nothing to start.
    sandbox.api = async () => status({blocked: "no_consent", can_start: false,
      segments: [{audio_id: 3, state: "sealed", seconds: 61, has_gap: true}]});
    const kept = run("visitRecorder")(VISIT, PATIENT);
    await settle();
    assert.equal(kept.hidden, false);
    assert.match(content(kept), /この訪問の録音 01:01（届いていない区間があります）/);
    assert.equal(find(kept, node => node.tagName === "button"), null);
    // Deleted sound is called gone only once its file is removed; until then it is waiting.
    for (const [purged, text] of [[null, /音声の削除待ちです。/], [1700, /録音は消しました。/]]) {
      sandbox.api = async () => status({blocked: "no_consent", can_start: false,
        segments: [{audio_id: 3, state: "deleted", seconds: 0, has_gap: false, purged_at: purged}]});
      const gone = run("visitRecorder")(VISIT, PATIENT);
      await settle();
      assert.match(content(gone), text);
      if (!purged) assert.doesNotMatch(content(gone), /消しました/);
    }
    // A visit open to recording that cannot start now says why in one line, with no start.
    for (const [extra, text] of [[{blocked: "transcription_not_ready"}, /会話を文字にする準備ができていない/],
      [{caller_blocked: "not_assigned"}, /この訪問は担当の職員だけが録音できます。/],
      [{caller_blocked: "unassigned"}, /担当の職員が決まっていない訪問は録音できません。/]]) {
      sandbox.api = async () => status({can_start: false, ...extra});
      const shown = run("visitRecorder")(VISIT, PATIENT);
      await settle();
      assert.match(content(shown), text);
      assert.equal(button(shown, "録音を始める"), null);
    }
    sandbox.api = async () => {throw new TypeError("Failed to fetch");};
    const unread = run("visitRecorder")(VISIT, PATIENT);
    await settle();
    assert.equal(unread.hidden, true, "an unread state never offers the microphone");
    assert.deepEqual(log, [], "the microphone is never asked for");
    assert.deepEqual(posts, []);
  } finally {
    restore(saved);
  }
}

async function checkRecorderPermissionDenied() {
  const saved = keep(), log = [], posts = [];
  fakeBrowser(log, {deny: true});
  fakeBoard(posts);
  try {
    const box = run("visitRecorder")(VISIT, PATIENT);
    await settle();
    await opened(box);
    assert.deepEqual(log, ["context", "getUserMedia", "context.close"]);
    assert.deepEqual(posts, [], "no recording starts without a microphone");
    assert.match(content(box), /マイクを使えませんでした。訪問のメモは手入力で書けます。/);
    assert.ok(button(box, "録音を始める"), "the person can try again");
  } finally {
    restore(saved);
  }
}

async function checkRecorderStartRefused() {
  const saved = keep(), log = [], posts = [];
  const made = fakeBrowser(log);
  fakeBoard(posts);
  const answer = sandbox.hcPost;
  sandbox.hcPost = async (op, body) => {
    if (op === "audio.start") {
      posts.push({op});
      throw Object.assign(new Error(run("HC_ERRORS.audio_not_allowed")), {code: "audio_not_allowed"});
    }
    return answer(op, body);
  };
  try {
    // The consent ended while the permission prompt was open: the microphone closes and nothing is recorded.
    const box = run("visitRecorder")(VISIT, PATIENT);
    await settle();
    await opened(box);
    assert.deepEqual(posts.map(post => post.op), ["audio.start"]);
    assert.equal(made.tracks[0].stopped, true);
    assert.equal(made.contexts[0].closed, true);
    assert.equal(box.classList.contains("is-recording"), false);
    assert.match(content(box), /この訪問はいま録音できません/);
  } finally {
    restore(saved);
  }
}

async function checkRecorderStartReadsAgainAndWatchesTheScreen() {
  const saved = keep(), log = [], posts = [];
  let made = fakeBrowser(log);
  fakeBoard(posts);
  try {
    // The row was drawn when a start was possible; by the tap the consent was taken back: no microphone.
    let reads = 0;
    sandbox.api = async () => (++reads === 1 ? status() : status({blocked: "no_consent", can_start: false}));
    const box = run("visitRecorder")(VISIT, PATIENT);
    await settle();
    await opened(box);
    assert.deepEqual(log, ["context", "context.close"], "the state is read again before the microphone");
    assert.deepEqual(posts, []);
    // The page goes out of sight while the permission prompt is open: the microphone closes, nothing starts.
    log.length = 0;
    made = fakeBrowser(log, {onPrompt: () => {document.visibilityState = "hidden";}});
    fakeBoard(posts);
    const hidden = run("visitRecorder")(VISIT, PATIENT);
    await settle();
    await opened(hidden);
    document.visibilityState = "visible";
    assert.equal(made.tracks[0].stopped, true);
    assert.equal(made.contexts[0].closed, true);
    assert.deepEqual(posts, [], "a hidden page never starts a recording");
    // The start names the visit and consent this screen showed (a browser whose prompt hides nothing).
    fakeBrowser(log);
    const shown = run("visitRecorder")(VISIT, PATIENT);
    await settle();
    await opened(shown);
    assert.deepEqual(posts.map(post => [post.op, post.body.expected_visit_version, post.body.consent_id]),
      [["audio.start", 3, 9]]);
  } finally {
    restore(saved);
  }
}

async function checkRecorderSendsAndStops() {
  const saved = keep(), log = [], posts = [];
  const made = fakeBrowser(log);
  fakeBoard(posts);
  try {
    const box = run("visitRecorder")(VISIT, PATIENT);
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
    sandbox.api = async () => status({can_start: false, live: {audio_id: 5, state: "recording"}});
    await button(band(), "録音を止める").onclick();
    await settle();
    assert.doesNotMatch(content(box), /別の端末/);
    assert.deepEqual(posts.map(post => post.op), ["audio.start", "audio.piece", "audio.piece", "audio.stop"]);
    assert.deepEqual(posts.slice(1, 3).map(post => [post.body.seq, Buffer.from(post.body.pcm, "base64").length]),
      [[0, 32000], [1, 16000]], "the last half second is sent before stopping");
    assert.deepEqual([posts[3].body.last_seq, posts[3].body.reason], [1, "stopped"]);
    assert.equal(made.tracks[0].stopped, true);
    assert.equal(made.contexts[0].closed, true);
    assert.equal(box.classList.contains("is-recording"), false);
    assert.match(content(band()), /録音を止めました。/);
  } finally {
    restore(saved);
  }
}

async function checkRecorderClosedRowStopsAsAPersonWould() {
  const saved = keep(), log = [], posts = [];
  const made = fakeBrowser(log);
  fakeBoard(posts);
  const table = document.createElement("tbody");
  try {
    // The recorder sits in a real visit row of the list; closing the row only hides it.
    const box = run("visitRecorder")(VISIT, PATIENT);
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
  } finally {
    table.remove();
    restore(saved);
  }
}

async function checkRecorderStartGoesOnWhileShown() {
  const saved = keep(), log = [], posts = [];
  let made = null;
  // The start's watch ticks while the permission prompt is open; the part stays in view, so the start goes on.
  made = fakeBrowser(log, {onPrompt: () => {for (const tick of made.clocks) tick();}});
  fakeBoard(posts);
  try {
    const box = run("visitRecorder")(VISIT, PATIENT);
    await settle();
    await opened(box);
    assert.ok(made.clocks.length >= 1, "the start watched the screen");
    assert.deepEqual(posts.map(post => post.op), ["audio.start"]);
    assert.equal(box.classList.contains("is-recording"), true);
    assert.equal(made.tracks[0].stopped, undefined);
    await button(band(), "録音を止める").onclick();
    await settle();
  } finally {
    restore(saved);
  }
}

async function checkRecorderFailedHandoffReleasesMicrophone() {
  const saved = keep();
  try {
    for (const fault of ["missing", "invalid", "closed", "setup"]) {
      const made = fakeBrowser([]), posts = [];
      fakeBoard(posts);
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
      const box = run("visitRecorder")(VISIT, PATIENT);
      await settle();
      await opened(box);
      assert.equal(made.tracks[0].stopped, true, fault);
      assert.equal(made.contexts[0].closed, true, fault);
      assert.equal(run("audioOwner"), null, fault);
      assert.equal(run("audioWatches.size"), 0, fault);
      if (fault === "setup") assert.equal(posts.at(-1).body.reason, "interrupted");
      assert.ok(button(box, "録音を始める"), fault);
    }
  } finally {
    restore(saved);
  }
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
  const saved = keep(), posts = [];
  try {
    fakeBrowser([]);
    fakeBoard(posts);
    const timers = audioTimers(), answer = sandbox.hcPost;
    const box = run("visitRecorder")(VISIT, PATIENT);
    await settle();
    await opened(box);
    await button(band(), "録音を止める").onclick();
    await settle();
    const deadlines = timers.pending.size;
    await opened(box);
    sandbox.hcPost = (op, body) => {
      if (op !== "audio.stop") return answer(op, body);
      posts.push({op, body});
      return new Promise(() => {});
    };
    const stop = button(band(), "録音を止める").onclick();
    await timers.advance(10000);
    await stop;
    assert.equal(posts.filter(p => p.op === "audio.stop").length, 2, "one stop per recording, none past its deadline");
    assert.equal(deadlines, 0, "a completed stop releases the deadline");
    assert.equal(run("audioOwner"), null);
    assert.match(content(band()), /届いていない区間/);
  } finally {restore(saved);}
}

async function checkMicrophoneLostBeforeStart() {
  const saved = keep(), posts = [];
  try {
    const made = fakeBrowser([]);
    fakeBoard(posts);
    const answer = sandbox.hcPost;
    let started;
    sandbox.hcPost = (op, body) => op === "audio.start" ?
      new Promise(resolve => {started = () => resolve(answer(op, body));}) : answer(op, body);
    const box = run("visitRecorder")(VISIT, PATIENT);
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
  } finally {restore(saved);}
}

async function checkLateStartReceipt() {
  const saved = keep(), posts = [], hc = run("hc"), actor = hc.actor;
  try {
    const made = fakeBrowser([]);
    fakeBoard(posts);
    const answer = sandbox.hcPost, timers = audioTimers();
    const box = run("visitRecorder")(VISIT, PATIENT);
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
  } finally {hc.actor = actor; restore(saved);}
}

async function checkRunStopsBeforeReturningToAnOpenRow() {
  const saved = keep(), hc = run("hc"), before = {readOnly: hc.readOnly, meta: hc.meta};
  const host = document.createElement("div"), posts = [];
  document.body.append(host);
  try {
    Object.assign(hc, {readOnly: false, meta: {modules: [], visit_kinds: {visit: "合成訪問"}}});
    sandbox.reviewAction = async () => true;
    sandbox.AbortController = AbortController;
    fakeBoard(posts);
    const made = fakeBrowser([]);
    let clip;
    sandbox.api = withoutTags(async path => {
      if (path === "hc/audio-status") return status();
      if (path === "hc/transcript") return {recordings: [{audio_id: 5, version: 2, state: "ready",
        created_at: 1700000000, samples: 16000, playable: true}]};
      if (path === "hc/transcript-segments") return {items: [{n: 0, start_sample: 0, end_sample: 16000, text: "合成"}]};
      if (path === "hc/audio-clip") return new Promise(resolve => {clip = resolve;});
      return {};
    });
    const voice = run("visitVoice")(VISIT, PATIENT);
    const start = run("visitRunButton")(VISIT, () => {}, PATIENT);
    host.append(start, voice);
    await settle();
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
    clip(null);
    await sound;
    const recording = await open();
    await opened(voice);
    await recording.closeRun();
    await settle();
    assert.equal(voice.parentNode, host);
    assert.equal(made.tracks[0].stopped, true);
    assert.equal(posts.at(-1).body.reason, "closed");
    const waiting = await open();
    let grant;
    const allow = sandbox.navigator.mediaDevices.getUserMedia;
    sandbox.navigator.mediaDevices.getUserMedia = () => new Promise(resolve => {grant = () => resolve(allow());});
    const pending = button(voice, "録音を始める").onclick();
    await settle();
    await waiting.closeRun();
    assert.equal(run("audioOwner"), null);
    grant();
    await pending;
    assert.equal(made.tracks[1].stopped, true);
    assert.equal(posts.filter(post => post.op === "audio.start").length, 1);
  } finally {
    run("transcriptPlayer.stop()");
    for (const editor of sandbox.editingControls(host)) sandbox.trackEditor(editor, false);
    host.querySelector(".visit-transcript")?.remove();
    host.remove();
    Object.assign(hc, before);
    restore(saved);
  }
}

async function checkRecorderLeftWhilePreparingClosesAtOnce() {
  const saved = keep(), log = [], posts = [];
  const made = fakeBrowser(log);
  sandbox.AudioContext.prototype.resume = () => new Promise(() => {});
  fakeBoard(posts);
  try {
    const box = run("visitRecorder")(VISIT, PATIENT);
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
    await runTimers();
    assert.deepEqual(posts, [], "the timed-out wait afterwards changes nothing");
  } finally {
    restore(saved);
  }
}

async function checkRecorderStartGivenUpOnceHidden() {
  const saved = keep(), log = [], posts = [];
  let before = null;
  // The page goes out of sight and comes back while the permission prompt is open: the start is given up for good.
  const made = fakeBrowser(log, {onPrompt: () => {
    document.visibilityState = "hidden";
    for (const handler of listeners.visibilitychange || []) if (!before.has(handler)) handler({type: "visibilitychange"});
    document.visibilityState = "visible";
  }});
  fakeBoard(posts);
  try {
    const box = run("visitRecorder")(VISIT, PATIENT);
    await settle();
    before = new Set(listeners.visibilitychange || []);
    await opened(box);
    assert.equal(made.tracks[0].stopped, true, "a microphone granted after the page was hidden closes at once");
    assert.equal(made.contexts[0].closed, true);
    assert.deepEqual(posts, [], "nothing starts");
    assert.deepEqual((listeners.visibilitychange || []).filter(handler => !before.has(handler)), [],
      "the start stops watching once it gave up");
    // A context that never resumes does not hold the start: it gives up after the wait and closes the microphone.
    const stuck = fakeBrowser(log);
    sandbox.AudioContext.prototype.resume = () => new Promise(() => {});
    const later = run("visitRecorder")(VISIT, PATIENT);
    await settle();
    button(later, "録音を始める").onclick();
    await settle();
    await runTimers();
    assert.equal(stuck.tracks[0].stopped, true);
    assert.deepEqual(posts, []);
    assert.ok(button(later, "録音を始める"), "the person can try again");
  } finally {
    restore(saved);
  }
}

async function checkOneRecordingAtATimeOnThisDevice() {
  const saved = keep(), log = [], posts = [];
  const made = fakeBrowser(log);
  fakeBoard(posts);
  sandbox.api = async (path, query) => status({visit_id: query.visit});
  try {
    const first = run("visitRecorder")(VISIT, PATIENT);
    const other = run("visitRecorder")({...VISIT, visit_id: 42}, PATIENT);
    await settle();
    await opened(first);
    // The other visit's start was drawn before: tapping it says why and asks for no microphone.
    await button(other, "録音を始める").onclick();
    await settle();
    assert.equal(log.filter(entry => entry === "getUserMedia").length, 1);
    assert.match(content(other), /ほかの訪問を録音しています。止めてから始めてください。/);
    // Drawn while the first records, a visit offers no start at all.
    const third = run("visitRecorder")({...VISIT, visit_id: 43}, PATIENT);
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
  } finally {
    restore(saved);
  }
}

async function checkAStopWithoutAConnectionStillEnds() {
  const saved = keep(), log = [], posts = [];
  const made = fakeBrowser(log);
  fakeBoard(posts);
  const answer = sandbox.hcPost;
  try {
    const box = run("visitRecorder")(VISIT, PATIENT);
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
    await runTimers();
    assert.equal(posts.filter(post => post.op === "audio.stop").length, 0, "within the wait it is sent again");
    // Past the wait, what is left is given up and the recording ends with a gap.
    sandbox.audioNow = () => Date.now() + 60000;
    await runTimers();
    assert.deepEqual(posts.filter(post => post.op === "audio.stop").map(post => post.body.reason), ["interrupted"]);
    assert.match(content(band()), /届いていない区間があります/);
    assert.equal(run("audioOwner"), null);
    // Hidden with nothing left to send while the last piece is still on its way: its lost answer ends it.
    posts.length = 0;
    let lose;
    sandbox.hcPost = async (op, body) => {
      if (op === "audio.piece") {posts.push({op}); return new Promise((_resolve, reject) => {lose = reject;});}
      return answer(op, body);
    };
    const away = run("visitRecorder")(VISIT, PATIENT);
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
    sandbox.audioNow = () => Date.now();
    sandbox.hcPost = async (op, body) => {
      if (op === "audio.piece") {posts.push({op}); return new Promise(() => {});}
      return answer(op, body);
    };
    const hung = run("visitRecorder")(VISIT, PATIENT);
    await settle();
    await opened(hung);
    made.nodes[2].port.onmessage({data: second()});
    await settle();
    let over = false;
    button(band(), "録音を止める").onclick().then(() => {over = true;});
    await settle();
    assert.equal(posts.filter(post => post.op === "audio.stop").length, 0, "within the wait it waits for the answer");
    sandbox.audioNow = () => Date.now() + 60000;
    await runTimers();
    assert.deepEqual(posts.filter(post => post.op === "audio.stop").map(post => post.body.reason), ["interrupted"]);
    assert.equal(over, true, "the stop goes on");
    assert.equal(run("audioOwner"), null);
    // A stop that never answers either: past the wait the screen ends it (band, ownership), whatever comes later.
    posts.length = 0;
    sandbox.audioNow = () => Date.now();
    sandbox.hcPost = async (op, body) => {
      if (op === "audio.stop") {posts.push({op}); return new Promise(() => {});}
      return answer(op, body);
    };
    const silent = run("visitRecorder")(VISIT, PATIENT);
    await settle();
    await opened(silent);
    button(band(), "録音を止める").onclick();
    await settle();
    assert.equal(posts.filter(post => post.op === "audio.stop").length, 1);
    assert.match(content(band()), /録音を止めています/);
    sandbox.audioNow = () => Date.now() + 60000;
    await runTimers();
    assert.equal(run("audioOwner"), null);
    assert.equal(silent.classList.contains("is-recording"), false);
    assert.match(content(band()), /届いていない区間があります/);
    assert.equal(posts.filter(post => post.op === "audio.stop").length, 1, "the stop is not sent again past the wait");
  } finally {
    restore(saved);
  }
}

async function checkRecorderEndsWithAHole() {
  const saved = keep(), log = [], posts = [];
  const made = fakeBrowser(log);
  let refuse = false;
  fakeBoard(posts, {piece: () => {
    if (refuse) throw Object.assign(new Error(run("HC_ERRORS.audio_not_allowed")), {code: "audio_not_allowed"});
  }});
  try {
    // The microphone goes away (unplugged, taken by a call).
    const lost = run("visitRecorder")(VISIT, PATIENT);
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
    const away = run("visitRecorder")(VISIT, PATIENT);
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
    const refused = run("visitRecorder")(VISIT, PATIENT);
    await settle();
    await opened(refused);
    made.nodes[2].port.onmessage({data: second()});
    await settle();
    assert.deepEqual(posts.map(post => post.op), ["audio.start", "audio.piece", "audio.stop"]);
    assert.equal(posts[2].body.reason, "interrupted");
    assert.equal(made.tracks[2].stopped, true);
    assert.match(content(band()), /この訪問はいま録音できません/);
  } finally {
    restore(saved);
  }
}

async function checkRecorderSendsAPieceAgainAfterALostAnswer() {
  const saved = keep(), log = [], posts = [];
  const made = fakeBrowser(log);
  fakeBoard(posts);
  const answer = sandbox.hcPost;
  try {
    const box = run("visitRecorder")(VISIT, PATIENT);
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
    await runTimers();
    const pieces = posts.filter(post => post.op === "audio.piece");
    assert.equal(pieces.length, 2);
    assert.deepEqual([pieces[0].body.seq, pieces[1].body.seq], [0, 0]);
    assert.equal(pieces[0].body.pcm, pieces[1].body.pcm, "the same piece, so the Mac keeps it once");
    assert.equal(made.tracks[0].stopped, undefined, "still recording");
  } finally {
    restore(saved);
  }
}

async function checkRecorderKeepsItsEndWhenTheBoardIsGone() {
  const saved = keep(), log = [], posts = [];
  const made = fakeBrowser(log);
  fakeBoard(posts);
  const answer = sandbox.hcPost;
  try {
    const box = run("visitRecorder")(VISIT, PATIENT);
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
    assert.match(content(band()), /届いていない区間があります/, "the end of the recording stays in view");
    assert.match(content(box), /届いていない区間があります/);
    assert.doesNotMatch(content(box), /録音を止めています/);
  } finally {
    restore(saved);
  }
}

async function checkRecorderRefusal() {
  const saved = keep(), log = [], posts = [];
  fakeBrowser(log);
  fakeBoard(posts);
  const reviews = [];
  let answer = false;
  sandbox.reviewAction = async options => {reviews.push(options.title); return answer;};
  try {
    const box = run("visitRecorder")(VISIT, PATIENT);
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
  } finally {
    restore(saved);
  }
}

async function checkRecorderCallerAndConsentLine() {
  const saved = keep(), log = [], posts = [];
  fakeBrowser(log);
  fakeBoard(posts);
  const reviews = [];
  sandbox.reviewAction = async options => {reviews.push(options); return false;};
  try {
    // The visit may be recorded but this sign-in may not: one line says why, and no start is offered.
    sandbox.api = async () => status({caller_blocked: "auth_required", can_start: false, consent_agreed: true});
    const box = run("visitRecorder")(VISIT, PATIENT);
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
  } finally {
    restore(saved);
  }
}

async function checkBandRevokeStopsTheRecordingFirst() {
  const saved = keep(), log = [], posts = [];
  const made = fakeBrowser(log);
  fakeBoard(posts);
  const board = sandbox.api;
  const order = [];
  sandbox.reviewAction = async () => {order.push("review"); return false;};
  try {
    const box = run("visitRecorder")(VISIT, PATIENT);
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
  } finally {
    restore(saved);
  }
}

async function checkConsentFormPreselectsNothing() {
  const saved = keep(), posts = [];
  const choices = {recipient: {self: "本人", family: "家族", other: "その他"},
    recording: {agreed: "同意する", declined: "同意しない"}};
  sandbox.api = async (path, query) => {
    assert.equal(path, "hc/audio-consent");
    assert.equal(query.patient, 7);
    return {patient_id: 7, consent: null, history: [], recording_enabled: false, choices};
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
  try {
    const box = run("audioConsentCard")(PATIENT, () => true);
    await settle();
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
  } finally {
    run(`hc.actor = ${JSON.stringify(previousActor)}`);
    restore(saved);
  }
}

async function checkConsentWithdrawalStopsListeningFirst() {
  const saved = keep(), order = [];
  sandbox.api = async () => ({patient_id: 7, consent: {version: 2, recording: "agreed", explained_on: "2026-12-01"},
    history: [], recording_enabled: true, choices: {recipient: {self: "本人"}, recording: {agreed: "同意する"}}});
  sandbox.reviewAction = async () => "2026-12-24";
  // The sound could not be removed at once: the answer says it waits, and the screen warns instead of reading again.
  sandbox.hcPost = async op => {order.push(op); return {record: {}, pending_segments: 1};};
  sandbox.visitTranscriptStop = () => order.push("stop listening");
  const previousActor = run("hc.actor");
  run("hc.actor = 1");
  try {
    const box = run("audioConsentCard")(PATIENT, () => true);
    await settle();
    await button(box, "同意を取り消す").onclick();
    await settle();
    assert.deepEqual(order, ["audio-consent.revoke", "stop listening"]);
    assert.match(content(box), /音声の削除待ちです。/);
  } finally {
    run(`hc.actor = ${JSON.stringify(previousActor)}`);
    restore(saved);
  }
}

async function checkARefusalIsSaidWhereItStaysReadable() {
  const saved = keep(), log = [], posts = [];
  fakeBrowser(log);
  fakeBoard(posts);
  const page = document.createElement("main");
  document.body.append(page);
  run("hc").page = page;
  sandbox.reviewAction = async () => true;
  try {
    const box = run("visitRecorder")(VISIT, PATIENT);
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
  } finally {
    page.remove();
    restore(saved);
  }
}

async function checkRecorderLeftThePageIsForgotten() {
  const saved = keep(), posts = [], signals = [];
  fakeBrowser([]);
  fakeBoard(posts);
  sandbox.AbortController = AbortController;
  sandbox.api = async (path, query, {signal}) => {
    signals.push(signal);
    return status({visit_id: query.visit});
  };
  const holder = document.createElement("div");
  try {
    document.body.append(holder);
    const first = run("visitRecorder")(VISIT, PATIENT);
    holder.append(first);
    await settle();
    first.remove();
    run("audioRecheck()");
    assert.equal(run("audioRecorders.size"), 0, "the previous patient is released without opening another visit");
    // A response after removal must not put the old controls back on the page's list.
    const late = run("visitRecorder")({...VISIT, visit_id: 43}, PATIENT);
    holder.append(late);
    late.remove();
    run("audioRecheck()");
    assert.equal(signals.at(-1).aborted, true);
    await settle();
    assert.equal(run("audioRecorders.size"), 0);
    const second = run("visitRecorder")({...VISIT, visit_id: 42}, PATIENT);
    holder.append(second);
    await settle();
    assert.deepEqual([...run("audioRecorders")].map(item => item.visitId), [42]);
  } finally {
    holder.remove();
    restore(saved);
  }
}

module.exports = [
  collected("S13-1 checkRunStopsBeforeReturningToAnOpenRow", checkRunStopsBeforeReturningToAnOpenRow),
  collected("S13-2 checkRecorderFailedHandoffReleasesMicrophone", checkRecorderFailedHandoffReleasesMicrophone),
  collected("V4-1 checkRecorderWaitsForTheServer", checkRecorderWaitsForTheServer),
  collected("V4-2 checkRecorderPermissionDenied", checkRecorderPermissionDenied),
  collected("V4-2b checkRecorderStartRefused", checkRecorderStartRefused),
  collected("V4-2c checkRecorderStartReadsAgainAndWatchesTheScreen", checkRecorderStartReadsAgainAndWatchesTheScreen),
  collected("V4-2d checkMicrophoneLostBeforeStart", checkMicrophoneLostBeforeStart),
  collected("V4-2e checkLateStartReceipt", checkLateStartReceipt),
  collected("V4-3c checkStopDeadline", checkStopDeadline),
  collected("V4-3 checkRecorderSendsAndStops", checkRecorderSendsAndStops),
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
  collected("V4-6 checkConsentFormPreselectsNothing", checkConsentFormPreselectsNothing),
  collected("S9-8 checkConsentWithdrawalStopsListeningFirst", checkConsentWithdrawalStopsListeningFirst),
  collected("S9-10 checkARefusalIsSaidWhereItStaysReadable", checkARefusalIsSaidWhereItStaysReadable),
];
