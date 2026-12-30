"use strict";
const assert = require("node:assert/strict");
const {Element, StubEvent, document, sandbox, button, settle, listeners} = require("../runtime");
const {rxWorkspaceHarness, rxElectronicLine, rxPreviousRecord, rxChecked} = require("../rx_support");
const {whenPharmacy, collected} = require("../registry");

// Lay out real grid nodes in the DOM stub. Coordinates are viewport-relative,
// so scrolling must not change the computed start or end of the next page.
function withPages(perRp, check) {
  const h = rxWorkspaceHarness();
  const before = {observer: sandbox.ResizeObserver, active: document.activeElement};
  let resize, stopped = false, api;
  try {
    sandbox.ResizeObserver = class {
      constructor(callback) {resize = callback;}
      observe() {}
      disconnect() {stopped = true;}
    };
    const lines = Array.from({length: 60}, (_, n) => rxElectronicLine("合成錠" + (n + 1), {rp_no: 1 + Math.floor(n / perRp)}));
    const grid = h.run("rxGrid")({lines, rp_numbers: lines.map(line => line.rp_no)});
    const form = new Element("form"), port = new Element("div"), controls = new Element("div");
    form.append(controls, port);
    port.append(grid.table);
    port.clientHeight = 300;
    port.clientTop = 0;
    port.getBoundingClientRect = () => ({top: 0});
    grid.table.getBoundingClientRect = () => ({top: -port.scrollTop});
    function measure(expanded = null) {
      let top = 20;
      for (const rp of grid.table.querySelectorAll("tbody")) for (const row of rp.children) {
        const y = top;
        const height = row.hidden ? 0 : row === expanded ? 300 : row.matches(".rx-drug") ? 40 : 60;
        row.getBoundingClientRect = () => ({top: y - port.scrollTop, bottom: y + height - port.scrollTop, height});
        top += height;
      }
    }
    measure();
    api = h.run("rxTablePages")(form, grid, controls);
    const visible = row => !row.dataset.pageAway;
    const focus = input => {
      input.focus();
      input.dispatchEvent(new StubEvent("focusin", {bubbles: true}));
    };
    check({h, grid, port, api, measure, focus, resize, visible, form, prev: controls.querySelector(".rx-page-prev"),
      next: controls.querySelector(".rx-page-next"), range: controls.querySelector(".rx-page-range")});
    form.isConnected = false;
    resize();
    assert.ok(stopped);
    assert.equal(port.handlers.scroll.size, 0);
    assert.equal(form.handlers.focus.size, 0);
    assert.equal(grid.table.handlers.focusin.size, 0);
  } finally {
    api?.disconnect();
    document.activeElement = before.active;
    if (before.observer) sandbox.ResizeObserver = before.observer; else delete sandbox.ResizeObserver;
    h.restore();
  }
}

function addPrescriptionHeader(form, grid) {
  form.grid = grid;
  for (const name of ["issued_on", "received_at", "start_all"]) {
    form.append(Object.assign(new Element("input"), {name, value: "2026-12-20"}));
  }
}

function checkRpPages() {
  withPages(2, ({h, form, grid, port, prev, next, range, visible, resize, focus, api}) => {
    const rows = grid.rows(), before = JSON.stringify(grid.collect());
    assert.equal(prev.parentNode.dataset.singlePage, "false");
    port.clientHeight = 8000;
    resize();
    assert.equal(prev.parentNode.dataset.singlePage, "true");
    assert.ok(rows.every(visible));
    port.clientHeight = 300;
    resize();
    assert.equal(prev.parentNode.dataset.singlePage, "false");
    const draft = h.run("rxDraftRows")(form, grid);
    const field = form.querySelector('[name="rx_rows"]'), snapshot = field.value;
    const seen = [];
    assert.equal(prev.getAttribute("aria-disabled"), "true");
    for (let i = 0; i < 15; i++) {
      assert.equal(port.scrollTop, i * 280);
      assert.equal(port.dataset.rxPages, "fit");
      for (const rp of grid.rps()) {
        const active = visible(rp.usageRow);
        assert.ok(grid.rowsOf(rp).every(row => visible(row) === active));
      }
      seen.push(...rows.filter(visible));
      next.click();
    }
    assert.ok(seen.length === 60 && seen.every((row, i) => row === rows[i]));
    assert.equal(next.getAttribute("aria-disabled"), "true");
    assert.match(range.textContent, /薬57〜60.*15\/15/);
    assert.equal(JSON.stringify(grid.collect()), before);
    assert.ok(rows.every(row => form.contains(row) && h.run("rxShown")(row.inputs.drug_name, form)));
    prev.click();
    assert.equal(port.scrollTop, 13 * 280);
    const restore = api.bookmark();
    focus(rows[13].inputs.amount);
    assert.equal(port.scrollTop, 3 * 280);
    port.clientHeight = 0; resize();
    restore();
    document.activeElement = prev;
    port.clientHeight = 160; resize();
    assert.ok(visible(rows[52]) && !visible(rows[13]), "restore the same row across a hidden tab and a narrower page");
    focus(rows[13].inputs.amount);
    port.clientHeight = 160; resize();
    assert.equal(port.scrollTop, 6 * 140);
    assert.ok(visible(rows[13]) && visible(grid.rps()[6].usageRow));
    port.scrollTop++;
    port.dispatchEvent(new StubEvent("scroll"));
    assert.equal(port.scrollTop, 6 * 140);
    assert.equal(JSON.stringify(grid.collect()), before);
    draft.sync();
    assert.equal(field.value, snapshot);
    // A field outside the current page remains an ordinary validation target.
    addPrescriptionHeader(form, grid);
    const last = rows.at(-1);
    assert.ok(!visible(last));
    last.inputs.amount.value = "";
    const issue = h.run("rxProblems")(form).find(problem => problem.input === last.inputs.amount);
    assert.ok(issue);
    focus(issue.input);
    assert.ok(visible(last));
  });
}

function checkSplitRpPages() {
  withPages(60, ({grid, port, range, visible, api, focus, measure}) => {
    const rows = grid.rows(), rp = grid.rps()[0];
    port.clientHeight = 180;
    focus(rows.at(-1).inputs.drug_name);
    assert.ok(visible(rows.at(-1)) && visible(rp.usageRow), "keep the final drug beside its directions");
    assert.match(range.textContent, /剤1の続き/);
    assert.ok(!visible(grid.pendingRow()), "no disabled spare page at the 60-drug limit");
    grid.removeRow(rows.at(-1));
    measure();
    focus(grid.pendingRow().inputs.drug_name);
    assert.ok(visible(grid.pendingRow()));
    grid.undo();
    measure();
    focus(rows.at(-1).inputs.drug_name);
    assert.ok(visible(rows.at(-1)) && !visible(grid.pendingRow()));
    const huge = rows[2];
    measure(huge);
    api.refresh(huge);
    assert.equal(port.dataset.rxPages, "scroll");
    assert.equal(port.scrollTop, 80);
    port.scrollTop = 500;
    port.dispatchEvent(new StubEvent("scroll"));
    assert.equal(port.scrollTop, 220);
    const notice = new Element("span"), input = huge.inputs.amount;
    notice.className = "rx-diff";
    huge.querySelector(".rx-c-name").append(notice);
    let start = 228;
    notice.getBoundingClientRect = () => ({top: start - port.scrollTop, bottom: start + 40 - port.scrollTop});
    input.getBoundingClientRect = () => ({top: 280 - port.scrollTop, bottom: 324 - port.scrollTop});
    focus(input);
    assert.equal(port.scrollTop, 208, "keep the wrapped change above the amount in view");
    start = 100;
    port.scrollTop = 220;
    api.refresh(input);
    assert.equal(port.scrollTop, 220, "a long notice must not displace the focused field");
    measure();
    api.refresh(huge);
    assert.equal(port.dataset.rxPages, "fit");
    // A changed 221 slot can be at the bottom of a long breakdown.
    huge.openMore();
    huge.amountRow.querySelector(".rx-portions").revealField();
    measure(huge.amountRow);
    const slot = huge.portions[2], label = slot.parentNode, note = label.querySelector(".rx-portion-note");
    note.hidden = false;
    const bounds = (top, bottom) => () => ({top: top - port.scrollTop, bottom: bottom - port.scrollTop, height: bottom - top});
    huge.moreLabel.getBoundingClientRect = bounds(190, 210);
    slot.getBoundingClientRect = bounds(260, 304);
    note.getBoundingClientRect = bounds(306, 328);
    label.getBoundingClientRect = bounds(240, 350);
    focus(slot);
    assert.equal(port.scrollTop, 170, "keep the slot, original amount and error together when they fit");
    port.clientHeight = 110;
    api.refresh(slot);
    assert.equal(port.scrollTop, 218, "keep the original amount below the field when the full label is too tall");
    port.clientHeight = 95;
    port.scrollTop = 230;
    api.refresh(slot);
    assert.equal(port.scrollTop, 220, "the caption and input take priority over the original amount");
    port.clientHeight = 110;
    // Even a multi-line name must leave the slot and drug number visible.
    const identification = label.querySelector(".rx-portion-drug");
    huge.moreLabel.textContent = huge.drugLabel + " " + "合成錠".repeat(10);
    label.getBoundingClientRect = () => bounds(identification.lastChild.style.display === "none" ? 240 : 180, 350)();
    api.refresh(slot);
    assert.equal(identification.firstChild.style.display, "");
    assert.equal(identification.firstChild.textContent, huge.drugLabel);
    assert.equal(identification.lastChild.style.display, "none");
    assert.equal(identification.lastChild.textContent, huge.moreLabel.textContent);
    // The input and original amount already fit with the name, but not the error.
    port.clientHeight = 140;
    label.getBoundingClientRect = () => bounds(identification.lastChild.style.display === "none" ? 240 : 210, 350)();
    api.refresh(slot);
    assert.equal(identification.firstChild.style.display, "", "use the numbers to fit the error as well");
    assert.equal(identification.lastChild.style.display, "none");
    assert.ok(label.getBoundingClientRect().bottom <= port.clientHeight);
    // Keep the full name if shortening it cannot reveal anything else.
    port.clientHeight = 110;
    label.getBoundingClientRect = bounds(240, 350);
    api.refresh(slot);
    assert.equal(identification.lastChild.style.display, "");
    note.getBoundingClientRect = bounds(306, 380);
    port.scrollTop = 120;
    api.refresh(slot);
    assert.equal(port.scrollTop, 194, "never push the focused field out of view");
  });
}

function checkSameNameAcrossRps() {
  withPages(1, ({grid, port, measure, focus}) => {
    const rows = grid.rows().slice(0, 3);
    for (const row of rows) {
      row.inputs.drug_name.value = "合成錠";
      row.inputs.drug_name.dispatchEvent(new StubEvent("input", {bubbles: true}));
      row.openMore();
      row.amountRow.querySelector(".rx-portions").revealField();
    }
    port.clientHeight = 140;
    for (const index of [0, 1, 2, 1, 0]) {
      const row = rows[index], slot = row.portions[1], field = slot.parentNode;
      const expected = "剤" + (index + 1) + " 薬剤1";
      assert.equal(row.moreLabel.textContent, expected + " 合成錠");
      measure(row.amountRow);
      row.moreLabel.getBoundingClientRect = () => ({top: 0});
      field.getBoundingClientRect = () => ({top: 180, bottom: 290});
      focus(slot);
      const copy = field.querySelector(".rx-portion-drug");
      assert.equal(copy.lastChild.textContent, row.moreLabel.textContent);
      assert.equal(copy.lastChild.style.display, "");
      assert.equal(copy.firstChild.textContent, expected);
      assert.equal(slot.getAttribute("aria-label"), expected + " 2回目の量");
    }
  });
}

function withPageViewport(perRp, check) {
  const viewport = Object.assign(new Element("viewport"), {height: 340, offsetTop: 0});
  const panel = new Element("div"), frames = [];
  const {visualViewport, scroller, readingEdge, requestAnimationFrame} = sandbox;
  try {
    sandbox.visualViewport = viewport;
    sandbox.scroller = () => panel;
    sandbox.readingEdge = () => 87;
    withPages(perRp, page => {
      const {form, port} = page;
      sandbox.requestAnimationFrame = callback => frames.push(callback);
      form.fitWorkspace = () => {};
      form.style.getPropertyValue = () => "481px";
      form.scrollHeight = 1200;
      port.getBoundingClientRect = () => ({top: 200 - panel.scrollTop});
      const bounds = (top, bottom) => () => {
        const offset = port.getBoundingClientRect().top - port.scrollTop;
        return {top: offset + top, bottom: offset + bottom, height: bottom - top};
      };
      check({...page, viewport, panel, bounds, frames});
    });
  } finally {
    Object.assign(sandbox, {visualViewport, scroller, readingEdge, requestAnimationFrame});
  }
}

function checkCountViewport() {
  for (const name of ["days", "times"]) withPageViewport(1, ({h, grid, form, port, measure, focus, viewport, frames, bounds, panel, api}) => {
    const rp = grid.rps()[1], input = rp.inputs[name], field = input.parentNode;
    rp.inputs.days.value = "";
    rp.inputs.form.value = name === "days" ? "1" : "2";
    rp.inputs.form.dispatchEvent(new StubEvent("input", {bubbles: true}));
    assert.equal(field.hidden, false);
    addPrescriptionHeader(form, grid);
    const issue = h.run("rxProblems")(form).find(item => item.input === input);
    assert.ok(issue);
    h.run("formProblems")(form).show([issue], {focus: false});
    const problem = field.querySelector(".field-problem"), unit = field.querySelector(".rx-unit");
    assert.equal(unit.textContent, name === "days" ? "日分" : "回分");
    measure(rp.usageRow);
    port.clientHeight = 320;
    viewport.height = 454;
    rp.head.getBoundingClientRect = bounds(160, 240);
    input.getBoundingClientRect = bounds(310, 354);
    unit.getBoundingClientRect = bounds(359, 384);
    problem.getBoundingClientRect = bounds(389, 444);
    field.getBoundingClientRect = bounds(310, 444);
    focus(input);
    frames.shift()();
    assert.equal(problem.getBoundingClientRect().bottom, viewport.height, name + ": include the wrapped unit and reason");
    assert.ok(rp.head.getBoundingClientRect().top >= 87);
    const resize = height => {
      viewport.height = height;
      viewport.dispatchEvent(new StubEvent("resize"));
      frames.shift()();
    };
    // A short page scrolls independently below its column header.
    port.clientHeight = 180;
    resize(238);
    const number = field.querySelector(".rx-count-rp");
    assert.equal(number.textContent, "剤2");
    assert.equal(number.getAttribute("aria-hidden"), "true");
    assert.ok(input.getBoundingClientRect().top >= 87 && problem.getBoundingClientRect().bottom <= viewport.height);
    assert.ok(input.getBoundingClientRect().top >= port.getBoundingClientRect().top + 20);
    assert.ok(problem.getBoundingClientRect().bottom <= port.getBoundingClientRect().top + port.clientHeight);
    resize(180);
    assert.ok(input.getBoundingClientRect().top >= 87 && unit.getBoundingClientRect().bottom <= viewport.height);
    assert.ok(problem.getBoundingClientRect().bottom > viewport.height);
    panel.scrollTop += problem.getBoundingClientRect().bottom - viewport.height;
    viewport.dispatchEvent(new StubEvent("scroll"));
    assert.equal(frames.length, 0);
    assert.equal(problem.getBoundingClientRect().bottom, viewport.height);
    port.clientHeight = 320;
    resize(454);
    assert.equal(field.querySelector(".rx-count-rp"), null);
    assert.ok(rp.head.getBoundingClientRect().top >= 87 && problem.getBoundingClientRect().bottom <= viewport.height);
    assert.ok(document.activeElement === input);
    resize(238);
    assert.ok(field.contains(number));
    input.value = "3";
    input.dispatchEvent(new StubEvent("input", {bubbles: true}));
    api.refresh(input);
    assert.equal(field.querySelector(".field-problem"), null);
    assert.equal(field.querySelector(".rx-count-rp"), null);
  });
}

function checkScheduleViewport() {
  withPageViewport(1, ({h, form, grid, focus, api, panel, bounds, frames, resize, viewport}) => {
    const input = grid.rps()[1].inputs.days, box = new Element("section");
    input.getBoundingClientRect = bounds(250, 294);
    focus(input);
    frames.shift()();
    const status = new Element("p"), result = new Element("div"), summary = new Element("summary");
    result.className = "rx-schedule-impact-item";
    result.append(summary);
    status.getBoundingClientRect = bounds(300, 330);
    summary.getBoundingClientRect = bounds(380, 424);
    const shown = [];
    for (const node of [status, summary, input]) node.scrollIntoView = () => {
      shown.push(node.tagName);
      panel.scrollTop += Math.max(0, node.getBoundingClientRect().bottom - viewport.height);
    };
    grid.scheduleImpact = {direct: {input, box}};
    api.refresh();
    // Resizing the whole window also triggers the shell's reading position restore.
    const restore = () => {
      const original = document.querySelector;
      document.getElementById("timeline-panel").append(form);
      document.querySelector = () => null;
      try {
        h.run("restoreReadingAnchor")(null);
      } finally {
        form.remove();
        form.isConnected = true;
        if (original) document.querySelector = original; else delete document.querySelector;
      }
    };
    panel.scrollHeight = 737;
    const resizeViewport = (height, reflow = 0) => {
      viewport.height = panel.clientHeight = height;
      const limit = Math.max(0, panel.scrollHeight - height);
      // WebKit may clamp against the old content, then reflow before reporting the scroll.
      panel.scrollHeight += reflow;
      if (panel.scrollTop > limit) {
        panel.scrollTop = limit;
        panel.dispatchEvent(new StubEvent("scroll"));
      }
      viewport.dispatchEvent(new StubEvent("resize"));
      frames.shift()();
      restore();
    };
    // The keyboard shrinks the viewport before the first comparison arrives.
    resizeViewport(280);
    assert.equal(input.getBoundingClientRect().bottom, viewport.height);
    box.append(status);
    api.refresh();
    box.append(result);
    api.refresh();
    assert.equal(summary.getBoundingClientRect().bottom, viewport.height, "follow the automatic adjustment to the input");
    assert.deepEqual(shown, ["p", "input", "summary", "input"]);
    assert.ok(input.getBoundingClientRect().top >= 87 && summary.getBoundingClientRect().bottom <= viewport.height);
    // Closing the keyboard can clamp the scroll position, even to zero.
    for (const [height, reflow] of [[640, 0], [panel.scrollHeight, 0], [640, 40]]) {
      assert.equal(panel.scrollTop, 344);
      resizeViewport(height, reflow);
      assert.equal(panel.scrollTop, 737 - height);
      resizeViewport(280, -reflow);
      assert.deepEqual([input, summary].map(node => node.getBoundingClientRect().bottom), [150, 280]);
    }
    shown.length = 0;
    panel.scrollTop = 0;
    panel.dispatchEvent(new StubEvent("scroll"));
    resizeViewport(panel.scrollHeight);
    resizeViewport(280);
    resize();
    frames.shift()();
    api.refresh();
    assert.equal(panel.scrollTop, 0, "a layout refresh must not pull the return button out of view");
    grid.scheduleImpact.direct = {input, box: new Element("section")};
    api.refresh();
    panel.scrollTop = 15;
    resizeViewport(260);
    grid.scheduleImpact.direct.box.append(result);
    api.refresh();
    assert.equal(panel.scrollTop, 15, "respect a scroll while the next comparison is still pending");
    focus(input);
    assert.deepEqual(shown, ["summary", "input"], "explicit focus reveals the comparison again");
    const other = grid.rps()[0].inputs.days;
    other.focus();
    restore();
    assert.equal(other.scrollOptions.block, "nearest", "the shell still reveals another field in this prescription");
    input.focus();
    shown.length = 0;
    const current = grid.scheduleImpact.direct;
    grid.scheduleImpact.direct = {...current};
    restore();
    assert.deepEqual(shown, ["input"], "an earlier comparison for the same field cannot take over");
    grid.scheduleImpact.direct = current;
    assert.equal(panel.handlers.scroll.size, 1);
    api.disconnect();
    assert.equal(panel.handlers.scroll.size, 0);
    restore();
    assert.deepEqual(shown, ["input", "input"], "a disconnected table no longer handles resize");
  });
}

function checkScheduleScrollSource() {
  const {scroller, getComputedStyle} = sandbox, {scrollingElement} = document;
  const initial = (listeners.scroll || []).slice(), positions = [];
  try {
    for (const start of [670, 450]) for (const manual of [false, true]) {
      withPageViewport(1, ({form, grid, focus, api, panel, viewport, frames}) => {
        // At width 720 the timeline yields to the page at height 600.
        const page = document.scrollingElement = new Element("html");
        sandbox.getComputedStyle = () => ({overflowY: viewport.height > 600 ? "auto" : "visible"});
        sandbox.scroller = () => scroller(panel);
        viewport.height = start;
        form.style.getPropertyValue = () => "730px";
        const input = grid.rps()[1].inputs.days, box = new Element("section"), summary = new Element("summary");
        const bounds = offset => () => {
          const bottom = viewport.height + offset - sandbox.scroller().scrollTop;
          return {top: bottom - 44, bottom, height: 44};
        };
        input.getBoundingClientRect = bounds(133);
        summary.getBoundingClientRect = bounds(187);
        summary.scrollIntoView = () => {
          sandbox.scroller().scrollTop += summary.getBoundingClientRect().bottom - viewport.height;
        };
        grid.scheduleImpact = {direct: {input, box}};
        focus(input);
        frames.shift()();
        const first = sandbox.scroller();
        assert.equal(first.scrollTop, 133);
        if (manual) {
          first.scrollTop = 0;
          if (first === page) {
            for (const handler of listeners.scroll.slice(initial.length)) handler(new StubEvent("scroll"));
          } else panel.dispatchEvent(new StubEvent("scroll"));
        }
        viewport.height = start === 670 ? 450 : 670;
        viewport.dispatchEvent(new StubEvent("resize"));
        frames.shift()();
        const next = sandbox.scroller();
        assert.ok(next !== first, "the page and timeline must exchange roles");
        assert.equal(panel.handlers?.scroll?.size || 0, Number(next === panel));
        assert.equal(listeners.scroll?.length || 0, initial.length + Number(next === page));
        const resized = next.scrollTop;
        const result = new Element("div");
        result.append(summary);
        box.append(result);
        api.refresh();
        positions.push([resized, next.scrollTop]);
        // A fresh edit in the same field no longer belongs to the earlier scroll.
        grid.scheduleImpact.direct = {input, box};
        api.refresh();
        assert.equal(next.scrollTop, 187);
      });
      assert.deepEqual(listeners.scroll || [], initial);
    }
    assert.deepEqual(positions, [[133, 187], [0, 0], [133, 187], [0, 0]]);
  } finally {
    if (scrollingElement) document.scrollingElement = scrollingElement; else delete document.scrollingElement;
    if (getComputedStyle) sandbox.getComputedStyle = getComputedStyle; else delete sandbox.getComputedStyle;
  }
}

async function checkComparisonDuringSchedule() {
  const bottoms = [];
  for (const [height, manual] of [[0, 0], [48, 0], [101, 0], [48, 30]]) {
    const h = rxWorkspaceHarness(), active = document.activeElement;
    const {visualViewport, scroller, readingEdge, requestAnimationFrame} = sandbox;
    const viewport = Object.assign(new Element("viewport"), {height: 340, offsetTop: 0});
    const panel = Object.assign(new Element("div"), {clientHeight: 340, scrollHeight: 900});
    try {
      sandbox.visualViewport = viewport;
      const form = h.run("rxForm")(1, rxPreviousRecord(), () => assert.fail("preview only"));
      await settle();
      button(form, "処方内容").click();
      sandbox.scroller = () => panel;
      sandbox.readingEdge = () => 87;
      sandbox.requestAnimationFrame = fn => fn();
      const {grid} = form, input = grid.rps()[0].inputs.days, summary = form.querySelector(".rx-entry-summary");
      const offset = () => (summary.firstChild ? height : 0) - panel.scrollTop;
      const bounds = bottom => () => ({top: bottom - 44 + offset(), bottom: bottom + offset(), height: 44});
      form.fitWorkspace = () => {};
      form.style.getPropertyValue = () => "481px";
      form.scrollHeight = 900;
      grid.table.parentElement.clientHeight = 500;
      grid.table.getBoundingClientRect = bounds(44);
      for (const row of grid.table.querySelectorAll("tr")) row.getBoundingClientRect = bounds(64);
      input.getBoundingClientRect = bounds(304);
      input.focus();
      input.dispatchEvent(new StubEvent("focusin", {bubbles: true}));
      let finish;
      h.writes["pharmacy/prescription.preview"] = sent => {
        if (sent.schedule_preview) return new Promise(resolve => {finish = () => resolve(rxChecked(sent));});
        if (height === 101) throw new Error("offline");
        return rxChecked(sent, {entry_summary: {status: "ready", dispensing: {show_comparison: true, same_count: 2}}});
      };
      h.type(form, "21", input);
      viewport.dispatchEvent(new StubEvent("resize"));
      assert.ok(form.managesReadingFocus(input));
      panel.scrollTop = manual;
      h.flush();
      await settle();
      assert.equal(panel.scrollTop, height + manual, "keep the field in place when the comparison appears");
      finish();
      await settle();
      const result = grid.scheduleImpact.direct.box.querySelector("summary");
      result.getBoundingClientRect = bounds(434);
      result.scrollIntoView = () => {panel.scrollTop += result.getBoundingClientRect().bottom - viewport.height;};
      viewport.height = panel.clientHeight = 280;
      viewport.dispatchEvent(new StubEvent("resize"));
      bottoms.push([input, result].map(node => node.getBoundingClientRect().bottom));
    } finally {
      Object.assign(sandbox, {visualViewport, scroller, readingEdge, requestAnimationFrame});
      document.activeElement = active;
      h.restore();
    }
  }
  assert.deepEqual(bottoms, [[150, 280], [150, 280], [150, 280], [274, 404]],
    "follow the input after automatic compensation, but preserve an earlier manual scroll");
}

function checkScrolledBreakdown() {
  withPageViewport(60, ({grid, port, measure, focus, resize, frames, bounds, api}) => {
    const row = grid.rows()[2];
    row.openMore();
    const load = new Element("button"), days = new Element("input");
    row.moreBox.append(load);
    port.clientHeight = 180;
    measure(row.amountRow);
    load.getBoundingClientRect = bounds(152, 196);
    focus(load);
    frames.shift()();
    assert.equal(port.scrollTop, 120);
    // The result appears below its button. Scroll to it before the queued
    // ResizeObserver frame runs, without changing focus yet.
    row.moreBox.append(days);
    days.getBoundingClientRect = bounds(374, 418);
    api.refresh();
    resize();
    port.scrollTop = 260;
    port.dispatchEvent(new StubEvent("scroll"));
    frames.shift()();
    assert.equal(port.scrollTop, 260, "keep the newly revealed field in view");
    resize();
    frames.shift()();
    assert.equal(port.scrollTop, 260, "a second measurement must not undo the scroll");
    focus(load);
    frames.shift()();
    assert.equal(port.scrollTop, 132, "an explicit return still reveals the button");
    focus(days);
    frames.shift()();
    assert.equal(port.scrollTop, 238);
    // The same field moves when a message wraps. Keep it visible after reflow.
    days.getBoundingClientRect = bounds(390, 434);
    resize();
    frames.shift()();
    assert.equal(port.scrollTop, 254);
  });
}

function checkPortionViewport() {
  withPageViewport(60, ({grid, port, measure, focus, next, panel, viewport, bounds, frames}) => {
    const row = grid.rows()[2];
    row.openMore();
    row.amountRow.querySelector(".rx-portions").revealField();
    measure(row.amountRow);
    const slot = row.portions[1], field = slot.parentNode, note = field.querySelector(".rx-portion-note");
    note.hidden = false;
    // The input fits at the bottom of the screen, but its explanation does not.
    port.clientHeight = 180;
    row.moreLabel.getBoundingClientRect = bounds(200, 220);
    field.getBoundingClientRect = bounds(240, 350);
    const repeated = () => field.querySelector(".rx-portion-drug");
    slot.getBoundingClientRect = bounds(260, 304);
    note.getBoundingClientRect = bounds(306, 328);
    focus(slot);
    frames.shift()();
    assert.equal(field.getBoundingClientRect().bottom, 340);
    assert.equal(repeated(), null, "use the original heading when it fits");
    // The visual viewport alone shrinks. Leave the caption below the patient heading.
    viewport.height = 160;
    viewport.dispatchEvent(new StubEvent("resize"));
    frames.shift()();
    assert.equal(slot.getBoundingClientRect().bottom, 160);
    assert.ok(field.getBoundingClientRect().top >= 87);
    assert.equal(repeated().lastChild.textContent, "剤1 薬剤3 合成錠3");
    assert.equal(repeated().lastChild.style.display, "");
    assert.equal(repeated().getAttribute("aria-hidden"), "true");
    assert.match(slot.getAttribute("aria-label"), /薬剤3 2回目の量/);
    panel.scrollTop += 46;
    viewport.dispatchEvent(new StubEvent("scroll"));
    assert.equal(frames.length, 0, "do not fight a manual scroll");
    assert.equal(field.getBoundingClientRect().top, 50);
    viewport.height = 340;
    viewport.dispatchEvent(new StubEvent("resize"));
    frames.shift()();
    assert.equal(repeated(), null);
    assert.equal(row.moreLabel.getBoundingClientRect().top, 87);
    assert.ok(field.getBoundingClientRect().top >= 87);
    assert.ok(field.getBoundingClientRect().bottom <= 340);
    viewport.dispatchEvent(new StubEvent("resize"));
    slot.dispatchEvent(new StubEvent("focusout", {bubbles: true}));
    next.focus();
    const before = panel.scrollTop;
    viewport.height = 160;
    frames.shift()();
    assert.equal(panel.scrollTop, before, "do not follow the old target after focus has left the grid");
    assert.equal(viewport.handlers.resize.size, 0);
  });
}

function checkClippedDrugName() {
  withPages(2, ({h, form, grid, port, focus, resize, next, prev, visible}) => {
    addPrescriptionHeader(form, grid);
    const date = form.querySelector('[name="issued_on"]'), memo = new Element("textarea");
    form.append(memo);
    // The stub has no capture phase. Deliver focus to the form without a bubbling focusin.
    const focusOutside = target => {
      target.focus();
      form.dispatchEvent(Object.assign(new StubEvent("focus"), {target}));
    };
    const rows = grid.rows(), first = rows[0], last = rows.at(-1);
    const name = first.inputs.drug_name, label = name.getAttribute("aria-label");
    for (const row of [first, last]) {
      Object.assign(row.inputs.drug_name, {clientWidth: 120, scrollWidth: 210});
    }
    h.type(form, "合成薬用シロップ１２％「テスト」服用液 125mL", name);
    const before = JSON.stringify(grid.collect());
    const full = () => grid.table.querySelector(".rx-name-full");
    focus(first.inputs.amount);
    assert.equal(full().textContent, name.value);
    assert.equal(full().getAttribute("aria-hidden"), "true");
    assert.equal(name.getAttribute("aria-label"), label);
    focusOutside(date);
    assert.ok(!full(), "leaving the grid for the date needs no resize to collapse the name");
    focus(first.inputs.amount);
    focusOutside(next);
    next.click();
    resize();
    assert.ok(!visible(first) && first.contains(full()), "keep page breaks stable during navigation");
    focusOutside(prev);
    prev.click();
    assert.ok(visible(first) && first.contains(full()));
    const panel = new Element("main");
    panel.append(form);
    panel.focus();
    next.click();
    resize();
    assert.ok(!visible(first) && first.contains(full()), "pointer paging can focus the surrounding panel");
    focusOutside(date);
    resize();
    assert.ok(!full(), "page navigation does not pin the name after editing resumes elsewhere");
    focus(name);
    first.composingDrug = true;
    resize();
    assert.equal(full().style.visibility, "hidden");
    first.composingDrug = false;
    name.dispatchEvent(new StubEvent("compositionend", {bubbles: true}));
    assert.equal(full().style.visibility, "");
    name.setAttribute("aria-expanded", "true");
    resize();
    assert.equal(full(), null, "the list already shows the names");
    name.setAttribute("aria-expanded", "false");
    first.amountRow.hidden = false;
    resize();
    assert.equal(full(), null, "the breakdown already identifies the drug");
    first.amountRow.hidden = true;
    resize();
    assert.equal(full().textContent, name.value);
    name.clientWidth = name.scrollWidth;
    resize();
    assert.equal(full(), null);
    name.clientWidth = 120;
    resize();
    focus(last.inputs.amount);
    assert.equal(grid.table.querySelectorAll(".rx-name-full").length, 1);
    assert.ok(last.contains(full()) && visible(last));
    assert.equal(full().textContent, last.inputs.drug_name.value);
    port.clientHeight = 0;
    focusOutside(memo);
    assert.ok(!full(), "a different tab can take focus while the grid is hidden");
    port.clientHeight = 300;
    resize();
    assert.equal(full(), null);
    focus(last.inputs.amount);
    assert.ok(last.contains(full()) && visible(last));
    assert.equal(JSON.stringify(grid.collect()), before);
  });
}

function checkSplitRpHeadCountsAndJump() {
  const {content} = require("../runtime");
  withPages(12, ({h, form, grid, next, visible, focus}) => {
    const rp = grid.rps()[0];
    const rows = grid.rowsOf(rp);
    assert.equal(rows.length, 12);
    assert.equal(visible(rows[0]), true);
    assert.equal(visible(rows[11]), false);
    const issues = () => [rows[0].inputs.amount, rows[11].inputs.amount]
      .filter(input => !input.value.trim()).map(input => ({input}));
    rows[0].inputs.amount.value = "";
    rows[11].inputs.amount.value = "";
    grid.refreshHeads(issues());
    assert.match(content(rp.head), /剤1・12薬/);
    assert.match(content(rp.head), /要入力2件/);
    // Fixing the error on page 1 updates the RP head even while usageRow is on a later page.
    rows[0].inputs.amount.value = "1";
    grid.refreshHeads(issues());
    assert.match(content(rp.head), /要入力1件/);
    // Jumping to the remaining issue on another page of the same RP reveals that row.
    focus(rows[11].inputs.amount);
    assert.equal(visible(rows[11]), true);
    rows[11].inputs.amount.value = "1";
    grid.refreshHeads(issues());
    assert.match(content(rp.head), /要入力0件/);
    // Focusing usage keeps the RP head row accessible on its page.
    next.click();
    focus(rp.inputs.usage);
    assert.equal(visible(rp.usageRow), true);
  });
}

module.exports = [checkRpPages, checkSplitRpPages, checkSameNameAcrossRps, checkCountViewport, checkScheduleViewport,
  checkScheduleScrollSource, checkComparisonDuringSchedule, checkScrolledBreakdown, checkPortionViewport, checkClippedDrugName, checkSplitRpHeadCountsAndJump]
  .map(check => whenPharmacy(collected(check.name, check)));
