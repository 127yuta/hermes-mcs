"use strict";
// 訪問の会話の録音（#1421）: 患者の画面の「録音の同意」と、訪問ごとの録音の操作。
// 音声は録りながら1秒ずつ導入先へ送り、端末には残さない（ストレージ・キャッシュを使わない）。
// 通信が切れたら同じ片を送り直し、その間は揮発メモリに最大10秒分（10片）だけ持つ。それより遅れたら止めて
// 停止結果を確認する。録音中の時計と「録音を止める」は、画面に固定した1本の帯に置く。
// 録ってよいかはサーバーが毎回決める。ここは表示と、マイクを開く・閉じることだけを受け持つ。
// このファイルは AudioWorklet の部品としても読み込む（下の registerProcessor の節だけがそこで動く）。

const AUDIO_RATE = 16000;
const AUDIO_STATE = {agreed: "同意する", declined: "同意しない", revoked: "取り消し済み"};

function audioContextInfo(context, patient) {
  const isMeeting = Boolean(
    context?.context_kind === "meeting" ||
    context?.contextKind === "meeting" ||
    context?.kind === "meeting" ||
    (context?.meeting_id != null && context?.visit_id == null)
  );
  const contextLabel = isMeeting ? "カンファレンス" : "訪問";
  const contextTone = isMeeting ? "planned" : "info";
  const patientName = (patient?.name || context?.patient_name || "").trim();
  const patientId = patient?.patient_id ?? context?.patient_id ?? null;
  const patientText = ledgerIdentity(patientName, patientId);
  const rawDate = context?.meeting_date || context?.visit_date || context?.recorded_date || context?.date || "";
  const dateText = rawDate ? longDay(rawDate) : "日時未定";
  const startTime = context?.start_time || "";
  const endTime = context?.end_time || "";
  const timeText = startTime ? (endTime ? `${startTime}〜${endTime}` : startTime) : (endTime ? `〜${endTime}` : "");
  const whenText = [dateText, timeText].filter(Boolean).join(" ");
  const sameDay = context?.same_day_index ?? context?.sameDayIndex ?? context?.same_day_order ?? null;
  const sameDayText = Number.isInteger(sameDay) && sameDay > 1 ? `同日${sameDay}回目` : "";
  const rawKind = isMeeting
    ? (context?.meeting_kind || (context?.kind && context.kind !== "meeting" ? context.kind : ""))
    : (context?.visit_kind || (context?.kind && context.kind !== "visit" ? context.kind : ""));
  const kindText = context?.kind_label || context?.context_label || (isMeeting
    ? (hc.meta?.meeting_kinds?.[rawKind] || "会議")
    : (rawKind ? kindLabel(rawKind) : "訪問"));
  const metaText = [whenText, sameDayText, kindText].filter(Boolean).join(" ・ ");
  const subjectSummary = [patientText, metaText].filter(Boolean).join(" ・ ");
  return {isMeeting, contextLabel, contextTone, patientText, whenText, sameDayText, kindText, metaText, subjectSummary};
}

function audioContextBanner(context, patient) {
  const info = audioContextInfo(context, patient);
  const banner = el("div", null, "audio-context-banner",
    chip(info.contextLabel, info.contextTone),
    el("strong", info.patientText, "audio-context-patient"),
    el("span", info.metaText, "audio-context-meta"));
  banner.dataset.audioContext = info.isMeeting ? "meeting" : "visit";
  return banner;
}

function audioConsentSummary(data) {
  const row = data.consent;
  if (!row) return [["録音の同意", "未記録"]];
  const pairs = [["録音の同意", AUDIO_STATE[row.recording] || row.recording],
    ["説明した日", longDay(row.explained_on)], ["説明した相手", data.choices.recipient[row.recipient] || row.recipient]];
  if (row.revoked_on) pairs.push(["取り消した日", longDay(row.revoked_on)]);
  // The server sends the versions only where the office uses the feature (#2093).
  if (data.live_preview_explained_versions && row.recording === "agreed") {
    pairs.push(["録音中の仮の文字表示",
      data.live_preview_explained_versions.includes(row.version) ? "説明した" : "説明していない"]);
  }
  return pairs;
}
// Radios without a default: a consent is what the person chose, never what the form preselected.
function audioChoices(legend, name, options, {required = true, checked = ""} = {}) {
  const group = el("fieldset", null, "patient-difference", el("legend", required ? `${legend}（必須）` : legend));
  const radios = Object.entries(options).map(([value, label]) => {
    const radio = el("input", null, "", {type: "radio", name, value, required});
    radio.checked = value === checked;
    group.append(el("label", null, "hc-field hc-check", radio, el("span", label)));
    return radio;
  });
  return {node: group, value: () => radios.find(radio => radio.checked)?.value || ""};
}
// Never preselected: only what was explained this time counts. A refusal carries none: the box closes, nothing is sent.
function audioExplained(key, label, decision) {
  const box = el("input", null, "", {type: "checkbox"});
  decision.node.onchange = () => {
    box.disabled = decision.value() === "declined";
    if (box.disabled) box.checked = false;
  };
  return {node: el("label", null, "hc-field hc-check audio-explained", box, el("span", label)),
    fields: () => decision.value() === "declined" ? {} : {[key]: box.checked}};
}
// A read that fails in any way (offline, refused, or before it is sent) is drawn as not read.
async function audioRead(path, params, signal) {
  try {
    return await api(path, params, signal ? {signal} : undefined);
  } catch {
    return null;
  }
}
// The same question wherever the consent is taken back: on the patient's screen or beside a recording.
function audioRevokeRequest(patient, data) {
  const date = reviewDate("取り消した日", siteToday(), {max: siteToday()});
  return {op: "audio-consent.revoke",
    body: revokedOn => ({patient: patient.patient_id, expected_version: data.consent.version, revoked_on: revokedOn}),
    // What disappears is said before anything else in the dialog.
    review: {title: "録音の同意を取り消しますか", fields: [patientRef(patient), ["説明した日", longDay(data.consent.explained_on)]],
      estimate: el("p", "この患者さんの保存中の録音をすべて消します。文字にしたものは残ります。", "visit-audio-warning"),
      description: "これからの訪問では録音できなくなります。",
      controls: [date.node], accept: "同意を取り消す", collect: () => date.input.value}};
}
// Sound that could not be removed at once is said to be waiting, never gone.
const audioPendingNote = data => data.pending_segments ? "音声の削除待ちです。" : null;
// A saved consent may have taken the sound away: a statement being heard stops before anything else is said or read.
function audioSavedConsent(data) {
  audioChanged(null, {stop: true});
  return audioPendingNote(data);
}
// Recording and speaker separation have independent decisions, revisions and withdrawal effects.
function audioDiarizationConsent(patient, current) {
  const pending = el("span", null, "", {role: "status"});
  const summary = el("summary", "話者分離の同意", "", pending);
  const showPending = count => {
    if (count > 0) pending.textContent = "（区分の削除待ち）";
    else if (count === 0) pending.textContent = "";
  };
  const body = el("div");
  const section = el("details", null, "hc-expand", summary, body);
  const id = patient.patient_id;
  let generation = 0, writing = false;
  section.ontoggle = () => {
    if (writing) return;
    if (section.open) return reload();
    ++generation;
    body.replaceChildren();
  };
  async function reload() {
    if (!current() || !section.open || !section.isConnected) return;
    const turn = ++generation, guard = patientWriteGuard(id);
    body.replaceChildren(el("p", "話者分離の同意を読み込んでいます。", "state-note is-loading", {role: "status"}));
    const data = await audioRead("hc/audio-diarization-consent", {patient: id});
    if (!current() || turn !== generation || !section.isConnected || !section.open) return;
    const row = data?.consent;
    if (!guard() || data?.patient_id !== id || !data.choices?.decision || !data.choices.recipient ||
        (row && row.patient_id !== id)) {
      body.replaceChildren(readProblem("話者分離の同意を読み込めませんでした。", null, reload, current));
      return;
    }
    showPending(data.pending_diarizations);
    const state = row ? AUDIO_STATE[row.decision] : "未記録";
    const pairs = [["話者分離", state]];
    if (row) pairs.push(["説明した日", longDay(row.explained_on)], ["説明文の版", row.explanation_version],
      ["説明した相手", data.choices.recipient[row.recipient]]);
    if (row?.revoked_on) pairs.push(["取り消した日", longDay(row.revoked_on)]);
    const explainedVersions = data.live_speaker_explained_versions;
    if (explainedVersions && row?.decision === "agreed") {
      pairs.push(["録音中の話者表示", explainedVersions.includes(row.version) ? "説明した" : "説明していない"]);
    }
    const actions = recordActions("話者分離の同意の操作", async () => {
      audioChanged();
      await reload();
      if (section.open && section.isConnected && document.activeElement === document.body) summary.focus();
    });
    const submit = request => actions.submit({...request,
      hold: () => {writing = true; return () => {writing = false;};},
      verify: result => result.record?.patient_id === id && result.record.version === target.expected_version + 1,
      warning: result => {
        showPending(result.pending_diarizations);
        if (!result.pending_diarizations) return null;
        audioChanged();
        body.replaceChildren(kv([["話者分離", AUDIO_STATE[result.record.decision]]]), actions.box);
        return "話者を分けた情報は削除待ちです。";
      }}, {guard: () => current() && guard() && turn === generation});
    const target = {patient: id, expected_version: row?.version || 0};
    const withdraw = "話者分離を止め、保存した話者の区分を削除します。録音の同意と音声、会話の文字はそのまま残ります。";
    const add = el("button", row ? "話者分離の同意を記録し直す" : "話者分離の同意を記録する", "button", {type: "button"});
    add.onclick = () => {
      const date = reviewDate("説明した日", siteToday(), {max: siteToday()});
      const version = el("input", null, "", {type: "text", required: true, autocomplete: "off", spellcheck: false,
        pattern: "v[1-9][0-9]{0,2}(?:[.][0-9]{1,2})?", maxLength: 7});
      const recipient = audioChoices("説明した相手", "diarization-recipient", data.choices.recipient);
      const decision = audioChoices("話者分離について", "diarization-decision", data.choices.decision);
      const live = explainedVersions &&
        audioExplained("live_speaker_explained",
          "録音中に、話者の区分（仮の番号）が職員の画面へ仮に表示されることも説明した", decision);
      return submit({op: "audio-diarization-consent.record", body: values => ({...target, values}),
        review: {title: "話者分離の同意を記録しますか", fields: [patientRef(patient), ["いまの記録", state]],
          description: "録音の同意とは別に、承認済みの説明文を使って確認した内容を記録します。"
            + (row?.decision === "agreed" ? "「同意しない」を選ぶと" + withdraw : ""),
          controls: [date.node, reviewField("説明文の版（必須）", version, "説明に使った版を入力してください（例 v2.1）。"),
            recipient.node, decision.node, ...(live ? [live.node] : [])], accept: "話者分離の同意を保存",
          collect: () => ({explained_on: date.input.value, explanation_version: version.value,
            recipient: recipient.value(), decision: decision.value(), ...live?.fields()})},
        saved: "話者分離の同意を記録しました。"});
    };
    actions.controls.append(add);
    if (row?.decision === "agreed") {
      const revoke = el("button", "話者分離の同意を取り消す", "button", {type: "button"});
      revoke.onclick = () => {
        const date = reviewDate("取り消した日", siteToday(), {min: row.explained_on, max: siteToday()});
        return submit({op: "audio-diarization-consent.revoke", body: revoked_on => ({...target, revoked_on}),
          review: {title: "話者分離だけを取り消しますか", fields: [patientRef(patient), ["説明した日", longDay(row.explained_on)]],
            description: withdraw, controls: [date.node], accept: "話者分離の同意を取り消す", collect: () => date.input.value},
          saved: "話者分離の同意を取り消しました。"});
      };
      actions.controls.append(revoke);
    }
    body.replaceChildren(kv(pairs), el("p", data.diarization_enabled
      ? "同意があるときは、録音ごとに仮の番号で話者を示します。過去の録音は自動で処理し直しません。"
      : "話者分離の設定はオフです。同意の記録と取り消しはできます。", "hc-quiet"), actions.box);
  }
  return section;
}
function audioConsentCard(patient, current) {
  const body = el("div", null, "audio-consent", el("p", "録音の同意を読み込んでいます。", "state-note is-loading", {role: "status"}));
  const box = card("録音の同意", [body, audioDiarizationConsent(patient, current)], {wide: true});
  box.classList.add("audio-consents");
  let generation = 0;
  const reload = async () => {
    const turn = ++generation;
    const data = await audioRead("hc/audio-consent", {patient: patient.patient_id});
    if (!current() || turn !== generation || !body.isConnected) return false;
    draw(data);
    return Boolean(data?.choices);
  };
  function record(data, actions) {
    const version = data.consent?.version || 0;
    const date = reviewDate("説明した日", siteToday(), {max: siteToday()});
    const recipient = audioChoices("説明した相手", "audio-recipient", data.choices.recipient);
    const decision = audioChoices("録音について", "audio-recording", data.choices.recording);
    const live = data.live_preview_explained_versions &&
      audioExplained("live_preview_explained",
        "録音中に、会話の文字が職員の画面へ仮に表示されることも説明した", decision);
    actions.submit({
      op: "audio-consent.record",
      body: values => ({patient: patient.patient_id, expected_version: version, values}),
      review: {title: "録音の同意を記録しますか", fields: [patientRef(patient), ["いまの記録", audioConsentSummary(data)[0][1]]],
        description: "説明した内容と、ご本人・ご家族が選んだことだけを記録してください。録音を断っても訪問は受けられます。"
          + (data.consent?.recording === "agreed" ? "「同意しない」を記録すると、この患者の録音の音声をすぐに消します。" : ""),
        controls: [date.node, recipient.node, decision.node, ...(live ? [live.node] : [])], accept: "同意の記録を保存",
        collect: () => ({explained_on: date.input.value, recipient: recipient.value(), recording: decision.value(),
          ...live?.fields()})},
      saved: "録音の同意を記録しました。", warning: audioSavedConsent,
    });
  }
  function revoke(data, actions) {
    actions.submit({...audioRevokeRequest(patient, data), saved: "録音の同意を取り消しました。音声を消しました。",
      warning: audioSavedConsent});
  }
  function draw(data) {
    if (!data?.choices) {body.replaceChildren(readProblem("録音の同意を読み込めませんでした。", null, reload)); return;}
    const actions = recordActions("録音の同意の操作", () => {audioChanged(null, {stop: true}); return reload();});
    const add = el("button", data.consent ? "同意を記録し直す" : "同意を記録する", "button", {type: "button"});
    add.onclick = () => record(data, actions);
    actions.controls.append(add);
    if (data.consent?.recording === "agreed") {
      const stop = el("button", "同意を取り消す", "button", {type: "button"});
      stop.onclick = () => revoke(data, actions);
      actions.controls.append(stop);
    }
    const nodes = [kv(audioConsentSummary(data))];
    if (!data.recording_enabled) nodes.push(el("p", "録音はいま設定で使わないことになっています。同意の記録と取消しはできます。", "hc-quiet"));
    if (data.history.length > 1) {
      const older = el("details", null, "hc-expand", el("summary", `前の記録を確認（${data.history.length - 1}件）`));
      for (const row of data.history.slice(1)) {
        const explained = data.live_preview_explained_versions?.includes(row.version) ? "　仮の文字表示も説明" : "";
        older.append(el("p", `${fmt(row.created_at)}　${AUDIO_STATE[row.recording] || row.recording}${explained}`,
          "hc-quiet"));
      }
      nodes.push(older);
    }
    body.replaceChildren(...nodes, actions.box);
  }
  reload().catch(fail);
  return box;
}

// ---------- 訪問ごとの録音 ----------

const audioClock = seconds => `${String(Math.floor(seconds / 60)).padStart(2, "0")}:${String(seconds % 60).padStart(2, "0")}`;
function audioBase64(samples) {
  const bytes = new Uint8Array(samples.buffer, samples.byteOffset, samples.byteLength);
  let text = "";
  for (let at = 0; at < bytes.length; at += 0x8000) text += String.fromCharCode(...bytes.subarray(at, at + 0x8000));
  return btoa(text);
}
// The ways a recording ends, said to the person holding the phone.
const AUDIO_CHECKING = "マイクを切りました。Macに録音を保存できたか確認しています。";
const AUDIO_VISIT_NOTE = "訪問記録の保存は別です。";
const AUDIO_SAVED = "Macに録音を保存しました。";
const AUDIO_ENDED = {
  startUnknown: "録音を開始できたか確認できませんでした。録音の状態を確認してください。",
  unknown: "マイクを切りました。Macでの録音の停止と保存を確認できませんでした。録音の状態を確認してください。",
  stopped: "録音を止めました。",
  closed: "訪問の画面を閉じたので、録音を止めました。",
  gap: "録音が止まりました。届いていない区間があります。",
  hidden: "画面が隠れたので録音を止めました。届いていない区間があります。",
  denied: "マイクを使えませんでした。訪問のメモは手入力で書けます。",
  unsupported: "この端末のブラウザでは録音できません。訪問のメモは手入力で書けます。",
};
function audioRecorderSupported() {
  return Boolean(globalThis.isSecureContext && navigator.mediaDevices?.getUserMedia && globalThis.AudioContext && globalThis.AudioWorkletNode);
}

// Why this staff member cannot record a visit that may be recorded: said in one line, with no start offered.
const AUDIO_CALLER = {
  auth_required: "この端末のサインインでは録音できません。職員認証でサインインした端末から録音してください。",
  actor_required: "この職員では録音できません。職員の登録を確かめてください。",
  unassigned: "担当の職員が決まっていない訪問は録音できません。訪問の担当を決めてください。",
  not_assigned: "この訪問は担当の職員だけが録音できます。",
};
// Why a visit that is otherwise open to recording cannot start now; the other reasons hide the controls.
const AUDIO_BLOCKED = {
  transcription_not_ready: "会話を文字にする準備ができていないため、録音を始められません。管理者に確かめてください。",
  too_long: "この訪問の録音は上限の長さに達しました。",
};
// Each request to the Mac waits at most 10 seconds; a piece is sent again after a lost or late answer.
const AUDIO_WAIT_MS = 10000;
const AUDIO_HOLD_PIECES = 10;
function audioWithin(promise) {
  let timer;
  const late = new Promise((_resolve, reject) => {
    timer = setTimeout(() => reject(Object.assign(new Error("timeout"), {timeout: true})), AUDIO_WAIT_MS);
  });
  return Promise.race([promise, late]).finally(() => clearTimeout(timer));
}
const audioPost = (op, body) => audioWithin(hcPost(op, body, {quiet: true}));
// An answer the Mac gave (a refusal) stops the recording; no answer (offline, late, unknown outcome) is sent again.
const audioLost = error => !error?.code || error.code === "outcome_unknown" || error.code === "connection_failed";
function audioStatus(visitIdOrParams, owner) {
  const timeout = globalThis.AbortSignal?.timeout?.(AUDIO_WAIT_MS);
  const signal = owner && timeout && AbortSignal.any ? AbortSignal.any([owner, timeout]) : timeout || owner;
  const query = typeof visitIdOrParams === "object" && visitIdOrParams !== null
    ? visitIdOrParams
    : {visit: visitIdOrParams};
  return api("hc/audio-status", query, signal ? {signal} : {}).catch(() => null);
}
const AUDIO_DELETED = "録音は消しました。", AUDIO_PENDING = "音声の削除待ちです。";
// The statements beside a recording (visit_transcript.js) are drawn again. After a change that may remove sound
// (a consent changed or taken back, a visit refused), a statement being heard stops first.
// When the page's one recording is released, every other recording part on screen is drawn again, so one that said
// "another visit is recording" offers its start once more.
function audioChanged(visitId = null, {stop = false, released = null, meetingId = null, closedId = null} = {}) {
  if (stop) {
    if (typeof visitTranscriptStop === "function") visitTranscriptStop();
    for (const item of [...audioRecorders]) item.clearStopSummary?.();
  } else if (typeof visitTranscriptRefresh === "function") {
    if (meetingId != null) visitTranscriptRefresh(null, {meetingId});
    else visitTranscriptRefresh(visitId);
  }
  if (!released) return;
  audioForget();
  for (const item of [...audioRecorders]) {
    // Only the original controls refresh themselves. The same visit may already have a new set.
    if (item.box.isConnected && item !== released) item.redraw(item.ownerKey === released.ownerKey ? closedId : null);
  }
}
// A visit run borrows both parts from its row. Drop detached ones after the DOM move has settled,
// even if nothing is playing or recording and no other visit is opened.
const audioRecorders = new Set(), transcriptBoxes = new Set();
function audioObserve(parts, item) {
  if (!audioWatches.size && !audioRecorders.size && !transcriptBoxes.size) {
    audioScreenWatch?.observe(document.body, {childList: true, subtree: true, attributes: true, attributeFilter: ["hidden"]});
  }
  parts.add(item);
}
function audioForget() {
  for (const parts of [audioRecorders, transcriptBoxes]) {
    for (const item of parts) {
      if (item.box.isConnected) continue;
      parts.delete(item);
      item.cancel?.();
    }
  }
  if (!audioWatches.size && !audioRecorders.size && !transcriptBoxes.size) audioScreenWatch?.disconnect();
}
// The one rule for recording and listening: only while the part is on the screen. A closed visit row, a closed visit
// run (its part goes back into the closed row) and a left patient screen all hide it.
function audioShown(node) {
  if (!node) return false;
  for (let at = node; at; at = at.parentNode) if (at.hidden || at.isConnected === false) return false;
  return true;
}
// What runs while a part records, prepares or plays, asked at once when the screen changes: a closed visit row, a
// closed visit run and another patient's screen stop it there and then, not at the next tick of its interval.
const audioWatches = new Set();
function audioRecheck() {
  for (const check of [...audioWatches]) check();
  audioForget();
}
const audioScreenWatch = typeof MutationObserver === "undefined" ? null : new MutationObserver(audioRecheck);
function audioWatch(check, on) {
  if (on) audioObserve(audioWatches, check);
  else {audioWatches.delete(check); audioForget();}
}
// The time a stop may keep sending what was recorded; read through here so the checks can move it.
function audioNow() {return Date.now();}
// The one recording of this page, from the tap that prepares it until its end is told to the Mac. One device records
// one visit or conference at a time; another says so instead of starting.
let audioOwner = null; // {ownerKey, visitId, meetingId, prep, state, audioId once recording}
function audioRecordingState(id, isMeeting = false) {
  if (!audioOwner || id == null || id !== (isMeeting ? audioOwner.meetingId : audioOwner.visitId)) return null;
  return audioOwner.state;
}
const AUDIO_BUSY = "ほかの訪問を録音しています。止めてから始めてください。";
const AUDIO_MEETING_BUSY = "ほかの訪問またはカンファレンスを録音しています。止めてから始めてください。";
function closeAudioInput(stream, context) {
  stream?.getTracks().forEach(track => {
    track.onended = track.onmute = null;
    track.stop();
  });
  context?.close().catch(() => {});
}
// Only the receipt for this exact, still-empty segment can close it after a cancelled or timed-out start.
// Never infer its identity from the visit's current recording.
async function stopUnusedAudio(target, patientId, actor, segment, isMeeting = false) {
  const targetId = isMeeting ? target.meeting_id : target.visit_id;
  const targetMatch = isMeeting ? segment?.meeting_id === targetId : segment?.visit_id === targetId;
  if (actor !== hc.actor || segment?.state !== "recording" || !targetMatch ||
      segment.patient_id !== patientId || !Number.isSafeInteger(segment.audio_id) || segment.audio_id <= 0 ||
      segment.samples !== 0 || segment.next_seq !== 0 || audioOwner?.audioId === segment.audio_id) return;
  const targetParam = isMeeting ? {meeting: targetId} : {visit: targetId};
  const stopped = await audioPost("audio.stop", {...targetParam, audio: segment.audio_id, last_seq: -1,
    reason: "interrupted"}).catch(() => null);
  if (!stopped || actor !== hc.actor || audioOwner) return;
  const ownerKey = `${isMeeting ? "meeting" : "visit"}:${targetId}`;
  for (const item of audioRecorders) if (item.ownerKey === ownerKey && item.box.isConnected) item.redraw();
}
async function startAudioSegment(target, patientId, data, isMeeting = false) {
  const actor = hc.actor;
  const body = isMeeting
    ? {meeting: target.meeting_id, expected_meeting_version: data.meeting_version, consent_id: data.consent_id}
    : {visit: target.visit_id, expected_visit_version: data.visit_version, consent_id: data.consent_id};
  const receipt = hcPost("audio.start", body, {quiet: true});
  try {return (await audioWithin(receipt)).segment;}
  catch (error) {
    if (error?.timeout) receipt.then(answer => stopUnusedAudio(target, patientId, actor, answer?.segment, isMeeting)).catch(() => {});
    throw error;
  }
}
// A refusal or a revocation is said where it stays readable even when the recording part hides after it.
function audioTell(text, tone, box, message) {
  showNotice(text, tone);
  if (audioShown(box) && !box.hidden) {message.textContent = text; message.focus({preventScroll: true}); return;}
  const notice = hc.page?.querySelector(".hc-notice");
  if (notice) {notice.tabIndex = -1; notice.focus({preventScroll: true});}
}

// The one band fixed to the screen while a visit or conference is recorded, and after it with how the recording ended:
// it stays in view when the list scrolls, the row closes or another patient opens. One device records one at a time.
let audioBandState = null;
function audioBand() {
  if (audioBandState?.node.isConnected) return audioBandState;
  audioBandState?.size?.disconnect();
  audioBandState?.stopWatch?.();
  const title = el("strong", "会話を録音中");
  // The clock is read when looked at, never announced every second: it is not a live region.
  const clock = el("span", "", "visit-audio-clock");
  const contextLine = el("p", "", "visit-audio-band-context", {hidden: true});
  const notice = el("p", "", "visit-audio-notice", {role: "status"});
  const buttons = el("div", null, "schedule-buttons");
  const node = el("section", null, "visit-audio-band", {hidden: true, "aria-label": "会話の録音"},
    el("div", null, "visit-audio-band-line", title, clock), contextLine, notice, buttons);
  document.body.append(node);
  let viewportWatch = null;
  function stopWatch() {
    viewportWatch?.abort();
    viewportWatch = null;
  }
  // Keep fixed band above a shrinking visual viewport (e.g. on-screen keyboard) and cap context/notice
  // heights relative to visible height so stop/save/cancel remain reachable without overlapping or hiding text.
  function syncScrollable(part) {
    if (!part.hidden && part.scrollHeight > part.clientHeight + 1) part.setAttribute?.("tabindex", "0");
    else part.removeAttribute?.("tabindex");
  }
  function syncBand(area) {
    const style = document.documentElement?.style;
    const setRoot = (name, value) => style?.setProperty?.(name, value);
    const clearRoot = name => style?.removeProperty?.(name);
    const setNode = (name, value) => node.style?.setProperty?.(name, value);
    const clearNode = name => node.style?.removeProperty?.(name);
    if (node.hidden || !node.isConnected) {
      stopWatch();
      delete node.dataset.tight;
      clearNode("--visit-audio-context-max-h");
      clearNode("--visit-audio-notice-max-h");
      clearRoot("--visit-audio-height");
      clearRoot("--visit-audio-keyboard");
      contextLine.removeAttribute?.("tabindex");
      notice.removeAttribute?.("tabindex");
      return;
    }
    if (area !== undefined) {
      const kb = area ? Math.max(0, Math.round(area.bottom)) : 0;
      if (kb > 0) setRoot("--visit-audio-keyboard", kb + "px");
      else clearRoot("--visit-audio-keyboard");
      const visibleH = area && area.height > 0 ? area.height : (globalThis.innerHeight || 0);
      if (visibleH > 0 && visibleH <= 520) node.dataset.tight = "true";
      else delete node.dataset.tight;
      if (visibleH > 0) {
        setNode("--visit-audio-context-max-h", Math.max(36, Math.min(96, Math.floor(visibleH * 0.11))) + "px");
        setNode("--visit-audio-notice-max-h", Math.max(36, Math.min(84, Math.floor(visibleH * 0.11))) + "px");
      } else {
        clearNode("--visit-audio-context-max-h");
        clearNode("--visit-audio-notice-max-h");
      }
    }
    if (Number.isFinite(node.offsetHeight) && node.offsetHeight > 0) {
      setRoot("--visit-audio-height", node.offsetHeight + "px");
    }
    syncScrollable(contextLine);
    syncScrollable(notice);
  }
  function ensureWatch() {
    if (node.hidden || !node.isConnected) return syncBand();
    if (!viewportWatch && typeof watchVisibleArea === "function") {
      viewportWatch = watchVisibleArea(area => syncBand(area));
    } else if (!viewportWatch) {
      syncBand(null);
      return;
    }
    syncBand();
  }
  // The controls, context and notice wrap independently. Leave the last visit action reachable
  // at every text size, including while the stop result is still open.
  const size = globalThis.ResizeObserver && new ResizeObserver(() => syncBand());
  size?.observe(node);
  const button = (text, tone, onclick) => el("button", text, tone === "primary" ? "button button-primary" : "text-button",
    {type: "button", onclick});
  let lastContext = null;
  function renderContext(label, summary) {
    if (!label && !summary) {
      contextLine.hidden = true;
      contextLine.replaceChildren();
      return;
    }
    lastContext = {label, summary};
    contextLine.hidden = false;
    contextLine.replaceChildren(
      ...(label ? [chip(label, label === "カンファレンス" ? "planned" : "info")] : []),
      ...(summary ? [el("span", summary)] : []),
    );
  }
  audioBandState = {node, size, stopWatch,
    recording({stop, revoke, visit = null, meeting = null, patient = null, getAudioState = null, contextLabel = "", subjectSummary = ""}) {
      node.hidden = false; node.classList.add("is-recording");
      title.textContent = "会話を録音中"; clock.textContent = audioClock(0); notice.textContent = "";
      let label = contextLabel, summary = subjectSummary;
      if ((!label || !summary) && (visit || meeting)) {
        const info = audioContextInfo(meeting ? {...meeting, context_kind: "meeting"} : {...visit, context_kind: "visit"}, patient);
        label ||= info.contextLabel;
        summary ||= info.subjectSummary;
      }
      renderContext(label, summary);
      buttons.replaceChildren(button("録音を止める", "primary", stop), button("同意を取り消す", "text", revoke));
      if (typeof audioBandMarkControl === "function" && visit && patient && getAudioState) {
        audioBandMarkControl({visit, patient, getAudioState}).mountInto(buttons);
      }
      ensureWatch();
      buttons.firstChild.focus({preventScroll: true});
    },
    tick(seconds) {clock.textContent = audioClock(seconds);},
    stopping() {
      node.classList.remove("is-recording");
      buttons.replaceChildren();
      title.textContent = "会話の録音";
      notice.textContent = AUDIO_CHECKING;
      ensureWatch();
    },
    say(text) {node.hidden = false; notice.textContent = text; ensureWatch();},
    ended(text, {contextLabel = "", subjectSummary = ""} = {}) {
      node.hidden = false; node.classList.remove("is-recording");
      title.textContent = "会話の録音"; clock.textContent = ""; notice.textContent = text;
      if (contextLabel || subjectSummary) renderContext(contextLabel, subjectSummary);
      else if (lastContext) renderContext(lastContext.label, lastContext.summary);
      buttons.replaceChildren(button("閉じる", "text", () => {
        node.hidden = true;
        lastContext = null;
        renderContext("", "");
        syncBand();
      }));
      ensureWatch();
    },
  };
  return audioBandState;
}

// Shared recording controls for one visit or conference; mounted where the target is open.
// Nothing shows when recording is not allowed (no consent, refused, disabled, closed, not today).
// While it records, the controls live in the band fixed to the screen (audioBand).
function createAudioRecorder(target, patient, isMeeting) {
  const targetId = isMeeting ? target.meeting_id : target.visit_id;
  const targetParam = isMeeting ? {meeting: targetId} : {visit: targetId};
  const ownerKey = `${isMeeting ? "meeting" : "visit"}:${targetId}`;
  const ctx = {...target, context_kind: isMeeting ? "meeting" : "visit"};
  const ctxInfo = audioContextInfo(ctx, patient);
  const busyText = isMeeting ? AUDIO_MEETING_BUSY : AUDIO_BUSY;
  const box = el("div", null, isMeeting ? "visit-audio meeting-audio" : "visit-audio", {hidden: true, tabIndex: -1});
  const consentLine = el("p", null, "visit-audio-consent", {hidden: true});
  const status = el("p", "", "visit-audio-status");
  const controls = el("div", null, "schedule-buttons");
  const message = el("p", "", "hc-quiet", {role: "status", tabIndex: -1});
  box.append(audioContextBanner(ctx, patient), el("h4", "会話の録音"), consentLine, status, controls, message);
  let live = null; // {stream, context, node, audioId, seq, pending, sending, samples, timer}
  let starting = false; // a second tap while the microphone is being opened does nothing
  let drawn = false, problem = null;
  let closedId = null; // the segment this screen just stopped; the board may still list it as recording briefly
  box.recordingState = () => audioRecordingState(targetId, isMeeting);
  const statusReads = panelReads();
  const summaryReads = panelReads();
  function clearStopSummary() {
    summaryReads.cancel();
    box.querySelector(".visit-audio-stop-summary")?.remove();
  }
  const listed = {box, ownerKey, visitId: isMeeting ? null : targetId, meetingId: isMeeting ? targetId : null,
    clearStopSummary, cancel: () => {statusReads.cancel(); summaryReads.cancel();}, redraw: stoppedId => {
      if (stoppedId != null) closedId = stoppedId;
      if (!live && !starting) draw().catch(() => {});
    }};

  function button(text, tone, onclick) {
    return el("button", text, tone === "primary" ? "button button-primary" : tone === "text" ? "text-button" : "button",
      {type: "button", onclick});
  }
  async function draw(focus = false, {afterStart = false} = {}) {
    const {signal, current} = statusReads.begin();
    const data = await audioStatus(targetParam, signal);
    if (!box.isConnected) {audioForget(); return;}
    if (!current()) return;
    problem?.remove();
    problem = null;
    if (!data || !Array.isArray(data.segments)) {
      // A legacy response without recording fields and a known exclusion both keep the part hidden.
      if ((!drawn && data) || (drawn && box.hidden)) {box.hidden = true; return;}
      // A failed read needs a way back without leaving the visit. Never offer stale recording actions.
      box.hidden = false;
      consentLine.hidden = true;
      controls.replaceChildren();
      problem = readProblem("録音の状態を読み込めませんでした。", null, () => draw(), current);
      controls.after(problem);
      return;
    }
    drawn = true;
    const blocked = ["disabled", "no_consent", "refused", "visit_closed", "meeting_closed", "not_today"].includes(data.blocked);
    const kept = data.segments.filter(segment => segment.state !== "deleted");
    const deleted = data.segments.filter(segment => segment.state === "deleted");
    box.hidden = blocked && !kept.length && !deleted.length && !live;
    if (box.hidden) {clearStopSummary(); return;}
    const stopSummary = box.querySelector(".visit-audio-stop-summary");
    if (stopSummary) {
      const stopAudioId = Number(stopSummary.dataset.audioId);
      const seg = data.segments.find(segment => segment.audio_id === stopAudioId);
      // Reaching the duration limit stops a new recording, not the review of this saved segment.
      const limit = data.blocked === "too_long" && seg && !data.caller_blocked;
      if (data.blocked && !limit || seg?.state === "deleted" || data.segments.length && !seg) clearStopSummary();
    }
    const seconds = kept.reduce((sum, segment) => sum + segment.seconds, 0);
    const gaps = kept.some(segment => segment.has_gap);
    const lines = [];
    if (kept.length) {
      lines.push(`${isMeeting ? "このカンファレンスの録音 " : "この訪問の録音 "}${audioClock(seconds)}${gaps ? "（届いていない区間があります）" : ""}`);
    }
    // Sound that could not be removed yet is never called gone.
    if (deleted.length) lines.push(deleted.some(segment => !segment.purged_at) ? AUDIO_PENDING : AUDIO_DELETED);
    const recording = box.recordingState();
    const elsewhere = data.live && data.live.audio_id !== closedId;
    const waiting = !recording && data.blocked === null && data.live && !data.can_start;
    // Keep the initial refusal unless the server explains it. A later successful read can clear it.
    if (message.textContent === HC_ERRORS.audio_not_allowed && (waiting || (!afterStart && data.can_start))) {
      message.textContent = "";
    }
    if (waiting) {
      const other = isMeeting ? "別の端末でこのカンファレンスを録音しています。" : "別の端末でこの訪問を録音しています。";
      lines.push(elsewhere ? other : "録音の停止がまだ反映されていません。少し待ってから状態を更新してください。");
    }
    status.textContent = recording === "stopping" ? AUDIO_CHECKING :
      recording === "starting" ? "録音の準備をしています…" :
      recording ? "録音中です。画面の下の帯で止められます。" : lines.join("　");
    consentLine.hidden = !data.consent_agreed;
    if (data.consent_agreed) consentLine.replaceChildren(el("span", "録音の同意あり"), button("同意を取り消す", "text", revoke));
    else consentLine.replaceChildren();
    controls.replaceChildren();
    if (recording) return;
    if (waiting) {
      const refresh = el("button", "録音の状態を更新する", "button");
      bindReadButton(refresh, async () => {
        const resume = holdReadPlace(refresh);
        await draw();
        resume();
      }, current);
      controls.append(refresh);
    }
    if (data.blocked === null && !elsewhere) controls.append(button("今回は録音しない", "text", refuse));
    if (data.can_start && !audioRecorderSupported()) message.textContent = AUDIO_ENDED.unsupported;
    else if (data.can_start && audioOwner && audioOwner.ownerKey !== ownerKey) message.textContent = busyText;
    else if (data.can_start) {
      if (message.textContent === AUDIO_BUSY || message.textContent === AUDIO_MEETING_BUSY) message.textContent = "";
      controls.prepend(button(kept.length ? "ここから録音を始める" : "録音を始める", "primary", start));
    } else if (AUDIO_BLOCKED[data.blocked]) {
      message.textContent = isMeeting && data.blocked === "too_long"
        ? "このカンファレンスの録音は上限の長さに達しました。"
        : AUDIO_BLOCKED[data.blocked];
    } else if (data.blocked === null && !elsewhere && data.caller_blocked) {
      message.textContent = AUDIO_CALLER[data.caller_blocked] || AUDIO_CALLER.auth_required;
    }
    if (focus) message.focus({preventScroll: true});
  }
  async function refuse() {
    const choice = await reviewAction(isMeeting
      ? {title: "このカンファレンスでは録音しませんか",
        fields: [patientRef(patient), ["カンファレンス", `${ctxInfo.kindText}　${ctxInfo.whenText}`]],
        description: "このカンファレンスではこのあと録音できなくなります。このカンファレンスで録った音声があれば消します。手入力の記録はそのまま書けます。",
        accept: "録音しないと記録する", owner: box}
      : {title: "この訪問では録音しませんか",
        fields: [["訪問", visitWhen(target)]],
        description: "この訪問ではこのあと録音できなくなります。この訪問で録った音声があれば消します。手入力の記録はそのまま書けます。",
        accept: "録音しないと記録する", owner: box});
    if (!choice || !box.isConnected) return;
    let text, tone = "done";
    try {
      const answer = await hcPost("audio.refuse", targetParam, {quiet: true});
      audioChanged(isMeeting ? null : targetId, {stop: true, meetingId: isMeeting ? targetId : null});
      text = (isMeeting ? "このカンファレンスでは録音しないと記録しました。" : "この訪問では録音しないと記録しました。")
        + (answer.pending_segments ? AUDIO_PENDING : "");
    } catch (error) {
      text = error.message; tone = "warn";
    }
    await draw();
    audioTell(text, tone, box, message);
  }
  // Taking the consent back stops a running recording first (from the band or the row), then asks.
  async function revoke() {
    if (live) await end("stopped");
    const data = await audioRead("hc/audio-consent", {patient: target.patient_id ?? patient.patient_id});
    if (data?.consent?.recording !== "agreed") return draw(true);
    const request = audioRevokeRequest(patient, data);
    const choice = await reviewAction({...request.review, owner: box.isConnected ? box : audioBand().node});
    if (!choice) return;
    let text, tone = "done";
    try {
      const answer = await hcPost(request.op, request.body(choice), {quiet: true});
      audioChanged(null, {stop: true});
      clearStopSummary();
      text = "録音の同意を取り消しました。" + (answer.pending_segments ? AUDIO_PENDING : "この患者の録音の音声を消しました。");
    } catch (error) {
      text = error.message; tone = "warn";
    }
    if (box.isConnected) await draw();
    // 別の録音が続く間は停止ボタンを残す。それ以外は帯を閉じられる形で結果を伝える。
    if (audioOwner && audioOwner.state !== "starting") audioBand().say(text);
    else audioBand().ended(text, {contextLabel: ctxInfo.contextLabel, subjectSummary: ctxInfo.subjectSummary});
    audioTell(text, tone, box, message);
  }
  async function start() {
    if (starting || live) return;
    if (audioOwner) {message.textContent = busyText; return;}
    clearStopSummary();
    starting = true;
    const actor = hc.actor, prep = {done: false, stream: null, context: null};
    audioOwner = {ownerKey, visitId: listed.visitId, meetingId: listed.meetingId, prep,
      get state() {return !live ? "starting" : live.closing ? "stopping" : "recording";}};
    // Watched from the tap on. Once the part is hidden or the page goes out of sight, the start ends there and then:
    // the microphone closes, this page's one recording is released, and a permission or an answer that comes later
    // is let go at once.
    const out = event => event?.type === "pagehide" || document.visibilityState === "hidden" || actor !== hc.actor || !audioShown(box);
    const watch = event => {if (out(event)) quit();};
    const timer = setInterval(watch, 250);
    document.addEventListener("visibilitychange", watch);
    globalThis.addEventListener?.("pagehide", watch);
    audioWatch(watch, true);
    const unwatch = () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", watch);
      globalThis.removeEventListener?.("pagehide", watch);
      audioWatch(watch, false);
    };
    function quit(text = "", focus = false) {
      if (prep.done) return;
      prep.done = true;
      unwatch();
      starting = false;
      closeAudioInput(prep.stream, prep.context);
      if (audioOwner?.prep === prep) {
        audioOwner = null;
        audioChanged(listed.visitId, {released: listed, meetingId: listed.meetingId});
      }
      message.textContent = text;
      if (box.isConnected) draw(focus, {afterStart: true}).catch(() => {});
    }
    const gone = () => {watch(); return prep.done;};
    try {
      // Made inside the tap itself: a phone's browser starts sound only from a person's action.
      prep.context = new AudioContext();
      controls.replaceChildren();
      message.textContent = "録音の準備をしています…";
      // Read again first: the consent, the target or this staff member may have changed since the row was drawn.
      const data = await audioStatus(targetParam, statusReads.begin().signal);
      if (gone()) return;
      if (!data?.can_start) return quit("", true);
      message.textContent = "マイクの許可を待っています…";
      let stream;
      try {
        stream = await navigator.mediaDevices.getUserMedia({audio: {channelCount: 1, echoCancellation: true, noiseSuppression: true}});
      } catch {
        return quit(AUDIO_ENDED.denied);
      }
      if (prep.done) {
        closeAudioInput(stream); // granted after the start was given up
        return;
      }
      prep.stream = stream;
      if (gone()) return;
      for (const track of stream.getTracks()) {
        track.onended = track.onmute = () => quit(AUDIO_ENDED.startUnknown);
        if (track.readyState === "ended") return quit(AUDIO_ENDED.startUnknown);
      }
      let node, segment;
      try {
        await audioWithin(prep.context.resume());
        if (gone()) return;
        await audioWithin(prep.context.audioWorklet.addModule(new URL("visit_audio.js", document.baseURI)));
        if (gone()) return;
        node = new AudioWorkletNode(prep.context, "visit-audio-pcm", {processorOptions: {target: AUDIO_RATE}});
        prep.context.createMediaStreamSource(stream).connect(node);
        // The target and consent this screen showed: changed since, the Mac refuses and the screen reads again.
        segment = await startAudioSegment(target, target.patient_id ?? patient.patient_id, data, isMeeting);
      } catch (error) {
        return quit(error.code ? error.message : error.timeout ? AUDIO_ENDED.startUnknown : AUDIO_ENDED.unsupported);
      }
      if (!Number.isSafeInteger(segment?.audio_id) || segment.audio_id <= 0 || segment.state !== "recording")
        return quit(AUDIO_ENDED.startUnknown);
      // The Mac already opened a segment. Close it even if the local recorder never took ownership.
      const cancel = () => stopUnusedAudio(target, target.patient_id ?? patient.patient_id, actor, segment, isMeeting);
      if (gone()) return cancel();
      try {
        record(stream, prep.context, node, segment, data);
      } catch {
        if (!live) {
          quit(AUDIO_ENDED.unsupported);
          return cancel();
        }
        message.textContent = "";
        end("interrupted", AUDIO_ENDED.unsupported);
      }
      prep.done = true;
      unwatch();
      starting = false;
    } catch {
      quit(AUDIO_ENDED.unsupported); // a browser that cannot make the sound context at all
    }
  }
  function record(stream, context, node, segment, data) {
    audioOwner.audioId = segment.audio_id;
    live = {stream, context, node, audioId: segment.audio_id, seq: 0, pending: [], sending: false, samples: 0,
      buffer: new Int16Array(data.piece_max_samples), filled: 0, hold: data.hold_pieces || AUDIO_HOLD_PIECES};
    for (const track of stream.getAudioTracks()) {
      track.onended = () => end("interrupted");
      track.onmute = () => end("interrupted");
    }
    node.port.onmessage = event => collect(event.data);
    // While it records, the list holds its redraw as it does for an unsaved form (record_forms.js).
    trackEditor(box, true, "会話の録音");
    document.addEventListener("visibilitychange", away);
    globalThis.addEventListener?.("pagehide", away);
    const band = audioBand();
    band.recording({
      stop: () => end("stopped"),
      revoke,
      visit: isMeeting ? null : target,
      meeting: isMeeting ? target : null,
      patient,
      contextLabel: ctxInfo.contextLabel,
      subjectSummary: ctxInfo.subjectSummary,
      getAudioState: () => live ? {audio_id: live.audioId, samples: live.samples, visit_version: data.visit_version, recording: !live.closing} : null,
    });
    // The row closed, the run closed or the patient's screen was left: what was recorded is sent, then it stops
    // as a person's stop. Asked when the screen changes, and every half second with the clock.
    live.watch = () => {if (live && !live.closing && !audioShown(box)) end("closed");};
    audioWatch(live.watch, true);
    live.timer = setInterval(() => {
      if (!audioShown(box)) return end("closed");
      band.tick(Math.floor(live.samples / AUDIO_RATE));
    }, 500);
    message.textContent = "";
    status.textContent = "録音中です。画面の下の帯で止められます。";
    controls.replaceChildren();
    box.classList.add("is-recording");
  }
  function collect(samples) {
    if (!live || live.closing) return;
    let at = 0;
    while (at < samples.length) {
      const take = Math.min(samples.length - at, live.buffer.length - live.filled);
      live.buffer.set(samples.subarray(at, at + take), live.filled);
      live.filled += take; at += take; live.samples += take;
      if (live.filled === live.buffer.length) {
        queue(live.buffer);
        live.buffer = new Int16Array(live.buffer.length); live.filled = 0;
        if (!live || live.closing) return;
      }
    }
  }
  function queue(piece) {
    // At most 10 seconds wait in memory while a piece is sent again; more than that is a gap, never a pile.
    if (live.pending.length >= live.hold) return end("interrupted");
    live.pending.push(piece);
    send();
  }
  async function send() {
    if (!live || live.sending || !live.pending.length) return;
    const current = live;
    clearTimeout(current.retryTimer);
    current.sending = true;
    const piece = current.pending[0];
    try {
      await audioPost("audio.piece", {...targetParam, audio: current.audioId, seq: current.seq, pcm: audioBase64(piece)});
      current.pending.shift();
      current.seq += 1;
    } catch (error) {
      current.sending = false;
      if (live !== current) return;
      if (!audioLost(error)) {
        // The Mac refused the piece: it already closed the segment, so nothing is sent again.
        current.pending = [];
        return current.closing ? finish(current, true) : end("interrupted", error.code === "audio_not_allowed" ? error.message : "");
      }
      // While it ends, what is left is sent for at most AUDIO_WAIT_MS in all; then it ends with a gap. Nothing left
      // to send (it ended hidden, or the queue emptied) ends it now.
      if (current.closing && (!current.pending.length || audioNow() >= current.deadline)) {
        current.pending = [];
        return finish(current, true);
      }
      // No answer: the same piece goes again shortly (the Mac answers a repeat of its last piece the same way).
      current.retryTimer = setTimeout(() => {if (live === current) send();}, 1000);
      return;
    }
    current.sending = false;
    if (live === current) {
      if (current.closing && !current.pending.length) finish(current);
      else send();
    }
  }
  // Only a person's stop or a closed row can end it whole; hidden, the microphone lost or a refusal keep a gap.
  const brokenText = current => current.ending === "hidden" ? AUDIO_ENDED.hidden : AUDIO_ENDED.gap;
  const endedText = ending => ending === "closed" && isMeeting
    ? "カンファレンスの画面を閉じたので、録音を止めました。"
    : AUDIO_ENDED[ending];
  async function finish(current, lost = false) {
    if (current.finishing) return;
    current.finishing = true;
    const whole = !lost && (current.ending === "stopped" || current.ending === "closed");
    const body = {...targetParam, audio: current.audioId, last_seq: current.seq - 1,
      reason: whole ? current.ending : "interrupted"};
    let stopped = null;
    for (let attempt = 0; attempt < 2 && !stopped && !current.over; attempt++) {
      if (attempt && audioNow() >= current.deadline) break;
      try {
        stopped = (await audioPost("audio.stop", body)).segment;
      } catch (error) {
        if (!audioLost(error)) break;
      }
    }
    // Past the wait the screen already ended it: a late answer changes neither this band nor the page's recording.
    if (current.over) return;
    let result = AUDIO_ENDED.unknown;
    if (stopped?.audio_id === current.audioId) {
      if (stopped.state === "interrupted" && stopped.has_gap === true) result = brokenText(current);
      else if (whole && stopped.state === "sealed" && stopped.has_gap === false) {
        result = endedText(current.ending);
        if (stopped.samples > 0) result += AUDIO_SAVED;
      }
    }
    wrapUp(current, result);
  }
  // The screen's end of a recording, once: the page's one recording is released, the band says how it ended (it stays
  // in view even when this row is gone), and the other recording parts on screen are drawn again.
  function wrapUp(current, text) {
    if (current.over) return;
    current.over = true;
    clearTimeout(current.retryTimer);
    clearTimeout(current.deadlineTimer);
    closedId = current.audioId;
    if (live === current) live = null;
    if (audioOwner?.ownerKey === ownerKey) audioOwner = null;
    box.removeAttribute("aria-busy");
    trackEditor(box, false);
    box.classList.remove("is-recording");
    status.textContent = current.note + text + (isMeeting ? "" : AUDIO_VISIT_NOTE);
    audioBand().ended(status.textContent, {contextLabel: ctxInfo.contextLabel, subjectSummary: ctxInfo.subjectSummary});
    current.done();
    audioChanged(listed.visitId, {released: listed, meetingId: listed.meetingId, closedId});
    if (!isMeeting && typeof audioStopSummaryView === "function" && box.isConnected && current.audioId) {
      clearStopSummary();
      const summaryAudioId = current.audioId;
      const summarySamples = current.samples;
      const summaryPatientId = target.patient_id ?? patient.patient_id;
      const summaryPanel = el("details", null, "hc-details visit-audio-stop-summary", el("summary", "停止後の録音状態・印を確認"));
      summaryPanel.dataset.audioId = String(summaryAudioId);
      const summaryBody = el("div");
      summaryPanel.append(summaryBody);
      // 初回読取は展開ごとに1回。開き直した後の応答は summaryReads の世代で区別する。
      let started = false;
      const readSummary = async signal => {
        const raw = await audioRead("hc/audio-stop-summary", {
          patient: summaryPatientId,
          ...targetParam,
          audio: summaryAudioId,
          client_sent_samples: summarySamples,
        }, signal);
        if (!raw || typeof raw !== "object" || raw.audio_id !== summaryAudioId ||
            (raw.visit_id != null && raw.visit_id !== targetId) ||
            (raw.patient_id != null && summaryPatientId != null && raw.patient_id !== summaryPatientId)) {
          return null;
        }
        return {
          patient_id: summaryPatientId,
          patient_name: patient?.name || target?.patient_name || "",
          date: target.meeting_date || target.visit_date || "",
          start_time: target.start_time || "",
          ...raw,
        };
      };
      const loadInitial = async () => {
        if (!summaryPanel.open || !summaryPanel.isConnected || started) return;
        started = true;
        const sameReader = careScopeGuard();
        const {signal, current: active} = summaryReads.begin(() => summaryPanel.isConnected && closedId === summaryAudioId);
        summaryBody.replaceChildren(el("p", "停止後の録音状態を読み込んでいます…", "hc-quiet", {role: "status"}));
        const summary = await readSummary(signal);
        if (!active()) return;
        if (!summaryPanel.open) {
          started = false;
          return;
        }
        if (!sameReader()) {
          summaryBody.replaceChildren(el("p", "表示範囲または職員が変わったため、停止後の状態表示を閉じました。", "hc-quiet", {role: "status"}));
          return;
        }
        if (!summary) {
          started = false;
          summaryBody.replaceChildren(readProblem("停止後の録音状態を読み込めませんでした。", null, loadInitial, active));
          return;
        }
        summaryBody.replaceChildren(audioStopSummaryView(summary, {
          signal,
          onRefresh: async ({signal: refreshSignal} = {}) => {
            if (!active() || !summaryPanel.open) return null;
            return readSummary(refreshSignal);
          },
        }));
      };
      summaryPanel.ontoggle = () => {
        if (!summaryPanel.open) {
          summaryReads.cancel();
          started = false;
          summaryBody.replaceChildren();
          return;
        }
        void loadInitial();
      };
      status.after(summaryPanel);
    }
    if (box.isConnected) draw().catch(() => {});
  }
  // Ends the recording; resolves once the Mac has been told. "stopped" and "closed" send what was recorded first.
  function end(reason, note = "") {
    if (!live || live.closing) return live?.finished || Promise.resolve();
    const current = live;
    current.closing = true; current.ending = reason; current.note = note;
    current.deadline = audioNow() + AUDIO_WAIT_MS;
    current.finished = new Promise(resolve => {current.done = resolve;});
    // Release the microphone before unwinding listeners, including after a partial start.
    closeAudioInput(current.stream, current.context);
    clearInterval(current.timer);
    audioWatch(current.watch, false);
    // Completing a visit seals its recording. Hold the editor until the final piece and stop settle or time out.
    box.setAttribute("aria-busy", "true");
    document.removeEventListener("visibilitychange", away);
    globalThis.removeEventListener?.("pagehide", away);
    current.node.port.onmessage = null;
    const keep = reason === "stopped" || reason === "closed";
    if (keep && current.filled) current.pending.push(current.buffer.slice(0, current.filled));
    if (!keep) current.pending = [];
    audioBand().stopping();
    if (box.isConnected) status.textContent = AUDIO_CHECKING;
    if (!current.sending) {
      if (current.pending.length) send(); else finish(current);
    }
    // A piece or a stop whose answer never comes does not hold the end: past the wait (10 seconds in all) what is
    // left is given up and the screen ends it there, while the stop may still be on its way.
    const giveUp = () => {
      if (current.over) return;
      const left = current.deadline - audioNow();
      if (left > 0) {current.deadlineTimer = setTimeout(giveUp, left); return;}
      current.pending = [];
      finish(current, true);
      wrapUp(current, AUDIO_ENDED.unknown);
    };
    current.deadlineTimer = setTimeout(giveUp, AUDIO_WAIT_MS);
    return current.finished;
  }
  // Locking the screen, switching apps or leaving the page stops the microphone; what was not sent is a gap.
  function away(event) {if (event.type === "pagehide" || document.visibilityState === "hidden") end("hidden");}
  audioForget();
  audioObserve(audioRecorders, listed);
  draw().catch(() => {box.hidden = true;});
  return box;
}

function visitRecorder(visit, patient) {
  return createAudioRecorder(visit, patient, false);
}

function meetingRecorder(meeting, patient) {
  return createAudioRecorder(meeting, patient, true);
}

// ---------- AudioWorklet: the microphone's samples as 16 kHz, 16-bit mono, low-passed before thinning out ----------
if (typeof registerProcessor === "function") {
  registerProcessor("visit-audio-pcm", class extends AudioWorkletProcessor {
    constructor(options) {
      super();
      this.step = sampleRate / options.processorOptions.target;
      this.at = 0; this.sum = 0; this.count = 0;
    }
    process(inputs) {
      const channel = inputs[0]?.[0];
      if (!channel) return true;
      const out = [];
      for (const value of channel) {
        // A box average over each output sample's span keeps what lies above 8 kHz from folding back.
        this.sum += value; this.count += 1; this.at += 1;
        if (this.at >= this.step) {
          this.at -= this.step;
          const mean = Math.max(-1, Math.min(1, this.sum / this.count));
          out.push(mean < 0 ? mean * 0x8000 : mean * 0x7fff);
          this.sum = 0; this.count = 0;
        }
      }
      if (out.length) this.port.postMessage(Int16Array.from(out));
      return true;
    }
  });
}
if (typeof hcNav !== "undefined") hcNav.audioRecheck = (...args) => audioRecheck(...args);
function visitAudioGuardedEntry(opts) {
  return typeof visitAudioEntryGuard === "function" ? visitAudioEntryGuard(opts) : null;
}
