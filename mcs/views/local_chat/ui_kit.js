"use strict";
// Shared UI kit: DOM builders, time formatting, the CSRF POST and the polling loop. Loaded first; every other script uses it.
const $ = id => document.getElementById(id);
// A conversion can start while a previous keystroke is still waiting. Never read an IME's unfinished text.
function bindDebouncedSearch(input, current, apply, {delay = 220, enabled = () => true} = {}) {
  let pending = null, composing = false;
  function cancel() {
    if (pending != null) globalThis.clearTimeout?.(pending);
    pending = null;
  }
  function flush() {
    cancel();
    if (composing || !input.isConnected || !enabled()) return;
    const next = input.value.trim();
    if (next !== current()) return apply(next);
  }
  function schedule(event) {
    cancel();
    if (composing || event?.isComposing || !enabled()) return;
    const next = input.value.trim();
    if (next === current()) return;
    if (!next || !globalThis.setTimeout) return flush();
    const timer = setTimeout(() => {
      if (pending === timer && input.value.trim() === next) flush();
    }, delay);
    pending = timer;
  }
  input.addEventListener("compositionstart", () => {composing = true; cancel();});
  input.addEventListener("compositionend", () => {composing = false; schedule();});
  input.addEventListener("input", schedule);
  flush.cancel = cancel;
  flush.composing = () => composing;
  return flush;
}
// Reuse the small set of format descriptions across rows, never the patient values or formatted text.
const timeFormats = new Map();
function fmt(ts, options) {
  if (ts == null) return "時刻未取得";
  const date = new Date(ts * 1000);
  if (!Number.isFinite(date.getTime())) return "時刻未取得";
  // The default includes seconds. Intl.DateTimeFormat without fields would return only the date.
  const key = JSON.stringify(options);
  if (!options || key === "{}") return date.toLocaleString("ja-JP", {timeZone: "Asia/Tokyo"});
  if (!timeFormats.has(key)) timeFormats.set(key, new Intl.DateTimeFormat("ja-JP", {timeZone: "Asia/Tokyo", ...options}));
  return timeFormats.get(key).format(date);
}
function fileSize(bytes) {return bytes >= 1048576 ? `${(bytes / 1048576).toFixed(1)} MB` : bytes >= 1024 ? `${Math.round(bytes / 1024)} KB` : `${bytes} B`;}
// A date without the year when it falls in the current JST year: 11/18, otherwise 2025/11/18.
const jstYear = ms => new Date(ms + 9 * 3600e3).getUTCFullYear();
// The host's own time zone never enters the calculation. Keep the same boundary as the 「今日」 filter.
const jstDayStart = ts => Math.floor((ts + 9 * 3600) / 86400) * 86400 - 9 * 3600;
const postDay = ts => fmt(ts, {year: "numeric", month: "long", day: "numeric", weekday: "short"});
function relativeDayHeading(ts, format, className) {
  const node = el("h3", null, className);
  const day = Number.isFinite(ts) ? jstDayStart(ts) : null;
  node.updateDay = today => {
    const prefix = day === today ? "今日　" : day === today - 86400 ? "昨日　" : "";
    node.textContent = prefix + format(ts);
  };
  node.updateDay(jstDayStart(Date.now() / 1000));
  return node;
}
let headingDay = jstDayStart(Date.now() / 1000);
function refreshDayHeadings() {
  const today = jstDayStart(Date.now() / 1000);
  if (today === headingDay) return;
  headingDay = today;
  for (const node of document.querySelectorAll(".date-divider, .summary-day")) node.updateDay?.(today);
}
// Times carry the year only when it is not the current JST year.
const postTime = ts => fmt(ts, {...(ts != null && jstYear(ts * 1000) !== jstYear(Date.now()) ? {year: "numeric"} : {}), month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit"});
const shortDate = ts => fmt(ts, jstYear(ts * 1000) === jstYear(Date.now()) ? {month: "numeric", day: "numeric"} : {year: "numeric", month: "numeric", day: "numeric"});
// `attrs` sets properties (value, type, name, required) or, when the element has no such property, plain attributes (maxlength).
const BLOCKED_EL_PROPS = new Set(["innerhtml", "outerhtml", "srcdoc", "insertadjacenthtml", "onload", "onerror"]);
function el(tag, text, cls, ...rest) {
  // 4番目以降は子か属性の対象。要素（tagName のあるもの）は子としてappendし、素のオブジェクトは属性として扱う。
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (cls) node.className = cls;
  const put = item => {
    if (item == null) return;
    if (Array.isArray(item)) {for (const entry of item) put(entry); return;}
    if (typeof item === "object" && item.tagName !== undefined) {node.append(item); return;}
    if (typeof item === "object") {
      for (const [key, value] of Object.entries(item)) {
        const lower = key.toLowerCase();
        if (BLOCKED_EL_PROPS.has(lower) || (/^on[a-z]/.test(lower) && typeof value !== "function")) {
          throw new TypeError(`Blocked unsafe property in el(): ${key}`);
        }
        if (key in node) node[key] = value; else node.setAttribute(key, value);
      }
      return;
    }
    node.append(String(item));
  };
  for (const item of rest) put(item);
  return node;
}
// Symbols are local. The adjoining text carries the accessible name.
function icon(name) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg"), use = document.createElementNS(ns, "use");
  svg.setAttribute("class", "icon"); svg.setAttribute("aria-hidden", "true");
  use.setAttribute("href", "#i-" + name); svg.append(use);
  return svg;
}

// Keep optional controls in place. Reopening must preserve input, focus targets and listeners.
function boardTools(label, ...controls) {
  const toggle = el("summary", null, "button", icon("filter"), el("span", label, "board-tools-label"),
    el("span", "適用中", "board-tools-state", {hidden: true}), icon("chevron"));
  const tools = el("details", null, "board-options", toggle, el("div", null, "board-tools-content", controls));
  bindDisclosureEscape(tools);
  return tools;
}
// ``closes`` says whether the disclosure can be closed now: one laid out without its summary could not be opened again.
function bindDisclosureEscape(tools, scope = tools, closes = () => true) {
  scope.addEventListener("keydown", event => {
    if (!tools.open || !closes() || event.key !== "Escape" || event.isComposing || event.keyCode === 229 || event.defaultPrevented ||
        tools.checkVisibility?.() === false) return;
    event.preventDefault();
    event.stopPropagation();
    tools.open = false;
    tools.querySelector("summary").focus();
  });
}
// Wait for the native disclosure. Only the reader's own activation should
// scroll, since search, saved views and quoted items reveal specific passages.
function bindPostDisclosure(details) {
  bindDisclosureEscape(details);
  const reveal = () => {
    if (details.isConnected && details.open) details.scrollIntoView({block: "nearest", inline: "nearest"});
  };
  details.firstElementChild.onclick = () => {
    if (!details.open) details.addEventListener("toggle", reveal, {once: true});
  };
  return details;
}
// Move focus only. The directory decides which rows are visible and safe to visit.
function bindDirectoryArrows(host, next, alignment) {
  host.addEventListener("keydown", event => {
    if (!["ArrowDown", "ArrowUp"].includes(event.key) || event.defaultPrevented || event.isComposing || event.keyCode === 229 ||
        event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    const target = next(event.target, event.key === "ArrowDown");
    if (!target) return;
    event.preventDefault();
    target.focus({preventScroll: true});
    target.scrollIntoView({block: alignment?.(target) || "nearest", inline: "nearest"});
  });
}
function setBoardToolsActive(tools, active) {
  tools.querySelector(".board-tools-state").hidden = !active;
}

// A tap, Enter or Space opens the same short note. Keep warnings and required fields outside it.
let helpSequence = 0;
function actionHelp(label, explanation) {
  const note = el("span", explanation, "help-bubble", {role: "note"});
  const attrs = {"aria-label": label + "の説明"};
  if (typeof note.showPopover !== "function") {
    return el("details", null, "inline-help", el("summary", null, "help-trigger", attrs, icon("help")), note);
  }
  note.id = "help-" + ++helpSequence;
  note.popover = "auto";
  const button = el("button", null, "help-trigger", {
    type: "button", popovertarget: note.id, "aria-describedby": note.id, ...attrs,
  }, icon("help"));
  const help = el("span", null, "inline-help", button, note);
  // Moving into a scrollable explanation at large text sizes is still inside the help.
  help.addEventListener("focusout", event => {
    if (event.relatedTarget && !help.contains(event.relatedTarget) && note.matches(":popover-open")) note.hidePopover();
  });
  return help;
}

// A drawer may become a normal column on resize. Restore only the siblings we made inert.
const activeDialogs = new Map();
function setModal(panel, open) {
  if (activeDialogs.has(panel) === open) return;
  if (!open) {
    const {siblings, trap} = activeDialogs.get(panel);
    for (const sibling of siblings) sibling.inert = false;
    panel.removeEventListener("keydown", trap);
    panel.removeAttribute("aria-modal"); panel.removeAttribute("role");
    activeDialogs.delete(panel);
    return;
  }
  const siblings = [];
  for (let child = panel; child.parentNode && child !== document.body; child = child.parentNode) {
    for (const sibling of child.parentNode.children) {
      if (sibling === child || sibling.inert) continue;
      sibling.inert = true;
      siblings.push(sibling);
    }
  }
  const trap = event => {
    if (event.key !== "Tab" || event.defaultPrevented) return;
    const controls = [...panel.querySelectorAll("button, a[href], input, select, textarea, summary, [tabindex]")]
      .filter(node => !node.disabled && node.tabIndex >= 0 && node.getClientRects().length && !node.closest("[inert]"));
    const first = controls[0], last = controls.at(-1);
    if (!first || !controls.includes(document.activeElement) || document.activeElement === (event.shiftKey ? first : last)) {
      event.preventDefault();
      (event.shiftKey ? last : first)?.focus();
    }
  };
  activeDialogs.set(panel, {siblings, trap});
  panel.addEventListener("keydown", trap);
  panel.setAttribute("role", "dialog");
  panel.setAttribute("aria-modal", "true");
}
function reviewField(label, control, hint = "") {
  const row = el("label", null, "review-reason", el("span", label), control);
  if (hint) row.append(el("small", hint, "hc-quiet"));
  return row;
}

// The name a review control is shown under: a choice group's legend, else its own field label.
function reviewControlName(control) {
  const group = ["radio", "checkbox"].includes(control.type) && control.closest?.("fieldset")?.querySelector("legend");
  const host = !group && control.closest?.(".review-reason, .hc-field, label");
  const head = group || (host?.firstChild && host.firstChild !== control ? host.firstChild : host);
  return (head?.textContent || control.getAttribute?.("aria-label") || "").replace(/（[^）]*）$/, "").trim();
}
// A review control the browser would refuse, said the way formProblems says it on every other form.
function reviewIssueText(control) {
  const named = reviewControlName(control), label = named || "この項目", validity = control.validity || {};
  const dated = ["date", "month"].includes(control.type), day = value => value.replaceAll("-", "/");
  if (validity.customError) return control.validationMessage;
  if (validity.valueMissing) {
    if (control.type === "checkbox") return named ? `「${named}」に印を付けてください。` : "確認の印を付けてください。";
    const choose = dated || control.type === "radio" || control.tagName?.toLowerCase() === "select";
    return `${label}を${choose ? "選んで" : "入力して"}ください。`;
  }
  if (validity.rangeUnderflow) return dated ? `${label}は${day(control.min)}以降にしてください。` : `${label}は${control.min}以上にしてください。`;
  if (validity.rangeOverflow) return dated ? `${label}は${day(control.max)}以前にしてください。` : `${label}は${control.max}以下にしてください。`;
  return `${label}を確かめてください。`;
}
function reviewDate(label, day, {min = "", max = ""} = {}) {
  const input = el("input", null, "", {type: "date", value: day, required: true});
  if (min) input.min = min;
  if (max) input.max = max;
  return {input, node: reviewField(`${label}（必須）`, input)};
}
// Reserve at least two touch targets and their gap. With large text, let the title scroll
// before it can cover the reason being typed. Keep the patient's identity when it fits.
function fitReview(details, header, content) {
  const subject = header.querySelector(".review-subject"), notes = [...content.querySelectorAll("textarea")];
  const pager = details.querySelector(".review-pages");
  let available;
  function reveal(target) {
    // The tabpanel can take focus between pressing a label and releasing it.
    // Scrolling the panel itself then moves the label out from under the pointer.
    if (!target || target === content || !content.contains(target) || target.closest("dialog") !== details.closest("dialog")) return;
    // A centered checkbox can be visible while the last line of its label is still below the actions.
    const label = target.closest(".rx-confirm-periods");
    const field = label && label.offsetHeight <= available ? label : target;
    field.scrollIntoView({block: "nearest", inline: "nearest"});
  }
  // Native date controls can focus an internal segment while leaving the bottom of the field clipped.
  details.addEventListener("focusin", event => {
    if (details.scrollHeight > details.clientHeight) reveal(event.target);
  });
  const fit = () => {
    const height = details.clientHeight;
    const patient = subject && subject.offsetHeight <= height - 96 ? subject.offsetHeight : 0;
    const required = Math.max(96, ...notes.map(note => note.offsetHeight + 14));
    // Keep the existing page controls with the patient while reading an oversized item.
    // On short screens let the title, then the pager, scroll away before covering a field.
    const pages = pager && pager.offsetHeight + patient + required <= height ? pager.offsetHeight : 0;
    const keep = header.offsetHeight <= height - required - pages ? header.offsetHeight : patient;
    if (pager) pager.style.top = pages ? `${keep}px` : "auto";
    available = height - keep - pages - 4;
    for (const note of notes) note.style.maxHeight = `${Math.max(44, height - patient - 14)}px`;
    header.style.top = `${keep - header.offsetHeight}px`;
    details.style.scrollPaddingBlockStart = `${keep + pages + 4}px`;
    details.tabIndex = details.scrollHeight > details.clientHeight ? 0 : -1;
    reveal(document.activeElement);
  };
  const observer = new ResizeObserver(fit);
  for (const node of [details, header, content]) observer.observe(node);
  if (pager) observer.observe(pager);
  fit();
  return observer;
}
// Keyboards can shrink and pan the visible area without resizing the page.
// Leave ordinary layout changes to CSS and never follow a pinch-zoom gesture.
function watchVisibleArea(update) {
  const view = globalThis.visualViewport;
  if (!view) return;
  const sync = () => {
    const height = Math.floor(view.height);
    const gap = innerHeight - height;
    if (view.scale !== 1 || height <= 0 || gap <= 1) return update(null);
    const top = Math.max(0, Math.min(gap, Math.round(view.offsetTop)));
    update({height, top, bottom: gap - top});
  };
  const watch = new AbortController();
  for (const type of ["resize", "scroll"]) view.addEventListener(type, sync, {signal: watch.signal});
  watch.signal.addEventListener("abort", () => update(null), {once: true});
  sync();
  return watch;
}
function fitReviewViewport(dialog) {
  if (!dialog.querySelector("input, textarea, select")) return;
  return watchVisibleArea(area => {
    if (!area) {
      dialog.style.removeProperty("--review-space");
      dialog.style.insetBlock = "";
      return;
    }
    dialog.style.insetBlock = `${area.top}px ${area.bottom}px`;
    dialog.style.setProperty("--review-space", `${Math.max(1, area.height - 8)}px`);
  });
}
// One elapsed time per operation for this page only. Never retain input, patient IDs, or responses.
const batchTimes = {};
const batchNow = () => globalThis.performance?.now() ?? Date.now();
function batchDuration(ms, estimate = true) {
  if (estimate && ms < 1000) return "1秒未満";
  const seconds = estimate ? Math.ceil(ms / 1000) : Math.floor(ms / 1000);
  const minutes = Math.floor(seconds / 60), rest = seconds % 60;
  return (estimate ? "約" : "") + (minutes ? `${minutes}分` : "") + (rest || !minutes ? `${rest}秒` : "");
}
function batchEstimate(title, ...steps) {
  return el("p", null, "batch-estimate", el("strong", title), ...steps.map(text => el("span", text)));
}
async function batchStep(status, label, task) {
  const start = batchNow(), clock = el("span", "", "batch-clock", {role: "timer", "aria-live": "off"});
  status.textContent = label;
  status.append(clock);
  const timer = globalThis.setInterval?.(() => {
    if (!clock.isConnected) {clearInterval(timer); return;}
    clock.textContent = `　${batchDuration(batchNow() - start, false)}経過`;
  }, 1000);
  try {return await task();}
  finally {
    if (timer != null) clearInterval(timer);
    clock.remove();
  }
}

// A native dialog keeps focus on the decision even when opened above another panel.
// Return the entered reason or true only on an explicit submit. Esc always cancels.
let reviewSequence = 0;
// A review decides about the content it was opened from. Opened from the header, a drawer or another dialog, it
// does not depend on the page behind it.
function reviewOwner() {
  const page = typeof hc === "undefined" ? null : hc.page, focus = document.activeElement;
  return focus && focus !== document.body && !page?.contains(focus) ? null : page;
}
// A panel may leave before its screen, or remain mounted until the next screen paints.
function watchPanelRemoval(panel, onEnd, signal) {
  let observer;
  function disconnect() {
    observer?.disconnect();
    signal?.removeEventListener?.("abort", end);
  }
  function end() {
    disconnect();
    onEnd();
  }
  if (signal?.aborted) end();
  else {
    signal?.addEventListener?.("abort", end, {once: true});
    if (typeof MutationObserver === "function") {
      observer = new MutationObserver(() => {if (!panel.isConnected) end();});
      observer.observe(document.body, {childList: true, subtree: true});
    }
  }
  return {disconnect};
}
// Once that content is gone, accepting could change nothing: close the review and say so.
function watchReviewOwner(owner, dialog, notice = "画面を閉じたため、保存を中止しました。") {
  if (!owner?.isConnected || typeof MutationObserver === "undefined") return null;
  return watchPanelRemoval(owner, () => {
    if (!dialog.open) return;
    dialog.close();
    if (notice && !closingSession && hc.page?.isConnected) showNotice(notice);
  });
}
const RX_REVIEW_PAGE_ACTIONS = 10;
// Keep the original table, fields and controls. A page break can fall inside a prescription,
// but never between a drug and its dose, an item and its value, or a warning and its text.
function prescriptionReviewItems(content) {
  const blocks = [], items = [];
  let heading = null;
  for (const node of content.children) {
    if (node.hidden) continue;
    if (node.matches("h3") && node.nextElementSibling) {heading = node; continue;}
    const table = node.matches(".rx-table"), differences = node.matches(".rx-differences");
    const list = table ? node.querySelector("tbody") : node.matches(".kv") || differences ? node : null;
    const title = table ? "薬剤" : heading || differences ? "前回との違い" :
      node.matches(".kv") ? "処方情報" : node.querySelector('[name="prep_reason"]') ? "調剤方法" : "確認事項";
    const start = items.length;
    let rp;
    for (const [index, row] of [...(list?.children.length ? list.children : [node])].entries()) {
      let lead;
      if (table) {
        const cell = row.firstElementChild;
        if (!cell.matches(".hc-none")) rp = cell.textContent;
        else if (rp) {
          // The normal table suppresses a repeated RP and its shared instruction.
          // At the top of a new page the preceding row is no longer visible.
          const text = cell.textContent, number = rp, repeated = [...row.querySelectorAll(".rx-rp-repeat")];
          lead = first => {
            cell.textContent = first ? number : text;
            cell.classList.toggle("hc-none", !first);
            for (const td of repeated) td.classList.toggle("rx-rp-repeat", !first);
          };
        }
      }
      const corrections = row.querySelectorAll(".rx-review-jump").length;
      items.push({row, title, number: table || differences ? index + 1 : null, lead, table, corrections});
    }
    blocks.push({node, heading, start, end: items.length});
    heading = null;
  }
  let leading;
  const display = (first, end) => {
    if (leading !== items[first]?.lead) {
      leading?.(false);
      leading = items[first]?.lead;
      leading?.(true);
    }
    for (const block of blocks) {
      const hidden = block.start >= end || block.end <= first;
      if (block.node.hidden !== hidden) block.node.hidden = hidden;
      if (block.heading && block.heading.hidden !== hidden) block.heading.hidden = hidden;
      if (hidden) continue;
      for (let i = block.start; i < block.end; i++) {
        const away = i < first || i >= end;
        if (items[i].row.hidden !== away) items[i].row.hidden = away;
      }
    }
  };
  return {items, display};
}

function prescriptionReviewLabel(items) {
  const titles = new Map();
  for (const {title, number} of items) {
    if (!titles.has(title)) titles.set(title, []);
    if (number) titles.get(title).push(number);
  }
  return [...titles].map(([title, numbers]) => {
    if (!numbers.length) return title;
    const range = numbers.length === 1 ? numbers[0] : numbers[0] + "〜" + numbers.at(-1);
    return title + " " + range;
  }).join("・");
}

function fitPrescriptionReview(dialog, details, header, content, summary, seq) {
  // All error links remain available, including those pointing to another page.
  details.insertBefore(summary, content);
  const {items, display} = prescriptionReviewItems(content);
  const nav = el("div", null, "review-pages", {hidden: true});
  const back = el("button", "前へ", "button", {type: "button"});
  const next = el("button", "次へ", "button", {type: "button"});
  const position = el("span", null, "sr-only", {role: "status"});
  content.id = "review-content-" + seq;
  details.insertBefore(nav, content);
  // Keep the item across intermediate layouts, even when everything fits on one page.
  let pages = [], current = 0, anchor = 0, strip;
  function select(index, item = pages[index]?.first) {
    const page = pages[index];
    if (!page) return;
    current = index;
    anchor = item;
    display(page.first, page.end);
    for (const [i, tab] of [...strip.children].entries()) {
      tab.setAttribute("aria-selected", String(i === current));
      tab.tabIndex = i === current ? 0 : -1;
    }
    const tab = strip.children[index];
    content.setAttribute("aria-labelledby", tab.id);
    position.textContent = (index + 1) + " / " + pages.length + "ページ　" + page.label;
    const active = document.activeElement;
    back.disabled = index === 0;
    next.disabled = index === pages.length - 1;
    if ((active === back || active === next) && active.disabled) tab.focus({preventScroll: true});
    details.scrollTop = 0;
    tab.scrollIntoView({block: "nearest", inline: "nearest"});
  }
  back.onclick = () => select(current - 1);
  next.onclick = () => select(current + 1);
  for (const [i, {row}] of items.entries()) {
    if (row.querySelector("input, textarea, select, .rx-review-jump")) row.revealField = () => select(pages.findIndex(p => p.end > i), i);
  }
  // Bound the number of visible correction actions even on a tall display.
  // Keep a drug and its instructions together when the page changes.
  const pageLimit = first => {
    let count = 0;
    for (let i = first; i < items.length; i++) {
      count += items[i].corrections;
      if (count > RX_REVIEW_PAGE_ACTIONS && i > first) return i;
    }
    return items.length;
  };
  const fits = () => details.scrollHeight <= details.clientHeight;
  const geometry = () => [details, header, summary].flatMap(node => [node.clientWidth, node.clientHeight]).join("/");
  let measured;
  function fit() {
    if (!dialog.open || !details.clientHeight) return;
    // The observer also fires for the size we just measured when opening the dialog.
    if (measured === geometry()) return;
    const active = document.activeElement, onPager = nav.contains(active);
    const field = items.findIndex(item => item.row.contains(active));
    if (field >= 0) anchor = field;
    const previous = pages[current], scroll = details.scrollTop;
    pages = [];
    display(0, items.length);
    nav.hidden = true;
    dialog.classList.remove("review-paged");
    content.removeAttribute("role");
    content.removeAttribute("tabindex");
    content.removeAttribute("aria-labelledby");
    if ((fits() && pageLimit(0) === items.length) || items.length < 2) {
      measured = geometry();
      if (onPager || active === content) details.focus({preventScroll: true});
      return;
    }
    dialog.classList.add("review-paged");
    nav.hidden = false;
    nav.replaceChildren(back, next, position);
    // On a short screen just one drug may fill a page. Measure the visible
    // table once instead of repeatedly laying out the rest of a long prescription.
    const room = details.clientHeight - header.offsetHeight - nav.offsetHeight;
    const heights = items.map(item => item.table ? item.row.offsetHeight : 0);
    // Measure the real rows with the current font, wrapping and viewport. Keep a single
    // over-height item scrollable rather than clipping a long warning or direction.
    for (let first = 0; first < items.length;) {
      let end = first + 1, limit = pageLimit(first);
      if (heights[first]) {
        let used = heights[first];
        for (let i = end; i < limit && heights[i]; i++) {
          used += heights[i];
          if (used > room) {limit = i; break;}
        }
      }
      while (end < limit) {
        const middle = Math.ceil((end + limit) / 2);
        display(first, middle);
        if (fits()) end = middle;
        else limit = middle - 1;
      }
      // Start a new RP on the next page whenever the first rows would otherwise
      // be separated. A group that fills a whole page can continue on the next.
      if (items[end]?.lead) {
        let start = end;
        while (start > first && items[start].lead) start--;
        if (start > first) end = start;
      }
      pages.push({first, end, label: prescriptionReviewLabel(items.slice(first, end))});
      first = end;
    }
    current = pages.findIndex(page => page.end > anchor);
    strip = tabs(pages.map((page, i) => [i, (i + 1) + "　" + page.label]), current, select,
      {label: "処方の確認ページ", controls: content.id});
    [...strip.children].forEach((tab, i) => {tab.id = content.id + "-tab-" + i;});
    nav.replaceChildren(back, strip, next, position);
    // At a narrow width a partially visible drug range can look like a different number.
    if ([...strip.children].some(tab => tab.offsetWidth >= strip.clientWidth || tab.scrollWidth > tab.clientWidth)) {
      strip.classList.add("review-compact-tabs");
      [...strip.children].forEach((tab, i) => {
        tab.textContent = (i + 1) + " / " + pages.length + "頁";
        tab.title = pages[i].label;
        tab.setAttribute("aria-label", tab.textContent + "　" + pages[i].label);
      });
    }
    content.setAttribute("role", "tabpanel");
    content.tabIndex = 0;
    select(current, anchor);
    measured = geometry();
    // A single tall item may have been scrolled while Next still has focus.
    if (previous?.first === pages[current].first) details.scrollTop = scroll;
    if (onPager) {
      const keep = (active === back || active === next) && !active.disabled;
      const target = keep ? active : strip.children[current];
      // Space must not activate a page control hidden behind the sticky header.
      const box = target.getBoundingClientRect();
      const visible = box.top >= header.getBoundingClientRect().bottom && box.bottom <= details.getBoundingClientRect().bottom;
      (visible ? target : details).focus({preventScroll: true});
    } else if (field >= 0 || active === content) active.focus({preventScroll: true});
  }
  // Removing the pager can shrink the observed details. Wait until delivery is
  // complete and measure the latest layout once, before the next paint.
  let pending = false;
  const observer = new ResizeObserver(() => {
    if (pending || measured === geometry()) return;
    pending = true;
    requestAnimationFrame(() => {
      pending = false;
      fit();
    });
  });
  for (const node of [details, header, summary]) observer.observe(node);
  fit();
  return observer;
}

function reviewAction({title, fields, description = "", estimate = "", accept, acceptSize = null, reason = null, controls = [], collect = null,
  owner = reviewOwner(), prescriptionPages = false, decision = null, signal = null}) {
  if (signal?.aborted) return Promise.resolve(null);
  const seq = ++reviewSequence;
  const dialog = el("dialog", null, "action-review"), form = el("form");
  // The dialog names refused fields in its own summary, never in the browser's bubble.
  form.noValidate = true;
  const problems = formProblems(form);
  const heading = el("h2", title), cancel = el("button", "戻る", "button"), send = el("button", accept, "button button-primary");
  heading.id = `action-review-title-${seq}`;
  dialog.setAttribute("aria-labelledby", heading.id);
  // Keep the patient visible while the operator scrolls through evidence or fills in a reason.
  const header = el("div", null, "review-header", heading);
  const patient = fields[0]?.[0] === "患者" && fields[0][1];
  const medicalId = fields[1]?.[0] === "MCS ID" && fields[1][1];
  if (typeof patient === "string" && patient && (patient.length <= 48 || prescriptionPages)) {
    const subject = medicalId ? `${patient}（MCS ID ${medicalId}）` : patient;
    const identity = el("p", subject, "review-subject", {id: `action-review-subject-${seq}`});
    header.append(identity);
    dialog.setAttribute("aria-describedby", identity.id);
    fields = fields.slice(medicalId ? 2 : 1);
  }
  const details = el("div", null, "review-details", {role: "region", "aria-label": "確認内容"}, header);
  const evidence = el("div", null, "review-content");
  details.append(evidence);
  if (decision) evidence.append(...decision.evidence);
  if (estimate) evidence.append(estimate);
  if (fields.length) evidence.append(kv(prescriptionPages ? fields.map(([label, value, render]) =>
    [label, typeof render === "function" ? render() : value]) : fields));
  if (description) evidence.append(el("p", description));
  evidence.append(problems.summary, ...controls);
  form.append(details);
  const input = reason && el("textarea");
  if (input) {
    input.required = true; input.rows = 3; input.maxLength = reason.limit;
    input.value = reason.value || "";
    input.autocomplete = "off";
    input.oninput = () => input.setCustomValidity?.(input.value.trim() ? "" : "理由を入力してください。");
    evidence.append(reviewField(reason.label, input));
  }
  cancel.type = "button"; send.type = "submit";
  cancel.onclick = () => dialog.close();
  details.tabIndex = -1;
  details.autofocus = true;
  const actions = el("div", null, "review-actions", cancel, send);
  if (acceptSize) actions.append(el("span", null, "button review-accept-size", {"aria-hidden": "true", "data-label": acceptSize}));
  if (decision) {
    cancel.textContent = decision.cancel;
    decision.bind(send);
    form.append(el("div", null, "review-actions", decision.field, actions));
  } else form.append(actions);
  dialog.append(form);
  document.body.append(dialog);
  return new Promise(resolve => {
    let choice = null;
    dialog.onkeydown = event => {
      if (event.key === "Escape") event.stopPropagation();
      // Holding the shortcut that opened a prescription review cannot accept it.
      if (prescriptionPages && event.key === "Enter" && (event.repeat || event.ctrlKey || event.metaKey) &&
          !event.defaultPrevented && !event.isComposing && event.keyCode !== 229) event.preventDefault();
    };
    form.onsubmit = event => {
      event.preventDefault();
      if (send.disabled || signal?.aborted) return;
      if (input) input.oninput();
      // One problem per radio group: every radio of an unanswered group reports itself.
      const refused = [...form.querySelectorAll("input, textarea, select")]
        .filter(control => !control.disabled && control.checkValidity?.() === false)
        .filter((control, index, all) => control.type !== "radio" || all.findIndex(other => other.name === control.name) === index);
      if (input && !input.value.trim() && !refused.includes(input)) refused.push(input);
      if (prescriptionPages && refused.length) revealEditorField(refused[0]);
      if (problems.show(refused.map(control => ({input: control,
        text: control === input && !input.value.trim() ? "理由を入力してください。" : reviewIssueText(control)})))) return;
      // A rule that depends on several fields can use the same summary as a single refused control.
      choice = collect ? collect(problems) : input ? input.value.trim() : true;
      if (choice == null) return;
      dialog.close();
    };
    dialog.showModal();
    const viewport = fitReviewViewport(dialog);
    const pages = prescriptionPages && fitPrescriptionReview(dialog, details, header, evidence, problems.summary, seq);
    const observer = fitReview(details, header, evidence), watch = watchReviewOwner(owner, dialog);
    const returning = prescriptionPages && evidence.querySelector('[data-review-return="true"]');
    if (returning) {
      revealEditorField(returning);
      returning.focus({preventScroll: true});
      returning.scrollIntoView({block: "nearest"});
    }
    const dismiss = () => {if (dialog.open) dialog.close();};
    signal?.addEventListener("abort", dismiss, {once: true});
    dialog.onclose = () => {
      signal?.removeEventListener("abort", dismiss);
      watch?.disconnect();
      viewport?.abort();
      if (pages) pages.disconnect();
      observer.disconnect();
      dialog.remove();
      resolve(signal?.aborted ? null : choice);
    };
  });
}
// Section runtime: the one place that decides whether an answer still belongs to the section that asked for it.
// The generation stays a plain number at owner[key], so a screen can keep the value it was drawn with and compare
// it later. A read passes its own condition (the patient, the box) to `valid`; it is asked only while the
// generation still matches.
function sectionRuntime(owner, key) {
  let controller = null;
  // Follow what is shown now without starting a read of its own.
  function follow(valid = () => true) {
    const generation = owner[key];
    return () => generation === owner[key] && valid();
  }
  // Drop what is shown. The generation moves together with the abort: an aborted read is always a stale one and is
  // never shown as an error, and an answer that wins the abort race is dropped all the same.
  function cancel() {
    ++owner[key];
    try {controller?.abort();} catch {}
    controller = null;
  }
  // A newer read supersedes the one in flight, so the server is not left building an answer the page will drop.
  function begin(valid) {
    cancel();
    controller = globalThis.AbortController ? new AbortController() : null;
    return {signal: controller?.signal || null, current: follow(valid)};
  }
  return {begin, cancel, follow};
}
// A panel can refresh independently but must stop its reads with the screen.
function panelReads(screenSignal) {
  const reads = sectionRuntime({turn: 0}, "turn");
  screenSignal?.addEventListener?.("abort", reads.cancel, {once: true});
  return reads;
}
// Extend a fresh first page through the previously loaded range. New rows may
// sort into any page. Each reader validates its own scope and aborts stale work.
async function refillLoadedRange(page, cursor, ids, idOf, readMore, pastTail) {
  const remaining = new Set(ids), size = remaining.size, pageWidth = page.length;
  const cursors = new Set();
  let chunk = page, minimum = 1, unmatched = 0;
  while (cursor) {
    if (cursors.has(cursor) || !chunk.length) throw new Error("一覧の続きを照合できませんでした。");
    const prior = remaining.size;
    for (const item of chunk) remaining.delete(idOf(item));
    // A page of new items can precede the old tail. Use a stable sort boundary when
    // available, even if the tail was deleted. In reorderable feeds a short probe
    // may consist solely of an insertion. Allow a page's worth of consecutive misses.
    const noOverlap = remaining.size === prior;
    // The first page is the refresh itself, not a probe of the old range.
    unmatched = noOverlap && cursors.size ? unmatched + chunk.length : 0;
    if (!remaining.size || (page.length >= size &&
        (pastTail ? pastTail(chunk.at(-1)) : unmatched >= pageWidth))) break;
    cursors.add(cursor);
    const limit = Math.min(100, Math.max(minimum, remaining.size));
    // Avoid a long series of single-item reads when a burst lands just before the tail.
    minimum = noOverlap ? limit * 2 : 1;
    const next = await readMore(cursor, limit);
    if (!next) return null;
    chunk = next.items;
    page.push(...chunk);
    cursor = next.next_before || null;
  }
  return cursor;
}

// When an update removes the selected row, continue in the previous reading order.
// A new arrival at the same index is not necessarily the next item.
function survivingListRow(before, selected, after, key) {
  const index = before.indexOf(selected);
  if (index < 0) return null;
  const current = new Map([...after].map(row => [key(row), row]));
  const order = [...before.slice(index), ...before.slice(0, index).reverse()];
  const match = order.find(row => key(row) != null && current.has(key(row)));
  return match ? current.get(key(match)) : null;
}

// Prefer a focused row only when it is on screen. Otherwise follow the first
// visible row, never an off-screen selection that could have been reordered.
function visibleListAnchor(list, rows, element) {
  const area = list.getBoundingClientRect?.();
  if (!area?.height) return null;
  const top = Math.max(0, area.top), bottom = Math.min(globalThis.innerHeight, area.bottom);
  if (bottom <= top) return null;
  let first = null;
  for (const row of rows) {
    const node = element(row), rect = node.getBoundingClientRect();
    if (rect.bottom <= top) continue;
    if (rect.top >= bottom) break;
    const anchor = {row, restore(replacement, viewport) {
      if (replacement && viewport) viewport.scrollTop += replacement.getBoundingClientRect().top - rect.top;
    }};
    if (node.contains(document.activeElement)) return anchor;
    first ??= anchor;
  }
  return first;
}

// A redraw discards the control that held keyboard focus. Capture whether focus is inside before the swap; the
// returned function puts it on the replacement, and does nothing when the reader was elsewhere.
function holdFocus(container) {
  const held = Boolean(container?.contains(document.activeElement));
  return target => {if (held) target?.focus({preventScroll: true});};
}

// Disabling or replacing a control can return focus to body. Remember any intervening
// interaction, even if the new target also disappears before the request finishes.
function watchActionFocus(origin, {reading = false, owner = null, onCancel = null} = {}) {
  // A reader may scroll or activate a menu without moving focus.
  const events = reading ? ["focusin", "pointerdown", "touchstart", "wheel", "keydown", "visibilitychange"]
    : ["focusin", "pointerdown"];
  if (owner) events.push("click");
  let moved = false, observer;
  function finish() {
    observer?.disconnect();
    if (owner) globalThis.removeEventListener?.("blur", cancel);
    for (const type of events) document.removeEventListener(type, changed, true);
    return !moved && (!reading || !document.hidden) &&
      (!owner || owner.isConnected && document.hasFocus?.() !== false) &&
      (document.activeElement === origin || document.activeElement === document.body);
  }
  function cancel() {
    moved = true;
    if (owner) finish();
    onCancel?.();
  }
  function changed(event) {
    if (event.type === "focusin" && event.target === document.body) return;
    if (reading || !origin.contains(event.target)) cancel();
  }
  for (const type of events) document.addEventListener(type, changed, {capture: true, passive: true});
  if (owner) {
    globalThis.addEventListener?.("blur", cancel);
    // The new panel may still be detached until the screen is mounted later in this turn.
    if (typeof MutationObserver === "function") {
      observer = new MutationObserver(() => {if (!owner.isConnected) cancel();});
      observer.observe(document.body, {childList: true, subtree: true});
    }
  }
  return finish;
}
// Shared UI kit: every screen builds its chips, cards, key-value lists and tab strips from these.
function chip(text, tone = "") {return el("span", text, tone ? `chip chip-${tone}` : "chip");}
// A patient's tags as the server sent them for this screen. Nothing is drawn without one: no tag is not "none applies".
function tagChips(tags) {
  return Array.isArray(tags) && tags.length ? el("span", null, "chips", tags.map(name => chip(name))) : null;
}
function card(title, nodes = [], {wide = false, tone = "", actions = []} = {}) {
  const box = el("section", null, ["card", wide && "card-wide", tone && `card-${tone}`].filter(Boolean).join(" "));
  const head = el("div", null, "card-head");
  head.append(el("h3", title));
  if (actions.length) {const tools = el("div", null, "card-actions"); tools.append(...actions); head.append(tools);}
  box.append(head, ...nodes);
  return box;
}
// The same column headers and missing-value rules apply to MCS data and editable registers.
function rowTable(headers, {label = "", className = "hc-table"} = {}) {
  const table = el("table", null, `rows ${className}`), head = el("tr"), body = el("tbody");
  // Keep the table's semantics when narrow layouts use a grid for its rows.
  table.setAttribute("role", "table");
  if (label) table.setAttribute("aria-label", label);
  head.setAttribute("role", "row");
  for (const text of headers) {
    const cell = el("th", text);
    cell.scope = "col"; cell.setAttribute("role", "columnheader");
    if (!text) cell.setAttribute("aria-label", "操作");
    head.append(cell);
  }
  const thead = el("thead"); thead.append(head); table.append(thead, body);
  for (const group of [thead, body]) group.setAttribute("role", "rowgroup");
  return {table, body};
}
function plainRow(cells, {rowHeader = false} = {}) {
  const row = el("tr"); row.setAttribute("role", "row");
  for (const [index, value] of cells.entries()) {
    const heading = rowHeader && index === 0;
    const cell = el(heading ? "th" : "td");
    cell.setAttribute("role", heading ? "rowheader" : "cell");
    if (heading) cell.scope = "row";
    if (value?.nodeType || value?.tagName) cell.append(value);
    else if (value == null || value === "") {
      cell.textContent = "—";
      cell.className = "value-absent";
      cell.setAttribute("aria-label", "表示できる値なし");
    } else cell.textContent = String(value);
    row.append(cell);
  }
  return row;
}
function kv(pairs) {
  const list = el("dl", null, "kv");
  for (const [label, value] of pairs) {
    if (value == null || value === "") continue;
    const item = el("div");
    const dd = el("dd");
    if (typeof value === "object") dd.append(value); else dd.textContent = String(value);
    item.append(el("dt", label), dd);
    list.append(item);
  }
  return list;
}
// Manual activation keeps arrow navigation local even when a panel needs a network read.
function tabs(items, current, onPick, {label = "表示の切替", controls = ""} = {}) {
  const strip = el("div", null, "tabs");
  strip.setAttribute("role", "tablist");
  strip.setAttribute("aria-label", label);
  // A later read can add options without replacing a focused tab.
  const buttons = [];
  strip.appendTab = (key, title) => {
    const tab = el("button", title, "tab");
    tab.type = "button"; tab.tabIndex = key === current ? 0 : -1;
    tab.setAttribute("role", "tab");
    tab.setAttribute("aria-selected", String(key === current));
    if (controls) tab.setAttribute("aria-controls", controls);
    tab.onclick = () => onPick(key);
    strip.append(tab);
    buttons.push(tab);
    return tab;
  };
  for (const [key, title] of items) strip.appendTab(key, title);
  if (!buttons.some(button => button.tabIndex === 0) && buttons.length) buttons[0].tabIndex = 0;
  const selected = buttons.find(button => button.tabIndex === 0);
  function setStop(button) {
    for (const tab of buttons) tab.tabIndex = tab === button ? 0 : -1;
  }
  strip.addEventListener("focusout", event => {
    if (!strip.contains(event.relatedTarget)) setStop(buttons.find(tab => tab.getAttribute("aria-selected") === "true") || selected);
  });
  strip.onkeydown = event => {
    const index = buttons.indexOf(event.target), end = buttons.length;
    if (index < 0 || event.altKey || event.ctrlKey || event.metaKey) return;
    const next = {ArrowRight: (index + 1) % end, ArrowLeft: (index + end - 1) % end, Home: 0, End: end - 1}[event.key];
    if (next == null) return;
    event.preventDefault();
    setStop(buttons[next]);
    buttons[next].focus({preventScroll: true});
    // Pinned strips reveal the tab horizontally on focus. Scrolling the page
    // as well would shift the post being read on each arrow key.
    if (!strip.closest(".pinned")) buttons[next].scrollIntoView({block: "nearest", inline: "nearest"});
  };
  return strip;
}
// Redrawing a tab strip discards the button that held keyboard focus. Capture whether focus is
// inside the strip before the swap; the returned function puts it on the replacement's selected
// tab, so manual-activation arrow keys keep working (WAI-ARIA). The first draw holds nothing.
function captureTabStripFocus(container) {
  const restore = holdFocus(container?.querySelector(".tabs"));
  return strip => restore(strip?.querySelector('[aria-selected="true"]'));
}
// Peer groups of related content. Panels stay in the DOM when hidden, so an unfinished form is not discarded by switching tabs.
let panelSequence = 0;
function tabbedPanels(items, initial, {label = "表示の切替", onSelect = null} = {}) {
  const wrap = el("div", null, "tabbed-panels"), panels = new Map();
  let current = initial;
  const select = (key, notify = true) => {
    current = key;
    [...strip.children].forEach((button, index) => {
      const chosen = items[index][0] === key;
      button.setAttribute("aria-selected", String(chosen));
      button.tabIndex = chosen ? 0 : -1;
    });
    for (const [name, panel] of panels) panel.hidden = name !== key;
    if (notify) onSelect?.(key);
  };
  const strip = tabs(items.map(([key, title]) => [key, title]), initial, select, {label});
  wrap.append(strip);
  for (const [key, , nodes] of items) {
    const panel = el("div", null, "tabbed-panel");
    const button = strip.children[panels.size];
    panel.id = "tab-panel-" + ++panelSequence;
    button.id = panel.id + "-tab";
    button.setAttribute("aria-controls", panel.id);
    panel.setAttribute("aria-labelledby", button.id);
    panel.reveal = () => select(key);
    panel.setAttribute("role", "tabpanel");
    panel.append(...nodes);
    panels.set(key, panel);
    wrap.append(panel);
  }
  select(initial, false);
  return {node: wrap, select, current: () => current};
}
// One work/communication item as a compact row. Screens fill `badges`, `meta` and `actions` with their own words;
// the shape (patient, reason, time, actions, one activation path) stays the same so rows do not diverge by source.
function itemRow(item, {title = "", reason = "", time = null, badges = [], place = "", meta = "", actions = [], onOpen = null} = {}) {
  const row = el("article", null, "item-row");
  row.dataset.item = item?.item_id || item?.id || "";
  const head = el("div", null, "item-row-head"), patient = item?.patient_name || title || "患者不明";
  head.append(el("b", patient, "item-patient"), ...badges);
  if (place) head.append(el("span", place, "item-place"));
  const when = time == null ? "" : postTime(time);
  if (when) head.append(el("time", when, "item-time"));
  row.append(head);
  const text = reason || item?.reason || item?.summary || item?.body_text || "";
  if (text) row.append(el("p", text, "item-reason"));
  if (meta) row.append(el("p", meta, "item-meta"));
  if (actions.length) {const tools = el("div", null, "item-actions"); tools.append(...actions); row.append(tools);}
  if (onOpen) {
    row.tabIndex = 0; row.setAttribute("role", "button"); row.setAttribute("aria-label", `${patient}の詳細を開く`);
    const open = event => {
      for (let node = event.target; node && node !== row; node = node.parentNode) if (["button", "a", "input", "select", "textarea"].includes(node.tagName?.toLowerCase())) return;
      onOpen(item);
    };
    row.onclick = open;
    row.onkeydown = event => {if (event.target === row && (event.key === "Enter" || event.key === " ")) {event.preventDefault(); open(event);}};
  }
  return row;
}
// A native disabled button loses keyboard focus while the read is in flight.
// Keep it focusable and reject a second activation until the request finishes.
function bindReadButton(button, read, current = null) {
  button.type = "button";
  button.onclick = async () => {
    if (button.hidden || button.getAttribute("aria-disabled") === "true" || (current && !current())) return;
    const label = button.textContent;
    button.setAttribute("aria-disabled", "true");
    button.setAttribute("aria-busy", "true");
    button.textContent = "読み込み中…";
    button.focus({preventScroll: true});
    try {await read(label);} finally {
      if (button.textContent !== label) button.textContent = label;
      button.removeAttribute("aria-disabled");
      button.removeAttribute("aria-busy");
    }
  };
}
// A successful retry removes or hides the pressed button, and the browser then drops the focus on the page. The returned function
// puts it on the nearest visible part of the same screen. A reader who has moved the focus meanwhile is left alone.
function holdReadPlace(notice) {
  const parent = notice.parentNode, places = [];
  for (let node = parent; node && node !== document.body && node.id !== "panel-view"; node = node.parentNode) places.push(node);
  const shown = node => !node.hidden && node.offsetHeight !== 0;
  return () => {
    const active = document.activeElement, kept = parent?.isConnected && [...parent.children].includes(notice);
    // A button that was only hidden can keep the focus until the browser draws the page again.
    if (active !== document.body && !(kept && notice.contains(active))) return;
    if (kept && shown(notice) && !places.some(node => node.hidden)) return;
    let target = null;
    for (const place of places.filter(node => node.isConnected)) {
      if (shown(place)) {target ||= place; continue;}
      // An emptied or hidden part hands over to what stands before it, by its heading.
      let near = place.previousElementSibling;
      while (near && !shown(near)) near = near.previousElementSibling;
      target = near && (near.querySelector("h2, h3, h4") || near);
    }
    if (!target) return;
    // Failed again: the new button is where the reader was. A list drawn anew holds it in a new part, known by the same words.
    const problems = [...target.querySelectorAll(".read-problem")].filter(node => node !== notice);
    const problem = problems.find(node => node.problemLabel?.textContent === notice.problemLabel.textContent) ||
      (target === parent ? problems[0] : null);
    const again = problem?.querySelector("button");
    if (!again && target.getAttribute("tabindex") == null) target.tabIndex = -1;
    (again || target).focus({preventScroll: true});
  };
}
// A failed read can be repeated in place. Writes have their own result / unknown-state handling.
function readProblem(label, error, retry, current = null) {
  const notice = el("div", null, "read-problem"), message = el("div");
  message.setAttribute("role", "alert");
  notice.problemLabel = el("p", label);
  message.append(notice.problemLabel);
  if (error?.message) message.append(el("p", error.message));
  notice.append(message);
  if (retry) {
    const button = el("button", "もう一度読み込む", "text-button");
    bindReadButton(button, async () => {
      const resume = holdReadPlace(notice);
      await retry();
      resume();
    }, current);
    notice.append(button);
  }
  return notice;
}
function fail(error) {$("error").textContent = error.message || "表示できませんでした。「更新」を押してください。"; $("error").hidden = false;}
function clearPageError() {
  const banner = $("error");
  banner.hidden = true;
  banner.textContent = "";
}
// A same-origin POST that carries the staff session's CSRF token. Resolves to {ok, unknown, status, data}; data is {} when
// the reply is not JSON. A refusal the server answered (a code, or a bare 4xx from its gate) is definite. No connection, a bare
// 5xx (a proxy in front) or an unreadable success is `unknown`: the write may have happened, so the caller must not offer a new one.
async function csrfPost(route, body, csrf, options) {
  const {reply, ...result} = await csrfPostRaw(route, body, csrf, options);
  if (!reply) return {...result, data: {}};
  const data = await reply.json().catch(() => null);
  // A 2xx without a response object is not a receipt. Never treat an empty or contradictory
  // success as a saved change: discarding the editor's identity could turn the next save into a create.
  const answered = data && typeof data === "object" && !Array.isArray(data) && Object.keys(data).length;
  const unknown = reply.ok ? !answered || Boolean(data.error) || data.ok === false : !data?.error && reply.status >= 500;
  return {ok: reply.ok && !unknown, unknown, status: reply.status, data: data || {}};
}
// Browsers may include the address in a print footer. Keep the original route in memory only
// while a document is open. Relative background requests still need the actual workspace.
let printReturn = null;
function workspaceRequest(path) {
  return printReturn ? new URL(path, printReturn).href : path;
}
function concealPrintAddress() {
  if (!globalThis.location?.href) return true;
  try {
    const original = new URL(location.href);
    history.replaceState(null, "", "/");
    printReturn = original;
    return true;
  } catch {
    return false;
  }
}
function restorePrintAddress() {
  if (!printReturn) return;
  history.replaceState(null, "", printReturn.href);
  printReturn = null;
}

// An obsolete page may be open after a restart or a change of browser registration.
// A read can be repeated once after a verified refresh. Never replay a write, including sign-out.
const screenChanged = "画面の接続情報が変わり、操作は反映されませんでした。内容を確認し、もう一度操作してください。";
async function workspaceFetch(route, options = {}) {
  const read = !options.method || options.method === "GET";
  // WebKit reports Origin: null for a same-origin mode POST under no-referrer.
  // Permit only relative API names. The page also forbids base URLs and off-site connections.
  if (!read && (options.method !== "POST" || typeof route !== "string" ||
      !/^api\/(?:hc|ops)\/[a-z][a-z0-9_-]*(?:[./][a-z][a-z0-9_-]*)*$/.test(route))) {
    throw new TypeError("操作先を確認できません。");
  }
  const scoped = typeof hc !== "undefined" && hc.resident && hc.user && route.startsWith("api/") && !/^api\/session(?:\?|$)/.test(route);
  const send = () => fetch(workspaceRequest(route), {
    ...options, cache: "no-store", credentials: "same-origin", referrerPolicy: "no-referrer",
    mode: read ? "same-origin" : "cors", redirect: "error",
    headers: scoped && read ? {...options.headers, "X-MCS-CSRF": hc.csrf} : options.headers
  });
  const readSignal = read ? options.signal : null;
  const request = () => reachServer(send, read, readSignal);
  const session = reply => {
    requireActiveRead(readSignal);
    return reply.status === 403 ? reply.headers?.get?.("X-MCS-Session") : null;
  };
  let reply = await request();
  if (scoped && session(reply) === "refresh") {
    if (await checkResidentSession() && read) reply = await request();
  }
  // A refusal for a single record or action must not discard the reader's other work.
  // Only this answer ends the login; a shared PC also drops its local unlock value.
  if (session(reply) === "required") endResidentSession();
  return reply;
}

// One connection state for every request. An update restart or a dropped network is said once, in a band
// that tries again by itself. A newer server build offers a reload; neither ever discards an open editor.
const connection = {recovery: null, lost: false, outages: 0, missedRead: false, timer: null, delay: 5000, build: null, newer: false, timeouts: 0};
const connectionRetryMs = 5000, connectionMaxRetryMs = 20000;
function scheduleReconnect() {
  if (!connection.lost || closingSession || connection.timer || document.hidden) return;
  connection.timer = setTimeout(reconnect, connection.delay || connectionRetryMs);
}
// A proxy in front answers 502/504 while the board itself is stopped.
function workspaceProxyUnavailable(status) {
  return status === 502 || status === 504;
}
// A cancelled GET can still settle before fetch observes the abort. Its result belongs
// to the old screen, including any connection or session signal on the response.
function requireActiveRead(signal) {
  // A deadline on the current screen still counts toward the connection retry.
  if (signal?.aborted && signal.reason?.name !== "TimeoutError") {
    throw signal.reason || new DOMException("Read cancelled", "AbortError");
  }
}
async function reachServer(send, read, readSignal) {
  requireActiveRead(readSignal);
  const recovery = connection.recovery;
  let reply;
  try {reply = await send();}
  catch (error) {
    requireActiveRead(readSignal);
    if (error?.name === "TimeoutError") {
      connection.timeouts += 1;
      if (connection.timeouts >= 2) connectionFailed(read);
    } else if (error?.name !== "AbortError") {
      connection.timeouts = 0;
      connectionFailed(read);
    }
    throw error;
  }
  requireActiveRead(readSignal);
  connection.timeouts = 0;
  if (workspaceProxyUnavailable(reply.status)) connectionFailed(read);
  else if (recovery === connection.recovery) connectionRestored();
  return reply;
}
function connectionBand(text, ...actions) {
  let band = $("connection-band");
  if (!band) {
    band = el("div", null, "connection-band", {id: "connection-band", role: "status"});
    $("error").before(band);
  }
  band.replaceChildren(el("p", text), ...actions);
  band.hidden = false;
  return band;
}
function hideConnectionBand() {
  const band = $("connection-band");
  if (band && !connection.newer) band.hidden = true;
}
// The band says whose side lost the connection when the browser knows, and offers one try now.
function waitingBand() {
  if (connection.newer) return;
  const offline = globalThis.navigator?.onLine === false;
  const retry = el("button", "今すぐ再試行", "button", {type: "button"});
  retry.onclick = () => retryConnection(retry);
  connectionBand(offline ? "この端末がオフラインです。電波やWi-Fiを確認してください。"
    : "接続を待っています。自動で再接続を試みます。", retry);
}
async function retryConnection(button) {
  if (!connection.lost || closingSession || button.disabled) return;
  button.disabled = true;
  clearTimeout(connection.timer);
  connection.timer = null;
  connection.delay = connectionRetryMs;
  try {await reconnect();} finally {
    button.disabled = false;
    if (connection.lost && !connection.newer) waitingBand();
  }
}
function connectionFailed(read) {
  if (read) connection.missedRead = true;
  if (connection.lost) return;
  connection.lost = true;
  connection.outages++;
  connection.recovery = {};
  connection.delay = connectionRetryMs;
  waitingBand();
  scheduleReconnect();
}
async function reconnect() {
  connection.timer = null;
  if (!connection.lost || closingSession || document.hidden) return;
  // The session answer carries no patient rows and names the running build.
  try {
    if (hc.resident && hc.user) await checkResidentSession({fresh: true});
    else await api("session");
  } catch { /* Still unreachable: try again below. */ }
  if (connection.lost && !closingSession && !connection.timer) {
    connection.delay = Math.min(connectionMaxRetryMs, (connection.delay || connectionRetryMs) * 2);
    scheduleReconnect();
  }
}
function connectionRestored() {
  if (!connection.lost) return;
  connection.lost = false;
  connection.delay = connectionRetryMs;
  if (connection.timer) clearTimeout(connection.timer);
  connection.timer = null;
  const missed = connection.missedRead;
  connection.missedRead = false;
  // The reply that proved the connection is answered first; the screen follows after it.
  const recovery = connection.recovery;
  setTimeout(() => {if (recovery === connection.recovery) afterReconnect(missed);}, 0);
}
document.addEventListener?.("visibilitychange", () => {
  if (!document.hidden && connection.lost && !closingSession && !connection.timer) {
    connection.delay = connectionRetryMs;
    reconnect();
  }
});
// The browser's own word on the network: say it at once and, when it is back, ask without waiting for the timer.
globalThis.addEventListener?.("offline", () => {if (connection.lost) waitingBand();});
globalThis.addEventListener?.("online", () => {
  if (!connection.lost || closingSession || document.hidden) return;
  waitingBand();
  clearTimeout(connection.timer);
  connection.timer = null;
  connection.delay = connectionRetryMs;
  reconnect();
});
// Only a current foreground render can retire the notice, even before its deferred callback runs.
function screenReadSucceeded(recovery) {
  if (!recovery || recovery !== connection.recovery || connection.lost || closingSession || connection.newer) return;
  connection.recovery = null;
  hideConnectionBand();
}
function afterReconnect(missed) {
  if (connection.lost || closingSession) return;
  if (!missed || connection.newer) return screenReadSucceeded(connection.recovery);
  // Re-read what failed while the server was away, unless that would move the reader or drop an entry.
  const editing = hasEditors(document.body) || pageDrafts.size;
  const directory = () => $("staff-workspace-body")?.retryDirectory;
  const automatic = !editing && !directory() && !readingSnapshot();
  // The chat deck re-reads in place: a full screen re-read would drop the columns' windows.
  if (automatic && hc.mode !== "chats") {
    hideConnectionBand();
    return Promise.resolve(rereadScreen()).catch(fail);
  }
  const again = el("button", "もう一度読み込む", "button", {type: "button"});
  const recovery = connection.recovery;
  again.onclick = () => {
    const view = hc.view;
    const current = () => view === hc.view && recovery === connection.recovery &&
      !connection.lost && !closingSession && !connection.newer;
    if (!current() || !again.isConnected) return;
    // A directory retry owns its pending read and cannot retire other missed reads.
    const retry = directory();
    if (retry) return retry(current).catch(fail);
    const canReload = todayReloadGuard(hc.mode);
    if (!canReload()) return;
    return leaveEditors(document.body, async () => {
      // Queued deck reads and handled timeline failures resolve without confirming a render.
      if (hc.mode === "chats") return retryChatAfterReconnect(current);
      const reading = rereadScreen();
      const restoredView = hc.view;
      const timeline = hc.mode === "patients" && hc.patientView === "mcs" && !state.panel && !state.query;
      await reading;
      if (!timeline && restoredView === hc.view) screenReadSucceeded(recovery);
    }, {current: () => current() && canReload()}).catch(fail);
  };
  connectionBand(editing ? "接続が戻りました。入力中の内容はそのまま残しています。" : "接続が戻りました。", again);
  // readingSnapshot cannot see a chat column's own scroll position. The deck's periodic check can:
  // it adopts a newer generation only while no column is read back (chatReadingHistory) and
  // retries by itself only the shown columns whose first page never loaded. A successful
  // retry retires the notice; anything else keeps the explicit button.
  if (automatic) return Promise.resolve(pollSnapshotGeneration()).catch(fail);
}
function rereadScreen() {
  clearPageError();
  if (typeof restoreScreenFromHash === "function" && document.body.dataset.mode) return restoreScreenFromHash();
  // The first screen never opened, so nothing on it can be lost.
  location.reload();
}
// The first session answer names the build this page came with. A different one after a restart
// means the scripts on this page are older than the server.
function noteServerBuild(build) {
  if (typeof build !== "string" || !build) return;
  if (connection.build == null) {connection.build = build; return;}
  if (build === connection.build || connection.newer) return;
  connection.newer = true;
  const reload = el("button", "再読み込み", "button", {type: "button"});
  reload.onclick = () => leaveEditors(document.body, () => location.reload(), {reloading: true}).catch(fail);
  connectionBand("まちそいが新しい版に更新されました。「再読み込み」を押すと新しい版で開きます。", reload);
}

// Keep the same origin, CSRF and failure policy for file transfer, JSON forms and downloads.
async function csrfPostRaw(route, body, csrf, {binary = false, keepalive = false, signal = null, scanPatient, scanId} = {}) {
  let reply;
  try {
    reply = await workspaceFetch(route, {method: "POST", redirect: "error",
      ...(keepalive ? {keepalive: true, signal: globalThis.AbortSignal?.timeout?.(5000)} : signal ? {signal} : {}),
      headers: {"Content-Type": binary ? "application/octet-stream" : "application/json", "X-MCS-CSRF": csrf,
        ...(binary && scanPatient ? {"X-MCS-Patient": String(scanPatient), ...(scanId ? {"X-MCS-Scan": scanId} : {})} : {})},
      body: binary ? body : JSON.stringify(body)});
  } catch {
    return {ok: false, unknown: true, status: 0, reply: null};
  }
  return {ok: reply.ok, unknown: false, status: reply.status, reply};
}

// Runs step(attempt) now and again every `interval` ms until a step returns true. A step ends its own polling (a result, or running out of attempts).
function pollUntil(step, interval = 4000, attempt = 0) {
  Promise.resolve(step(attempt)).then(done => {if (!done) setTimeout(() => pollUntil(step, interval, attempt + 1), interval);});
}
