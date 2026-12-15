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
  const target = context.querySelector(".context-brief, summary, button") || context;
  if (target === context) context.tabIndex = -1;
  target.focus({preventScroll: true});
  target.scrollIntoView({block: "start"});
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
  const active = document.activeElement, input = $("message-search");
  const hadFocus = $("view-bar").contains(active);
  const selection = active === input && [input.selectionStart, input.selectionEnd, input.selectionDirection];
  if (compactHeader?.matches) {
    setSearchOpen(Boolean(state.query || input.value || $("message-form").contains(active)));
    $("page-head").after($("view-bar"));
    $("page-sub").prepend($("patient-meta"));
  } else {
    $("view-bar").classList.remove("pinned");
    $("content").before($("view-bar"));
    $("refresh").before($("patient-meta"));
  }
  // Reparenting a form normally clears focus. Preserve the edit and the caret on rotation.
  if (hadFocus) {
    const next = active.getClientRects().length ? active : $("all-views");
    next.focus();
    if (next === input && selection) input.setSelectionRange(...selection);
  }
}
if (compactHeader?.matches) placeRecordTools();
compactHeader?.addEventListener?.("change", placeRecordTools);
// Keep the patient name visible. If enlarged labels or several notices leave
// too little space for a post, let the background move with the page, too.
if (globalThis.ResizeObserver) {
  const blocks = ["site-header", "page-head", "page-sub", "patient-context", "error", "view-bar"].map($);
  function fitReadingArea() {
    const body = document.body, bar = $("view-bar"), navHeight = $("hc-modes").offsetHeight;
    const compact = compactHeader?.matches, reading = body.dataset.view === "mcs";
    const heading = $("page-head").offsetHeight, font = parseFloat(getComputedStyle(document.documentElement).fontSize);
    // Keep the identity visible. Let the controls scroll away if pinning them
    // would leave only a few lines between the heading and bottom navigation.
    const pinned = Boolean(reading && compact && bar.offsetHeight &&
      innerHeight - navHeight - heading - bar.offsetHeight >= Math.max(144, 6 * font));
    const setHeight = (name, value) => {
      if (body.style.getPropertyValue(name) !== value + "px") body.style.setProperty(name, value + "px");
    };
    setHeight("--mobile-nav-height", navHeight);
    setHeight("--name-height", heading);
    setHeight("--patient-heading", heading + (pinned ? bar.offsetHeight : 0));
    const room = innerHeight - blocks.reduce((sum, node) => sum + node.offsetHeight, 0);
    const flow = reading && (compact || innerHeight <= 600 || room < 16 * font);
    if (bar.classList.contains("pinned") !== pinned) {
      keepReadingPosition(() => bar.classList.toggle("pinned", pinned));
      const focused = document.activeElement;
      if (!pinned && bar.contains(focused)) focused.scrollIntoView({block: "nearest"});
    }
    if (body.classList.contains("read-page") === flow) return;
    // Opening background evidence is intentional. Follow the selected evidence
    // when the expansion changes the available height.
    const focus = document.activeElement;
    if ($("patient-context").contains(focus)) {
      body.classList.toggle("read-page", flow);
      focus.scrollIntoView({block: "start"});
      return;
    }
    keepReadingPosition(() => body.classList.toggle("read-page", flow));
  }
  // Changing the scroll area can resize the background itself. Coalesce
  // changes outside observer delivery, including while a tab is in the background.
  let pendingFit = null;
  const scheduleFit = () => {
    if (pendingFit !== null) return;
    pendingFit = setTimeout(() => {pendingFit = null; fitReadingArea();}, 0);
  };
  const readingArea = new ResizeObserver(scheduleFit);
  for (const block of [...blocks, $("hc-modes")]) readingArea.observe(block);
  window.addEventListener("resize", scheduleFit);
}
function clearSearchError() {
  const input = $("message-search");
  if (input.getAttribute("aria-invalid") === "true") {
    input.removeAttribute("aria-invalid"); input.removeAttribute("aria-describedby");
  }
}
$("message-search").oninput = clearSearchError;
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
$("jump-latest").onclick = () => focusTimelinePost($("timeline").lastElementChild);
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
