"use strict";
// 訪問の会話の文字と、選んだ発言の音（#1421 #1422）: 録音ごとに時刻つきの発言を並べ、選んだ発言だけを聞く。
// 文字は同意を取り消した後も、音声を消した後も読める。音は選んだ1つの発言の分だけを10秒ずつ受け取り、Web Audio で
// 鳴らして捨てる。端末のどこにも残さない（ブラウザの保存領域・キャッシュ・Blob の URL を使わない）。
// 画面を離れる・別の患者へ移る・同意を取り消すと止める。話者の推測は出さない。
// 職種モジュール側は visitTranscriptMarks に、発言の中の薬・数・日付の位置を返す関数を登録できる（無ければ文字だけ出す）。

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
const TRANSCRIPT_SOURCE_CHANGED = "発言が更新されました。「会話の文字を更新する」を押してから、候補を再読み込みしてください。";
const TRANSCRIPT_SOURCE_UNREAD = "発言の最新版を確認できませんでした。もう一度、元の発言を開いてください。";
// The text and the sound are for a signed-in staff member's device (owner, 2026-12-24).
const TRANSCRIPT_SIGN_IN = "会話の文字と音声は、職員認証でサインインした端末で見られます。";
const TRANSCRIPT_MARK = {drug: "薬", number: "数", date: "日付"};
const transcriptTime = sample => audioClock(Math.max(0, Math.floor(sample / AUDIO_RATE)));

// Only one statement plays at a time. Stopping it invalidates pending reads and timers.
const transcriptPlayer = {
  turn: 0, context: null, sources: [], entries: [], nextAt: 0, wakePrefetch: null,
  abort: null, owner: null, onStop: null, watch: null, check: null, rate: 1,
  lastPlay: null, // {item, segment, play, from, at}: seconds into the statement where it began and where it stopped
  // Seconds of the statement heard so far. Sound played faster or slower counts by its own length, not by the clock.
  position() {
    const now = this.context?.currentTime || 0;
    return this.entries.reduce((sum, entry) => sum + (now >= entry.endTime ? entry.buffer.duration
      : now <= entry.startTime ? 0
        : Math.min(entry.buffer.duration, entry.consumedBuffer + (now - entry.lastRateAt) * entry.rate)), this.lastPlay.from);
  },
  setRate(rate) {
    const nextRate = Number(rate) > 0 ? Number(rate) : 1;
    if (nextRate === this.rate) return;
    this.rate = nextRate;
    const context = this.context;
    if (!context || !this.entries.length) return;
    const now = context.currentTime || 0;
    let cursor = now;
    const keptSources = [];
    for (const entry of this.entries) {
      if (now >= entry.endTime) {
        keptSources.push(entry.source);
        continue;
      }
      if (now >= entry.startTime) {
        const elapsedWall = Math.max(0, now - entry.lastRateAt);
        entry.consumedBuffer = Math.min(entry.buffer.duration, entry.consumedBuffer + elapsedWall * entry.rate);
        entry.lastRateAt = now;
        entry.rate = nextRate;
        const remainingBuffer = Math.max(0, entry.buffer.duration - entry.consumedBuffer);
        if (entry.source.playbackRate) {
          try {entry.source.playbackRate.value = nextRate;} catch {/* ended */}
        }
        entry.endTime = now + remainingBuffer / nextRate;
        cursor = Math.max(cursor, entry.endTime);
        keptSources.push(entry.source);
      } else {
        const old = entry.source;
        const oldEnded = old.onended;
        old.onended = null;
        try {old.stop();} catch {/* already ended */}
        const fresh = context.createBufferSource();
        fresh.buffer = entry.buffer;
        if (fresh.playbackRate) fresh.playbackRate.value = nextRate;
        fresh.connect(context.destination);
        const startAt = Math.max(cursor, now);
        fresh.start(startAt);
        if (oldEnded) fresh.onended = oldEnded;
        entry.source = fresh;
        entry.startTime = startAt;
        entry.lastRateAt = startAt;
        entry.consumedBuffer = 0;
        entry.rate = nextRate;
        entry.endTime = startAt + entry.buffer.duration / nextRate;
        cursor = entry.endTime;
        keptSources.push(fresh);
      }
    }
    this.sources = keptSources;
    this.nextAt = Math.max(cursor, now);
    this.wakePrefetch?.("rate_changed");
  },
  stop() {
    this.turn += 1;
    if (this.entries.length && this.lastPlay) this.lastPlay.at = this.position();
    this.wakePrefetch?.("stopped");
    for (const source of this.sources) {try {source.stop();} catch {/* already ended */}}
    this.sources = [];
    this.entries = [];
    this.nextAt = 0;
    this.wakePrefetch = null;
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
function transcriptWaitCancelable(ms, turn) {
  return new Promise(resolve => {
    let settled = false;
    const done = reason => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      if (transcriptPlayer.wakePrefetch === wake) transcriptPlayer.wakePrefetch = null;
      resolve(reason);
    };
    const wake = (reason = "rate_changed") => done(reason);
    const timer = setTimeout(() => done("elapsed"), Math.max(0, ms));
    if (turn === transcriptPlayer.turn) transcriptPlayer.wakePrefetch = wake;
  });
}

// Every transcript on screen, so a withdrawn consent or a finished recording can draw them again.
function visitTranscriptRefresh(visitId = null, {meetingId = null, correctedPatient = null} = {}) {
  audioForget();
  const pending = [];
  for (const item of [...transcriptBoxes]) {
    if (correctedPatient != null && item.patientId !== correctedPatient) continue;
    if (meetingId != null) {
      if (item.meetingId === meetingId) pending.push(item.reload());
    } else if (visitId == null || item.visitId === visitId) {
      pending.push(item.reload(correctedPatient != null));
    }
  }
  return Promise.all(pending);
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

// Marks and quotes count characters of the recognized text. On a corrected statement they move to the confirmed text:
// a mark on replaced words is dropped, because it was made for the old words; a quote covers the whole replacement.
// A quote that already counts the confirmed text says so (confirmed).
function transcriptShownRange(range, segment) {
  if (!segment.is_corrected || range.confirmed) return range;
  const parts = (segment.position_map || []).filter(part => part.raw_start < range.end && range.start < part.raw_end);
  if (!parts.length || (!range.focus && parts.some(part => part.kind === "corrected"))) return null;
  const first = parts[0], last = parts[parts.length - 1];
  return {...range,
    start: first.confirmed_start + (first.kind === "corrected" ? 0 : Math.max(0, range.start - first.raw_start)),
    end: last.confirmed_end - (last.kind === "corrected" ? 0 : Math.max(0, last.raw_end - range.end))};
}

// Shared statements renderer for one visit's or conference's recordings; mounted where the target is open.
// Shows nothing without any recording or kept text. open(ref) brings one statement into view, marks the words and moves focus.
function createTranscript(target, patient, isMeeting) {
  const patientId = target.patient_id ?? patient?.patient_id;
  const targetId = isMeeting ? target.meeting_id : target.visit_id;
  const actor = hc.actor;
  const sameTarget = () => hc.actor === actor && (target.patient_id ?? patient?.patient_id) === patientId &&
    (isMeeting ? target.meeting_id : target.visit_id) === targetId;
  const targetParam = isMeeting ? {meeting: targetId} : {visit: targetId};
  const box = el("section", null, isMeeting ? "visit-transcript meeting-transcript" : "visit-transcript",
    {hidden: true, "aria-label": "会話の文字", tabIndex: -1});
  const activeBox = () => box.isConnected && sameTarget();
  const head = el("div", null, "visit-transcript-head", el("h4", "会話の文字"));
  const list = el("div", null, "visit-transcript-list");
  const message = el("p", "", "hc-quiet", {role: "status", tabIndex: -1});
  if (typeof audioContextBanner === "function") {
    box.append(audioContextBanner({...target, context_kind: isMeeting ? "meeting" : "visit"}, patient));
  }
  box.append(head, message, list);
  // Keep the displayed pages usable until a replacement list is accepted.
  const reads = panelReads(), pages = panelReads();
  let opening = 0;
  let displayed = null, saveTurn = 0, posting = false, needsCorrectionRead = false;
  let loaded = null; // Promise of the drawn recordings: [{row, items, next, rows: Map(n → li), marks}]

  // 訂正後は録音一覧全体を読み直す。応答待ちの間にほかの録音で入力を始めさせない。
  let savingBar = null;
  const refresh = el("button", "会話の文字を更新する", "text-button", {type: "button", onclick: () => {
    if (savingBar) return;
    say("");
    reload();
  }});
  function setSavingBar(bar) {
    savingBar = bar;
    refresh.disabled = Boolean(bar);
    for (const other of list.querySelectorAll(".transcript-triage-bar")) {
      other.setOtherSaving(Boolean(bar && other !== bar));
    }
  }

  const params = extra => ({patient: patientId, ...targetParam, ...extra});
  const say = text => {message.textContent = text;};

  const requiresSignIn = code => code === "auth_required" || code === "actor_required";
  // A read started during a save must not replace the editor even after the save fails.
  function canReplaceEditor() {
    const turn = saveTurn, duringSave = posting;
    return () => !duringSave && turn === saveTurn;
  }

  function clearList() {
    ++opening;
    if (transcriptPlayer.owner && box.contains(transcriptPlayer.owner)) transcriptPlayer.stop();
    pages.cancel();
    displayed = null;
    list.replaceChildren();
  }
  function signIn() {
    const focused = box.contains(document.activeElement);
    reads.cancel();
    clearList();
    loaded = Promise.resolve(null);
    needsCorrectionRead = false;
    head.replaceChildren(el("h4", "会話の文字"));
    say(TRANSCRIPT_SIGN_IN);
    box.hidden = false;
    if (focused) message.focus();
  }
  async function reload(corrected = false) {
    if (!sameTarget()) return null;
    if (corrected) {
      if (posting || message.textContent === TRANSCRIPT_SIGN_IN) return null;
      clearList();
      needsCorrectionRead = true;
      head.replaceChildren(el("h4", "会話の文字"), refresh);
      box.hidden = false;
      say("訂正を保存しました。会話の文字を更新しています…");
    }
    const canReplace = canReplaceEditor();
    const request = reads.begin(activeBox);
    loaded = (async () => {
      let data, refused = null;
      try {
        data = await api("hc/transcript", params(), {signal: request.signal});
      } catch (error) {
        data = null; refused = error?.code;
      }
      if (!request.current()) return null;
      if (requiresSignIn(refused)) {
        // This target has a recording, but this device may not see it: one line says where it can be seen.
        signIn();
        return null;
      }
      if (!canReplace()) return displayed;
      if (!Array.isArray(data?.recordings)) {
        // A failed read keeps what is on screen; a first read that fails shows nothing.
        if (needsCorrectionRead) say("訂正を保存しました。最新の会話を取得できませんでした。「会話の文字を更新する」を押してください。");
        else if (!list.children.length) box.hidden = true;
        return null;
      }
      if (transcriptPlayer.owner && box.contains(transcriptPlayer.owner)) transcriptPlayer.stop();
      if (needsCorrectionRead || message.textContent === TRANSCRIPT_SIGN_IN) say("");
      needsCorrectionRead = false;
      const {signal, current} = pages.begin(activeBox);
      const drawn = data.recordings.map((row, index) => ({row, index, items: [], next: null, rows: new Map(), marks: null, signal, current}));
      displayed = drawn;
      list.replaceChildren(...drawn.map(drawRecording));
      box.hidden = !drawn.length;
      // A text still being made, or one that changed under a pointer, is read again from here.
      head.replaceChildren(el("h4", "会話の文字"), refresh);
      await Promise.all(drawn.filter(item => item.row.state === "ready").map(item => more(item)));
      return current() ? drawn : null;
    })().catch(() => null);
    return loaded;
  }

  function drawRecording(item) {
    const {row} = item;
    const section = el("section", null, "transcript-recording", {"aria-label": `${fmt(row.created_at, {hour: "2-digit", minute: "2-digit"})} からの録音`});
    item.section = section;
    section.append(el("p", `${fmt(row.created_at, {month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit"})} からの録音 ・ ${transcriptTime(row.samples)}`, "transcript-recording-head"));
    if (TRANSCRIPT_STATE[row.state]) section.append(el("p", TRANSCRIPT_STATE[row.state], "state-note"));
    if (row.blocked_reason) section.append(el("p", HC_ERRORS[row.blocked_reason], "state-note"));
    else if (row.state === "unprocessed" && !row.retryable) {
      section.append(el("p", "準備が整ったら「会話の文字を更新する」を押し、「文字にする」を選んでください。訪問メモも入力できます。", "state-note"));
    }
    if (row.has_gap) section.append(el("p", TRANSCRIPT_GAP, "state-note"));
    if (row.retryable) section.append(el("div", null, "schedule-buttons",
      el("button", row.state === "unprocessed" ? "文字にする" : "もう一度文字にする", "button", {type: "button", onclick: event => retry(row, event.currentTarget)})));
    if (row.state === "ready") {
      if (!row.playable) section.append(el("p", TRANSCRIPT_GONE, "state-note"));
      item.legend = el("p", "波線の語は処方と辞書に見つからない語です。", "hc-quiet", {hidden: true});
      item.ol = el("ol", null, "transcript-segments");
      item.filterNote = el("div", null, "visit-transcript-head", {hidden: true});
      item.rolesNote = el("p", "以前に付けた話者の役割は、今の話者分離と照合できないため使っていません。「要確認箇所・話者の確認」で付け直してください。", "state-note", {hidden: true});
      section.append(item.rolesNote, item.legend, item.filterNote, item.ol);
      if (!isMeeting && (typeof transcriptTriageBar === "function" || typeof speakerRoleAssignmentPanel === "function")) {
        const tools = el("details", null, "hc-details transcript-review-tools", el("summary", "要確認箇所・話者の確認"));
        const toolsBody = el("div");
        tools.append(toolsBody);
        let mounted = false, reviewTurn = 0;
        tools.ontoggle = async () => {
          if (!tools.open || mounted || !item.current() || !tools.isConnected) return;
          mounted = true;
          const canReplace = canReplaceEditor(), attempt = ++reviewTurn;
          const current = () => attempt === reviewTurn && item.current() && tools.isConnected;
          const readReview = (path, extra, fallback) => api(path, params({
            audio: row.audio_id, version: row.version, ...extra,
          }), {signal: item.signal}).catch(error => {
            if (current() && requiresSignIn(error?.code)) signIn();
            return fallback;
          });
          const nodes = [];
          const playSegment = n => {
            reveal(item, n);
            const seg = item.items.find(s => s.n === n);
            const btn = item.rows.get(n)?.querySelector(".transcript-play");
            if (seg && btn) listen(item, seg, btn);
          };
          const [marksRes, confirmedEntries] = await Promise.all([
            readReview("hc/transcript-marks", {}, null),
            Promise.all(item.items.map(async seg => {
              if (seg.confirmed_text != null || seg.correction_version != null || seg.latest_correction_version != null) {
                return [seg.n, {
                  raw_text: seg.raw_text ?? seg.text ?? "",
                  confirmed_text: seg.confirmed_text ?? seg.text ?? "",
                  active_corrections: Array.isArray(seg.active_corrections) ? seg.active_corrections : [],
                  inaudible_spans: Array.isArray(seg.inaudible_spans) ? seg.inaudible_spans : [],
                  needs_check_spans: Array.isArray(seg.needs_check_spans) ? seg.needs_check_spans : [],
                  correction_version: seg.correction_version ?? seg.latest_correction_version ?? 0,
                  latest_correction_version: seg.latest_correction_version ?? seg.correction_version ?? 0,
                  is_corrected: Boolean(seg.is_corrected ?? (seg.confirmed_text != null && seg.confirmed_text !== seg.text)),
                }];
              }
              const view = await readReview("hc/transcript-segment-confirmed", {segment: seg.n}, "__failed__");
              return [seg.n, view];
            })),
          ]);
          if (!current()) return;
          // Retrying the review data also replaces the editor. A failed save must keep it.
          if (item.triageBar && !canReplace()) return;
          const marksFailed = marksRes === null;
          let correctionsFailed = false;
          const corrections = {};
          for (const entry of confirmedEntries || []) {
            if (!entry) continue;
            if (entry[1] === "__failed__") {correctionsFailed = true; continue;}
            if (entry[1]) corrections[entry[0]] = entry[1];
          }
          if (marksFailed || correctionsFailed) {
            const retryBtn = el("button", "確認用データを再読込", "text-button", {
              type: "button",
              onclick: () => {mounted = false; tools.ontoggle();},
            });
            nodes.push(el("p", "録音中の印または訂正履歴の一部を取得できませんでした。", "state-note", " ", retryBtn));
          }
          if (typeof transcriptTriageBar === "function") {
            // A new bar starts without a filter.
            filterRows(item);
            const review = transcriptTriageBar({
              visit: target,
              patient,
              audioId: row.audio_id,
              version: row.version,
              segments: item.items,
              speakerData: item.speakerPage || null,
              marks: marksFailed ? null : (marksRes?.marks || []),
              segmentMarks: item.marks || {},
              corrections,
              analysisState: {
                marks: marksFailed ? "failed" : "ready",
                speakers: item.speakersFailed ? "failed" : "ready",
                terms: correctionsFailed ? "failed" : "ready",
              },
              hasGap: row.has_gap,
              hasMorePages: item.next != null,
              playable: row.playable,
              onFilterChange: filter => filterRows(item, filter.hiddenSegments),
              onJumpSegment: ref => {
                reveal(item, ref.segment_n);
                const seg = item.rows.get(ref.segment_n);
                seg?.focus?.();
                seg?.scrollIntoView?.({block: "nearest"});
              },
              onSavingChange: (busy, error) => {
                if (busy) {
                  if (savingBar || !item.current() || !review.isConnected || item.triageBar !== review) return false;
                  ++saveTurn;
                  posting = true;
                  setSavingBar(review);
                } else if (savingBar === review) {
                  posting = false;
                  if (item.current() && requiresSignIn(error?.code)) signIn();
                  setSavingBar(null);
                }
              },
              onCorrected: () => {
                posting = false;
                if (!sameTarget()) return;
                return visitTranscriptRefresh(targetId, {correctedPatient: patientId});
              },
              playbackControl: {
                playSegment,
                seekBack: seconds => {
                  const last = transcriptPlayer.lastPlay;
                  if (last && last.item === item && last.play.isConnected) {
                    transcriptPlayer.stop();
                    reveal(item, last.segment.n);
                    listen(last.item, last.segment, last.play, Math.max(0, last.at - seconds));
                  }
                },
                setRate: r => transcriptPlayer.setRate(r),
              },
            });
            review.setOtherSaving(Boolean(savingBar));
            item.triageBar = review;
            nodes.push(review);
          }
          if (typeof speakerRoleAssignmentPanel === "function") {
            nodes.push(speakerRoleAssignmentPanel({
              visit: target,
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

  // The review tools can be folded while their filter still hides rows, so the list itself says so and can show all.
  function filterRows(item, hidden = []) {
    const out = new Set(hidden);
    for (const [n, li] of item.rows) li.hidden = out.has(n);
    sayFilter(item);
  }
  function sayFilter(item) {
    const shown = [...item.rows.values()].filter(li => !li.hidden).length;
    item.filterNote.hidden = shown === item.rows.size;
    item.filterNote.replaceChildren(...(item.filterNote.hidden ? [] : [
      el("span", `絞り込み中です。${item.rows.size}件中${shown}件を表示しています。`, "hc-quiet"),
      el("button", "すべて表示", "text-button", {type: "button", onclick: () => item.triageBar.clearFilters()}),
    ]));
  }
  // A statement that is pointed at or heard is shown even when the filter left it out.
  function reveal(item, n) {
    const li = item.rows.get(n);
    if (!li?.hidden) return;
    li.hidden = false;
    sayFilter(item);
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
      if (requiresSignIn(error?.code)) {
        signIn();
        return false;
      }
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
    if (!isMeeting && typeof fetchPageSpeakers === "function" && item.row.diarization_state && item.row.diarization_state !== "none") {
      const speakers = await fetchPageSpeakers(
        params({audio: item.row.audio_id, version: item.row.version, after: pageAfter, limit: 100}),
        {signal: item.signal},
      );
      if (!current()) return false;
      const unread = !speakers.ok && speakers.diarization_state === "unavailable";
      if (unread) item.speakersFailed = true;
      // The pages of one result add up. A page that says the speakers may not be shown, or another result, does not.
      const before = item.speakerPage;
      const same = before && (unread || speakers.diarization_visible && before.diarization_id === speakers.diarization_id);
      item.speakerPage = same ? {...speakers, diarization_id: before.diarization_id,
        spans_by_segment: {...before.spans_by_segment, ...speakers.spans_by_segment}} : speakers;
    }
    if (item.marks === null) item.marks = await transcriptMarks(item.row);
    if (!current()) return false;
    if (page.roles_need_reassign) item.rolesNote.hidden = false;
    item.items.push(...page.items);
    item.next = page.next;
    for (const segment of page.items) item.ol.append(drawSegment(item, segment));
    sayFilter(item);
    if (item.pageProblem && message.textContent === item.pageProblem) say("");
    item.pageProblem = null;
    item.more?.remove();
    item.more = item.next == null ? null : el("button", "続きの発言を読む", "text-button transcript-more", {type: "button",
      onclick: async event => {event.currentTarget.disabled = true; await more(item);}});
    if (item.more) item.ol.after(item.more);
    return true;
  }

  async function transcriptMarks(row) {
    if (isMeeting || typeof visitTranscriptMarks !== "function") return {};
    try {
      const marks = await visitTranscriptMarks({patient: patientId, visit: targetId, audio: row.audio_id,
        version: row.version});
      return marks && typeof marks === "object" ? marks : {};
    } catch {
      return {};
    }
  }

  function shownText(segment) {
    return segment.is_corrected && typeof segment.confirmed_text === "string" ? segment.confirmed_text : segment.text;
  }
  function drawSegment(item, segment, focus = null) {
    const shown = ranges => ranges.map(range => transcriptShownRange(range, segment)).filter(Boolean);
    const marks = shown(Array.isArray(item.marks[segment.n]) ? item.marks[segment.n] : []);
    if (marks.some(mark => mark.match === false)) item.legend.hidden = false;
    const ranges = focus ? [...shown([{...focus, focus: true}]), ...marks] : marks;
    const li = el("li", null, "transcript-segment", {tabIndex: -1});
    li.dataset.n = String(segment.n);
    li.append(el("span", transcriptTime(segment.start_sample), "transcript-time"));
    // Speakers a person assigned come with the statement, also when no voices were told apart.
    const assigned = segment.speakers?.filter(span => span.source !== "unassigned");
    if (typeof audioSpeakerBadge === "function" && (assigned || item.speakerPage)) {
      const badge = audioSpeakerBadge(assigned || item.speakerPage.spans_by_segment?.[segment.n] || null, {
        recordingIndex: item.index ?? 0,
        diarizationState: assigned ? "ready" : item.speakerPage.diarization_state,
        hasGap: item.row.has_gap,
        host: li,
      });
      if (badge) li.append(badge);
    }
    li.append(transcriptText(shownText(segment), ranges));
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

  // from: seconds into the statement.
  async function listen(item, segment, play, from = 0) {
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
        patientId,
        visitId: isMeeting ? null : targetId,
        observeMutations: false,
      })
      : null;
    Object.assign(transcriptPlayer, {context, abort: controller, owner: play, check, entries: [], nextAt: 0,
      lastPlay: {item, segment, play, from, at: from}, onStop: () => {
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
      let pending = fetchClip(Math.floor(from * AUDIO_RATE));
      for (;;) {
        const clip = await pending;
        if (!check()) return;
        const samples = transcriptSamples(clip.pcm);
        const buffer = context.createBuffer(1, samples.length, clip.sample_rate);
        buffer.getChannelData(0).set(samples);
        const currentRate = transcriptPlayer.rate > 0 ? transcriptPlayer.rate : 1;
        const source = context.createBufferSource();
        source.buffer = buffer;
        if (source.playbackRate && currentRate !== 1) source.playbackRate.value = currentRate;
        source.connect(context.destination);
        const startAt = Math.max(transcriptPlayer.nextAt, context.currentTime || 0);
        const effDuration = buffer.duration / currentRate;
        source.start(startAt);
        const endAt = startAt + effDuration;
        transcriptPlayer.nextAt = endAt;
        transcriptPlayer.entries.push({
          source, buffer, startTime: startAt, endTime: endAt,
          lastRateAt: startAt, consumedBuffer: 0, rate: currentRate,
        });
        transcriptPlayer.sources.push(source);
        if (clip.next_offset == null) {
          source.onended = () => {if (turn === transcriptPlayer.turn) transcriptPlayer.stop();};
          return;
        }
        // The next 10 seconds are asked for shortly before these end, so at most two are held at once.
        for (;;) {
          const waitMs = (transcriptPlayer.nextAt - (context.currentTime || 0) - 2) * 1000;
          if (waitMs <= 0) break;
          const reason = await transcriptWaitCancelable(waitMs, turn);
          if (!check()) return;
          if (reason !== "rate_changed") break;
        }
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
      await hcPost("audio.transcribe", {...targetParam, audio: row.audio_id, expected_version: row.version}, {quiet: true});
      say(row.state === "unprocessed" ? "文字にする順番待ちに入れました。" : "もう一度文字にする順番待ちに入れました。");
    } catch (error) {
      say(error.message);
    }
    await reload();
    message.focus({preventScroll: true});
  }

  // Opens one statement: ref is {audio_id, version, segment, start, end}; without a position the whole statement is
  // marked. Without a statement the first one of the recording opens. False when it is not there any more. Only the latest ref draws and moves the focus: one that was still
  // being read when a newer came is dropped.
  async function open(ref, active = () => true) {
    const turn = ++opening;
    const back = document.activeElement;
    const current = () => turn === opening && box.isConnected && active();
    const first = ref.segment == null;
    const find = rows => rows?.find(({row}) => row.audio_id === ref.audio_id && row.version === ref.version &&
      (row.state === "ready" || first && row.state === "silent"));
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
    while (!first && !item.items.some(segment => segment.n === ref.segment) && item.next != null && item.next < ref.segment) {
      // A newer pointer came: this one reads no further page.
      if (!current()) return false;
      const ok = await more(item, turn);
      if (!current() || !item.current()) return false;
      if (!ok) return item.pageProblem ? problem(item.pageProblem) : false;
    }
    if (!current() || !item.current()) return false;
    if (first && item.row.state === "silent") {
      box.hidden = false;
      item.section.tabIndex = -1;
      item.section.scrollIntoView({block: "center"});
      item.section.focus({preventScroll: true});
      return true;
    }
    const segment = first ? item.items[0] : item.items.find(entry => entry.n === ref.segment);
    if (!segment) return problem(TRANSCRIPT_CHANGED);
    const placed = Number.isInteger(ref.start) && Number.isInteger(ref.end) && ref.end > ref.start;
    // Candidate offsets belong to one confirmed statement. Its cached row and the candidate may
    // both predate a correction on another device, even when the recording version is unchanged.
    if (!isMeeting && placed && ref.confirmed && ref.correction_version != null) {
      const latest = await api("hc/transcript-segment-confirmed", params({
        audio: ref.audio_id, version: ref.version, segment: segment.n,
      }), {signal: item.signal}).catch(() => null);
      if (!current() || !item.current()) return false;
      let issue = "";
      if (!latest || latest.patient_id !== patientId || latest.visit_id !== targetId ||
          latest.audio_id !== ref.audio_id || latest.transcript_version !== ref.version ||
          latest.segment_n !== segment.n) issue = TRANSCRIPT_SOURCE_UNREAD;
      else if (ref.correction_version !== (segment.correction_version ?? segment.latest_correction_version ?? 0) ||
          ref.correction_version !== latest.correction_version || latest.confirmed_text !== shownText(segment)) {
        issue = TRANSCRIPT_SOURCE_CHANGED;
      }
      if (issue) {
        if (item.rows.get(segment.n)?.querySelector(".transcript-focus")) drawSegment(item, segment);
        return problem(issue);
      }
      if ([TRANSCRIPT_SOURCE_CHANGED, TRANSCRIPT_SOURCE_UNREAD].includes(message.textContent)) say("");
    }
    const li = drawSegment(item, segment, placed ? {start: ref.start, end: ref.end, confirmed: ref.confirmed}
      : {start: 0, end: Array.from(segment.text).length});
    sayFilter(item);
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
  function forDraft(pid, vid) {
    if (isMeeting || vid !== targetId || pid !== patientId || !box.isConnected) return null;
    const first = loaded;
    if (!first) reload();
    else first.then(rows => {
      if (!rows && first === loaded && box.hidden && box.isConnected) reload();
    });
    return handle;
  }
  const handle = {box, open, forDraft};
  box.visitTranscript = handle;
  audioObserve(transcriptBoxes, {box, patientId, visitId: isMeeting ? null : targetId, meetingId: isMeeting ? targetId : null,
    reload, api: handle, cancel() {
      ++opening;
      reads.cancel();
      pages.cancel();
      loaded = displayed = null;
    }});
  reload();
  return handle;
}

function visitTranscript(visit, patient) {
  return createTranscript(visit, patient, false);
}

function meetingTranscript(meeting, patient) {
  return createTranscript(meeting, patient, true);
}

// The recording controls and the statements of one visit, as one block; the visit run borrows it while it is open.
function visitVoice(visit, patient) {
  const node = el("div", null, "visit-voice", visitRecorder(visit, patient), visitTranscript(visit, patient).box);
  node.dataset.visit = String(visit.visit_id);
  return node;
}

function meetingVoice(meeting, patient) {
  const node = el("div", null, "visit-voice meeting-voice", meetingRecorder(meeting, patient), meetingTranscript(meeting, patient).box);
  node.dataset.meeting = String(meeting.meeting_id);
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

// Same borrow-and-restore contract for conference recording workspaces so a meeting never has two recorders on screen.
function meetingVoiceBorrow(host, meeting, patient) {
  const found = [...host.querySelectorAll(".meeting-voice")].find(node => node.dataset.meeting === String(meeting.meeting_id));
  if (!found) return {node: meetingVoice(meeting, patient), giveBack() {}};
  const place = el("span", null, "", {hidden: true});
  found.before(place);
  return {node: found, giveBack() {
    if (place.isConnected && place.parentNode) {place.before(found); place.remove();}
  }};
}
