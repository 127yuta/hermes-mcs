"use strict";

// 訪問の行や実施画面から文字を開いたときも、同じ処方との照合結果を使う。
if (typeof visitTranscriptMarks !== "undefined") {
  visitTranscriptMarks = async params => (await api("hc/pharmacy/conversation-marks", params)).marks;
}

function visitRecordDraft(visit, patient, fields, none, limits, conversation) {
  const visitId = visit.visit_id;
  const actor = hc.actor, purpose = conversation ? "pharmacy.visit_conversation" : "pharmacy.visit_memo";
  const title = conversation ? "会話から下書きを作る" : "メモを項目に分ける";
  const box = el("section", null, "note-memo-draft", {"aria-label": title});
  const start = el("button", title, "button", {type: "button"});
  const stop = el("button", "やめる", "text-button", {type: "button", hidden: true});
  const status = el("p", "", "hc-quiet", {role: "status"});
  const source = el("p", "", "hc-memo-old"), list = el("div", null, "note-memo-options");
  const related = el("div", null, "note-memo-draft");
  const transcript = conversation && visitTranscript(visit, {patient_id: patient});
  const choices = new Map();
  let generation = 0, run = null, request = null;
  const current = id => box.isConnected && generation === id && hc.actor === actor;
  const cancel = token => {
    if (token && hc.actor === actor) hcPost("inference.cancel", {patient, run: token}, {quiet: true}).catch(() => {});
  };
  const finish = message => {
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
      if (!box.isConnected || hc.actor !== actor) return;
      (input || button).focus();
      return transcript.open(ref);
    };
    return button;
  };
  function candidate(key, label, part, evidence) {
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
      input.focus();
    };
    add.onclick = () => {
      if (add.disabled || !box.isConnected || actor !== hc.actor) return;
      if (key === "leftover" && none.checked) {
        note.textContent = "残薬を記入する場合は「残薬なしを確認」を外してください。"; return;
      }
      const next = input.value ? input.value + "\n" + part.text : part.text;
      if (next.length > limits[key]) {
        note.textContent = limits[key] + "字を超えるため追加できません。元の" + (conversation ? "発言" : "メモ") +
          "を見ながら入力してください。"; return;
      }
      input.value = next;
      input.dispatchEvent(new Event("input", {bubbles: true}));
      choice.added = true;
      add.disabled = reject.disabled = true;
      note.textContent = "追加しました。";
      input.focus();
    };
    const item = el("div", null, "note-memo-item", el("strong", label));
    if (part.verbatim) item.append(el("span", "発言のまま", "hc-quiet"));
    item.append(el("p", part.text, "hc-memo-old"));
    if (part.unmatched?.length) {
      const chars = Array.from(part.text);
      item.append(el("p", "処方と一致しない語　" +
        part.unmatched.map(m => chars.slice(m.start, m.end).join("")).join("、")));
    }
    item.append(...evidence, add, reject, note);
    list.append(item);
  }
  function show(memo, result) {
    request = result.request;
    const value = result.value, chars = Array.from(memo?.body || "");
    if (conversation) {
      const states = {gap: "届かなかった区間があります", unprocessed: "文字にする前です", queued: "文字にする順番待ちです",
        running: "文字にしています", failed: "文字にできませんでした", recording: "録音中です"};
      if (value.incomplete) list.append(el("p", "録音の一部は文字になっていません。"));
      for (const issue of value.issues) list.append(el("p", "録音 " + issue.audio_id + "　" + states[issue.state]));
      if (value.more) list.append(el("p", "表示できなかった残りがあります。会話の文字も確認してください。"));
      for (const ref of value.related) related.append(link(ref, fields.get("patient_specific"),
        "関連する発言　録音 " + ref.audio_id + " の " + (ref.segment + 1) + " 番目"));
    }
    for (const [key, label, options] of PHARMACY_RECORD_FIELDS) {
      if (options || key === "patient_specific" || key === "interactions" || !fields.has(key)) continue;
      if (conversation) {
        for (const item of value.fields.filter(item => item.field === key && item.refs?.length)) {
          candidate(key, label, item, item.refs.map(ref => link(ref, fields.get(key))));
        }
      } else {
        for (const part of value[key] || []) {
          if (chars.slice(part.start, part.end).join("") !== part.text) continue;
          candidate(key, label, part, [el("details", null, "review-evidence", el("summary", "メモの該当部分"),
            el("p", null, "hc-memo-old", el("span", chars.slice(0, part.start).join("")),
              el("mark", part.text), el("span", chars.slice(part.end).join(""))))]);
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
    finish(choices.size ? "追加したい文を選んでください。入力済みの欄には末尾に追加します。" : "追加できる候補はありません。");
    start.hidden = true;
  }
  start.onclick = async () => {
    if (start.disabled || actor !== hc.actor) return;
    const id = ++generation;
    start.disabled = true; stop.hidden = false;
    try {
      let memo;
      if (!conversation) {
        status.textContent = "保存済みのメモを確認しています…";
        const row = (await api("hc/visits", {patient, visit: visitId})).items[0];
        if (!current(id)) return;
        if (row?.visit_id !== visitId || row.patient_id !== patient) return problem("stale");
        memo = row.memo?.latest;
        source.textContent = memo?.body || "";
        if (!memo) return finish("この訪問に保存済みのメモは見つかりません。");
      }
      status.textContent = conversation ? "会話から下書きを作っています…" : "メモを項目に分けています…";
      const job = await hcPost("inference.start", {purpose, patient, id: conversation ? visitId : memo.memo_id}, {quiet: true});
      if (!current(id)) {cancel(job.run); return;}
      if (job.state !== "running" || !job.run) return problem(job.state);
      run = job.run;
      pollUntil(async attempt => {
        if (!current(id)) {if (run === job.run) cancel(job.run); return true;}
        try {
          const result = await api("hc/inference-run", {patient, actor, run: job.run});
          if (!current(id)) return true;
          if (result.state === "running" && attempt < 110) {
            if (result.total) status.textContent = "下書きを作っています　" + result.completed + " / " + result.total;
            return false;
          }
          if (result.state === "done" && result.request === job.request && result.run === job.run) show(memo, result);
          else {
            if (result.state === "running") cancel(job.run);
            problem(result.state);
          }
        } catch {if (current(id)) problem();}
        return true;
      }, 2000);
    } catch {if (current(id)) problem();}
  };
  function decision() {
    const outcomes = {};
    for (const [key, items] of choices) {
      const used = items.filter(item => item.added);
      if (used.length) outcomes[key] = used.every(item => fields.get(key).value.split("\n").includes(item.text)) ? "accepted" : "edited";
      else if (items.every(item => item.rejected)) outcomes[key] = "rejected";
    }
    return Object.keys(outcomes).length ? {request, fields: outcomes} : null;
  }
  box.append(start, stop, status, source, list);
  if (transcript) box.append(transcript.box);
  return {box, related, decision};
}
