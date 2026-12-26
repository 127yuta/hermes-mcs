"use strict";
// A patient's documents (api/hc/documents): one list for every profession, each opened in the shared editor.
// The list never makes a document by itself. A profession offers a kind by registering documentKinds[kind].open.

// Existing documents stay readable even when the server stops offering this kind for creation.
// done(documentId) opens the result when the maker closes. Its editors can signal earlier changes via onChanged.
function documentOpener(kind) {
  const open = documentKinds[kind]?.open;
  return hc.meta?.documents?.[kind] && hc.meta.open_documents?.includes(kind) && typeof open === "function" ? open : null;
}
// A kind is made from a visit or for a period only when it is about one. An older server names no subjects.
function documentFits(kind, visitId, period) {
  const subjects = hc.meta?.document_subjects?.[kind];
  return !subjects || ((visitId == null || subjects.includes("encounter")) && (!period || subjects.includes("period")));
}
const documentsEnabled = () => Object.keys(hc.meta?.documents || {}).length > 0;

// The recipient as the office names it. The list carries only the numbers; names come from the organization register.
function documentRowRecipient(row, organizations) {
  const recipient = row.recipient;
  if (!recipient) return "";
  const relation = organizations?.relations?.[recipient.relation] || "";
  const found = organizations?.items?.find(item => item.organization_id === recipient.organization_id);
  const name = found?.name || `事業所ID ${recipient.organization_id}`;
  return `宛先　${name}${relation ? `（${relation}）` : ""}`;
}
function documentRowText(row, organizations) {
  return [documentStage(row), documentRowRecipient(row, organizations), ...documentRowTarget(row),
    `更新　${postTime(row.updated_at)}`, `文書 ${row.document_id}`].filter(Boolean).join(" ・ ");
}

// The kinds this operator can start here: one 「＋ …を作る」 each, with the limits the profession states.
// The server alone decides whether a period (its first and last day) is a valid one.
function documentMakers(patientId, {visitId, period}, made, onChanged) {
  const box = el("div", null, "document-makers");
  for (const kind of Object.keys(hc.meta?.documents || {})) {
    const open = documentOpener(kind);
    if (!open || !documentFits(kind, visitId, period)) continue;
    if (!canDraftClinical()) return el("p", canWriteNonclinical() ?
      "下書きを作るには、常駐モードでログインしてください。" : "閲覧のみです。作成済みの文書を確認できます。", "hc-quiet");
    const add = adder(`＋ ${documentTitle({kind})}を作る`, () => open({patientId, visitId, ...(period ? {period} : {}), onChanged, done: documentId => {
      add.close();
      made(documentId);
    }}));
    const note = documentKinds[kind].note;
    box.append(add.button, ...(note ? [el("p", note, "hc-quiet")] : []), add.area);
  }
  return box.childElementCount ? box : null;
}

// The list of one patient, or only of one visit (visitId) or one period ([first day, last day]). Opening a row draws the editor under the list;
// answers that arrive after the patient changed, or after a newer read, are dropped. A profession that shows some of the
// same documents beside the list names them (covered), so printing them together is not offered twice, and hears what
// was made or changed here (onChanged). Returns {node, refresh}.
function patientDocuments(patientId, {visitId = null, period = null, read = api, covered = () => false, onChanged = null} = {}) {
  const box = el("div", null, "patient-documents");
  const status = el("p", null, "hc-quiet", {role: "status"});
  const list = el("ul", null, "document-list"), detail = el("div", null, "document-detail");
  const bundle = el("div", null, "document-bundle");
  const owner = {generation: 0}, reads = sectionRuntime(owner, "generation");
  const empty = `この${visitId ? "訪問" : period ? "期間" : "患者"}の文書はまだありません。`;
  const about = item => (visitId == null || item.visit_id === visitId) &&
    (!period || JSON.stringify(item.period) === JSON.stringify(period));
  const pendingConfirmations = new Map();
  let shown = null, selection = 0;
  const valid = () => box.isConnected && hc.patient === patientId;
  const toggle = id => list.querySelector(`button[data-document="${id}"]`);
  function open(documentId, button) {
    const intent = ++selection;
    leaveEditors(detail, () => {
      const previous = shown, closing = previous === documentId;
      shown = closing ? null : documentId;
      if (previous) toggle(previous)?.syncExpanded();
      if (shown) toggle(shown)?.syncExpanded();
      // A save or an operation in the editor reads the list again, so its stage and the bundle follow.
      detail.dataset.editingDocument = closing ? "" : String(documentId);
      if (closing) {
        detail.replaceChildren();
        button?.focus();
        return;
      }
      const back = el("button", `文書 ${documentId} の行に戻る`, "text-button", {type: "button", onclick: () =>
        focusRegisterSection(box, toggle(documentId) || list)});
      detail.replaceChildren(back, documentEditor(documentId, {patientId, onChanged: moved}));
      if (button) focusRegisterSection(box, detail);
    }, {current: () => intent === selection && valid() && Boolean(toggle(documentId))}).catch(fail);
  }
  function row(item, organizations) {
    const button = el("button", null, "text-button", {type: "button", "data-document": String(item.document_id)});
    button.syncExpanded = () => {
      const expanded = item.document_id === shown;
      button.textContent = expanded ? "閉じる" : "開く";
      button.setAttribute("aria-expanded", String(expanded));
      button.setAttribute("aria-label", `${documentTitle(item)}（文書 ${item.document_id}）を${button.textContent}`);
    };
    button.syncExpanded();
    button.onclick = () => open(item.document_id, button);
    const tone = EDITABLE_DOCUMENT.includes(item.status) ? "hc-caution" : "hc-quiet";
    const summary = el("div", null, "", el("h4", documentTitle(item)), el("p", documentRowText(item, organizations), tone));
    summary.openDocument = () => {if (shown !== item.document_id) open(item.document_id, button);};
    return el("li", null, "document-row", {"data-document-id": String(item.document_id)},
      registerRecord(summary, item, "document_id"), button);
  }
  async function refresh(created = null, uncertain = null) {
    const intent = selection;
    const scope = careScopeGuard();
    if (uncertain != null) pendingConfirmations.set(uncertain, scope);
    const {current, signal} = reads.begin(() => valid() && scope() && scopeAllowsPatient(patientId));
    status.textContent = "文書を読み込んでいます…";
    let rows, organizations;
    try {
      const [answer, register] = await Promise.all([read("hc/documents", {patient_id: patientId}, {signal}),
        read("hc/organizations", {picker: "1"}, {signal}).catch(() => null)]);
      if (!current()) return;
      if (!Array.isArray(answer?.documents) || answer.documents.some(item => item.patient_id !== patientId)) {
        throw new Error("患者と文書を照合できませんでした。");
      }
      rows = answer.documents.filter(about);
      organizations = register;
    } catch (error) {
      if (!current()) return;
      status.textContent = "";
      list.replaceChildren(el("li", null, "", readProblem("文書の一覧を読み込めませんでした。", error, () => refresh())));
      return;
    }
    status.textContent = rows.length ? `${rows.length}件` : "";
    // Two or more confirmed documents print together, one output record each (up to 30, the route's limit).
    const printable = rows.filter(item => item.confirmed_version > 0 && ["confirmed", "correcting"].includes(item.status));
    bundle.replaceChildren(...(canWriteNonclinical() && printable.length >= 2 && printable.length <= 30 && !printable.every(covered) ?
      [documentBundlePrint(printable, {load: () => refresh()})] : []));
    // The reader may have returned to a different row while a save was refreshing this list.
    const selected = list.contains(document.activeElement) && document.activeElement.closest(".document-row")?.dataset.documentId;
    list.replaceChildren(...(rows.length ? rows.map(item => row(item, organizations)) : [el("li", empty, "hc-quiet")]));
    if (selected) toggle(selected)?.focus({preventScroll: true});
    // The sender closed before its receipt was lost. Only this patient's fresh list can establish confirmation.
    // Failed or superseded reads must leave this check to the next successful list read.
    if (pendingConfirmations.size) {
      for (const item of rows) {
        if (item.status === "confirmed" && pendingConfirmations.get(item.document_id)?.()) {
          refreshDocumentConfirmation(item);
        }
      }
      pendingConfirmations.clear();
    }
    if (shown != null && !rows.some(item => item.document_id === shown) && !hasEditors(detail)) {
      shown = null;
      detail.dataset.editingDocument = "";
      detail.replaceChildren();
    }
    if (created != null && selection === intent && shown !== created && rows.some(item => item.document_id === created)) {
      open(created);
    }
  }
  const moved = update => {
    if (!valid() || !scopeAllowsPatient(patientId)) return;
    onChanged?.(update);
    return refresh(null, update?.uncertain ? update.documentId : null);
  };
  const made = documentId => {onChanged?.(); return refresh(documentId);};
  const makers = documentMakers(patientId, {visitId, period}, made, moved);
  box.append(...(makers ? [makers] : []), status, bundle, list, detail);
  const ready = refresh();
  return {node: box, refresh, ready};
}
// The patient sheet's card. Shown only while some enabled profession declares a document kind.
function patientDocumentsCard(patientId) {
  const part = patientDocuments(patientId);
  const section = registerCard("作成した文書", [part.node], part.ready);
  section.dataset.registerSection = "documents";
  return section;
}
