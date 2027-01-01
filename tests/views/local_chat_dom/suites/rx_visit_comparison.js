"use strict";
// The visit checklist saves on input. The comparison may only dispatch that event for the
// two originals it actually verified, even if the operator has already switched panels.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {document, sandbox, content, button, settle} = require("../runtime");
const {rxPreviousRecord} = require("../rx_support");
const {collected, whenPharmacy} = require("../registry");

async function withComparison(test) {
  const hc = vm.runInContext("hc", sandbox);
  const saved = {api: sandbox.api, scope: hc.scope, focus: document.activeElement};
  const visit = {patient_id: 3, visit_id: 7, version: 4, visit_date: "2026-12-20"}, reads = [], inputs = [];
  const now = rxPreviousRecord({patient_id: 3, prescription_id: 8});
  const previous = rxPreviousRecord({patient_id: 3, prescription_id: 7});
  const diff = {state: "ok", items: ["合成の変更A"], evidence: [now, previous]};
  const host = document.createElement("div"), form = document.createElement("form");
  const guidance = document.createElement("textarea");
  Object.assign(guidance, {name: "guidance", maxLength: 500, value: "職員の入力"});
  form.append(guidance);
  form.dataset.autosave = "yes";
  form.addEventListener("input", () => inputs.push(guidance.value));
  let targetEcho = {visit_id: 7, version: 4, visit_date: "2026-12-20", start_time: null, actual_start_time: null};
  const response = new Map();
  const delay = id => {
    let resolve;
    response.set(id, new Promise(done => {resolve = done;}));
    return resolve;
  };
  const draw = (editable = true) => {
    const box = sandbox.pharmacyRunDiff(visit, () => true, editable ? form : null);
    host.replaceChildren(box, form);
    return box;
  };
  try {
    document.body.append(host);
    hc.scope = "all";
    sandbox.api = async (route, params) => {
      assert.equal(params.patient, visit.patient_id);
      if (route === "hc/pharmacy/previsit-sheet") {
        assert.deepEqual({...params}, {patient: 3, part: "prescription_diff", visit: 7, visit_version: 4});
        return {sheet: {patient_id: 3, prescription_diff: diff, comparison_visit: targetEcho}};
      }
      assert.equal(route, "hc/pharmacy/prescriptions");
      if (params.offset !== undefined) {
        const page = await response.get("history-" + params.offset);
        if (!page) throw new Error("合成の処方歴取得失敗");
        return page;
      }
      reads.push(params.id);
      const rx = await (response.get(params.id) || (params.id === 8 ? now : previous));
      if (!rx) throw new Error("合成の取得失敗");
      return {items: [rx]};
    };
    await test({draw, delay, now, previous, reads, inputs, guidance, diff, hc,
      setTargetEcho: changed => {targetEcho = {...targetEcho, ...changed};}});
  } finally {
    sandbox.api = saved.api;
    hc.scope = saved.scope;
    host.remove();
    document.activeElement = saved.focus;
  }
}

function mark(check, value = true) {
  // Exercise the event guard as well as the fieldset's native disabled state.
  check.checked = value;
  check.onchange();
}

async function changedWhileReading() {
  await withComparison(async ({draw, delay, previous, reads, inputs, guidance, diff}) => {
    const finish = delay(7), box = draw();
    await settle();
    const [targeted, before, , changes] = box.querySelector(".tabs").children;
    assert.equal(targeted.textContent, "訪問時点");
    assert.deepEqual(reads, [8]);
    before.click();
    changes.click();
    const check = box.querySelector("input");
    assert.ok(check.closest("fieldset").disabled);
    assert.match(content(box), /原本を照合中/);
    mark(check);
    assert.ok(!check.checked);
    changes.focus();
    finish({...previous, version: previous.version + 1});
    await settle();
    assert.deepEqual(reads, [8, 7]);
    assert.match(content(box), /処方が変わりました/);
    assert.equal(box.querySelector("input"), null);
    const retry = button(box, "もう一度読み込む");
    assert.equal(document.activeElement, retry);
    assert.equal(guidance.value, "職員の入力");
    assert.deepEqual(inputs, []);
    diff.items = ["合成の変更B"];
    diff.evidence = [diff.evidence[0], {...previous, version: previous.version + 1}];
    retry.click();
    await settle();
    box.querySelector(".tabs").lastElementChild.click();
    await settle();
    mark(box.querySelector("input"));
    assert.match(guidance.value, /^職員の入力\n処方の違いを確認　合成の変更B$/);
    assert.deepEqual(inputs, [guidance.value]);
  });
}

async function changedInHistory() {
  await withComparison(async ({draw, delay, now, previous, guidance, inputs}) => {
    const finish = delay("history-0"), box = draw();
    await settle();
    const [, , history, changes] = box.querySelector(".tabs").children;
    const check = box.querySelector("input");
    history.click();
    finish({items: [{...now, version: now.version + 1}]});
    await settle();
    if (changes.isConnected) changes.click();
    await settle();
    mark(check);
    assert.deepEqual(inputs, []);
    assert.equal(guidance.value, "職員の入力");
    assert.match(content(box), /処方が変わりました/);
    assert.equal(box.querySelector("input"), null);
    const first = delay("history-0"), older = delay("history-1"), next = draw();
    await settle();
    const [, , records, compare] = next.querySelector(".tabs").children;
    compare.click();
    await settle();
    records.click();
    first({items: [now], more: true});
    await settle();
    button(next, "以前の処方を表示").click();
    compare.click();
    const checkbox = next.querySelector("input");
    mark(checkbox);
    assert.deepEqual(inputs, []);
    older({items: [{...previous, voided_at: "2026-12-26 13:00:00"}]});
    await settle();
    assert.match(content(next), /処方が変わりました/);
    assert.equal(next.querySelector("input"), null);
    assert.deepEqual(inputs, []);
  });
}

async function historyWhileComparing() {
  await withComparison(async ({draw, delay, now, previous, guidance, inputs}) => {
    const page = delay("history-0"), box = draw();
    await settle();
    const [, , history, changes] = box.querySelector(".tabs").children;
    history.click();
    changes.click();
    await settle();
    const check = box.querySelector("input");
    assert.ok(check.closest("fieldset").disabled);
    mark(check);
    assert.deepEqual(inputs, []);
    guidance.focus();
    page({items: [now, previous, {...now, prescription_id: 3, voided_at: "2026-12-26"}]});
    await settle();
    assert.ok(!check.closest("fieldset").disabled);
    assert.equal(document.activeElement, guidance);
    mark(check);
    assert.deepEqual(inputs, ["職員の入力\n処方の違いを確認　合成の変更A"]);
  });
}

async function failedHistory() {
  await withComparison(async ({draw, delay, now, inputs}) => {
    const first = delay("history-0"), box = draw();
    await settle();
    const [, , history, changes] = box.querySelector(".tabs").children;
    history.click();
    changes.click();
    first({items: [{...now, patient_id: 4}]});
    await settle();
    const check = box.querySelector("input");
    assert.match(content(box), /処方歴を照合できません/);
    assert.ok(check.closest("fieldset").disabled);
    mark(check);
    assert.deepEqual(inputs, []);
    const retry = delay("history-0");
    history.click();
    const panel = box.querySelectorAll(".tabbed-panel").find(node => !node.hidden);
    button(panel, "もう一度読み込む").click();
    changes.click();
    assert.ok(check.closest("fieldset").disabled);
    retry({items: [now]});
    await settle();
    assert.ok(!check.closest("fieldset").disabled);
    assert.deepEqual(inputs, []);
  });
}

async function twoPendingOriginals() {
  await withComparison(async ({draw, delay, now, previous, reads, inputs, guidance}) => {
    const first = delay(8), second = delay(7), box = draw();
    await settle();
    const [today, before, , changes] = box.querySelector(".tabs").children;
    changes.click();
    const check = box.querySelector("input");
    before.click();
    today.click();
    changes.click();
    assert.deepEqual(reads, [8, 7]);
    second(previous);
    await settle();
    mark(check);
    assert.ok(check.closest("fieldset").disabled && !check.checked);
    assert.deepEqual(inputs, []);
    guidance.focus();
    first(now);
    await settle();
    assert.ok(!check.closest("fieldset").disabled);
    assert.equal(document.activeElement, guidance);
    mark(check);
    assert.deepEqual(inputs, ["職員の入力\n処方の違いを確認　合成の変更A"]);
    mark(check, false);
    assert.equal(guidance.value, "職員の入力");
    assert.equal(inputs.length, 2);
  });
}

async function missingOriginal() {
  await withComparison(async ({draw, now, diff, reads, inputs}) => {
    for (const evidence of [[], [now], [now, {...now}]]) {
      diff.evidence = evidence;
      const box = draw();
      await settle();
      assert.match(content(box), /比較した2件の処方を確認できません/);
      assert.equal(box.querySelector("input"), null);
    }
    assert.deepEqual(reads, []);
    assert.deepEqual(inputs, []);
  });
}

async function missingTargets() {
  await withComparison(async ({draw, now, previous, diff, reads, inputs, guidance, delay}) => {
    const visible = box => content(box.querySelectorAll(".tabbed-panel").find(node => !node.hidden));
    const ref = ({prescription_id, version, issued_on, institution}) => ({prescription_id, version, issued_on, institution});
    previous.issued_on = "2026-11-05";
    previous.unreadable_targets = ["prep_groups.1.positions"];
    Object.assign(diff, {state: "unreadable_targets", items: [], evidence: [ref(now)], unchosen: ref(previous)});
    const box = draw();
    await settle();
    const [today, before, history, changes] = box.querySelector(".tabs").children;
    assert.equal(changes.getAttribute("aria-selected"), "true");
    assert.match(visible(box), /前回の処方で指示の対象.*比較できません。原本を確認/);
    assert.doesNotMatch(content(box), /処方元が違う|比べています|比較した項目|変更なし|違いはありません/);
    assert.equal(box.querySelector("input"), null);
    assert.deepEqual(reads, []);
    before.click();
    await settle();
    assert.match(visible(box), /原本を確認[\s\S]*11\/5/);
    today.click();
    await settle();
    assert.match(visible(box), /11\/19/);
    assert.deepEqual(reads, [7, 8]);
    const page = delay("history-0");
    history.click();
    page({items: [{...previous, version: previous.version + 1}]});
    await settle();
    assert.match(content(box), /処方が変わりました/);

    diff.unchosen = null;
    now.unreadable_targets = ["mixes.1"];
    const current = draw(false);
    await settle();
    assert.match(visible(current), /今回の処方で指示の対象.*比較できません。原本を確認/);
    current.querySelector(".tabs").children[1].click();
    assert.match(visible(current), /今回の処方で指示の対象.*原本を確認/);
    current.querySelector(".tabs").children[0].click();
    await settle();
    assert.match(visible(current), /原本を確認[\s\S]*11\/19/);
    assert.equal(current.querySelector("input"), null);
    assert.deepEqual(reads, [7, 8, 8]);

    delete now.unreadable_targets;
    Object.assign(diff, {state: "no_same_source", unchosen: {...ref(previous), institution: "合成別院"}});
    const other = draw();
    await settle();
    other.querySelector(".tabs").children[1].click();
    await settle();
    assert.match(visible(other), /同じ処方元の前回の処方はありません/);
    assert.deepEqual(reads, [7, 8, 8, 8]);
    assert.equal(guidance.value, "職員の入力");
    assert.deepEqual(inputs, []);
  });
}

async function failedOriginal() {
  await withComparison(async ({draw, delay, previous, inputs, guidance}) => {
    const finish = delay(7), box = draw();
    await settle();
    box.querySelector(".tabs").lastElementChild.click();
    finish(null);
    await settle();
    const panel = box.querySelectorAll(".tabbed-panel").find(node => !node.hidden);
    assert.match(content(panel), /前回の処方を照合できません/);
    const check = panel.querySelector("input");
    assert.ok(check.closest("fieldset").disabled);
    mark(check);
    assert.deepEqual(inputs, []);
    const retry = delay(7);
    button(panel, "もう一度読み込む").click();
    await settle();
    box.querySelector(".tabs").lastElementChild.click();
    retry(previous);
    await settle();
    mark(box.querySelector("input"));
    assert.deepEqual(inputs, [guidance.value]);
  });
}

function longHistory() {
  const saved = {observer: sandbox.ResizeObserver, summary: sandbox.rxSummary, style: sandbox.getComputedStyle,
    focus: document.activeElement};
  const body = document.createElement("div"), entry = document.createElement("details");
  const heading = document.createElement("summary");
  let resize, height = 330;
  try {
    body.className = "visit-run-body";
    body.scrollTop = 1300;
    body.getBoundingClientRect = () => ({top: 100, bottom: 100 + height});
    entry.className = "rx-record";
    entry.open = true;
    entry.getBoundingClientRect = () => ({top: 1400 - body.scrollTop});
    entry.append(heading);
    body.append(entry);
    document.body.append(body);
    sandbox.ResizeObserver = class {
      constructor(callback) {resize = callback;}
      observe() {}
      disconnect() {}
    };
    sandbox.getComputedStyle = () => ({paddingTop: "10px", paddingBottom: "10px"});
    // Supply the browser-only row geometry, cells and descendant selector to the DOM stub.
    sandbox.rxSummary = rx => {
      const sheet = saved.summary(rx), table = sheet.querySelector(".rx-table");
      const rows = table.querySelector("tbody").children;
      const select = table.querySelectorAll.bind(table);
      table.querySelectorAll = selector => selector === "tbody tr" ? rows : select(selector);
      for (const row of rows) {
        row.cells = row.children;
        row.getBoundingClientRect = () => ({top: entry.getBoundingClientRect().top + 70, height: 50});
      }
      sheet.offsetWidth = 360;
      return sheet;
    };
    const rx = rxPreviousRecord();
    rx.lines = [...rx.lines, ...rx.lines, ...rx.lines];
    const sheet = sandbox.visitPrescriptionSheet(rx);
    entry.append(sheet);
    const pager = sheet.querySelector(".visit-rx-pages");
    pager.offsetHeight = 40;
    const [prev, count, next] = pager.children;
    resize();
    assert.equal(content(count), "1〜4 / 12品目");
    next.focus();
    next.click();
    body.scrollTop += 30;
    resize();
    assert.equal(content(count), "5〜8 / 12品目");
    height = 530;
    resize();
    assert.equal(document.activeElement, next);
    next.click();
    assert.equal(document.activeElement, prev);
    height = 800;
    resize();
    assert.ok(pager.hidden);
    assert.equal(document.activeElement, heading);
    height = 330;
    resize();
    assert.equal(document.activeElement, heading);
  } finally {
    body.remove();
    sandbox.rxSummary = saved.summary;
    if (saved.observer) sandbox.ResizeObserver = saved.observer; else delete sandbox.ResizeObserver;
    if (saved.style) sandbox.getComputedStyle = saved.style; else delete sandbox.getComputedStyle;
    document.activeElement = saved.focus;
  }
}


async function targetMismatchRejected() {
  await withComparison(async ({draw, setTargetEcho}) => {
    setTargetEcho({version: 5});
    const box = draw();
    await settle();
    assert.match(content(box), /訪問を開き直してください/);
    assert.doesNotMatch(content(box), /見本錠A|合成の変更A/);
  });
}

module.exports = [changedWhileReading, changedInHistory, historyWhileComparing, failedHistory, twoPendingOriginals,
  missingOriginal, missingTargets, failedOriginal, longHistory, targetMismatchRejected]
  .map(check => whenPharmacy(collected(check.name, check)));
