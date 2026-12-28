"use strict";
// 訪問の会話の文字と、選んだ発言の音（#1421 #1422）: 録音ごとに時刻つきの発言を並べ、選んだ発言だけを聞く。
// 文字は同意を取り消した後も、音声を消した後も読める。音は選んだ1つの発言の分だけを10秒ずつ受け取り、Web Audio で
// 鳴らして捨てる。端末のどこにも残さない（ブラウザの保存領域・キャッシュ・Blob の URL を使わない）。
// 画面を離れる・別の患者へ移る・同意を取り消すと止める。話者の推測は出さない。
// 薬局側は visitTranscriptMarks に、発言の中の薬・数・日付の位置を返す関数を登録できる（無ければ文字だけ出す）。

// ({patient, visit, audio, version}) => Promise<{<n>: [{start, end, kind, match}]}>, all four being ids as the
// transcript routes take them; kind is drug, number or date, and start/end count characters of the statement's text.
let visitTranscriptMarks = null;

const TRANSCRIPT_STATE = {
  queued: "文字にする順番待ちです。",
  unprocessed: "まだ文字にしていません。",
  running: "文字にしています。",
  failed: "文字にできませんでした。訪問メモを入力できます。",
  offsite_excluded: "この Mac の外のバックアップから戻したため、会話の文字はありません。",
  silent: "会話の声は見つかりませんでした。",
  recording: "録音中です。止めたあとで文字にします。",
};
const TRANSCRIPT_GAP = "この録音には届いていない区間があります。";
// Why the sound is gone is never told apart: a period that ran out and a withdrawn consent read the same.
const TRANSCRIPT_GONE = "音声は保存期間が過ぎたか取り消されたため聞けません。";
const TRANSCRIPT_CHANGED = "会話の文字が新しくなりました。「会話の文字を更新する」を押してください。";
// The text and the sound are for a signed-in staff member's device (owner, 2026-12-24).
const TRANSCRIPT_SIGN_IN = "会話の文字と音声は、職員認証でサインインした端末で見られます。";
const TRANSCRIPT_MARK = {drug: "薬", number: "数", date: "日付"};
const transcriptTime = sample => audioClock(Math.max(0, Math.floor(sample / AUDIO_RATE)));

// Only one statement plays at a time. Stopping it invalidates pending reads and timers.
const transcriptPlayer = {
  turn: 0, context: null, sources: [], abort: null, owner: null, onStop: null, watch: null, check: null, rate: 1,
  lastPlay: null,
  setRate(rate) {
    this.rate = Number(rate) > 0 ? Number(rate) : 1;
    for (const source of this.sources) {
      try { if (source.playbackRate) source.playbackRate.value = this.rate; } catch {/* ended */}
    }
  },
  stop() {
    this.turn += 1;
    for (const source of this.sources) {try {source.stop();} catch {/* already ended */}}
    this.sources = [];
    this.abort?.abort();
    this.context?.close().catch(() => {});
    if (this.watch != null) clearInterval(this.watch);
    if (this.check) audioWatch(this.check, false);
    document.removeEventListener("visibilitychange", transcriptAway);
    globalThis.removeEventListener?.("pagehide", transcriptAway);
    const done = this.onStop;
    Object.assign(this, {context: null, abort: null, owner: null, onStop: null, watch: null, check: null});
    done?.();
  },
};
function transcriptAway(event) {
  if (event.type === "pagehide" || document.visibilityState === "hidden") transcriptPlayer.stop();
}
// 16-bit little-endian mono samples from the board's base64, as the -1…1 floats a buffer holds.
function transcriptSamples(text) {
  const bytes = atob(text);
  const out = new Float32Array(bytes.length >> 1);
  for (let i = 0; i < out.length; i++) {
    const value = bytes.charCodeAt(2 * i) | (bytes.charCodeAt(2 * i + 1) << 8);
    out[i] = (value >= 0x8000 ? value - 0x10000 : value) / 0x8000;
  }
  return out;
}
const transcriptWait = ms => new Promise(resolve => setTimeout(resolve, Math.max(0, ms)));

// Every transcript on screen, so a withdrawn consent or a finished recording can draw them again.
function visitTranscriptRefresh(visitId = null) {
  audioForget();
  for (const item of [...transcriptBoxes]) {
    if (visitId == null || item.visitId === visitId) item.reload();
  }
}
// The consent was taken back: no sound plays on, and every list is read again (its text stays).
function visitTranscriptStop() {
  transcriptPlayer.stop();
  visitTranscriptRefresh();
}
// The transcript of a visit that is on screen, for a part of the page that points at one statement.
function visitTranscriptFor(visitId) {
  for (const item of transcriptBoxes) {
    const box = item.box;
    if (item.visitId === visitId && audioShown(box) && !box.closest("details:not([open])") &&
        box.checkVisibility?.() !== false) return item.api;
  }
  return null;
}

// Text with marks at character ranges; a range that overlaps an earlier one is left out.
function transcriptText(text, ranges) {
  const out = el("span", null, "transcript-text");
  // Positions count characters as the board counts them, so one outside the basic plane (𠮷) is one, not two.
  const chars = Array.from(text), cut = (from, to) => chars.slice(from, to).join("");
  const taken = [];
  for (const range of ranges) {
    const start = Math.max(0, range.start | 0), end = Math.min(chars.length, range.end | 0);
    if (end > start && !taken.some(item => item.start < end && start < item.end)) taken.push({...range, start, end});
  }
  taken.sort((a, b) => a.start - b.start);
  let at = 0;
  for (const range of taken) {
    if (range.start > at) out.append(cut(at, range.start));
    const part = cut(range.start, range.end);
    if (range.focus) out.append(el("mark", part, "transcript-focus"));
    else {
      const unmatched = range.match === false;
      const mark = el("mark", part, `transcript-mark is-${TRANSCRIPT_MARK[range.kind] ? range.kind : "other"}${unmatched ? " is-unmatched" : ""}`);
      out.append(mark);
      // Not by colour alone: the wavy underline is explained once per recording, and the words are read out here.
      if (unmatched) out.append(el("span", "（処方と辞書に見つからない語）", "sr-only"));
    }
    at = range.end;
  }
  if (at < chars.length) out.append(cut(at));
  return out;
}

// The statements of one visit's recordings; mounted where the visit is open. Shows nothing for a visit without
// any recording or kept text. open(ref) brings one statement into view, marks the words and moves the focus there.
function visitTranscript(visit, patient) {
  const box = el("section", null, "visit-transcript", {hidden: true, "aria-label": "会話の文字", tabIndex: -1});
  const head = el("div", null, "visit-transcript-head", el("h4", "会話の文字"));
  const list = el("div", null, "visit-transcript-list");
  const message = el("p", "", "hc-quiet", {role: "status", tabIndex: -1});
  box.append(head, message, list);
  const reads = panelReads();
  let loaded = null; // Promise of the drawn recordings: [{row, items, next, rows: Map(n → li), marks}]

  // The visit names its patient; the patient object may be only what the screen had at hand.
  const params = extra => ({patient: visit.patient_id, visit: visit.visit_id, ...extra});
  const say = text => {message.textContent = text;};

  async function reload() {
    const {signal, current} = reads.begin(() => box.isConnected);
    loaded = (async () => {
      let data, refused = null;
      try {
        data = await api("hc/transcript", params(), {signal});
      } catch (error) {
        data = null; refused = error?.code;
      }
      if (!current()) return null;
      if (refused === "auth_required" || refused === "actor_required") {
        // This visit has a recording, but this device may not see it: one line says where it can be seen.
        list.replaceChildren();
        head.replaceChildren(el("h4", "会話の文字"));
        say(TRANSCRIPT_SIGN_IN);
        box.hidden = false;
        return null;
      }
      if (!Array.isArray(data?.recordings)) {
        // A failed read keeps what is on screen; a first read that fails shows nothing.
        if (!list.children.length) box.hidden = true;
        return null;
      }
      if (transcriptPlayer.owner && box.contains(transcriptPlayer.owner)) transcriptPlayer.stop();
      const drawn = data.recordings.map(row => ({row, items: [], next: null, rows: new Map(), marks: null, signal, current}));
      list.replaceChildren(...drawn.map(drawRecording));
      box.hidden = !drawn.length;
      // A text still being made, or one that changed under a pointer, is read again from here.
      head.replaceChildren(el("h4", "会話の文字"),
        el("button", "会話の文字を更新する", "text-button", {type: "button", onclick: () => {say(""); reload();}}));
      await Promise.all(drawn.filter(item => item.row.state === "ready").map(item => more(item)));
      return drawn;
    })().catch(() => null);
    return loaded;
  }

  function drawRecording(item) {
    const {row} = item;
    const section = el("section", null, "transcript-recording", {"aria-label": `${fmt(row.created_at, {hour: "2-digit", minute: "2-digit"})} からの録音`});
    item.section = section;
    section.append(el("p", `${fmt(row.created_at, {month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit"})} からの録音 ・ ${transcriptTime(row.samples)}`, "transcript-recording-head"));
    if (TRANSCRIPT_STATE[row.state]) section.append(el("p", TRANSCRIPT_STATE[row.state], "state-note"));
    if (row.state === "unprocessed" && !row.retryable) {
      section.append(el("p", "準備が整ったら「会話の文字を更新する」を押し、「文字にする」を選んでください。訪問メモも入力できます。", "state-note"));
    }
    if (row.has_gap) section.append(el("p", TRANSCRIPT_GAP, "state-note"));
    if (row.retryable) section.append(el("div", null, "schedule-buttons",
      el("button", row.state === "unprocessed" ? "文字にする" : "もう一度文字にする", "button", {type: "button", onclick: event => retry(row, event.currentTarget)})));
    if (row.state === "ready") {
      if (!row.playable) section.append(el("p", TRANSCRIPT_GONE, "state-note"));
      item.legend = el("p", "波線の語は処方と辞書に見つからない語です。", "hc-quiet", {hidden: true});
      item.ol = el("ol", null, "transcript-segments");
      section.append(item.legend, item.ol);
      if (typeof transcriptTriageBar === "function" || typeof speakerRoleAssignmentPanel === "function") {
        const tools = el("details", null, "hc-details transcript-review-tools", el("summary", "要確認箇所・話者の確認"));
        const toolsBody = el("div");
        tools.append(toolsBody);
        let mounted = false;
        tools.ontoggle = async () => {
          if (!tools.open || mounted) return;
          mounted = true;
          const nodes = [];
          const playSegment = n => {
            const seg = item.items.find(s => s.n === n);
            const btn = item.rows.get(n)?.querySelector(".transcript-play");
            if (seg && btn) listen(item, seg, btn);
          };
          const [marksRes] = await Promise.all([
            api("hc/transcript-marks", params({audio: row.audio_id, version: row.version})).catch(() => null),
          ]);
          if (!item.current() || !tools.isConnected) return;
          if (typeof transcriptTriageBar === "function") {
            nodes.push(transcriptTriageBar({
              visit,
              patient,
              audioId: row.audio_id,
              version: row.version,
              segments: item.items,
              speakerData: item.speakerPage || null,
              marks: marksRes?.marks || [],
              hasGap: row.has_gap,
              hasMorePages: item.next != null,
              playable: row.playable,
              onJumpSegment: ref => {
                const seg = item.rows.get(ref.segment_n);
                seg?.focus?.();
                seg?.scrollIntoView?.({block: "nearest"});
              },
              onCorrected: () => reload(),
              playbackControl: {
                playSegment,
                seekBack: () => {
                  const last = transcriptPlayer.lastPlay;
                  if (last && last.item === item && last.play.isConnected) {
                    transcriptPlayer.stop();
                    listen(last.item, last.segment, last.play);
                  }
                },
                setRate: r => transcriptPlayer.setRate(r),
              },
            }));
          }
          if (typeof speakerRoleAssignmentPanel === "function") {
            nodes.push(speakerRoleAssignmentPanel({
              visit,
              patient,
              audioId: row.audio_id,
              version: row.version,
              playable: row.playable,
              onPlaySegment: ref => playSegment(ref?.segment_n ?? ref),
              onUpdated: () => reload(),
            }));
          }
          toolsBody.replaceChildren(...nodes);
        };
        section.append(tools);
      }
    }
    return section;
  }

  // Reads the next page (100) of statements, with their marks the first time. A page already being read is shared, so
  // two pointers that need it read it once.
  function more(item, pointer = null) {
    // A newer pointer can take over the same page. Initial and manual reads stay independent of pointers.
    if (!item.loading || item.pointer !== null) item.pointer = pointer;
    if (!item.loading) item.loading = readPage(item).finally(() => {item.loading = null;});
    return item.loading;
  }
  async function readPage(item) {
    const current = () => item.current() && (item.pointer === null || item.pointer === opening);
    if (!current()) return false;
    const failed = error => {
      if (!current()) return false;
      item.pageProblem = error?.code === "not_found" ? TRANSCRIPT_CHANGED : "会話の文字を読めませんでした。「会話の文字を更新する」を押してください。";
      if (item.more) item.more.disabled = false;
      say(item.pageProblem);
      return false;
    };
    let page;
    const pageAfter = item.items.length ? item.items[item.items.length - 1].n : null;
    try {
      page = await api("hc/transcript-segments", params({audio: item.row.audio_id, version: item.row.version,
        after: pageAfter}), {signal: item.signal});
    } catch (error) {return failed(error);}
    if (!current()) return false;
    if (!Array.isArray(page?.items)) return failed();
    if (typeof fetchPageSpeakers === "function" && item.row.diarization_state && item.row.diarization_state !== "none") {
      item.speakerPage = await fetchPageSpeakers(
        params({audio: item.row.audio_id, version: item.row.version, after: pageAfter, limit: 100}),
        {signal: item.signal},
      );
      if (!current()) return false;
    }
    if (item.marks === null) item.marks = await transcriptMarks(item.row);
    if (!current()) return false;
    item.items.push(...page.items);
    item.next = page.next;
    for (const segment of page.items) item.ol.append(drawSegment(item, segment));
    if (item.pageProblem && message.textContent === item.pageProblem) say("");
    item.pageProblem = null;
    item.more?.remove();
    item.more = item.next == null ? null : el("button", "続きの発言を読む", "text-button transcript-more", {type: "button",
      onclick: async event => {event.currentTarget.disabled = true; await more(item);}});
    if (item.more) item.ol.after(item.more);
    return true;
  }

  async function transcriptMarks(row) {
    if (typeof visitTranscriptMarks !== "function") return {};
    try {
      const marks = await visitTranscriptMarks({patient: visit.patient_id, visit: visit.visit_id, audio: row.audio_id,
        version: row.version});
      return marks && typeof marks === "object" ? marks : {};
    } catch {
      return {};
    }
  }

  function drawSegment(item, segment, focus = null) {
    const marks = Array.isArray(item.marks[segment.n]) ? item.marks[segment.n] : [];
    if (marks.some(mark => mark.match === false)) item.legend.hidden = false;
    const ranges = focus ? [{...focus, focus: true}, ...marks] : marks;
    const li = el("li", null, "transcript-segment", {tabIndex: -1});
    li.dataset.n = String(segment.n);
    li.append(el("span", transcriptTime(segment.start_sample), "transcript-time"));
    if (typeof audioSpeakerBadge === "function" && item.speakerPage) {
      const badge = audioSpeakerBadge(item.speakerPage.spans_by_segment?.[segment.n] || null, {
        recordingIndex: item.index ?? 0,
        diarizationState: item.speakerPage.diarization_state,
        hasGap: item.row.has_gap,
        host: li,
      });
      if (badge) li.append(badge);
    }
    li.append(transcriptText(segment.text, ranges));
    if (item.row.playable) {
      const play = el("button", `${transcriptTime(segment.start_sample)} から聞く`, "text-button transcript-play", {type: "button"});
      play.onclick = () => listen(item, segment, play);
      li.append(play);
    }
    const old = item.rows.get(segment.n);
    if (old) {old.before(li); old.remove();}
    item.rows.set(segment.n, li);
    return li;
  }

  // The details whose closure hides this button, or null if it is already hidden.
  function playbackPanels(play) {
    if (!audioShown(play) || document.visibilityState === "hidden") return null;
    const panels = [];
    for (let node = play; node.parentElement; node = node.parentElement) {
      const panel = node.parentElement;
      if (!panel.matches("details")) continue;
      // Only the first summary among direct children stays visible when folded.
      if (node.matches("summary") && [...panel.children].find(child => child.matches("summary")) === node) continue;
      if (!panel.open) return null;
      panels.push(panel);
    }
    return panels;
  }

  function watchPlayback(play, turn) {
    let panels = [];
    const observer = typeof MutationObserver === "function" ? new MutationObserver(check) : null;
    function toggle() {check();}
    function release() {
      if (observer) observer.disconnect();
      else for (const panel of panels) panel.removeEventListener("toggle", toggle);
      panels = [];
    }
    // A screen change or clip response may run first. Drain pending changes before rebinding.
    // We only watch open panels, so adding a missing open means one folded and reopened.
    function check(records = observer?.takeRecords() || []) {
      if (turn !== transcriptPlayer.turn) return false;
      const next = playbackPanels(play);
      if (!next || records.some(record => record.oldValue === null && next.includes(record.target))) {
        transcriptPlayer.stop();
        return false;
      }
      // A visit run can borrow the same live controls and move them to another part of the page.
      if (next.length !== panels.length || next.some((panel, i) => panel !== panels[i])) {
        release();
        panels = next;
        for (const panel of panels) {
          if (observer) observer.observe(panel, {attributeFilter: ["open"], attributeOldValue: true});
          else panel.addEventListener("toggle", toggle);
        }
      }
      return true;
    }
    return {check, release};
  }

  async function listen(item, segment, play) {
    if (!playbackPanels(play)) return;
    const label = play.textContent;
    if (transcriptPlayer.owner === play) return transcriptPlayer.stop();
    transcriptPlayer.stop();
    // Made inside the tap: a phone's browser starts sound only from a person's action.
    const context = new AudioContext();
    const turn = transcriptPlayer.turn;
    const controller = new AbortController();
    const {check, release} = watchPlayback(play, turn);
    const disposeGuard = typeof guardPlaybackLifecycle === "function"
      ? guardPlaybackLifecycle(box, {
        onStop: () => transcriptPlayer.stop(),
        patientId: visit.patient_id,
        visitId: visit.visit_id,
        observeMutations: false,
      })
      : null;
    Object.assign(transcriptPlayer, {context, abort: controller, owner: play, check, lastPlay: {item, segment, play}, onStop: () => {
      disposeGuard?.();
      release();
      if (play.isConnected) play.textContent = label;
    }});
    if (!check()) return;
    audioWatch(check, true);
    transcriptPlayer.watch = setInterval(check, 1000);
    document.addEventListener("visibilitychange", transcriptAway);
    globalThis.addEventListener?.("pagehide", transcriptAway);
    play.textContent = "止める";
    const fetchClip = offset => api("hc/audio-clip", params({audio: item.row.audio_id, version: item.row.version,
      segment: segment.n, offset}), {signal: controller.signal});
    try {
      await audioWithin(Promise.resolve(context.resume?.()));
      if (!check()) return;
      let at = 0, pending = fetchClip(0);
      for (;;) {
        const clip = await pending;
        if (!check()) return;
        const samples = transcriptSamples(clip.pcm);
        const buffer = context.createBuffer(1, samples.length, clip.sample_rate);
        buffer.getChannelData(0).set(samples);
        const source = context.createBufferSource();
        source.buffer = buffer;
        if (source.playbackRate && transcriptPlayer.rate !== 1) source.playbackRate.value = transcriptPlayer.rate;
        source.connect(context.destination);
        at = Math.max(at, context.currentTime);
        source.start(at);
        at += buffer.duration;
        transcriptPlayer.sources.push(source);
        if (clip.next_offset == null) {
          source.onended = () => {if (turn === transcriptPlayer.turn) transcriptPlayer.stop();};
          return;
        }
        // The next 10 seconds are asked for shortly before these end, so at most two are held at once.
        await transcriptWait((at - context.currentTime - 2) * 1000);
        if (!check()) return;
        pending = fetchClip(clip.next_offset);
      }
    } catch (error) {
      if (turn !== transcriptPlayer.turn) return;
      transcriptPlayer.stop();
      // A recording that may no longer be heard is drawn again; why it is gone is not told apart.
      if (error?.code === "not_found") {
        say(TRANSCRIPT_GONE);
        reload();
      } else say("音声を受け取れませんでした。もう一度お試しください。");
    }
  }

  async function retry(row, button) {
    button.disabled = true;
    try {
      await hcPost("audio.transcribe", {visit: visit.visit_id, audio: row.audio_id, expected_version: row.version}, {quiet: true});
      say(row.state === "unprocessed" ? "文字にする順番待ちに入れました。" : "もう一度文字にする順番待ちに入れました。");
    } catch (error) {
      say(error.message);
    }
    await reload();
    message.focus({preventScroll: true});
  }

  // Opens one statement: ref is {audio_id, version, segment, start, end}; without a position the whole statement is
  // marked. False when it is not there any more. Only the latest ref draws and moves the focus: one that was still
  // being read when a newer came is dropped.
  let opening = 0;
  async function open(ref, active = () => true) {
    const turn = ++opening;
    const back = document.activeElement;
    const current = () => turn === opening && box.isConnected && active();
    const find = rows => rows?.find(({row}) => row.audio_id === ref.audio_id &&
      row.state === "ready" && row.version === ref.version);
    const problem = text => {
      box.hidden = false;
      say(text);
      message.scrollIntoView({block: "center"});
      message.focus({preventScroll: true});
      return false;
    };
    let drawn = await (loaded || reload());
    if (!current()) return false;
    let item = find(drawn);
    // A recording can be added or finished on another device. Check once on
    // demand, keeping the same list and the sign-in message on denied reads.
    if (item?.pageProblem && !item.items.length) {
      // Only a new click retries the initial page. A failed read during the
      // list refresh below reports its own error without an immediate retry.
      await more(item, turn);
      if (!current() || !item.current()) return false;
    } else if (!item && message.textContent !== TRANSCRIPT_SIGN_IN) {
      say("");
      drawn = await reload();
      if (!current()) return false;
      item = find(drawn);
    }
    if (!item) return problem(drawn ? TRANSCRIPT_CHANGED :
      message.textContent || "会話の文字を読み込めませんでした。もう一度、元の発言を開いてください。");
    if (!item.items.length && item.pageProblem) return problem(item.pageProblem);
    while (!item.items.some(segment => segment.n === ref.segment) && item.next != null && item.next < ref.segment) {
      // A newer pointer came: this one reads no further page.
      if (!current()) return false;
      const ok = await more(item, turn);
      if (!current() || !item.current()) return false;
      if (!ok) return item.pageProblem ? problem(item.pageProblem) : false;
    }
    if (!current() || !item.current()) return false;
    const segment = item.items.find(entry => entry.n === ref.segment);
    if (!segment) return problem(TRANSCRIPT_CHANGED);
    const placed = Number.isInteger(ref.start) && Number.isInteger(ref.end) && ref.end > ref.start;
    const li = drawSegment(item, segment, placed ? {start: ref.start, end: ref.end}
      : {start: 0, end: Array.from(segment.text).length});
    if (back && back !== document.body) {
      li.append(el("button", "欄に戻る", "text-button", {type: "button", onclick: event => {
        event.currentTarget.remove();
        back.focus?.();
      }}));
    }
    box.hidden = false;
    li.scrollIntoView({block: "center"});
    li.focus({preventScroll: true});
    return true;
  }

  // A run owns one list even when it is empty or still loading. Ordinary
  // statement links must continue to find only lists visible on screen.
  function forDraft(patientId, visitId) {
    if (visitId !== visit.visit_id || patientId !== visit.patient_id || !box.isConnected) return null;
    const first = loaded;
    if (!first) reload();
    else first.then(rows => {
      if (!rows && first === loaded && box.hidden && box.isConnected) reload();
    });
    return handle;
  }
  const handle = {box, open, forDraft};
  box.visitTranscript = handle;
  audioObserve(transcriptBoxes, {box, visitId: visit.visit_id, reload, api: handle, cancel() {
    ++opening;
    reads.cancel();
    loaded = null;
  }});
  reload();
  return handle;
}

// The recording controls and the statements of one visit, as one block; the visit run borrows it while it is open.
function visitVoice(visit, patient) {
  const node = el("div", null, "visit-voice", visitRecorder(visit, patient), visitTranscript(visit, patient).box);
  node.dataset.visit = String(visit.visit_id);
  return node;
}
// The run shows the block already open for this visit near its top, and puts it back where it was when it closes,
// so one visit never has two recorders on one screen.
function visitVoiceBorrow(host, visit, patient) {
  const found = [...host.querySelectorAll(".visit-voice")].find(node => node.dataset.visit === String(visit.visit_id));
  if (!found) return {node: visitVoice(visit, patient), giveBack() {}};
  const place = el("span", null, "", {hidden: true});
  found.before(place);
  return {node: found, giveBack() {
    if (place.isConnected && place.parentNode) {place.before(found); place.remove();}
  }};
}
