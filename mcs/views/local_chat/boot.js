"use strict";
// Wire the MCS controls here. initHomecare resolves the session and screen before opening any record.
function closeDetailsMenu(menu, restore = false) {
  if (!menu?.open) return false;
  menu.open = false;
  if (restore) menu.querySelector("summary").focus();
  return true;
}
function closeOtherMenu(restore = false) {
  return closeDetailsMenu($("hc-modes").querySelector(".nav-other"), restore);
}
function closeCreateMenu(restore = false) {
  return closeDetailsMenu($("hc-create"), restore);
}
function closeAccountMenu(restore = false) {
  return closeDetailsMenu($("hc-account"), restore);
}
function closeViewerMenu(restore = false) {
  return closeDetailsMenu($("viewer-tools"), restore);
}
// Only the frame changes. Keep the selected patient, drafts, filters and scroll containers mounted.
shell.setReading = expanded => {
  if (document.body.classList.contains("board-reading") === expanded) return;
  const button = $("board-expand");
  document.body.classList.toggle("board-reading", expanded);
  button.title = expanded ? "元の表示に戻す" : "本文の表示領域を広げる";
  button.setAttribute("aria-label", button.title);
  button.replaceChildren(icon(expanded ? "restore" : "expand"), el("span", expanded ? "戻す" : "広げる"));
};
$("board-expand").onclick = () => {
  const page = document.scrollingElement, panel = $("timeline-panel");
  const scrolls = page && scroller() === page && page.scrollTop > 0;
  const position = () => panel.getBoundingClientRect().top - patientHeadingHeight();
  const before = scrolls ? position() : null;
  const anchor = document.body.dataset.mode === "chats" ? null : readingAnchor();
  shell.setReading(!document.body.classList.contains("board-reading"));
  shell.fitReadingArea?.();
  if (anchor) restoreReadingAnchor(anchor);
  else if (scrolls && scroller() === page) page.scrollTop += position() - before;
  $("board-expand").focus({preventScroll: true});
};
document.addEventListener("keydown", event => {
  if (event.key !== "Escape" || event.defaultPrevented || event.isComposing || event.keyCode === 229) return;
  if (event.target?.closest?.("dialog[open]")) return;
  if (helpSequence && document.querySelector(".help-bubble:popover-open")) return;
  if ([closeOtherMenu(true), closeCreateMenu(true), closeDetailsMenu($("hc-bar-help").firstElementChild, true),
      closeAccountMenu(true), closeViewerMenu(true)].some(Boolean)) return;
  if (compactHeader?.matches && $("message-form").contains(event.target)) {setSearchOpen(false); $("toggle-search").focus(); return;}
  if (document.body.classList.contains("list-open")) {
    // Closing the drawer must not also clear a native search field behind it.
    if (event.target === $("patient-search")) event.preventDefault();
    shell.openList(false);
  } else if ($("detail").classList.contains("open")) closeDetailByReader();
  else if (typeof chatEscape === "function" && chatEscape(event)) return;
  else if (document.body.classList.contains("board-reading") && !document.querySelector('dialog[open], [aria-modal="true"]')
      && !event.target?.closest?.("input, textarea, select, [contenteditable], [role=listbox]")) $("board-expand").click();
});
for (const type of ["pointerdown", "focusin"]) document.addEventListener(type, event => {
  if (!event.target.closest(".nav-other")) closeOtherMenu();
  if (!event.target.closest(".hc-create")) closeCreateMenu();
  if (!event.target.closest(".hc-bar-help")) closeDetailsMenu($("hc-bar-help").firstElementChild);
  if (!event.target.closest(".hc-account")) closeAccountMenu();
  if (!event.target.closest("#record-index:not(.rail)")) closeRecordIndex();
  if (!event.target.closest(".viewer-account")) closeViewerMenu();
});
// Browsers may reveal only the caret in a multiline field or a sliver of a time slot.
$("timeline-panel").addEventListener("focusin", ({target}) => {
  if (target.matches("textarea, .summary-rail button")) target.scrollIntoView({block: "nearest", inline: "nearest"});
});
$("skip-main").onclick = () => $("timeline-panel").focus();
function closeRecordIndex() {
  const index = $("record-index");
  if (!index.classList.contains("rail")) index.open = false;
}
function togglePatientContext({expand = false} = {}) {
  const context = $("patient-context");
  const details = context.querySelector(".context-records");
  if (details && (expand || details.dataset.compact)) {
    details.open = expand || !details.open;
    if (!details.open) return;
  }
  const target = context.querySelector(".context-brief, summary, button") || context;
  if (target === context) context.tabIndex = -1;
  target.focus({preventScroll: true});
  target.scrollIntoView({block: "start"});
}
$("show-context").onclick = togglePatientContext;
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
    const next = active.getClientRects().length ? active : compactHeader?.matches ? $("record-index").querySelector("summary") : input;
    next.focus();
    if (next === input && selection) input.setSelectionRange(...selection);
  }
}
if (compactHeader?.matches) placeRecordTools();
compactHeader?.addEventListener?.("change", placeRecordTools);
// One index of records: beside the record while it fits, behind its current name in the toolbar otherwise.
const wideRecords = globalThis.matchMedia?.("(min-width: 700px)");
function placeRecordIndex() {
  const index = $("record-index"), bar = $("view-bar");
  if (!bar.clientWidth) return;
  const rail = Boolean(wideRecords?.matches) && bar.clientWidth > 40 * parseFloat(getComputedStyle(document.documentElement).fontSize);
  if (index.classList.contains("rail") === rail) return;
  const restore = holdFocus(index);
  index.classList.toggle("rail", rail);
  index.open = rail;
  (rail ? $("content") : bar).prepend(index);
  restore(index.querySelector(rail ? "[aria-current]" : "summary"));
}
if (globalThis.ResizeObserver) new ResizeObserver(placeRecordIndex).observe($("view-bar"));
// Beside the record the index has no name to press, so Escape leaves it open and goes on to the page.
bindDisclosureEscape($("record-index"), $("record-index"), () => !$("record-index").classList.contains("rail"));
// Keep a single scope picker across changes of screen and width.
const wideBoard = globalThis.matchMedia?.("(min-width: 960px)");
function placeBoardControls() {
  if (!wideBoard) return;
  const mode = document.body.dataset.mode;
  const head = $("page-head"), actions = $("heading-actions");
  const active = document.activeElement;
  if (wideBoard.matches && mode === "collab") {
    if (actions.parentNode !== head) $("refresh").before(actions);
  } else if (actions.parentNode === head) $("read-only").before(actions);
  if (document.activeElement !== active && actions.contains(active)) {
    active.focus({preventScroll: true});
  }
}
shell.placeBoardControls = placeBoardControls;
wideBoard?.addEventListener?.("change", placeBoardControls);
function showHeading(title, identity, display, {meta, owner = document.body} = {}) {
  const dialog = el("dialog", null, "action-review heading-dialog", {"aria-labelledby": "full-heading", "aria-describedby": "full-identity"});
  const name = el("h2", title.textContent, null, {id: "full-heading"});
  const caption = () => [identity.textContent, meta?.textContent].filter(Boolean).join(" · ");
  const position = el("p", caption(), null, {id: "full-identity"});
  const details = el("div", null, "review-details", name, position, {tabIndex: 0});
  const close = el("button", "閉じる", "button", {type: "button"});
  // The full heading is a copy outside the panel. Retire it together with the detail that supplied it.
  const signal = title === $("detail-title") ? detailRun?.signal : null;
  // A later page of the list may add a room number to distinguish two patients with the same name.
  const changes = typeof MutationObserver === "function" ? new MutationObserver(() => {
    if (signal) position.textContent = caption();
    else if (name.textContent !== title.textContent || position.textContent !== caption()) discard();
  }) : null;
  for (const source of signal ? [identity] : [identity, title, meta].filter(Boolean))
    changes?.observe(source, {childList: true, characterData: true, subtree: true});
  const discard = () => {changes?.disconnect(); dialog.close(); dialog.remove();};
  signal?.addEventListener("abort", discard, {once: true});
  close.onclick = () => dialog.close();
  dialog.onkeydown = event => {if (event.key === "Escape") event.stopPropagation();};
  dialog.onclose = () => {
    changes?.disconnect();
    signal?.removeEventListener("abort", discard);
    dialog.remove();
    if (signal?.aborted || !display.isConnected) return;
    if (display.hidden && title.getClientRects().length) title.focus({preventScroll: true});
    else if (display.getClientRects().length) display.focus({preventScroll: true});
  };
  dialog.append(el("form", null, null, details, el("div", null, "review-actions", close)));
  owner.append(dialog);
  dialog.showModal();
}
// Keep short names as plain text. Unfold before measuring so a rotation can
// restore the complete heading without changing the selected patient.
function recordHeading(title, identity, meta = null) {
  const group = title.parentElement, frame = group.parentElement;
  const display = el("button", null, "heading-reveal", icon("chevron"), {
    type: "button", hidden: true, "aria-label": "見出しをすべて表示", "aria-haspopup": "dialog",
    "aria-describedby": [title.id, identity.id, meta?.id].filter(Boolean).join(" "),
  });
  group.append(display);
  display.onclick = () => showHeading(title, identity, display, {meta});
  return () => {
    if (!frame.offsetWidth) return;
    group.classList.remove("short-heading");
    group.classList.remove("clipped-caption");
    const tall = identity.textContent && frame.scrollHeight > innerHeight * .26;
    const wrapped = (node, lines = 1) => node.getBoundingClientRect().height > lines * parseFloat(getComputedStyle(node).lineHeight) + 1;
    const longSheetName = frame.id === "page-head" && !$("patient-edit").hidden && wrapped(title, 2);
    // The chart may have room for the name but clip the reading or birth date beside it.
    const clippedMeta = meta && identity.textContent && meta.scrollWidth > meta.clientWidth;
    const short = Boolean(longSheetName || tall && wrapped(title));
    group.classList.toggle("short-heading", short);
    group.classList.toggle("clipped-caption", Boolean(clippedMeta && !short));
    if (!short && !clippedMeta && document.activeElement === display) title.focus({preventScroll: true});
    display.hidden = !short && !clippedMeta;
  };
}
// Keep the patient name visible. If enlarged labels or several notices leave
// too little space for a post, let the background move with the page, too.
// Touch tablets always read that way: the rows below the main navigation scroll
// away and an on-screen keyboard covers less of a post. Wide desktop windows keep columns.
const touchTablet = globalThis.matchMedia?.("(min-width: 700px) and (max-width: 1199px) and (min-height: 601px) and (any-pointer: coarse)");
if (globalThis.ResizeObserver) {
  const blocks = ["site-header", "page-head", "page-sub", "patient-context", "error", "reader-age", "pipeline-band", "view-bar"].map($);
  const directoryTools = $("directory-tools"), patientForm = $("patient-form"), patientSearch = $("patient-search");
  const fitPage = recordHeading($("patient-name"), $("patient-id"), $("patient-meta"));
  const fitDetail = recordHeading($("detail-title"), $("detail-position"));
  let previousFont;
  function fitReadingArea() {
    fitPage();
    fitDetail();
    const body = document.body, bar = $("view-bar"), sub = $("page-sub");
    const nav = $("hc-modes"), heading = Math.ceil(pageHeadingHeight());
    // A menu in the masthead already contributes to the site height. Only
    // the separate fixed bar covers the bottom of the document.
    const navHeight = getComputedStyle(nav).position === "fixed" ? nav.offsetHeight : 0;
    const compact = compactHeader?.matches, reading = body.dataset.view === "mcs";
    const place = sub.querySelector(".patient-place");
    const panel = $("timeline-panel");
    for (const strip of [sub.querySelector(".collab-tabs"), panel.querySelector(".day-staff .tabs")]) {
      if (!strip) continue;
      if (strip.scrollWidth > strip.clientWidth) {
        const selected = strip.querySelector(":focus") || strip.querySelector("[aria-selected=true]");
        if (selected) revealTab(strip, selected, 8);
      }
      strip.updateSelectionLabel?.();
    }
    // Keep just the patient's entries below the name. The demographics above them
    // can scroll away, and short windows need space to read more than a few lines.
    const prefix = place ? Math.max(0, Math.round(place.getBoundingClientRect().top -
      sub.getBoundingClientRect().top - parseFloat(getComputedStyle(sub).paddingTop))) : 0;
    const font = parseFloat(getComputedStyle(document.documentElement).fontSize);
    // Text-only zoom can move the focused row without a window resize.
    if (previousFont && font !== previousFont && document.activeElement?.dataset?.readingRow === "true") resizing = true;
    previousFont = font;
    // Preserve the full accessible label even when only the shorter hint fits beside the search button.
    if (body.dataset.listKind === "unified" && patientSearch.dataset.fullHint && patientSearch.offsetWidth) {
      const hintWidth = (patientSearch.offsetWidth - 60) / font; // 12px + 46px padding and the border.
      const hint = hintWidth < 7.5 ? "氏名・ID" : hintWidth < 14.5 ? "氏名・かな・ID" : patientSearch.dataset.fullHint;
      if (patientSearch.placeholder !== hint) patientSearch.placeholder = hint;
    }
    const measured = blocks.map(node => node === blocks[1] ? Math.max(node.offsetHeight, node.scrollHeight || 0) : node.offsetHeight);
    const room = innerHeight - measured.reduce((sum, height) => sum + height, 0);
    const flow = reading && (compact || innerHeight <= 600 || touchTablet?.matches || room < 16 * font);
    // On phones keep search and compose within reach only if at least half the
    // visible screen is left for the record. Count both rows of a wrapped header.
    const site = $("site-header").offsetHeight, tablet = touchTablet?.matches;
    const controls = reading && (compact || tablet) ? bar : place && (compact || innerHeight <= 600) ? sub : null;
    const besideName = place && getComputedStyle(sub).gridColumnStart === "2";
    const height = besideName ? 0 : controls ? controls.offsetHeight - prefix : 0;
    const viewport = globalThis.visualViewport;
    const visible = viewport?.scale === 1 ? Math.min(innerHeight, viewport.height) : innerHeight;
    const fits = compact && visible - site - heading - height - navHeight >= Math.max(16 * font, visible / 2);
    const docked = getComputedStyle($("site-header")).getPropertyValue("--dock-modes").trim() === "1";
    const stuck = (flow && (tablet || fits) || docked && visible - site - heading >= Math.max(144, 6 * font)) ? site : 0;
    const pinned = height && visible - navHeight - stuck - heading - height >= Math.max(144, 6 * font) ? controls : null;
    const rootStyle = document.documentElement.style;
    const setHeight = (name, value) => {
      if (rootStyle.getPropertyValue(name) === value + "px") return false;
      rootStyle.setProperty(name, value + "px");
      return true;
    };
    setHeight("--mobile-nav-height", navHeight);
    setHeight("--site-height", site);
    // The keyboard can cover the inline composer without resizing its scroll area.
    const inset = Math.max(0, Math.round(innerHeight - visible - Math.max(0, viewport?.offsetTop || 0)));
    const insetChanged = setHeight("--keyboard-inset", inset);
    if (insetChanged && inset && document.activeElement?.closest(".collab-form"))
      document.activeElement.scrollIntoView({block: "nearest", inline: "nearest"});
    // A modal search owns its own viewport. Leave the directory behind it in place.
    const keyboard = directoryKeyboardOpen() && !document.activeElement?.closest('dialog, [aria-modal="true"]');
    body.classList.toggle("directory-keyboard", Boolean(keyboard));
    const shortDirectory = Boolean(keyboard && visible - heading < 14 * font && !$("patient-filters").open);
    body.classList.toggle("short-directory", shortDirectory);
    const fixedHeading = shortDirectory && scroller() !== panel ? 0 : heading;
    // Offsets from the top of the viewport: the name row, then the pinned rows below it.
    setHeight("--head-top", stuck);
    setHeight("--name-height", stuck + fixedHeading);
    setHeight("--patient-heading", stuck + fixedHeading + (pinned ? height : 0));
    if (body.classList.contains("pin-site") !== Boolean(stuck)) {
      keepReadingPosition(() => body.classList.toggle("pin-site", Boolean(stuck)));
    }
    setHeight("--patient-place-prefix", prefix);
    const toolsHeight = body.dataset.directory && (directoryTools.offsetHeight || patientForm.offsetHeight);
    const pinTools = toolsHeight && (keyboard ? visible - fixedHeading - toolsHeight >= 44 :
      innerHeight - navHeight - stuck - heading - toolsHeight >= Math.max(160, 8 * font));
    body.classList.toggle("pin-directory", Boolean(pinTools));
    const pinChanged = setHeight("--directory-pin", pinTools ? toolsHeight : 0);
    if (keyboard && (insetChanged || pinChanged)) revealDirectorySearch();
    for (const row of [bar, sub]) {
      if (row.classList.contains("pinned") === (pinned === row)) continue;
      keepReadingPosition(() => row.classList.toggle("pinned", pinned === row));
      if (row === bar && pinned !== row && bar.contains(document.activeElement)) {
        document.activeElement.scrollIntoView({block: "nearest"});
      }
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
  // A chart may jump straight to a specific section before the observer runs.
  shell.fitReadingArea = fitReadingArea;
  // Changing the scroll area can resize the background itself. Coalesce
  // changes outside observer delivery, including while a tab is in the background.
  let pendingFit = null, resizing = false, anchor = null, capture = null;
  const remember = () => {
    clearTimeout(capture);
    capture = null;
    if (!resizing && blocks[0].isConnected) anchor = readingAnchor();
  };
  const scheduleFit = () => {
    if (pendingFit !== null) return;
    pendingFit = setTimeout(() => {
      pendingFit = null;
      // A shared-PC lock discards the entire old document before navigation finishes.
      if (!blocks[0].isConnected) return;
      fitReadingArea();
      if (resizing) restoreReadingAnchor(anchor);
      resizing = false;
      remember();
    }, 0);
  };
  for (const area of [document, $("timeline-panel")]) {
    area.addEventListener("scrollend", remember);
    // Older browsers don't fire scrollend. Avoid measuring on every frame.
    area.addEventListener("scroll", () => {capture ??= setTimeout(remember, 60);}, {passive: true});
  }
  const readingArea = new ResizeObserver(scheduleFit);
  for (const block of [...blocks, directoryTools, patientForm, $("heading-actions"), $("hc-modes"), $("detail-title").parentElement]) readingArea.observe(block);
  const headingText = new MutationObserver(scheduleFit);
  for (const id of ["patient-name", "patient-id", "patient-meta", "detail-title", "detail-position"]) {
    headingText.observe($(id), {childList: true});
  }
  window.addEventListener("resize", () => {resizing = true; scheduleFit();});
  // An on-screen keyboard can shrink only the visual viewport.
  globalThis.visualViewport?.addEventListener("resize", scheduleFit);
}
function clearSearchError(input = $("message-search")) {
  if (input.getAttribute("aria-invalid") === "true") {
    input.removeAttribute("aria-invalid"); input.removeAttribute("aria-describedby");
  }
}
function searchPosts(query, live = false) {
  if (!state.project || closingSession) return;
  // Enter just after an incremental result confirms that same search, including its pending reads.
  if (!live && state.search?.live && query === state.query && !state.panel) {
    state.search.live = false;
    return;
  }
  return leaveRequestPage(() => {
    setPostQuery(query);
    state.panel = "";
    closeDetail();
    return loadMain(null, {live});
  }, {live});
}
$("message-search").oninput = () => {
  clearSearchError();
  if (state.search && $("message-search").value.trim() !== state.query) stopPostSearch();
};
const livePostSearch = bindDebouncedSearch($("message-search"),
  () => state.panel ? "" : state.search || !state.query ? state.query : null,
  query => searchPosts(query, true), {delay: 140, enabled: () => !!state.project && !closingSession});
// A Japanese IME can commit with compositionend and no further input event.
function previewPatientSearch(event) {
  const input = $("patient-search");
  clearSearchError(input);
  if (event?.isComposing) return;
  syncPatientIdOption();
  return $("patients").querySelector(".directory-feedback")?.directory?.preview(input.value.trim());
}
$("patient-search").oninput = previewPatientSearch;
$("patient-search").addEventListener("compositionend", previewPatientSearch);
// MCS is paged. Filtering only the rows on screen would hide matches beyond the first page.
function remotePatientPreview() {
  if (closingSession) return false;
  const kind = document.body.dataset.listKind;
  if (kind === "mcs") return true;
  // A failed or overlong query has no directory index. Resume on the next valid edit.
  return (kind === "unified" || (kind === "hc" && [...$("patient-search").value.trim()].length <= LEDGER_SEARCH_LIMIT))
    && !$("patients").getAttribute("aria-busy") && !$("patients").querySelector(".directory-feedback");
}
const previewMcsPatients = () => loadPatients(false, {selection: "none", live: true});
const livePatientSearch = bindDebouncedSearch($("patient-search"),
  () => listedQuery != null && samePatientQuery(listedQuery) ? listedQuery : null,
  () => document.body.dataset.listKind === "mcs" ? previewMcsPatients() : loadHcPatients({searchMode: "input"}),
  {delay: 120, enabled: remotePatientPreview});
// Clearing text is an edit, not a submission: keep the other filters and
// never open a patient merely because one row remains.
clearPatientSearch(() => previewPatientSearch() ?? livePatientSearch(), $("clear-patient-search"));
bindDisclosureEscape($("patient-filters"), $("patient-browser"));
// A late refresh or a reflow can put a different row under a finger. Match the
// exact control, without retaining a detached row or any of its patient data.
{
  const list = $("patients"), notice = $("patient-moved");
  let pressed = null;
  list.addEventListener("pointerdown", event => {
    if (event.isPrimary === false) return;
    pressed = new WeakSet([event.target.closest("button") || list]);
  }, true);
  list.addEventListener("pointercancel", event => {if (event.isPrimary !== false) pressed = null;}, true);
  list.addEventListener("click", event => {
    const start = pressed, button = event.target.closest("button");
    pressed = null;
    if (!button) return;
    // Keyboard and assistive activation have no pointer sequence.
    if (!start || start.has(button) || (!event.detail && !event.pointerType)) {notice.hidden = true; return;}
    event.preventDefault();
    event.stopImmediatePropagation();
    notice.hidden = false;
    notice.focus({preventScroll: true});
    notice.scrollIntoView({block: "nearest"});
  }, true);
}
bindDirectoryArrows($("patient-browser"), (current, down) => {
  const list = $("patients"), search = $("patient-search");
  if (livePatientSearch.composing() || list.getAttribute("aria-busy") || (document.body.dataset.listKind === "mcs" &&
      (listedQuery == null || !samePatientQuery(listedQuery)))) return;
  if (current === search && down) return list.querySelector(".patient");
  if (list.contains(current) && current.matches(".patient")) {
    const row = down ? current.nextElementSibling : current.previousElementSibling;
    if (row?.matches(".patient")) return row;
    if (!down) return search;
  }
}, patientRowBlock);
$("partial-id").onchange = () => document.body.dataset.listKind === "mcs" ? previewMcsPatients() : previewPatientSearch();
$("patient-form").onsubmit = event => {
  event.preventDefault();
  if (event.isComposing || livePatientSearch.composing()) return;
  livePatientSearch.cancel();
  // An explicit Search can release the keyboard in the drawer and in the full directory.
  // Keep the query intact and never focus a patient just because only one match remains.
  const input = $("patient-search"), sidebar = $("sidebar");
  if (document.activeElement === input && (sidebar.contains(input) || document.body.dataset.directory) &&
      (sidebar.classList.contains("fit-viewport") || directoryKeyboardOpen() || globalThis.matchMedia?.("(pointer: coarse)")?.matches)) {
    $("patient-form").querySelector(".search-submit").focus({preventScroll: true});
  }
  return submitPatientSearch();
};
$("message-form").onsubmit = event => {
  event.preventDefault();
  if (livePostSearch.composing()) return;
  livePostSearch.cancel();
  return searchPosts($("message-search").value.trim());
};
$("clear-search").onclick = () => leaveRequestPage(() => {
  clearPostSearch();
  (compactHeader?.matches ? $("toggle-search") : $("message-search")).focus();
  closeDetail(); loadMain();
});
$("jump-latest").onclick = () => focusPostStart($("timeline").lastElementChild);
$("close-detail").onclick = closeDetailByReader;
$("detail").addEventListener("keydown", event => {
  if (!["ArrowLeft", "ArrowRight"].includes(event.key) || event.defaultPrevented || event.repeat ||
      event.isComposing || event.keyCode === 229 || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey ||
      $("detail-hits").hidden || !event.target.matches("mark, #close-detail, #hit-previous, #hit-next")) return;
  const button = $(event.key === "ArrowLeft" ? "hit-previous" : "hit-next");
  if (button.getAttribute("aria-disabled") !== "false") return;
  event.preventDefault();
  button.click();
});
$("refresh").onclick = () => leaveEditors(document.body, () => {
  // The chat deck keeps its columns, positions and reading state across a refresh.
  if (hc.mode === "chats" && typeof refreshChatDeck === "function") {refreshChatDeck(); return;}
  location.reload();
}, {reloading: true});
function applyPatientFilters() {
  const kind = document.body.dataset.listKind;
  let read;
  if (kind === "unified") read = loadHcPatients({searchMode: "input"});
  else if (kind === "mcs") read = loadPatients(false, {selection: "none"});
  else return;
  writeScreenHash();
  return read;
}
for (const id of ["patient-sort", "patient-filter", "patient-station"]) $(id).onchange = applyPatientFilters;
$("reset-filters").onclick = () => {
  $("patient-sort").value = document.body.dataset.listKind === "unified" ? "name" : "activity";
  $("patient-filter").value = ""; $("patient-station").value = "";
  applyPatientFilters();
  $("patient-sort").focus();
};
viewTabs();
