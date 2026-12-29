"use strict";

// 訪問の行や実施画面から文字を開いたときも、同じ処方との照合結果を使う。
if (typeof visitTranscriptMarks !== "undefined") {
  visitTranscriptMarks = async params => (await api("hc/pharmacy/conversation-marks", params)).marks;
}

// The visit checklist and the register use the same draft eligibility. Inference readiness
// controls generation only. A pharmacist can still choose individual rule-based candidates.
function visitRecordDrafts(visit, record, patient, fields, none, limits, {initialVisit = null, voice = null} = {}) {
  const canDraft = record?.status !== "confirmed" && (visit.visit_status || visit.status) !== "cancelled";
  const ready = purpose => canDraft && hc.meta?.ready_inferences?.includes("pharmacy." + purpose);
  const memoDraft = visitRecordDraft(visit, patient, fields, none, limits, false, ready("visit_memo"), {initialVisit});
  const conversationReady = ready("visit_conversation");
  const conversation = visitRecordDraft(visit, patient, fields, none, limits, true, conversationReady, {voice, canDraft});
  return {memoDraft, conversationReady, conversation};
}

function visitRecordDraft(visit, patient, fields, none, limits, conversation, ready,
  {initialVisit = null, voice = null, canDraft = false} = {}) {
  const visitId = visit.visit_id;
  const actor = hc.actor, purpose = conversation ? "pharmacy.visit_conversation" : "pharmacy.visit_memo";
  const title = conversation ? "会話から下書きを作る" : "メモを項目に分ける";
  const box = el("section", null, "note-memo-draft", {"aria-label": conversation ? (ready ? title : "会話の文字") : "保存済みの訪問メモ"});
  const start = el("button", title, "button", {type: "button"});
  const stop = el("button", "やめる", "text-button", {type: "button", hidden: true});
  const status = el("p", "", "hc-quiet", {role: "status"});
  const source = el("p", "", "hc-memo-old"), list = el("div", null, "note-memo-options");
  const related = el("div", null, "note-memo-draft");
  const existing = conversation && (voice?.querySelector(".visit-transcript")?.visitTranscript?.forDraft(patient, visitId)
    || visitTranscriptFor(visitId));
  const transcript = conversation && (existing || visitTranscript({...visit, patient_id: visit.patient_id ?? patient}, {patient_id: patient}));
  const recording = ref => fmt(ref.created_at, {hour: "2-digit", minute: "2-digit"}) + " からの録音";
  const stillInScope = careScopeGuard();
  function shown(element = box) {
    if (document.hidden) return false;
    for (let node = element; node; node = node.parentElement) {
      if (node.hidden || node.inert || (node.tagName === "DETAILS" && !node.open)) return false;
    }
    return true;
  }
  let displayed = null, failedOpening = false;
  function recoverMemo(row) {
    // Only a validated visit retry may repair the initial display. A newer memo check owns its result.
    if (!failedOpening || !current(0)) return;
    failedOpening = false;
    display(row.memo?.latest);
  }
  function display(memo) {
    displayed = memo;
    source.replaceChildren(el("span", memo?.body || "この訪問に保存済みのメモは見つかりません。"));
    if (!memo || !shown()) return;
    api("hc/pharmacy/conversation-marks", {patient, visit: visitId, memo: memo.memo_id}).then(data => {
      if (!current() || !shown() || displayed !== memo || data.memo_id !== memo.memo_id || !data.marks?.length) return;
      source.replaceChildren(transcriptText(memo.body, data.marks),
        el("small", "波線の語は処方と辞書に見つからない語です。", "hc-quiet"));
    }).catch(() => {}); // 照合できなくても原文を残す。
  }
  async function savedMemo(page) {
    const row = (await (page ?? api("hc/visits", {patient, visit: visitId}))).items[0];
    if (row?.visit_id !== visitId || row.patient_id !== patient) throw new Error();
    return row.memo?.latest;
  }
  const choices = new Map(), beforeInsert = new Map();
  // Saved sources carry forward on the server. A write owns only the entries it sent.
  const candidateRefs = new Set();
  let generation = 0, run = null, request = null, stopWatching = null;
  const current = (id = generation) => box.isConnected && generation === id && stillInScope() &&
    visit.visit_id === visitId && (visit.patient_id ?? patient) === patient;
  const cancel = token => {
    if (token && hc.actor === actor) hcPost("inference.cancel", {patient, run: token}, {quiet: true}).catch(() => {});
  };
  const finish = message => {
    stopWatching?.();
    status.textContent = message;
    start.disabled = false;
    stop.hidden = true;
    run = null;
  };
  stop.onclick = () => {
    generation++;
    cancel(run);
    finish(conversation ? "下書きの作成をやめました。" : "振り分けを中止しました。");
    start.focus();
  };
  const problem = state => {
    if (state === "gone" || state === "expired") return finish("期限が切れました。もう一度お試しください。");
    if (conversation) return finish(state === "stale" ? "会話か記録が更新されました。もう一度お試しください。" :
      "今は作れません。会話を見ながら入力できます。");
    finish(state === "stale" ? "メモか訪問が更新されました。もう一度分けてください。" :
      state === "too_long" ? "メモが長いため分けられません。メモを見ながら入力できます。" :
      "今は分けられません。メモを見ながら入力できます。");
  };
  const link = (ref, input, label = "元の発言") => {
    const button = el("button", label, "text-button", {type: "button"});
    button.onclick = () => {
      // Related statements can sit in a separate checklist row while the draft is folded.
      const active = () => current() && button.isConnected && shown(button);
      if (!active()) return;
      if (input) revealEditorField(input);
      (input || button).focus();
      return transcript.open({...ref, confirmed: true}, active); // the draft is made from the confirmed text
    };
    return button;
  };
  function candidate(key, label, part, evidence, initial = false) {
    const input = fields.get(key);
    const add = el("button", "", "button", {type: "button"});
    const reject = el("button", "この候補を見送る", "text-button", {type: "button"});
    const note = el("p", "", "hc-quiet", {role: "status"});
    const caption = () => {
      add.textContent = conversation ? (input.value ? "末尾に追加" : "この欄に入れる") : label + "に追加";
    };
    caption();
    input.addEventListener("input", caption);
    const choice = {text: part.text};
    if (!choices.has(key)) choices.set(key, []);
    choices.get(key).push(choice);
    reject.onclick = () => {
      if (reject.disabled || !box.isConnected || actor !== hc.actor) return;
      choice.rejected = true;
      add.disabled = reject.disabled = true;
      note.textContent = "見送りました。";
      // The field can sit in a closed row of the visit's list: open the way to it before the focus moves there.
      revealEditorField(input);
      input.focus();
    };
    function insert(focus) {
      if (add.disabled || !box.isConnected || actor !== hc.actor) return;
      if (key === "leftover" && none.checked) {
        note.textContent = "残薬を記入する場合は「残薬なしを確認」を外してください。"; return;
      }
      const next = input.value ? input.value + "\n" + part.text : part.text;
      if (next.length > limits[key]) {
        note.textContent = limits[key] + "字を超えるため追加できません。元の" + (conversation ? "発言" : "メモ") +
          "を見ながら入力してください。"; return;
      }
      if (!beforeInsert.has(key)) beforeInsert.set(key, input.value);
      input.value = next;
      input.dispatchEvent(new Event("input", {bubbles: true}));
      choice.added = true;
      add.disabled = reject.disabled = true;
      note.textContent = focus ? "追加しました。" : "下書きに入れました。";
      if (focus) {
        revealEditorField(input);
        input.focus();
      }
    }
    add.onclick = () => insert(true);
    const item = el("div", null, "note-memo-item", el("strong", label));
    if (part.verbatim) item.append(el("span", "発言のまま", "hc-quiet"));
    item.append(el("p", part.text, "hc-memo-old"));
    if (part.unmatched?.length) {
      const chars = Array.from(part.text);
      item.append(el("p", "処方と一致しない語　" +
        part.unmatched.map(m => chars.slice(m.start, m.end).join("")).join("、")));
    }
    if (initial) insert(false);
    item.append(...evidence);
    if (!choice.added) item.append(add, reject);
    item.append(note);
    list.append(item);
  }
  function show(memo, result) {
    request = result.request;
    const value = result.value, chars = Array.from(memo?.body || "");
    if (conversation) {
      const states = {gap: "届かなかった区間があります", unprocessed: "文字にする前です", queued: "文字にする順番待ちです",
        offsite_excluded: "この Mac の外のバックアップから戻したため、会話の文字はありません",
        running: "文字にしています", failed: "文字にできませんでした", recording: "録音中です"};
      if (value.incomplete) list.append(el("p", "録音の一部は文字になっていません。"));
      for (const issue of value.issues) list.append(el("p", recording(issue) + "　" + states[issue.state]));
      if (value.more) list.append(el("p", "表示できなかった残りがあります。会話の文字も確認してください。"));
      for (const ref of value.related) related.append(link(ref, fields.get("patient_specific"),
        "関連する発言　" + recording(ref) + "　" + transcriptTime(ref.start_sample)));
    }
    for (const [key, label, options] of PHARMACY_RECORD_FIELDS) {
      if (options || key === "patient_specific" || key === "interactions" || !fields.has(key)) continue;
      if (conversation) {
        for (const item of value.fields.filter(item => item.field === key && item.refs?.length)) {
          candidate(key, label, item, item.refs.map(ref => link(ref, fields.get(key))));
        }
      } else {
        const initial = !fields.get(key).value && !(key === "leftover" && none.checked);
        for (const part of value[key] || []) {
          if (chars.slice(part.start, part.end).join("") !== part.text) continue;
          candidate(key, label, part, [el("details", null, "review-evidence", el("summary", "メモの該当部分"),
            el("p", null, "hc-memo-old", el("span", chars.slice(0, part.start).join("")),
              el("mark", part.text), el("span", chars.slice(part.end).join(""))))], initial);
        }
      }
    }
    if (value.unplaced?.length) list.append(el("h5", "振り分けていないメモ"),
      ...value.unplaced.map(part => el("p", part.text, "hc-memo-old")));
    if (value.omissions?.length) {
      list.append(el("h5", "下書きに入っていない薬の名前と数字"));
      for (const ref of value.omissions) list.append(el("div", null, "note-memo-item",
        el("span", ref.quote + (ref.match ? "" : "（処方と一致しません）")), link(ref)));
    }
    const instruction = conversation ? "追加したい文を選んでください。入力済みの欄には末尾に追加します。" :
      "空欄に入れた文を確認してください。記入済みの欄には文を選んで追加できます。";
    finish(choices.size ? instruction : "追加できる候補はありません。");
    start.hidden = true;
  }
  // A run can be shared by another device. Pause this reader, never the job, when leaving the form.
  function monitor(id, memo, job) {
    const reads = panelReads();
    let wake = null, closed = false;
    const observer = typeof MutationObserver === "function" ? new MutationObserver(changed) : null;
    function close() {
      closed = true;
      observer?.disconnect();
      document.removeEventListener("visibilitychange", changed);
      reads.cancel();
      wake?.();
      stopWatching = null;
    }
    function changed() {
      if (closed) return;
      if (!current(id)) return close();
      if (!shown()) reads.cancel();
      else wake?.();
    }
    stopWatching = close;
    // Only direct changes along this form's ancestor chain can hide or remove it.
    for (let node = box; node; node = node.parentElement) {
      observer?.observe(node, {childList: true, attributes: true, attributeFilter: ["hidden", "inert", "open"]});
    }
    document.addEventListener("visibilitychange", changed);
    pollUntil(async attempt => {
      while (!closed && current(id)) {
        if (!shown()) {
          await new Promise(resolve => {wake = resolve;});
          wake = null;
          continue;
        }
        const read = reads.begin(() => current(id) && shown());
        try {
          const result = await api("hc/inference-run", {patient, actor, run: job.run}, {signal: read.signal});
          if (!read.current()) continue;
          if (result.state !== "gone" && (result.run !== job.run || result.request !== job.request)) {
            problem();
            return true;
          }
          if (result.state === "running" && attempt < 110) {
            if (result.total) status.textContent = "下書きを作っています　" + result.completed + " / " + result.total;
            return false;
          }
          if (result.state === "done") show(memo, result);
          else {
            if (result.state === "running") cancel(job.run);
            problem(result.state);
          }
        } catch {
          if (!read.current()) continue;
          problem();
        }
        return true;
      }
      if (!closed) close();
      return true;
    }, 2000);
  }
  start.onclick = async () => {
    if (start.disabled || !current() || !shown()) return;
    const id = ++generation;
    start.disabled = true; stop.hidden = false;
    try {
      let memo;
      if (!conversation) {
        status.textContent = "保存済みのメモを確認しています…";
        memo = await savedMemo();
        if (!current(id)) return;
        if (!shown()) return finish("メモを確認し直してから、もう一度分けてください。");
        display(memo);
        if (!memo) return finish("この訪問に保存済みのメモは見つかりません。");
      }
      status.textContent = conversation ? "会話から下書きを作っています…" : "メモを項目に分けています…";
      const job = await hcPost("inference.start", {purpose, patient, id: conversation ? visitId : memo.memo_id}, {quiet: true});
      if (!current(id)) {
        if (generation !== id) cancel(job.run); // Explicit stop while the start receipt was in flight.
        return;
      }
      if (job.state !== "running" || !job.run) return problem(job.state);
      run = job.run;
      monitor(id, memo, job);
    } catch {if (current(id)) problem();}
  };
  function decision() {
    const outcomes = {};
    for (const [key, items] of choices) {
      const used = items.filter(item => item.added);
      const value = fields.get(key).value;
      if (used.length) {
        outcomes[key] = !value.trim() || value === beforeInsert.get(key) ? "rejected"
          : used.every(item => value.split("\n").includes(item.text)) ? "accepted" : "edited";
      } else if (items.every(item => item.rejected)) outcomes[key] = "rejected";
    }
    if (!Object.keys(outcomes).length) return null;
    // 別の欄へ切り取って移しても、会話を入れた事実は欄ごとの採否と別に残す。
    const decision = {request, fields: outcomes};
    if (conversation && beforeInsert.size) decision.inserted = true;
    return decision;
  }
  if (!conversation) {
    box.append(el("h5", "保存済みの訪問メモ"), source);
    if (visit.memo?.latest) Promise.resolve().then(() => {if (current(0)) display(visit.memo.latest);});
    else {
      source.replaceChildren("メモを読み込んでいます…");
      savedMemo(initialVisit).then(memo => {
        if (current(0)) display(memo);
      }).catch(() => {
        if (current(0)) {
          failedOpening = true;
          source.replaceChildren("保存済みのメモを読み込めませんでした。");
        }
      });
    }
  }
  if (ready) box.append(start, stop);
  else if (!conversation) status.textContent = visit.status === "confirmed" || visit.visit_status === "cancelled" || visit.status === "cancelled"
    ? "確定後や中止した訪問ではメモを振り分けられません。"
    : "振り分けの設定か準備が整っていません。メモを見ながら入力できます。";
  const candidates = conversation && canDraft && typeof transcriptCandidatesPanel === "function" && canReviewTranscriptCandidates();
  if (!conversation || ready || candidates) box.append(status);
  if (!conversation || ready) box.append(list);
  if (candidates) {
    const candWrap = el("details", null, "hc-details", el("summary", "会話から確認候補を見る"));
    const candBody = el("div");
    candWrap.append(candBody);
    const canRead = () => current() && candWrap.isConnected && canReviewTranscriptCandidates();
    let mounted = false;
    candWrap.ontoggle = async () => {
      if (!candWrap.open || mounted || !canRead()) return;
      mounted = true;
      candBody.replaceChildren(el("p", "録音を確認しています…", "hc-quiet", {role: "status"}));
      try {
        const data = await api("hc/transcript", {patient, visit: visitId});
        if (!canRead()) return;
        const readyRecs = (data?.recordings || []).filter(r => r.state === "ready" && Number.isSafeInteger(r.audio_id));
        if (!readyRecs.length) {
          candBody.replaceChildren(el("p", "文字化済みの録音はまだありません。", "hc-quiet"));
          return;
        }
        const fieldLabels = new Map(PHARMACY_RECORD_FIELDS.map(([k, lbl]) => [k, lbl]));
        const navigateCandidate = (item, rec) => {
          const kind = item?.candidate_kind || "";
          const order = kind === "claim_diff"
            ? (none?.checked ? ["adherence", "points", "patient_specific"] : ["leftover", "adherence", "points", "patient_specific"])
            : kind === "question"
              ? ["consultation", "points", "patient_specific"]
              : kind === "promise"
                ? ["points", "consultation", "support", "patient_specific"]
                : ["points", "patient_specific", "consultation"];
          const targetKey = order.find(k => fields?.has(k)) || null;
          const input = targetKey ? fields.get(targetKey) : null;
          const label = (targetKey && fieldLabels.get(targetKey)) || "訪問記録";
          if (!input) {
            status.textContent = "候補を採用しました。会話の文字を見ながら対応する欄へ記入してください。";
            return;
          }
          revealEditorField(input);
          const quote = String(item?.quote || "").trim();
          const limit = limits?.[targetKey] || 0;
          if (quote && !(targetKey === "leftover" && none?.checked)) {
            const next = input.value ? `${input.value}\n${quote}` : quote;
            // Field limits and saved offsets use the same code points as the board.
            const spanEnd = Array.from(next).length;
            if (!limit || spanEnd <= limit) {
              candidateRefs.add({
                field: targetKey,
                origin_kind: "transcript_direct",
                audio_id: rec.audio_id,
                transcript_version: item?.transcript_version ?? rec.version ?? 1,
                segment_n: item?.segment_n ?? item?.segment ?? 0,
                correction_version: item?.correction_version ?? 0,
                span_start: spanEnd - Array.from(quote).length,
                span_end: spanEnd,
                excerpt: quote,
              });
              input.value = next;
              input.dispatchEvent(new Event("input", {bubbles: true}));
              status.textContent = `採用した候補を「${label}」欄へ転記しました。内容を確認してください。`;
            } else {
              status.textContent = `候補を採用しました。「${label}」欄は文字数上限のため、内容を確認して記入してください。`;
            }
          } else {
            status.textContent = `候補を採用しました。「${label}」欄で内容を確認して記入してください。`;
          }
          input.scrollIntoView?.({block: "center"});
          input.focus?.();
        };
        candBody.replaceChildren(...readyRecs.map(rec => transcriptCandidatesPanel(
          patient,
          {...visit, patient_id: visit.patient_id ?? patient},
          {audio_id: rec.audio_id, transcript_version: rec.version ?? 1},
          {
            current: canRead,
            onOpenOriginal: (ref, active = canRead) => transcript?.open?.({
              audio_id: rec.audio_id,
              version: ref?.transcript_version ?? rec.version ?? 1,
              segment: ref?.segment_n ?? ref?.segment ?? 0,
              correction_version: ref?.manual ? undefined : ref?.correction_version ?? 0,
              start: ref?.char_start ?? ref?.start,
              end: ref?.char_end ?? ref?.end,
              confirmed: true, // candidates are found in the confirmed text
            }, active),
            onNavigate: item => navigateCandidate(item, rec),
          },
        )));
      } catch {
        if (canRead()) {
          mounted = false;
          candBody.replaceChildren(el("p", "確認候補の録音一覧を読み込めませんでした。", "hc-quiet"));
        }
      }
    };
    box.append(candWrap);
  }
  if (transcript && !existing) box.append(transcript.box);
  if (conversation && !ready && !candidates && existing) box.hidden = true;
  return {box, related, decision, recoverMemo, transcriptRefs: () => [...candidateRefs],
    acknowledgeTranscriptRefs: sent => sent.forEach(ref => candidateRefs.delete(ref))};
}
