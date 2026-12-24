"use strict";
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
    else body.append(el("tr", null, "paper-group", el("th", row.group, "", {colSpan: 2, scope: "colgroup"})));
  }
  const paper = el("article", null, className, el("h1", title), table);
  if (watermark) paper.append(el("div", watermark, "draft-watermark", {"aria-hidden": "true"}));
  return paper;
}

// A blank item reads differently by who fills it: a rule item had nothing in the record, a person has not written yet.
function documentBlank(value) {
  return value == null || typeof value === "string" && !value.trim() || Array.isArray(value) && !value.length;
}
function documentValueText(entry, value) {
  if (documentBlank(value)) return entry.method === "rule" ? "記録なし" : "未記入";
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
function documentPaperTitle(record) {
  const own = (record.form || []).some(entry => entry.item === DOCUMENT_TITLE_ITEM) && record.values?.[DOCUMENT_TITLE_ITEM];
  return typeof own === "string" && own.trim() ? own.trim() : documentTitle(record);
}
// Rows in the form's order, with a heading row wherever the group changes.
function documentRows(record) {
  const rows = [];
  let group = "";
  const titled = documentPaperTitle(record) !== documentTitle(record);
  for (const entry of record.form || []) {
    if (titled && entry.item === DOCUMENT_TITLE_ITEM) continue;
    if (entry.group && entry.group !== group) rows.push({group: entry.group});
    group = entry.group;
    rows.push([documentLabel(entry), documentValueText(entry, record.values?.[entry.item])]);
  }
  return rows;
}
// The paper of a document read through api/hc/document or document-version: only what the answer itself carries.
// `stage` replaces the stage text, as the confirm review does for the content about to be confirmed.
// The office that issues the paper (header.office: name, address, phone, fax) heads the first page, and the person who
// drew it up (header.drafter: name and role) closes it. Either is printed only when the heading carries it.
const documentText = value => typeof value === "string" ? value.trim() : "";
function documentOffice(office) {
  if (!office || typeof office !== "object") return null;
  const contact = [["電話", office.phone], ["FAX", office.fax]].filter(([, value]) => documentText(value))
    .map(([label, value]) => `${label}　${documentText(value)}`).join("　");
  const lines = [documentText(office.name), documentText(office.address), contact].filter(Boolean);
  return lines.length ? el("div", null, "paper-office", lines.map(line => el("p", line))) : null;
}
function documentDrafter(drafter) {
  const name = typeof drafter === "string" ? documentText(drafter) : documentText(drafter?.name);
  if (!name) return null;
  const role = typeof drafter === "object" ? documentText(drafter.role) : "";
  return el("p", `作成　${role ? `${role}　` : ""}${name}`, "paper-drafter");
}
function documentPaper(record, {stage = null} = {}) {
  const title = documentPaperTitle(record), patient = record.header?.patient?.name || "";
  const recipient = record.header?.recipient, final = documentFinal(record);
  const head = [{text: `${patient}　文書 ${record.document_id}・${stage || documentStage(record)}`,
    className: final || stage ? "" : "draft-label"}];
  if (recipient) head.push({text: `宛先　${documentRecipientText(recipient)}`});
  const paper = carePaper({title, head, rows: documentRows(record), watermark: final || stage ? "" : "下書き",
    className: "care-paper"});
  const office = documentOffice(record.header?.office), drafter = documentDrafter(record.header?.drafter);
  if (office) paper.children[0].after(office);
  if (drafter) paper.querySelector("table").after(drafter);
  return paper;
}
