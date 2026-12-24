"use strict";
// The shared document editor: one ledger document drawn only from its own answer (form, values, evidence, missing).
// Every kind uses it; a profession adds only what its records mean (documentKinds). Patient text stays textContent
// and is never kept in browser storage.

// A profession names the records a kind cites: documentKinds[kind] = {evidence: {code: {label}}}.
const documentKinds = {};
// Refusals the editor explains itself. A stale state (version, not editable, not correcting) reads again instead.
const DOCUMENT_PROBLEMS = {
  document_incomplete: "未記入の必須項目があります。印の付いた欄に入力してから確定してください。",
  evidence_corrected: "元の記録が変わりました。「下書きを作り直す」で今の記録から作り直してください。",
  evidence_missing: "元の記録が見つかりません。「下書きを作り直す」で今の記録から作り直してください。",
  invalid_binding: "下書きの元の記録を確かめられません。「下書きを作り直す」を押してください。",
  drafter_unavailable: "この文書の種類は今は作り直せません。管理者に確認してください。",
  generation_running: "下書きを作成中です。しばらくしてから読み直してください。",
  locked_item: "記録から作る欄は直接変えられません。元の記録を直してから下書きを作り直してください。",
  item_not_allowed: "この宛先に出せない欄が含まれています。画面を読み直してください。",
  invalid_instance: "入力の形が合わない欄があります。画面を読み直して入力を確かめてください。",
  document_too_large: "文書全体が長すぎます。長い欄を短くしてください。",
  not_qualified: "この文書を確定できるのは、必要な資格と担当を持つ職員だけです。",
};
const documentProblem = error => DOCUMENT_PROBLEMS[error?.code] || error?.message || "保存できませんでした。";
const EDITABLE_DOCUMENT = ["draft", "correcting"];

// ---------- One control per item type. Its value is always a string, so the shared draft guard compares it. ----------
function documentControlText(entry, value) {
  if (documentBlank(value)) return "";
  if (entry.type === "boolean") return value ? "true" : "false";
  if (entry.type === "choice") {
    const index = entry.choices.findIndex(choice => choice === value);
    return index < 0 ? "" : String(index);
  }
  if (entry.type === "lines") return value.join("\n");
  return String(value);
}
function documentControl(entry, value, id) {
  let input;
  if (entry.type === "boolean" || entry.type === "choice") {
    input = el("select");
    const choices = entry.type === "boolean" ? [["true", "はい"], ["false", "いいえ"]] :
      entry.choices.map((choice, index) => [String(index), String(choice)]);
    // A check box cannot tell 「いいえ」 from an item nobody answered.
    for (const [code, text] of [["", "未記入"], ...choices]) input.append(el("option", text, "", {value: code}));
  } else if (entry.type === "multiline" || entry.type === "lines") {
    input = el("textarea");
    input.rows = entry.type === "lines" ? 4 : 5;
    if (entry.type === "multiline") input.maxLength = entry.max_length;
  } else {
    input = el("input");
    input.type = entry.type === "date" ? "date" : entry.type === "text" ? "text" : "number";
    if (entry.type === "text") input.maxLength = entry.max_length;
    if (entry.type === "integer") {input.step = "1"; input.inputMode = "numeric";}
    if (entry.type === "number") {input.step = "any"; input.inputMode = "decimal";}
    input.autocomplete = "off";
  }
  input.id = id; input.name = entry.item;
  input.value = documentControlText(entry, value);
  if (entry.required) input.setAttribute("aria-required", "true");
  return input;
}
// The value the server stores for a control's text; null clears the item.
function documentInputValue(entry, text) {
  if (!text.trim()) return null;
  if (entry.type === "boolean") return text === "true";
  if (entry.type === "choice") return entry.choices[Number(text)] ?? null;
  if (entry.type === "integer" || entry.type === "number") return Number(text);
  if (entry.type === "lines") return text.split("\n").map(line => line.trim()).filter(Boolean);
  return text;
}
// What the browser can tell before sending. The server checks again against the schema version.
function documentInputIssue(entry, input) {
  const text = input.value;
  if (input.validity?.badInput) return "数値か日付として読めません。";
  if (!text.trim()) return "";
  if (entry.type === "integer" && !/^[-+]?\d+$/.test(text.trim())) return "整数で入力してください。";
  if (entry.type === "number" && !Number.isFinite(Number(text))) return "数値で入力してください。";
  if (entry.type === "date" && !/^\d{4}-\d{2}-\d{2}$/.test(text)) return "日付を選んでください。";
  if (entry.type === "lines" && text.split("\n").some(line => line.trim().length > entry.max_length)) {
    return `1行${entry.max_length}文字までにしてください。`;
  }
  if (["text", "multiline"].includes(entry.type) && text.length > entry.max_length) return `${entry.max_length}文字までにしてください。`;
  return "";
}

// ---------- The editor ----------
// Opens document `documentId` of the patient shown now. Answers that arrive after the patient, the operator or the
// editor itself changed are dropped. Returns the editor's node; it reads by itself.
function documentEditor(documentId, {patientId, read = params => api("hc/document", params)} = {}) {
  const box = el("section", null, "document-editor actor-restricted", {"aria-label": "文書"});
  const owner = {generation: 0}, reads = sectionRuntime(owner, "generation");
  let actor = hc.actor;
  const belongs = record => record?.document_id === documentId && record.patient_id === patientId &&
    Array.isArray(record.form) && record.values && typeof record.values === "object";
  async function load({focus = null} = {}) {
    actor = hc.actor;
    const current = reads.begin(() => box.isConnected && hc.actor === actor && hc.patient === patientId).current;
    box.replaceChildren(el("p", "文書を読み込んでいます…", "hc-quiet", {role: "status"}));
    let record;
    try {
      ({record} = await read({id: documentId}));
      if (!current()) return;
      if (!belongs(record)) throw new Error("表示を始めた後に文書の対象が変わりました。");
    } catch (error) {
      if (current()) box.replaceChildren(readProblem("文書を読み込めませんでした。", error, () => load()));
      return;
    }
    draw(record, focus);
  }
  function draw(record, focus) {
    const parts = documentEditorParts(record, {load, readFresh: () => read({id: documentId}), belongs});
    box.replaceChildren(...parts.nodes);
    if (focus === "heading") parts.heading.focus();
    else if (focus === "save") parts.save?.focus();
  }
  // Another operator: keep unsaved input behind the shared notice, otherwise read again for the new operator.
  box.refreshActor = () => {
    if (actor === hc.actor) return;
    if (!preserveEditors(box, () => load(), "文書")) load();
  };
  load();
  return box;
}

function documentEditorParts(record, {load, readFresh, belongs}) {
  const editable = EDITABLE_DOCUMENT.includes(record.status);
  const heading = el("h3", documentTitle(record), "", {tabIndex: -1});
  const patient = record.header?.patient?.name || "";
  const facts = [[`患者`, `${patient}（ID ${record.patient_id}）`]];
  const recipient = record.header?.recipient;
  if (recipient) facts.push(["宛先", [recipient.organization, recipient.contact].filter(Boolean).join("　")]);
  if (record.visit_id) facts.push(["訪問", `訪問記録 ${record.visit_id}`]);
  if (record.period) facts.push(["期間", `${record.period[0]} 〜 ${record.period[1]}`]);
  const stage = el("strong", documentStage(record), editable || record.status === "discarded" ? "hc-caution" : "hc-quiet");
  const head = el("header", null, "document-head", heading, stage, kv(facts));
  const notice = el("div", null, "document-notice", {role: "status"});
  const nodes = [head, notice];
  if (record.status === "correcting" && record.correction_reason) {
    head.append(el("p", `訂正の理由　${record.correction_reason}`, "hc-quiet"));
  }
  const problemText = documentNotices(record);
  if (problemText) notice.append(el("p", problemText, "hc-caution"));

  const form = el("form", null, "hc-form hc-form-grouped document-form", {noValidate: true});
  const jump = el("button", null, "text-button form-problem-jump", {type: "button", hidden: true});
  const problems = formProblems(form, jump);
  form.append(problems.summary);
  const editors = new Map(), sources = new Map(), outputs = new Map();
  const materials = documentMaterials(record, sources);
  let group = null, grid = null;
  for (const entry of record.form) {
    if (!grid || entry.group !== group) {
      group = entry.group;
      const set = el("fieldset", null, "hc-group");
      grid = el("div", null, "hc-group-fields");
      set.append(el("legend", group || "項目"), grid);
      form.append(set);
    }
    const value = record.values[entry.item];
    const id = `document-${record.document_id}-${entry.item}-${++recordControlId}`;
    const label = documentLabel(entry) + (entry.required && editable ? "（必須）" : "");
    const wrap = el("div", null, "hc-field document-field");
    if (editable && entry.method !== "rule") {
      const input = documentControl(entry, value, id);
      input.setAttribute("aria-labelledby", `${id}-label`);
      wrap.append(el("label", label, "", {id: `${id}-label`, htmlFor: id}), input);
      editors.set(entry.item, {entry, input});
    } else {
      // A rule item is read, never typed: it changes when its record changes and the draft is made again.
      const output = el("p", documentValueText(entry, value), "document-value", {id});
      wrap.append(el("span", label, "", {id: `${id}-label`}), output);
      output.setAttribute("aria-labelledby", `${id}-label`);
      outputs.set(entry.item, output);
    }
    const source = sources.get(entry.item);
    if (source) wrap.append(documentSourceLink(source, wrap));
    grid.append(wrap);
  }
  const layout = el("div", null, "document-layout", materials, form);
  const missing = record.missing || [];
  const missingJump = el("button", `未記入の必須項目 ${missing.length}か所`, "text-button", {type: "button"});
  const markMissing = (items = missing) => problems.show(items.map(item => editors.get(item)).filter(Boolean)
    .map(({input}) => ({input, text: "確定する前に入力してください。"})));
  missingJump.onclick = () => markMissing();
  if (editable && missing.length) nodes.push(missingJump);
  nodes.push(jump, layout);

  const action = recordActions("文書の操作", () => load());
  const onDirty = documentOperations(record, {action, readFresh, belongs, load, markMissing});
  let save = null;
  if (editable && editors.size) {
    save = el("button", "変更を保存", "button button-primary", {type: "button"});
    form.append(save);
    documentSaving({record, form, editors, save, problems, outputs, load, onDirty, readFresh});
  }
  nodes.push(action.box);
  return {nodes, heading, save};
}

// What the answer says about the document as a whole. These codes name no field, so no field is marked.
function documentNotices(record) {
  const codes = record.problems || [];
  if (codes.includes("evidence_corrected") || codes.includes("evidence_missing")) {
    return record.status === "confirmed" ? "確定の後に元の記録が変わりました。必要なら「訂正する」で直してください。" :
      "元の記録が変わりました。「下書きを作り直す」で今の記録から作り直せます。人が書いた欄はそのまま残ります。";
  }
  if (codes.includes("drafter_unavailable")) return "この文書の種類は今は作り直せません。読むことはできます。";
  if (codes.length) return "元の記録を確かめられません。「下書きを作り直す」を押すか、画面を読み直してください。";
  return "";
}

// Materials: the records each item came from, as the answer's evidence lists them.
function documentMaterials(record, sources) {
  const details = el("details", null, "document-materials", el("summary", "元の記録"));
  // Beside the form on a wide screen; folded ahead of it on a phone, where it would push the form down.
  details.open = Boolean(globalThis.matchMedia?.("(min-width: 900px)")?.matches);
  const list = el("ul");
  const kind = documentKinds[record.kind]?.evidence || {};
  for (const entry of record.form) {
    const refs = record.evidence?.[entry.item];
    if (!Array.isArray(refs) || !refs.length) continue;
    const item = el("li", null, "", {tabIndex: -1}, el("b", documentLabel(entry)),
      ...refs.map(([code, row]) => el("span", `${kind[code]?.label || "元の記録"}（記録 ${row}）`, "hc-quiet")));
    list.append(item);
    sources.set(entry.item, {item, details});
  }
  if (!list.children.length) details.append(el("p", "この文書には、記録から作った欄はありません。", "hc-quiet"));
  else details.append(list);
  return details;
}
// 「元の記録」 opens the material row; 「欄へ戻る」 returns to the mark. Neither reaches paper, which is built apart.
function documentSourceLink({item, details}, wrap) {
  const open = el("button", "元の記録", "text-button", {type: "button"});
  open.onclick = () => {
    details.open = true;
    item.querySelector(".document-back")?.remove();
    const back = el("button", "欄へ戻る", "text-button document-back", {type: "button"});
    back.onclick = () => {back.remove(); open.focus();};
    item.append(back);
    item.focus();
    item.scrollIntoView?.({block: "nearest"});
  };
  return open;
}

// Saving sends only the items that changed. A newer version keeps the input; 「最新の記録と比べる」 brings the latest
// values under it, so only this operator's own changes stay unsaved.
function documentSaving({record, form, editors, save, problems, outputs, load, onDirty, readFresh}) {
  const spec = [...editors.keys()].map(item => [item, documentLabel(editors.get(item).entry), "text"]);
  let current = record;
  const message = el("p", null, "state-note", {role: "status", tabIndex: -1});
  const reset = guardForm(form, "文書", dirty => {
    if (message.textContent && !["done", "draft"].includes(message.dataset.tone)) return;
    message.dataset.tone = "draft";
    message.textContent = dirty ? "未保存の入力があります。確定や作り直しの前に保存してください。" : "";
  });
  form.addEventListener("input", () => onDirty(form.dataset.unsaved === "true"));
  form.addEventListener("change", () => onDirty(form.dataset.unsaved === "true"));
  form.append(message);
  const texts = values => Object.fromEntries([...editors].map(([item, {entry}]) => [item, documentControlText(entry, values[item])]));
  let original = texts(current.values);
  const lock = busy => {for (const {input} of editors.values()) input.inert = busy;};
  save.onclick = async () => {
    if (save.disabled) return;
    const issues = [...editors.values()].map(({entry, input}) => ({input, text: documentInputIssue(entry, input)})).filter(issue => issue.text);
    if (problems.show(issues)) return;
    const changed = {};
    // Compare stored values, not text: a trailing empty line or spaces around a list item change nothing.
    for (const [item, {entry, input}] of editors) {
      const value = documentInputValue(entry, input.value);
      if (JSON.stringify(value) !== JSON.stringify(documentInputValue(entry, original[item]))) changed[item] = value;
    }
    if (!Object.keys(changed).length) {message.textContent = "変更はありません。"; return;}
    const actor = hc.actor;
    if (!actor) {message.textContent = HC_ERRORS.actor_required; focusOperator(); return;}
    save.disabled = true; lock(true);
    message.textContent = "保存しています…";
    let data;
    try {
      data = await hcPost("document.save", {id: current.document_id, expected_version: current.version, values: changed},
        {quiet: true, verify: ({record: saved}) => saved?.document_id === current.document_id && saved.version > current.version});
    } catch (error) {
      lock(false); save.disabled = false;
      if (!form.isConnected) return;
      message.dataset.tone = "warn";
      if (error.code === "version_conflict" || error.code === "outcome_unknown") {
        compareBeforeSaving({form, spec, record: current, save, message, lock, resetDraft: reset,
          uncertain: error.code === "outcome_unknown",
          compare: (held, draft) => documentCompare(held, draft, original, texts, readFresh),
          apply: latest => {
            current = latest; original = texts(latest.values);
            for (const [item, output] of outputs) output.textContent = documentValueText(
              latest.form.find(entry => entry.item === item) || {}, latest.values[item]);
          },
          onSaved: () => {}});
      } else message.textContent = documentProblem(error);
      return;
    }
    if (!form.isConnected || actor !== hc.actor) return;
    reset();
    showNotice("文書を保存しました。", "done");
    await load({focus: "save"});
  };
}
// The latest values, with this operator's own edits kept on top. Nothing is sent until 「変更を保存」.
async function documentCompare(held, draft, original, texts, readFresh) {
  const {record: latest} = await readFresh();
  if (latest?.document_id !== held.document_id || latest.patient_id !== held.patient_id) return null;
  if (!EDITABLE_DOCUMENT.includes(latest.status)) return {notice: "この文書は確定か取り下げになりました。画面を読み直してください。"};
  const saved = texts(latest.values);
  const values = Object.fromEntries(Object.keys(saved).map(item => [item, draft[item] !== original[item] ? draft[item] : saved[item]]));
  return {saved, values, record: latest};
}

// Confirm, correct, stop correcting, withdraw and make the draft again. One main button per state.
// Returns what the form calls when its unsaved state changes.
function documentOperations(record, {action, readFresh, belongs, load, markMissing}) {
  const button = (text, primary = false) => el("button", text, primary ? "button button-primary" : "button", {type: "button"});
  const id = record.document_id;
  const patient = record.header?.patient?.name || `患者 ${record.patient_id}`;
  const failure = error => documentProblem(error);
  const waitForSave = el("p", "", "hc-quiet");
  const controls = [];
  const generate = button(record.generated ? "下書きを作り直す" : "記録から下書きを作る", !record.generated);
  generate.onclick = () => action.submit({op: "document.generate", body: {id},
    review: {title: generate.textContent, fields: [["患者", patient]],
      description: "記録から作る欄を、今の記録から作り直します。人が書いた欄はそのまま残ります。", accept: generate.textContent},
    progress: "下書きを作っています…", failure,
    onResult: async data => {
      if (!belongs(data?.document)) {action.message.textContent = "作成の結果を確かめられません。画面を読み直してください。"; return;}
      await load({focus: "heading"});
    }});
  const confirm = button("確定する", record.generated);
  // Each 確定 reads the document again and shows all of it: the review is for this version and digest only.
  confirm.onclick = () => action.submit(async () => {
    const {record: fresh} = await readFresh();
    if (!belongs(fresh) || fresh.version !== record.version || fresh.digest !== record.digest) {
      return {notice: "表示の後に文書が変わりました。読み直してから確定してください。", stale: true};
    }
    if (fresh.missing?.length) {markMissing(fresh.missing); return {notice: DOCUMENT_PROBLEMS.document_incomplete};}
    return {op: "document.confirm", body: {id, expected_version: fresh.version, expected_digest: fresh.digest},
      review: {title: "この内容で確定しますか", fields: [["患者", patient],
        ...documentRows(fresh).filter(Array.isArray)],
      description: "確定した版は変えられません。直すときは「訂正する」で次の版を作ります。", accept: "確定する"},
      progress: "確定しています…", failure,
      onResult: async data => {
        if (!belongs(data?.record) || data.record.status !== "confirmed") {
          action.message.textContent = "確定の結果を確かめられません。確定し直さず、画面を読み直してください。";
          action.controls.disabled = true;
          return;
        }
        showNotice("文書を確定しました。", "done");
        await load({focus: "heading"});
      }};
  });
  const correct = button("訂正する");
  correct.onclick = () => action.submit({op: "document.correct", body: reason => ({id, expected_version: record.version, reason}),
    review: {title: "訂正を始めますか", fields: [["患者", patient], ["文書", documentStage(record)]],
      description: "確定した版は残り、訂正の内容は次の版として確定します。", accept: "訂正を始める",
      reason: {label: "訂正の理由", limit: 200}},
    failure, onResult: () => load({focus: "heading"})});
  const cancel = button("訂正をやめる");
  cancel.onclick = () => action.submit({op: "document.correct-cancel", body: {id, expected_version: record.version},
    review: {title: "訂正をやめますか", fields: [["患者", patient]],
      description: "訂正の入力を捨てて、確定した版に戻します。", accept: "訂正をやめる"},
    failure, onResult: () => load({focus: "heading"})});
  const discard = button("取り下げる");
  discard.onclick = () => action.submit({op: "document.discard", body: {id, expected_version: record.version},
    review: {title: "この下書きを取り下げますか", fields: [["患者", patient]],
      description: "取り下げた下書きは元に戻せません。内容は記録に残ります。", accept: "取り下げる"},
    failure, onResult: () => load({focus: "heading"})});

  if (record.status === "draft") controls.push(...(record.generated ? [confirm, generate] : [generate, confirm]), discard);
  else if (record.status === "correcting") controls.push(confirm, generate, cancel);
  else if (record.status === "confirmed") controls.push(correct);
  // Confirming and making the draft again read the stored draft. Unsaved input must be saved first.
  const sync = blocked => {
    for (const control of [confirm, generate]) control.disabled = blocked;
    waitForSave.textContent = blocked ? "先に「変更を保存」を押してください。確定と作り直しは保存した内容で行います。" : "";
  };
  action.controls.append(...controls, waitForSave);
  return sync;
}
