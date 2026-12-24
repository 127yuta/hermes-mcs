"use strict";
// 訪問の会話の録音（#1421）: 患者の画面の「録音の同意」と、訪問ごとの録音の操作。
// 音声は録りながら1秒ずつ導入先へ送り、端末には残さない（ストレージ・キャッシュ・再送の待ち行列を使わない）。
// 手元に持つのは送っている1片と次の1片だけで、それより遅れたら止めて「届いていない区間がある」と出す。
// 録ってよいかはサーバーが毎回決める。ここは表示と、マイクを開く・閉じることだけを受け持つ。
// このファイルは AudioWorklet の部品としても読み込む（下の registerProcessor の節だけがそこで動く）。

const AUDIO_RATE = 16000;
const AUDIO_STATE = {agreed: "同意する", declined: "同意しない", revoked: "取り消し済み"};

function audioConsentSummary(data) {
  const row = data.consent;
  if (!row) return [["録音の同意", "未記録"]];
  const pairs = [["録音の同意", AUDIO_STATE[row.recording] || row.recording],
    ["説明した日", longDay(row.explained_on)], ["説明した相手", data.choices.recipient[row.recipient] || row.recipient],
    ["外の事業者へ文字を送ること", data.choices.cloud_text[row.cloud_text] || row.cloud_text]];
  if (row.revoked_on) pairs.push(["取り消した日", longDay(row.revoked_on)]);
  return pairs;
}
// Radios without a default: a consent is what the person chose, never what the form preselected.
function audioChoices(legend, name, options, {required = true, checked = ""} = {}) {
  const group = el("fieldset", null, "patient-difference", el("legend", required ? `${legend}（必須）` : legend));
  const radios = Object.entries(options).map(([value, label]) => {
    const radio = el("input", null, "", {type: "radio", name, value, required});
    radio.checked = value === checked;
    group.append(el("label", null, "", radio, el("span", label)));
    return radio;
  });
  return {node: group, value: () => radios.find(radio => radio.checked)?.value || ""};
}
// A read that fails in any way (offline, refused, or before it is sent) is drawn as not read.
async function audioRead(path, params) {
  try {
    return await api(path, params);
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
function audioConsentCard(patient, current) {
  const body = el("div", null, "audio-consent", el("p", "録音の同意を読み込んでいます。", "state-note is-loading", {role: "status"}));
  const box = card("録音の同意", [body], {wide: true});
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
    const cloud = audioChoices("外の事業者へ文字を送ること", "audio-cloud", data.choices.cloud_text,
      {required: false, checked: "unset"});
    actions.submit({
      op: "audio-consent.record",
      body: values => ({patient: patient.patient_id, expected_version: version, values}),
      review: {title: "録音の同意を記録しますか", fields: [patientRef(patient), ["いまの記録", audioConsentSummary(data)[0][1]]],
        description: "説明した内容と、ご本人・ご家族が選んだことだけを記録してください。録音を断っても訪問は受けられます。"
          + (data.consent?.recording === "agreed" ? "「同意しない」を記録すると、この患者の録音の音声をすぐに消します。" : ""),
        controls: [date.node, recipient.node, decision.node, cloud.node], accept: "同意の記録を保存",
        collect: problems => {
          if (decision.value() !== "agreed" && cloud.value() === "agreed") {
            problems.show([{input: cloud.node.querySelector("input"),
              text: "録音に同意しないときは、外の事業者へ文字を送ることに同意できません。"}]);
            return null;
          }
          return {explained_on: date.input.value, recipient: recipient.value(), recording: decision.value(),
            cloud_text: cloud.value() || "unset"};
        }},
      saved: "録音の同意を記録しました。",
    });
  }
  function revoke(data, actions) {
    actions.submit({...audioRevokeRequest(patient, data), saved: "録音の同意を取り消しました。音声を消しました。"});
  }
  function draw(data) {
    if (!data?.choices) {body.replaceChildren(readProblem("録音の同意を読み込めませんでした。", null, reload)); return;}
    const actions = recordActions("録音の同意の操作", reload);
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
        older.append(el("p", `${fmt(row.created_at)}　${AUDIO_STATE[row.recording] || row.recording}`, "hc-quiet"));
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
const AUDIO_ENDED = {
  stopped: "録音を止めました。",
  gap: "録音が止まりました。届いていない区間があります。",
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
};

// The recording controls of one visit; mounted where the visit is open. Nothing shows when the visit may not be
// recorded (no consent, recording refused for this visit, recording switched off, not today's planned visit).
// The consent and its withdrawal sit on their own line, apart from the start and "not this time" buttons.
function visitRecorder(visit, patient) {
  const box = el("div", null, "visit-audio", {hidden: true, tabIndex: -1});
  const consentLine = el("p", null, "visit-audio-consent", {hidden: true});
  const status = el("p", "", "visit-audio-status", {role: "status"});
  const controls = el("div", null, "schedule-buttons");
  const message = el("p", "", "hc-quiet", {role: "status", tabIndex: -1});
  box.append(el("h4", "会話の録音"), consentLine, status, controls, message);
  let live = null; // {stream, context, node, audioId, seq, pending, sending, samples, timer}
  let starting = false; // a second tap while the microphone is being opened does nothing
  let drawn = false; // once shown, a failed read keeps what is on screen (the end of a recording above all)
  let closedId = null; // the segment this screen just stopped; the board may still list it as recording briefly

  function button(text, tone, onclick) {
    return el("button", text, tone === "primary" ? "button button-primary" : tone === "text" ? "text-button" : "button",
      {type: "button", onclick});
  }
  async function draw(focus = false) {
    const data = await audioRead("hc/audio-status", {visit: visit.visit_id});
    if (focus && !box.isConnected) return;
    if (!data) {
      if (!drawn) box.hidden = true;
      return;
    }
    drawn = true;
    const blocked = ["disabled", "no_consent", "refused", "visit_closed", "not_today"].includes(data.blocked);
    const kept = data.segments.filter(segment => segment.state !== "deleted");
    box.hidden = blocked && !kept.length && !live;
    if (box.hidden) return;
    const seconds = kept.reduce((sum, segment) => sum + segment.seconds, 0);
    const gaps = kept.some(segment => segment.has_gap);
    status.textContent = kept.length ? `この訪問の録音 ${audioClock(seconds)}${gaps ? "（届いていない区間があります）" : ""}` : "";
    consentLine.hidden = !data.consent_agreed;
    if (data.consent_agreed) consentLine.replaceChildren(el("span", "録音の同意あり"), button("同意を取り消す", "text", revoke));
    else consentLine.replaceChildren();
    const elsewhere = data.live && data.live.audio_id !== closedId;
    controls.replaceChildren();
    if (live) return;
    if (data.blocked === null && !elsewhere) controls.append(button("今回は録音しない", "text", refuse));
    if (data.can_start && !audioRecorderSupported()) message.textContent = AUDIO_ENDED.unsupported;
    else if (data.can_start) {
      controls.prepend(button(kept.length ? "ここから録音を始める" : "録音を始める", "primary", () => start(data)));
    } else if (data.blocked === "too_long") {
      message.textContent = HC_ERRORS.audio_too_long;
    } else if (data.blocked === null && elsewhere) {
      message.textContent = "別の端末でこの訪問を録音しています。";
    } else if (data.blocked === null && data.caller_blocked) {
      message.textContent = AUDIO_CALLER[data.caller_blocked] || AUDIO_CALLER.auth_required;
    }
    if (focus) message.focus({preventScroll: true});
  }
  async function refuse() {
    const choice = await reviewAction({title: "この訪問では録音しませんか",
      fields: [["訪問", visitWhen(visit)]],
      description: "この訪問ではこのあと録音できなくなります。この訪問で録った音声があれば消します。手入力の記録はそのまま書けます。",
      accept: "録音しないと記録する", owner: box});
    if (!choice || !box.isConnected) return;
    try {
      await hcPost("audio.refuse", {visit: visit.visit_id}, {quiet: true});
      message.textContent = "この訪問では録音しないと記録しました。";
    } catch (error) {
      message.textContent = error.message;
    }
    await draw(true);
  }
  async function revoke() {
    if (live) end("gap");
    const data = await audioRead("hc/audio-consent", {patient: visit.patient_id});
    if (!box.isConnected) return;
    if (data?.consent?.recording !== "agreed") return draw(true);
    const request = audioRevokeRequest(patient, data);
    const choice = await reviewAction({...request.review, owner: box});
    if (!choice || !box.isConnected) return;
    try {
      await hcPost(request.op, request.body(choice), {quiet: true});
      message.textContent = "録音の同意を取り消しました。この患者の録音の音声を消しました。";
    } catch (error) {
      message.textContent = error.message;
    }
    await draw(true);
  }
  async function start(data) {
    if (starting || live) return;
    starting = true;
    try {
      await open(data);
    } finally {
      starting = false;
    }
  }
  async function open(data) {
    controls.replaceChildren();
    message.textContent = "マイクの許可を待っています…";
    // Made inside the tap itself: a phone's browser starts sound only from a person's action.
    const context = new AudioContext();
    let stream, segment, node;
    try {
      stream = await navigator.mediaDevices.getUserMedia({audio: {channelCount: 1, echoCancellation: true, noiseSuppression: true}});
    } catch {
      context.close().catch(() => {});
      message.textContent = AUDIO_ENDED.denied;
      return draw();
    }
    if (!box.isConnected) {stream.getTracks().forEach(track => track.stop()); context.close().catch(() => {}); return;}
    try {
      await context.resume();
      await context.audioWorklet.addModule(new URL("visit_audio.js", document.baseURI));
      node = new AudioWorkletNode(context, "visit-audio-pcm", {processorOptions: {target: AUDIO_RATE}});
      context.createMediaStreamSource(stream).connect(node);
      // The permission prompt can take a while: the server decides again before a single piece is kept.
      segment = (await hcPost("audio.start", {visit: visit.visit_id}, {quiet: true})).segment;
    } catch (error) {
      stream.getTracks().forEach(track => track.stop());
      context.close().catch(() => {});
      message.textContent = error.code ? error.message : AUDIO_ENDED.unsupported;
      return draw();
    }
    live = {stream, context, node, audioId: segment.audio_id, seq: 0, pending: [], sending: false, samples: 0,
      buffer: new Int16Array(data.piece_max_samples), filled: 0};
    for (const track of stream.getAudioTracks()) {
      track.onended = () => end("gap");
      track.onmute = () => end("gap");
    }
    node.port.onmessage = event => collect(event.data);
    // While it records, the visit list holds its redraw as it does for an unsaved form (record_forms.js).
    trackEditor(box, true, "会話の録音");
    document.addEventListener("visibilitychange", away);
    globalThis.addEventListener?.("pagehide", away);
    live.timer = setInterval(() => {
      if (!box.isConnected) return end("gap");
      status.textContent = `録音中 ${audioClock(Math.floor(live.samples / AUDIO_RATE))}`;
    }, 500);
    status.textContent = "録音中 00:00";
    message.textContent = "";
    box.classList.add("is-recording");
    controls.replaceChildren(button("録音を止める", "primary", () => end("stopped")));
    controls.firstChild.focus();
  }
  function collect(samples) {
    if (!live) return;
    let at = 0;
    while (at < samples.length) {
      const take = Math.min(samples.length - at, live.buffer.length - live.filled);
      live.buffer.set(samples.subarray(at, at + take), live.filled);
      live.filled += take; at += take; live.samples += take;
      if (live.filled === live.buffer.length) {
        queue(live.buffer);
        live.buffer = new Int16Array(live.buffer.length); live.filled = 0;
      }
    }
  }
  function queue(piece) {
    // One piece in flight and one waiting: a phone that cannot keep up stops instead of piling sound up.
    if (live.pending.length >= 1 && live.sending) return end("gap");
    live.pending.push(piece);
    send();
  }
  async function send() {
    if (!live || live.sending || !live.pending.length) return;
    const current = live;
    current.sending = true;
    const piece = current.pending.shift();
    try {
      await hcPost("audio.piece", {visit: visit.visit_id, audio: current.audioId, seq: current.seq, pcm: audioBase64(piece)},
        {quiet: true});
      current.seq += 1;
    } catch (error) {
      current.sending = false;
      current.pending = [];
      if (live !== current) return;
      if (current.closing) finish(current, true);
      else end("gap", error.code === "audio_not_allowed" ? error.message : "");
      return;
    }
    current.sending = false;
    if (live === current) {
      if (current.closing && !current.pending.length) finish(current);
      else send();
    }
  }
  async function finish(current, lost = false) {
    let text = lost ? AUDIO_ENDED.gap : AUDIO_ENDED[current.ending] || AUDIO_ENDED.gap;
    try {
      const stopped = (await hcPost("audio.stop", {visit: visit.visit_id, audio: current.audioId, last_seq: current.seq - 1},
        {quiet: true})).segment;
      if (stopped.has_gap) text = AUDIO_ENDED.gap;
    } catch {
      text = AUDIO_ENDED.gap;
    }
    closedId = current.audioId;
    if (live === current) live = null;
    box.classList.remove("is-recording");
    message.textContent = current.note || text;
    await draw(true);
  }
  function end(reason, note = "") {
    if (!live || live.closing) return;
    const current = live;
    current.closing = true; current.ending = reason; current.note = note;
    clearInterval(current.timer);
    trackEditor(box, false);
    document.removeEventListener("visibilitychange", away);
    globalThis.removeEventListener?.("pagehide", away);
    current.node.port.onmessage = null;
    if (reason === "stopped" && current.filled) current.pending.push(current.buffer.slice(0, current.filled));
    current.stream.getTracks().forEach(track => track.stop());
    current.context.close().catch(() => {});
    if (reason !== "stopped") current.pending = [];
    controls.replaceChildren();
    status.textContent = "録音を止めています…";
    if (!current.sending) {
      if (current.pending.length) send(); else finish(current);
    }
  }
  // Leaving the page, locking the screen or switching apps stops the microphone; what was not sent is lost.
  // Closing the visit row is noticed by the clock of the recording (below 1 second).
  function away(event) {if (event.type === "pagehide" || document.visibilityState === "hidden") end("gap");}
  draw().catch(() => {box.hidden = true;});
  return box;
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
