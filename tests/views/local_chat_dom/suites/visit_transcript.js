"use strict";
// Visit statements (#1421 #1422): each recording lists its timed statements with a state that never reads as "no
// conversation"; one statement is heard at a time through Web Audio, 10 seconds per read, and stops when it is
// stopped, the page is hidden, the list is closed or leaves the screen, or the consent is taken back. A device that is
// not signed in is told where the text can be seen. A pointer opens one statement and marks its words, the whole
// statement when it has no position; a changed text says so, and only the latest pointer draws. Marks from the
// pharmacy are optional.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {document, listeners, sandbox, content, find, findAll, button, settle, runTimers} = require("../runtime");
const {collected} = require("../registry");
const {visitParts} = require("./visit_parts");

const run = code => vm.runInContext(code, sandbox);
const VISIT = {visit_id: 41, patient_id: 7, visit_date: "2026-12-24", start_time: "10:00", kind: "visit", status: "planned"};
const PATIENT = {patient_id: 7, name: "合成 花子"};
const KEYS = ["AudioContext", "AbortController", "atob", "setInterval", "clearInterval", "api", "hcPost"];
const recording = (extra = {}) => ({audio_id: 5, version: 2, state: "ready", segment_count: 2, created_at: 1766538000,
  samples: 16000 * 150, has_gap: false, playable: true, message: "", retryable: false, ...extra});
const SEGMENTS = [{n: 0, start_sample: 0, end_sample: 16000 * 4, text: "合成の挨拶です"},
  {n: 1, start_sample: 16000 * 134, end_sample: 16000 * 149, text: "合成薬を朝に1錠"}];

function keep() {
  const parts = visitParts();
  const create = () => {
    const handle = sandbox.visitTranscript(VISIT, PATIENT);
    parts.keep(handle.box);
    return handle;
  };
  return {parts, create, values: Object.fromEntries(KEYS.filter(key => key in sandbox).map(key => [key, sandbox[key]])),
    visibility: document.visibilityState, marks: run("visitTranscriptMarks")};
}
function restore(saved, reads) {
  run("transcriptPlayer.stop()");
  for (const key of KEYS) {
    if (key in saved.values) sandbox[key] = saved.values[key]; else delete sandbox[key];
  }
  document.visibilityState = saved.visibility;
  sandbox.__marks = saved.marks;
  run("visitTranscriptMarks = __marks");
  delete sandbox.__marks;
  saved.parts.close();
  // Failed reads can be caught by the page. Verify even a request made by an obsolete list.
  for (const {path, query} of reads) {
    assert.ok(["hc/transcript", "hc/transcript-segments", "hc/pharmacy/conversation-marks", "hc/audio-clip"].includes(path), path);
    assert.deepEqual([query.visit, query.patient], [41, 7], path);
  }
}
// A browser that plays sound. Every buffer, start and stop is written to log.
function fakeAudio(log) {
  const made = {contexts: [], sources: [], clocks: []};
  class AudioContext {
    constructor() {this.currentTime = 0; this.destination = {}; made.contexts.push(this); log.push("context");}
    async resume() {}
    async close() {this.closed = true; log.push("context.close");}
    createBuffer(channels, length, rate) {
      log.push(`buffer ${channels} ${length} ${rate}`);
      const data = new Float32Array(length);
      return {duration: length / rate, getChannelData: () => data};
    }
    createBufferSource() {
      const source = {connect() {}, start: at => log.push(`start ${at}`), stop: () => log.push("source.stop"), onended: null};
      made.sources.push(source);
      return source;
    }
  }
  class AbortController {
    constructor() {this.signal = {aborted: false};}
    abort() {this.signal.aborted = true; log.push("abort");}
  }
  Object.assign(sandbox, {AudioContext, AbortController, atob: text => Buffer.from(text, "base64").toString("binary"),
    setInterval: step => {made.clocks.push(step); return made.clocks.length;}, clearInterval: () => {}});
  return made;
}
const pcm = samples => Buffer.from(new Int16Array(samples).buffer).toString("base64");
/**
 * One visit, its recordings and statements, and 10-second clips that can arrive after a stop.
 * @param {object[]} reads
 * @param {{recordings?: ReturnType<typeof recording>[], segments?: typeof SEGMENTS, refused?: string|null,
 *   clip?: ((query: {offset: number}) => object)|null}} [options]
 */
function fakeBoard(reads, {recordings = [recording()], segments = SEGMENTS, refused = null, clip = null} = {}) {
  sandbox.api = async (path, query, options) => {
    reads.push({path, query: {...query}, signal: options?.signal});
    if (path === "hc/transcript") {
      if (refused) throw Object.assign(new Error("サインインが必要です。"), {code: refused});
      return {visit_id: 41, patient_id: 7, recordings};
    }
    if (path === "hc/pharmacy/conversation-marks") return {marks: {}};
    if (path === "hc/transcript-segments") {
      const after = query.after ?? -1;
      const later = segments.filter(item => item.n > after);
      return {items: later.slice(0, 100), next: later.length > 100 ? later[99].n : null};
    }
    if (path === "hc/audio-clip") return clip ? clip(query) : {sample_rate: 16000, pcm: pcm(1600), next_offset: null};
    throw new Error(`unexpected ${path}`);
  };
}
const shown = async saved => {
  const handle = saved.create();
  document.body.append(handle.box);
  await settle();
  return handle;
};

async function checkStatesSayWhatIsKnown() {
  const saved = keep(), reads = [];
  try {
    fakeBoard(reads, {recordings: []});
    const empty = await shown(saved);
    assert.equal(empty.box.hidden, true, "a visit without recordings or text shows nothing");
    assert.equal(empty.forDraft(7, 41), empty);
    assert.equal(empty.forDraft(8, 41), null);
    assert.equal(empty.forDraft(7, 42), null);
    assert.equal(sandbox.visitTranscriptFor(41), null);
    await settle();
    assert.equal(reads.length, 1);
    empty.box.remove();
    assert.equal(empty.forDraft(7, 41), null);
    let attempts = 0;
    sandbox.api = async () => {
      if (!attempts++) throw new Error("synthetic offline");
      return {recordings: []};
    };
    const pending = saved.create();
    document.body.append(pending.box);
    assert.equal(pending.forDraft(7, 41), pending);
    assert.equal(attempts, 1);
    await settle();
    assert.equal(attempts, 2, "retry the failed read on the same list");
    pending.box.remove();
    fakeBoard(reads, {recordings: [recording({audio_id: 1, state: "queued", version: null, segment_count: 0}),
      recording({audio_id: 2, state: "running"}), recording({audio_id: 3, state: "failed", retryable: true}),
      recording({audio_id: 4, state: "failed", retryable: false}), recording({audio_id: 6, state: "silent", segment_count: 0}),
      recording({audio_id: 5, state: "unprocessed", retryable: false, version: null}),
      recording({audio_id: 7, state: "unprocessed", retryable: true, version: null}),
      recording({audio_id: 9, state: "offsite_excluded"}),
      recording({audio_id: 10, state: "unprocessed", retryable: false, version: null, blocked_reason: "transcription_needs_diarization"}),
      recording({audio_id: 8, state: "ready", has_gap: true, playable: false})]});
    const {box} = await shown(saved);
    const text = content(box);
    for (const line of [/文字にする順番待ちです。/, /文字にしています。/, /文字にできませんでした。訪問メモを入力できます。/,
      /会話の声は見つかりませんでした。/, /この録音には届いていない区間があります。/,
      /音声は保存期間が過ぎたか取り消されたため聞けません。/]) assert.match(text, line);
    assert.equal(text.match(/文字にする順番待ちです。/g).length, 1);
    assert.equal(text.match(/まだ文字にしていません。/g).length, 3);
    // Why a recording is refused is said in place of the general "when it is ready".
    assert.equal(text.match(/話者分離の同意がないか、設定が無効のため、この録音は文字にできません/g).length, 1);
    assert.equal(text.match(/準備が整ったら/g).length, 1);
    assert.match(text, /この Mac の外のバックアップから戻したため、会話の文字はありません/);
    assert.doesNotMatch(text, /問題なし|会話がない|記録がない|AI/);
    // Only the failed recording that may still be turned into text offers it again.
    assert.equal(findAll(box, node => node.tagName === "button" && node.textContent === "もう一度文字にする").length, 1);
    // Sound that is gone offers no listening; its text is still read.
    assert.equal(find(box, node => node.tagName === "button" && /から聞く/.test(node.textContent)), null);
    assert.match(text, /合成薬を朝に1錠/);
    const posts = [];
    sandbox.hcPost = async (op, body) => {posts.push({op, body: {...body}}); return {audio_id: 3, queued: true};};
    await button(box, "もう一度文字にする").onclick({currentTarget: button(box, "もう一度文字にする")});
    await settle();
    assert.deepEqual(posts, [{op: "audio.transcribe", body: {visit: 41, audio: 3, expected_version: 2}}]);
    assert.match(content(box), /もう一度文字にする順番待ちに入れました。/);
    await button(box, "文字にする").onclick({currentTarget: button(box, "文字にする")});
    assert.deepEqual(posts[1], {op: "audio.transcribe", body: {visit: 41, audio: 7, expected_version: null}});
    assert.equal(reads.filter(read => read.path === "hc/transcript").length, 4, "empty list, populated list and both retries");
    box.remove();
  } finally {
    restore(saved, reads);
  }
}

async function checkStatementsArePagedAndMarked() {
  const saved = keep(), reads = [];
  try {
    const many = Array.from({length: 230}, (_, n) => ({n, start_sample: n * 16000, end_sample: n * 16000 + 8000, text: `合成の発言${n}`}));
    const marks = [];
    sandbox.__marks = async query => {
      marks.push({...query});
      return {0: [{start: 3, end: 5, kind: "drug", match: false}], 1: [{start: 0, end: 2, kind: "number", match: true}]};
    };
    run("visitTranscriptMarks = __marks");
    fakeBoard(reads, {segments: many});
    const {box} = await shown(saved);
    assert.equal(findAll(box, node => node.tagName === "li").length, 100);
    // The first page ends at statement 99, 99 seconds in.
    assert.match(content(box), /01:39 から聞く/);
    assert.doesNotMatch(content(box), /01:40 から聞く/);
    // Not by colour alone: the unmatched word is read out and the wavy line is explained.
    assert.match(content(box), /（処方と辞書に見つからない語）/);
    assert.match(content(box), /波線の語は処方と辞書に見つからない語です。/);
    await button(box, "続きの発言を読む").onclick({currentTarget: button(box, "続きの発言を読む")});
    await settle();
    await button(box, "続きの発言を読む").onclick({currentTarget: button(box, "続きの発言を読む")});
    await settle();
    assert.equal(findAll(box, node => node.tagName === "li").length, 230);
    assert.deepEqual(marks, [{patient: 7, visit: 41, audio: 5, version: 2}]);
    assert.equal(button(box, "続きの発言を読む"), null);
    assert.deepEqual(reads.filter(read => read.path === "hc/transcript-segments").map(read => read.query.after), [null, 99, 199]);
    box.remove();
    // The board counts characters, so a name written outside the basic plane does not move the marks after it.
    sandbox.__marks = async () => ({0: [{start: 5, end: 8, kind: "drug", match: true}]});
    run("visitTranscriptMarks = __marks");
    fakeBoard(reads, {segments: [{n: 0, start_sample: 0, end_sample: 16000, text: "𠮷野さんは合成薬を朝に"}]});
    const wide = await shown(saved);
    assert.equal(find(wide.box, node => node.tagName === "mark").textContent, "合成薬");
    wide.box.remove();
    // Marks that fail leave the text as it is.
    sandbox.__marks = async () => {throw new Error("合成の失敗");};
    run("visitTranscriptMarks = __marks");
    fakeBoard(reads);
    const plain = await shown(saved);
    assert.match(content(plain.box), /合成の挨拶です/);
    assert.equal(find(plain.box, node => node.tagName === "mark"), null);
    plain.box.remove();
  } finally {
    restore(saved, reads);
  }
}

async function checkOneStatementIsHeardAndStops() {
  const saved = keep(), reads = [], log = [];
  try {
    const made = fakeAudio(log);
    // A 15-second statement comes in two reads: 10 seconds, then the rest.
    fakeBoard(reads, {clip: query => query.offset === 0
      ? {sample_rate: 16000, pcm: pcm(160000), next_offset: 160000}
      : {sample_rate: 16000, pcm: pcm(80000), next_offset: null}});
    const {box} = await shown(saved);
    const play = button(box, "02:14 から聞く");
    play.onclick();
    await settle();
    assert.equal(play.textContent, "止める");
    assert.deepEqual(log, ["context", "buffer 1 160000 16000", "start 0"]);
    assert.deepEqual(reads.filter(read => read.path === "hc/audio-clip").map(read => [read.query.segment, read.query.offset]), [[1, 0]]);
    // The next 10 seconds are asked for shortly before these end, not all at once.
    await runTimers();
    assert.deepEqual(reads.filter(read => read.path === "hc/audio-clip").map(read => read.query.offset), [0, 160000]);
    assert.ok(reads.every(read => !("again" in read.query)), "the board alone counts a listen");
    assert.deepEqual(log.slice(3), ["buffer 1 80000 16000", "start 10"]);
    made.sources.at(-1).onended();
    assert.equal(play.textContent, "02:14 から聞く");
    assert.equal(made.contexts[0].closed, true);
    // Stop, a hidden page, a closed list, a list that left the screen and a withdrawn consent each stop the sound.
    for (const how of ["button", "hidden", "closed", "gone", "consent"]) {
      log.length = 0;
      const again = button(box, "02:14 から聞く") || box;
      if (how === "gone") {
        // Hide the second list first, then remove it during a new listen. The first stays on screen.
        fakeBoard(reads);
        const other = await shown(saved);
        const sound = button(other.box, "00:00 から聞く");
        sound.onclick();
        await settle();
        other.box.hidden = true;
        made.clocks.at(-1)();
        assert.equal(sound.textContent, "00:00 から聞く", "the hidden button is still connected");
        other.box.hidden = false;
        log.length = 0;
        sound.onclick();
        await settle();
        const clip = reads.at(-1);
        assert.equal(clip.path, "hc/audio-clip");
        assert.equal(clip.signal.aborted, false);
        assert.equal(sound.textContent, "止める");
        other.box.remove();
        sound.isConnected = false; // Removing a parent in the fake DOM leaves its descendants connected.
        made.clocks.at(-1)();
        assert.equal(sound.textContent, "止める", "a detached button is left alone");
        assert.equal(clip.signal.aborted, true);
        assert.equal(run("transcriptPlayer.owner"), null);
        assert.ok(![...run("transcriptBoxes")].some(item => item.box === other.box));
      } else {
        again.onclick();
        await settle();
        if (how === "button") button(box, "止める").onclick();
        if (how === "hidden") {
          assert.ok((listeners.visibilitychange || []).includes(run("transcriptAway")));
          document.visibilityState = "hidden";
          run("transcriptAway")({type: "visibilitychange"});
          document.visibilityState = "visible";
          assert.ok(!(listeners.visibilitychange || []).includes(run("transcriptAway")), "the listener leaves with the sound");
        }
        if (how === "closed") {
          // The row that holds the list is closed: the list is still in the page, but hidden.
          box.hidden = true;
          made.clocks.at(-1)();
          assert.equal(again.textContent, "02:14 から聞く");
          box.hidden = false;
        }
        const from = reads.length;
        if (how === "consent") run("visitTranscriptStop()");
        await settle();
        if (how === "consent") {
          assert.deepEqual(reads.slice(from).filter(read => read.path === "hc/transcript").map(read => read.query),
            [{patient: 7, visit: 41}], "only the remaining list is read again");
          assert.equal(sandbox.visitTranscriptFor(41).box, box);
        }
      }
      assert.ok(log.includes("source.stop"), how);
      assert.ok(log.includes("context.close"), how);
      assert.equal(button(box, "止める"), null, how);
    }
    box.remove();
  } finally {
    restore(saved, reads);
  }
}

async function checkSoundThatMayNotBeHeard() {
  const saved = keep(), reads = [], log = [];
  try {
    fakeAudio(log);
    // Not signed in, or signed in without a staff member: one line says where the text and the sound can be seen,
    // and nothing of the recording is drawn.
    for (const code of ["auth_required", "actor_required"]) {
      const from = reads.length;
      fakeBoard(reads, {refused: code});
      const signedOut = await shown(saved);
      assert.equal(signedOut.box.hidden, false, code);
      assert.match(content(signedOut.box), /会話の文字と音声は、職員認証でサインインした端末で見られます。/, code);
      assert.equal(find(signedOut.box, node => node.tagName === "button"), null, code);
      assert.equal(find(signedOut.box, node => node.tagName === "li"), null, code);
      assert.deepEqual(reads.slice(from).map(read => read.path), ["hc/transcript"], code);
      // A pointer from another part of the page leaves that line as it is.
      assert.equal(await signedOut.open({audio_id: 5, version: 2, segment: 1}), false, code);
      assert.match(content(signedOut.box), /職員認証でサインインした端末で見られます。/, code);
      assert.doesNotMatch(content(signedOut.box), /会話の文字が新しくなりました。/, code);
      signedOut.box.remove();
    }
    // The sound went away while the list was open: one sentence, whatever the reason, and the list is read again.
    fakeBoard(reads, {clip: () => {throw Object.assign(new Error("見つかりません。"), {code: "not_found"});}});
    const {box} = await shown(saved);
    const from = reads.length;
    button(box, "02:14 から聞く").onclick();
    await settle();
    assert.deepEqual(reads.slice(from).filter(read => read.path === "hc/transcript").map(read => read.query),
      [{patient: 7, visit: 41}], "refresh the text once after the sound is gone");
    assert.match(content(box), /音声は保存期間が過ぎたか取り消されたため聞けません。/);
    assert.ok(log.includes("context.close"));
    assert.equal(button(box, "止める"), null);
    box.remove();
  } finally {
    restore(saved, reads);
  }
}

async function checkOpenBringsOneStatementIntoView() {
  const saved = keep(), reads = [], field = document.createElement("textarea");
  try {
    // A second device can finish transcription after the first empty read.
    fakeBoard(reads, {recordings: []});
    const shared = await shown(saved);
    assert.equal(shared.box.hidden, true);
    const ref = {audio_id: 5, version: 2, segment: 1};
    fakeBoard(reads);
    assert.equal(await shared.open(ref), true);
    assert.equal(document.activeElement.dataset.n, "1");
    assert.equal(reads.filter(row => row.path === "hc/transcript").length, 2);
    fakeBoard(reads, {recordings: []});
    assert.equal(await shared.open({...ref, version: 3}), false);
    assert.equal(shared.box.hidden, false);
    assert.match(content(shared.box), /会話の文字が新しくなりました/);
    assert.equal(reads.filter(row => row.path === "hc/transcript").length, 3);
    sandbox.api = async () => {throw new Error("synthetic offline");};
    assert.equal(await shared.open(ref), false);
    assert.equal(shared.box.hidden, false);
    assert.match(content(shared.box), /読み込めませんでした/);
    fakeBoard(reads);
    const online = sandbox.api;
    let pages = 0;
    sandbox.api = async (...args) => {
      if (args[0] === "hc/transcript-segments" && ++pages === 1) throw new Error("synthetic page offline");
      return online(...args);
    };
    assert.equal(await shared.open(ref), false);
    assert.match(content(shared.box), /会話の文字を読めませんでした/);
    assert.doesNotMatch(content(shared.box), /会話の文字が新しくなりました/);
    assert.equal(pages, 1);
    const count = reads.length;
    assert.equal(await shared.open(ref), true);
    assert.equal(pages, 2);
    assert.deepEqual(reads.slice(count).map(r => r.path), ["hc/transcript-segments",
      ...(typeof saved.marks === "function" ? ["hc/pharmacy/conversation-marks"] : [])]);
    assert.doesNotMatch(content(shared.box), /会話の文字を読めませんでした/);
    shared.box.remove();
    const many = Array.from({length: 150}, (_, n) => ({n, start_sample: n * 16000, end_sample: n * 16000 + 8000, text: `合成薬${n}を朝に`}));
    fakeBoard(reads, {segments: many});
    const handle = await shown(saved);
    document.body.append(field);
    field.focus();
    // A statement on the second page is read, its words marked and the focus moved to it.
    assert.equal(await handle.open({audio_id: 5, version: 2, segment: 120, start: 0, end: 6}), true);
    const row = find(handle.box, node => node.tagName === "li" && node.dataset.n === "120");
    assert.equal(document.activeElement, row);
    assert.equal(row.scrollOptions.block, "center");
    assert.equal(find(row, node => node.tagName === "mark" && node.className === "transcript-focus").textContent, "合成薬120");
    button(row, "欄に戻る").onclick({currentTarget: button(row, "欄に戻る")});
    assert.equal(document.activeElement, field);
    // A version or a statement that is no longer there says the text changed.
    for (const ref of [{audio_id: 5, version: 1, segment: 3, start: 0, end: 2}, {audio_id: 9, version: 2, segment: 3, start: 0, end: 2},
      {audio_id: 5, version: 2, segment: 400, start: 0, end: 2}]) {
      assert.equal(await handle.open(ref), false);
      assert.match(content(handle.box), /会話の文字が新しくなりました。「会話の文字を更新する」を押してください。/);
    }
    // A pointer without a position marks the whole statement.
    assert.equal(await handle.open({audio_id: 5, version: 2, segment: 3}), true);
    const whole = find(handle.box, node => node.tagName === "li" && node.dataset.n === "3");
    assert.equal(find(whole, node => node.tagName === "mark" && node.className === "transcript-focus").textContent, "合成薬3を朝に");
    // Without a statement (a recording nobody has reviewed yet) the first one opens.
    assert.equal(await handle.open({audio_id: 5, version: 2, segment: null}), true);
    assert.equal(document.activeElement.dataset.n, "0");
    // Another part of the page finds the list of a visit on screen.
    assert.equal(run("visitTranscriptFor")(41), handle);
  } finally {
    field.remove();
    restore(saved, reads);
  }
}

async function checkRecordingSwitchAfterFailure() {
  const saved = keep(), reads = [];
  try {
    // Switching recordings during the optional marks read must leave the failed first page retryable.
    fakeBoard(reads, {recordings: [recording(), recording({audio_id: 6})]});
    const both = sandbox.api;
    let attempts = 0, finishMarks;
    sandbox.api = async (path, query, options) => {
      if (path === "hc/transcript-segments" && query.audio === 5 && ++attempts === 1) throw new Error("offline");
      return both(path, query, options);
    };
    sandbox.__marks = query => query.audio === 5 ? new Promise(resolve => {finishMarks = resolve;}) : {};
    run("visitTranscriptMarks = __marks");
    const alternate = await shown(saved);
    const first = {audio_id: 5, version: 2, segment: 1};
    const waiting = alternate.open(first);
    await settle();
    assert.equal(await alternate.open({...first, audio_id: 6}), true);
    finishMarks({});
    assert.equal(await waiting, false);
    assert.equal(await alternate.open(first), true);
    assert.equal(attempts, 3);
    alternate.box.remove();
  } finally {
    restore(saved, reads);
  }
}

async function checkOnlyTheLatestPointerDraws() {
  const saved = keep(), reads = [];
  try {
    const many = Array.from({length: 150}, (_, n) => ({n, start_sample: n * 16000, end_sample: n * 16000 + 8000, text: `合成薬${n}を朝に`}));
    fakeBoard(reads, {segments: many});
    const handle = saved.create();
    document.body.append(handle.box);
    // Two pointers come while the list is still being read: the older (on the second page) is dropped.
    const older = handle.open({audio_id: 5, version: 2, segment: 120, start: 0, end: 4});
    const newer = handle.open({audio_id: 5, version: 2, segment: 4, start: 0, end: 4});
    assert.equal(await older, false);
    assert.equal(await newer, true);
    await settle();
    const row = find(handle.box, node => node.tagName === "li" && node.dataset.n === "4");
    assert.equal(document.activeElement, row);
    assert.equal(find(handle.box, node => node.tagName === "li" && node.dataset.n === "120"), null, "the older pointer read no more pages");
    assert.equal(findAll(handle.box, node => node.tagName === "mark" && node.className === "transcript-focus").length, 1);
    assert.deepEqual(reads.filter(read => read.path === "hc/transcript-segments").map(read => read.query.after), [null]);
    // Now the older pointer has already requested the next page. Its reply must not draw or report a stale error.
    const api = sandbox.api;
    let release, requests = 0;
    sandbox.api = async (path, query, options) => {
      if (path === "hc/transcript-segments" && query.after === 99) {
        requests++;
        await new Promise((resolve, reject) => {release = failed => failed ? reject(new Error("合成")) : resolve();});
      }
      return api(path, query, options);
    };
    const open = segment => handle.open({audio_id: 5, version: 2, segment});
    for (const failed of [false, true]) {
      const stale = open(120);
      await settle();
      assert.equal(await open(5), true);
      release(failed);
      assert.equal(await stale, false);
      assert.equal(find(handle.box, node => node.dataset.n === "120"), null);
      assert.doesNotMatch(content(handle.box), /読めませんでした/);
      assert.equal(document.activeElement.dataset.n, "5");
    }
    const earlier = open(120);
    await settle();
    const latest = open(130);
    await settle();
    release(false);
    assert.equal(await earlier, false);
    assert.equal(await latest, true);
    assert.equal(document.activeElement.dataset.n, "130");
    assert.equal(requests, 3, "two pointers that need the same page share one request");
    handle.box.remove();
  } finally {
    restore(saved, reads);
  }
}

async function checkTranscriptLeavesWithVisit() {
  const saved = keep(), reads = [];
  try {
    sandbox.AbortController = AbortController;
    let finish;
    sandbox.api = (path, query, options) => {
      reads.push({path, query: {...query}, signal: options?.signal});
      return new Promise(resolve => {finish = resolve;});
    };
    const {box} = saved.create();
    document.body.append(box);
    const listed = () => [...run("transcriptBoxes")].some(item => item.box === box);
    assert.ok(listed());
    // The visit run borrows a connected block. Moving it must not cancel the original read.
    box.remove();
    document.body.append(box);
    run("audioRecheck()");
    assert.ok(listed());
    assert.ok(!reads[0].signal?.aborted);
    box.remove();
    run("audioRecheck()");
    assert.equal(listed(), false);
    assert.equal(reads[0].signal.aborted, true);
    finish({recordings: [recording()]});
    await settle();
    assert.deepEqual(reads.map(r => r.path), ["hc/transcript"], "no statement request after leaving");
  } finally {restore(saved, reads);}
}

async function checkFoldingStopsOnlyItsStatement() {
  const saved = keep(), reads = [], log = [], original = sandbox.MutationObserver;
  const entry = document.createElement("details"), other = document.createElement("details");
  try {
    // Hold open changes until delivery, or until playback checks before the observer runs.
    let observer;
    sandbox.MutationObserver = class {
      constructor(callback) {observer = this; this.callback = callback;}
      panels = new Set();
      records = [];
      observe(node, options) {
        assert.deepEqual([...options.attributeFilter], ["open"]);
        assert.equal(options.attributeOldValue, true);
        this.panels.add(node);
      }
      takeRecords() {return this.records.splice(0);}
      disconnect() {this.panels.clear(); this.records.length = 0;}
    };
    const made = fakeAudio(log);
    fakeBoard(reads, {clip: query => ({sample_rate: 16000, pcm: pcm(160000), next_offset: query.offset ? null : 160000})});
    const {box} = await shown(saved);
    document.body.append(entry, other);
    entry.open = true;
    entry.append(box);
    const play = button(box, "02:14 から聞く");
    play.onclick();
    await settle();
    const oldCheck = run("transcriptPlayer.check"), first = reads.at(-1);
    entry.open = false;
    if (observer?.panels.has(entry)) observer.callback([{target: entry, oldValue: ""}]);
    entry.open = true;
    await runTimers();
    const starts = log.filter(line => line.startsWith("start ")).length;
    const stops = log.filter(line => line === "source.stop").length;
    assert.deepEqual([reads.filter(r => r.path === "hc/audio-clip").length, starts, stops],
      [1, 1, 1], "folding stops the sound and its next read");
    assert.ok(first.signal.aborted);
    assert.equal(play.textContent, "02:14 から聞く");
    assert.equal(observer.panels.size, 0);

    // Only the first direct summary stays visible. Neither a hidden button nor an old check can replace its sound.
    const head = document.createElement("summary"), later = document.createElement("summary");
    entry.append(document.createElement("span"), head, later);
    later.append(box);
    entry.open = false;
    const visible = await shown(saved);
    head.append(visible.box);
    let finish;
    fakeBoard(reads, {clip: () => new Promise(resolve => {finish = resolve;})});
    const listen = button(visible.box, "00:00 から聞く");
    const playing = listen.onclick();
    await settle();
    play.onclick();
    oldCheck();
    assert.equal(made.contexts.length, 2);
    assert.equal(listen.textContent, "止める");
    assert.equal(observer.panels.size, 0);
    // Move the live list, then close and reopen its new panel before the response runs.
    other.open = true;
    other.append(visible.box);
    run("audioRecheck()");
    assert.deepEqual([...observer.panels], [other]);
    finish({sample_rate: 16000, pcm: pcm(1600), next_offset: null});
    observer.records.push({target: other, oldValue: ""}, {target: other, oldValue: null});
    await playing;
    assert.equal(made.sources.length, 1, "the late sound never starts");
    assert.equal(listen.textContent, "00:00 から聞く");
    assert.equal(observer.panels.size, 0);
  } finally {
    if (original === undefined) delete sandbox.MutationObserver; else sandbox.MutationObserver = original;
    entry.remove(); other.remove();
    restore(saved, reads);
  }
}

async function checkReviewToolsRetryReadsAgain() {
  const saved = keep(), reads = [];
  try {
    fakeBoard(reads);
    const board = sandbox.api, marks = [];
    sandbox.api = async (path, query, options) => {
      if (path === "hc/transcript-marks") {
        marks.push(query);
        if (marks.length === 1) throw new Error("synthetic offline");
        return {marks: []};
      }
      if (path === "hc/transcript-segment-confirmed") {
        const {text} = SEGMENTS[query.segment];
        return {segment_n: query.segment, raw_text: text, confirmed_text: text, active_corrections: [],
          inaudible_spans: [], needs_check_spans: [], correction_version: 0, latest_correction_version: 0, is_corrected: false};
      }
      if (path === "hc/transcript-speakers") return {diarization_visible: false, segments: []};
      return board(path, query, options);
    };
    const {box} = await shown(saved);
    const tools = box.querySelector(".transcript-review-tools");
    tools.open = true;
    await tools.ontoggle();
    await settle();
    assert.match(content(tools), /録音中の印または訂正履歴の一部を取得できませんでした。/);
    const listReads = reads.length;
    button(tools, "確認用データを再読込").onclick();
    await settle();
    assert.equal(marks.length, 2, "the retry reads the marks again");
    assert.equal(reads.length, listReads, "the statement list is not read again");
    assert.doesNotMatch(content(tools), /取得できませんでした/);
    assert.equal(button(tools, "確認用データを再読込"), null);
    box.remove();
  } finally {
    restore(saved, reads);
  }
}

async function checkReviewRetryDuringCorrection() {
  const saved = keep(), reads = [], actor = run("hc.actor");
  try {
    fakeBoard(reads, {recordings: [recording(), recording({audio_id: 6})]});
    const board = sandbox.api;
    let pending, fail, posts = 0;
    sandbox.hcPost = () => new Promise((_, reject) => {posts++; fail = reject;});
    sandbox.api = async (path, query, options) => {
      if (path === "hc/transcript-marks") {
        if (!pending) throw new Error("合成の取得失敗");
        return pending.marks;
      }
      if (path === "hc/transcript-segment-confirmed") return pending?.confirmed || {raw_text: SEGMENTS[query.segment].text};
      if (path === "hc/transcript-speakers") return {diarization_visible: false, segments: []};
      return board(path, query, options);
    };
    const mount = async () => {
      pending = null;
      const {box} = await shown(saved);
      const panels = [...box.querySelectorAll(".transcript-review-tools")];
      for (const panel of panels) {
        panel.open = true;
        await panel.ontoggle();
      }
      const inputs = panels.map(panel => find(panel, n => n.getAttribute?.("aria-label") === "訂正後の文"));
      inputs.forEach((input, i) => {input.value = "合成の訂正" + i;});
      pending = {marks: {marks: []}};
      return {box, inputs, save: button(panels[0], "訂正を保存"),
        retry: i => button(panels[i], "確認用データを再読込").onclick()};
    };
    for (const before of [true, false]) for (const readFirst of [true, false]) {
      const {box, inputs, save, retry} = await mount();
      let finish;
      pending.marks = new Promise(resolve => {finish = () => resolve({marks: []});});
      const reload = () => {retry(0); retry(1);};
      if (before) reload();
      const saving = save.onclick();
      if (!before) reload();
      if (readFirst) {finish(); await settle();}
      fail(new Error("合成の保存失敗"));
      await saving;
      finish();
      await settle();
      inputs.forEach((input, i) => {
        assert.ok(box.contains(input));
        assert.equal(input.value, "合成の訂正" + i);
        assert.equal(input.disabled, false);
      });
      assert.match(content(box), /合成の保存失敗/);
      box.remove();
    }
    for (const field of ["marks", "confirmed"]) for (const code of ["actor_required", "auth_required"]) {
      const {box, save, retry} = await mount();
      const saving = save.onclick();
      pending[field] = Promise.reject({code});
      retry(0);
      await settle();
      fail(new Error("合成の保存失敗"));
      await saving;
      assert.equal(box.querySelector(".transcript-recording"), null);
      assert.match(content(box), /職員認証/);
      box.remove();
    }
    const {box, save, retry} = await mount();
    let deny;
    pending.marks = new Promise((_, reject) => {deny = reject;});
    retry(1);
    await sandbox.visitTranscriptRefresh(41);
    deny({code: "actor_required"});
    await settle();
    assert.equal(box.querySelectorAll(".transcript-recording").length, 2);
    assert.doesNotMatch(content(box), /職員認証/);
    const count = posts;
    await save.onclick();
    assert.equal(posts, count);
    box.remove();
    const other = await mount();
    run("hc.actor = 'synthetic-other'");
    await other.save.onclick();
    assert.equal(posts, count);
  } finally {
    sandbox.__reviewActor = actor;
    run("hc.actor = __reviewActor");
    delete sandbox.__reviewActor;
    restore(saved, reads);
  }
}

async function checkReviewFilterHidesRows() {
  const saved = keep(), reads = [];
  try {
    // 102 statements: the first page has 100. Speakers come page by page, and the second page is of the same result.
    const segments = Array.from({length: 102}, (_, n) => ({n, start_sample: n * 16000, end_sample: (n + 1) * 16000,
      text: n === 5 ? "合成薬を1錠" : `合成の発言${n}`, ...(n === 5 ? {raw_text: "合成薬を1錠", confirmed_text: "合成薬を20錠",
        is_corrected: true, correction_version: 1, latest_correction_version: 1, active_corrections: [], position_map: []} : {})}));
    fakeBoard(reads, {segments, recordings: [recording({diarization_state: "ready"})]});
    const board = sandbox.api;
    sandbox.api = async (path, query, options) => {
      if (path === "hc/transcript-marks") return {marks: []};
      if (path === "hc/transcript-segment-confirmed") {
        const {text} = segments[query.segment];
        return {segment_n: query.segment, raw_text: text, confirmed_text: text, active_corrections: [], is_corrected: false};
      }
      if (path === "hc/transcript-speakers") return {diarization_visible: false, segments: []};
      if (path === "hc/transcript-segment-speakers") {
        const label = {segment_n: query.after == null ? 7 : 101, start: 0, end: 5, speaker_label: "S1", kind: "speech"};
        return {diarization_visible: true, diarization_state: "ready", diarization_id: 3, spans_by_segment: {[label.segment_n]: [label]}};
      }
      return board(path, query, options);
    };
    const {box, open} = await shown(saved);
    const rows = () => findAll(box.querySelector(".transcript-recording"), n => n.tagName === "li" && n.dataset.n != null);
    const visible = () => rows().filter(row => !row.hidden).map(row => Number(row.dataset.n));
    const tools = box.querySelector(".transcript-review-tools");
    const field = label => find(tools, n => n.getAttribute?.("aria-label") === label);
    const filter = (label, value) => {const node = field(label); node.value = value; node.onchange();};
    const mount = async () => {tools.open = true; await tools.ontoggle(); await settle();};
    await button(box, "続きの発言を読む").onclick({currentTarget: {}});
    await settle();
    assert.equal(rows().length, 102);
    await mount();
    assert.equal(visible().length, 102);
    filter("話者で絞り込み", "S1");
    assert.deepEqual(visible(), [7, 101], "the speakers of the first page are kept");
    assert.match(content(box), /絞り込み中です。102件中2件を表示しています。/);
    button(tools, "次の発言").onclick();
    button(tools, "次の発言").onclick();
    assert.deepEqual(visible(), [7, 101], "moving skips the hidden statements");
    // A pointer from elsewhere shows its statement.
    assert.equal(await open({audio_id: 5, version: 2, segment: 9}), true);
    assert.deepEqual(visible(), [7, 9, 101]);
    assert.match(content(box), /102件中3件/);
    button(box, "すべて表示").onclick();
    assert.equal(visible().length, 102);
    assert.equal(button(box, "すべて表示"), null);
    assert.doesNotMatch(content(box), /絞り込み中です/);
    // The words on screen are the confirmed ones.
    const words = field("用語で絞り込み");
    const search = async value => {
      words.value = value;
      words.dispatchEvent(new sandbox.Event("input"));
      await runTimers();
      await settle();
    };
    await search("20錠");
    assert.deepEqual(visible(), [5]);
    await search("1錠");
    assert.deepEqual(visible(), []);
    await search("");
    assert.equal(visible().length, 102);
    box.remove();
  } finally {
    restore(saved, reads);
  }
}

async function checkSavedCorrectionsAreListed() {
  const saved = keep(), reads = [];
  try {
    // "1" became "20" at character 5 of the recognized text, after a character outside the basic plane.
    const corrected = {...SEGMENTS[1], text: "𠮷合成薬を1錠と湿布", raw_text: "𠮷合成薬を1錠と湿布",
      confirmed_text: "𠮷合成薬を20錠と湿布", is_corrected: true, correction_version: 1, latest_correction_version: 1,
      active_corrections: [{correction_id: 3, char_start: 5, char_end: 6, corrected_text: "20"}],
      inaudible_spans: [], needs_check_spans: [], position_map: [
        {raw_start: 0, raw_end: 5, confirmed_start: 0, confirmed_end: 5, kind: "original"},
        {raw_start: 5, raw_end: 6, confirmed_start: 5, confirmed_end: 7, kind: "corrected"},
        {raw_start: 6, raw_end: 10, confirmed_start: 7, confirmed_end: 11, kind: "original"}]};
    sandbox.__marks = async () => ({1: [{start: 1, end: 4, kind: "drug", match: true},
      {start: 5, end: 7, kind: "number", match: false}, {start: 8, end: 10, kind: "drug", match: true}]});
    run("visitTranscriptMarks = __marks");
    fakeBoard(reads, {segments: [SEGMENTS[0], corrected]});
    const {box, open} = await shown(saved);
    const row = () => find(box, node => node.tagName === "li" && node.dataset.n === "1");
    const words = name => findAll(row(), node => node.tagName === "mark" && node.className.includes(name)).map(node => node.textContent);
    assert.equal(content(row().querySelector(".transcript-text")).replace(/\s/g, ""), "𠮷合成薬を20錠と湿布");
    assert.deepEqual(words("transcript-mark"), ["合成薬", "湿布"], "a mark on replaced words is dropped, later ones move");
    assert.doesNotMatch(content(box), /処方と辞書に見つからない語）/);
    const at = (start, end) => open({audio_id: 5, version: 2, segment: 1, start, end});
    assert.equal(await at(5, 7), true);
    assert.deepEqual(words("transcript-focus"), ["20錠"]);
    assert.equal(await at(8, 10), true);
    assert.deepEqual(words("transcript-focus"), ["湿布"]);
    assert.equal(await open({audio_id: 5, version: 2, segment: 1, start: 9, end: 11, confirmed: true}), true);
    assert.deepEqual(words("transcript-focus"), ["湿布"], "a place in the confirmed text is not moved again");
    assert.equal(await at(null, null), true);
    assert.deepEqual(words("transcript-focus"), ["𠮷合成薬を20錠と湿布"]);
    box.remove();
  } finally {
    restore(saved, reads);
  }
}

async function checkConfirmedSource() {
  const saved = keep(), reads = [], requests = [];
  try {
    const segment = {...SEGMENTS[1], is_corrected: true, correction_version: 2, confirmed_text: "𠮷合成の確認事項"};
    fakeBoard(reads, {segments: [SEGMENTS[0], segment]});
    const board = sandbox.api;
    const latest = {patient_id: 7, visit_id: 41, audio_id: 5, transcript_version: 2, segment_n: 1,
      correction_version: 2, confirmed_text: segment.confirmed_text};
    let read = () => latest;
    sandbox.api = async (path, query, options) => {
      if (path !== "hc/transcript-segment-confirmed") return board(path, query, options);
      requests.push([query.patient, query.visit, query.audio, query.version, query.segment]);
      return read();
    };
    const {box, open} = await shown(saved);
    const ref = {audio_id: 5, version: 2, segment: 1, start: 4, end: 8, confirmed: true, correction_version: 2};
    const highlight = () => box.querySelector(".transcript-focus")?.textContent;
    assert.equal(await open({...ref, correction_version: 0}), false);
    assert.equal(highlight(), undefined);
    assert.match(content(box), /候補を再読み込み/);
    assert.equal(await open(ref), true);
    assert.equal(highlight(), "確認事項");
    assert.doesNotMatch(content(box), /候補を再読み込み/);
    // The panel and the cached statement agree but a second device has since corrected the statement.
    read = () => ({...latest, correction_version: 3});
    assert.equal(await open(ref), false);
    assert.equal(highlight(), undefined);
    assert.equal(await open({...ref, correction_version: 3}), false, "a fresh candidate still needs the fresh text");
    read = () => {throw new Error("合成の通信失敗");};
    assert.equal(await open(ref), false);
    assert.match(content(box), /最新版を確認できません/);
    assert.equal(highlight(), undefined);
    let release;
    read = () => new Promise(resolve => {release = () => resolve(latest);});
    const pending = open(ref);
    await settle();
    assert.equal(await open({audio_id: 5, version: 2, segment: 0}), true);
    release();
    assert.equal(await pending, false, "a delayed confirmation must not move focus back");
    assert.equal(highlight(), SEGMENTS[0].text);
    assert.deepEqual(requests[0], [7, 41, 5, 2, 1]);
  } finally {
    restore(saved, reads);
  }
}

async function checkGoingBackKeepsThePlace() {
  const saved = keep(), reads = [], log = [];
  try {
    const made = fakeAudio(log);
    fakeBoard(reads, {clip: () => ({sample_rate: 16000, pcm: pcm(160000), next_offset: null})});
    const board = sandbox.api;
    sandbox.api = async (path, query, options) => {
      if (path === "hc/transcript-marks") return {marks: []};
      if (path === "hc/transcript-segment-confirmed") return {segment_n: query.segment, raw_text: "", confirmed_text: "", active_corrections: []};
      if (path === "hc/transcript-speakers") return {diarization_visible: false, segments: []};
      return board(path, query, options);
    };
    const {box} = await shown(saved);
    const tools = box.querySelector(".transcript-review-tools");
    tools.open = true;
    await tools.ontoggle();
    await settle();
    const offsets = () => reads.filter(read => read.path === "hc/audio-clip").map(read => read.query.offset / 16000);
    const back = async () => {button(tools, "少し戻る").onclick(); await settle();};
    const at = seconds => {made.contexts.at(-1).currentTime = seconds;};
    button(box, "02:14 から聞く").onclick();
    await settle();
    at(5);
    await back();
    assert.deepEqual(offsets(), [0, 2], "5 seconds in, 3 seconds back");
    // 2 seconds at the normal speed and 2 seconds at 1.5 are 5 seconds of the statement: 2 + 5 - 3.
    at(2);
    run("transcriptPlayer.setRate(1.5)");
    at(4);
    await back();
    assert.deepEqual(offsets(), [0, 2, 4]);
    // The place is kept after a stop, and never goes before the statement.
    at(2);
    button(box, "止める").onclick();
    await back();
    assert.deepEqual(offsets(), [0, 2, 4, 4]);
    await back();
    await back();
    assert.deepEqual(offsets(), [0, 2, 4, 4, 1, 0]);
    // The button of a statement still begins at its start.
    button(box, "止める").onclick();
    button(box, "02:14 から聞く").onclick();
    await settle();
    assert.equal(offsets().at(-1), 0);
    box.remove();
  } finally {
    run("transcriptPlayer.setRate(1)");
    restore(saved, reads);
  }
}

async function checkAssignedSpeakersAreListed() {
  const saved = keep(), reads = [];
  try {
    const span = (source, role, extra = {}) => ({source, role, char_start: 0, char_end: 3, speaker_label: "", display_name: "",
      certainty: "direct", ...extra});
    let speakers = null, flags = {}, more = [];
    fakeBoard(reads);
    const board = sandbox.api;
    let state = "none";
    sandbox.api = async (path, query, options) => {
      if (path === "hc/transcript") return {visit_id: 41, patient_id: 7, recordings: [recording({diarization_state: state}), ...more]};
      if (path === "hc/transcript-segments") {
        reads.push({path, query: {...query}});
        return {items: [speakers ? {...SEGMENTS[0], speakers} : SEGMENTS[0], SEGMENTS[1]], next: null, ...flags};
      }
      if (path === "hc/transcript-segment-speakers") {
        const machine = n => ({segment_n: n, char_start: 0, char_end: 3, speaker_label: "S1", kind: "single"});
        return {diarization_visible: true, diarization_state: "ready", diarization_id: 3, spans_by_segment: {0: [machine(0)], 1: [machine(1)]}};
      }
      return board(path, query, options);
    };
    const {box} = await shown(saved);
    const badge = n => {
      const node = find(box, item => item.tagName === "li" && item.dataset.n === String(n)).querySelector(".transcript-speaker-badge");
      return node && content(node);
    };
    const again = async () => {button(box, "会話の文字を更新する").onclick(); await settle();};
    assert.deepEqual([badge(0), badge(1)], [null, null]);
    // One statement was given a speaker by a person; no voices were told apart in this recording.
    speakers = [span("segment_override", "family", {certainty: "reported"}), span("unassigned", "unknown", {char_start: 3, char_end: 7})];
    await again();
    assert.match(badge(0), /家族・伝聞/);
    assert.doesNotMatch(badge(0), /話者不明|未実行/);
    assert.equal(badge(1), null);
    // A role saved for a voice is shown in place of its provisional name; the other statement keeps that name.
    state = "ready";
    speakers = [span("speaker_role", "patient", {speaker_label: "S1", display_name: "合成ご本人"})];
    await again();
    assert.match(badge(0), /本人（患者）（合成ご本人）/);
    assert.doesNotMatch(badge(0), /話者A/);
    assert.match(badge(1), /話者A/);
    // Taken back: the provisional name returns.
    speakers = null;
    await again();
    assert.match(badge(0), /話者A/);
    // Roles of an earlier separation are not shown, so the list says they have to be given again.
    const roles = () => findAll(box, node => /以前に付けた話者の役割/.test(node.textContent) && node.tagName === "p" && !node.hidden).length;
    assert.equal(roles(), 0);
    flags = {roles_need_reassign: true};
    await again();
    assert.equal(roles(), 1);
    // Provisional names belong to one recording: the second one says so with its own number.
    more = [recording({audio_id: 6, diarization_state: state})];
    await again();
    assert.deepEqual([...box.querySelectorAll(".transcript-speaker-badge")].map(node => node.dataset.recordingIndex),
      ["0", "0", "1", "1"]);
    box.remove();
  } finally {
    restore(saved, reads);
  }
}

async function checkReviewSaveReload() {
  const saved = keep(), reads = [];
  try {
    fakeBoard(reads, {recordings: [recording(), recording({audio_id: 6})]});
    const board = sandbox.api;
    let finish, fail, refresh;
    sandbox.api = async (path, query, options) => {
      if (path === "hc/transcript-marks") return {marks: []};
      if (path === "hc/transcript-segment-confirmed") return {raw_text: SEGMENTS[query.segment].text};
      if (path === "hc/transcript-speakers") return {diarization_visible: false, segments: []};
      if (path === "hc/transcript" && finish) await new Promise(resolve => {refresh = resolve;});
      return board(path, query, options);
    };
    const posts = [];
    sandbox.hcPost = (op, body) => new Promise((resolve, reject) => {
      posts.push(body);
      finish = resolve;
      fail = reject;
    });
    const {box} = await shown(saved);
    const tools = [...box.querySelectorAll(".transcript-review-tools")];
    const mount = async panel => {panel.open = true; await panel.ontoggle(); await settle();};
    await mount(tools[0]);
    const editor = panel => find(panel, n => n.getAttribute?.("aria-label") === "訂正後の文");
    assert.match(content(tools[0]), /ほかの発言や録音の未保存の入力は消えます/);
    editor(tools[0]).value = "合成の訂正";
    const update = () => button(box, "会話の文字を更新する");
    const save = button(tools[0], "訂正を保存");
    const failed = save.onclick();
    assert.equal(update().disabled, true);
    update().onclick();
    assert.equal(refresh, undefined);
    fail(new Error("合成の保存失敗"));
    await failed;
    assert.equal(editor(tools[0]).value, "合成の訂正");
    assert.equal(editor(tools[0]).disabled, false);
    assert.equal(update().disabled, false);
    assert.equal(save.disabled, false);
    const saving = save.onclick();
    save.onclick();
    update().onclick();
    assert.equal(refresh, undefined);
    button(tools[0], "次の発言").onclick();
    await mount(tools[1]);
    assert.ok(tools.every(panel => editor(panel).disabled));
    assert.deepEqual(posts.map(p => [p.audio, p.segment_n]), [[5, 0], [5, 0]]);
    finish({version: 1});
    await settle();
    assert.ok(tools.every(panel => editor(panel).disabled));
    assert.equal(update().disabled, true);
    refresh();
    await saving;
    assert.equal(update().disabled, false);
    assert.ok([...box.querySelectorAll(".transcript-review-tools")].every(panel => !tools.includes(panel)));
    const fresh = box.querySelector(".transcript-review-tools");
    await mount(fresh);
    assert.equal(editor(fresh).disabled, false);
    assert.equal(editor(fresh).value, "");
    box.remove();
  } finally {
    restore(saved, reads);
  }
}

async function checkCorrectionRefreshOrder() {
  const saved = keep(), reads = [];
  try {
    run("visitTranscriptMarks = null");
    let delayed, complete, reject, latest, otherCalls = 0, denied, unavailable;
    sandbox.api = async (path, query) => {
      if (path === "hc/transcript") {
        if (query.visit !== 41 || query.patient !== 7) {otherCalls++; return {recordings: []};}
        if (delayed) {
          const wait = delayed;
          delayed = null;
          await wait;
        }
        if (denied) throw {code: denied};
        if (unavailable) throw new Error("合成の取得失敗");
        return {recordings: [recording(), recording({audio_id: 6})]};
      }
      if (path === "hc/transcript-segments") return {items: [{...SEGMENTS[0], correction_version: +latest,
        is_corrected: latest && query.audio === 5, confirmed_text: latest && query.audio === 5 ? "合成の訂正" : SEGMENTS[0].text}], next: null};
      if (path === "hc/transcript-marks") return {marks: []};
      if (path === "hc/transcript-speakers") return {diarization_visible: false, segments: []};
      throw new Error(path);
    };
    sandbox.hcPost = () => new Promise((resolve, fail) => {
      complete = () => {latest = true; resolve({version: 1});};
      reject = fail;
    });
    const mount = async () => {
      const {box} = await shown(saved);
      const panel = box.querySelector(".transcript-review-tools");
      panel.open = true;
      await panel.ontoggle();
      const input = find(panel, n => n.getAttribute?.("aria-label") === "訂正後の文");
      input.value = "合成の訂正";
      return {box, input, save: button(panel, "訂正を保存"), refresh: button(box, "会話の文字を更新する")};
    };
    for (const start of ["manual", "auto", "during"]) {
      for (const first of ["read", "write"]) for (const success of [true, false]) {
        const label = [start, first, success].join("/");
        latest = false;
        const {box, input, save, refresh} = await mount();
        let reply;
        delayed = new Promise(resolve => {reply = resolve;});
        const update = () => start === "manual" ? refresh.onclick() : sandbox.visitTranscriptRefresh(41);
        if (start !== "during") update();
        const saving = save.onclick();
        if (start === "during") update();
        if (first === "read") {
          reply();
          await settle();
          assert.ok(box.querySelector(".transcript-review-tools").contains(input), label);
        }
        if (success) complete(); else reject(new Error("合成の保存失敗"));
        await saving;
        reply();
        await settle();
        if (!success) {
          assert.ok(box.querySelector(".transcript-review-tools").contains(input), label);
          assert.equal(input.value, "合成の訂正");
          assert.equal(save.disabled, false);
          assert.match(content(box), /合成の保存失敗/);
          const retry = save.onclick();
          complete();
          await retry;
        }
        assert.equal(content(box.querySelector(".transcript-text")).trim(), "合成の訂正", label);
        assert.equal(box.querySelector(".transcript-review-tools").contains(input), false);
        assert.equal(refresh.disabled, false);
        box.remove();
      }
    }
    for (const code of ["auth_required", "actor_required"]) {
      latest = false;
      const {box, save} = await mount();
      const saving = save.onclick();
      denied = code;
      sandbox.visitTranscriptRefresh(41);
      await settle();
      denied = null;
      complete();
      await saving;
      assert.match(content(box), /職員認証/);
      assert.equal(box.querySelector(".transcript-recording"), null);
      box.remove();
    }
    latest = false;
    const forbidden = await mount();
    const refused = forbidden.save.onclick();
    reject({code: "actor_required"});
    await refused;
    assert.match(content(forbidden.box), /職員認証/);
    assert.equal(forbidden.box.querySelector(".transcript-review-tools"), null);
    forbidden.box.remove();
    const old = await mount();
    const saving = old.save.onclick();
    old.box.remove();
    sandbox.audioForget();
    const current = await mount();
    for (const extra of [{visit_id: 42}, {patient_id: 8}]) {
      const {box} = sandbox.visitTranscript({...VISIT, ...extra}, PATIENT);
      document.body.append(saved.parts.keep(box));
    }
    await settle();
    otherCalls = 0;
    complete();
    await saving;
    await settle();
    assert.equal(content(current.box.querySelector(".transcript-text")).trim(), "合成の訂正");
    assert.equal(otherCalls, 0);
    current.box.remove();
    latest = false;
    const overlap = await mount();
    const committed = overlap.save.onclick();
    let finishRead;
    delayed = new Promise(resolve => {finishRead = resolve;});
    complete();
    await settle();
    await sandbox.visitTranscriptRefresh(41);
    finishRead();
    await committed;
    assert.equal(content(overlap.box.querySelector(".transcript-text")).trim(), "合成の訂正");
    assert.doesNotMatch(content(overlap.box), /更新しています/);
    assert.equal(overlap.refresh.disabled, false);
    overlap.box.remove();
    latest = false;
    const stale = await mount();
    const pending = stale.save.onclick();
    unavailable = true;
    complete();
    await pending;
    assert.equal(stale.box.querySelector(".transcript-text"), null);
    assert.match(content(stale.box), /保存しました.*更新/);
    unavailable = false;
    stale.refresh.onclick();
    await settle();
    assert.equal(content(stale.box.querySelector(".transcript-text")).trim(), "合成の訂正");
  } finally {
    restore(saved, reads);
  }
}

module.exports = [
  collected("corrections survive concurrent manual and automatic refreshes", checkCorrectionRefreshOrder),
  collected("correction locks all recording editors until the list reloads", checkReviewSaveReload),
  collected("V6-6 checkTranscriptLeavesWithVisit", checkTranscriptLeavesWithVisit),
  collected("V6-1 checkStatesSayWhatIsKnown", checkStatesSayWhatIsKnown),
  collected("V6-2 checkStatementsArePagedAndMarked", checkStatementsArePagedAndMarked),
  collected("V6-3 checkOneStatementIsHeardAndStops", checkOneStatementIsHeardAndStops),
  collected("V6-4 checkSoundThatMayNotBeHeard", checkSoundThatMayNotBeHeard),
  collected("V6-5 checkOpenBringsOneStatementIntoView", checkOpenBringsOneStatementIntoView),
  collected("retry after switching recordings", checkRecordingSwitchAfterFailure),
  collected("S9-13 checkOnlyTheLatestPointerDraws", checkOnlyTheLatestPointerDraws),
  collected("V6-7 checkFoldingStopsOnlyItsStatement", checkFoldingStopsOnlyItsStatement),
  collected("review retries preserve failed corrections and honor access changes", checkReviewRetryDuringCorrection),
  collected("review tools retry", checkReviewToolsRetryReadsAgain),
  collected("review filter hides rows", checkReviewFilterHidesRows),
  collected("saved corrections in the list", checkSavedCorrectionsAreListed),
  collected("candidate links verify the displayed and latest statement before marking a quote", checkConfirmedSource),
  collected("assigned speakers in the list", checkAssignedSpeakersAreListed),
  collected("going back a little keeps the place", checkGoingBackKeepsThePlace),
];
