"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs"), path = require("node:path");
const {Element, document, sandbox, content, button} = require("../runtime");
const {rxElectronicLine, rxChecked} = require("../rx_support");
const {whenPharmacy, collected} = require("../registry");

function visible(node) {
  for (let n = node; n; n = n.parentNode) if (n.hidden) return false;
  return true;
}

function checkPeriodFocus() {
  const {el, fitReview} = sandbox;
  const box = el("input", null, "", {type: "checkbox", name: "confirm_periods"});
  const label = el("label", null, "rx-confirm-periods review-field-block", box, el("span", "服用期間も確定する（薬剤師）"));
  const header = el("div"), panel = el("div", null, "review-content", label);
  const details = el("div", null, "review-details", header, panel);
  Object.assign(details, {clientHeight: 260, scrollHeight: 330});
  header.offsetHeight = 90;
  label.offsetHeight = 93;
  const observer = fitReview(details, header, panel);
  panel.dispatchEvent({type: "focusin", bubbles: true});
  assert.equal(panel.scrollOptions, undefined, "do not move the tapped label when its tabpanel first receives focus");
  box.dispatchEvent({type: "focusin", bubbles: true});
  assert.equal(label.scrollOptions.block, "nearest", "reveal the entire wrapped confirmation");
  assert.equal(box.scrollOptions, undefined);
  label.offsetHeight = 180;
  box.dispatchEvent({type: "focusin", bubbles: true});
  assert.equal(box.scrollOptions.block, "nearest", "prioritize the checkbox if the label cannot fit");
  observer.disconnect();
}

function checkLongReview() {
  const {el, fitReview, rxRegistrationReview} = sandbox;
  const lines = Array.from({length: 20}, (_, i) => rxElectronicLine("合成薬" + (i + 1), {
    rp_no: i === 4 ? 4 : i + 1, started_on: i === 0 || i === 2 ? null : i === 19 ? "2027-01-09" : "2027-01-10",
  }));
  const periods = {period_context: {auto_used: true},
    period_origins: lines.map(line => ({origin: !line.started_on ? "cleared" : line.rp_no === 20 ? "batch_reference" : "auto"}))};
  const input = {lines}, checked = rxChecked({values: input, ...periods}).data;
  for (const p of checked.period_review.periods) {
    if (p.started_on) p.previous_end = p.rp_no === 20 ? "2027-01-08" : "2027-01-09";
  }
  const review = rxRegistrationReview(1, checked, () => true, {submission: {input, periods}, pharmacist: true});
  const status = review.periods.node.querySelector(".rx-period-summary");
  assert.equal(status.getAttribute("role"), "status");
  const summary = status.textContent;
  assert.equal(review.periods.box, null);
  assert.match(summary, /^処方全体の期間は未確定で登録します。\n開始日が空欄の薬　剤1 合成薬1、剤3 合成薬3\n/);
  assert.equal(summary.match(/2027-01-09/g).length, 1);
  assert.match(summary, /前回2027-01-09まで　剤2、剤4、剤6、.*剤19\n前回2027-01-08まで　剤20$/);

  assert.doesNotMatch(summary, /引き継/);
  const mixed = Array.from({length: 20}, (_, i) => rxElectronicLine("合成薬" + (i + 1), {rp_no: i + 1,
    started_on: i === 2 ? null : "2027-01-10", ended_on: i === 2 ? null : "2027-02-06"}));
  const context = {period_context: {auto_used: true}, period_origins: mixed.map(line =>
    ({origin: line.started_on ? "auto" : "unknown_draft"}))};
  const sample = {lines: mixed}, preview = rxChecked({values: sample, ...context}).data;
  preview.medication_changes = [{position: 3, role: "temporary", confirmation: "pending"}];
  const clerk = rxRegistrationReview(1, preview, () => true,
    {submission: {input: sample, periods: context}, pharmacist: false});
  const guidance = content(clerk.periods.node);
  assert.match(guidance, /未確定で登録[\s\S]*剤3 合成薬3　臨時・未確認/);
  assert.match(guidance, /薬剤師に引き継[\s\S]*前回由来 19剤/);
  assert.equal(clerk.periods.box, null);

  const subject = el("p", "合成患者", "review-subject"), header = el("div", null, "review-header", subject);
  const nav = el("div", null, "review-pages"), panel = el("div", null, "review-content", review.periods.node);
  const details = el("div", null, "review-details", header, nav, panel);
  subject.offsetHeight = 38;
  header.offsetHeight = 88;
  nav.offsetHeight = 51;
  details.scrollHeight = 1340;
  for (const [height, top, padding] of [[567, "88px", "143px"], [210, "38px", "93px"], [160, "auto", "42px"]]) {
    details.clientHeight = height;
    const observer = fitReview(details, header, panel);
    assert.equal(nav.style.top, top);
    assert.equal(details.style.scrollPaddingBlockStart, padding);
    assert.equal(details.tabIndex, 0);
    observer.disconnect();
  }
}

async function checkPrescriptionReviewPages() {
  const {el, reviewAction, fitPrescriptionReview, rxTable, ResizeObserver, requestAnimationFrame} = sandbox, focused = document.activeElement;
  const {showModal, close, getBoundingClientRect} = Element.prototype, observers = new Set(), frames = [];
  let dialog, capacity = 5, collected = 0, measurements = 0;
  const notify = size => {
    capacity = size;
    for (const run of observers) run();
  };
  const paint = () => frames.splice(0).forEach(run => run());
  const resize = size => {notify(size); paint();};
  try {
    sandbox.requestAnimationFrame = run => frames.push(run);
    // Measure whole items in this DOM. The Chrome check separately measures wrapped rows in pixels.
    sandbox.ResizeObserver = class {
      constructor(run) {this.run = run;}
      observe() {observers.add(this.run);}
      disconnect() {observers.delete(this.run);}
    };
    checkPeriodFocus();
    checkLongReview();
    Element.prototype.showModal = function() {
      dialog = this;
      dialog.open = true;
      const details = dialog.querySelector(".review-details");
      Object.defineProperties(details, {
        clientHeight: {get: () => capacity},
        scrollHeight: {get() {
          measurements++;
          return details.querySelectorAll("dt, li, label, .review-pages").filter(visible).length +
            details.querySelector("tbody").children.filter(visible).length;
        }},
      });
    };
    Element.prototype.close = function() {this.open = false; this.onclose?.();};
    const fields = [["患者", "合成の患者（患者ID 1）"], ["処方日", "2026-12-18"], ["医療機関", "合成医院"]];
    const lines = Array.from({length: 9}, (_, i) => rxElectronicLine("合成薬" + (i + 1)));
    const table = rxTable(lines, {rp_numbers: lines.map(() => 1), unverified_products: [5]});
    const rows = table.querySelector("tbody").children;
    const carry = el("input", null, "", {name: "carry_prep", type: "checkbox", required: true});
    carry.checkValidity = () => carry.checked;
    carry.validity = {valueMissing: true};
    const note = el("input", null, "", {name: "prep_reason"});
    const heading = el("h3", "前回との違い");
    const changes = Array.from({length: 7}, (_, i) => el("li", "合成差分" + (i + 1)));
    const controls = [el("label", null, "", carry, el("span", "変更後の薬にも適用する")), table, heading,
      el("ul", null, "rx-differences", ...changes), el("label", null, "", "調剤方法を変えた理由", note)];
    const opts = {title: "処方の登録を確認", fields, controls, accept: "処方を登録", owner: null,
      collect: () => {collected++; return note.value;}};
    const result = reviewAction({...opts, reviewPager: fitPrescriptionReview});
    const form = dialog.querySelector("form"), panel = dialog.querySelector(".review-content");
    const nav = dialog.querySelector(".review-pages"), back = button(nav, "前へ"), next = button(nav, "次へ");
    const tabs = () => nav.querySelectorAll(".tab");
    const selected = () => tabs().find(tab => tab.getAttribute("aria-selected") === "true");
    const submit = () => form.onsubmit({preventDefault() {}});
    assert.ok(back.disabled && !next.disabled && tabs().length > 2);
    assert.equal(back.type, "button");
    assert.equal(next.type, "button");
    const bar = nav.querySelector(".tabs"), first = selected();
    bar.onkeydown({key: "ArrowRight", target: first, preventDefault() {}});
    assert.equal(document.activeElement, tabs()[1]);
    assert.equal(selected(), first);
    const beforeResize = measurements;
    resize(capacity);
    assert.equal(selected(), first, "the initial resize notification must not rebuild the tab bar");
    assert.equal(frames.length, 0);
    assert.ok(measurements <= beforeResize + 1, "an unchanged screen only checks the active viewport");
    document.activeElement.click();
    assert.equal(selected(), tabs()[1]);
    const details = dialog.querySelector(".review-details"), second = selected();
    // The pager scrolls under the sticky header. Include replacement tabs after a resize.
    details.getBoundingClientRect = () => ({bottom: 272});
    details.querySelector(".review-header").getBoundingClientRect = () => ({bottom: 99});
    Element.prototype.getBoundingClientRect = function() {
      assert.ok(nav.contains(this));
      return {top: 105 - details.scrollTop, bottom: 154 - details.scrollTop};
    };
    next.focus();
    notify(6);
    notify(100);
    assert.equal(selected(), second, "do not resize the observed panel during delivery");
    assert.equal(frames.length, 1, "fit once at the final size");
    paint();
    assert.ok(nav.hidden && document.activeElement === details);
    resize(7);
    resize(5);
    assert.equal(selected(), tabs()[1], "keep the same item through a single page and different page breaks");
    selected().focus();
    resize(4);
    assert.equal(document.activeElement, selected());
    resize(5);
    panel.focus();
    resize(3);
    assert.equal(document.activeElement, panel);
    resize(5);
    back.click();
    next.focus();
    details.scrollTop = 2;
    resize(4);
    assert.equal(details.scrollTop, 2, "preserve reading position even when the pager has focus");
    assert.equal(document.activeElement, next);
    details.scrollTop = 68;
    resize(5);
    assert.equal(document.activeElement, details, "Space must not activate Next behind the patient header");
    assert.equal(details.scrollTop, 68);
    selected().focus();
    resize(4);
    assert.equal(document.activeElement, details, "a replacement tab can be obscured too");
    assert.equal(selected(), tabs()[0]);
    details.scrollTop = 0;
    resize(5);
    const drugs = [], diffs = [];
    for (const tab of tabs()) {
      assert.equal(selected(), tab);
      assert.equal(panel.getAttribute("aria-labelledby"), tab.id);
      assert.equal(tab.getAttribute("aria-controls"), panel.id);
      assert.equal(tabs().filter(t => t.tabIndex === 0).length, 1);
      assert.equal(visible(dialog.querySelector(".review-subject")), true);
      const shown = rows.filter(visible);
      if (shown.length) {
        assert.equal(shown[0].firstElementChild.textContent, "剤1");
        assert.match(content(shown[0]), /朝食後/);
      }
      drugs.push(...shown.map(row => row.children[1].textContent));
      assert.equal(visible(heading), changes.some(visible));
      diffs.push(...changes.filter(visible).map(row => row.textContent));
      if (!next.disabled) next.click();
    }
    assert.equal(next.disabled, true);
    assert.deepEqual(drugs, lines.map(l => l.drug_name));
    assert.deepEqual(diffs, changes.map(n => n.textContent));
    assert.match(content(rows[4]), /薬品未照合/);
    assert.ok(visible(note) && !visible(carry));
    note.value = "合成の理由";
    note.focus();
    resize(4);
    assert.ok(visible(note));
    assert.equal(document.activeElement, note);
    submit();
    assert.equal(collected, 0);
    const problems = form.querySelector(".form-problems");
    assert.ok(dialog.open && visible(problems) && visible(carry));
    assert.equal(carry.getAttribute("aria-invalid"), "true");
    tabs().at(-1).click();
    assert.equal(visible(carry), false);
    problems.querySelector("button").click();
    assert.equal(document.activeElement, carry);
    assert.equal(visible(carry), true);
    carry.checked = true;
    carry.dispatchEvent({type: "input", bubbles: true});
    assert.equal(problems.hidden, true);
    resize(100);
    assert.ok(nav.hidden && rows.every(visible) && changes.every(visible));
    assert.equal(panel.getAttribute("role"), null);
    resize(5);
    assert.equal(nav.hidden, false);
    assert.equal(collected, 0);
    notify(100);
    submit();
    assert.equal(await result, "合成の理由");
    paint();
    assert.equal(nav.hidden, false, "a queued fit must not change the closed dialog");
    assert.equal(collected, 1);
    assert.equal(observers.size, 0);

    // Even a very tall page keeps direct corrections bounded. The next
    // explicit review reveals the original medicine without confirming it.
    capacity = 500;
    const large = Array.from({length: 60}, (_, i) => rxElectronicLine("合成錠 " + (i + 1) + "mg"));
    // Reading the two counts in the input view must not add review steps.
    const edited = rxTable(large, {entry_summary: {status: "ready", dispensing: {changed_count: 1}}, rp_numbers: large.map((_, i) => Math.floor(i / 2) + 1)}, "", (text, ref) => {
      const link = el("button", text, "rx-review-jump", {type: "button"});
      if (!ref.period && ref.row.position === 60) link.dataset.reviewReturn = "true";
      return link;
    });
    const check = reviewAction({...opts, reviewPager: fitPrescriptionReview, controls: [edited]});
    assert.equal(dialog.querySelector(".rx-entry-summary"), null);
    assert.equal(edited.querySelectorAll(".rx-review-jump").filter(b => b.textContent.includes("合成錠")).length, 60);
    const last = edited.querySelector('[data-review-return="true"]');
    assert.ok(document.activeElement === last && visible(last));
    const visited = [];
    for (const page of dialog.querySelectorAll(".tab")) {
      page.click();
      const shown = edited.querySelectorAll(".rx-review-jump").filter(visible);
      assert.ok(shown.length <= 10);
      visited.push(...shown.filter(b => b.textContent.includes("合成錠")).map(b => b.textContent));
    }
    assert.deepEqual(visited, large.map(line => line.drug_name));
    button(dialog, "戻る").click();
    assert.equal(await check, null);
    assert.equal(collected, 1);
    capacity = 5;

    // Other operations also show an rxTable (void / restore), but retain their existing dialog.
    for (const reviewPager of [null, fitPrescriptionReview]) {
      const answer = reviewAction({...opts, reviewPager, controls: [rxTable(lines)]});
      assert.equal(Boolean(dialog.querySelector(".review-pages")), Boolean(reviewPager));
      if (reviewPager) button(dialog, "次へ").click();
      button(dialog, "戻る").click();
      assert.equal(await answer, null);
      assert.equal(collected, 1);
      assert.equal(observers.size, 0);
    }
  } finally {
    if (dialog?.open) dialog.close();
    Object.assign(Element.prototype, {showModal, close});
    if (getBoundingClientRect === undefined) delete Element.prototype.getBoundingClientRect;
    else Element.prototype.getBoundingClientRect = getBoundingClientRect;
    sandbox.ResizeObserver = ResizeObserver;
    if (requestAnimationFrame === undefined) delete sandbox.requestAnimationFrame;
    else sandbox.requestAnimationFrame = requestAnimationFrame;
    document.activeElement = focused;
  }
}

// The DOM stub has no layout engine. Guard the narrow layout rules here and
// measure page 10 and both registration verbs at 320px / 200% in Chrome.
function checkNarrowReview() {
  const assets = path.dirname(process.argv[2]);
  const css = fs.readFileSync(path.join(assets, "style.css"), "utf8");
  const pharmacyCss = fs.readFileSync(path.join(assets, "pharmacy_prescription.css"), "utf8");
  assert.match(css, /\.review-pages\s*\{[^}]*position:\s*sticky/, "keep page navigation in reach on tall items");
  assert.match(pharmacyCss, /\.action-review:has\(\.review-pages\) \.rx-field > span\s*\{[^}]*white-space:\s*normal/,
    "wrap the preparation reason label inside the review at 200% text size");
  const narrow = css.split("@media (max-width: 470px) {").slice(1).map(block => block.split("\n}")[0]).join("\n");
  assert.match(narrow, /\.review-compact-tabs \.tab\s*\{[^}]*white-space:\s*normal/, "allow the entire page count to wrap");
  const actions = css.split("@container review-form (max-width: 470px) or (width < 17rem) {")[1].split("\n}")[0];
  assert.match(actions, /form:has\(\[name="confirm_periods"\]\)\s+\.review-actions:has\(> \.button-primary\)\s*\{[^}]*grid-template-columns:/,
    "keep direct and nested registration buttons together when the period choice changes");
  assert.match(actions, /\)\s+\.review-actions > \.button\s*\{[^}]*min-height:[^;]*2lh/, "reserve both lines of the longer verb");
  assert.match(css, /\.review-actions:has\(> \.review-actions\)\s*\{[^}]*min-width:\s*0;[^}]*grid-template-columns:\s*repeat\(auto-fit/,
    "a registration reason and the changing comparison status must fit the dialog");
  assert.match(css, /\.review-actions \[role="status"\]\s*\{[^}]*min-height:\s*2lh/, "reserve the wrapped status while matching");
  assert.match(css, /\.button-primary,\s*\.review-accept-size\s*\{[^}]*grid-area:\s*1 \/ 2/,
    "the longest registration label sizes the live button's cell, including a third line");
  assert.match(css, /\.review-accept-size::before\s*\{[^}]*content:\s*attr\(data-label\)/);
}

module.exports = [
  whenPharmacy(collected("処方の確認ページと必須項目", checkPrescriptionReviewPages)),
  whenPharmacy(collected("文字を拡大した処方確認のページ番号と期間確定の操作欄", checkNarrowReview)),
];
