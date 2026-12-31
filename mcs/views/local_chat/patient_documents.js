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
  // Older visit makers predate subjects. Never infer that a period is supported.
  if (subjects == null) return !period;
  return Array.isArray(subjects) && (visitId == null || subjects.includes("encounter")) && (!period || subjects.includes("period"));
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
  const previous = row.status === "correcting" && row.confirmed_version > 0 ? `前の確定 第${row.confirmed_version}版` : "";
  return [documentStage(row), previous, documentRowRecipient(row, organizations), ...documentRowTarget(row),
    `更新　${postTime(row.updated_at)}`, `文書 ${row.document_id}`].filter(Boolean).join(" ・ ");
}

// The kinds this operator can start here: one 「＋ …を作る」 each, with the limits the profession states.
// The server alone decides whether a period (its first and last day) is a valid one.
function documentMakers(patientId, {visitId, period, group}, made, onChanged) {
  const box = el("div", null, "document-makers");
  let warned = false;
  for (const kind of Object.keys(hc.meta?.documents || {})) {
    const workspace = documentKinds[kind]?.workspace;
    if (workspace && documentFits(kind, visitId, period)) {
      // A profession with a dedicated page owns the entire interaction, including saved drafts.
      const current = careRangeGuard();
      box.append(el("button", workspace.label, "button", {type: "button", onclick: () =>
        box.isConnected && current() && hc.patient === patientId && scopeAllowsPatient(patientId) &&
          workspace.open(patientId, visitId)}));
      continue;
    }
    const open = documentOpener(kind);
    if (!open || !documentFits(kind, visitId, period)) continue;
    if (!canDraftClinical()) {
      if (!warned) box.append(el("p", canWriteNonclinical() ?
        "下書きを作るには、常駐モードでログインしてください。" : "閲覧のみです。作成済みの文書を確認できます。", "hc-quiet"));
      warned = true;
      continue;
    }
    const add = adder(`＋ ${documentTitle({kind})}を作る`, () => {
      const allowed = documentIntent(patientId);
      const valid = () => allowed() && canDraftClinical() && documentOpener(kind) === open && documentFits(kind, visitId, period);
      if (!valid()) return el("p", "作成できる文書を確認するため、画面を更新してください。", "hc-caution");
      const target = {patientId, visitId};
      if (period) target.period = period;
      if (group?.kind === kind) target.grouped = true;
      const maker = open({...target, onChanged, done: documentId => {
        if (!valid() || !maker.isConnected || !add.area.contains(maker)) return;
        add.close();
        made(documentId, kind);
      }});
      return maker;
    }, false, "作成画面を閉じる");
    const note = documentKinds[kind].note;
    box.append(add.button, ...(note ? [el("p", note, "hc-quiet")] : []), add.area);
  }
  return box.childElementCount ? box : null;
}

// The list of one patient, or only of one visit (visitId) or one period ([first day, last day]). Opening a row draws the editor under the list;
// answers that arrive after the patient changed, or after a newer read, are dropped. A profession that shows some of the
// same documents beside the list supplies its controls (group), so printing them together is not offered twice, and hears what
// was made or changed here (onChanged). Returns {node, refresh}.
function patientDocuments(patientId, {visitId = null, period = null, read = api, group = null, workspace = null,
    covered = item => group?.kind === item.kind, onChanged = null} = {}) {
  const box = el("div", null, "patient-documents");
  const status = el("p", null, "hc-quiet", {role: "status"});
  const problem = el("div");
  const list = el("ul", null, "document-list"), detail = el("div", null, "document-detail");
  const bundle = el("div", null, "document-bundle");
  const owner = {generation: 0}, reads = sectionRuntime(owner, "generation");
  const empty = `この${visitId ? "訪問" : period ? "期間" : "患者"}の文書はまだありません。`;
  const about = item => (!workspace || item.kind === workspace.kind) &&
    (visitId == null || item.visit_id === visitId) &&
    (!period || JSON.stringify(item.period) === JSON.stringify(period));
  const pendingConfirmations = new Map(), printing = {open: false, picked: new Map()};
  let printScope = null;
  let shown = null, selection = 0, choosing = false;
  const valid = () => box.isConnected && hc.patient === patientId && scopeAllowsPatient(patientId);
  const denied = (error, reading = true) => {
    if (!valid() || !(reading ? patientReadDenied(error) : patientScopeDenied(error))) return false;
    reads.cancel();
    if (workspace?.denied) workspace.denied(error);
    else if (hc.page?.contains(box)) invalidatePatient();
    else box.replaceChildren(readProblem("表示範囲を確認し、一覧から患者を選び直してください。"));
    return true;
  };
  const toggle = id => list.querySelector(`button[data-document="${id}"]`);
  function open(item, button, origin = null, workReview = null) {
    const documentId = item.document_id;
    if (choosing || scopeLeavePending(box) || !valid() || (button && button !== toggle(documentId))) return;
    const destination = documentKinds[item.kind]?.workspace;
    if (!workspace && destination) return destination.open(patientId, item.visit_id, item, origin);
    // A delayed jump must not stack another discard question over an existing leave decision.
    choosing = hasEditors(detail);
    const intent = ++selection, allowed = documentIntent(patientId);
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
      const links = [back];
      if (typeof origin?.current === "function" && origin.current()) {
        const returnToList = el("button", origin.label, "text-button", {type: "button"});
        returnToList.onclick = () => {
          if (choosing || scopeLeavePending(box)) return;
          if (!origin.current()) {
            returnToList.disabled = true;
            returnToList.textContent = "表示範囲が変わりました。報告の一覧を開き直してください。";
            return;
          }
          return leaveEditors(hc.page, origin.open, {
            current: () => returnToList.isConnected && valid() && origin.current()}).catch(fail);
        };
        links.push(returnToList);
      }
      detail.replaceChildren(...links, documentEditor(documentId, {patientId, onChanged: moved, onDenied: denied,
        selection: () => selection, workReview, ...documentTarget(item)}));
      if (button) focusRegisterSection(box, detail);
    }, {current: () => intent === selection && valid() && allowed() &&
      (button ? toggle(documentId) === button : Boolean(toggle(documentId)))}).catch(fail).finally(() => {
        if (intent === selection) choosing = false;
      });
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
    button.onclick = () => open(item, button);
    const tone = EDITABLE_DOCUMENT.includes(item.status) ? "hc-caution" : "hc-quiet";
    const summary = el("div", null, "", el("h4", documentTitle(item)), el("p", documentRowText(item, organizations), tone));
    summary.matchesWorkTarget = target => target.patient === patientId && Number.isSafeInteger(target.visit) &&
      (target.schemaVersion === undefined || target.schemaVersion === item.schema_version) &&
      (target.created == null || target.created === item.visit_created_at) &&
      Number.isSafeInteger(target.organization) && Boolean(target.relation) && target.visit === item.visit_id &&
      target.documentKind === item.kind && target.organization === item.recipient?.organization_id &&
      target.contact === item.recipient?.contact_id && target.relation === item.recipient?.relation;
    summary.openDocument = target => {
      const review = target && (target.documentVersion != null || target.confirmedVersion != null ||
        target.documentReviewReason || target.documentStatus || target.listedProvidedOn) ? {
        documentVersion: Number.isSafeInteger(target.documentVersion) && target.documentVersion > 0 ? target.documentVersion : null,
        confirmedVersion: Number.isSafeInteger(target.confirmedVersion) && target.confirmedVersion > 0 ? target.confirmedVersion : null,
        status: target.documentStatus || null,
        reason: target.documentReviewReason || "",
        providedOn: target.listedProvidedOn || null,
        provisionEvents: target.provisionEvents,
      } : null;
      if (shown !== item.document_id) open(item, button, target?.back, review);
      else if (review) detail.querySelector(".document-editor")?.refreshWorklistReview?.(review);
    };
    return el("li", null, "document-row", {"data-document-id": String(item.document_id)},
      registerRecord(summary, item, "document_id"), button);
  }
  // Only the print controls wait. The list and provision editor can still reflect a sibling save immediately.
  function updateBundle(draw) {
    if (printing.pending?.current()) printing.pending.redraw = draw;
    else {
      printing.pending = null;
      draw();
    }
  }
  function drawBundle(rows, organizations, range) {
    // Two or more confirmed documents print together, one output record each.
    const printable = rows.filter(item => item.confirmed_version > 0 && item.status === "confirmed");
    const offered = canWriteNonclinical() && printable.length >= 2 && !printable.every(covered);
    if (!offered || !printScope?.()) Object.assign(printing, {open: false, picked: new Map()});
    const {actor} = hc;
    printScope = () => range() && (!actor || actor === hc.actor);
    const active = document.activeElement, held = bundle.contains(active), checked = active?.dataset?.printDocument;
    bundle.replaceChildren(...(offered ? [documentPrintChoice(printable, printing, {load: () => refresh(), onReadError: denied,
      describe: item => [documentTitle(item), documentRowText(item, organizations)]})] : []));
    // Never leave the focus on the button that would drop the choice.
    if (held) (checked && bundle.querySelector(`input[data-print-document="${checked}"]`) ||
      printing.open && bundle.querySelector('p[data-print-count="1"]') || bundle.querySelector("button"))?.focus({preventScroll: true});
  }
  async function refresh(created = null, uncertain = null, kind = null) {
    const intent = selection;
    const scope = careScopeGuard(), requested = documentIntent(patientId);
    if (uncertain != null) pendingConfirmations.set(uncertain, scope);
    const range = careRangeGuard();
    const {current, signal} = reads.begin(() => valid() && range());
    status.textContent = "文書を読み込んでいます…";
    problem.replaceChildren();
    let rows, organizations;
    try {
      const [answer, register] = await Promise.all([read("hc/documents", {patient_id: patientId}, {signal}),
        read("hc/organizations", {picker: "1"}, {signal}).catch(error => {
          if (patientScopeDenied(error)) throw error;
          return null;
        })]);
      if (!current()) return;
      if (!requested()) throw new Error("表示の切り替え中に取得したため、もう一度お試しください。");
      if (!Array.isArray(answer?.documents) || answer.documents.some(item => !Number.isSafeInteger(item?.document_id) ||
          item.document_id < 1 || item.patient_id !== patientId) ||
          new Set(answer.documents.map(item => item.document_id)).size !== answer.documents.length) {
        throw new Error("患者と文書を照合できませんでした。");
      }
      rows = answer.documents.filter(about);
      organizations = register;
    } catch (error) {
      if (!current()) return;
      status.textContent = "";
      if (scope() && denied(error)) return;
      updateBundle(() => bundle.replaceChildren());
      // A failed refresh must not unmount a provision form or its leave guard. A new operator
      // may retry, but neither the old response nor its error details belong to that operator.
      const message = scope() ? "文書の一覧を読み込めませんでした。" : "操作者が変わりました。文書の一覧を更新してください。";
      problem.append(readProblem(message, scope() ? error : null, () => refresh()));
      if (!workspace) list.replaceChildren();
      else if (!list.childElementCount && scope()) list.replaceChildren(...workspace.entries([], false));
      return;
    }
    status.textContent = !workspace && rows.length ? `${rows.length}件` : "";
    updateBundle(() => {if (current() && requested()) drawBundle(rows, organizations, range);});
    // The reader may have returned to a different row while a save was refreshing this list.
    const selected = list.contains(document.activeElement) && document.activeElement.closest(".document-row")?.dataset.documentId;
    const entries = rows.map(item => row(item, organizations));
    list.replaceChildren(...(workspace ? workspace.entries(rows.map((item, i) => ({item, node: entries[i]})), true) :
      entries.length ? entries : [el("li", empty, "hc-quiet")]));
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
    if (created != null && selection === intent && shown !== created) {
      const item = rows.find(row => row.document_id === created && row.kind === kind);
      if (item) open(item);
    }
  }
  const moved = update => {
    if (!valid() || !scopeAllowsPatient(patientId)) return;
    onChanged?.(update);
    return refresh(null, update?.uncertain ? update.documentId : null);
  };
  const made = (documentId, kind) => {onChanged?.(); return refresh(documentId, null, kind);};
  const makers = workspace ? null : documentMakers(patientId, {visitId, period, group}, made, moved);
  box.append(...(makers ? [makers] : []), ...(group ? [group.node] : []), status, problem, bundle, list, detail);
  const ready = refresh();
  return {node: box, refresh, ready, made, moved};
}
function validDocumentPeriod(period) {
  return Array.isArray(period) && period.length === 2 &&
    period.every(day => typeof day === "string" && /^\d{4}-\d{2}-\d{2}$/.test(day)) ? [period[0], period[1]] : null;
}
function documentMonthPeriod(month) {
  const match = /^(\d{4})-(\d{2})$/.exec(month || "");
  if (!match) return null;
  const year = Number(match[1]), m = Number(match[2]);
  if (m < 1 || m > 12) return null;
  const lastDay = new Date(Date.UTC(year, m, 0)).getUTCDate();
  return [`${month}-01`, `${month}-${String(lastDay).padStart(2, "0")}`];
}
function documentPeriodMonth(period) {
  const checked = validDocumentPeriod(period);
  if (!checked) return "";
  const month = checked[0].slice(0, 7), expected = documentMonthPeriod(month);
  return expected && expected[0] === checked[0] && expected[1] === checked[1] ? month : "";
}
const periodDocumentsEnabled = () => Object.values(hc.meta?.document_subjects || {})
  .some(subjects => Array.isArray(subjects) && subjects.includes("period"));

// The patient sheet's card. Shown only while some enabled profession declares a document kind.
// Holds the chosen period only inside this patient's mounted card (never in the URL or storage).
function patientDocumentsCard(patientId, {period = null, read = api} = {}) {
  let activePeriod = validDocumentPeriod(period);
  let activeMonth = documentPeriodMonth(activePeriod);
  let switchTurn = 0, switching = false;
  const host = el("div", null, "document-card-body");
  const valid = () => host.isConnected && hc.patient === patientId && scopeAllowsPatient(patientId);
  const scope = careScopeGuard();
  const mount = chosen => {
    const part = patientDocuments(patientId, {period: chosen, read});
    host.replaceChildren(part.node);
    return part;
  };
  let currentPart = mount(activePeriod);
  const nodes = [];
  if (periodDocumentsEnabled() || activePeriod) {
    const month = el("input", null, "", {type: "month", value: activeMonth, "aria-label": "文書の対象月"});
    const label = el("span", "", "hc-quiet", {role: "status"});
    const clear = el("button", "全期間に戻す", "text-button", {type: "button"});
    const syncBar = () => {
      month.value = activeMonth;
      clear.hidden = !activePeriod;
      label.textContent = activePeriod ? `対象期間　${activePeriod[0]} 〜 ${activePeriod[1]}` : "全期間を表示";
    };
    const applyPeriod = (nextPeriod, nextMonth) => {
      if (switching || scopeLeavePending(host) || !valid() || !scope()) {
        syncBar();
        return;
      }
      if (JSON.stringify(nextPeriod) === JSON.stringify(activePeriod)) {
        syncBar();
        return;
      }
      switching = hasEditors(host);
      const intent = ++switchTurn, allowed = documentIntent(patientId);
      leaveEditors(host, () => {
        activePeriod = nextPeriod;
        activeMonth = nextMonth;
        syncBar();
        currentPart = mount(activePeriod);
      }, {current: () => intent === switchTurn && valid() && scope() && allowed()})
        .catch(fail)
        .finally(() => {
          if (intent === switchTurn) {
            switching = false;
            syncBar();
          }
        });
    };
    month.onchange = () => {
      const value = month.value || "";
      const next = value ? documentMonthPeriod(value) : null;
      if (value && !next) {syncBar(); return;}
      applyPeriod(next, value);
    };
    clear.onclick = () => applyPeriod(null, "");
    syncBar();
    nodes.push(el("div", null, "output-filters document-period-bar", el("label", "対象月", null, month), label, clear));
  }
  nodes.push(host);
  const section = registerCard("作成した文書", nodes, currentPart.ready);
  section.dataset.registerSection = "documents";
  section.ready = currentPart.ready;
  return section;
}
