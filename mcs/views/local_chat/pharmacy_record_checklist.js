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
// Long enough to leave a sentence alone while it is typed; leaving a field saves at once.
const RECORD_SAVE_DELAY = 1500;

// ``extras`` puts a related part into a row ({leftover: node}), outside the fields this record saves.
function visitRecordChecklist(patientId, visit, record, limits, reload, choiceData = null, extras = {}) {
  const title = "訪問記録の下書き";
  const root = el("div", null, "pharmacy-note-form record-checklist", {role: "group", "aria-label": title});
  root.dataset.autosave = "true";
  const status = el("p", "", "record-check-status hc-quiet", {role: "status", tabIndex: -1});
  // A save that did not happen must not look like the quiet line of one that did.
  const say = (text, failed = false) => {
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
  const conversation = visitRecordDraft(visit, patientId, fields, none, limits, true, conversationReady);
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
    row.addEventListener("toggle", () => {if (!row.open) save();});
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

  // What the ledger holds, and what the two draft panels have decided so far. The decisions are sent only when the
  // writer leaves, so a candidate that is still being read is not counted as accepted.
  const snapshot = () => JSON.stringify([[...fields].map(([key, input]) => [key, input.value]), none.checked, choices]);
  const decisions = () => [memoDraft.decision(), conversation.decision()].filter(Boolean);
  let saved = snapshot(), decided = "[]", timer = null, sending = null, stopped = false, composing = false, last = null;
  const unsent = () => snapshot() !== saved;
  const undecided = () => JSON.stringify(decisions()) !== decided;
  const refusal = () => fields.get("leftover").value.trim() && none.checked ?
    "残薬を記入する場合は「残薬なしを確認」を外してください。" : "";
  function mark() {
    const dirty = unsent() || undecided();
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
    say(text, true);
    status.append(el("button", "画面を読み直す", "text-button", {type: "button",
      onclick: () => refreshAfterWrite(() => leaveEditors(root, reload), false)}));
    status.focus();
  }
  // ``leaving`` also sends the decisions on the draft panels' candidates.
  async function write(leaving) {
    const sent = snapshot(), chosen = leaving ? decisions() : [];
    const values = {leftover_none: Number(none.checked)};
    for (const [key, input] of fields) values[key] = input.value;
    const body = {values, expected_visit_version: visitVersion};
    if (choiceData) body.choices = JSON.parse(JSON.stringify(choices));
    if (chosen.length) body.inference_request = chosen;
    if (record) {body.id = record.record_id; body.expected_version = record.version;}
    else {values.visit_id = visit.visit_id; values.patient_id = patientId;}
    const expected = record ? record.version + 1 : 1;
    say("保存しています…");
    try {
      const data = await hcPost(`pharmacy/visit-record.${record ? "update" : "create"}`, body, {quiet: true,
        verify: ({record: row}) => row?.record_id > 0 && row.visit_id === visit.visit_id && row.patient_id === patientId &&
          row.status === "draft" && row.version === expected && (!record || row.record_id === record.record_id)});
      record = {...data.record, visit_version: visitVersion};
      saved = sent;
      if (leaving) decided = JSON.stringify(chosen);
      if (root.isConnected) say("下書き保存済み " + fmt(Date.now() / 1000, {hour: "2-digit", minute: "2-digit"}));
    } catch (error) {
      if (!root.isConnected) return;
      // A record that may be stored, or that changed meanwhile, is never sent again from here: only read back.
      if (error.code === "outcome_unknown") stop("保存できたか確認できません。入力は残しています。画面を読み直して確かめてください。");
      else if (RECORD_WRITE_STALE.includes(error.code)) stop("記録がほかで変わったため保存していません。入力は残しています。画面を読み直してください。");
      else {
        say(`保存できていません（${error.message || "理由不明"}）。入力は残しています。`, true);
        status.append(el("button", "もう一度保存", "text-button", {type: "button", onclick: () => save()}));
      }
    }
  }
  // One write at a time. A change made while one is under way is sent by the next.
  async function save(leaving = false) {
    clearTimeout(timer);
    timer = null;
    while (sending) await sending;
    if (stopped || !root.isConnected || !(unsent() || leaving && undecided())) return;
    const problem = refusal();
    if (problem) {say("保存できていません。" + problem, true); return;}
    if (!hc.actor) {say(HC_ERRORS.actor_required, true); return;}
    sending = write(leaving);
    try {await sending;} finally {
      sending = null;
      mark();
    }
  }
  root.saveNow = () => save(true);

  const own = target => target === none || [...fields.values()].includes(target);
  function changed(event) {
    if (!own(event.target)) return;
    last = event.target;
    describe();
    mark();
    if (stopped) return;
    if (!unsent()) {
      clearTimeout(timer);
      if (!sending) say(record ? "下書き保存済み" : "");
      return;
    }
    const problem = refusal();
    say(problem ? "保存できていません。" + problem : "入力を自動で保存します…", Boolean(problem));
    // A sentence being converted is not text yet.
    if (composing) return;
    clearTimeout(timer);
    // Leaving a field, a choice and a tick are finished answers; typing waits for a pause.
    timer = setTimeout(save, event.type === "change" ? 0 : RECORD_SAVE_DELAY);
  }
  root.addEventListener("compositionstart", () => {composing = true; clearTimeout(timer);});
  root.addEventListener("compositionend", event => {composing = false; changed(event);});
  root.addEventListener("input", changed);
  root.addEventListener("change", changed);

  const drafts = el("details", null, "hc-details record-check-drafts", el("summary", "メモ・会話から下書きを作る"),
    memoDraft.box, conversation.box);
  root.append(
    // The patient and the visit are named by the head of the visit, which stays in sight above this list.
    el("div", null, "record-check-head", el("h4", title), count), status,
    el("p", "入力は下書きとして自動で保存します。確定するには患者個別の確認結果が必要です。", "hc-quiet"),
    drafts, el("div", null, "record-check-rows", rows.map(item => item.row)));
  describe();
  return root;
}
