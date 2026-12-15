"use strict";
// Wire the MCS controls here. initHomecare resolves the session and screen before opening any record.
function closeOtherMenu(restore = false) {
  const menu = $("hc-modes").querySelector(".nav-other");
  if (!menu?.open) return false;
  menu.open = false;
  if (restore) menu.querySelector("summary").focus();
  return true;
}
document.addEventListener("keydown", event => {
  if (event.key !== "Escape" || event.defaultPrevented || event.isComposing) return;
  if (closeOtherMenu(true)) return;
  if (compactHeader?.matches && $("message-form").contains(event.target)) {setSearchOpen(false); $("toggle-search").focus(); return;}
  if (document.body.classList.contains("list-open")) shell.openList(false);
  else if ($("detail").classList.contains("open")) closeDetail();
});
for (const type of ["pointerdown", "focusin"]) document.addEventListener(type, event => {
  if (!event.target.closest(".nav-other")) closeOtherMenu();
});
$("skip-main").onclick = () => $("timeline-panel").focus();
$("show-context").onclick = () => {
  const context = $("patient-context");
  const target = context.querySelector("summary") || context;
  if (target === context) context.tabIndex = -1;
  target.focus({preventScroll: true});
  context.scrollIntoView({block: "start"});
};
// Keep the same controls and search value while docking the switcher by the name on small screens.
const compactHeader = globalThis.matchMedia?.("(max-width: 699px)");
function setSearchOpen(open) {
  $("toggle-search").setAttribute("aria-expanded", String(open));
}
$("toggle-search").onclick = () => {
  const open = $("toggle-search").getAttribute("aria-expanded") !== "true";
  setSearchOpen(open);
  if (open) $("message-search").focus();
};
function placeRecordTools() {
  if (compactHeader?.matches) {
    setSearchOpen(Boolean(state.query || $("message-form").contains(document.activeElement)));
    $("page-head").append($("view-bar"));
    $("page-sub").prepend($("patient-meta"));
  } else {
    $("content").before($("view-bar"));
    $("refresh").before($("patient-meta"));
  }
}
if (compactHeader?.matches) placeRecordTools();
compactHeader?.addEventListener?.("change", placeRecordTools);
$("message-form").onsubmit = event => {
  event.preventDefault();
  state.query = $("message-search").value.trim();
  $("clear-search").hidden = !state.query;
  state.panel = "";
  closeDetail(); loadMain();
};
$("clear-search").onclick = () => {
  clearPostSearch();
  (compactHeader?.matches ? $("toggle-search") : $("message-search")).focus();
  closeDetail(); loadMain();
};
$("older").onclick = () => loadTimeline(true);
$("close-detail").onclick = closeDetail;
$("refresh").onclick = () => location.reload();
function applyPatientFilters() {
  if (document.body.dataset.listKind !== "mcs") return;
  loadPatients();
  writeScreenHash();
}
for (const id of ["patient-sort", "patient-filter", "patient-station"]) $(id).onchange = applyPatientFilters;
$("reset-filters").onclick = () => {
  $("patient-sort").value = "activity";
  $("patient-filter").value = ""; $("patient-station").value = "";
  applyPatientFilters();
  $("patient-sort").focus();
};
viewTabs();
