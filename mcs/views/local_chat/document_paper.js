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
// The item code stands in only when a kind declared no label; the kind's own check is meant to prevent that.
const documentLabel = entry => entry.label || entry.item;
function documentTitle(record) {return hc.meta?.drafters?.[record.kind] || "文書";}
function documentStage(record) {
  if (record.status === "confirmed") return `確定 第${record.confirmed_version}版`;
  return {draft: "下書き", correcting: "訂正中", discarded: "取り下げ済み"}[record.status] || "状態を確認できません";
}
// Rows in the form's order, with a heading row wherever the group changes.
function documentRows(record) {
  const rows = [];
  let group = "";
  for (const entry of record.form || []) {
    if (entry.group && entry.group !== group) rows.push({group: entry.group});
    group = entry.group;
    rows.push([documentLabel(entry), documentValueText(entry, record.values?.[entry.item])]);
  }
  return rows;
}
// The paper of a document read through api/hc/document or document-version: only what the answer itself carries.
function documentPaper(record) {
  const title = documentTitle(record), patient = record.header?.patient?.name || "";
  const recipient = record.header?.recipient;
  const head = [{text: `${patient}　文書 ${record.document_id}・${documentStage(record)}`,
    className: record.status === "confirmed" ? "" : "draft-label"}];
  if (recipient) {
    const contact = [recipient.contact, recipient.contact_role].filter(Boolean).join("・");
    head.push({text: `宛先　${recipient.organization}${contact ? `（${contact}）` : ""}`});
  }
  return carePaper({title, head, rows: documentRows(record), watermark: record.status === "confirmed" ? "" : "下書き",
    className: "care-paper"});
}
