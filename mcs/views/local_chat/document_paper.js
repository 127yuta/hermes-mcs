"use strict";
// Shared document-kind registry and problem texts (used by document_paper.js, document_editor.js and document_delivery.js).
const documentKinds = {};
const DOCUMENT_PROBLEMS = {
  document_incomplete: "未記入の必須項目があります。印の付いた欄に入力してから確定してください。",
  evidence_corrected: "元の記録が変わりました。「下書きを作り直す」で今の記録から作り直してください。",
  evidence_missing: "元の記録が見つかりません。「下書きを作り直す」で今の記録から作り直してください。",
  selection_changed: "書面に載せる内容の選び方が変わりました。「下書きを作り直す」を押してください。",
  adaptation_changed: "下書きに使った表し方が、今は使われていません。「下書きを作り直す」を押してください。",
  visit_changed: "対象の訪問の日付か状態が変わりました。訪問を確かめてから「下書きを作り直す」を押してください。",
  link_changed: "患者の対応付けが変わりました。画面を更新して、対象の患者を確かめてください。",
  unlinked_recipient: "患者と宛先の関係が変わりました。画面を更新して宛先を確かめてください。",
  invalid_binding: "下書きの元の記録を確かめられません。「下書きを作り直す」を押してください。",
  drafter_unavailable: "この文書の種類は今は作り直せません。管理者に確認してください。",
  generation_running: "下書きを作成中です。しばらくしてから表示を更新してください。",
  locked_item: "記録から作る欄は直接変えられません。元の記録を直してから下書きを作り直してください。",
  item_not_allowed: "この宛先に出せない欄が含まれています。画面を更新してください。",
  invalid_instance: "入力の形が合わない欄があります。画面を更新して入力を確かめてください。",
  document_too_large: "文書全体が長すぎます。長い欄を短くしてください。",
  not_qualified: "この欄の保存やこの文書の確定には、必要な資格（確定では担当も）が要ります。資格を持つ職員が操作してください。",
};
const documentProblem = error => provisionDateErrorText(error) || DOCUMENT_PROBLEMS[error?.code] ||
  error?.message || "保存できませんでした。";

// Paper for a printed record: one table whose head rows the browser repeats on every printed page, so the
// patient and the document number stay on page 2 without measuring heights. Text reaches the page only as textContent.
// head: rows of {text, className}; rows: [label, value] or {group} for a heading row.
function carePaper({title, head, rows, watermark = "", className = "pharmacy-document"}) {
  const table = el("table"), body = el("tbody"), thead = el("thead");
  table.setAttribute("aria-label", title);
  for (const {text, className: cls = ""} of head) thead.append(el("tr", null, "", el("th", text, cls, {colSpan: 2})));
  table.append(el("colgroup", null, "", el("col"), el("col")), thead, body);
  for (const row of rows) {
    if (Array.isArray(row)) body.append(el("tr", null, "", el("th", row[0], "", {scope: "row"}), el("td", row[1])));
    else if (row.lead) {
      // A lead item: its heading row, then its text across the whole width.
      body.append(el("tr", null, "paper-group paper-lead", el("th", row.lead, "", {colSpan: 2, scope: "colgroup"})),
        el("tr", null, "paper-lead-body", el("td", row.text, "", {colSpan: 2})));
    } else body.append(el("tr", null, "paper-group", el("th", row.group, "", {colSpan: 2, scope: "colgroup"})));
  }
  const paper = el("article", null, className, el("h1", title), table);
  if (watermark) paper.append(el("div", watermark, "draft-watermark", {"aria-hidden": "true"}));
  return paper;
}

// A blank rule item can also result from withholding a sentence from this recipient.
function documentBlank(value) {
  return value == null || typeof value === "string" && !value.trim() || Array.isArray(value) && !value.length;
}
function documentValueText(entry, value, record) {
  if (documentBlank(value)) return entry.method === "rule" ? documentKinds[record?.kind]?.paper?.empty || "記録なし" : "未記入";
  if (typeof value === "boolean") return value ? "はい" : "いいえ";
  if (Array.isArray(value)) return value.join("\n");
  return String(value);
}
// An internal item code never reaches paper. A shipped kind declares every label (its registry test checks that);
// an unlabelled item of another kind is named neutrally.
const documentLabel = entry => entry.label || "（表示名のない欄）";
function documentTitle(record) {return hc.meta?.drafters?.[record.kind] || "文書";}
// A confirmed version (api/hc/document-version, an output) carries `current`; its status is the document's now, so a
// version read while the document is being corrected is still that confirmed version, never a draft.
const documentIsVersion = record => typeof record?.current === "boolean";
function documentStage(record) {
  if (documentIsVersion(record) || record.status === "confirmed") return `確定 第${record.confirmed_version}版`;
  return {draft: "下書き", correcting: "訂正中", discarded: "取り下げ済み"}[record.status] || "状態を確認できません";
}
const documentFinal = record => documentIsVersion(record) || record.status === "confirmed";
// Which visit or period a document is about, in the words of the screen: the visit day first, its number as well.
function documentRowTarget(row) {
  const visit = row.visit_id == null ? "" :
    row.visit_date ? `訪問　${longDay(row.visit_date)}（訪問番号 ${row.visit_id}）` : `訪問番号 ${row.visit_id}`;
  const period = Array.isArray(row.period) ? `対象期間　${longDay(row.period[0])}〜${longDay(row.period[1])}` : "";
  return [visit, period];
}
// The report maker and the editor identify a recipient by the same three fields, even for namesakes.
const documentRecipientKey = recipient => recipient && JSON.stringify([
  recipient.relation, recipient.organization_id, recipient.contact_id ?? null]);

// The recipient as the paper names it: office, then the contact person and role.
function documentRecipientText(recipient) {
  if (!recipient) return "";
  const contact = [recipient.contact, recipient.contact_role].filter(Boolean).join("・");
  return `${recipient.organization}${contact ? `（${contact}）` : ""}`;
}
// A form that holds its own title (the visit report's title follows the insurance) names the paper with that value,
// which a confirmed version keeps as it was confirmed; that item is then not repeated as a row. Other kinds are named
// by their kind as the office calls it now.
const DOCUMENT_TITLE_ITEM = "title";
// Whether the paper is named by its own item is decided by that item holding a value, never by comparing the text with
// the kind's name: a title that reads the same as the kind's name is still the title and is not repeated as a row.
function documentOwnTitle(record) {
  const own = (record.form || []).some(entry => entry.item === DOCUMENT_TITLE_ITEM) && record.values?.[DOCUMENT_TITLE_ITEM];
  return typeof own === "string" ? own.trim() : "";
}
const documentPaperTitle = record => documentOwnTitle(record) || documentTitle(record);
// Rows in the form's order, with a heading row wherever the group changes. An item the form marks paper "none" is an
// operation (which prescriptions to leave out) and never reaches paper; a "lead" item opens the body and is left out
// while blank.
function documentRows(record) {
  const rows = [];
  let group = "";
  const titled = Boolean(documentOwnTitle(record));
  for (const entry of record.form || []) {
    if (titled && entry.item === DOCUMENT_TITLE_ITEM) continue;
    if (entry.paper === "none") continue;
    if (entry.paper === "lead") {
      const value = record.values?.[entry.item];
      if (!documentBlank(value)) rows.push({lead: documentLabel(entry), text: documentValueText(entry, value)});
      continue;
    }
    if (entry.group && entry.group !== group) rows.push({group: entry.group});
    group = entry.group;
    rows.push([documentLabel(entry), documentValueText(entry, record.values?.[entry.item], record)]);
  }
  return rows;
}
// The heading of the first page, in this order: the recipient and the day, the issuing office, the patient, then the
// body and the lines after it. The core heading (header.patient, office, recipient) is printed for every kind; a kind
// adds its own lines by registering documentKinds[kind].paper = {date, lines(header)}, where lines returns the lines
// for each place ({issuer, patient, closing}) as [label, value] or plain text. The paper never reads a kind's keys.
// A line without a value is left out; the patient's own items read 「未登録」 instead.
const documentText = value => typeof value === "string" ? value.trim() : "";
const DOCUMENT_UNREGISTERED = "未登録";
const DOCUMENT_DATE_PENDING = "確定した日が入ります";
const documentLine = line => Array.isArray(line) ? (documentText(line[1]) ? `${line[0]}　${documentText(line[1])}` : "")
  : documentText(line);
const documentLines = (lines, className) => {
  const shown = (lines || []).map(documentLine).filter(Boolean);
  return shown.length ? el("div", null, className, shown.map(line => el("p", line))) : null;
};
// The day a confirmed version was confirmed (Japan time). A draft, a document being corrected and the content about
// to be confirmed have no such day yet; the previous version's day is never shown for them.
function documentDate(record, stage) {
  const at = documentIsVersion(record) ? record.confirmed_at
    : record.status === "confirmed" ? record.confirmed?.confirmed_at : null;
  return stage || at == null ? DOCUMENT_DATE_PENDING : fmt(at, {year: "numeric", month: "long", day: "numeric"});
}
function documentPatientLines(patient) {
  const known = value => documentText(value) || DOCUMENT_UNREGISTERED;
  // A postal code alone is not an address: the address still reads 「未登録」 after it.
  const address = [documentText(patient?.postal_code) && `〒${documentText(patient.postal_code)}`,
    known(patient?.address)].filter(Boolean).join(" ");
  return [["患者", documentText(patient?.name)], ["生年月日", known(patient?.birth_date)], ["性別", known(patient?.sex)],
    ["住所", address], ["電話", known(patient?.phone)]];
}
function documentOfficeLines(office) {
  if (!office || typeof office !== "object") return [];
  const contact = [["電話", office.phone], ["FAX", office.fax]].map(documentLine).filter(Boolean).join("　");
  return [office.name, office.address, contact];
}
// The paper of a document read through api/hc/document or document-version: only what the answer itself carries.
// `stage` replaces the stage text, as the confirm review does for the content about to be confirmed.
function documentPaper(record, {stage = null, preparing = false} = {}) {
  const title = documentPaperTitle(record), header = record.header || {}, final = documentFinal(record);
  const own = documentKinds[record.kind]?.paper, added = own?.lines?.(header) || {};
  const edition = preparing ? "作成前" : `文書 ${record.document_id}・${stage || documentStage(record)}`;
  const head = [{text: `${documentText(header.patient?.name)}　${edition}`,
    className: final || stage ? "" : "draft-label"}];
  const paper = carePaper({title, head, rows: documentRows(record), watermark: final || stage ? "" : "下書き",
    className: "care-paper"});
  const recipient = header.recipient ? documentRecipientText(header.recipient) : "";
  const heading = [
    documentLines([["宛先", recipient], [own?.date || "確定日", documentDate(record, stage)]], "paper-meta"),
    documentLines([...documentOfficeLines(header.office), ...added.issuer || []], "paper-office"),
    documentLines([...documentPatientLines(header.patient), ...added.patient || []], "paper-patient"),
  ].filter(Boolean);
  paper.children[0].after(el("div", null, "paper-heading", heading));
  const closing = documentLines(added.closing, "paper-closing");
  if (closing) paper.querySelector("table").after(closing);
  return paper;
}

// The paper stays outside the editor's form, draft guard, print tray and delivery actions.
// Only the sheet is replaced. The reader's focus and scroll position belong to the pane.
function paperWorkspace(contents, tools = null) {
  const viewport = el("div", null, "live-paper-sheet", {role: "region", "aria-label": "書面プレビュー", tabIndex: 0});
  const state = el("span", "", "live-paper-state");
  const heading = el("div", null, "live-paper-heading", el("strong", "書面プレビュー"), state, tools);
  const panel = el("aside", null, "live-paper-panel", heading, viewport);
  const button = el("button", "書面プレビューを開く", "button live-paper-toggle", {type: "button", "aria-expanded": "false"});
  function expand(expanded) {
    button.setAttribute("aria-expanded", String(expanded));
    button.textContent = expanded ? "書面プレビューを閉じる" : "書面プレビューを開く";
  }
  button.onclick = () => expand(button.getAttribute("aria-expanded") !== "true");
  // Keep a focused preview open across reflow. Leaving it in the wide layout
  // before a resize preserves the reader's last choice on narrow screens.
  let openedForFocus = false;
  panel.addEventListener("focusin", () => {
    if (button.getAttribute("aria-expanded") === "true") return;
    openedForFocus = true;
    expand(true);
  });
  panel.addEventListener("focusout", event => {
    if (panel.contains(event.relatedTarget)) return;
    if (openedForFocus && !button.getClientRects().length) expand(false);
    openedForFocus = false;
  });
  // The disclosure button disappears when the paper moves beside the form.
  button.onblur = event => {
    if (!event.relatedTarget && !button.getClientRects().length && viewport.getClientRects().length) viewport.focus();
  };
  const entry = el("div", null, "live-paper-input", contents);
  const node = el("div", null, "live-paper", el("div", null, "live-paper-grid", button, panel, entry));
  function display(paper, status, {reset = false} = {}) {
    if (state.textContent !== status) state.textContent = status;
    const top = reset ? 0 : viewport.scrollTop;
    viewport.replaceChildren(paper);
    viewport.scrollTop = top;
  }
  function hold(message) {
    display(el("p", message, "hc-quiet"), "表示待ち", {reset: true});
  }
  return {node, display, hold};
}
