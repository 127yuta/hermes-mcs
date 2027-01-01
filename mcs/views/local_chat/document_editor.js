"use strict";
// The shared document editor: one ledger document drawn only from its own answer (form, values, evidence, missing).
// Every kind uses it; a profession adds only what its records mean (documentKinds). Patient text stays textContent
// and is never kept in browser storage.

// A profession names the records a kind cites (evidence: {code: {label}}) and the lines its own heading adds to the
// paper (paper: {date, lines, empty}, document_paper.js). A missingRule may point back to one cited record.
// A kind can require a qualification specifically to confirm. Starting or cancelling a correction only needs sign-in.
// suggestion = {purpose, qualification, label, clear, waiting, choose}: who may ask for candidates, and the words
// for them where they differ from DOCUMENT_SUGGESTION.
// inputs[item](entry, value, id, record, onReadError) may draw a control: it returns {node, input, sync}, where input
// holds the item's text exactly as the shared control would (documentControlText), node is what is shown, and
// sync() redraws node after the editor wrote input.value.
// documentKinds, DOCUMENT_PROBLEMS and documentProblem live in document_paper.js.
const EDITABLE_DOCUMENT = ["draft", "correcting"];
// An item that declares a qualification is written only by staff who hold it. While the staff list is not read the
// item stays open and the save answers instead.
function documentMayWrite(entry) {
  if (!entry.qualification) return true;
  const staff = hc.staff.find(row => row.staff_id === hc.actor);
  return !staff || !!staff.qualifications?.includes(entry.qualification);
}

const DOCUMENT_SUGGESTION = {label: "候補", clear: "保存した文を消す", waiting: "記録から候補を作っています…",
  choose: "使う候補を欄ごとに選んでください。"};
// Why a candidate waits for a person to compare it with the source (docs/specs/homecare-document-checks.md).
const DOCUMENT_HELD_REASONS = {
  medication_omitted: "薬の名前や用量に関する文が原文と異なります。",
  ambiguous_source: "元の記録の2か所以上に同じ文があります。",
  partial_sentence: "文の一部だけか、すぐ後ろに注記があります。",
  unmarked_line: "見出しか、途中で切れた文が近くにあります。",
  label_before: "同じ行の手前に見出しがあります。",
  digits_differ: "数字の書き方が元の記録と違います。",
  context_changed: "手前の文で、だれの話か・いつの話かが変わります。",
  sentences_joined: "元の記録の別々の文をつないでいます。",
  source_too_large: "文が長いため、元の記録と照合していません。",
  unsupported_value: "この形の候補は照合できません。",
};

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
// A control's text as a person reads it, for the comparison of saved and typed values.
function documentChoiceText(entry, text) {
  if (entry.type === "boolean") return {true: "はい", false: "いいえ"}[text] || text;
  if (entry.type === "choice") return String(entry.choices[Number(text)] ?? text);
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
// The patient list and the results of creating a set can show the same document at once.
const documentEditors = id => [...document.body.querySelectorAll(`[data-editing-document="${id}"]`)]
  .map(holder => holder.querySelector(".document-editor")).filter(Boolean);
const documentHasEdits = id => documentEditors(id).some(editor =>
  hasEditors(editor.querySelector(".document-form")) || hasEditors(editor.querySelector(".record-operations")));
// The sender can close and reopen while a receipt is outstanding. Only the numbers, never the papers,
// remain reserved until this decision ends. A batch owns the papers still waiting for their turn too.
const confirmingDocuments = new Set();
function holdDocumentConfirmations(records) {
  const ids = records.map(record => record.document_id);
  for (const id of ids) confirmingDocuments.add(id);
  return () => {for (const id of ids) confirmingDocuments.delete(id);};
}
// Only the controls shown in this review can request confirmation of an extra notice.
// reviewAction checks each required box before it lets either the editor or a set send the body.
function documentConfirmation(record) {
  const notice = record.header?.drafter?.confirmation_notice;
  const control = notice && documentKinds[record.kind]?.confirmation?.notice?.(record, notice);
  const body = {id: record.document_id, expected_version: record.version, expected_digest: record.digest};
  if (control) body.expected_notice = record.digest;
  return {body, controls: [...(control ? [control] : []), documentPaper(record, {stage: "確定する内容"})]};
}
function documentConfirmationBlock(id, name = "同じ文書") {
  if (confirmingDocuments.has(id)) return `${name}を確定しています。結果を待ってください。`;
  return documentHasEdits(id) ? `${name}に未保存の入力があります。保存してからもう一度押してください。` : "";
}
function refreshDocumentConfirmation(record, source = null) {
  for (const editor of documentEditors(record.document_id)) {
    if (!source || !editor.contains(source)) editor.refreshConfirmed(record);
  }
}

// Visibility invalidates only an in-flight read. The job can still be running on another screen.
function documentSuggestionReader(panel, valid) {
  const reads = panelReads();
  let wake = null;
  const shown = () => {
    if (document.hidden) return false;
    for (let node = panel; node; node = node.parentElement) {
      if (node.hidden || node.inert || (node.tagName === "DETAILS" && !node.open)) return false;
    }
    return true;
  };
  const changed = () => {
    const active = valid(), visible = shown();
    if (!active || !visible) reads.cancel();
    if (!active || visible) wake?.();
  };
  const observer = typeof MutationObserver === "function" ? new MutationObserver(changed) : null;
  for (let node = panel; node; node = node.parentElement) {
    observer?.observe(node, {childList: true, attributes: true, attributeFilter: ["hidden", "inert", "open"]});
  }
  document.addEventListener("visibilitychange", changed);
  return {
    async read(get) {
      while (valid()) {
        if (!shown()) {
          await new Promise(resolve => {wake = resolve;});
          wake = null;
          continue;
        }
        const check = reads.begin(shown);
        try {
          const data = await get(check.signal);
          if (check.current()) return data;
        } catch (error) {
          if (check.current()) throw error;
        }
      }
    },
    close() {
      document.removeEventListener("visibilitychange", changed);
      observer?.disconnect();
      reads.cancel();
      wake?.();
    }
  };
}

function documentMatches(record, {kind, schemaVersion, visitId, period, recipient}) {
  return (kind === undefined || kind === record.kind) && (schemaVersion === undefined || schemaVersion === record.schema_version) &&
    (visitId === undefined || visitId === record.visit_id) && (period === undefined || JSON.stringify(period) === JSON.stringify(record.period)) &&
    (recipient === undefined || documentRecipientKey(recipient) === documentRecipientKey(record.recipient));
}
function documentTarget(record) {
  return {kind: record.kind, schemaVersion: record.schema_version, visitId: record.visit_id,
    period: record.period, recipient: record.recipient};
}

// Opens document `documentId` of the patient shown now. Answers that arrive after the patient, the operator or the
// editor itself changed are dropped. Returns the editor's node; it reads by itself. `onChanged` is called when a save
// or an operation has changed the document, so a list beside it can read again.
function documentEditor(documentId, {patientId, read = (params, options) => api("hc/document", params, options),
  onChanged = null, onDenied = null, selection, workReview = null, ...target} = {}) {
  const box = el("section", null, "document-editor actor-restricted", {"aria-label": "文書"});
  const owner = {generation: 0}, reads = sectionRuntime(owner, "generation");
  let actor = hc.actor, retireReview, retirePaper, compareConfirmed = null, revoked = false;
  const intent = () => documentIntent(patientId, selection);
  const belongs = record => record?.document_id === documentId && record.patient_id === patientId && documentMatches(record, target) &&
    Array.isArray(record.form) && record.values && typeof record.values === "object";
  // A save or comparison answer is used only while this patient is still shown and still in the range.
  const here = () => !revoked && box.isConnected && actor === hc.actor && hc.patient === patientId && scopeAllowsPatient(patientId);
  // A denied write alone says nothing about the right to read this paper.
  const denied = (error, reading = false) => {
    if (!here() || !(reading ? patientReadDenied(error) : patientScopeDenied(error))) return false;
    revoked = true;
    reads.cancel();
    retireReview = retirePaper = null;
    box.replaceChildren(readProblem("表示範囲を確認し、一覧から患者を選び直してください。"));
    if (onDenied) onDenied(error);
    else if (hc.page?.contains(box)) invalidatePatient();
    return true;
  };
  // A provision being typed or sent lives in its own form. It is taken out before the editor shows 「読み込んでいます」
  // and put back after the read, failed or not; the part reads the confirmed version again when it sends, so it never
  // records against what the redraw replaced.
  const typingProvision = () => {
    const typing = box.querySelector(".document-provision-sheet");
    return typing && (hasEditors(typing) || typing.querySelector("form[aria-busy]")) ? typing : null;
  };
  async function load({focus = null, suggestion = null, reconcile = false} = {}) {
    retirePaper = null;
    actor = hc.actor;
    const inScope = intent();
    const {current, signal} = reads.begin(() => here());
    const kept = typingProvision();
    const stillAllowed = suggestion && inScope;
    const origin = document.activeElement;
    if (focus && origin?.isConnected && origin !== document.body && !box.contains(origin)) focus = null;
    const follow = focus && watchActionFocus(origin, {reading: true});
    box.replaceChildren(el("p", "文書を読み込んでいます…", "hc-quiet", {role: "status"}), ...(kept ? [kept] : []));
    const reader = suggestion && documentSuggestionReader(box, current);
    let record;
    try {
      // Recheck the document version if the editor was hidden before the choices could be drawn.
      const data = reader ? await reader.read(signal => read({id: documentId}, {signal})) : await read({id: documentId}, {signal});
      if (!current()) return;
      if (!inScope()) throw new Error("表示の切り替え中に取得したため、もう一度お試しください。");
      record = data.record;
      if (!belongs(record)) throw new Error("表示を始めた後に文書の対象が変わりました。");
    } catch (error) {
      if (current()) {
        if (inScope.sameScreen() && denied(error, true)) return;
        const retry = () => load({focus, suggestion: stillAllowed?.() ? suggestion : null, reconcile: reconcile && inScope()});
        box.replaceChildren(readProblem("文書を読み込めませんでした。", error, retry), ...(kept ? [kept] : []));
      }
      return;
    } finally {
      reader?.close();
      if (follow && !follow()) focus = null;
    }
    draw(record, focus, {kept, suggestion: stillAllowed?.() ? suggestion : null, signal});
    if (reconcile && record.status === "confirmed" && current()) refreshDocumentConfirmation(record, box);
    return record;
  }
  // After a save or an operation the whole editor is drawn again; the list is told the document changed.
  const changed = options => {
    const reading = load(options);
    onChanged?.({documentId, reading});
    return reading;
  };
  function draw(record, focus, {kept, suggestion, compared, signal}) {
    // Only a reviewed comparison may replace the chosen recipient. Bind subsequent saves to that target.
    target = documentTarget(record);
    const parts = documentEditorParts(record, {load: changed, onChanged, kept, suggestion, compared,
      redraw: (latest, values) => draw(latest, "heading", {kept: typingProvision(), compared: values, signal}),
      read: () => read({id: documentId}), belongs, here, intent, signal, denied, workReview, typingProvision});
    retireReview = parts.retireReview;
    retirePaper = parts.retirePaper;
    compareConfirmed = parts.compareConfirmed || null;
    box.replaceChildren(...parts.nodes);
    if (focus === "heading") parts.heading.focus();
    else if (focus === "save") parts.save?.focus();
  }
  box.refreshWorklistReview = nextReview => {
    if (revoked || !here()) return;
    workReview = nextReview;
    if (!hasEditors(box.querySelector(".document-form"))) load();
  };
  // Another operator: keep unsaved input behind the shared notice, otherwise read again for the new operator.
  box.refreshActor = () => {
    if (revoked || actor === hc.actor) return;
    retireReview?.();
    retirePaper?.("操作者が変わりました。報告書を開き直してください。");
    if (!preserveEditors(box, () => load(), "文書")) load();
  };
  // Another editor or a batch can confirm the same paper. Never erase new input during that request.
  box.refreshConfirmed = confirmed => {
    if (!here() || actor !== hc.actor) return;
    if (!hasEditors(box.querySelector(".document-form"))) return load();
    retireReview?.();
    retirePaper?.("別の画面で確定されました。確定内容はこの画面の照合で確認できます。");
    if (!compareConfirmed?.(confirmed)) {
      box.querySelector(".document-notice").textContent = "書面は確定済みです。確定中に入力した内容は保存されていません。内容を控えて、対象の文書を開き直してください。";
    }
  };
  load();
  return box;
}

// Read the same inputs and staged quotation removals as save. Never mutate the saved revision
// or use the previous confirmed version to preview a correction.
function documentLivePaper(live, editors, removals, nodes, here) {
  const view = paperWorkspace(nodes);
  let retired = false;
  const retire = (message = "書面が変わった可能性があります。最新の内容を確認してください。") => {
    retired = true;
    view.hold(message);
  };
  const draw = (dirty = false) => {
    if (retired) return;
    if (view.node.isConnected && !here()) return retire("表示の範囲が変わりました。画面を更新してください。");
    const record = live.record;
    if (record.problems?.length) return view.hold("元の記録や宛先を確認してから、書面を更新してください。");
    const values = {...record.values};
    for (const [item, {entry, input}] of editors) {
      if (documentInputIssue(entry, input)) return view.hold(`「${documentLabel(entry)}」の入力内容を確認してください。`);
      const text = removals ? removals.text(item, input) : input.value;
      if (entry.paper === "none") {
        if (text !== documentControlText(entry, values[item])) {
          return view.hold("書面に載せる項目の選択を変更しました。保存後に最新の内容を確認してください。");
        }
        continue;
      }
      values[item] = documentInputValue(entry, text);
    }
    view.display(documentPaper({...record, values}), documentStage(record) + (dirty ? "・未保存" : ""));
  };
  return {node: view.node, draw, retire};
}

function documentEditorParts(record, {load, onChanged, kept, suggestion, compared, redraw, read, belongs, here, intent, signal, denied, workReview = null, typingProvision}) {
  const draft = EDITABLE_DOCUMENT.includes(record.status);
  const editable = draft && canDraftClinical();
  const unmade = record.status === "draft" && record.generated === false && documentKinds[record.kind]?.paper?.live;
  const unmadeText = "記録から作る本文は未作成です。" + (editable ? "「記録から下書きを作る」を押してください。" : "");
  const heading = el("h3", documentTitle(record), "", {tabIndex: -1});
  const patient = record.header?.patient?.name || "";
  const facts = [[`患者`, `${patient}（ID ${record.patient_id}）`], ["文書番号", record.document_id]];
  const recipient = record.header?.recipient;
  if (recipient) facts.push(["宛先", documentRecipientText(recipient)]);
  if (record.visit_id) facts.push(["訪問", `訪問番号 ${record.visit_id}`]);
  if (record.period) facts.push(["期間", `${record.period[0]} 〜 ${record.period[1]}`]);
  if (record.adaptations?.length) facts.push(["表し方", record.adaptations.map(documentAdaptationText).join("、")]);
  const stage = el("strong", documentStage(record), draft || record.status === "discarded" ? "hc-caution" : "hc-quiet");
  const head = el("header", null, "document-head", heading, stage, kv(facts));
  if (editable && typeof patientEvidenceSearch === "function" && patient) {
    const owner = patientWriteGuard(record.patient_id);
    head.append(patientEvidenceSearch({patient_id: record.patient_id, name: patient}, () => here() && owner(), signal));
  }
  const notice = el("div", null, "document-notice", {role: "status"});
  const worklistBanner = el("div", null, "document-worklist-status");
  const renderWorklistBanner = (provisions = null) => {
    worklistBanner.replaceChildren();
    if (!workReview) return;
    const validVer = v => Number.isSafeInteger(v) && v > 0 ? v : null;
    const listedDocVer = validVer(workReview.documentVersion);
    const listedConfVer = validVer(workReview.confirmedVersion);
    const currentDocVer = validVer(record.version);
    const currentConfVer = validVer(record.confirmed_version);
    const sameEdition = listedConfVer != null && listedConfVer === currentConfVer;
    const changes = [];
    // Every change of the text, the state or the edition moves the document version. A provision moves none of them.
    if (listedDocVer != null && currentDocVer != null && listedDocVer !== currentDocVer) {
      changes.push(`文書版が第${listedDocVer}版から第${currentDocVer}版に更新されました`);
    }
    if (listedConfVer != null && currentConfVer != null && !sameEdition) {
      changes.push(`確定版が第${listedConfVer}版から第${currentConfVer}版に更新されました`);
    } else if (workReview.status === "draft" && currentConfVer != null) {
      changes.push(`一覧の時点では未確定でしたが、現在は確定 第${currentConfVer}版です`);
    }
    if (record.status === "correcting" && workReview.status === "confirmed") {
      changes.push(`確定後に訂正中です（前の確定 第${currentConfVer}版）`);
    }
    const provisionNotes = [];
    if (Array.isArray(provisions) && currentConfVer != null) {
      const active = provisions.filter(row => !row.reversed && row.reverses == null);
      const validProvision = row => !["before_visit", "unknown"].includes(row.provided_date_state);
      const dateCheck = active.filter(row => !validProvision(row));
      const valid = active.filter(validProvision);
      const daysOf = edition => [...new Set(valid.filter(row => row.confirmed_version === edition).map(row => row.provided_on))].sort();
      const days = daysOf(currentConfVer), listed = workReview.providedOn;
      const older = Math.max(0, ...valid.map(row => row.confirmed_version).filter(edition => edition < currentConfVer));
      const events = workReview.provisionEvents;
      const historyChanged = sameEdition && Number.isSafeInteger(events) && events >= 0 &&
        provisions.filter(row => row.confirmed_version === currentConfVer).length !== events;
      // A list gives the earliest provision of its edition, or true when it only knows that there was one.
      // Without one, only a list that also gives the state says that there was none.
      if (sameEdition && listed && !days.length) {
        changes.push("一覧の時点の提供の記録が打ち消されています");
      } else if (sameEdition && typeof listed === "string" && !days.includes(listed)) {
        changes.push(`${listed} の提供の記録が打ち消されています`);
      } else if (sameEdition && typeof listed === "string" && days[0] < listed) {
        changes.push(`${days[0]} の提供の記録が追加されています`);
      } else if (sameEdition && !listed && workReview.status && days.length) {
        changes.push(`確定 第${currentConfVer}版への提供が記録されています（${days.join("、")}）`);
      } else if (historyChanged) {
        changes.push(`確定 第${currentConfVer}版の提供履歴が更新されています`);
      }
      provisionNotes.push(days.length ? `現在の提供の記録: 確定 第${currentConfVer}版（${days.join("、")}）` : older ?
        `現在の提供の記録: 旧版（確定 第${older}版・${daysOf(older).join("、")}）のみ。確定 第${currentConfVer}版の提供の記録はまだありません` :
        `確定 第${currentConfVer}版の提供の記録はまだありません`);
      if (dateCheck.length) {
        const dates = [...new Set(dateCheck.map(row => row.provided_on))].sort();
        provisionNotes.push(`日付の確認が必要な提供の記録があります（${dates.join("、")}）`);
      }
    }
    if (!changes.length) return;
    const summary = el("div", null, "document-worklist-updated",
      el("p", null, "hc-caution", el("strong", "一覧の後に更新"), "　", changes.join("。")));
    const reasons = [];
    if (workReview.reason) reasons.push(`一覧時点の確認理由: ${workReview.reason}`);
    if (record.status === "correcting") {
      reasons.push(record.correction_reason ? `現在の状態: 確定後に訂正中（${record.correction_reason}）` : "現在の状態: 確定後に訂正中");
    }
    const latestNotice = documentNotices(record);
    if (latestNotice) reasons.push(`現在の確認事項: ${latestNotice}`);
    reasons.push(...provisionNotes);
    if (reasons.length) summary.append(el("p", reasons.join(" ／ "), "hc-quiet"));
    worklistBanner.replaceChildren(summary);
  };
  renderWorklistBanner();
  notice.append(worklistBanner);
  const nodes = [head, notice];
  if (record.status === "correcting" && record.correction_reason) {
    head.append(el("p", `訂正の理由　${record.correction_reason}`, "hc-quiet"));
  }
  const problemText = documentNotices(record);
  if (problemText) notice.append(el("p", problemText, "hc-caution"));
  if (draft || record.status === "confirmed") {
    if (!canWriteNonclinical()) notice.append(el("p", "閲覧のみです。文書の内容と記録を確認できます。", "hc-quiet"));
    else if (draft && !editable) notice.append(el("p", "下書きを編集するには、常駐モードでログインしてください。", "hc-quiet"));
    else if (!canConfirmClinical()) {
      const operation = record.status === "confirmed" ? "訂正する" : record.status === "correcting" ? "訂正を確定するか取りやめる" : "文書を確定する";
      notice.append(el("p", operation + "には、常駐モードでログインしてください。", "hc-quiet"));
    }
  }

  const form = el("form", null, "hc-form hc-form-grouped document-form", {noValidate: true});
  // Enter in a one-line field never submits: only 「変更を保存」 sends, and it sends through the save below.
  form.onsubmit = event => event.preventDefault();
  const jump = el("button", null, "text-button form-problem-jump", {type: "button", hidden: true});
  const problems = formProblems(form, jump);
  form.append(problems.summary);
  const editors = new Map(), sources = new Map(), outputs = new Map();
  const live = {record, saving: false, operating: false, unmade: unmade && unmadeText};
  // A provision form can outlive this revision. A denied read still belongs to the enclosing document,
  // but a stale version retires only its own preview, leaving the operator's input intact.
  const onReadError = (error, reading = true) => {
    if (denied(error, reading)) return true;
    if (!form.isConnected || !here()) return false;
    if ([404, 409].includes(error?.status) || ["version_conflict", "outcome_unknown", "not_found", "document_not_editable",
      "source_changed", "evidence_corrected", "evidence_missing", "selection_changed", "adaptation_changed", "visit_changed",
      "link_changed", "unlinked_recipient", "invalid_binding", "item_not_allowed"].includes(error?.code)) live.preview?.retire();
    return false;
  };
  live.onError = error => onReadError(error, false);
  const materials = documentMaterials(record, sources, editable);
  let group = null, grid = null;
  for (const entry of record.form) {
    if (entry.method === "llm_candidate" && entry.paper === "none") continue;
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
    const writer = documentMayWrite(entry);
    const pending = unmade && entry.method === "rule" && documentBlank(value);
    if (editable && entry.method !== "rule" && writer) {
      const own = documentKinds[record.kind]?.inputs?.[entry.item]?.(entry, value, id, record, onReadError);
      const input = own?.input || documentControl(entry, value, id);
      input.setAttribute("aria-labelledby", `${id}-label`);
      if (own) wrap.append(el("span", label, "", {id: `${id}-label`}), own.node);
      else wrap.append(el("label", label, "", {id: `${id}-label`, htmlFor: id}), input);
      editors.set(entry.item, {entry, input, node: own?.node, sync: own?.sync});
    } else {
      // A rule item is read, never typed: it changes when its record changes and the draft is made again.
      const output = el("p", pending ? "未作成" : documentValueText(entry, value, record), "document-value", {id, tabIndex: -1});
      wrap.append(el("span", label, "", {id: `${id}-label`}), output);
      output.setAttribute("aria-labelledby", `${id}-label`);
      outputs.set(entry.item, output);
      if (editable && entry.method !== "rule") wrap.append(el("p", `${qualificationLabel(entry.qualification)}が書く欄です。`, "hc-quiet"));
    }
    const source = sources.get(entry.item);
    const editor = editors.get(entry.item);
    if (draft && !pending) documentFieldOrigin(wrap.firstChild, entry, value, editor, source);
    if (source) wrap.append(documentSourceLink(source, editor?.input));
    grid.append(wrap);
  }
  const layout = el("div", null, "document-layout", materials, form);
  const readFresh = async () => {
    const active = intent();
    try {return await read();}
    catch (error) {
      if (form.isConnected && active.sameScreen()) onReadError(error);
      throw error;
    }
  };
  // Comparing an uncertain save can return a new object for the same document revision.
  const revisionHere = () => here() && live.record.version === record.version && live.record.digest === record.digest;
  const missing = record.missing || [];
  const remedy = editable && documentKinds[record.kind]?.missingRule?.(record);
  const missingJump = el("button", `未記入の必須項目 ${missing.length}か所`, "text-button", {type: "button"});
  // A missing rule item is marked too: it is filled from its record, so the mark says where to look.
  const markMissing = (items = missing) => problems.show(items.map(item => {
    if (editors.has(item)) return {input: editors.get(item).input, text: "確定する前に入力してください。"};
    const output = outputs.get(item);
    return output && {input: output, text: unmade ? unmadeText : remedy?.item === item && !sources.get(item)?.warning ? remedy.detail :
      "記録から作る欄です。元の記録を確かめてから「下書きを作り直す」を押してください。"};
  }).filter(Boolean));
  missingJump.onclick = () => markMissing();
  const recovery = remedy && documentRuleRecovery(live, sources.get(remedy.item), remedy, revisionHere, intent);
  if (recovery) nodes.push(recovery.box);
  if (editable && missing.length && (!recovery || missing.length > 1)) nodes.push(missingJump);
  let save = null;
  const removals = editable ? hc.moduleForKind(record.kind)?.editorRemovals?.(
    form, record, key => editors.get(key)?.input,
    () => revisionHere() && !live.saving && !live.operating && !save?.disabled
  ) || null : null;
  if (draft && record.generated) nodes.push(documentReview.draft(record, revisionHere, removals, {intent, onReadError}));
  nodes.push(jump, layout);

  // What the operations and the save share: the latest record either has seen, and which of them is running.
  // While an operation reads or writes, the form and its save are held, so no input is typed into a draft that the
  // operation's answer then redraws; while a save runs, the operations wait.
  const hold = flag => {live.operating = flag; form.inert = flag;};
  const dirty = () => form.dataset.unsaved === "true";
  const action = recordActions("文書の操作", () => {
    const current = intent();
    return leaveEditors(form, () => load({reconcile: true}),
      {current: () => form.isConnected && current(), reloading: true});
  });
  const onDetached = data => {
    if (belongs(data?.record) && data.record.status === "confirmed") refreshDocumentConfirmation(data.record);
    onChanged?.(data ? null : {documentId: record.document_id, uncertain: true});
  };
  const {onDirty, retireReview, startCorrection} = documentOperations(live, {action, readFresh, belongs, load, onDetached, markMissing, hold, dirty, suggestion,
    here, intent, editors, sources, recovery});
  const preview = documentKinds[record.kind]?.paper?.live && (draft || record.status === "confirmed") ?
    documentLivePaper(live, editors, removals, nodes, here) : null;
  if (preview) {
    live.preview = preview;
    if (unmade) {
      head.append(el("p", unmadeText, "hc-quiet"));
      preview.retire(unmadeText);
    }
    nodes.length = 0;
    nodes.push(preview.node);
  }
  let compareConfirmed = null;
  if (editable && editors.size) {
    const saveHint = el("p", preview ? "プレビューは入力に合わせて変わります。編集を終えたら「変更を保存」を押してください。" :
      "書面に反映するには「変更を保存」を押してください。", "hc-quiet");
    if (!unmade) head.append(saveHint);
    save = el("button", "変更を保存", "button button-primary", {type: "button"});
    form.append(save);
    const saving = documentSaving({live, form, editors, removals, recovery, save, problems, outputs, load,
      onDirty: dirty => {onDirty(dirty); preview?.draw(dirty);}, readFresh, here, intent, compared, redraw});
    compareConfirmed = documentConfirmedComparison({live, form, editors, removals, save, saveHint, notice, action, readFresh, here, intent,
      redraw, belongs, startCorrection, saving, typingProvision});
  }
  preview?.draw(dirty());
  nodes.push(action.box);
  // A document confirmed at least once can be printed and handed over, also while its next version is being written.
  if (record.confirmed_version > 0 && ["confirmed", "correcting"].includes(record.status)) {
    nodes.push(documentDelivery(record, {kept, onChanged, onReadError, onProvisionsLoaded: renderWorklistBanner}));
    const history = documentKinds[record.kind]?.history;
    if (history) nodes.push(history(record, onChanged, intent, onReadError));
  } else if (kept) nodes.push(kept);
  return {nodes, heading, save, retireReview, retirePaper: preview?.retire, compareConfirmed};
}

// A way of writing the draft was made with, and the version of the rule behind it (#1114).
function documentAdaptationText({label, value_label, versions, conflict}) {
  return conflict ? `${label}は標準の${value_label}（適用中の値が食い違うため）` :
    `${label}は${value_label}（規則の版 ${versions.join("・")}）`;
}

// What the answer says about the document as a whole. These codes name no field, so no field is marked.
function documentNotices(record) {
  const codes = record.problems || [];
  if (codes.includes("evidence_corrected") || codes.includes("evidence_missing")) {
    if (record.status === "confirmed" && !canConfirmClinical()) return "確定の後に元の記録が変わりました。";
    if (!canDraftClinical()) return "元の記録が変わりました。";
    return record.status === "confirmed" ? "確定の後に元の記録が変わりました。必要なら「訂正する」で直してください。" :
      "元の記録が変わりました。「下書きを作り直す」で今の記録から作り直せます。人が書いた欄はそのまま残ります。";
  }
  if (codes.length === 1 && codes[0] === "adaptation_changed" && canDraftClinical()) return DOCUMENT_PROBLEMS.adaptation_changed;
  if (codes.includes("drafter_unavailable")) return "この文書の種類は今は作り直せません。読むことはできます。";
  if (codes.length) return canDraftClinical() && EDITABLE_DOCUMENT.includes(record.status) ?
    "元の記録を確かめられません。「下書きを作り直す」を押すか、画面を更新してください。" :
    "元の記録を確かめられません。画面を更新してください。";
  return "";
}

// The mark is local to a field, not part of its submitted value. Clearing another field leaves it alone.
function documentFieldOrigin(label, entry, value, editor, source) {
  const note = el("span", null, "hc-quiet");
  label.append(note);
  let previous = editor?.input.value;
  const update = original => {
    if (editor && previous !== editor.input.value) {
      source?.reset?.();
      previous = editor.input.value;
    }
    const blank = documentBlank(editor ? original : value);
    const initial = blank ? "未記入" : entry.method === "rule" ? "記録から転記" : "入力済み";
    const edited = blank ? "新規入力・未保存" : "変更・未保存";
    const text = "　" + (previous === original ? initial : edited);
    if (note.textContent !== text) note.textContent = text;
  };
  update(previous);
  if (editor) editor.updateOrigin = update;
  if (source) {
    source.label = el("span", source.warning && "　" + source.warning, "hc-caution");
    label.append(source.label);
  }
}

function documentEvidenceCheck(record) {
  const changed = new Set(record.changed?.map(ref => JSON.stringify(ref)));
  const unknown = record.changed === null || (!Array.isArray(record.changed) &&
    record.problems?.some(code => ["evidence_corrected", "evidence_missing", "invalid_binding"].includes(code)));
  return refs => unknown ? "根拠を確認できません" :
    refs.some(ref => changed.has(JSON.stringify(ref))) ? "元の記録に変更あり" : "";
}

// Materials: the records each item came from, as the answer's evidence lists them.
function documentMaterials(record, sources, editable) {
  const details = el("details", null, "document-materials", el("summary", "元の記録"));
  // The report already has a second column for its paper. Keep the sources at hand above the form.
  details.open = !documentKinds[record.kind]?.paper?.live && Boolean(globalThis.matchMedia?.("(min-width: 900px)")?.matches);
  const list = el("ul");
  const kind = documentKinds[record.kind]?.evidence || {};
  const check = documentEvidenceCheck(record);
  for (const entry of record.form) {
    const refs = record.evidence?.[entry.item];
    if (!Array.isArray(refs) || !refs.length) continue;
    const item = el("li", null, "", {tabIndex: -1}, el("b", documentLabel(entry)),
      ...refs.map(([code, row]) => documentSourceRow(record, kind[code], row)));
    list.append(item);
    const warning = check(refs);
    const source = {item, details, warning};
    if (warning) item.append(el("span", warning, "hc-caution"));
    else if (editable && entry.paper !== "none") {
      // A reading aid only. Never persist this mark, count it as approval, or send it to the ledger.
      const mark = el("button", null, "text-button", {type: "button"});
      const set = checked => {
        mark.textContent = checked ? "見比べ済み" : "見比べた印を付ける";
        mark.setAttribute("aria-pressed", String(checked));
      };
      source.invalidate = fresh => {
        const message = fresh(refs);
        if (!message || source.warning) return;
        source.warning = message;
        mark.remove();
        item.append(el("span", message, "hc-caution"));
        if (source.label) source.label.textContent = "　" + message;
      };
      source.reset = () => set(false);
      source.reset();
      mark.onclick = () => set(mark.getAttribute("aria-pressed") !== "true");
      item.append(mark);
    }
    sources.set(entry.item, source);
  }
  if (!list.children.length) details.append(el("p", "この文書には、記録から作った欄はありません。", "hc-quiet"));
  else {
    if ([...sources.values()].some(source => source.reset)) {
      details.append(el("p", "見比べた印はこの画面だけに残ります。文書の確定には使いません。", "hc-quiet"));
    }
    details.append(list);
  }
  return details;
}
// One cited record. A profession that can show the record names its screen (evidence[code].open(row, record));
// leaving the editor asks first when input is unsaved, as every screen change does.
function documentSourceRow(record, declared, row) {
  const text = el("span", `${declared?.label || "元の記録"}（記録 ${row}）`, "hc-quiet");
  if (typeof declared?.open !== "function") return text;
  const open = documentSourceButton(record, declared, row, "記録の画面で開く");
  open.setAttribute("aria-label", `${declared.label || "元の記録"}（記録 ${row}）を記録の画面で開く`);
  return el("span", null, "document-source", text, open);
}
function documentSourceButton(record, declared, row, label, current = () => true, intent = () => documentIntent(record.patient_id)) {
  const owner = patientWriteGuard(record.patient_id);
  const open = el("button", label, "text-button", {type: "button"});
  open.onclick = () => {
    const allowed = intent();
    return leaveEditors(hc.page || document.body, () => declared.open(row, record),
      {current: () => open.isConnected && owner() && current() && allowed()}).catch(fail);
  };
  return open;
}

// Give a missing, read-only rule item a way forward without asking the writer to type in it.
function documentRuleRecovery(live, source, {item, ref: [code, row], reason, detail, label}, here, intent) {
  const {record} = live, declared = documentKinds[record.kind]?.evidence?.[code];
  if (!source || source.warning || typeof declared?.open !== "function") return null;
  const matches = latest => {
    const rule = documentKinds[latest.kind]?.missingRule?.(latest);
    return rule?.item === item && rule.ref[0] === code && rule.ref[1] === row;
  };
  const active = () => box.isConnected && here() && matches(live.record) && !source.warning && canDraftClinical();
  const open = documentSourceButton(record, declared, row, label, () => active() && !live.saving && !live.operating, intent);
  const id = `document-help-${++recordControlId}`;
  const description = el("div", null, "", {id}, el("strong", reason), el("p", detail));
  open.setAttribute("aria-describedby", id);
  const box = el("div", null, "document-rule-help", description, open);
  return {box, reason, matches, applies: items => items.length === 1 && items[0] === item && active(),
    focus: () => {
      open.focus({preventScroll: true});
      box.scrollIntoView?.({block: "center"});
    }};
}
// 「元の記録」 opens the material row; 「欄へ戻る」 returns to the mark. Neither reaches paper, which is built apart.
function documentSourceLink({item, details}, input = null) {
  const open = el("button", "元の記録", "text-button", {type: "button"});
  open.onclick = () => {
    const folded = !details.open;
    details.open = true;
    details.querySelector(".document-back")?.remove();
    const back = el("button", "欄へ戻る", "text-button document-back", {type: "button"});
    back.onclick = () => {
      back.remove();
      if (folded) details.open = false;
      const target = input?.isConnected && input.type !== "hidden" ? input : open;
      target.focus({preventScroll: true});
      target.scrollIntoView?.({block: "center"});
    };
    item.append(back);
    item.focus();
    item.scrollIntoView?.({block: "nearest"});
  };
  return open;
}

// Saving sends only the items that changed. A newer version keeps the input; 「最新の記録と比べる」 shows each item
// both sides changed and waits for a choice, then brings the latest values under the input.
function documentSaving({live, form, editors, removals, recovery, save, problems, outputs, load, onDirty, readFresh, here, intent, compared, redraw}) {
  const spec = [...editors.keys()].map(item => [item, documentLabel(editors.get(item).entry), "text"]);
  const shown = [...editors].map(([item, {entry}]) => [item, documentLabel(entry), text => documentChoiceText(entry, text)]);
  const message = el("p", null, "state-note", {role: "status", tabIndex: -1});
  const bindDraft = record => bindEditorDraft(form, ["documentEdit", record.patient_id, record.document_id,
    record.version, record.kind, record.schema_version, record.visit_id, record.period, documentRecipientKey(record.recipient)]);
  const reset = guardForm(form, "文書", dirty => {
    for (const [item, editor] of editors) editor.updateOrigin(original[item]);
    if (message.textContent && !["done", "draft"].includes(message.dataset.tone)) return;
    message.dataset.tone = "draft";
    message.textContent = dirty ? "未保存の入力があります。確定や作り直しの前に保存してください。" : "";
  });
  bindDraft(live.record);
  form.addEventListener("input", () => onDirty(form.dataset.unsaved === "true"));
  form.addEventListener("change", () => onDirty(form.dataset.unsaved === "true"));
  form.append(message);
  const texts = values => Object.fromEntries([...editors].map(([item, {entry}]) => [item, documentControlText(entry, values[item])]));
  let original = texts(live.record.values);
  const lock = busy => {for (const {input, node} of editors.values()) (node || input).inert = busy;};
  const fill = values => {for (const [item, {input, sync}] of editors) {input.value = values[item]; sync?.();}};
  if (compared) {
    fill(compared);
    reset.compare();
    onDirty(form.dataset.unsaved === "true");
  }
  save.onclick = async () => {
    if (save.disabled || live.operating || live.saving) return;
    const issues = [...editors.values()].map(({entry, input}) => ({input, text: documentInputIssue(entry, input)})).filter(issue => issue.text);
    if (problems.show(issues)) return;
    const removal = removals?.request();
    if (removal === null) {message.textContent = "引用を外す欄か担当が変わりました。入力を確認してください。"; return;}
    const changed = {};
    // Compare stored values, not text: a trailing empty line or spaces around a list item change nothing.
    for (const [item, {entry, input}] of editors) {
      const value = documentInputValue(entry, removals ? removals.text(item, input) : input.value);
      // An unchanged field still needs its write permission checked when only the source link is removed.
      if (removal?.fields?.has(item) || JSON.stringify(value) !== JSON.stringify(documentInputValue(entry, original[item])))
        changed[item] = value;
    }
    if (!Object.keys(changed).length) {
      // Only the look changed: show the saved text again, so nothing stays unsaved and confirming is open again.
      fill(original);
      for (const [item, editor] of editors) editor.updateOrigin(original[item]);
      reset();
      onDirty(false);
      message.dataset.tone = "done";
      message.textContent = "変更はありません。";
      return;
    }
    const actor = hc.actor, current = live.record, allowed = intent();
    if (!actor) {message.textContent = HC_ERRORS.actor_required; focusOperator(); return;}
    // A change of the assignment keeps the input on screen, but nothing is sent for a patient no longer shown.
    if (!here() || !allowed() || !canDraftClinical()) {message.textContent = WRITE_GUARD_MOVED; return;}
    const retained = () => {
      if (!form.isConnected) return false;
      if (here() && allowed() && canDraftClinical()) return true;
      lock(false);
      save.disabled = true;
      live.preview?.retire();
      message.dataset.tone = "warn";
      message.textContent = "表示の切り替え中に保存を送信しました。入力を控え、文書を開き直して結果を確認してください。";
      return false;
    };
    live.saving = true; save.disabled = true; lock(true);
    message.textContent = "保存しています…";
    try {
      await hcPost("document.save", {id: current.document_id, expected_version: current.version, values: changed,
        ...removal?.uses ? {removed_hearing_uses: removal.uses} : {}},
        {quiet: true, verify: ({record: saved}) => saved?.document_id === current.document_id &&
          saved.patient_id === current.patient_id && documentMatches(saved, documentTarget(current)) && saved.version > current.version});
    } catch (error) {
      live.saving = false; lock(false); save.disabled = false;
      if (!retained() || live.onError?.(error)) return;
      message.dataset.tone = "warn";
      if (error.code === "version_conflict" || error.code === "outcome_unknown") {
        if (removal?.uses) {
          // A new document revision needs a fresh check of each quote, not a merge of the old offsets.
          save.disabled = true;
          message.replaceChildren("保存結果を確認できません。最新の文書で引用を選び直してください。",
            el("button", "文書を読み直す", "text-button", {type: "button", onclick: () => leaveEditors(form, () => load({reconcile: true}))}));
          message.focus();
          return;
        }
        compareBeforeSaving({form, spec, record: current, save, message, lock, fill, resetDraft: reset,
          uncertain: error.code === "outcome_unknown",
          compare: (held, draft, active) => {
            const current = intent();
            return documentCompare(held, draft, original, texts, readFresh, shown, redraw,
              () => active() && here() && current() && canDraftClinical(), Boolean(recovery || removals));
          },
          apply: latest => {
            live.record = latest; original = texts(latest.values);
            bindDraft(latest);
            for (const [item, output] of outputs) output.textContent = documentValueText(
              latest.form.find(entry => entry.item === item) || {}, latest.values[item], latest);
          },
          onSaved: async () => {
            // Nothing left unsaved: draw the latest document whole. Input left: the operations now hold the latest
            // version and digest, and stay closed until it is saved.
            if (form.dataset.unsaved === "true") return onDirty(true);
            showNotice("最新の記録を表示しています。未保存の変更はありません。", "done");
            await load({focus: "save"});
          }});
      } else message.textContent = documentProblem(error);
      return;
    }
    live.saving = false;
    if (!retained()) return;
    reset();
    showNotice("文書を保存しました。", "done");
    await load({focus: "save"});
  };
  return {texts, shown, original: () => original, lock, message,
    draft: () => Object.fromEntries([...editors].map(([item, {input}]) => [item, input.value]))};
}
function documentRecipientChange(held, latest, node) {
  const name = record => documentRecipientText(record.header?.recipient);
  if (documentRecipientKey(held.recipient) === documentRecipientKey(latest.recipient) && name(held) === name(latest)) return null;
  const label = record => {
    const to = record.recipient;
    if (!to) return name(record) || "指定なし";
    const contact = to.contact_id == null ? "担当者指定なし" : `担当者ID ${to.contact_id}`;
    return [name(record), `事業所ID ${to.organization_id}`, contact].filter(Boolean).join(" ・ ");
  };
  const check = el("input", null, "", {type: "checkbox", required: true});
  const target = [documentTitle(latest), `文書 ${latest.document_id}`, ...documentRowTarget(latest)].filter(Boolean);
  node.prepend(el("p", "文書の宛先が変わりました。", "hc-caution"),
    kv([["対象", target.join(" ・ ")], ["入力時の宛先", label(held)], ["現在の宛先", label(latest)]]),
    el("label", null, "hc-field hc-check", check, el("span", "現在の宛先にこの内容を使うことを確認しました")));
  return check;
}

// The latest values with this operator's edits on top. An item both sides changed has no default: the review shows
// the saved and the typed value and waits for a choice (the basic information's comparison). Nothing is sent here.
async function documentCompare(held, draft, original, texts, readFresh, shown, redraw, active, revisionBound) {
  if (!active()) return null;
  const {record: latest} = await readFresh();
  if (!active()) return null;
  // A handover can change the contact. A different relationship can change which fields may be disclosed.
  if (latest?.document_id !== held.document_id || latest.patient_id !== held.patient_id || latest.visit_id !== held.visit_id ||
      latest.kind !== held.kind || latest.schema_version !== held.schema_version || latest.recipient?.relation !== held.recipient?.relation ||
      JSON.stringify(latest.period) !== JSON.stringify(held.period) || JSON.stringify(latest.items) !== JSON.stringify(held.items)) {
    return {notice: "文書の対象か様式が変わりました。入力は残っています。内容を控えて、対象の文書を開き直してください。"};
  }
  if (!EDITABLE_DOCUMENT.includes(latest.status)) return {notice: "この文書は確定か取り下げになりました。画面を更新してください。"};
  const saved = texts(latest.values);
  const differences = patientDifferences(original, saved, draft, shown);
  const recipient = documentRecipientChange(held, latest, differences.node);
  const values = await confirmPatientDifferences({name: held.header?.patient?.name || "", patient_id: held.patient_id},
    differences, "文書");
  if (!values || !active() || (recipient && !recipient.checked)) return null;
  // The previous paper was retired even if an uncertain save left the revision unchanged.
  const rebind = documentKinds[held.kind]?.paper?.live || revisionBound && (held.version !== latest.version || held.digest !== latest.digest);
  if (recipient || rebind || held.form.some(entry => entry.method === "rule" &&
      JSON.stringify(held.values[entry.item]) !== JSON.stringify(latest.values[entry.item])) ||
      ["evidence", "changed", "problems", "form", "missing", "header", "generated"].some(key =>
      JSON.stringify(latest[key]) !== JSON.stringify(held[key]))) return {replaceEditor: () => redraw(latest, values)};
  return {saved, values, record: latest};
}

function documentConfirmedTargetProblem(held, latest) {
  if (!latest || latest.document_id !== held.document_id || latest.patient_id !== held.patient_id || latest.visit_id !== held.visit_id ||
      latest.kind !== held.kind || latest.schema_version !== held.schema_version ||
      documentRecipientKey(latest.recipient) !== documentRecipientKey(held.recipient) ||
      JSON.stringify(latest.period) !== JSON.stringify(held.period) || JSON.stringify(latest.items) !== JSON.stringify(held.items)) {
    return "確定内容と照合できません。文書の対象・宛先・様式または版が変わりました。入力は残っています。内容を控えて、対象の文書を開き直してください。";
  }
  if (latest.status !== "confirmed" || !Number.isSafeInteger(latest.confirmed_version) ||
      latest.confirmed_version <= (held.confirmed_version || 0) || !Number.isSafeInteger(latest.version) || latest.version <= held.version) {
    return "確定内容と照合できません。確定版を確認できませんでした。入力は残っています。対象の文書を開き直してください。";
  }
  return "";
}

// Compare a just-confirmed paper with the input left in this editor. The panel only reads and arranges a correction;
// it never saves, copies, confirms, prints or hands over the document by itself.
function documentConfirmedComparison({live, form, editors, removals, save, saveHint, notice, action, readFresh, here, intent, redraw,
  belongs, startCorrection, saving, typingProvision}) {
  let opened = false, version = 0, generation = 0;
  const composing = new Set(), panel = el("div", null, "document-check document-confirmed-compare");
  const holdInput = ({input, node}) => {
    if (node) for (const control of node.querySelectorAll("button, input, select, textarea")) control.disabled = true;
    else if (input.matches("select")) input.disabled = true;
    else if (!composing.has(input)) input.readOnly = true;
  };
  form.addEventListener("compositionstart", event => {
    if ([...editors.values()].some(({input}) => input === event.target)) composing.add(event.target);
  });
  form.addEventListener("compositionend", event => {
    composing.delete(event.target);
    const editor = [...editors.values()].find(({input}) => input === event.target);
    if (opened && editor) holdInput(editor);
  });
  const finish = children => {
    const heading = el("h4", "確定内容との照合", "", {tabIndex: -1});
    panel.replaceChildren(heading, ...children);
    heading.focus();
  };

  return function openComparison(confirmed) {
    if (!form.isConnected) return false;
    if (opened && confirmed?.version <= version) return true;
    if (Number.isSafeInteger(confirmed?.version)) version = confirmed.version;
    generation++;
    opened = true;
    const typing = form.contains(document.activeElement) || panel.contains(document.activeElement);
    save.disabled = true;
    save.hidden = true;
    saveHint.remove();
    if (saving.message.dataset.tone === "draft") saving.message.hidden = true;
    action.controls.hidden = true;
    for (const editor of editors.values()) holdInput(editor);
    const compare = el("button", "確定内容と照合", "button button-primary", {type: "button"});
    compare.onclick = read;
    panel.replaceChildren(
      el("p", "確定内容と照合すると、書き写さずにこの画面で違いを確認できます。", "hc-quiet"),
      el("div", null, "decision-actions", compare));
    notice.replaceChildren(el("p", "書面は確定済みです。確定中に入力した内容は保存されていません。", "hc-caution"));
    if (!panel.parentNode) notice.after(panel);
    if (typing && !composing.size) compare.focus();
    return true;
  };

  function retryComparison(message) {
    const retry = el("button", "確定内容をもう一度読む", "text-button", {type: "button"});
    retry.onclick = read;
    finish([el("p", message, "hc-caution"), retry]);
  }

  async function read() {
    const request = ++generation;
    const allowed = intent(), before = saving.original(), draft = saving.draft();
    const removalFields = removals ? [...(removals.fields?.() ||
      new Set([...editors].filter(([, {input}]) => input.hidden).map(([item]) => item)))] : [];
    const retained = () => request === generation && panel.isConnected && form.isConnected && here();
    const active = () => retained() && allowed() && JSON.stringify(saving.draft()) === JSON.stringify(draft);
    // A cancelled range switch invalidates the read, but the same operator can compare the retained input anew.
    const recover = () => {
      if (retained() && allowed.sameScreen()) retryComparison("照合を中断しました。入力は残っています。もう一度、確定内容を確認してください。");
    };
    if (!active()) return;
    finish([el("p", "確定内容を読み込んでいます…", "hc-quiet", {role: "status"})]);
    try {
      const {record: latest} = await readFresh();
      if (!active()) return recover();
      const problem = documentConfirmedTargetProblem(live.record, latest);
      if (problem) {
        finish([el("p", problem, "hc-caution")]);
        return;
      }
      if (latest.version < version) throw new Error("確定版の更新を確認できませんでした。");
      version = latest.version;
      show(latest, before, draft, removalFields, active, recover);
    } catch (error) {
      if (!active()) return recover();
      retryComparison("確定内容を読み込めませんでした。入力は残っています。");
    }
  }

  function show(latest, before, draft, removalFields, active, recover) {
    const saved = saving.texts(latest.values);
    const edited = saving.shown.filter(([item]) => draft[item] !== before[item]);
    const differences = patientDifferences(before, saved, draft, edited);
    const feedback = el("p", "", "hc-caution", {role: "status", tabIndex: -1});
    const children = [
      el("p", `${documentStage(latest)}とこの画面の未保存入力を比べました。ここで選んでも確定済みの版は変わりません。`, "hc-quiet")];
    // Separate form owners keep same-named radio groups independent across open documents.
    if (differences.choices.length) children.push(el("form", null, "", {onsubmit: event => event.preventDefault()}, differences.node));
    else if (differences.node.children.length) children.push(differences.node);
    else children.push(el("p", removalFields.length ? "文字の内容は同じです。入力した差分はありません。" : "内容は同じです。差分はありません。", "hc-quiet"));
    if (removalFields.length) {
      const names = removalFields.map(item => documentLabel(editors.get(item).entry)).join("、");
      children.push(el("p", `「${names}」の引用を外す指定は訂正へ引き継ぎません。訂正を始めたあと、最新の文書でもう一度確認してください。`, "hc-caution"));
    }
    const correctable = () => canConfirmClinical() && canChange("core.document", latest.status, "correcting");
    if ((differences.node.children.length || removalFields.length) && correctable()) {
      const correct = el("button", "訂正する", "button button-primary", {type: "button"});
      const blocked = () => {
        if (!active() || !correctable()) return "確定版または表示の範囲が変わりました。対象と権限を確認してください。";
        return typingProvision() ? "前の版の提供記録を入力中です。新しい版には引き継げません。提供の入力を元に戻してから訂正してください。" : "";
      };
      correct.onclick = async () => {
        if (correct.disabled) return;
        if (!active()) return recover();
        await beginCorrection(latest, differences, correct, feedback, removalFields, saved, blocked);
        if (!correct.disabled && !active()) recover();
      };
      children.push(el("div", null, "decision-actions", correct));
    } else if (differences.node.children.length) {
      children.push(el("p", "この確定版はこの画面では訂正できません。入力は残っています。権限と担当を確認してください。", "hc-caution"));
    }
    children.push(feedback);
    finish(children);
  }

  async function beginCorrection(latest, differences, correct, feedback, removalFields, saved, blocked) {
    if (!correct.isConnected || !here()) return;
    const problem = blocked();
    if (problem) {
      feedback.textContent = problem;
      feedback.focus();
      return;
    }
    const decided = new Set(differences.choices.filter(({radio}) => radio.checked).map(({radio}) => radio.name));
    if (differences.choices.some(({radio}) => !decided.has(radio.name))) {
      feedback.textContent = "両方で変更した欄は、使う内容を選んでください。";
      feedback.focus();
      return;
    }
    const values = {...differences.values};
    for (const {radio, patch} of differences.choices) if (radio.checked) Object.assign(values, patch);
    for (const item of removalFields) values[item] = saved[item];
    // Keep the old edition's provision form intact until the correction decision has settled.
    const provisions = panel.closest(".document-editor")?.querySelector(".document-provisions");
    const wasInert = provisions?.inert;
    if (provisions) provisions.inert = true;
    let received = false;
    // Keep the displayed choices in sync with the values selected for this correction.
    for (const {radio} of differences.choices) radio.disabled = true;
    correct.disabled = true;
    feedback.textContent = "";
    try {
      await startCorrection(latest, async data => {
        received = true;
        const correcting = data?.record;
        if (!belongs(correcting) || correcting.status !== "correcting" || correcting.version !== latest.version + 1 ||
            correcting.confirmed_version !== latest.confirmed_version) {
          live.preview?.retire();
          action.message.textContent = "訂正の結果を確かめられません。画面を更新してください。";
          return;
        }
        if (blocked()) {
          feedback.textContent = "訂正を開始しました。入力は残っています。文書を開き直して訂正の内容を確認してください。";
          return;
        }
        redraw(correcting, values);
      }, {blocked, progress: provisions ? "訂正を開始しています。完了まで提供の記録は入力できません。" : "訂正を開始しています…",
        fields: [["文書番号", String(latest.document_id)],
        ...(latest.header?.recipient ? [["宛先", documentRecipientText(latest.header.recipient)]] : [])]});
    } finally {
      if (provisions) provisions.inert = wasInert;
      if (correct.isConnected && !received && !action.controls.disabled) {
        for (const {radio} of differences.choices) radio.disabled = false;
        correct.disabled = false;
        if (document.activeElement === document.body) correct.focus({preventScroll: true});
      }
    }
  }
}

// Candidates for the items a model may propose. An item kept off paper is chosen here and saved together; an item with
// an input of its own takes the candidate into that input, and the person saves it. Nothing is chosen in advance.
// A held candidate shows why, and says that it needs comparing. Returns {panel, cancel}, or nothing to show.
function documentCandidates(live, {action, belongs, load, guarded, dirty, unsaved, suggestion, here, intent, editors, sources}) {
  const record = live.record, id = record.document_id;
  const words = {...DOCUMENT_SUGGESTION, ...documentKinds[record.kind]?.suggestion};
  const fields = record.form.filter(entry => entry.method === "llm_candidate" &&
    (entry.paper === "none" || editors.has(entry.item)));
  const qualified = !words.qualification ||
    hc.staff.some(row => row.staff_id === hc.actor && row.qualifications?.includes(words.qualification));
  if (!words.purpose || !fields.length || !EDITABLE_DOCUMENT.includes(record.status) || !qualified) return;
  const button = text => el("button", text, "button", {type: "button"});
  const actor = hc.actor, patient = record.patient_id;
  const status = el("p", "", "hc-quiet", {role: "status"});
  const panel = el("div", null, "hc-field", status);
  const unavailable = `今は${words.label}を作れません。`;
  const alive = () => panel.isConnected && here() && actor === hc.actor;
  const current = () => alive() && live.record.version === record.version;
  const controls = [], citations = [];
  let cancel = () => {};
  if (hc.meta?.ready_inferences?.includes(words.purpose)) cancel = requestControls();
  drawCandidates();
  if (panel.children.length === 1) return;
  action.controls.append(panel);
  return {panel, cancel: () => {
    cancel();
    for (const citation of citations) citation.remove();
  }};

  function requestControls() {
    const cancelRun = token => {
      if (token && hc.actor === actor) hcPost("inference.cancel", {patient, run: token}, {quiet: true}).catch(() => {});
    };
    const problem = state => state === "stale" ? "書面が変わったので、もう一度作ってください。" :
      state === "busy" ? "混み合っています。少し待ってからもう一度お試しください。" :
      state === "daily_limit" ? "本日の回数上限に達しました。" :
      state === "gone" || state === "expired" ? "期限が切れました。もう一度お試しください。" :
      unavailable;
    let generation = 0, activeRun = null, watcher = null;
    const request = button(`${words.label}を作る`);
    const stop = el("button", "やめる", "text-button", {type: "button", hidden: true});
    const finish = () => {
      watcher?.close();
      watcher = null;
      activeRun = null;
      request.disabled = false;
      for (const control of controls) control.disabled = false;
      if (document.activeElement === stop) request.focus();
      stop.hidden = true;
    };
    stop.onclick = () => {
      generation++;
      const token = activeRun;
      finish();
      cancelRun(token);
      status.textContent = `${words.label}の作成をやめました。`;
      request.focus();
    };
    panel.addEventListener("keydown", event => {
      if (event.key !== "Escape" || event.isComposing || event.defaultPrevented || stop.hidden) return;
      event.preventDefault();
      stop.onclick();
    });
    request.onclick = async () => {
      if (request.disabled || live.saving || live.operating) return;
      if (!current()) {if (alive()) status.textContent = "書面が変わったので、もう一度作ってください。"; return;}
      if (dirty()) {status.textContent = unsaved; return;}
      const gen = ++generation;
      const inScope = intent();
      const stillWaiting = () => {
        if (gen !== generation) return false;
        if (!alive() || !inScope()) {
          if (alive()) status.textContent = "表示する患者や範囲が変わったため、操作を止めました。";
          return false;
        }
        if (live.record.version !== record.version || dirty()) {
          status.textContent = "書面が変わったので、もう一度作ってください。";
          return false;
        }
        return true;
      };
      stop.hidden = false;
      // A disabled button drops the keyboard's place, and Escape then no longer reaches this panel.
      if (document.activeElement === request) stop.focus();
      request.disabled = true;
      for (const control of controls) control.disabled = true;
      status.textContent = words.waiting;
      try {
        const job = await hcPost("document.suggest", {id}, {quiet: true});
        if (!stillWaiting()) {cancelRun(job?.run); return;}
        if (job.state !== "running" || !job.run) {status.textContent = problem(job.state); return;}
        activeRun = job.run;
        watcher = documentSuggestionReader(panel, () => gen === generation && current() && inScope() && !dirty());
        const reader = watcher;
        // An aborted read also counts. Hiding the editor must not reset the limit or resubmit the job.
        let attempts = 0;
        const poll = signal => {
          if (attempts >= 110) return null;
          attempts++;
          return api("hc/inference-run", {patient, actor, run: job.run}, {signal});
        };
        while (true) {
          const result = await reader.read(poll);
          if (gen !== generation) return;
          if (!stillWaiting()) {cancelRun(job.run); return;}
          if (!result) break;
          if (result.state === "done" && job.request === result.request && result.run === job.run) {
            activeRun = null;
            return load({focus: "heading", suggestion: result.value});
          }
          if (result.state !== "running") {status.textContent = problem(result.state); return;}
          await new Promise(resolve => setTimeout(resolve, 2000));
        }
        cancelRun(job.run);
        status.textContent = unavailable;
      } catch (error) {
        if (gen === generation) {
          cancelRun(activeRun);
          if (stillWaiting()) status.textContent = documentProblem(error);
        }
      } finally {
        if (gen === generation) finish();
      }
    };
    panel.append(request, stop);
    return () => {
      if (!activeRun) return;
      generation++;
      cancelRun(activeRun);
      finish();
    };
  }

  function drawCandidates() {
    const source = suggestion?.document;
    const matched = belongs(source) && source.kind === record.kind && source.version === record.version &&
      source.digest === record.digest;
    const failed = matched && ["unavailable", "invalid"].includes(suggestion.candidate_state);
    const usable = matched && !failed && !record.problems?.length && !record.changed?.length && record.changed !== null;
    const proposed = usable ? suggestion.candidates || {} : {}, held = usable ? suggestion.held || {} : {};
    const refused = usable ? Object.keys(suggestion.dropped || {}).length : 0;
    if (failed) status.textContent = unavailable;
    else if (usable) {
      status.textContent = (fields.some(({item}) => item in proposed || item in held) ? words.choose : `${words.label}はありません。`) +
        (refused ? `確かめられない${words.label} ${refused}件は出していません。` : "");
    } else if (suggestion) status.textContent = `文書が変わりました。${words.label}を作り直してください。`;
    const choices = [];
    for (const entry of fields) {
      const key = entry.item;
      const dropped = usable && Object.hasOwn(suggestion.dropped || {}, key);
      const waiting = !dropped && held[key], value = dropped ? null : waiting ? waiting.value : proposed[key];
      const saved = !documentBlank(record.values[key]), offered = !documentBlank(value);
      const kept = entry.paper === "none";
      if (!offered && !(kept && saved)) continue;
      const name = documentLabel(entry);
      const shown = offered ? [el("span", "未採用", "hc-quiet"), el("span", documentValueText(entry, value), "document-value")] : [];
      const cited = sources.get(key);
      if (offered && waiting) {
        const reason = DOCUMENT_HELD_REASONS[waiting.reason] || "元の記録と照合しきれませんでした。";
        const original = suggestion.held_sources?.[key];
        const compared = () => typeof original === "string" && original.trim() ?
          [el("span", "照合した原文", "hc-quiet"), el("span", original, "document-value")] : [];
        shown.push(el("span", reason, "hc-caution"), ...compared());
        if (cited) {
          const citation = el("div", null, "", el("p", "未採用の候補　" + documentValueText(entry, value), "document-value"),
            el("p", reason, "hc-caution"), ...compared());
          cited.item.append(citation);
          citations.push(citation);
        }
      }
      // Outside the label: a control inside it would also move the focus to the choice.
      const compare = offered && waiting && cited ? [documentSourceLink(cited)] : [];
      if (kept) {
        const select = el("select", null, "", {name: key}, el("option", "変更しない", "", {value: ""}));
        if (offered) select.append(el("option", waiting ? "原文と見比べて採用する" : `${words.label}を採用する`, "", {value: "shorten"}));
        if (saved) select.append(el("option", words.clear, "", {value: "full"}));
        panel.append(el("label", null, "hc-field", el("span", name), ...shown, select), ...compare);
        controls.push(select);
        choices.push({key, value, select});
      } else {
        const copy = button(waiting ? "原文と見比べて入力欄に写す" : "入力欄に写す");
        copy.setAttribute("aria-label", `${name}：${copy.textContent}`);
        copy.onclick = () => copyCandidate(entry, value);
        panel.append(el("div", null, "hc-field", el("span", name), ...shown), ...compare, copy);
        controls.push(copy);
      }
    }
    if (!choices.length) return;
    const apply = button("選択をまとめて保存");
    controls.push(apply);
    apply.onclick = guarded(async () => {
      if (!current() || dirty()) {status.textContent = unsaved; return;}
      panel.inert = true;
      try {await saveChoices(apply, choices);}
      catch (error) {if (current() && !live.onError(error)) status.textContent = documentProblem(error);}
      finally {panel.inert = false;}
    });
    panel.append(apply);
  }

  // The input keeps what the person typed: a text that is not the saved one is never replaced.
  function copyCandidate(entry, value) {
    if (live.saving || live.operating || !current()) return;
    const {input, sync} = editors.get(entry.item);
    const text = documentControlText(entry, value);
    if (input.value.trim() && ![text, documentControlText(entry, record.values[entry.item])].includes(input.value)) {
      status.textContent = `「${documentLabel(entry)}」に入力した文があります。消してから写してください。`;
      return;
    }
    input.value = text;
    sync?.();
    input.dispatchEvent(new Event("input", {bubbles: true}));
    status.textContent = `「${documentLabel(entry)}」に写しました。確かめてから「変更を保存」を押してください。`;
    input.focus();
  }

  async function saveChoices(apply, choices) {
    if (apply.disabled) return;
    const values = {};
    for (const {key, value, select} of choices) {
      if (select.value === "shorten" && !documentBlank(value)) values[key] = value;
      if (select.value === "full" && !documentBlank(record.values[key])) values[key] = "";
    }
    if (!Object.keys(values).length) {status.textContent = "変更する欄を選んでください。"; return;}
    const allowed = intent();
    if (!allowed() || !canDraftClinical()) {status.textContent = WRITE_GUARD_MOVED; return;}
    const ready = () => current() && allowed() && canDraftClinical();
    status.textContent = "選択を保存しています…";
    panel.setAttribute("aria-busy", "true");
    trackEditor(panel, true, "文書の候補の保存");
    try {
      await hcPost("document.save", {id, expected_version: record.version, values}, {quiet: true,
        verify: ({record: saved}) => belongs(saved) && saved.version > record.version});
      live.preview?.retire();
      if (!await editorCanContinue(panel) || !ready()) {
        if (panel.isConnected) {
          apply.disabled = true;
          status.textContent = "表示が切り替わったため、下書きの作り直しを止めました。文書を開き直して確認してください。";
        }
        return;
      }
      try {await hcPost("document.generate", {id}, {quiet: true});}
      catch {if (ready()) showNotice("選択を保存しました。下書きを作り直してください。", "warn");}
      if (await editorCanContinue(panel) && ready()) await load({focus: "heading"});
    } finally {
      trackEditor(panel, false);
      panel.removeAttribute("aria-busy");
    }
  }
}

// Confirm, correct, stop correcting, withdraw and make the draft again. One main button per state. Each reads the
// version it sends from `live` at the moment it is pressed, so a comparison that moved the draft on is honoured.
// Returns what the form calls when its unsaved state changes.
function documentOperations(live, {action, readFresh, belongs, load, onDetached, markMissing, hold, dirty, suggestion, here, intent,
  editors, sources, recovery}) {
  if (!canDraftClinical()) return {};
  const record = live.record;
  const button = (text, primary = false) => el("button", text, primary ? "button button-primary" : "button", {type: "button"});
  const id = record.document_id;
  const patient = record.header?.patient?.name || `患者 ${record.patient_id}`;
  const errors = {failure: documentProblem, onDenied: live.onError};
  const unsaved = "先に「変更を保存」を押してください。確定と作り直しは保存した内容で行います。";
  const waitForSave = el("p", "", "hc-quiet");
  const controls = [];
  // From the press to the end of the answer the form is held; a save in progress keeps the operations waiting.
  // What must wait for the release, such as moving the focus into the form, runs once the form is released.
  let afterHold = null;
  // Each operation checks, from the press to the answer, that this patient is still shown and in range (as printing
  // and provisions do). The input stays on screen when it is not; nothing is sent.
  // recordActions keeps a receipt for the list after an explicitly closed editor.
  const scope = () => ({guard: documentIntent(record.patient_id), pending: `文書 ${id} の操作`, onDetached});
  const guarded = start => () => {
    if (live.saving || live.operating) return;
    const active = intent();
    hold(true);
    return Promise.resolve(start()).finally(() => {
      hold(false);
      if (action.box.isConnected && action.controls.disabled) live.preview?.retire();
      const next = afterHold;
      afterHold = null;
      if (active()) next?.();
    });
  };
  const proposals = documentCandidates(live, {action, belongs, load, guarded, dirty, unsaved, suggestion, here, intent, editors, sources});
  function retireReview(resetAll = true) {
    recovery?.box.remove();
    proposals?.cancel();
    proposals?.panel.remove();
    if (resetAll) for (const source of sources.values()) source.reset?.();
  }
  const generate = button(record.generated ? "下書きを作り直す" : "記録から下書きを作る", !record.generated);
  generate.onclick = guarded(() => action.submit(() => dirty() ? {notice: unsaved} : {op: "document.generate", body: {id},
    review: {title: generate.textContent, fields: [["患者", patient]],
      description: "記録から作る欄を、今の記録から作り直します。人が書いた欄はそのまま残ります。", accept: generate.textContent},
    progress: "下書きを作っています…", ...errors,
    onResult: async data => {
      if (!belongs(data?.document)) {
        live.preview?.retire();
        action.message.textContent = "作成の結果を確かめられません。画面を更新してください。";
        return;
      }
      await load({focus: "heading"});
    }}, scope()));
  const confirm = button("確定する", record.generated);
  const requirement = documentKinds[record.kind]?.confirmation;
  const mayConfirm = () => canConfirmClinical() && (!requirement || requirement.allowed());
  const blocked = () => {
    if (!mayConfirm()) return "文書を確定する権限が変わりました。確定していません。";
    if (dirty()) return unsaved;
    if (live.unmade) return live.unmade;
    return documentConfirmationBlock(id);
  };
  // Each 確定 reads the document again and shows all of it as the paper will: the review is for this version only.
  confirm.onclick = guarded(() => action.submit(async () => {
    const waiting = blocked();
    if (waiting) return {notice: waiting};
    const active = intent();
    const {record: fresh} = await readFresh();
    if (!active.sameScreen()) return {notice: WRITE_GUARD_MOVED};
    const changed = active() ? blocked() : WRITE_GUARD_MOVED;
    // Source rows may change without a save to this document or a change to its content digest.
    if (!changed && belongs(fresh)) {
      const check = documentEvidenceCheck(fresh);
      for (const source of sources.values()) source.invalidate?.(check);
    }
    const replaced = !belongs(fresh) || fresh.version !== live.record.version || fresh.digest !== live.record.digest ||
      fresh.generated !== live.record.generated || fresh.status !== live.record.status;
    if (replaced || JSON.stringify(fresh.changed) !== JSON.stringify(live.record.changed) ||
        JSON.stringify(fresh.problems || []) !== JSON.stringify(live.record.problems || []) ||
        (recovery && !recovery.matches(fresh))) {
      live.preview?.retire();
      if (changed) return {notice: changed};
      retireReview(replaced);
      const problem = !replaced && ["link_changed", "unlinked_recipient"].find(code => fresh.problems?.includes(code));
      if (problem) return {notice: DOCUMENT_PROBLEMS[problem], stale: true};
      return {notice: "表示の後に文書が変わりました。表示を更新してから確定してください。", stale: true};
    }
    if (changed) return {notice: changed};
    if (fresh.missing?.length) {
      if (recovery?.applies(fresh.missing)) {
        afterHold = recovery.focus;
        return {notice: recovery.reason};
      }
      // The form is held until this answer ends; the summary takes the focus once it is released.
      afterHold = () => markMissing(fresh.missing);
      return {notice: DOCUMENT_PROBLEMS.document_incomplete};
    }
    const recipient = fresh.header?.recipient;
    const {body, controls} = documentConfirmation(fresh);
    return {op: "document.confirm", body,
      review: {title: "この内容で確定しますか", fields: [["患者", patient], ["文書", documentTitle(fresh)],
        ...(recipient ? [["宛先", documentRecipientText(recipient)]] : [])],
      controls,
      description: "確定した版は変えられません。直すときは「訂正する」で次の版を作ります。", accept: "確定する"},
      progress: "確定しています…", ...errors, blocked, hold: () => holdDocumentConfirmations([fresh]),
      onResult: async data => {
        if (!belongs(data?.record) || data.record.status !== "confirmed") {
          action.message.textContent = "確定の結果を確かめられません。確定し直さず、画面を更新してください。";
          action.controls.disabled = true;
          return;
        }
        showNotice("文書を確定しました。", "done");
        refreshDocumentConfirmation(data.record, action.box);
        await load({focus: "heading"});
      }};
  }, scope()));
  const correct = button("訂正する");
  const startCorrection = (target, onResult = () => load({focus: "heading"}), {blocked, progress, fields = []} = {}) => guarded(() => action.submit({op: "document.correct",
    body: reason => ({id, expected_version: target.version, reason}),
    review: {title: "訂正を始めますか", fields: [["患者", target.header?.patient?.name || patient], ["文書", documentStage(target)], ...fields],
      description: "確定した版は残り、訂正の内容は次の版として確定します。", accept: "訂正を始める",
      reason: {label: "訂正の理由", limit: 200}},
    ...errors, blocked, progress, onResult}, scope()))();
  correct.onclick = () => startCorrection(live.record);
  const cancel = button("訂正をやめる");
  cancel.onclick = guarded(() => action.submit({op: "document.correct-cancel", body: {id, expected_version: live.record.version},
    review: {title: "訂正をやめますか", fields: [["患者", patient]],
      description: "訂正の入力を捨てて、確定した版に戻します。", accept: "訂正をやめる"},
    ...errors, onResult: () => load({focus: "heading"})}, scope()));
  const discard = button("取り下げる");
  discard.onclick = guarded(() => action.submit({op: "document.discard", body: {id, expected_version: live.record.version},
    review: {title: "この下書きを取り下げますか", fields: [["患者", patient]],
      description: "取り下げた下書きは元に戻せません。内容は記録に残ります。", accept: "取り下げる"},
    ...errors, onResult: () => load({focus: "heading"})}, scope()));

  const movable = to => canChange("core.document", record.status, to);
  if (EDITABLE_DOCUMENT.includes(record.status)) {
    const showConfirm = mayConfirm() && movable("confirmed");
    if (canConfirmClinical() && !mayConfirm()) controls.push(el("p", requirement.note, "hc-quiet"));
    controls.push(generate);
    if (showConfirm) {
      if (record.generated || record.status === "correcting") controls.unshift(confirm);
      else controls.push(confirm);
    }
    if (record.status === "draft") controls.push(...(movable("discarded") ? [discard] : []));
    else if (canConfirmClinical()) controls.push(cancel);
  } else if (record.status === "confirmed" && canConfirmClinical() && movable("correcting")) controls.push(correct);
  // Confirming and making the draft again read the stored draft. Unsaved input must be saved first.
  const sync = blocked => {
    // A comparison can move the draft to a newer version without redrawing the editor.
    if (live.record.version !== record.version) retireReview();
    for (const control of [confirm, generate]) control.disabled = blocked;
    waitForSave.textContent = blocked ? unsaved : "";
  };
  sync(false);
  action.controls.append(...controls, waitForSave);
  return {onDirty: sync, retireReview, startCorrection};
}
