"use strict";
// One visit's draft record, asked in the order of the visit itself. The fields, their names, their limits and the
// writes are those of visitRecordForm; only the grouping differs. A draft is not a confirmation, so a change is saved
// as a draft by itself, without a second question. A confirmed record is corrected in the register, not here.
const RECORD_CHECK_ROWS = [
  ["condition", "体調の変化・薬物有害事象の有無", ["condition_change", "adverse_event"]],
  ["adherence", "服用の状況", ["adherence"]],
  ["leftover", "残薬・残薬の調整の要否", ["leftover", "leftover_adjustment"]],
  ["storage", "保管の状況", ["storage"]],
  ["concurrent", "併用している薬・食品、相互作用の確認", ["concurrent", "interactions"]],
  ["support", "服用の支援", ["support"]],
  ["guidance", "指導の内容", ["guidance"]],
  ["contact", "相談・連絡", ["consultation", "contact_physician", "contact_team"]],
  ["specific", "患者個別の確認結果・今後の留意点", ["patient_specific", "points"]],
];

// A read-back can finish after a change of operator, assignment or visit. A retired editor
// may neither apply that reply nor retry its first write under the next operator's name.
function visitAutosaveGuard(root, status, current) {
  const {actor, view, patient} = hc, valid = careScopeGuard();
  let expired = false;
  const check = error => {
    if (expired || !root.isConnected) return false;
    if (valid() && view === hc.view && patient === hc.patient && !visitAccessLost(error)) {
      // A concurrent edit can lock this same screen. Keep its unsent input for the original operator.
      return !current || current();
    }
    expired = true;
    trackEditor(root, false);
    changedField.delete(root);
    delete root.dataset.unsaved;
    delete root.dataset.autosave;
    status.replaceChildren();
    status.classList.add("state-note");
    const reason = actor === hc.actor ? "表示範囲が変わりました。" :
      root.getAttribute("aria-busy") === "true" ? "操作者が変わりました。" : "操作者が変わったため保存していません。";
    status.textContent = reason +
      "再送を止めました。画面を更新して保存結果を確かめてください。";
    root.replaceChildren(status);
    root.closest(".visit-run")?.expireVisit?.();
    return false;
  };
  root.classList.add("actor-restricted");
  root.refreshActor = root.refreshActorRead = check;
  return check;
}

// ``extras`` puts a related part into a row ({leftover: node}), outside the fields this record saves.
function visitRecordChecklist(patientId, visit, record, limits, reload, choiceData = null, extras = {}) {
  const title = "訪問記録の下書き";
  const root = el("div", null, "pharmacy-note-form record-checklist", {role: "group", "aria-label": title});
  root.dataset.autosave = "true";
  const status = el("p", "", "record-check-status hc-quiet", {role: "status", tabIndex: -1});
  // A save that did not happen must not look like the quiet line of one that did.
  const say = (text, failed = false) => {
    // The line before may have carried a button of its own.
    status.replaceChildren();
    status.textContent = text;
    status.className = "record-check-status " + (failed ? "state-note" : "hc-quiet");
  };
  say(record ? "下書き保存済み" : "");
  const count = el("span", "", "hc-quiet record-check-count");
  const fields = new Map(), choices = {}, sets = [];
  const specs = new Map(PHARMACY_RECORD_FIELDS.map(([key, label, options]) => [key, {label, options}]));
  const none = el("input", null, "", {type: "checkbox", name: "leftover_none", checked: !!record?.leftover_none});
  const ready = purpose => (visit.visit_status || visit.status) !== "cancelled" &&
    hc.meta?.ready_inferences?.includes("pharmacy." + purpose);
  const memoDraft = visitRecordDraft(visit, patientId, fields, none, limits, false, ready("visit_memo"));
  const conversationReady = ready("visit_conversation");
  const conversation = visitRecordDraft(visit, patientId, fields, none, limits, true, conversationReady, null, extras.voice);
  const visitVersion = record ? record.visit_version : visit.version;

  const rows = RECORD_CHECK_ROWS.map(([id, heading, keys]) => {
    const state = el("span", "", "chip"), brief = el("span", "", "record-check-brief");
    const set = el("fieldset", null, "record-actions record-check-fields", {"aria-label": heading});
    const row = el("details", null, "hc-details record-check",
      el("summary", null, "", state, el("span", null, "record-check-title", el("strong", heading), brief)), set);
    for (const key of keys) {
      const {label, options} = specs.get(key), required = key === "patient_specific";
      const input = options ? rxSelect(key, options, record?.[key]) :
        el("textarea", null, "", {name: key, rows: required ? 3 : 2, value: record?.[key] || "",
          maxLength: limits[key], autocomplete: "off"});
      const wrap = reviewField(required ? label + "（確定時に必須）" : label, input, options ? "" : `${limits[key]}字まで`);
      wrap.classList.add("hc-field");
      fields.set(key, input);
      // The taps come before the prose: most visits are answered by a tap, and the text adds what the tap cannot say.
      if (choiceData?.fields[key] && ["adherence", "storage", "support", "condition_change"].includes(key))
        set.append(pharmacyChoiceField(key, label, input, choiceData, choices));
      set.append(wrap);
      if (key === "leftover") set.append(el("label", null, "hc-check", none, el("span", "残薬なしを確認")));
      if (required && conversationReady) set.append(conversation.related);
    }
    sets.push(set);
    if (extras[id]) row.append(extras[id]);
    // Closing a row is the end of that question.
    row.addEventListener("toggle", () => {if (!row.open) save(true);});
    return {id, keys, row, state, brief};
  });

  const written = key => {
    const {options} = specs.get(key), value = fields.get(key).value;
    // A choice alone ("なし") does not say what it answers.
    return options ? (value ? `${specs.get(key).label}：${options[value]}` : "") : value.trim().replace(/\s+/g, " ");
  };
  function describe() {
    let filled = 0;
    for (const {id, keys, state, brief} of rows) {
      const parts = keys.map(written).filter(Boolean);
      if (id === "leftover" && none.checked) parts.unshift("残薬なし");
      // Only the confirmation needs this item; a draft without it is still saved.
      const needed = keys.includes("patient_specific") && !written("patient_specific");
      state.textContent = needed ? "確定時に必須" : parts.length ? "記入あり" : "未記入";
      state.className = "chip " + (needed ? "chip-warn" : parts.length ? "chip-done" : "chip-muted");
      brief.textContent = parts.join("　");
      if (parts.length) filled++;
    }
    count.textContent = `${filled} / ${rows.length} 項目に記入`;
  }

  // What the ledger holds: the fields, the taps and what became of the draft panels' candidates. A candidate's text
  // and the request it came from go in the same write, so text taken from a conversation is never stored unmarked.
  const decisions = () => [memoDraft.decision(), conversation.decision()].filter(Boolean);
  const transcriptRefs = () => conversation.transcriptRefs?.() || [];
  const snapshot = () => JSON.stringify([[...fields].map(([key, input]) => [key, input.value]), none.checked, pharmacyChoiceSignature(choices), decisions(), transcriptRefs()]);
  const active = visitAutosaveGuard(root, status, extras.current);
  // ``doubt`` is a write whose answer was lost and whose result the ledger has not told yet.
  let saved = snapshot(), timer = null, sending = null, stopped = false, composing = false, last = null, doubt = null;
  const unsent = () => snapshot() !== saved;
  const refusal = () => fields.get("leftover").value.trim() && none.checked ?
    "残薬を記入する場合は「残薬なしを確認」を外してください。" : "";
  // A write under way still counts: what it carries may no longer be what the screen shows.
  // So does a write whose result is not known: the ledger may hold text the screen no longer shows.
  const open = () => composing || Boolean(sending) || Boolean(doubt) || unsent();
  root.needsSave = () => !stopped && open();
  // A separate hearing write has its own receipt. Merge only onto the exact clean draft it extended.
  root.receiveHearing = (patient, source, prior, receipt, value) => {
    if (!active() || stopped || open() || patient !== patientId || source.visit_id !== visit.visit_id ||
        source.version !== visitVersion || (record?.version || 0) !== prior.target_version ||
        (record?.record_id || 0) !== prior.target_id || receipt.target_version !== prior.target_version + 1 ||
        fields.get(prior.field)?.value !== prior.value) return false;
    fields.get(prior.field).value = value;
    record = {...record, record_id: receipt.target_id, version: receipt.target_version, visit_version: visitVersion,
      visit_id: visit.visit_id, patient_id: patientId, status: "draft", [prior.field]: value};
    saved = snapshot();
    describe();
    say("聞き取りを下書きに保存しました。");
    return true;
  };
  function mark() {
    if (!active()) return;
    const dirty = open();
    trackEditor(root, dirty, title);
    if (dirty) {
      root.dataset.unsaved = "true";
      if (last) changedField.set(root, last);
    } else {
      delete root.dataset.unsaved;
      changedField.delete(root);
    }
  }
  function stop(text) {
    stopped = true;
    clearTimeout(timer);
    for (const set of sets) set.disabled = true;
    drafts.inert = true;
    say(text, true);
    status.append(el("button", "画面を更新する", "text-button", {type: "button",
      onclick: () => refreshAfterWrite(() => leaveEditors(root, reload), false)}));
    status.focus();
  }
  function refused(text) {
    say(text, true);
    status.append(el("button", "もう一度保存", "text-button", {type: "button", onclick: () => save(true)}));
  }
  // Read the writer and the draft in one snapshot. The assigned staff member need not be the one who saved it.
  async function held() {
    try {
      const {records, saved_by_actor} = await api("hc/pharmacy/visit-records",
        {patient_id: patientId, visit: visit.visit_id, verify_writer: hc.actor});
      const row = records[0];
      if (records.length > 1 || row && (row.visit_id !== visit.visit_id || row.patient_id !== patientId ||
          row.visit_version != null && row.visit_version !== visitVersion)) return undefined;
      return {row: row || null, ours: saved_by_actor === true};
    } catch (error) {active(error); return undefined;}
  }
  // A lost answer is common on a weak signal. Never send again blind: read what the ledger holds first. Answers true
  // when it holds the write, null when the write never arrived, false when that is unknown or it holds something else.
  async function resolveDoubt() {
    const {values, before, matches, kept, sentChoices, sentInference} = doubt;
    const snapshot = await held();
    let found = snapshot?.row;
    if (!active()) return false;
    // A record read never includes the audit of candidate decisions. Identical text and choices on the next
    // version may belong to another tablet. Keep the unresolved write marked even if the input was reverted.
    if (sentInference && matches(found)) {
      stop("候補の出典と採否を保存できたか確認できません。入力は残しています。再送せず、画面を更新してください。");
      return false;
    }
    if (matches(found) && !snapshot.ours) {
      stop("この下書きを今回の操作者が保存したか確認できないため、再送を止めました。入力は残しています。画面を更新して確かめてください。");
      return false;
    }
    // Another tablet may have saved identical prose without selecting the same answers.
    let sameChoices = true;
    if (sentChoices && found && matches(found)) {
      try {
        const result = await api("hc/pharmacy/visit-choices", {patient: patientId, visit: visit.visit_id});
        const target = {patient: patientId, visit: visit.visit_id, created: visit.created_at};
        sameChoices = pharmacyMatchesVisit(target, result) && result.visit_version === visitVersion &&
          result.record_version === found.version && pharmacyChoiceSignature(result.choices) === pharmacyChoiceSignature(sentChoices);
      } catch (error) {active(error); found = undefined;}
      if (!active()) return false;
    }
    if (found === undefined) {
      // Out of reach, the fields stay open. Nothing more is sent until the ledger has been read.
      say("保存できたか確認できていません。入力は残しています。通信が戻ったら確かめてください。", true);
      status.append(el("button", "保存できたか確かめる", "text-button", {type: "button", onclick: () => save(true)}));
      return false;
    }
    doubt = null;
    if (found && sameChoices && matches(found) && Number(Boolean(found.leftover_none)) === values.leftover_none &&
        [...fields.keys()].every(key => String(found[key] ?? "").trim() === values[key].trim())) return kept(found);
    // The version did not move, so the write never arrived; the ledger's version check guards the next attempt.
    if (before ? found?.record_id === before.record_id && found.version === before.version : found === null) return null;
    stop("保存した内容が台帳の記録と一致しません。入力は残しています。画面を更新して確かめてください。");
    return false;
  }
  // Answers whether the ledger now holds what the screen showed when the write began.
  async function write() {
    if (!active()) return false;
    const sent = snapshot(), chosen = decisions(), refs = transcriptRefs(), before = record;
    const values = {leftover_none: Number(none.checked)};
    for (const [key, input] of fields) values[key] = input.value;
    const body = {values, expected_visit_version: visitVersion};
    if (choiceData) body.choices = JSON.parse(JSON.stringify(choices));
    if (chosen.length) body.inference_request = chosen;
    if (refs.length) body.transcript_refs = refs;
    if (before) {body.id = before.record_id; body.expected_version = before.version;}
    else {values.visit_id = visit.visit_id; values.patient_id = patientId;}
    const expected = before ? before.version + 1 : 1;
    const matches = row => row?.record_id > 0 && row.visit_id === visit.visit_id && row.patient_id === patientId &&
      row.status === "draft" && row.version === expected && (!before || row.record_id === before.record_id);
    const kept = row => {
      // The mark for no leftovers decides the result shown beside the counts.
      if (Boolean(row.leftover_none) !== Boolean(before?.leftover_none)) extras.leftover?.refreshCheck?.();
      record = {...row, visit_version: visitVersion};
      saved = sent;
      if (root.isConnected) say(composing || unsent() ? "追加入力は未保存です。" :
        "下書き保存済み " + fmt(Date.now() / 1000, {hour: "2-digit", minute: "2-digit"}));
      return true;
    };
    say("保存しています…");
    try {
      const data = await hcPost(`pharmacy/visit-record.${before ? "update" : "create"}`, body,
        {quiet: true, verify: ({record: row}) => matches(row)});
      return active() && kept(data.record);
    } catch (error) {
      if (!active(error)) return false;
      if (error.code === "outcome_unknown") {
        // A record read does not show the marks of quoted statements either.
        doubt = {values, before, matches, kept, sentChoices: body.choices,
          sentInference: chosen.length > 0 || refs.length > 0};
        const told = await resolveDoubt();
        if (told === null && active()) refused("保存できていません（応答がありませんでした）。入力は残しています。");
        return told === true;
      } else if (RECORD_WRITE_STALE.includes(error.code)) {
        stop("記録がほかで変わったため保存していません。入力は残しています。画面を更新してください。");
      } else refused(`保存できていません（${error.message || "理由不明"}）。入力は残しています。`);
      return false;
    }
  }
  // One write at a time. A change made while one is under way, even back to what was held before, is sent by the next.
  // Leaving flushes completed input only. Keep the editor marked until the IME commits or cancels the conversion.
  async function save(now = false) {
    clearTimeout(timer);
    timer = null;
    while (sending) await sending;
    // A timer can have started before composition and then waited for an older write.
    if (!active() || composing) return;
    if (stopped || !doubt && !unsent()) {mark(); return;}
    const problem = refusal();
    if (problem) {say("保存できていません。" + problem, true); return;}
    if (!hc.actor) {say(HC_ERRORS.actor_required, true); return;}
    // A write that never arrived, with the screen back at what the ledger holds, leaves nothing to send.
    const resume = told => {
      if (told !== null) return told === true;
      if (!active()) return false;
      // Conversion or an inconsistent edit can start while the ledger is being read.
      if (composing) {say("追加入力は未保存です。"); return false;}
      if (!unsent()) {say(record ? "下書き保存済み" : ""); return true;}
      const problem = refusal();
      if (problem) {say("保存できていません。" + problem, true); return false;}
      return write();
    };
    sending = doubt ? resolveDoubt().then(resume) : write();
    // The screen's own question about leaving already knows a write under way by this mark.
    root.setAttribute("aria-busy", "true");
    let stored = false;
    try {stored = await sending;} finally {
      sending = null;
      root.removeAttribute("aria-busy");
      mark();
    }
    if (!stored || stopped || !unsent() || composing) return;
    if (now) return save(true);
    timer = setTimeout(save, own(document.activeElement) ? RECORD_SAVE_DELAY : 0);
  }
  root.saveNow = () => save(true);

  const own = target => target === none || [...fields.values()].includes(target);
  function changed(event) {
    if (!own(event.target) || !active()) return;
    last = event.target;
    // A tap, a candidate and a ticked change of the prescription fill a field from outside it: show where it went.
    const typed = document.activeElement === event.target;
    const row = rows.find(item => item.keys.some(key => fields.get(key) === event.target));
    if (!typed && row) row.row.open = true;
    describe();
    mark();
    if (stopped) return;
    if (composing) {
      if (!doubt) say("変換中の入力は未保存です。");
      return;
    }
    // With a result still unknown, going back to the old text is not saved yet: the usual save asks the ledger.
    if (!unsent() && !doubt) {
      clearTimeout(timer);
      if (!sending) say(record ? "下書き保存済み" : "");
      return;
    }
    const problem = refusal();
    say(problem ? "保存できていません。" + problem : "入力を自動で保存します…", Boolean(problem));
    clearTimeout(timer);
    // Leaving a field, a tap and a tick are finished answers; typing waits for a pause.
    timer = setTimeout(save, typed && event.type !== "change" ? RECORD_SAVE_DELAY : 0);
  }
  // Embedded forms such as the residual counter save independently of the visit draft.
  root.addEventListener("compositionstart", event => {
    if (!own(event.target)) return;
    composing = true;
    clearTimeout(timer);
    changed(event);
  });
  root.addEventListener("compositionend", event => {
    if (!own(event.target)) return;
    composing = false;
    changed(event);
  });
  root.addEventListener("input", changed);
  root.addEventListener("change", changed);

  const drafts = el("details", null, "hc-details record-check-drafts", el("summary", "メモ・会話から下書きを作る"),
    memoDraft.box, conversation.box);
  root.append(
    // The patient and the visit are named by the head of the visit, which stays in sight above this list.
    el("div", null, "record-check-head", el("h4", title), count), status,
    el("p", "下書きを自動で保存します。記入数は下書きの目安です。薬歴の確定には患者個別の確認結果が必要です。", "hc-quiet"),
    drafts, el("div", null, "record-check-rows", rows.map(item => item.row)));
  describe();
  return root;
}
