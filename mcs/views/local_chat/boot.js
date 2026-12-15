"use strict";
// Wire the MCS controls here. initHomecare resolves the session and screen before opening any record.
document.addEventListener("keydown", event => {
  if (event.key !== "Escape") return;
  if (document.body.classList.contains("list-open")) shell.openList(false);
  else if ($("detail").classList.contains("open")) closeDetail();
});
$("message-form").onsubmit = event => {event.preventDefault(); state.query = $("message-search").value.trim(); $("clear-search").hidden = !state.query; state.panel = ""; closeDetail(); loadMain();};
$("clear-search").onclick = () => {state.query = ""; $("message-search").value = ""; $("clear-search").hidden = true; closeDetail(); loadMain();};
$("older").onclick = () => loadTimeline(true);
$("close-detail").onclick = closeDetail;
$("refresh").onclick = () => location.reload();
$("patient-sort").onchange = () => loadPatients();
$("patient-filter").onchange = () => {loadPatients(); if (typeof writeScreenHash === "function") writeScreenHash();};
$("patient-station").onchange = () => {loadPatients(); if (typeof writeScreenHash === "function") writeScreenHash();};
viewTabs();
