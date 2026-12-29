"use strict";
// The state tables and display names the server declares (api/hc/meta), read in one place (#934).
// A table only decides whether a control is offered: qualifications, payments and scope stay the server's to refuse.
// An older server sends no tables; every control is then offered as before.
function canChange(record, from, to) {
  const tables = hc.meta?.transitions;
  return !tables || Boolean(tables[record]?.[from]?.includes(to));
}
// Append-only records and repeatable reads have operations, not status changes. Only older servers omit the table.
function canRecordAction(record, state, action) {
  const tables = hc.meta?.record_actions;
  if (tables === undefined) return true;
  const permitted = tables?.[record]?.[state];
  return Array.isArray(permitted) && permitted.includes(action);
}
function codeLabels(field, fallback) {
  return hc.meta?.code_labels?.[field] || fallback;
}
