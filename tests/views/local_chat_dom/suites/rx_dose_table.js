"use strict";
const assert = require("node:assert/strict");
const {StubEvent, button, content, document, findAll, settle} = require("../runtime");
const {rxWorkspaceHarness, rxPreviousRecord, rxElectronicLine, rxChecked, rxOfficial, rxReviewLinks,
  RX_TEST_AM, RX_TEST_12H, RX_TEST_MEALS} = require("../rx_support");
const {whenPharmacy, collected} = require("../registry");

function entryViewRecord(pending) {
  const lines = ["合成甲", "合成乙"].map((name, i) => rxElectronicLine(name, {
    entry: RX_TEST_MEALS, amount: "2", timings: ["morning", "noon", "evening"],
    portions: ["0.5", "0.5", "1"], drug_code: "69000000" + (i + 1)}));
  const prep_groups = pending === "processing" ?
    [{group_no: 1, kind: "one_pack", positions: [1, 2], timings: ["morning"]}] : [];
  return rxPreviousRecord({lines, prep_groups, mixes: [], rp_numbers: [1, 1], note: ""});
}

function enter(target) {
  target.focus();
  target.dispatchEvent(new StubEvent("focusin", {bubbles: true}));
}

async function checkEntryViewOrigin(pending = "") {
  const h = rxWorkspaceHarness();
  let form = null;
  try {
    const record = entryViewRecord(pending);
    form = h.run("rxForm")(1, record, () => assert.fail("view must not save"));
    document.body.append(form);
    await settle();
    const grid = form.grid, [a, b] = grid.rows(), evening = b.portions[2];
    const tab = key => form.querySelector('[data-rx-view="' + key + '"]').click();
    const body = form.querySelector(".rx-view-body");
    const pick = (row, text) => {
      enter(row.op);
      row.op.click();
      grid.table.querySelectorAll(".rx-menu-item").find(item => content(item.firstChild) === text).click();
    };
    pick(a, "この行を選ぶ");
    b.parts.detail.click();
    await settle();
    assert.equal(a.dataset.selected, "1");
    if (pending === "mix") grid.openPrep("mix", a);
    if (pending === "processing") grid.openInstruction("processing", a);
    const unfinished = () => grid.prepInput || grid.instructionInput;
    const editor = unfinished();
    if (pending) {
      assert.ok(editor);
      enter(editor);
      tab("prep");
      tab("order");
      assert.equal(document.activeElement, editor);
    }
    const state = () => JSON.stringify([grid.collect(), form.dataset.unsaved, h.reads.length, h.posts.length, h.reviews.length]);
    const before = state();
    for (const viaMenu of [false, true]) {
      enter(evening);
      evening.setSelectionRange(0, 1);
      if (viaMenu) pick(b, "この薬を調剤別で見る");
      else tab("prep");
      for (const next of ["dose", "order"]) {
        const marked = body.querySelectorAll(".rx-view-drug").filter(item => item.getAttribute("aria-current") === "true");
        assert.equal(marked.length, 1);
        assert.equal(marked[0].rxSource, b);
        assert.match(content(marked[0]), /元の行/);
        assert.doesNotMatch(content(marked[0]), /選択中/);
        tab(next);
      }
      assert.ok(document.activeElement === evening, "元の行の内訳に戻る " + pending);
      assert.equal(unfinished(), editor);
      assert.deepEqual([evening.selectionStart, evening.selectionEnd, b.amountRow.hidden], [0, 1, false]);
      assert.equal(a.dataset.selected, "1");
      assert.notEqual(b.dataset.selected, "1");
      assert.equal(state(), before);
    }
    tab("prep");
    body.querySelectorAll(".rx-view-drug").find(link => link.rxSource === b).click();
    assert.ok(document.activeElement === b.inputs.drug_name);
    assert.equal(unfinished(), editor, "do not replace the unrelated edit");
    button(form, "調剤別に戻る").click();
    assert.ok(body.contains(document.activeElement) && document.activeElement.rxSource === b);
    assert.equal(state(), before);
    tab("order");
    if (pending !== "mix") {
      const details = pending ? grid.instructionPanel.querySelector(".rx-ix-peers") : b.amountRow.querySelector(".rx-units");
      assert.ok(details && !details.hidden);
      const heading = details.querySelector("summary");
      details.tagName = "DETAILS"; // As in the browser, for revealEditorField.
      for (const open of [false, true]) {
        details.open = open;
        enter(heading);
        if (pending) tab("dose");
        else pick(b, "この薬を調剤別で見る");
        tab("order");
        assert.ok(document.activeElement === heading);
        assert.equal(details.open, open, content(heading));
        assert.equal(state(), before);
      }
    }
    const hits = h.run("rxBatchMatches")(grid, [{input: evening, text: "夕の量を確認"}], "", true);
    assert.equal(hits.matches.length, 1);
    assert.equal(hits.matches[0].row, b);
    assert.equal(hits.matches[0].issue.input, evening);
    assert.ok(!h.run("rxBatchMatches")(grid, [{input: evening, text: "夕の量を確認"}], "合成甲", true).matches.length);
    enter(evening);
    form.rxComposing = evening;
    tab("dose");
    assert.ok(body.hidden);
    assert.match(content(form), /入力を確定してから/);
    form.rxComposing = null;
    tab("dose");
    const stale = body.querySelector(".rx-view-drug");
    h.model.actor++;
    form.refreshActorRead();
    assert.ok(body.hidden);
    assert.equal(body.children.length, 0);
    stale.click();
    assert.notEqual(document.activeElement, a.inputs.drug_name);
    assert.equal(state(), before);
  } finally {form?.remove(); h.restore();}
}

async function checkEntryViewAfterReturn(change, again, destination, roundTrip = "", repeat = "") {
  const h = rxWorkspaceHarness(), record = entryViewRecord("processing");
  h.answers["hc/pharmacy/prescriptions"] = {items: [record]};
  const form = h.run("rxForm")(1, record, () => assert.fail("return must not save"));
  document.body.append(form);
  try {
    await settle();
    const grid = form.grid, [a, b] = grid.rows(), [, noon, evening] = b.portions;
    b.parts.detail.click();
    grid.openInstruction("processing", a);
    await settle();
    const editor = grid.instructionInput, expectedRx = JSON.parse(JSON.stringify(grid.collect())), reads = [];
    assert.ok(editor);
    const tab = key => {
      const control = form.querySelector('[data-rx-view="' + key + '"]');
      control.focus();
      control.click();
    };
    h.answers["hc/patient"] = () => new Promise(resolve => reads.push(resolve));
    const interrupt = () => {
      form.entryVisibility(true);
      document.activeElement = document.body;
      return form.entryVisibility(false);
    };
    const patient = {...h.patient, ...change};
    let finishPrescription;
    if (destination === "delayed" || repeat === "waiting") {
      h.answers["hc/pharmacy/prescriptions"] = () => new Promise(resolve => {finishPrescription = resolve;});
    }
    enter(evening);
    const first = interrupt();
    if (destination === "delayed") {
      assert.equal(typeof finishPrescription, "function");
      reads[0]({patient});
      await settle();
      assert.ok(!form.entryResume.ready());
      assert.equal(form.reviewPatient().expected_patient_version, patient.version);
      h.answers["hc/pharmacy/prescriptions"] = {items: [record]};
    }
    const last = again ? interrupt() : first;
    if (roundTrip) {
      // The stub's focus() only sets activeElement. A browser also fires focusin
      // synchronously when the view switch returns to the evening field.
      const focus = evening.focus.bind(evening);
      evening.focus = () => {
        focus();
        evening.dispatchEvent(new StubEvent("focusin", {bubbles: true}));
      };
      tab(destination === "dose" ? "dose" : "prep");
      tab("order");
      assert.ok(document.activeElement === evening && !form.entryResume.ready());
    }
    let fresh = destination === "new" ? noon : destination === "reselect" ? evening : null;
    if (fresh) enter(fresh);
    const useField = () => {
      if (roundTrip === "filled") return h.run("rxNotify")(evening);
      if (roundTrip !== "click" && roundTrip !== "input") return;
      if (roundTrip === "input") {
        evening.value = "1.25";
        expectedRx.lines[1].dosage.portions[2] = "1.25";
      }
      evening.dispatchEvent(new StubEvent(roundTrip, {bubbles: true}));
      fresh = evening;
    };
    if (!repeat) useField();
    if (destination === "open") tab("prep");
    reads.at(-1)({patient});
    if (repeat === "waiting") {
      await settle();
      assert.ok(!form.entryResume.ready());
      h.answers["hc/pharmacy/prescriptions"] = {items: [record]};
    } else await last;
    if (again) {
      if (finishPrescription) finishPrescription({items: [record]});
      else reads[0]({patient: h.patient});
      await first;
    }
    await settle();
    const label = [Object.keys(change || {}), again, destination, roundTrip, repeat].join("/");
    if (repeat) {
      assert.ok(document.activeElement === (fresh || evening), label);
      useField();
      const next = interrupt();
      reads.at(-1)({patient});
      await next;
      if (finishPrescription) {
        finishPrescription({items: [record]});
        await last;
        await settle();
      }
    }
    assert.ok(form.entryResume.ready(), label);
    const expected = change ? fresh : evening;
    const guide = form.querySelector(".rx-entry-return");
    assert.equal(guide.hidden, repeat ? !expected : Boolean(change), label);
    if (repeat && expected) {
      // Moving focus to the return button commits the text typed before interruption.
      if (roundTrip === "input") expected.dispatchEvent(new StubEvent("change", {bubbles: true}));
      button(guide, "編集に戻る").click();
      assert.ok(document.activeElement === expected, label);
    }
    const stageReturn = () => {
      button(form, "差分・確認").click();
      document.body.focus();
      button(form, "入力に戻る").click();
      assert.ok(document.activeElement === (expected || editor), label);
    };
    if (destination === "stage") stageReturn();
    else {
      for (const key of ["prep", "dose"]) {
        if (key !== "prep" || destination !== "open") tab(key);
        const body = form.querySelector(".rx-view-body");
        assert.ok(!body.hidden, label);
        assert.equal(body.querySelectorAll(".rx-view-mark").length, expected ? 1 : 0, label);
        assert.equal(body.querySelectorAll(".rx-view-drug").some(item => item.getAttribute("aria-current") === "true"),
          Boolean(expected), label);
      }
      tab("order");
      assert.ok(document.activeElement === (expected || editor), label);
      if (fresh) stageReturn();
    }
    assert.ok(grid.instructionInput === editor);
    if (roundTrip === "input") assert.equal(evening.value, "1.25");
    assert.equal(JSON.stringify(grid.collect()), JSON.stringify(expectedRx));
    if (repeat && roundTrip === "input") {
      const next = interrupt();
      reads.at(-1)({patient});
      await next;
      assert.ok(!guide.hidden, label);
      evening.value = "1.5";
      evening.dispatchEvent(new StubEvent("change", {bubbles: true}));
      button(guide, "編集に戻る").click();
      assert.ok(guide.hidden && document.activeElement === document.body, label);
    }
    assert.equal(h.updated().length + h.created().length + h.reviews.length, 0);
  } finally {form.remove(); h.restore();}
}

function packingRecord(count) {
  const lines = Array.from({length: count}, (_, i) => rxElectronicLine("合成同名錠 " + (i + 1) + "mg", {
    entry: RX_TEST_MEALS, rp_no: Math.floor(i / 2) + 1, amount: "3", timings: ["morning", "noon", "evening"],
    drug_code: String(690000101 + i)}));
  const instructions = ["morning", "evening"].map(timing => ({kind: "packing", status: "confirmed",
    origin: {kind: "manual"}, targets: [count - 1, count].map(number => ({scope: "line", number})), timings: [timing],
    value: {method: "separate", reason: "timing"}}));
  return rxPreviousRecord({lines, rp_numbers: lines.map(line => line.rp_no), prep_groups: [], mixes: [], instructions});
}

// Cell buttons are built when their disclosure opens.
function openSources(root) {
  for (const box of root.querySelectorAll(".rx-dose-source")) {
    box.open = true;
    box.ontoggle();
  }
}

async function checkPackingReturn() {
  const h = rxWorkspaceHarness(), record = packingRecord(60);
  const form = h.run("rxForm")(1, record, () => assert.fail("inspection cannot save"));
  document.body.append(form);
  try {
    await settle();
    const grid = form.grid, body = form.querySelector(".rx-view-body");
    const evening = () => body.querySelectorAll("button").find(b => /60行目.*夕.*追加指示2.*包装を修正/.test(b.getAttribute("aria-label")));
    form.querySelector('[data-rx-view="dose"]').click();
    openSources(body);
    const link = evening();
    assert.ok(link);
    form.rxComposing = grid.rows()[59].inputs.drug_name;
    link.click();
    assert.ok(!grid.instructionInput);
    form.rxComposing = null;
    const modal = document.createElement("dialog");
    modal.open = true;
    document.body.append(modal);
    link.click();
    modal.remove();
    assert.ok(!grid.instructionInput);
    link.click();
    const panel = grid.instructionPanel, method = panel.querySelector('[name="ix_pack_method"]');
    assert.ok(method && document.activeElement === method);
    assert.equal(panel.querySelector("legend").textContent, "追加指示2を編集");
    const reason = panel.querySelector('[name="ix_pack_reason"]');
    h.type(form, "powder", reason);
    button(panel, "指示を反映").click();
    assert.equal(grid.instructions[0].value.reason, "timing");
    assert.equal(grid.instructions[1].value.reason, "powder");
    button(form, "服用・投与に戻る").click();
    assert.ok(document.activeElement === evening(), "same drug, same time and same shared instruction");
    evening().click();
    button(panel, "やめる").click();
    record.version++;
    button(form, "服用・投与に戻る").click();
    assert.ok(document.activeElement === body);
    assert.match(content(form.querySelector(".rx-next")), /版が変わり/);
    assert.equal(h.reviews.length + h.created().length + h.updated().length, 0);
  } finally {form.remove(); h.restore();}
}

// 種類や状態を変えると詳細欄は作り直され、入力欄の控えが画面から外れる。
async function checkPackingReopenAfterRedraw() {
  for (const [name, value] of [["ix_status", "unknown"], ["ix_kind", "processing"]]) {
    const h = rxWorkspaceHarness();
    const form = h.run("rxForm")(1, packingRecord(4), () => assert.fail("inspection cannot save"));
    document.body.append(form);
    try {
      await settle();
      const grid = form.grid, body = form.querySelector(".rx-view-body"), panel = grid.instructionPanel;
      const evening = () => {
        openSources(body);
        return body.querySelectorAll("button").find(b => /4行目.*夕.*追加指示2.*包装を修正/.test(b.getAttribute("aria-label")));
      };
      form.querySelector('[data-rx-view="dose"]').click();
      evening().click();
      const method = panel.querySelector('[name="ix_pack_method"]');
      assert.ok(document.activeElement === method);
      panel.querySelector('[name="' + name + '"]').value = value;
      panel.querySelector('[name="' + name + '"]').onchange();
      // The stub keeps the parent of a replaced child; a browser drops it.
      const area = method.closest(".rx-ix-confirm");
      assert.ok(area && !area.parentNode.children.includes(area), "the detail fields are redrawn: " + name);
      area.parentNode = null;
      button(form, "服用・投与に戻る").click();
      evening().click();
      assert.ok(document.activeElement === panel.querySelector('[name="ix_kind"]'), name);
      assert.equal(panel.querySelector("legend").textContent, "追加指示2を編集");
    } finally {form.remove(); h.restore();}
  }
}

async function checkPackingReviewReturn() {
  for (const source of ["evening", "heading"]) {
    const h = rxWorkspaceHarness(), record = packingRecord(20);
    const form = h.run("rxForm")(1, record, () => assert.fail("review cannot save"));
    document.body.append(form);
    try {
      await settle();
      const grid = form.grid, submit = () => form.onsubmit({preventDefault() {}});
      h.review(({controls}) => {
        const table = controls.find(node => node.matches(".rx-dose-table"));
        table.open = true;
        table.ontoggle();
        openSources(table);
        const link = source === "heading" ? button(table, "追加指示2") :
          table.querySelectorAll("button").find(b => /20行目.*夕.*追加指示2.*包装を修正/.test(b.getAttribute("aria-label")));
        link.click();
        return null;
      });
      await submit();
      const panel = grid.instructionPanel;
      assert.equal(panel.querySelector("legend").textContent, "追加指示2を編集");
      h.type(form, "powder", panel.querySelector('[name="ix_pack_reason"]'));
      button(panel, "指示を反映").click();
      assert.equal(grid.instructions[1].value.reason, "powder");
      assert.equal(h.reviews.length, 1);
      h.review(() => null);
      await submit();
      const returning = rxReviewLinks(h.reviews[1]).filter(b => b.dataset.reviewReturn);
      assert.equal(returning.length, 1, source);
      assert.match(returning[0].getAttribute("aria-label"), /追加指示2.*20行目.*夕.*別包の理由 散剤/s);
      assert.equal(h.created().length + h.updated().length, 0);
    } finally {form.remove(); h.restore();}
  }
}

async function checkEmptyEntryView() {
  const h = rxWorkspaceHarness();
  let form = null;
  try {
    form = h.run("rxForm")(1, null, () => assert.fail("view must not save"));
    document.body.append(form);
    await settle();
    const grid = form.grid, name = grid.rows()[0].inputs.drug_name;
    for (const mode of ["prep", "dose"]) {
      form.querySelector('[data-rx-view="' + mode + '"]').click();
      assert.equal(form.querySelector(".rx-view-body").hidden, true);
      assert.equal(document.activeElement, name);
      assert.match(content(form), /薬品名を入力すると、この薬の/);
      assert.equal(form.querySelector('[data-rx-view="order"]').getAttribute("aria-pressed"), "true");
    }
    assert.equal(h.reviews.length, 0);
  } finally {form?.remove(); h.restore();}
}

async function checkDoseTable() {
  const h = rxWorkspaceHarness();
  try {
    const show = node => {
      const panel = node.querySelector(".rx-dose-table");
      panel.open = true;
      panel.ontoggle();
      return panel;
    };
    const master = {...RX_TEST_AM, timings: ["morning"]};
    const record = rxPreviousRecord({rp_numbers: [1, 2, 3, 3], direction_masters: {[master.code]: master}});
    record.lines.forEach((line, index) => {line.rp_no = record.rp_numbers[index];});
    record.mixes[0].rp_no = 3;
    record.lines[0].timings = [];
    record.lines[1].timings = ["waking"];
    record.prep_groups.push({...record.prep_groups[0], group_no: 2, label: "合成包乙", positions: [1]});
    const form = h.run("rxForm")(1, record, () => {});
    await settle();
    const before = JSON.stringify(form.grid.collect());
    const choose = key => form.querySelector('[data-rx-view="' + key + '"]').click();
    const live = form.querySelector(".rx-view-body");
    choose("dose");
    assert.equal(live.hidden, false);
    for (const panel of [show(h.run("rxReadView")(record)), live]) {
      assert.match(content(panel), /起床時/);
      assert.match(content(panel), /用法コードの時点/);
      assert.match(content(panel), /包A.*合成包乙/s);
      assert.match(content(panel), /1錠/);
      assert.match(content(panel), /時点の表に入らない薬.*外用/s);
    }
    const initial = live.querySelector(".rx-view-drug");
    choose("prep");
    initial.click();
    assert.equal(live.hidden, false, "a stale view cannot navigate");
    const second = live.querySelectorAll(".rx-view-drug").find(item => item.rxSource === form.grid.rows()[1]);
    assert.match(content(second), /2行目/);
    second.click();
    assert.equal(live.hidden, true);
    assert.equal(document.activeElement, form.grid.rows()[1].inputs.drug_name);
    assert.equal(JSON.stringify(form.grid.collect()), before);
    assert.equal(record.lines[0].timings.length, 0);
    const lines = [rxElectronicLine("合成不均等", {timings: ["morning", "noon"], portions: ["1", "2"], per_day: 2}),
      rxElectronicLine("合成包外", {timings: ["morning"], pack_exclusion: "light"}),
      rxElectronicLine("合成隔日", {interval_days: 2}), rxElectronicLine("合成頓服", {form: "2"}),
      rxElectronicLine("合成不明", {unreadable_direction: true, direction: null}),
      rxElectronicLine("合成旧式", {direction: null, usage_read: "rule", timings: ["noon"]}),
      rxElectronicLine("合成回数不一致", {per_day: 2})];
    const panel = h.run("rxDoseTable")(() => ({lines, direction_masters: record.direction_masters}));
    panel.open = true; panel.ontoggle();
    assert.match(content(panel), /不均等 1錠・2錠/);
    assert.match(content(panel), /包外（遮光）/);
    assert.match(content(panel), /隔日・間隔指定.*頓服.*用法を読み取れません.*合成旧式.*時点の記録なし.*合成回数不一致.*時点の記録なし/s);
    assert.doesNotMatch(content(panel), /用法コードの時点|起床時/);
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {h.restore();}
}

function checkScopedDoseViews() {
  const h = rxWorkspaceHarness();
  try {
    const drug = rp_no => rxElectronicLine("合成同名錠 5mg", {rp_no, timings: ["morning", "evening"], per_day: 2,
      amount: "2", single: "1", started_on: "2026-12-01", ended_on: "2026-12-07"});
    const packing = (scope, number, method, extra = {}) => ({
      kind: "packing", status: "confirmed", targets: [{scope, number}], timings: ["morning"],
      value: {method, ...(method === "excluded" ? {exclusion_reason: "light"} : {})}, ...extra,
    });
    const rx = {
      lines: [{...drug(1), one_pack: true}, {...drug(2), pack_exclusion: "moisture", pack_exclusion_note: "合成の理由"},
        drug(3), {...drug(4), one_pack: true}],
      prep_groups: [
        {group_no: 1, label: "合成共通名", kind: "one_pack", positions: [1, 4], timings: ["evening"]},
        {group_no: 2, label: "合成共通名", kind: "one_pack", positions: [4], timings: ["morning"]},
        {group_no: 3, kind: "crush", positions: [1], timings: ["morning"]},
      ],
      instructions: [
        packing("rp", 1, "excluded"),
        packing("line", 3, "separate", {starts_on: "2026-12-01", ends_on: "2026-12-03"}),
        packing("line", 3, "excluded", {starts_on: "2026-12-04", ends_on: "2026-12-07"}),
        {kind: "processing", status: "confirmed", targets: [{scope: "group", number: 3}],
          value: {method: "crush", confirmation: {status: "unconfirmed"}}},
      ], unverified_products: [2],
    };
    const before = structuredClone(rx), jumps = [];
    const panel = h.run("rxDoseTable")(() => rx, ref => jumps.push(ref));
    panel.open = true;
    panel.ontoggle();
    const table = () => panel.querySelector(".rx-dose-grid").querySelector("tbody");
    const at = (n, time) => content(table().children[n - 1].querySelector('[data-label="' + time + '"]'));
    assert.match(at(1, "朝"), /包外（遮光）.*粉砕3・薬剤師未確認/s);
    assert.equal(at(1, "朝").match(/粉砕/g).length, 1);
    const methods = [], projected = h.run("rxDoseProjection")(rx).rows[0];
    h.run("rxDoseMarks")(projected, "morning", (text, number) => methods.push([text, number]));
    assert.deepEqual(methods, [["剤全体 包外（遮光）", 1], ["粉砕3・薬剤師未確認", 4]]);
    const eveningMarks = h.run("rxDoseMarks")(projected, "evening", () => assert.fail("夕に追加指示はない"));
    assert.deepEqual([...eveningMarks], ["一包化1　合成共通名"]);
    assert.doesNotMatch(at(1, "朝"), /一包化|全時点|包装の範囲/);
    assert.match(at(1, "夕"), /一包化1.*合成共通名/);
    assert.doesNotMatch(at(1, "夕"), /包外|粉砕|包装の範囲/);
    for (const time of ["朝", "夕"]) assert.match(at(2, time), /包外（吸湿）・全時点/);
    assert.match(content(table().children[1]), /薬品未照合/);
    assert.match(at(3, "朝"), /2026-12-01〜2026-12-03.*別包.*2026-12-04〜2026-12-07.*包外/s);
    assert.doesNotMatch(at(3, "朝"), /包装の範囲/);
    assert.doesNotMatch(at(3, "夕"), /別包|包外/);
    assert.match(at(4, "朝"), /一包化2/);
    assert.match(at(4, "夕"), /一包化1/);
    assert.doesNotMatch(at(4, "夕"), /一包化2|包外/);
    const prep = button(panel, "調剤別");
    prep.onclick();
    assert.equal(prep.getAttribute("aria-pressed"), "true");
    const sections = panel.querySelectorAll(".rx-pack-set");
    const section = word => sections.find(node => content(node.querySelector("h4")).includes(word));
    const evening = section("一包化1");
    assert.match(content(evening), /夕.*剤1.*1行目.*剤4.*4行目/s);
    assert.doesNotMatch(content(evening), /包外|粉砕|一包化2|2行目|3行目/);
    assert.match(content(section("追加指示1")), /剤全体 朝 包外（遮光）.*1行目/s);
    assert.doesNotMatch(content(section("追加指示1")), /2行目|全時点/);
    assert.match(content(section("包外（全時点）")), /2行目.*吸湿.*合成の理由/s);
    assert.doesNotMatch(content(section("包外（全時点）")), /1行目|3行目|4行目/);
    evening.querySelector(".rx-view-drug").onclick();
    evening.querySelector("button").onclick();
    section("追加指示1").querySelector("button").onclick();
    assert.equal(jumps[0].row.line, rx.lines[0]);
    assert.equal(jumps[1].group, rx.prep_groups[0]);
    assert.equal(jumps[2].number, 1);
    assert.deepEqual(rx, before);
    rx.instructions[2].starts_on = "2026-12-03"; // Both include the boundary day.
    Object.assign(rx.instructions[3], {starts_on: "2026-12-02", ends_on: "2026-12-04"});
    rx.prep_groups[2].label = "合成粉末";
    button(panel, "服用・投与").onclick();
    assert.match(at(1, "朝"), /粉砕3　合成粉末・薬剤師未確認 2026-12-02〜2026-12-04/);
    assert.doesNotMatch(at(1, "夕"), /粉砕|合成粉末|2026-12-02/);
    assert.match(at(3, "朝"), /包装の範囲を確認/);
    assert.doesNotMatch(at(3, "夕"), /包装の範囲を確認/);
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

function timedPrescription() {
  const pair = (rp_no, start) => rxElectronicLine("合成同名錠 5mg", {rp_no, drug_code: "69000000" + rp_no,
    entry: {code: "1012040400000000", name: "１日２回朝夕食後　服用", per_day: 2}, timings: ["morning", "evening"],
    amount: "2", single: "1", one_pack: true, started_on: start, ended_on: "2027-01-14", days: rp_no === 1 ? 14 : 7});
  const lines = [pair(1, "2027-01-01"), pair(2, "2027-01-08")];
  const prep_groups = [{group_no: 1, kind: "one_pack", positions: [1, 2], label: "合成の朝包", timings: ["morning"]}];
  const evening = {kind: "packing", status: "confirmed", targets: [{scope: "line", number: 1}], timings: ["evening"]};
  const instructions = [
    {...evening, starts_on: "2027-01-01", ends_on: "2027-01-09", value: {method: "one_pack", group_label: "合成の夕包"}},
    {...evening, starts_on: "2027-01-10", ends_on: "2027-01-14", value: {method: "separate", reason: "physician", group_label: "合成の別包"}},
  ];
  return rxPreviousRecord({lines, rp_numbers: [1, 2], prep_groups, instructions, mixes: [], issued_on: "2027-01-01"});
}

function doseDate(panel, day) {
  const date = panel.querySelector(".rx-dose-day");
  date.value = day;
  for (const type of ["input", "change"]) date.dispatchEvent(new StubEvent(type, {bubbles: true}));
}

function openDoseSource(cell, i = 0) {
  const source = cell.querySelectorAll(".rx-dose-source")[i];
  source.open = true;
  source.ontoggle();
  return source;
}

function doseScheduleRecord() {
  const twice = (rp_no, drug, extra) => rxElectronicLine(drug, {rp_no, drug_code: "69000000" + rp_no,
    entry: {code: "1012040400000000", name: "１日２回朝夕食後　服用", per_day: 2}, timings: ["morning", "evening"],
    amount: "2", single: "1", started_on: "2028-03-01", ended_on: "2028-03-07", ...extra});
  const lines = [twice(1, "合成錠甲", {one_pack: true}),
    twice(2, "合成錠乙", {supplements: [{kind: "2", text: "一包化"}, {kind: "4", text: "粉砕"}]}),
    twice(3, "合成錠丙", {one_pack: true})];
  const prep_groups = [
    {group_no: 1, kind: "one_pack", positions: [1, 3], timings: ["morning"], label: "合成の朝包"},
    {group_no: 2, kind: "one_pack", positions: [3], timings: ["evening"], label: "合成の夕包"},
  ];
  const instructions = [
    {kind: "schedule", status: "confirmed", targets: [{scope: "rp", number: 1}], timings: ["morning"],
      ends_on: "2028-03-02", value: {pattern: "daily"}, origin: {kind: "manual"}},
    {kind: "packing", status: "omitted", targets: [{scope: "group", number: 2}], origin: {kind: "manual"}},
  ];
  return rxPreviousRecord({lines, rp_numbers: [1, 2, 3], prep_groups, instructions, mixes: [], issued_on: "2028-03-01"});
}

async function checkDoseScheduleReview() {
  const h = rxWorkspaceHarness({pharmacist: true}), rx = doseScheduleRecord();
  rx.instructions[0].value.quantity = {amount: "1/2", unit: "錠", meaning: "single", basis: "product"};
  const original = structuredClone(rx);
  const form = h.run("rxForm")(1, rx, () => {});
  document.body.append(form);
  try {
    await settle();
    button(form, "処方内容").click();
    const values = () => JSON.stringify([form.grid.collect(), form.grid.collectInstructions()]);
    const before = values();
    form.querySelector('[data-rx-view="dose"]').click();
    const editor = form.querySelector(".rx-view-body");
    h.review(() => false);
    await form.onsubmit({preventDefault() {}});
    await settle();
    const review = h.reviews.at(-1).controls.find(node => node.className === "rx-dose-table");
    const history = h.run("rxReadView")(rx).querySelector(".rx-dose-table");
    const requests = h.reads.length + h.posts.length;
    for (const panel of [editor, review, history]) {
      if (panel !== editor) {panel.open = true; panel.ontoggle();}
      const table = panel.querySelector(".rx-dose-grid"), rows = table.querySelector("tbody").children;
      const cell = (n, time) => rows[n - 1].querySelector('[data-label="' + time + '"]');
      const status = () => content(panel.querySelector(".rx-dose-status"));
      doseDate(panel, "2028-03-02");
      assert.match(content(cell(1, "朝")), /1錠.*合成の朝包/s);
      assert.match(content(cell(1, "朝")), /処方行の1回量 1錠.*追加指示1.*1回 製剤量 1\/2錠.*1回量が異なります/s);
      assert.doesNotMatch(content(cell(1, "夕")), /1\/2錠|異なります/);
      doseDate(panel, "2028-03-05");
      assert.match(content(cell(1, "朝")), /期間外.*追加指示1/);
      assert.doesNotMatch(content(cell(1, "朝")), /1錠|1\/2錠|○|一包化|記録なし/);
      assert.match(content(cell(1, "夕")), /1錠/);
      assert.match(content(panel.querySelector(".rx-view-rule")), /追加指示1.*服用スケジュール.*朝.*2028-03-02/s);
      assert.match(content(openDoseSource(cell(3, "朝"))), /1行目.*合成錠甲.*表示日は期間外/s);
      assert.match(content(rows[1].querySelector("th")), /一包化.*粉砕/s);
      for (const time of ["朝", "夕"]) {
        assert.match(content(cell(2, time)), /原指示.*確認/);
        assert.doesNotMatch(content(cell(2, time)), /記録なし|一包化|粉砕/);
      }
      assert.match(content(cell(3, "夕")), /合成の夕包.*記載なし/s);
      button(table, "朝").click();
      assert.equal(rows[0].hidden, true);
      assert.match(status(), /朝のみ.*2 \/ 3薬.*夕1薬/);
      button(table, "朝").click();
      button(table, "夕").click();
      assert.equal(rows[0].hidden, false);
      assert.match(status(), /夕のみ.*3 \/ 3薬.*朝1薬/);
      button(panel, "全件に戻す").click();
      assert.match(content(cell(1, "朝")), /1錠.*合成の朝包/s);
    }
    assert.equal(values(), before);
    assert.deepEqual(rx, original);
    assert.equal(h.reads.length + h.posts.length, requests);
    assert.equal(h.updated().length, 0);
  } finally {form.remove(); h.restore();}
}

function checkDoseScheduleGaps() {
  const h = rxWorkspaceHarness();
  try {
    const rx = doseScheduleRecord(), [line] = rx.lines, [first] = rx.instructions;
    line.direction_master = {code: line.direction.code, name: line.usage, timings: line.timings, per_day: 2};
    line.timings = [];
    line.ended_on = null;
    const second = {...first, targets: [{scope: "line", number: 1}], starts_on: "2028-03-04", ends_on: "2028-03-06"};
    const root = document.createElement("div");
    const draw = instructions => h.run("rxDrawDoseView")(root, {lines: [line], instructions}, "dose");
    const at = time => content(root.querySelector('[data-label="' + time + '"]'));
    draw([second, first]);
    doseDate(root, "2028-03-03");
    assert.match(at("朝"), /期間外/);
    assert.match(at("夕"), /1錠/);
    button(root, "朝").click();
    assert.match(content(root.querySelector(".rx-dose-status")), /0 \/ 1薬.*夕1薬/);
    for (const day of ["02", "04", "06"]) {
      doseDate(root, "2028-03-" + day);
      assert.match(at("朝"), /1錠.*一包化/s);
      assert.equal(root.querySelector("tbody").firstChild.hidden, false);
    }
    draw([{...first, targets: [{scope: "prescription"}], timings: []}]);
    doseDate(root, "2028-03-05");
    assert.equal(root.querySelector("tbody").firstChild.hidden, true);
    draw([{...first, _needsReconfirm: true}, {...first, stale: "course"}, {...first, status: "unknown", value: undefined}]);
    doseDate(root, "2028-03-05");
    assert.match(at("朝"), /1錠/);
    assert.equal(h.reads.length + h.posts.length, 0);
  } finally {h.restore();}
}

function checkDosePeriodBounds() {
  const h = rxWorkspaceHarness();
  try {
    const rx = doseScheduleRecord(), [line] = rx.lines, [schedule] = rx.instructions;
    const panel = h.run("rxDoseTable")(() => rx);
    panel.open = true;
    const cell = (time, n = 1) => panel.querySelector("tbody").children[n - 1].querySelector('[data-label="' + time + '"]');
    const morning = () => content(cell("朝"));
    const status = () => content(panel.querySelector(".rx-dose-status"));
    line.ended_on = null;
    schedule.starts_on = "2028-03-01";
    delete schedule.ends_on;
    schedule.value.calendar_days = 2;
    panel.ontoggle();
    for (const day of ["01", "02"]) {
      doseDate(panel, "2028-03-" + day);
      assert.match(morning(), /1錠.*合成の朝包/s);
    }
    for (const day of ["03", "05"]) {
      doseDate(panel, "2028-03-" + day);
      assert.match(morning(), /期間外.*追加指示1/);
      assert.doesNotMatch(morning(), /1錠|○|一包化|記録なし/);
      assert.match(content(cell("夕")), /1錠/);
      assert.match(content(openDoseSource(cell("朝", 3))), /合成錠甲.*3\/2.*期間外.*追加指示1/s);
    }
    button(panel, "夕").click();
    assert.match(status(), /夕のみ.*朝1薬/);
    button(panel, "全件に戻す").click();
    // A recorded end also has to match the calendar, even across a leap day.
    schedule.starts_on = "2028-02-29";
    panel.ontoggle();
    doseDate(panel, "2028-02-28");
    assert.match(morning(), /期間外/);
    doseDate(panel, "2028-03-01");
    assert.match(morning(), /1錠/);
    doseDate(panel, "2028-03-02");
    assert.match(morning(), /期間外/);
    line.ended_on = "2028-03-07";
    panel.ontoggle();
    doseDate(panel, "2028-03-07");
    assert.match(morning(), /期間要確認.*日数.*追加指示1/s);
    assert.doesNotMatch(morning(), /1錠|○|一包化|期間外/);
    schedule.value.calendar_days = 8;
    panel.ontoggle();
    doseDate(panel, "2028-03-07");
    assert.match(morning(), /1錠/);
    // An unknown instruction start cannot borrow the row's start or the issue date.
    delete schedule.starts_on;
    schedule.ends_on = "2028-03-02";
    schedule.value = {pattern: "daily", start_basis: "unknown"};
    panel.ontoggle();
    for (const day of ["2028-02-23", "2028-03-01", "2028-03-02"]) {
      doseDate(panel, day);
      assert.equal(panel.querySelector("tbody").firstChild.hidden, false);
      assert.match(morning(), /期間要確認.*開始日.*追加指示1/s);
      assert.doesNotMatch(morning(), /1錠|○|一包化|記録なし|期間外/);
      assert.match(status(), /期間要確認1薬/);
    }
    assert.match(content(openDoseSource(cell("朝", 3))), /合成錠甲.*開始日を確認.*追加指示1/s);
    button(panel, "夕").click();
    assert.doesNotMatch(status(), /期間要確認/);
    assert.match(status(), /朝1薬/);
    button(panel, "夕").click();
    button(panel, "朝").click();
    assert.match(status(), /期間要確認1薬/);
    doseDate(panel, "2028-03-03");
    assert.equal(panel.querySelector("tbody").firstChild.hidden, true);
    assert.match(morning(), /期間外/);
    assert.doesNotMatch(status(), /期間要確認/);
    schedule.timings = [];
    panel.ontoggle();
    doseDate(panel, "2028-03-02");
    assert.match(content(cell("夕")), /期間要確認/);
    assert.match(status(), /期間要確認1薬/);
    assert.equal(h.reads.length + h.posts.length, 0);
  } finally {h.restore();}
}

function checkDoseInstructionQuantities() {
  const h = rxWorkspaceHarness();
  try {
    const rx = doseScheduleRecord(), [line] = rx.lines, [schedule] = rx.instructions;
    const quantity = {amount: "1/2", unit: "錠", meaning: "single", basis: "product"};
    schedule.value.quantity = quantity;
    const panel = h.run("rxDoseTable")(() => rx);
    panel.open = true;
    const at = n => content(panel.querySelector("tbody").children[n - 1].querySelector('[data-label="朝"]'));
    const next = {...schedule, starts_on: "2028-03-03", ends_on: "2028-03-07",
      value: {pattern: "daily", quantity: {...quantity, amount: "1.00"}}};
    rx.instructions.push(next);
    panel.ontoggle();
    assert.match(at(1), /追加指示1.*1\/2錠.*異なります.*追加指示3.*1\.00錠/s);
    doseDate(panel, "2028-03-03");
    assert.match(at(1), /追加指示3.*1\.00錠/);
    assert.doesNotMatch(at(1), /追加指示1|1\/2錠|異なります/);
    line.dosage.single = "0.50";
    line.dosage.amount = "1";
    panel.ontoggle();
    doseDate(panel, "2028-03-02");
    assert.match(at(1), /0\.50錠.*1\/2錠/s);
    assert.doesNotMatch(at(1), /異なります/);
    for (const change of [{basis: "potency"}, {unit: "mg"}, {meaning: "day"}, {meaning: "total"}]) {
      schedule.value.quantity = {...quantity, ...change};
      panel.ontoggle();
      doseDate(panel, "2028-03-02");
      assert.doesNotMatch(at(1), /異なります/);
      if (change.meaning) assert.match(at(1), /(1日|全量) 製剤量 1\/2錠/);
      else assert.match(at(1), /単位・用量の基準を確認/);
    }
    schedule.value.quantity = quantity;
    schedule.targets = [{scope: "line", number: 1}, {scope: "line", number: 3}];
    panel.ontoggle();
    doseDate(panel, "2028-03-02");
    for (const n of [1, 3]) {
      assert.match(at(n), /追加指示1.*2薬.*薬ごとの量を確認/);
      assert.doesNotMatch(at(n), /1\/2錠|異なります/);
    }
    assert.match(content(panel.querySelector(".rx-view-rule")), /合成錠甲.*合成錠丙.*指示量 1回 製剤量 1\/2錠/s);
    assert.doesNotMatch(at(2), /薬ごとの量|追加指示1/);
    assert.equal(h.reads.length + h.posts.length, 0);
  } finally {h.restore();}
}

function checkDosePartialScheduleQuantity() {
  const h = rxWorkspaceHarness();
  try {
    const rx = doseScheduleRecord(), [first] = rx.instructions;
    rx.lines[0] = rxElectronicLine("合成朝錠", {single: "1", one_pack: true, started_on: "2028-03-01", ended_on: "2028-03-07",
      direction_master: {...RX_TEST_AM, timings: ["morning"]}});
    const quantity = {meaning: "total", amount: "6", unit: "錠", basis: "product"};
    rx.instructions = [{...first, timings: ["morning", "evening"], starts_on: "2028-03-01", ends_on: "2028-03-05",
      value: {pattern: "daily", quantity, per_day: 2}},
      {...first, starts_on: "2028-03-06", ends_on: undefined, status: "unknown", value: undefined}];
    const panel = h.run("rxReadView")(rx).querySelector(".rx-dose-table");
    panel.open = true;
    const morning = () => content(panel.querySelector('[data-label="朝"]'));
    for (const meaning of ["total", "day"]) {
      quantity.meaning = meaning;
      panel.ontoggle();
      for (const day of ["", "2028-03-05"]) {
        doseDate(panel, day);
        assert.match(morning(), /処方行の1回量 1錠.*追加指示1.*用量・回数は原本で確認/s);
        assert.doesNotMatch(morning(), /6錠|1日2回|期間要確認/);
      }
      assert.match(content(panel.querySelector(".rx-view-rule")), /朝・夕.*6錠.*1日2回/s);
      doseDate(panel, "2028-03-06");
      assert.match(morning(), /期間要確認.*追加指示2/s);
      assert.doesNotMatch(morning(), /1錠|6錠|追加指示1/);
    }
    quantity.meaning = "single";
    panel.ontoggle();
    doseDate(panel, "2028-03-05");
    assert.match(morning(), /1回 製剤量 6錠.*1回量が異なります/s);
    assert.equal(h.reads.length + h.posts.length, 0);
  } finally {h.restore();}
}

function checkDoseDayAgreement() {
  const h = rxWorkspaceHarness();
  try {
    const rx = doseScheduleRecord(), [first] = rx.instructions;
    const start = "2028-03-01", day = "2028-03-05", end = "2028-03-07";
    const quantity = {amount: "6", unit: "錠", meaning: "total", basis: "product"};
    const pending = {...first, starts_on: day, ends_on: day, status: "conflict", value: undefined};
    const panel = h.run("rxDoseTable")(() => rx);
    panel.open = true;
    const cell = (time, index = 0) => panel.querySelector("tbody").children[index].querySelector('[data-label="' + time + '"]');
    const at = time => content(cell(time));
    function compare(instructions) {
      rx.instructions = instructions;
      const original = structuredClone(rx);
      panel.ontoggle();
      doseDate(panel, day);
      const detail = panel.querySelector(".rx-schedule-days");
      detail.open = true;
      detail.ontoggle();
      detail.querySelector('[data-date="' + day + '"]').click();
      assert.deepEqual(rx, original);
      return content(detail.querySelector(".rx-schedule-selection"));
    }
    for (const timings of [[], ["morning", "evening"]]) for (const meaning of ["day", "total", "single"]) {
      const value = {pattern: "daily", dose_days: 7, quantity: {...quantity, meaning}, per_day: 2};
      const selected = compare([{...first, starts_on: start, ends_on: end, timings, value}, pending]);
      assert.match(at("朝"), /期間要確認.*矛盾あり.*追加指示2/s);
      assert.doesNotMatch(at("朝"), /錠|一包化|○/);
      button(panel.querySelector(".rx-dose-grid"), "夕").click();
      for (const text of [at("夕"), selected]) {
        assert.doesNotMatch(text, /1日2回/);
        if (meaning === "single") assert.match(text, /1回 製剤量 6錠.*回数は原本で確認/s);
        else {
          assert.match(text, /用量・回数は原本で確認/);
          assert.doesNotMatch(text, /6錠/);
        }
      }
      assert.match(content(panel.querySelector(".rx-view-rule")), /6錠.*1日2回/s);
      for (const adjacent of ["2028-03-04", "2028-03-06"]) {
        doseDate(panel, adjacent);
        assert.match(at("夕"), /6錠/);
        assert.doesNotMatch(at("夕"), /原本で確認/);
      }
      button(panel, "全件に戻す").click();
      assert.match(at("朝"), /期間要確認.*矛盾あり.*追加指示2/s);
      assert.doesNotMatch(at("朝"), /錠|一包化|○/);
      assert.match(at("夕"), /回数は原本で確認/);
      if (meaning !== "single") assert.doesNotMatch(at("夕"), /6錠/);
      else assert.match(at("夕"), /1回 製剤量 6錠/);
    }
    const common = {...first, starts_on: start, ends_on: end, timings: [], value: {pattern: "daily", quantity, per_day: 2}};
    rx.instructions = [common, {...pending, starts_on: start, ends_on: end}];
    panel.ontoggle();
    for (const date of ["", day, ""]) {
      doseDate(panel, date);
      assert.match(at("朝"), /期間要確認.*矛盾あり/s);
      assert.doesNotMatch(at("朝"), /錠|一包化/);
      assert.match(at("夕"), /用量・回数は原本で確認/);
      assert.doesNotMatch(at("夕"), /6錠/);
    }
    // An earlier, disjoint course still owns its full amount. The last day is inclusive.
    rx.instructions = [{...common, ends_on: "2028-03-04"},
      {...common, starts_on: day, value: {...common.value, quantity: {...quantity, amount: "7"}}},
      {...pending, starts_on: end, ends_on: end}];
    panel.ontoggle();
    assert.match(at("夕"), /追加指示1.*6錠.*追加指示2.*用量・回数は原本で確認/s);
    assert.doesNotMatch(at("夕"), /7錠/);
    const daily = {pattern: "daily", quantity: {...quantity, amount: "1/2", meaning: "single"}};
    const unknown = compare([{...first, starts_on: start, ends_on: end, timings: [], value: {pattern: "daily", quantity}},
      {...first, starts_on: undefined, ends_on: day, value: {...daily, start_basis: "unknown"}}]);
    assert.match(unknown, /開始日を確認/);
    for (const text of [at("夕"), unknown]) {
      assert.match(text, /用量は原本で確認/);
      assert.doesNotMatch(text, /6錠/);
    }
    for (const [ends_on, counts, reason] of [[end, {dose_days: 3}, /実服用日数/], [undefined, {calendar_days: 2}, /暦日数/]]) {
      const selected = compare([{...first, starts_on: start, ends_on, value: {...daily, ...counts}}]);
      for (const text of [at("朝"), selected]) {
        assert.match(text, /期間要確認/);
        assert.match(text, reason);
        assert.doesNotMatch(text, /1\/2錠|一包化|○|期間外/);
      }
      assert.doesNotMatch(at("朝"), /1錠/);
      assert.match(at("夕"), /1錠/);
      assert.match(content(openDoseSource(cell("朝", 2))), reason);
      assert.match(content(panel.querySelector(".rx-dose-status")), /期間要確認1薬/);
      assert.match(content(panel.querySelector(".rx-view-rule")), /1\/2錠/);
      assert.doesNotMatch(content(panel.querySelector(".rx-schedule-view")), /1\/2錠/);
    }
    rx.instructions = [{...first, starts_on: start, ends_on: end, value: {...daily, calendar_days: 7, dose_days: 7}}];
    panel.ontoggle();
    doseDate(panel, day);
    assert.match(at("朝"), /1\/2錠.*一包化/s);
    assert.equal(panel.querySelector(".rx-schedule-view"), null);
    assert.equal(h.reads.length + h.posts.length, 0);
  } finally {h.restore();}
}

function checkDoseGroupSchedules() {
  const h = rxWorkspaceHarness();
  try {
    const rx = doseScheduleRecord(), [line] = rx.lines, [schedule] = rx.instructions;
    const panel = h.run("rxDoseTable")(() => rx);
    panel.open = true;
    const check = (expected, outside = false) => {
      panel.ontoggle();
      doseDate(panel, "2028-03-02");
      const other = panel.querySelector("tbody").children.at(-1);
      const source = openDoseSource(other.querySelector('[data-label="朝"]'));
      const members = source.querySelectorAll("p").filter(node => content(node).includes("行目"));
      assert.equal(members.length, 2);
      assert.equal(content(members[0]).includes("日ごとの指示を確認"), expected);
      assert.equal(content(members[0]).includes("表示日は期間外"), outside);
      assert.doesNotMatch(content(members[1]), /日ごとの指示/);
      button(panel, "調剤別").click();
      const group = panel.querySelector(".rx-pack-set");
      assert.equal(content(group.querySelector(".rx-pack-member")).includes("日ごとの指示を確認"), expected);
      button(panel, "服用・投与").click();
    };
    schedule.value = {pattern: "cycle", on_days: 1, off_days: 1, phase: "on"};
    schedule.starts_on = line.started_on;
    check(true);
    schedule.timings = ["evening"];
    check(false);
    schedule.timings = [];
    schedule.value = {pattern: "specific_dates", dates: ["2028-03-01"]};
    line.ended_on = schedule.ends_on = "2028-03-01";
    check(true, true);
    rx.instructions = [];
    line.ended_on = "2028-03-07";
    check(false);
    line.interval_days = 2;
    check(true);
    line.interval_days = null;
    line.direction.supplements = [{kind: "3", text: "隔日"}];
    check(true);
    assert.equal(h.reads.length + h.posts.length, 0);
  } finally {h.restore();}
}

function checkDoseConditionalScope() {
  const h = rxWorkspaceHarness();
  try {
    const lines = [rxElectronicLine("合成定期錠", {timings: ["morning"], one_pack: true}),
      rxElectronicLine("合成頓服錠", {rp_no: 2, form: "2"})];
    const rx = rxPreviousRecord({lines, rp_numbers: [1, 2], mixes: [],
      prep_groups: [{group_no: 1, kind: "one_pack", positions: [1], timings: []}],
      instructions: [{kind: "schedule", status: "confirmed", targets: [{scope: "prescription"}],
        value: {pattern: "prn_conditional", condition: "合成の条件"}}]});
    const panel = h.run("rxDoseTable")(() => rx);
    panel.open = true; panel.ontoggle();
    assert.equal(panel.querySelector(".rx-schedule-view"), null);
    assert.match(content(panel.querySelector(".rx-prn")), /頓服・合成の条件/);
    const regular = panel.querySelector(".rx-dose-outside").firstChild;
    button(panel, "調剤別").click();
    for (const node of [regular, panel.querySelector(".rx-pack-member")]) {
      assert.match(content(node), /合成定期錠.*追加指示1.*条件付き頓用.*対象.*確認/s);
      assert.doesNotMatch(content(node), /日ごとの指示/);
    }
    assert.match(content(panel.querySelector(".rx-view-rule")), /追加指示1.*処方全体.*合成の条件/s);
    lines[0] = rxElectronicLine("合成定期錠", {entry: RX_TEST_12H, amount: "2", single: "1", one_pack: true});
    rx.direction_masters = {[RX_TEST_12H.code]: RX_TEST_12H};
    button(panel, "服用・投与").click();
    const unknown = content(panel.querySelector(".rx-dose-outside").firstChild);
    assert.match(unknown, /時点の記録なし.*追加指示1（条件付き頓用）の対象の薬を確認/s);
    assert.doesNotMatch(unknown, /日ごとの指示/);
    assert.equal(panel.querySelector(".rx-schedule-view"), null);
    assert.match(content(panel.querySelector(".rx-prn")), /頓服・合成の条件/);
    lines[0].per_day = 1;
    button(panel, "服用・投与").click();
    assert.match(content(panel.querySelector(".rx-dose-outside").firstChild), /時点の記録なし.*1日の回数.*追加指示1（条件付き頓用）/s);
    assert.equal(panel.querySelector(".rx-schedule-view"), null);
    assert.equal(h.reads.length + h.posts.length, 0);
  } finally {h.restore();}
}

function checkDoseHistoryCourses() {
  const h = rxWorkspaceHarness();
  try {
    const rx = doseScheduleRecord(), [first] = rx.instructions;
    const next = {...first, targets: [{scope: "line", number: 1}], starts_on: "2028-03-03", ends_on: "2028-03-05"};
    const draw = later => {
      rx.instructions = [later, first];
      const panel = h.run("rxReadView")(rx).querySelector(".rx-dose-table");
      panel.open = true;
      panel.ontoggle();
      return day => {
        doseDate(panel, "2028-03-" + day);
        const rows = panel.querySelector("tbody").children;
        const source = openDoseSource(rows.at(-1).querySelector('[data-label="朝"]'));
        const member = source.querySelectorAll("p").find(node => content(node).includes("1行目"));
        return {member: content(member), morning: content(rows[0].querySelector('[data-label="朝"]')),
          evening: content(rows[0].querySelector('[data-label="夕"]')), status: content(panel.querySelector(".rx-dose-status"))};
      };
    };
    const specific = {...next, value: {pattern: "specific_dates", dates: ["2028-03-03", "2028-03-05"]}};
    const at = draw(specific);
    assert.match(at("02").member, /3\/2/);
    for (const day of ["03", "05"]) {
      const {member} = at(day);
      assert.ok(member.includes("指定日 2028-03-" + day));
      assert.match(member, /追加指示1.*日ごとの指示を確認/);
      assert.doesNotMatch(member, /期間外|3\/2/);
    }
    assert.match(at("04").member, /表示日は指定日に含まれません.*日ごとの指示を確認/);
    assert.match(at("06").member, /表示日は期間外/);
    const cycle = draw({...next, timings: [], ends_on: undefined,
      value: {pattern: "cycle", on_days: 1, off_days: 1, phase: "on"}});
    assert.doesNotMatch(cycle("05").member, /期間外|3\/2/);
    assert.match(cycle("06").member, /日ごとの指示を確認/);
    const unclear = draw({...next, starts_on: undefined, value: {pattern: "daily", start_basis: "unknown"}});
    assert.match(unclear("05").member, /開始日を確認.*追加指示1/);
    for (const status of ["unknown", "conflict", "omitted"]) {
      const pending = draw({...next, status, value: undefined});
      assert.match(pending("02").morning, /1錠.*一包化/s);
      const {member, morning, evening, status: summary} = pending("05");
      assert.match(member, /確認.*追加指示1/);
      assert.doesNotMatch(member, /期間外/);
      assert.match(morning, /期間要確認.*追加指示1/s);
      assert.doesNotMatch(morning, /1錠|○|一包化|期間外/);
      assert.match(evening, /1錠/);
      assert.match(summary, /期間要確認1薬/);
      assert.match(pending("06").member, /表示日は期間外/);
    }
    for (const other of [{...specific, timings: ["evening"]}, {...specific, targets: [{scope: "line", number: 2}]},
      {...specific, stale: "course"}, {...next, status: "none", value: undefined},
      {...next, status: "not_applicable", value: undefined}]) {
      const {member} = draw(other)("05");
      assert.match(member, /期間外.*追加指示2/);
      assert.doesNotMatch(member, /指定日|追加指示1/);
    }
    // A count of dispensed days cannot supply a missing end for the later course.
    Object.assign(rx.lines[0], {days: 2, ended_on: null});
    const open = {...next, ends_on: undefined};
    const dated = calendar_days => draw({...open, value: {...specific.value, calendar_days}});
    const conflict = dated(2);
    assert.match(conflict("02").member, /3\/2/);
    for (const day of ["03", "05"]) {
      const {member} = conflict(day);
      assert.match(member, /指定日.*暦日数.*確認.*追加指示1/);
      assert.doesNotMatch(member, /指定日 2028|期間外|3\/2/);
    }
    const valid = dated(3);
    assert.match(valid("05").member, /指定日 2028-03-05/);
    assert.match(valid("04").member, /表示日は指定日に含まれません/);
    assert.match(draw({...open, value: {pattern: "every_other_day"}})("05").member, /終了日を確認.*追加指示1/);
    const mismatch = draw({...open, value: {...specific.value, dose_days: 1}});
    assert.match(mismatch("05").member, /実服用日数.*追加指示1/);
    assert.match(draw({...open, status: "unknown", value: undefined})("05").morning, /期間要確認.*追加指示1/s);
    assert.equal(h.reads.length + h.posts.length, 0);
  } finally {h.restore();}
}

function checkDoseHistoryIntervalConflict() {
  const h = rxWorkspaceHarness();
  try {
    const day = "2028-01-02", start = "2028-01-01", end = "2028-01-05";
    const lines = [1, 2].map(rp_no => rxElectronicLine("合成錠" + rp_no, {rp_no, drug_code: "69000000" + rp_no,
      timings: ["morning"], started_on: start, ended_on: end, single: "1", one_pack: true, days: rp_no === 1 ? 3 : 5}));
    const rx = rxPreviousRecord({lines, issued_on: start, rp_numbers: [1, 2], mixes: [],
      instructions: [{kind: "schedule", status: "confirmed", targets: [{scope: "line", number: 1}],
        value: {pattern: "specific_dates", dates: [day]}}]});
    for (const interval of [2, null]) {
      lines[0].interval_days = interval;
      const panel = h.run("rxReadView")(rx).querySelector(".rx-dose-table");
      panel.open = true; panel.ontoggle();
      doseDate(panel, day);
      const cell = panel.querySelector('[data-label="朝"]');
      assert.match(content(cell), /1錠.*一包化1/s);
      const member = openDoseSource(cell).querySelectorAll("p").find(node => content(node).includes("1行目"));
      const plan = panel.querySelector(".rx-schedule-view");
      if (interval) {
        assert.match(content(plan), /追加指示1.*処方行の間隔と追加指示を照合/s);
        assert.equal(plan.querySelector(".rx-schedule-days"), null);
        assert.match(content(member), /処方行の間隔と追加指示を照合.*追加指示1/);
        assert.doesNotMatch(content(member), /指定日 2028/);
      } else {
        assert.match(content(plan), /最初の指定.*2028-01-02/);
        assert.match(content(member), /指定日 2028-01-02（追加指示1）/);
      }
    }
    assert.equal(h.reads.length + h.posts.length, 0);
  } finally {h.restore();}
}

function checkDoseHistoryGroupTimings() {
  const h = rxWorkspaceHarness();
  try {
    const drug = (rp_no, name, extra) => rxElectronicLine(name, {rp_no, drug_code: "69000000" + rp_no,
      started_on: "2028-03-01", ended_on: "2028-03-07", single: "1", one_pack: true, ...extra});
    const evening = {entry: {name: "１日１回夕食後　服用", code: "1011000004000000", per_day: 1}, timings: ["evening"]};
    const lines = [drug(1, "合成朝錠", {}), drug(2, "合成夕錠", evening), drug(3, "合成夕隔日錠", {...evening, interval_days: 2}),
      drug(4, "合成夕指定錠", evening), drug(5, "合成時点不明錠", {usage_read: "rule", direction: null, timings: ["morning"]})];
    const positions = lines.map(line => line.rp_no);
    const rx = rxPreviousRecord({lines, rp_numbers: positions, mixes: [], issued_on: "2028-03-01",
      direction_masters: {[RX_TEST_AM.code]: {...RX_TEST_AM, timings: ["morning"]}},
      prep_groups: [{group_no: 1, kind: "one_pack", positions, timings: []}],
      instructions: [{kind: "schedule", status: "confirmed", targets: [{scope: "rp", number: 4}],
        value: {pattern: "specific_dates", dates: ["2028-03-05"]}}]});
    const original = structuredClone(rx);
    const projection = h.run("rxDoseProjection")(rx);
    for (const row of projection.rows.slice(2, 4)) assert.equal(row.slots, null, "表外の薬は時点別の一括変更に加えない");
    const panel = h.run("rxReadView")(rx).querySelector(".rx-dose-table");
    panel.open = true;
    panel.ontoggle();
    const rows = panel.querySelector("tbody").children;
    const cell = (n, time) => rows[n - 1].querySelector('[data-label="' + time + '"]');
    assert.equal(content(cell(2, "朝")), "—");
    assert.equal(content(cell(1, "夕")), "—");
    for (const day of ["", "2028-03-05"]) {
      doseDate(panel, day);
      button(panel, "朝").click();
      const morning = content(openDoseSource(cell(1, "朝")));
      assert.match(morning, /合成朝錠/);
      assert.doesNotMatch(morning, /合成夕/);
      assert.match(morning, /合成時点不明錠.*時点.*確認/);
      button(panel, "朝").click();
      const night = content(openDoseSource(cell(2, "夕")));
      assert.doesNotMatch(night, /合成朝錠/);
      assert.match(night, /合成夕錠.*合成夕隔日錠.*日ごとの指示を確認.*合成夕指定錠.*日ごとの指示を確認/s);
      assert.match(night, /合成時点不明錠.*時点.*確認/);
    }
    button(panel, "調剤別").click();
    assert.equal(panel.querySelector(".rx-pack-set").querySelectorAll(".rx-pack-member").length, lines.length);
    assert.deepEqual(rx, original);
    // A group instruction still opens its original scope, distinct from the filtered member list.
    rx.instructions.push({kind: "packing", status: "confirmed", targets: [{scope: "group", number: 1}],
      value: {method: "one_pack"}});
    const jumps = [], edit = h.run("rxDoseTable")(() => rx, ref => jumps.push(ref));
    edit.open = true;
    edit.ontoggle();
    const source = openDoseSource(edit.querySelector('[data-label="朝"]'));
    assert.doesNotMatch(source.querySelectorAll("p").map(content).join(""), /合成夕/);
    assert.match(content(source.querySelector(".hc-note")), /元の追加指示（絞り込み前）.*合成朝錠.*合成夕錠/s);
    assert.match(content(source), /元の指示は5薬/);
    source.querySelector("button").click();
    assert.equal(jumps[0].number, 2);
    assert.equal(jumps[0].timing, "morning");
    assert.equal(h.reads.length + h.posts.length, 0);
  } finally {h.restore();}
}

function checkDoseUnrelatedSchedule() {
  const h = rxWorkspaceHarness();
  try {
    const positions = [1, 2, 3];
    const lines = positions.map(rp_no => rxElectronicLine("合成錠" + rp_no, {rp_no, one_pack: true, single: "1",
      started_on: "2028-03-01", ended_on: rp_no === 2 ? null : "2028-03-07", timings: rp_no === 2 ? ["evening"] : ["morning"],
      entry: rp_no === 2 ? {name: "１日１回夕食後　服用", code: "1011000004000000", per_day: 1} : RX_TEST_AM}));
    const rx = rxPreviousRecord({lines, rp_numbers: positions, mixes: [], issued_on: "2028-03-01",
      prep_groups: [{group_no: 1, kind: "one_pack", positions, timings: []}],
      instructions: [{kind: "schedule", status: "confirmed", targets: [2, 3].map(number => ({scope: "line", number})),
        timings: ["morning"], value: {pattern: "specific_dates", dates: ["2028-03-05"]}}]});
    const original = structuredClone(rx);
    const projection = h.run("rxDoseProjection")(rx);
    assert.equal(projection.rows[1].slots, null, "夕の表示を戻しても一括変更の対象は広げない");
    const panel = h.run("rxReadView")(rx).querySelector(".rx-dose-table");
    panel.open = true;
    panel.ontoggle();
    const status = () => content(panel.querySelector(".rx-dose-status"));
    for (const day of ["", "2028-03-05"]) {
      doseDate(panel, day);
      assert.match(status(), /全時点.*2 \/ 2薬.*表外1薬/);
      assert.match(content(panel.querySelector(".rx-dose-outside")), /3行目.*日ごとの指示を確認/s);
      button(panel, "朝").click();
      assert.match(status(), /朝のみ.*1 \/ 2薬.*夕1薬/);
      const morning = content(openDoseSource(panel.querySelector('[data-label="朝"]')));
      assert.match(morning, /3行目.*指定日 2028-03-05/);
      assert.doesNotMatch(morning, /2行目/);
      button(panel, "全件に戻す").click();
      doseDate(panel, day);
      button(panel, "夕").click();
      const row = panel.querySelector("tbody").children[1];
      assert.equal(row.hidden, false);
      const night = content(openDoseSource(row.querySelector('[data-label="夕"]')));
      assert.match(night, /一包化1.*2行目.*3\/7.*日数から計算/s);
      assert.doesNotMatch(night, /日ごとの指示|指定日|3行目/);
      button(panel, "全件に戻す").click();
    }
    assert.deepEqual(rx, original);
    assert.equal(h.reads.length + h.posts.length, 0);
  } finally {h.restore();}
}

function checkDoseSupplements() {
  const h = rxWorkspaceHarness();
  try {
    const root = document.createElement("div"), rx = doseScheduleRecord(), line = rx.lines[1];
    for (const [supplement, check, absent] of [[0, "包装", "加工"], [1, "加工", "包装"]]) {
      const direction = {...line.direction, supplements: [line.direction.supplements[supplement]]};
      h.run("rxDrawDoseView")(root, {lines: [{...line, direction}], instructions: []}, "dose");
      const morning = content(root.querySelector('[data-label="朝"]'));
      assert.ok(morning.includes(check + "の対象は原指示で確認"));
      assert.ok(morning.includes(absent + "の記録なし"));
      assert.doesNotMatch(morning, /包装・加工の記録なし|一包化|粉砕/);
      button(root, "朝").click();
      assert.doesNotMatch(content(root.querySelector(".rx-dose-status")), /他の時点/);
    }
    const omitted = {...rx.instructions[1], targets: [{scope: "line", number: 1}], timings: ["evening"]};
    h.run("rxDrawDoseView")(root, {lines: [line], instructions: [omitted]}, "dose");
    assert.match(content(root.querySelector('[data-label="夕"]')), /包装.*記載なし/);
    button(root, "朝").click();
    assert.doesNotMatch(content(root.querySelector(".rx-dose-status")), /他の時点/);
  } finally {h.restore();}
}

function checkDoseFilters() {
  const h = rxWorkspaceHarness();
  try {
    h.model.readOnly = true;
    const rx = timedPrescription();
    rx.lines[1].dosage.single = "1.00";
    rx.lines.push(rxElectronicLine("合成別包", {rp_no: 3, timings: ["evening"], usage: "夕食前"}),
      rxElectronicLine("合成起床時", {rp_no: 4, timings: ["waking"], usage: "起床時"}),
      rxElectronicLine("合成時点不明", {rp_no: 5, usage: "朝食後", direction: null, usage_read: "rule"}),
      rxElectronicLine("合成不均等", {rp_no: 6, per_day: 3, amount: "4", portions: ["1", "2", "1"],
        portion_codes: ["A", "", "C"], timings: ["morning", "noon", "evening"]}));
    rx.rp_numbers.push(3, 4, 5, 6);
    rx.instructions.push({...packingRule([{scope: "line", number: 3}]), timings: ["evening"]},
      {kind: "processing", status: "none", targets: [{scope: "line", number: 2}], timings: ["morning"]},
      {kind: "processing", status: "confirmed", targets: [{scope: "line", number: 1}], timings: ["morning"],
        value: {method: "crush", confirmation: {status: "unconfirmed"}}});
    const original = structuredClone(rx);
    const panel = h.run("rxReadView")(rx).querySelector(".rx-dose-table");
    panel.open = true;
    panel.ontoggle();
    const table = panel.querySelector(".rx-dose-grid");
    const rows = table.querySelector("tbody").children, visible = () => rows.filter(r => !r.hidden);
    const cell = (n, when) => rows[n - 1].querySelector('[data-label="' + when + '"]');
    const status = () => panel.querySelector(".rx-dose-status").textContent;
    const morning = button(table, "朝"), reset = button(panel, "全件に戻す");
    assert.equal(rows.length, 5);
    assert.equal(panel.querySelectorAll(".rx-dose-grid").length, 1);
    assert.match(content(cell(1, "朝")), /合成の朝包.*粉砕・薬剤師未確認/s);
    assert.match(content(cell(2, "朝")), /加工・指示なし/);
    assert.match(content(cell(2, "夕")), /包装・加工の記録なし/);
    assert.match(content(rows[4]), /時点コード A.*時点コード 空欄.*時点コード C/s);
    assert.equal(cell(5, "朝").querySelector("strong").textContent, "○");
    morning.click();
    assert.equal(morning.getAttribute("aria-pressed"), "true");
    assert.match(status(), /朝のみ.*3 \/ 5薬.*表外1薬（時点不明1薬）.*夕2薬/);
    assert.equal(panel.querySelector(".rx-dose-outside").hidden, false);
    assert.match(content(panel.querySelector(".rx-dose-outside")), /合成時点不明.*時点の記録なし/s);
    assert.deepEqual(visible(), [rows[0], rows[1], rows[4]]);
    assert.equal(cell(1, "朝").hidden, false);
    assert.equal(cell(1, "夕").hidden, true);
    assert.equal(rows[3].hidden, true);
    doseDate(panel, "2027-01-07");
    assert.deepEqual(visible(), [rows[0], rows[4]]);
    assert.match(status(), /期間要確認1薬/);
    const group = openDoseSource(cell(1, "朝"));
    assert.match(content(group), /2行目.*表示日は期間外/s);
    assert.doesNotMatch(content(group), /中止/);
    assert.equal(group.querySelector("button"), null);
    doseDate(panel, "2027-01-08");
    assert.equal(visible().length, 3);
    assert.doesNotMatch(content(openDoseSource(cell(1, "朝"))), /期間外/);
    const only = rows[1].querySelector(".rx-dose-only");
    only.click();
    assert.deepEqual(visible(), [rows[1]]);
    assert.match(status(), /2行目の全時点.*2027-01-08/);
    assert.ok(rows[1].children.every(node => !node.hidden));
    assert.equal(cell(2, "夕").querySelector("strong").textContent, "1.00錠");
    reset.click();
    assert.equal(document.activeElement, only);
    assert.equal(panel.querySelector(".rx-dose-day").value, "");
    assert.equal(visible().length, 5);
    assert.equal(reset.hidden, true);
    for (const [date, show, hide] of [["09", "合成の夕包", "合成の別包"], ["10", "合成の別包", "合成の夕包"],
      ["11", "合成の別包", "合成の夕包"]]) {
      doseDate(panel, "2027-01-" + date);
      assert.ok(content(cell(1, "夕")).includes(show));
      assert.ok(!content(cell(1, "夕")).includes(hide));
      assert.match(content(cell(1, "朝")), /合成の朝包/);
      assert.doesNotMatch(content(cell(1, "朝")), /合成の別包/);
      assert.equal(cell(2, "朝").querySelector("strong").textContent, "1.00錠");
    }
    assert.match(content(openDoseSource(cell(1, "夕"))), /追加指示2.*適用開始 2027-01-10.*別包の理由 医師の指示/s);
    button(table, "起床時").click();
    assert.deepEqual(visible(), [rows[3]]);
    reset.click();
    assert.equal(visible().length, 5);
    h.model.patient++;
    morning.click();
    assert.equal(visible().length, 5);
    assert.deepEqual(rx, original);
    assert.equal(h.posts.length + h.reads.length, 0);
  } finally {h.restore();}
}

function checkDoseSources() {
  const h = rxWorkspaceHarness();
  try {
    const rx = timedPrescription(), jumps = [];
    const root = document.createElement("div");
    const draw = () => h.run("rxDrawDoseView")(root, rx, "dose", ref => jumps.push(ref));
    const first = when => root.querySelector('[data-label="' + when + '"]');
    const groups = rx.prep_groups;
    // A change covering all later times is distinct from an evening-only change.
    groups[0].positions = [2];
    rx.lines[0].one_pack = null;
    rx.instructions[0].timings = ["morning", "evening"];
    rx.instructions[1].timings = ["morning", "evening"];
    draw();
    doseDate(root, "2027-01-11");
    for (const time of ["朝", "夕"]) assert.match(content(first(time)), /別包 合成の別包/);
    assert.doesNotMatch(content(root.querySelector("tbody").children[1]), /合成の別包/);
    openDoseSource(first("夕")).querySelector("button").click();
    const [ref] = jumps;
    assert.deepEqual([ref.number, ref.timing, ref.starts_on, ref.ends_on], [2, "evening", "2027-01-10", "2027-01-14"]);
    assert.equal(ref.key, h.run("rxDoseProjection")(rx).rows[0].key);
    doseDate(root, "2027-01-15");
    assert.match(content(root.querySelector(".rx-dose-status")), /該当する薬はありません/);
    button(root, "全件に戻す").click();
    assert.equal(root.querySelector("tbody").children.filter(tr => !tr.hidden).length, 2);
    rx.instructions = [{...rx.instructions[1], _needsReconfirm: true}];
    draw();
    assert.match(content(first("夕")), /前回Do再確認要/);
    assert.doesNotMatch(content(first("夕")), /合成の別包/);
    assert.match(content(openDoseSource(first("夕"))), /前回の指示.*合成の別包/s);
    delete rx.instructions;
    draw();
    assert.match(content(root), /追加指示の有無を確認できません/);
    assert.doesNotMatch(content(first("朝")), /記録なし/);
    rx.instruction_state = "empty";
    draw();
    assert.match(content(first("朝")), /包装・加工の記録なし/);
    assert.equal(h.reads.length + h.posts.length, 0);
  } finally {h.restore();}
}

// The saved revision has the same canonical timing order as the preview.
function saveDoseUpdate(request) {
  const {header, lines, prep_groups, mixes, instructions, rp_numbers} = rxChecked(request).data;
  return {ok: true, data: {record: {...header, lines, prep_groups, mixes, instructions, rp_numbers,
    prescription_id: request.id, version: request.expected_version + 1, entry_method: "manual"}}};
}

async function checkDoseFilterEditor() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const rx = timedPrescription();
  rx.instructions[1].value = {method: "one_pack", group_label: "合成の夕包"};
  const old = structuredClone(rx);
  h.writes["pharmacy/prescription.update"] = saveDoseUpdate;
  let saved;
  const form = h.run("rxForm")(1, rx, value => {saved = value;});
  document.body.append(form);
  try {
    await settle();
    button(form, "処方内容").click();
    const grid = form.grid, selected = grid.rows()[1];
    selected.op.click();
    form.querySelector(".rx-menu-item").click();
    selected.inputs.drug_name.dispatchEvent(new StubEvent("focusin", {bubbles: true}));
    const table = form.querySelector(".rx-view-body");
    const choose = () => form.querySelector('[data-rx-view="dose"]').click();
    choose();
    const snapshot = () => JSON.stringify([grid.collect(), grid.collectInstructions(), form.dataset.unsaved,
      form.querySelector('[name="rx_rows"]')?.value, h.reads.length, h.posts.length]);
    const before = snapshot();
    const back = table.querySelectorAll(".rx-view-drug")[1];
    assert.equal(back.getAttribute("aria-current"), "true");
    button(table, "朝").click();
    doseDate(table, "2027-01-07");
    assert.equal(back.closest("tr").hidden, true);
    button(table, "全件に戻す").click();
    assert.equal(back.closest("tr").hidden, false);
    assert.equal(back.getAttribute("aria-current"), "true");
    assert.equal(selected.dataset.selected, "1");
    assert.equal(snapshot(), before);
    const shared = openDoseSource(table.querySelector('[data-label="朝"]'));
    assert.match(content(shared), /元の指示は2薬（朝）が対象.*絞り込みは引き継ぎません/s);
    back.click();
    assert.equal(document.activeElement, selected.inputs.drug_name);
    choose();
    const evening = panel => panel.querySelector('[data-label="夕"]');
    doseDate(table, "2027-01-10");
    const source = openDoseSource(evening(table));
    source.querySelector("button").click();
    assert.equal(table.hidden, true);
    const editor = form.querySelector(".rx-instruction-editor"), field = key => editor.querySelector('[name="ix_' + key + '"]');
    assert.equal(field("starts_on").value, "2027-01-10");
    assert.equal(field("ends_on").value, "2027-01-14");
    assert.equal(field("timing_evening").checked, true);
    assert.equal(field("timing_morning").checked, false);
    assert.deepEqual(Array.from(grid.instructionInput.rxTargets(), row => grid.rows().indexOf(row)), [0]);
    assert.equal(field("pack_method").value, "one_pack");
    field("pack_method").value = "separate";
    field("pack_method").onchange();
    field("pack_reason").value = "physician";
    field("pack_group_label").value = "合成訂正包";
    choose();
    assert.match(content(table), /編集中の指示はまだ表示に反映されていません/);
    assert.doesNotMatch(content(evening(table)), /合成訂正包/);
    button(editor, "指示を反映").click();
    await settle();
    assert.equal(table.hidden, false);
    const edited = content(evening(table));
    assert.match(edited, /一包化 合成の夕包.*別包 合成訂正包/s);
    assert.doesNotMatch(content(table.querySelector('[data-label="朝"]')), /合成訂正包/);
    assert.equal(h.created().length + h.updated().length, 0);
    h.review(options => {
      const check = options.controls.find(node => node.className === "rx-dose-table");
      check.open = true;
      check.ontoggle();
      assert.equal(content(evening(check)), edited);
      return options.collect ? options.collect() : true;
    });
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.reviews.length, 1);
    assert.equal(h.updated().length, 1);
    assert.equal(saved.version, old.version + 1);
    assert.deepEqual(saved.instructions[1].targets, [{scope: "line", number: 1}]);
    assert.deepEqual(saved.instructions[1].timings, ["evening"]);
    assert.equal(saved.lines[1].dosage.single, old.lines[1].dosage.single);
    for (const record of [saved, old]) {
      const panel = h.run("rxReadView")(record).querySelector(".rx-dose-table");
      panel.open = true;
      panel.ontoggle();
      if (record === saved) assert.equal(content(evening(panel)), edited);
      else assert.doesNotMatch(content(evening(panel)), /合成訂正包/);
    }
    assert.deepEqual(rx, old);
  } finally {form.remove(); h.restore();}
}

function sharedPack(timings = ["evening", "morning"]) {
  const rx = timedPrescription();
  Object.assign(rx.lines[1].dosage, {amount: "4", single: "2"});
  Object.assign(rx.prep_groups[0], {timings, label: "合成共通包", note: "元の指示"});
  rx.instructions = [];
  return rx;
}

function dosePackSource(panel, drug) {
  const rows = panel.querySelector(".rx-dose-grid").querySelector("tbody").children;
  const row = drug ? rows.find(r => r.querySelector(".rx-view-drug").rxSource === drug) : rows[1];
  return openDoseSource(row.querySelector('[data-label="夕"]'));
}

function changeEveningPack(grid) {
  const panel = grid.prepPanel, field = name => panel.querySelector('[name="prep_' + name + '"]');
  assert.equal(panel.hidden, false);
  assert.match(content(panel), /この薬の夕だけを編集（全期間）.*合成同名錠 5mg.*690000002/s);
  assert.doesNotMatch(content(panel), /まとめを外す|false|690000001/);
  assert.equal(field("member"), null);
  assert.equal(field("timing"), null);
  assert.equal(grid.prepInput.rxTargets().length, 1);
  assert.equal(grid.prepInput.rxTargets()[0], grid.rows()[1]);
  assert.equal(document.activeElement, field("kind"));
  field("kind").value = "separate";
  field("kind").onchange();
  assert.deepEqual([field("label").value, field("note").value], ["", ""]);
  field("label").value = "合成の夕包";
  field("note").value = "夕だけの指示";
  return button(panel, "入力に反映");
}

function doseEditAlert(grid) {
  return content(grid.prepPanel.querySelectorAll(".hc-caution").find(node => node.getAttribute("role") === "alert"));
}

async function checkSavedDoseViews(rx, inspect) {
  const h = rxWorkspaceHarness({pharmacist: true}), original = structuredClone(rx);
  let saved;
  h.writes["pharmacy/prescription.update"] = saveDoseUpdate;
  const form = h.run("rxForm")(1, rx, value => {saved = value;});
  document.body.append(form);
  try {
    await settle();
    const check = panel => {
      if (panel.className === "rx-dose-table") {panel.open = true; panel.ontoggle();}
      const rows = panel.querySelector(".rx-dose-grid").querySelector("tbody").children;
      inspect(panel, (row, time) => rows[row].querySelector('[data-label="' + time + '"]'));
    };
    form.querySelector('[data-rx-view="dose"]').click();
    check(form.querySelector(".rx-view-body"));
    h.review(options => {
      check(options.controls.find(node => node.className === "rx-dose-table"));
      return options.collect ? options.collect() : true;
    });
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.updated().length, 1);
    assert.deepEqual(saved.instructions, original.instructions);
    check(h.run("rxReadView")(saved).querySelector(".rx-dose-table"));
    assert.deepEqual(rx, original);
  } finally {form.remove(); h.restore();}
}

function checkDoseCountScope() {
  const rx = sharedPack();
  rx.instructions = [{kind: "schedule", status: "confirmed", origin: {kind: "manual"}, targets: [{scope: "line", number: 1}],
    value: {pattern: "daily", per_day: 1, quantity: {meaning: "single", basis: "product", amount: "1", unit: "錠"}}}];
  return checkSavedDoseViews(rx, (panel, cell) => {
    for (const date of ["", "2027-01-10"]) {
      doseDate(panel, date);
      for (const time of ["朝", "夕"]) {
        assert.match(content(cell(0, time)), /期間要確認.*回数.*時点.*追加指示1/s);
        assert.doesNotMatch(content(cell(0, time)), /錠|一包化|○/);
        assert.match(content(cell(1, time)), /2錠.*一包化/s);
        assert.match(content(openDoseSource(cell(1, time))), /1行目.*回数.*時点.*追加指示1/s);
      }
    }
    assert.match(content(panel.querySelector(".rx-schedule-view")), /追加指示1.*回数.*時点/s);
    assert.match(content(panel.querySelector(".rx-view-rule")), /1回 製剤量 1錠.*1日1回/s);
  });
}

async function checkDoseInferredBounds() {
  const first = "2028-03-01", day = "2028-03-05", last = "2028-03-07";
  const quantity = {meaning: "total", basis: "product", amount: "6", unit: "錠"};
  for (const [from, to, bound, adjacent] of [
    [day, last, {starts_on: day}, "2028-03-04"],
    [first, day, {ends_on: day}, "2028-03-06"],
  ]) {
    const rx = doseScheduleRecord(), [line] = rx.lines;
    if (bound.starts_on) Object.assign(line, {ended_on: adjacent, days: 4});
    else Object.assign(line, {started_on: adjacent, days: 2});
    // The same pending instruction has a valid one-day span for the third drug.
    Object.assign(rx.lines[2], bound.starts_on ? {ended_on: day, days: 5} : {started_on: day, days: 3});
    const base = {kind: "schedule", origin: {kind: "manual"}};
    rx.instructions = [
      {...base, status: "confirmed", targets: [{scope: "line", number: 1}], starts_on: from, ends_on: to,
        value: {pattern: "daily", per_day: 2, quantity}},
      {...base, status: "conflict", targets: [{scope: "prescription"}], timings: ["morning"], ...bound},
    ];
    await checkSavedDoseViews(rx, (panel, cell) => {
      const check = () => {
        assert.match(content(cell(0, "朝")), /期間要確認.*矛盾あり.*追加指示2/s);
        assert.doesNotMatch(content(cell(0, "朝")), /錠|一包化|○/);
        assert.match(content(cell(0, "夕")), /用量・回数は原本で確認/);
        assert.doesNotMatch(content(cell(0, "夕")), /6錠/);
      };
      doseDate(panel, day);
      check();
      assert.match(content(cell(2, "朝")), /期間要確認.*追加指示2/s);
      const detail = panel.querySelector(".rx-schedule-days");
      detail.open = true;
      detail.ontoggle();
      detail.querySelector('[data-date="' + day + '"]').click();
      const selected = content(detail.querySelector(".rx-schedule-selection"));
      assert.match(selected, /朝.*期間要確認.*夕.*用量・回数は原本で確認/s);
      assert.doesNotMatch(selected, /6錠|1日2回/);
      doseDate(panel, bound.starts_on ? last : first);
      check();
      assert.match(content(cell(2, "朝")), /期間外/);
      doseDate(panel, adjacent);
      assert.match(content(cell(0, "朝")), /期間外/);
      assert.match(content(cell(2, "朝")), /1錠.*一包化/s);
      assert.match(content(openDoseSource(cell(2, "朝"))), /合成錠甲.*期間外/s);
      button(panel, "全件に戻す").click();
      check();
      assert.match(content(panel.querySelector(".rx-view-rule")), /6錠.*1日2回/);
    });
  }
}

function checkDosePackingBoundary(cell) {
  const [pack, process] = cell.querySelectorAll("summary");
  assert.match(content(pack), /別包.*追加指示3.*服用期間を確認/s);
  assert.equal(pack.className, "hc-caution");
  assert.match(content(process), /粉砕.*追加指示4/s);
  assert.doesNotMatch(content(process), /服用期間を確認/);
}

function checkDosePendingPacking() {
  const rx = doseScheduleRecord(), start = "2028-03-01", last = "2028-03-04", next = "2028-03-05", end = "2028-03-07";
  const base = {origin: {kind: "manual"}, targets: [{scope: "line", number: 2}], timings: ["morning"]};
  rx.instructions = [
    {...base, kind: "schedule", status: "confirmed", starts_on: start, ends_on: last, value: {pattern: "daily"}},
    {...base, kind: "schedule", status: "conflict", starts_on: next, ends_on: end},
    {...base, kind: "packing", status: "confirmed", starts_on: next, ends_on: end, value: {method: "separate", reason: "physician"}},
    {...base, kind: "processing", status: "confirmed", starts_on: last, ends_on: next, value: {method: "crush"}},
  ];
  return checkSavedDoseViews(rx, (panel, cell) => {
    const morning = () => content(cell(1, "朝"));
    doseDate(panel, last);
    assert.match(morning(), /1錠.*粉砕/s);
    assert.doesNotMatch(morning(), /別包|服用期間を確認/);
    for (const date of [next, end]) {
      doseDate(panel, date);
      assert.match(morning(), /期間要確認.*矛盾あり.*追加指示2/s);
      assert.doesNotMatch(morning(), /別包|粉砕|1錠/);
    }
    button(panel, "全件に戻す").click();
    checkDosePackingBoundary(cell(1, "朝"));
    assert.doesNotMatch(content(cell(1, "夕")), /別包|粉砕|期間要確認/);
  });
}

function checkDoseMissingStartPacking() {
  const rx = doseScheduleRecord(), start = "2028-03-01", last = "2028-03-04", next = "2028-03-05", end = "2028-03-07";
  rx.lines[1].started_on = null;
  const base = {status: "confirmed", origin: {kind: "manual"}, targets: [{scope: "line", number: 2}], timings: ["morning"]};
  rx.instructions = [
    {...base, kind: "schedule", ends_on: last, value: {pattern: "daily"}},
    {...base, kind: "schedule", starts_on: next, ends_on: end, value: {pattern: "daily"}},
    {...base, kind: "packing", starts_on: start, ends_on: "2028-03-03", value: {method: "separate", reason: "physician"}},
    {...base, kind: "processing", starts_on: last, ends_on: next, value: {method: "crush"}},
  ];
  return checkSavedDoseViews(rx, (panel, cell) => {
    const morning = () => content(cell(1, "朝"));
    checkDosePackingBoundary(cell(1, "朝"));
    for (const day of [start, "2028-03-02", "2028-03-03", last]) {
      doseDate(panel, day);
      assert.match(morning(), /期間要確認.*開始日を確認.*追加指示1/s);
      assert.doesNotMatch(morning(), /別包|粉砕|1錠/);
    }
    doseDate(panel, next);
    assert.match(morning(), /1錠.*粉砕/s);
    button(panel, "全件に戻す").click();
    checkDosePackingBoundary(cell(1, "朝"));
  });
}

function checkDoseExcludedSource() {
  const notes = ["合成の行補足", "合成の共通補足", "合成の期間あり"];
  const lines = notes.map((pack_exclusion_note, i) => rxElectronicLine("合成包外錠", {
    rp_no: i + 1, drug_code: "69000000" + (i + 1), timings: ["morning"], pack_exclusion: "other", pack_exclusion_note,
    ...(i === 2 ? {started_on: "2028-03-01", ended_on: "2028-03-07"} : {}),
  }));
  const instructions = notes.map((note, i) => ({
    kind: "packing", status: "confirmed", targets: [{scope: "line", number: i + 1}], origin: {kind: "manual"},
    value: {method: "excluded", exclusion_reason: "other", exclusion_note: i ? note : "合成の指示補足"},
  }));
  const rx = rxPreviousRecord({lines, instructions, rp_numbers: [1, 2, 3], prep_groups: [], mixes: []});
  return checkSavedDoseViews(rx, (panel, cell) => {
    for (const [i, item] of instructions.entries()) {
      const morning = cell(i, "朝"), label = content(morning);
      assert.equal(label.match(/包外（その他）・全時点/g)?.length, 1);
      assert.ok(label.includes(notes[i]));
      const sources = morning.querySelectorAll(".rx-dose-source");
      assert.equal(sources.length, 1, "the combined label still opens the original instruction");
      const summary = sources[0].querySelector("summary");
      assert.ok(content(summary).includes("追加指示" + (i + 1)));
      assert.equal(content(summary).includes("服用期間を確認"), i !== 2);
      assert.equal(summary.className.includes("hc-caution"), i !== 2);
      const source = openDoseSource(morning);
      assert.ok(content(source).includes("包外の補足 " + item.value.exclusion_note));
      if (panel.querySelector(".rx-view-drug")) {
        assert.ok(content(source.querySelector("button")).includes("追加指示" + (i + 1) + "全体を開く"));
      } else assert.equal(source.querySelector("button"), null);
    }
  });
}

function checkDoseOpenBounds() {
  const h = rxWorkspaceHarness();
  try {
    const rx = doseScheduleRecord(), line = rx.lines[1], day = "2028-03-03";
    const targets = [{scope: "line", number: 2}];
    const pack = {...packingRule(targets), starts_on: day, ends_on: day};
    const panel = h.run("rxDoseTable")(() => rx);
    panel.open = true;
    const at = time => content(panel.querySelector("tbody").children[1].querySelector('[data-label="' + time + '"]'));
    for (const started_on of ["2028-03-01", null]) {
      Object.assign(line, {started_on, ended_on: null, days: null});
      rx.instructions = [pack];
      panel.ontoggle();
      assert.match(at("朝"), /別包.*服用期間を確認/s);
      doseDate(panel, day);
      assert.match(at("朝"), /期間要確認/);
      // A possible overlap must still withhold the dose even without a complete course.
      rx.instructions.push({...pack, kind: "schedule", status: "conflict", value: undefined});
      panel.ontoggle();
      assert.match(at("朝"), /期間要確認.*矛盾あり/s);
      assert.doesNotMatch(at("朝"), /1錠|別包/);
      assert.match(at("夕"), /1錠/);
    }
    rx.instructions = [pack];
    Object.assign(line, {started_on: "2028-03-01", days: 3});
    panel.ontoggle();
    assert.match(at("朝"), /別包/);
    assert.doesNotMatch(at("朝"), /服用期間を確認/);
    line.days = 2;
    panel.ontoggle();
    assert.match(at("朝"), /別包.*服用期間を確認/s);
    assert.equal(h.reads.length + h.posts.length, 0);
  } finally {h.restore();}
}

async function checkDoseCellSchedule() {
  const h = rxWorkspaceHarness({pharmacist: true}), rx = sharedPack(["evening"]);
  rx.lines[1] = rxElectronicLine("合成同名錠 5mg", {rp_no: 2, drug_code: "690000002", timings: ["evening"],
    entry: {name: "１日１回夕食後　服用", code: "1011000004000000", per_day: 1}, single: "1",
    one_pack: true, started_on: "2027-01-08", ended_on: "2027-01-14"});
  rx.instructions = [{kind: "schedule", status: "confirmed", origin: {kind: "manual"}, targets: [{scope: "prescription"}],
    timings: ["morning"], value: {pattern: "specific_dates", dates: ["2027-01-10"]}}];
  const original = structuredClone(rx);
  let saved;
  h.writes["pharmacy/prescription.update"] = saveDoseUpdate;
  const form = h.run("rxForm")(1, rx, value => {saved = value;});
  document.body.append(form);
  try {
    await settle();
    const {grid} = form, model = h.run("rxDoseProjection")(grid.displayRx()), {key} = model.rows[1];
    const bulk = h.run("rxPrepPlan")(model, {keys: [key], visibleKeys: [key], generation: 1, timings: ["evening"],
      type: "group", method: "crush"});
    assert.equal(bulk.excluded[0].code, "timing");
    assert.equal(bulk.ready, false);
    // A special or unresolved evening still blocks a change for all evenings.
    for (const rule of [rx.instructions[0], {status: "conflict", starts_on: "2027-01-12"}]) {
      const scoped = h.run("rxDoseProjection")({...grid.displayRx(), instructions: [
        {...rx.instructions[0], ...rule, timings: ["evening"], value: rule.value},
      ]});
      const outcome = h.run("rxPrepCellPlan")(scoped, scoped.groups[0].source, {key, timing: "evening"},
        {kind: "separate", label: "", note: ""});
      assert.match(outcome.error, /服用時点や日程/);
      assert.equal(outcome.plan, undefined);
    }
    form.querySelector('[data-rx-view="dose"]').click();
    const body = form.querySelector(".rx-view-body");
    doseDate(body, "2027-01-10");
    dosePackSource(body, grid.rows()[1]).querySelector("button").click();
    changeEveningPack(grid).click();
    assert.equal(grid.prepPanel.hidden, true);
    const expected = [{...original.prep_groups[0], positions: [1]},
      {group_no: 2, kind: "separate", positions: [2], timings: ["evening"], label: "合成の夕包", note: "夕だけの指示"}];
    assert.deepEqual(JSON.parse(JSON.stringify(grid.collect().prep_groups)), expected);
    h.review(options => options.collect ? options.collect() : true);
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.deepEqual(saved.instructions, original.instructions);
    assert.deepEqual(saved.prep_groups, expected);
    const history = h.run("rxReadView")(saved).querySelector(".rx-dose-table");
    history.open = true;
    history.ontoggle();
    assert.match(content(history.querySelector('[data-label="夕"]')), /1錠.*別包2.*合成の夕包/s);
    assert.match(content(history.querySelector(".rx-dose-outside")), /1行目.*一包化1.*合成共通包/s);
    assert.deepEqual(rx, original);
  } finally {form.remove(); h.restore();}
}

async function checkDoseCellUnresolvedMember(countMismatch = false) {
  const h = rxWorkspaceHarness({pharmacist: true}), rx = sharedPack([]);
  const am = {...RX_TEST_AM, timings: ["morning"]};
  rx.direction_masters = {[am.code]: am};
  rx.lines = [1, 2].map(rp_no => rxElectronicLine("合成錠" + rp_no, {rp_no, drug_code: "69000000" + rp_no,
    timings: ["morning"], single: "1", one_pack: true, started_on: "2027-01-08", ended_on: "2027-01-14"}));
  const form = h.run("rxForm")(1, rx, () => {});
  document.body.append(form);
  try {
    await settle();
    const {grid} = form, [rp] = grid.rps(), {usage} = rp.inputs;
    const morning = rp.querySelector('[name="timing-morning"]'), evening = rp.querySelector('[name="timing-evening"]');
    const body = form.querySelector(".rx-view-body");
    const view = () => {
      // A browser blurs the usage field before the view button acts, which closes its picker.
      usage.dispatchEvent({type: "blur"});
      form.querySelector('[data-rx-view="dose"]').click();
    };
    const groups = JSON.stringify(grid.collect().prep_groups);
    h.type(form, "選択途中", usage);
    morning.checked = false;
    evening.checked = true;
    if (countMismatch) {
      h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([am, RX_TEST_12H]);
      h.type(form, "1", rp.inputs.per_day);
      usage.focus();
      h.type(form, RX_TEST_12H.code);
      h.press(form, "Enter");
      await settle();
      assert.equal(rp.values().direction.code, RX_TEST_12H.code);
      assert.match(content(rp.querySelector(".rx-direction-warning")), /1日の回数を確認/);
    }
    view();
    const second = body.querySelector("tbody").children.find(tr => tr.querySelector(".rx-view-drug").rxSource === grid.rows()[1]);
    openDoseSource(second.querySelector('[data-label="朝"]')).querySelector("button").click();
    const kind = grid.prepPanel.querySelector('[name="prep_kind"]');
    kind.value = "separate"; kind.onchange();
    button(grid.prepPanel, "入力に反映").click();
    assert.equal(JSON.stringify(grid.collect().prep_groups), groups);
    assert.match(doseEditAlert(grid), /1行目.*服用時点や日程/);
    button(grid.prepPanel, "やめる").click();
    assert.equal(h.posts.length, 0);
    // 直した後は、開き直したセルの同じボタンへ戻る。
    button(form, "服用・投与に戻る").click();
    assert.match(content(document.activeElement), /^この薬の朝だけを編集/);
    assert.ok(body.contains(document.activeElement));
    morning.checked = true;
    evening.checked = false;
    usage.focus();
    h.type(form, am.code);
    h.press(form, "Enter");
    await settle();
    const check = panel => {
      const cells = panel.querySelectorAll('[data-label="朝"]');
      assert.equal(cells.length, 2);
      for (const cell of cells) assert.match(content(cell), /1錠.*一包化1.*合成共通包/s);
    };
    view();
    check(body);
    h.review(options => {
      const panel = options.controls.find(node => node.className === "rx-dose-table");
      panel.open = true; panel.ontoggle();
      check(panel);
      return options.collect ? options.collect() : true;
    });
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.updated().length, 1);
    assert.equal(JSON.stringify(h.updated()[0][1].values.prep_groups), groups);
  } finally {form.remove(); h.restore();}
}

async function checkDoseCellEdit() {
  for (const fromReview of [false, true]) {
    const h = rxWorkspaceHarness({pharmacist: true});
    h.writes["pharmacy/prescription.update"] = saveDoseUpdate;
    const rx = sharedPack(fromReview ? [] : undefined);
    if (fromReview) Object.assign(rx, {period_confirmed_at: null, period_confirmed_by: null});
    rx.prep_groups.push({group_no: 2, kind: "crush", positions: [2], timings: ["evening"], label: "合成粉砕", note: "加工を維持"});
    rx.instructions.push({kind: "processing", status: "confirmed", origin: {kind: "manual"}, targets: [{scope: "group", number: 2}],
      value: {method: "crush", confirmation: {status: "confirmed", evidence_version: "合成版", evidence_date: "2027-01-08", confirmed_by: 1}}});
    const original = structuredClone(rx);
    let saved;
    const form = h.run("rxForm")(1, rx, value => {saved = value;});
    document.body.append(form);
    try {
      await settle();
      const {grid} = form, [a, b] = grid.rows(), crush = grid.prep.groups[1];
      const rail = form.querySelector(".rx-rail"), after = form.querySelector(".rx-after");
      assert.equal(after.parentNode, fromReview ? form.querySelector(".rx-context") : rail);
      // The stub appends on a missing reference. Real browsers reject it.
      const insert = rail.insertBefore.bind(rail);
      rail.insertBefore = (node, ref) => {
        assert.ok(!ref || ref.parentNode === rail);
        return insert(node, ref);
      };
      a.dataset.selected = "1";
      const state = () => JSON.stringify([grid.collect(), grid.collectInstructions(), a.dataset.selected, b.dataset.selected]);
      const before = state(), body = form.querySelector(".rx-view-body");
      const view = () => form.querySelector('[data-rx-view="dose"]').click();
      const reviewTable = options => {
        const panel = options.controls.find(node => node.className === "rx-dose-table");
        panel.open = true;
        panel.ontoggle();
        return panel;
      };
      const submit = async () => {await form.onsubmit({preventDefault() {}}); await settle();};
      view();
      const cell = dosePackSource(body);
      assert.match(content(cell), /この薬の夕　2行目　合成同名錠 5mg/);
      const version = h.model.patientIdentity.version;
      h.model.patientIdentity.version = (version || 0) + 1;
      cell.querySelector("button").click();
      assert.ok(!grid.prepInput && !grid.instructionInput);
      assert.equal(state(), before);
      assert.match(content(cell), /処方順に戻り/);
      h.model.patientIdentity.version = version;
      form.querySelector('[data-rx-view="order"]').click();
      view();
      doseDate(body, "2027-01-10");
      button(body, "夕").click();
      const source = dosePackSource(body);
      assert.match(content(source), /この薬の夕だけを編集（全期間）.*組全体を編集（対象2薬・全期間）/s);
      source.querySelectorAll("button")[1].click();
      assert.match(content(grid.prepPanel), /組全体を編集します。対象は2薬/);
      assert.equal(grid.prepInput.rxTargets().length, 2);
      button(grid.prepPanel, "やめる").click();
      view();
      dosePackSource(body).querySelector("button").click();
      const discarded = changeEveningPack(grid);
      button(grid.prepPanel, "やめる").click();
      assert.equal(document.activeElement, b.inputs.drug_name);
      assert.equal(state(), before);
      if (fromReview) {
        h.review(options => {
          const panel = reviewTable(options);
          doseDate(panel, "2027-01-10");
          dosePackSource(panel).querySelector("button").click();
          return false;
        });
        await submit();
      } else {
        view();
        doseDate(body, "2027-01-10");
        dosePackSource(body).querySelector("button").click();
      }
      const apply = changeEveningPack(grid);
      discarded.click();
      assert.equal(state(), before);
      assert.equal(grid.prepPanel.hidden, false);
      apply.click();
      assert.equal(grid.prepPanel.hidden, true);
      assert.equal(grid.prep.groups[1], crush);
      assert.equal(grid.instructions[0]._preps[0], crush);
      assert.equal(h.updated().length, 0);
      assert.equal(a.dataset.selected, "1");
      assert.deepEqual([a.loadedPosition, b.loadedPosition], [1, 2]);
      const expected = [
        {...original.prep_groups[0], timings: ["morning"]}, original.prep_groups[1],
        {...original.prep_groups[0], group_no: 3, positions: [1], timings: ["evening"]},
        {group_no: 4, kind: "separate", positions: [2], timings: ["evening"], label: "合成の夕包", note: "夕だけの指示"},
      ];
      assert.deepEqual(JSON.parse(JSON.stringify(grid.collect().prep_groups)), expected);
      const check = panel => {
        const rows = panel.querySelector(".rx-dose-grid").querySelector("tbody").children;
        const mark = (n, slot) => content(rows[n].querySelector('[data-label="' + slot + '"]'));
        assert.match(mark(0, "朝"), /1錠.*一包化1.*合成共通包/s);
        assert.match(mark(1, "朝"), /2錠.*一包化1.*合成共通包/s);
        assert.match(mark(0, "夕"), /1錠.*一包化3.*合成共通包/s);
        assert.match(mark(1, "夕"), /2錠.*別包4.*合成の夕包.*粉砕2.*薬剤師確認済み/s);
        assert.doesNotMatch(mark(1, "夕"), /一包化|包装の範囲を確認/);
        assert.doesNotMatch(mark(0, "朝") + mark(1, "朝") + mark(0, "夕"), /別包|粉砕/);
      };
      view();
      check(body);
      h.review(options => {
        check(reviewTable(options));
        return options.collect ? options.collect() : true;
      });
      await submit();
      assert.equal(h.updated().length, 1);
      assert.equal(form.dataset.stage, "review");
      assert.equal(rail.querySelector(".rx-options").nextElementSibling, form.querySelector(".rx-comparison"));
      assert.deepEqual(saved.prep_groups, expected);
      assert.deepEqual(saved.instructions, original.instructions);
      assert.deepEqual(saved.lines.map(l => [l.drug_code, l.dosage, l.one_pack]), original.lines.map(l => [l.drug_code, l.dosage, true]));
      const history = h.run("rxReadView")(saved).querySelector(".rx-dose-table");
      history.open = true;
      history.ontoggle();
      check(history);
      assert.equal(dosePackSource(history).querySelector("button"), null);
      assert.deepEqual(rx, original);
    } finally {form.remove(); h.restore();}
  }
}

async function checkDoseCellGuards() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const cases = [
      [rx => {rx.instructions.push({kind: "packing", status: "confirmed", timings: ["morning"],
        targets: [{scope: "group", number: 1}], value: {method: "one_pack"}});}, /追加指示1/],
      [rx => {rx.instructions.push({kind: "packing", status: "confirmed", timings: ["evening"],
        targets: [{scope: "line", number: 2}], starts_on: "2027-01-12", value: {method: "one_pack"}});}, /元の追加指示/],
      [rx => {rx.lines[0].timings = [];}, /服用時点や日程/],
      [rx => {
        rx.lines[0] = rxElectronicLine("合成朝錠", {timings: ["evening"], one_pack: true});
        rx.direction_masters = {[RX_TEST_AM.code]: {...RX_TEST_AM, timings: ["morning"]}};
      }, /1行目.*服用時点や日程/],
      [rx => {rx.instructions.push({kind: "schedule", status: "unknown", timings: ["morning"],
        targets: [{scope: "line", number: 1}]});}, /1行目.*服用時点や日程/],
      [rx => {rx.instructions.push({kind: "schedule", status: "confirmed", timings: ["morning"],
        targets: [{scope: "line", number: 2}], value: {pattern: "daily", calendar_days: 3}});}, /2行目.*服用時点や日程/],
      [rx => {
        delete rx.prescription_id;
        return {read: {record: rx, read_id: "synthetic", source_kind: "rx", source_version: "11", date_basis: "issued",
          checks: [{kind: "prep", prep_kind: "one_pack", scope: "rx", reason: "ambiguous_scope"}]}};
      }, /原本の未確認の調剤指示/],
      [rx => {
        rx.lines[1] = {...rx.lines[0], drug_code: "690000002"};
        rx.rp_numbers = [1, 1];
        for (const line of rx.lines) Object.assign(line, {mix_no: 1, mixing: true});
        rx.mixes = [{mix_no: 1, rp_no: 1, ratio_text: "1:2", note: "合成混合"}];
      }, /混合の一部/],
      [rx => {
        for (let n = 2; n <= 19; n++) {
          rx.lines.push(rxElectronicLine("合成" + n, {rp_no: n + 1, timings: ["morning"]}));
          rx.rp_numbers.push(n + 1);
          rx.prep_groups.push({group_no: n, kind: "separate", timings: ["morning"], positions: [n + 1]});
        }
      }, /20組/],
    ];
    for (const [prepare, problem] of cases) {
      const rx = sharedPack([]);
      const options = prepare(rx);
      const form = h.run("rxForm")(1, rx, () => {}, options);
      document.body.append(form);
      await settle();
      const {grid} = form, before = () => JSON.stringify([grid.collect(), grid.collectInstructions()]);
      const initial = before();
      form.querySelector('[data-rx-view="dose"]').click();
      const body = form.querySelector(".rx-view-body");
      doseDate(body, "2027-01-10");
      dosePackSource(body, grid.rows()[1]).querySelector("button").click();
      changeEveningPack(grid).click();
      assert.match(doseEditAlert(grid), problem);
      assert.equal(before(), initial);
      button(grid.prepPanel, "やめる").click();
      form.remove();
    }
    assert.equal(h.updated().length, 0);
  } finally {h.restore();}
}

async function checkDoseCellStale() {
  const h = rxWorkspaceHarness(), rx = sharedPack();
  const form = h.run("rxForm")(1, rx, () => {});
  document.body.append(form);
  try {
    await settle();
    const {grid} = form, [a, b] = grid.rows(), rp = grid.rpOf(b);
    const edit = () => {
      form.querySelector('[data-rx-view="dose"]').click();
      dosePackSource(form.querySelector(".rx-view-body")).querySelector("button").click();
      return changeEveningPack(grid);
    };
    const rejected = apply => {
      const before = JSON.stringify(grid.collect());
      apply.click();
      assert.match(doseEditAlert(grid), /変わりました/);
      assert.equal(JSON.stringify(grid.collect()), before);
      button(grid.prepPanel, "やめる").click();
    };
    const replaced = edit();
    grid.prep.groups[0] = {...grid.prep.groups[0]};
    rejected(replaced);
    const moved = edit();
    grid.removeRow(a);
    grid.undo();
    rejected(moved);
    const changed = edit();
    rp.querySelector('[name="timing-evening"]').checked = false; // No input event.
    rejected(changed);
    rp.querySelector('[name="timing-evening"]').checked = true;
    const switched = edit();
    h.model.patient = 2;
    rejected(switched);
    h.model.patient = 1;
    let finish;
    h.answers["hc/pharmacy/period-end"] = () => new Promise(resolve => {finish = resolve;});
    rp.inputs.ended_on.value = "";
    rp.refreshPeriod();
    const late = edit();
    finish({ended_on: "2027-01-14"});
    await settle();
    assert.equal(rp.inputs.ended_on.value, "2027-01-14");
    rejected(late);
    assert.equal(h.updated().length, 0);
  } finally {form.remove(); h.restore();}
}

function checkUnresolvedDoseViews() {
  const h = rxWorkspaceHarness();
  try {
    const line = rxElectronicLine("合成同名錠", {timings: ["morning"], one_pack: true, mix_no: 1});
    const rx = {pending: true, lines: [line, {...line, rp_no: 2}],
      prep_groups: [{group_no: 1, kind: "one_pack", label: "合成の旧包", positions: [1, 3], timings: ["morning"]}],
      mixes: [{mix_no: 1, rp_no: 1, ratio_text: "8:3"}],
      instructions: [[{scope: "line", number: 1}, {scope: "line", number: 3}], [{scope: "group", number: 1}],
        [{scope: "mix", number: 1}], [{scope: "rp", number: 3}]].map(targets => ({
        kind: "packing", targets, status: "confirmed", value: {method: "separate", group_label: "合成の別包"},
      }))};
    const draw = h.run("rxDrawDoseView"), root = document.createElement("div");
    const before = structuredClone(rx);
    for (const kind of ["dose", "prep"]) {
      draw(root, rx, kind);
      assert.match(content(root), /対象の薬を特定できません.*編集中の指示はまだ表示に反映されていません/s);
      const rules = root.querySelectorAll(".rx-view-rule");
      assert.equal(rules.length, 4);
      for (const rule of rules) assert.match(content(rule), /対象の薬を再確認/);
      assert.doesNotMatch(content(root), /合成の別包|8:3/);
      if (kind === "dose") assert.doesNotMatch(content(root.querySelector("tbody").children[0]), /一包化|混合/);
    }
    assert.deepEqual(rx, before);
    rx.unreadable_targets = true;
    draw(root, rx, "dose");
    assert.doesNotMatch(content(root), /合成の旧包|包みの記録なし|合成の別包|混合1/);
    rx.unreadable_targets = false;
    rx.prep_groups[0].positions = [1];
    rx.mixes[0].change = "合成の混合変更";
    rx.instructions = [
      {kind: "packing", targets: [{scope: "group", number: 1}], status: "confirmed", timings: ["evening"],
        value: {method: "one_pack", group_label: "合成の夕包"}},
      {kind: "packing", targets: [{scope: "line", number: 1}], status: "confirmed",
        starts_on: "2026-12-03", ends_on: "2026-12-02", value: {method: "separate"}},
      {kind: "processing", targets: [{scope: "line", number: 1}], status: "confirmed", stale: "target",
        value: {method: "crush"}},
    ];
    for (const kind of ["dose", "prep"]) {
      draw(root, rx, kind);
      const rules = root.querySelectorAll(".rx-view-rule");
      assert.match(content(rules[0]), /用法・期間を再確認/);
      assert.match(content(rules[1]), /用法・期間を再確認/);
      assert.match(content(rules[2]), /対象の薬を再確認/);
      assert.doesNotMatch(content(root), /合成の夕包|別包|粉砕/);
      assert.match(content(root), /解除の確認.*合成の混合変更.*元の比率 8:3/);
      assert.doesNotMatch(content(root), /原本の比率/);
    }
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

function packingRule(targets, label = "合成包") {
  return {kind: "packing", status: "confirmed", targets, timings: ["morning"],
    value: {method: "separate", group_label: label}};
}

function pairedLines(length) {
  return Array.from({length}, (_, i) => rxElectronicLine(i % 2 ? "合成錠 10mg" : "合成錠 5mg",
    {rp_no: 1 + Math.floor(i / 2), drug_code: String(690000001 + i), amount: "1.00", timings: ["morning"]}));
}

function checkDoseDayRefresh() {
  const h = rxWorkspaceHarness();
  try {
    const lines = pairedLines(60);
    for (const line of lines) Object.assign(line, {started_on: "2027-01-01", ended_on: "2027-01-07"});
    const instructions = Array.from({length: 240}, (_, i) =>
      packingRule([{scope: "line", number: 1 + i % 60}], "合成包" + (i + 1)));
    instructions[0].starts_on = "2027-01-03";
    const panel = document.createElement("div"), jumps = [];
    h.run("rxDrawDoseView")(panel, {lines, instructions}, "dose", ref => jumps.push(ref));
    const rows = panel.querySelector(".rx-dose-grid").querySelector("tbody").children;
    const cells = rows.map(row => row.querySelector('[data-label="朝"]'));
    doseDate(panel, "2027-01-02");
    const last = openDoseSource(cells[59]);
    const previous = cells.map(cell => cell.firstChild);
    assert.equal(cells[0].querySelectorAll(".rx-dose-source").length, 3);
    doseDate(panel, "2027-01-03");
    assert.equal(cells[0].querySelectorAll(".rx-dose-source").length, 4);
    assert.equal(cells.filter((cell, i) => cell.firstChild !== previous[i]).length, 1);
    assert.ok(cells[59].querySelector(".rx-dose-source") === last && last.open);
    last.querySelector("button").click();
    assert.equal(jumps[0].number, 60);
    doseDate(panel, "2027-01-08");
    assert.ok(rows.every(row => row.hidden));
    assert.equal(cells[59].querySelector(".rx-dose-source"), null);
    assert.match(content(cells[59]), /表示日は期間外/);
    doseDate(panel, "2027-01-02");
    assert.equal(cells[0].querySelectorAll(".rx-dose-source").length, 3);
    assert.ok(rows.every(row => !row.hidden));
    assert.equal(h.reads.length + h.posts.length, 0);
  } finally {h.restore();}
}

async function checkSummaryEdition() {
  const h = rxWorkspaceHarness();
  try {
    const lines = pairedLines(4);
    for (const line of lines) line.dosage.amount = "10";
    const record = rxPreviousRecord({lines, rp_numbers: lines.map(line => line.rp_no), prep_groups: [], mixes: []});
    const form = h.run("rxForm")(1, record, () => {});
    document.body.append(form);
    await settle();
    let version = 4;
    h.writes["pharmacy/prescription.preview"] = sent => {
      const positions = version === 4 ? [1, 2] : [3, 4];
      const previous = {prescription_id: 12, issued_on: "2026-10-01", version};
      return rxChecked(sent, {previous, entry_summary: {status: "ready",
        dispensing: {show_comparison: true, same_count: 2, changed_count: 2},
        references: {dispensing_changed: positions.map(position => {
          const {drug_name, rp_no} = sent.values.lines[position - 1];
          return {position, bucket: "dispensing_changed", drug_name, rp_no, source: {...previous, position}};
        })}}});
    };
    const summary = form.querySelector(".rx-entry-summary"), rows = form.grid.rows();
    button(form, "処方内容").click();
    form.grid.changed();
    h.flush(); await settle();
    button(summary, "変更 2薬").click();
    assert.ok(document.activeElement === rows[0].inputs.drug_name);
    version++;
    h.type(form, "照合後も保持", rows[0].more.comment);
    h.flush(); await settle();
    const replacement = button(summary, "変更 2薬");
    assert.ok(replacement);
    button(form, "元の位置へ").click();
    assert.equal(form.dataset.stage, "review");
    assert.ok(document.activeElement !== replacement);
    assert.equal(document.activeElement.getAttribute("role"), "status");
    assert.match(content(document.activeElement), /比較する処方か資料の版が変わりました/);
    assert.equal(rows[0].more.comment.value, "照合後も保持");
    assert.equal(h.updated().length + h.reviews.length, 0);
  } finally {h.restore();}
}

async function checkSummaryReturn(length) {
  const h = rxWorkspaceHarness();
  try {
    const lines = pairedLines(length);
    for (const line of lines) line.dosage.amount = "10";
    if (length === 12) lines.forEach((line, i) => {line.rp_no = 1 + Math.floor(i / 3);});
    const instructions = length === 60 ? Array.from({length: 240}, (_, i) =>
      packingRule([{scope: "line", number: 1 + i % 60}], "合成包" + (i + 1))) : [];
    const record = rxPreviousRecord({lines, rp_numbers: lines.map(line => line.rp_no), prep_groups: [], mixes: [], instructions});
    const form = h.run("rxForm")(1, record, () => {});
    document.body.append(form);
    await settle();
    const {grid} = form, rows = grid.rows(), first = rows[0].inputs.amount, last = rows[length - 1];
    const summary = form.querySelector(".rx-entry-summary");
    h.writes["pharmacy/prescription.preview"] = sent => {
      const current = sent.values.lines.at(-1);
      assert.equal(sent.entry_summary, true);
      assert.equal(sent.values.instructions?.length || 0, instructions.length);
      return rxChecked(sent, {previous: {issued_on: "2026-10-01"}, entry_summary: {
        status: "ready", dispensing: {show_comparison: true, same_count: length - 1, changed_count: 1},
        administration: {status: "ready", undecided_count: current.rp_no},
        references: {dispensing_changed: [{position: length, bucket: "dispensing_changed", drug_name: current.drug_name,
          rp_no: current.rp_no, timings: ["morning"], source: {position: length}}]}}});
    };
    if (length === 12) {
      button(form, "処方内容").click();
      grid.changed();
      h.flush(); await settle();
      button(summary, "変更 1薬").click();
      assert.ok(document.activeElement === last.inputs.drug_name);
      h.type(form, "合成の訂正", last.more.comment);
      assert.equal(summary.querySelector("button"), null);
      button(form, "元の位置へ").click();
      const order = form.querySelector('[data-rx-view="order"]');
      assert.equal(form.dataset.stage, "lines");
      assert.ok(document.activeElement === order);
      h.flush(); await settle();
      assert.ok(document.activeElement === order);
      assert.equal(last.more.comment.value, "合成の訂正");
    }
    enter(first);
    first.setSelectionRange(0, 2);
    grid.changed();
    h.flush(); await settle();
    assert.match(content(summary), new RegExp("未決 " + (length === 60 ? 30 : 4) + "剤"));
    assert.equal(summary.querySelectorAll("button").length, 1);
    if (length === 12) {
      form.querySelector('[data-rx-view="dose"]').click();
      const dose = () => form.querySelector(".rx-view-body").querySelector(".rx-dose-grid");
      button(dose(), "朝").click();
      button(summary, "変更 1薬").click();
      assert.ok(document.activeElement === last.inputs.drug_name);
      button(form, "元の位置へ").click();
      assert.equal(button(dose(), "朝").getAttribute("aria-pressed"), "true");
      assert.ok(document.activeElement === button(summary, "変更 1薬"));
      button(summary, "変更 1薬").click();
      h.type(form, "3", last.inputs.amount);
      assert.equal(summary.querySelector("button"), null);
      button(form, "元の位置へ").click();
      assert.equal(form.dataset.stage, "lines");
      assert.ok(document.activeElement === form.querySelector(".rx-view-body"));
      assert.equal(button(dose(), "朝").getAttribute("aria-pressed"), "true");
      assert.equal(last.inputs.amount.value, "3");
      h.flush(); await settle();
      assert.equal(button(dose(), "朝").getAttribute("aria-pressed"), "true");
      form.querySelector('[data-rx-view="order"]').click();
      enter(first);
      first.setSelectionRange(0, 2);
    }
    const link = button(summary, "変更 1薬"), posts = h.posts.length;
    link.click();
    assert.ok(document.activeElement === last.inputs.drug_name);
    assert.match(content(last.querySelector(".rx-entry-basis")), /合成錠 10mg.*朝.*前回.*行目/s);
    assert.equal(h.posts.length, posts);
    h.type(form, "2", last.inputs.amount);
    assert.equal(form.querySelector(".rx-entry-basis"), null);
    link.click();
    button(form, "元の位置へ").click();
    assert.ok(document.activeElement === first);
    assert.deepEqual([first.selectionStart, first.selectionEnd], [0, 2]);
    assert.equal(last.inputs.amount.value, "2");
    assert.equal(h.updated().length + h.reviews.length, 0);
  } finally {h.restore();}
}

async function checkFullPrescriptionProjection() {
  const h = rxWorkspaceHarness();
  try {
    const lines = pairedLines(60);
    const instructions = Array.from({length: 240}, (_, i) =>
      packingRule([{scope: "line", number: 1 + i % 60}], "合成包" + (i + 1)));
    const record = rxPreviousRecord({lines, rp_numbers: lines.map(line => line.rp_no), prep_groups: [], mixes: [], instructions});
    const form = h.run("rxForm")(1, record, () => {});
    await settle();
    const {grid} = form;
    if (!form.querySelector('[name="rx_rows"]')) h.run("rxDraftRows")(form, grid);
    const snapshot = () => JSON.stringify([grid.collect(), grid.collectInstructions(), form.dataset.unsaved,
      form.querySelector('[name="rx_rows"]').value, h.reads.length, h.posts.length]);
    const before = snapshot(), original = structuredClone(record);
    const project = h.run("rxDoseProjection");
    for (const view of [project(record), project(grid.displayRx())]) {
      assert.equal(view.rows.length, 60);
      assert.equal(view.instructions.length, 240);
      for (const [i, row] of view.rows.entries()) {
        assert.equal(row.line.dosage.amount, "1.00");
        assert.equal(row.instructions.length, 4);
        for (const [k, entry] of row.instructions.entries()) {
          const index = i + 60 * k;
          assert.equal(entry, view.instructions[index]);
          assert.equal(entry.keys.size, 1);
          assert.equal(view.index.byKey.get(row.key), row);
          assert.ok(entry.keys.has(row.key));
          assert.equal(entry.item.value.group_label, "合成包" + (index + 1));
          assert.deepEqual([...entry.positions], [i + 1]);
        }
      }
    }
    assert.deepEqual(record, original);
    assert.equal(snapshot(), before);
    assert.equal(grid.insertRow(grid.rps()[0]), null, "the 61st row must not replace an instruction target");
  } finally {h.restore();}
}

function checkProjectionAfterRowEdits() {
  const h = rxWorkspaceHarness();
  try {
    const lines = pairedLines(6);
    const grid = h.run("rxGrid")({lines, rp_numbers: lines.map(line => line.rp_no)});
    const project = h.run("rxDoseProjection"), view = () => project(grid.displayRx());
    const [a, b, c, , , f] = grid.rows();
    const targets = (...numbers) => packingRule(numbers.map(number => ({scope: "line", number})));
    grid.loadInstructions([targets(1), targets(2, 3, 6), packingRule([{scope: "prescription"}])], {mode: "edit"});
    const checkSources = (entry, ...rows) => {
      assert.equal(entry.positions.size, rows.length);
      for (const row of rows) assert.ok(entry.positions.has(grid.rows().indexOf(row) + 1));
    };
    const all = view();
    assert.equal(all.instructions.length, 3);
    assert.equal(all.instructions[2].positions.size, 6);
    checkSources(all.instructions[1], b, c, f);
    grid.removeRow(b);
    assert.equal(all.index.current(), false);
    const missing = view().instructions[1];
    assert.equal(missing.stale, "target");
    assert.equal(missing.positions.size, 0, "never attach a partial instruction to the rows left behind");
    grid.undo();
    checkSources(view().instructions[1], b, c, f);
    const blank = grid.insertRow(grid.rpOf(b), null, b);
    assert.deepEqual([...view().instructions[1].positions], [3, 4, 7]);
    assert.equal(grid.collectInstructions()[1].targets[0].number, 2, "only named rows go to registration");
    blank.inputs.drug_name.value = "合成追加錠";
    assert.equal(grid.collectInstructions()[1].targets[0].number, 3);
    grid.removeRow(blank);
    grid.moveRow(a, grid.rpOf(f));
    assert.notEqual(grid.rows()[0], a);
    checkSources(view().instructions[0], a);
    b.inputs.drug_name.value = "合成別錠";
    assert.equal(view().instructions[1].stale, "target");
  } finally {h.restore();}
}

function checkProjectionAfterGroupMemberRemoval() {
  const h = rxWorkspaceHarness();
  try {
    const lines = pairedLines(4);
    const groups = [[1], [2, 4]].map((positions, i) => ({group_no: i + 1, positions, kind: "one_pack", timings: ["morning"]}));
    const grid = h.run("rxGrid")({lines, rp_numbers: lines.map(line => line.rp_no), prep_groups: groups});
    grid.loadInstructions(groups.map(group => packingRule([{scope: "group", number: group.group_no}])), {mode: "edit"});
    const project = h.run("rxDoseProjection"), first = grid.rows()[0];
    grid.removeRow(first);
    // An empty group keeps its identity for undo, but has no number in a submitted prescription.
    const [removed, remaining] = project(grid.displayRx()).instructions;
    assert.equal(removed.stale, "target");
    assert.equal(removed.positions.size, 0);
    assert.equal(remaining.item.targets[0].number, 2);
    assert.deepEqual([...remaining.positions], [1, 3]);
    const submitted = grid.collectInstructions();
    assert.equal(submitted.length, 1);
    assert.equal(submitted[0].targets[0].number, 1);
    assert.deepEqual([...grid.collect().prep_groups[0].positions], [1, 3]);
    grid.undo();
    const restored = project(grid.displayRx());
    assert.equal(restored.rows[0].source, first);
    const members = restored.index.byGroup.get(restored.groups[1]);
    assert.equal(members.rows.length, 2);
    assert.deepEqual([...members.rps], [1, 2]);
    assert.deepEqual([...restored.instructions[0].positions], [1]);
    assert.deepEqual([...restored.instructions[1].positions], [2, 4]);
  } finally {h.restore();}
}

async function checkInstructionIndex() {
  const h = rxWorkspaceHarness();
  try {
    const lines = pairedLines(6), all = [{scope: "prescription"}], project = h.run("rxDoseProjection");
    const record = rxPreviousRecord({lines, rp_numbers: [1, 1, 2, 2, 3, 3], prep_groups: [], mixes: [],
      instructions: [{kind: "schedule", status: "confirmed", starts_on: "2027-02-01", ends_on: "2027-02-14",
        targets: all, value: {pattern: "titration", steps: [
          {starts_on: "2027-02-01", ends_on: "2027-02-07", quantity: {amount: "1/2", unit: "錠"}},
          {starts_on: "2027-02-08", ends_on: "2027-02-14", quantity: {amount: "1.00", unit: "錠"}},
        ]}},
      {kind: "schedule", status: "confirmed", targets: [{scope: "rp", number: 2}],
        value: {pattern: "specific_dates", dates: ["2027-02-01", "2027-02-08"]}},
      ...["unknown", "not_applicable", "omitted", "none", "conflict"].map(status => ({kind: "packing", status, targets: all})),
      {kind: "future_kind", status: "unknown", targets: []}]});
    const view = project(record), {index, instructions} = view;
    assert.equal(index.current(), true);
    assert.equal(index.state, "present");
    assert.equal(instructions.length, 8);
    assert.equal(instructions[0].keys.size, 6);
    assert.equal(instructions[1].keys.size, 2);
    const changes = index.byDate.get("2027-02-08");
    assert.equal(changes.length, 2);
    assert.equal(changes[0].entry, instructions[0]);
    assert.equal(changes[0].step.quantity.amount, "1.00");
    assert.equal(changes[1].entry, instructions[1]);
    assert.equal(index.byDate.has("2027-02-09"), false);
    assert.equal(instructions.at(-1).stale, "target");
    assert.equal(instructions.at(-1).keys.size, 0);
    assert.deepEqual(Array.from(view.rows[0].instructions, entry => entry.item.status),
      ["confirmed", "unknown", "not_applicable", "omitted", "none", "conflict"]);
    const previous = project(structuredClone(record));
    assert.equal(previous.rows[0].key, view.rows[0].key);
    const later = project({...record, version: 4, lines: [...lines].reverse()});
    assert.equal(later.index.byKey.has(view.rows[0].key), false);
    assert.equal(project({...record, patient_id: 2}).index.current(), false);
    record.version++;
    assert.equal(index.current(), false);
    assert.equal(project({lines}).index.state, "unavailable");
    assert.equal(project({lines, instructions: []}).index.state, "empty");
    assert.equal(project({lines, instruction_state: "cleared"}).index.state, "cleared");
    const broken = project({...record, unreadable_targets: ["instructions"]});
    assert.equal(broken.index.state, "unreadable");
    assert.equal(broken.instructions.length, 0);
    const form = h.run("rxForm")(1, {...record, instructions: [packingRule(all)]}, () => {});
    await settle();
    const {grid} = form, before = project(grid.displayRx());
    assert.equal(before.index.current(), true);
    assert.equal(before.rows[1].original.position, 2);
    assert.equal(before.rows[1].original.version, 4);
    const root = document.createElement("div");
    let jumps = 0;
    h.run("rxDrawDoseView")(root, grid.displayRx(), "prep", () => jumps++);
    const link = root.querySelector(".rx-view-rule").querySelector("button");
    link.click();
    assert.equal(jumps, 1);
    const level = h.model.meta.write_level;
    h.model.meta.write_level = "read_only";
    assert.equal(before.index.current(), false);
    link.click();
    assert.equal(jumps, 1);
    h.model.meta.write_level = level;
    h.type(grid.table, "7", grid.rows()[1].inputs.amount);
    assert.equal(before.index.current(), false);
    link.click();
    assert.equal(jumps, 1);
    const after = project(grid.displayRx());
    assert.equal(after.index.current(), true);
    assert.equal(after.rows[1].key, before.rows[1].key);
    assert.equal(after.instructions[0].keys.size, 0);
    h.model.patient = 2;
    assert.equal(after.index.current(), false);
  } finally {h.restore();}
}

async function checkRevisionAndHistory() {
  const h = rxWorkspaceHarness();
  try {
    const legacy = rxPreviousRecord(), project = h.run("rxDoseProjection");
    for (const [overrides, expected, note] of [
      [{}, "unavailable", "追加指示の有無を確認できません"],
      [{instruction_state: "empty"}, "empty", "追加指示なし"],
      [{instruction_state: "cleared"}, "cleared", "追加指示は解除済みです"],
      [{instructions: []}, "empty", "追加指示なし"],
    ]) {
      const record = {...legacy, ...overrides};
      const form = h.run("rxForm")(1, record, () => {});
      await settle();
      assert.equal(project(record).index.state, expected);
      assert.equal(project(form.grid.displayRx()).index.state, expected);
      assert.ok(content(h.run("rxReadView")(record)).includes(note), expected);
      form.remove();
    }
    const broken = {...legacy, unreadable_targets: ["prep_groups.1.positions"], prep_groups: [], mixes: []};
    assert.doesNotMatch(content(h.run("rxReadView")(broken)), /指示　一包化|指示　混合|混合1/);
    const form = h.run("rxForm")(1, {...legacy, instructions: []}, () => {});
    document.body.append(form);
    await settle();
    const issued = form.querySelector('[name="issued_on"]'), body = form.querySelector(".rx-view-body");
    for (const [mode, date] of [["dose", "2026-12-05"], ["prep", "2026-12-06"]]) {
      form.querySelector('[data-rx-view="' + mode + '"]').click();
      const old = body.querySelector(".rx-view-drug");
      h.type(form, date, issued);
      issued.dispatchEvent(new StubEvent("change", {bubbles: true}));
      old.click();
      assert.equal(body.hidden, false);
      const current = body.querySelector(".rx-view-drug");
      current.click();
      assert.equal(body.hidden, true);
      assert.ok(document.activeElement === current.rxSource.inputs.drug_name);
    }
    form.remove();
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {h.restore();}
}

async function checkLegacyRpNumbers() {
  const h = rxWorkspaceHarness();
  try {
    const project = h.run("rxDoseProjection"), instruction = packingRule([{scope: "rp", number: 2}], "合成別包");
    for (const [stored, shown] of [[[2, 3]], [[1, 3, 2]], [[1, 2, 1]], [[1, null], [1, 2]], [[1, 2], [1, 1]]]) {
      const lines = pairedLines(stored.length).map((line, i) => ({...line, rp_no: stored[i]}));
      const rx = rxPreviousRecord({lines, rp_numbers: shown || stored, instructions: [instruction], prep_groups: [], mixes: []});
      const before = JSON.stringify(rx), view = project(rx);
      assert.equal(view.index.state, "unreadable");
      assert.ok(view.rows.every(row => !row.instructions.length));
      assert.match(content(h.run("rxReadView")(rx)), /原本を確認/);
      assert.doesNotMatch(content(h.run("rxReadView")(rx)), /合成別包/);
      assert.equal(h.run("rxCanReusePrescription")(rx), false);
      const form = h.run("rxForm")(1, rx, () => {});
      assert.match(content(form), /原本を確認/);
      assert.equal(form.querySelector(".rx-grid"), null);
      assert.equal(JSON.stringify(rx), before);
    }
    const repeated = [1, 2, 1];
    for (const scope of ["line", "group"]) {
      const group = {group_no: 1, kind: "separate", label: "合成別包", note: "", timings: ["morning"], positions: [2]};
      const rx = rxPreviousRecord({lines: pairedLines(3).map((line, i) => ({...line, rp_no: repeated[i]})),
        rp_numbers: repeated, prep_groups: scope === "group" ? [group] : [], mixes: [],
        instructions: [packingRule([{scope, number: scope === "group" ? 1 : 2}])]});
      assert.equal(project(rx).index.state, "unreadable", scope);
      assert.equal(h.run("rxCanReusePrescription")(rx), false);
      assert.equal(h.run("rxForm")(1, rx, () => {}).querySelector(".rx-grid"), null);
    }
    const legacy = rxPreviousRecord({lines: pairedLines(2).map(line => ({...line, rp_no: null})),
      rp_numbers: [1, 1], prep_groups: [], mixes: [], instructions: [packingRule([{scope: "line", number: 2}])]});
    assert.deepEqual([...project(legacy).instructions[0].positions], [2]);
    const sparse = {...legacy, lines: legacy.lines.map((line, i) => ({...line, rp_no: i + 2})), rp_numbers: [2, 3]};
    assert.deepEqual([...project(sparse).instructions[0].positions], [2]);
    assert.equal(h.run("rxCanReusePrescription")(sparse), true);
    const valid = rxPreviousRecord({lines: pairedLines(4), instructions: [instruction], prep_groups: [], mixes: []});
    assert.deepEqual([...project(valid).instructions[0].positions], [3, 4]);
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

async function checkConfirmedProjection() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    for (const mode of ["dose", "prep"]) {
      const rx = rxPreviousRecord({period_confirmed_at: null, period_confirmed_by: null});
      const confirmed = {...rx, version: rx.version + 1, period_confirmed_at: 1797000000, period_confirmed_by: 1};
      h.writes["pharmacy/prescription.confirm-periods"] = () => ({ok: true, data: {record: confirmed}});
      let saved;
      const form = h.run("rxForm")(1, rx, async value => {saved = value; throw new Error("history unavailable");});
      document.body.append(form);
      await settle();
      form.querySelector('[data-rx-view="' + mode + '"]').click();
      const body = form.querySelector(".rx-view-body"), stale = body.querySelector(".rx-view-drug");
      await button(form, "服用期間を確定する（薬剤師）").onclick();
      await settle();
      assert.equal(saved?.version, confirmed.version, content(form).slice(-190));
      stale.click();
      assert.equal(body.hidden, false);
      const fresh = [...body.querySelectorAll(".rx-view-drug")].find(b => b.rxSource === form.grid.rows()[0]);
      assert.notEqual(fresh, stale);
      fresh.click();
      assert.equal(body.hidden, true);
      assert.ok(document.activeElement === form.grid.rows()[0].inputs.drug_name);
      form.remove();
    }
  } finally {h.restore();}
}

async function checkSavedProjection() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    for (const [mode, instructions] of [["dose", []], ["prep", [packingRule([{scope: "rp", number: 2}])]]]) {
      const lines = [rxElectronicLine("合成錠B", {timings: ["morning"]}),
        rxElectronicLine("合成錠C", {rp_no: 2, drug_code: "690000002", timings: ["morning"]})];
      const rx = rxPreviousRecord({lines, rp_numbers: [1, 2], instructions, prep_groups: [], mixes: []});
      const form = h.run("rxForm")(1, rx, async () => {throw new Error("history refresh failed");});
      document.body.append(form);
      await settle();
      form.querySelector('[data-rx-view="' + mode + '"]').click();
      const body = form.querySelector(".rx-view-body"), stale = body.querySelector(".rx-view-drug");
      await form.onsubmit({preventDefault() {}});
      await settle();
      assert.equal(form.dataset.rxStatus, "saved_history_failed", content(form).slice(-180));
      button(form, "処方内容").click();
      stale.click();
      assert.equal(body.hidden, false);
      const fresh = [...body.querySelectorAll(".rx-view-drug")].find(b => b.rxSource === form.grid.rows()[0]);
      assert.ok(fresh);
      assert.notEqual(fresh, stale);
      fresh.click();
      assert.equal(body.hidden, true);
      assert.ok(document.activeElement === form.grid.rows()[0].inputs.drug_name);
      form.remove();
    }
    assert.equal(h.updated().length, 2);
  } finally {h.restore();}
}

async function checkIndexAfterSplit() {
  const h = rxWorkspaceHarness();
  try {
    const lines = pairedLines(2);
    const record = rxPreviousRecord({lines, rp_numbers: [1, 1], mixes: [],
      prep_groups: [{group_no: 1, kind: "one_pack", positions: [1, 2], timings: ["morning"]}],
      instructions: [packingRule([{scope: "group", number: 1}]), packingRule([{scope: "rp", number: 1}])]});
    const form = h.run("rxForm")(1, record, () => {});
    await settle();
    const {grid} = form, read = () => h.run("rxDoseProjection")(grid.displayRx());
    const start = read(), key = start.rows[1].key;
    h.type(form, "2026-11-22", form.querySelector('[name="issued_on"]'));
    assert.equal(start.index.current(), false);
    grid.split(grid.rows()[1]);
    const split = read(), moved = split.index.byKey.get(key);
    assert.equal(moved.rp, 2);
    assert.equal(moved.original.rp, 1);
    assert.equal(moved.original.position, 2);
    assert.deepEqual([...split.index.byGroup.get(split.groups[0]).originalRps], [1]);
    assert.equal(split.instructions[1].stale, "target");
    assert.equal(split.instructions[1].keys.size, 0);
    assert.ok(grid.joinPrevious(grid.rps()[1]));
    const joined = read();
    assert.equal(joined.index.byKey.get(key).rp, 1);
    assert.equal(joined.instructions[1].keys.size, 2);
    const replacements = grid.rows().map((row, i) => ({...grid.prep.groups[0], group_no: i + 1, keys: [row.dataset.key]}));
    grid.relinkPrep("group", replacements);
    grid.prep.groups = replacements;
    grid.changed();
    const detached = read().instructions[0];
    assert.equal(detached.stale, "target");
    assert.equal(detached.keys.size, 0);
    assert.equal(joined.index.current(), false);
    const mixed = rxPreviousRecord({instructions: [packingRule([{scope: "mix", number: 1}])]});
    const edit = h.run("rxForm")(1, mixed, () => {});
    await settle();
    const projection = () => h.run("rxDoseProjection")(edit.grid.displayRx());
    const before = projection();
    assert.equal(before.index.byMix.get(before.mixes[0]).rows.length, 2);
    h.type(edit, "12", edit.grid.rows().at(-1).inputs.amount);
    const after = projection();
    assert.ok(after.mixes[0].change);
    assert.equal(after.index.byMix.size, 0);
    assert.equal(after.instructions[0].keys.size, 0);
  } finally {h.restore();}
}

function legacyHistory(h) {
  const master = {code: "1012040400000000", name: "１日２回朝夕食後　服用", forms: ["1"], per_day: 2, timings: ["morning", "evening"]};
  const dose = {entry: master, amount: "2", portions: ["1.5", "0.5"]};
  const lines = [rxElectronicLine("合成錠Ａ", dose), rxElectronicLine("合成錠Ｂ", {...dose, drug_code: "690000002"}),
    rxElectronicLine("合成錠Ａ", {...dose, rp_no: 2, days: 14})];
  const registered = lines.map(({dosage, direction, ...line}, i) => ({...line, ...dosage, form: direction.form,
    usage_code: direction.code, position: i + 1, portion_codes: i ? [] : ["", "C2"]}));
  const paper = [{...registered[2], position: 1, rp_no: 1, portion_codes: ["旧1", "旧2"]},
    {...registered[0], position: 2, rp_no: 2}];
  const rx = rxPreviousRecord({lines, rp_numbers: [1, 1, 2], prep_groups: [], mixes: [], direction_masters: {[master.code]: master},
    paper_origin: {version: 3, lines: paper}});
  const detail = {...structuredClone(rx), three_layer: {layers: {paper_origin: {present: true, lines: paper},
    registered: {present: true, header: {prescription_id: 7, version: 3}, lines: registered}}}};
  const pending = [];
  h.answers["hc/settings"] = {settings: {}};
  h.answers["hc/pharmacy/visit-candidates"] = {candidates: {patient_id: 1, prescription_id: 7, version: 3,
    first_dosing_day: null, candidates: []}};
  h.answers["hc/pharmacy/prescriptions"] = params => params.id ? new Promise((resolve, reject) => pending.push({resolve, reject}))
    : {items: [rx], previous: [], more: false};
  h.answers["hc/pharmacy/prescription-copy"] = {prescription_id: 7, version: 3, patient: h.patient, digest: "b".repeat(64)};
  const history = h.run("rxHistory")(1, () => true);
  document.body.append(history);
  return {history, rx, detail, registered, pending};
}

async function openLegacyEntry(history) {
  await history.registerReady;
  const row = history.querySelector(".rx-record");
  row.open = true;
  row.ontoggle();
  return row;
}

async function checkLegacyHistory() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const {history, rx, detail, pending} = legacyHistory(h);
  const coded = /1\.5錠（時点コード 空欄）・0\.5錠（時点コード C2）/;
  try {
    const row = await openLegacyEntry(history);
    const dose = row.querySelector(".rx-dose-table");
    dose.open = true;
    dose.ontoggle();
    const table = row.querySelector(".rx-table");
    const first = table.querySelector("tbody").children[0];
    first.focus();
    assert.doesNotMatch(content(table), /時点コード/);
    assert.deepEqual(h.reads.find(([path, p]) => path.endsWith("prescriptions") && p.id)[1], {patient: 1, id: 7, actor: 1});
    pending[0].resolve({items: [detail]});
    await settle();
    assert.equal(document.activeElement, first);
    assert.equal(row.querySelector(".rx-table").querySelector("tbody").children[0], first);
    assert.ok(dose.open);
    for (const view of [table, dose.querySelector(".rx-dose-grid")]) {
      const rows = view.querySelector("tbody").children;
      assert.match(content(rows[0]), coded);
      assert.doesNotMatch(content(rows[2]), /時点コード/);
    }
    button(dose, "調剤別").click();
    const byGroup = dose.querySelectorAll(".rx-pack-member");
    assert.match(content(byGroup[0]), coded);
    assert.doesNotMatch(content(byGroup[2]), /時点コード/);
    button(dose, "服用・投与").click();
    assert.match(content(row.querySelector('[data-layer="paper_origin"]')), /旧1.*旧2/);
    for (const area of [table, dose, row.querySelector('[data-layer="registered"]')]) assert.doesNotMatch(content(area), /旧1|旧2/);
    dose.open = false;
    dose.ontoggle();
    dose.open = true;
    dose.ontoggle();
    assert.match(content(dose), coded);
    h.review(() => false);
    await button(row, "写す").onclick();
    await settle();
    const choices = row.querySelector(".rx-copy-lines").children;
    assert.match(content(choices[0]), coded);
    assert.doesNotMatch(content(choices[2]), /時点コード/);
    assert.doesNotMatch(content(row), /旧1|旧2/);
    await choices[0].onclick();
    assert.match(h.reviews.at(-1).fields.at(-1)[1], coded);
    await button(row, "全体を写す").onclick();
    const full = h.reviews.at(-1).controls[0].querySelector("tbody").children;
    assert.match(content(full[0]), coded);
    assert.doesNotMatch(content(full[2]), /時点コード/);
    assert.equal(h.posts.length, 0);
    await button(row, "この処方から作る").onclick();
    await settle();
    await button(row, "下書きを作る").onclick();
    await settle();
    const form = row.querySelector(".rx-workspace");
    const [a, b] = form.grid.rows();
    a.before(b);
    const show = key => form.querySelector('[data-rx-view="' + key + '"]').click();
    const body = form.querySelector(".rx-view-body");
    for (const key of ["prep", "dose"]) {
      show(key);
      const notes = body.querySelectorAll(".rx-portion-note");
      assert.equal(notes.length, 3);
      assert.match(content(notes[1]), coded);
      assert.doesNotMatch(content(notes[0]) + content(notes[2]), /時点コード/);
    }
    show("order");
    const doseBefore = a.portions[0].value;
    h.type(form, "1", a.portions[0]);
    show("dose");
    assert.doesNotMatch(content(body), /時点コード/);
    show("order");
    h.type(form, doseBefore, a.portions[0]);
    h.type(form, "2026-12-24", form.querySelector('[name="issued_on"]'));
    const checked = request => rxChecked(request, {lines: request.values.lines.map((line, i) => ({
      ...line, ...(request.values.copy_row_ids?.[i] === 1 ? {portion_codes: ["", "C2"]} : {})}))});
    h.writes["pharmacy/prescription.preview"] = checked;
    h.writes["pharmacy/prescription.create"] = request => {
      const {header, lines, prep_groups, mixes, rp_numbers} = checked(request).data;
      const record = {...header, lines, prep_groups, mixes, rp_numbers,
        prescription_id: 8, version: 1, entry_method: "copy", period_confirmed_at: null, period_confirmed_by: null};
      h.answers["hc/pharmacy/prescriptions"] = {items: [record, rx], previous: [], more: false};
      return {ok: true, data: {record}};
    };
    h.review(() => true);
    await form.onsubmit({preventDefault() {}});
    await settle();
    const preview = h.posts.find(([path]) => path.endsWith("prescription.preview"))?.[1];
    assert.deepEqual(preview?.values.copy_row_ids, [2, 1, 3]);
    assert.equal(h.created().length, 1);
    const sent = h.created()[0][1];
    assert.deepEqual(sent.values.copy_row_ids, [2, 1, 3]);
    assert.deepEqual([sent.values.copied_from, sent.expected_source_version], [7, 3]);
    assert.ok(!sent.values.paper_origin && sent.values.lines.every(line => !("portion_codes" in line)));
    const shown = h.reviews.at(-1).controls.find(node => node.className.includes("rx-table")).querySelector("tbody").children;
    assert.match(content(shown[1]), coded);
    assert.doesNotMatch(content(shown[0]) + content(shown[2]), /時点コード/);
    assert.match(content(history.querySelector(".rx-saved-next")), /処方ID 8/);
    const saved = history.querySelector(".rx-record");
    saved.open = true;
    saved.ontoggle();
    const posted = saved.querySelector(".rx-table").querySelector("tbody").children;
    assert.match(content(posted[1]), coded);
    assert.doesNotMatch(content(posted[0]) + content(posted[2]), /時点コード/);
    const times = saved.querySelector(".rx-dose-table");
    times.open = true;
    times.ontoggle();
    assert.match(content(times), /表のどの時点か特定できません.*時点コード C2/s);
    assert.equal(times.querySelector(".rx-dose-grid"), null);
    assert.equal(pending.length, 1);
    assert.ok(!rx.three_layer && rx.lines.every(line => !("portion_codes" in line)));
  } finally {history.remove(); h.restore();}
}

async function checkLegacyHistoryDelay() {
  const mismatch = ["version", "id", "other", "header", "lines", "rp", "position", "days", "codes"];
  for (const kind of ["copy", "draft", "left", "actor", "return", "patient", "view", "scope", ...mismatch, "failed"]) {
    const h = rxWorkspaceHarness();
    const {history, detail, registered, pending} = legacyHistory(h);
    const view = h.model.view;
    try {
      const row = await openLegacyEntry(history);
      await button(row, kind === "draft" ? "この処方から作る" : "写す").onclick();
      assert.equal(row.querySelector(".rx-copy-lines"), null);
      assert.equal(button(row, "下書きを作る"), null);
      if (kind === "left") await button(row, "訪問候補").onclick();
      if (kind === "actor") h.model.actor++;
      if (kind === "return") await switchHistoryActors(h, history, "refreshActorRead");
      if (kind === "patient") h.model.patient++;
      if (kind === "view") h.model.view = (view || 0) + 1;
      if (kind === "scope") h.model.scope = "mine";
      if (kind === "version") detail.version++;
      if (kind === "id") detail.prescription_id++;
      if (kind === "other") detail.patient_id++;
      if (kind === "header") detail.three_layer.layers.registered.header.version++;
      if (kind === "lines") detail.lines.reverse();
      if (kind === "rp") registered[0].rp_no = 2;
      if (kind === "position") registered[0].position = 3;
      if (kind === "days") registered[0].days = 14;
      if (kind === "codes") registered[0].portion_codes.pop();
      if (kind === "failed") pending[0].reject(new Error("synthetic"));
      else pending[0].resolve({items: [detail]});
      await settle();
      assert.equal(pending.length, 1);
      if (kind === "failed" || kind === "actor") {
        assert.doesNotMatch(content(row), /時点コード|全体を写す/);
        const again = button(row, "もう一度読み込む").onclick();
        assert.equal(h.reads.filter(([path, p]) => path.endsWith("prescriptions") && p.id).at(-1)[1].actor, h.model.actor);
        pending[1].resolve({items: [detail]});
        await again;
        await settle();
      }
      if (["copy", "failed", "actor", "draft"].includes(kind)) {
        const draft = kind === "draft";
        if (!draft) assert.match(content(row.querySelector(".rx-copy-lines")), /時点コード C2/);
        const path = draft ? "hc/patient" : "hc/pharmacy/prescription-copy";
        const response = draft ? {patient: h.patient} : h.answers[path];
        let finish;
        h.answers[path] = () => new Promise(resolve => {finish = resolve;});
        const opening = button(row, draft ? "下書きを作る" : "全体を写す").onclick();
        h.model.patient++;
        finish(response);
        await opening;
        assert.equal(h.reviews.length, 0);
        assert.equal(row.querySelector(".rx-workspace"), null);
      } else {
        assert.doesNotMatch(content(row), /時点コード|下書きを作る|全体を写す/);
        if (kind === "return") assert.match(content(row), /操作者が変わりました/);
        if (mismatch.includes(kind)) assert.match(content(row), /照合できません/);
      }
      assert.equal(h.posts.length, 0);
    } finally {h.model.view = view; history.remove(); h.restore();}
  }
}

async function switchHistoryActors(h, history, notify) {
  h.model.staff.push({...h.model.staff[0], staff_id: 2, name: "合成 二郎"});
  const restricted = node => node.matches(".actor-restricted") || node.classList.contains("actor-restricted");
  for (const actor of [2, 1]) {
    h.model.actor = actor;
    for (const control of findAll(history, restricted)) control[notify]?.();
    await settle();
  }
}

async function checkHistoryDetailReturn() {
  // The discarded request can settle while away, before the new response, or after it.
  for (const [via, target, timing, notify] of [
    ["訪問候補", "内容", "away"], ["訪問候補", "内容", "early"], ["訪問候補", "内容", "late"],
    ["訪問候補", "写す", "failed"], ["訪問候補", "写す", "cached"], ["訪問候補", "この処方から作る", "early"],
    ["訪問候補", "写す", "away", "refreshActor"], ["写す", "内容", "late"],
    [null, "写す", "cached", "refreshActor"], ["写す", "この処方から作る", "cached", "refreshActorRead"],
    ["この処方から作る", "写す", "cached", "refreshActor"],
  ]) {
    const h = rxWorkspaceHarness();
    const {history, detail, pending} = legacyHistory(h);
    const scenario = [via, notify, target, timing].filter(Boolean).join(" / ");
    try {
      const row = await openLegacyEntry(history);
      const select = label => button(row, label).onclick();
      const respond = async (index, fail = false) => {
        const record = structuredClone(detail);
        const {layers} = record.three_layer;
        layers.registered.lines[0].portion_codes = ["", index ? "N2" : "C2"];
        layers.dispensed = {present: true, lines: [{drug_name: index ? "合成新資料" : "合成旧資料"}]};
        if (fail) pending[index].reject(new Error("synthetic"));
        else pending[index].resolve({items: [record]});
        await settle();
      };
      if (timing === "cached") await respond(0);
      if (via) await select(via);
      if (notify) {
        await switchHistoryActors(h, history, notify);
        assert.doesNotMatch(content(row), /全体を写す|下書きを作る/, scenario);
      }
      if (timing === "away") await respond(0);
      assert.equal(pending.length, 1, scenario);
      await select(target);
      assert.equal(pending.length, 2, scenario);
      if (timing === "early" || timing === "failed") await respond(0, timing === "failed");
      assert.match(content(row), /原指示と調剤資料を読み込んでいます/, scenario);
      assert.doesNotMatch(content(row), /時点コード|合成旧資料|下書きを作る|全体を写す/, scenario);
      await respond(1);
      if (timing === "late") await respond(0);
      if (target === "内容") {
        assert.match(content(row.querySelector(".rx-table")), /時点コード N2/, scenario);
        assert.match(content(row.querySelector('[data-layer="dispensed"]')), /合成新資料/, scenario);
      } else if (target === "この処方から作る") assert.ok(button(row, "下書きを作る"), scenario);
      if (target !== "写す") await select("写す");
      assert.match(content(row.querySelector(".rx-copy-lines")), /時点コード N2/, scenario);
      assert.doesNotMatch(content(row), /時点コード C2|合成旧資料/, scenario);
      assert.equal(pending.length, 2, scenario);
      assert.equal(h.posts.length, 0);
    } finally {history.remove(); h.restore();}
  }
}

async function checkHistoryBookHandoff() {
  const h = rxWorkspaceHarness();
  const {history, detail, pending} = legacyHistory(h);
  try {
    const row = await openLegacyEntry(history);
    const linked = version => {
      const record = structuredClone(detail);
      const header = {read_source_id: 81, version};
      record.three_layer.dispensing_sources = [{...header, prescription_id: 7, prescription_version: 3,
        layer: {present: true, header, lines: []}, pairs: [], comparisons: []}];
      record.three_layer.layers.registered.lines[0].portion_codes = ["", "C" + version];
      return record;
    };
    const respond = async version => {
      pending.at(-1).resolve({items: [linked(version)]});
      await settle();
    };
    const cancel = version => history.rxStart.dispensingVersions.observe([
      {patient_id: 1, read_source_id: 81, version, state: "voided"},
    ]);
    await respond(4);
    assert.match(content(row), /時点コード C4/);
    cancel(5);
    await button(row, "写す").onclick();
    assert.equal(pending.length, 2);
    assert.doesNotMatch(content(row), /時点コード C4|全体を写す/);
    await respond(7);
    assert.match(content(row), /時点コード C7/);
    cancel(8);
    assert.equal(row.querySelector(".rx-copy-lines"), null);
    await button(row, "この処方から作る").onclick();
    assert.equal(pending.length, 3);
    await respond(10);
    // Start the read before editing. A refresh requested after typing is held before the API call.
    let finish;
    h.answers["hc/pharmacy/prescriptions"] = () => new Promise(resolve => {finish = resolve;});
    const refresh = history.rxStart.refreshHistory();
    await button(row, "下書きを作る").onclick();
    const form = row.querySelector(".rx-workspace");
    h.type(form, "合成の入力", form.querySelector('[name="note"]'));
    cancel(11);
    assert.equal(history.querySelector(".rx-workspace"), form);
    finish({items: [linked(13)], more: false});
    await refresh;
    assert.ok(history.querySelector(".draft-refresh"));
    assert.equal(history.rxStart.dispensingVersions.newer({read_source_id: 81, version: 11}).version, 13);
    assert.equal(history.querySelector(".rx-workspace"), form);
    assert.equal(form.querySelector('[name="note"]').value, "合成の入力");
    assert.equal(h.posts.length, 0);
  } finally {history.remove(); h.restore();}
}

async function checkHistoryDraftOnSwitch() {
  const h = rxWorkspaceHarness();
  const {history, detail, pending} = legacyHistory(h);
  try {
    const row = await openLegacyEntry(history);
    await button(row, "この処方から作る").onclick();
    pending[0].resolve({items: [detail]});
    await settle();
    await button(row, "下書きを作る").onclick();
    await settle();
    const form = row.querySelector(".rx-workspace");
    h.type(form, "合成の入力", form.querySelector('[name="note"]'));
    await switchHistoryActors(h, history, "refreshActorRead");
    assert.equal(row.querySelector(".rx-workspace"), form);
    assert.equal(form.querySelector('[name="note"]').value, "合成の入力");
    assert.equal(pending.length, 1);
    assert.equal(h.posts.length, 0);
  } finally {history.remove(); h.restore();}
}

async function checkBlankFormMasterTimings() {
  const h = rxWorkspaceHarness();
  try {
    const master = {...RX_TEST_AM, timings: ["morning"]};
    const record = rxPreviousRecord({
      lines: [rxElectronicLine("合成錠A", {entry: master, timings: []})],
      rp_numbers: [1], prep_groups: [], mixes: [],
      direction_masters: {[master.code]: master},
    });
    const form = h.run("rxForm")(1, record, () => {});
    await settle();
    const {grid} = form, [rp] = grid.rps();
    assert.deepEqual([...h.run("rxMedicationRows")(grid)[0].slots], ["morning"]);
    h.type(form, "", rp.inputs.form);
    const [row] = h.run("rxMedicationRows")(grid);
    assert.equal(row.slots, undefined);
    assert.equal(row.fromCode, undefined);
    assert.equal(row.reason, "時点の記録なし");
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}


// 期間で見る (#1821): the timing table gains a collapsed period view. Opening and closing it
// changes neither the timing filters nor the inputs, and no write or read is caused.
function checkPeriodViewOpensAndReturns() {
  const h = rxWorkspaceHarness();
  try {
    const entry = {code: "1012040400000000", name: "１日２回朝夕食後　服用", per_day: 2};
    const lines = [rxElectronicLine("合成甲", {entry, amount: "2", timings: ["morning", "evening"],
        portions: ["1", "1"], started_on: "2026-12-01", ended_on: "2026-12-07"}),
      rxElectronicLine("合成乙", {entry, amount: "1", timings: ["morning"],
        portions: ["1"], started_on: "2026-12-01", ended_on: "2026-12-14"})];
    const rx = rxPreviousRecord({lines, rp_numbers: [1, 2], prep_groups: [], instructions: [], mixes: [], issued_on: "2026-12-01"});
    const before = JSON.stringify(rx);
    const panel = h.run("rxDoseTable")(() => rx);
    panel.open = true;
    panel.ontoggle();
    const view = findAll(panel, node => String(node.className).split(" ").includes("rx-period-view"))[0];
    assert.ok(view, "the period view is present");
    assert.ok(!view.open, "collapsed by default");
    const summary = view.querySelector("summary");
    assert.equal(content(summary), "期間で見る");
    view.open = true;
    view.dispatchEvent(new StubEvent("toggle"));
    const grid = view.querySelector(".rx-period-grid");
    assert.ok(grid, "the period table is drawn on first open");
    const text = content(grid);
    assert.match(text, /合成甲/);
    assert.match(text, /2026年12月1日/);
    assert.match(text, /2026年12月7日/);
    assert.match(text, /朝・夕|朝/);
    // closing and reopening keeps the timing table and causes no write
    view.open = false;
    view.dispatchEvent(new StubEvent("toggle"));
    assert.ok(panel.querySelector(".rx-dose-grid"), "the timing table is still in place");
    assert.equal(JSON.stringify(rx), before, "the expansion never edits the prescription");
    assert.equal(h.created().length + h.updated().length, 0, "no write");
  } finally {h.restore();}
}

// #2039 期間の表は時点の表の「この薬だけ」の選択と同じ対象に同期する。
function checkPeriodViewSyncsSelection() {
  const h = rxWorkspaceHarness();
  try {
    const entry = {code: "1012040400000000", name: "１日２回朝夕食後　服用", per_day: 2};
    const lines = [rxElectronicLine("合成甲", {entry, amount: "2", timings: ["morning", "evening"],
        portions: ["1", "1"], started_on: "2026-12-01", ended_on: "2026-12-07"}),
      rxElectronicLine("合成乙", {entry, amount: "1", timings: ["morning"],
        portions: ["1"], started_on: "2026-12-01", ended_on: "2026-12-14"})];
    const rx = rxPreviousRecord({lines, rp_numbers: [1, 2], prep_groups: [], instructions: [], mixes: [], issued_on: "2026-12-01"});
    const panel = h.run("rxDoseTable")(() => rx);
    panel.open = true;
    panel.ontoggle();
    const view = findAll(panel, node => String(node.className).split(" ").includes("rx-period-view"))[0];
    view.open = true;
    view.dispatchEvent(new StubEvent("toggle"));
    let grid = view.querySelector(".rx-period-grid");
    assert.match(content(grid), /合成甲/);
    assert.match(content(grid), /合成乙/);
    // 「この薬だけ」を選ぶと、期間の表も同じ1薬だけになる。再度の薬選択は要らない。
    const only = findAll(panel, node => String(node.className).split(" ").includes("rx-dose-only"))[0];
    only.onclick();
    grid = view.querySelector(".rx-period-grid");
    assert.ok(grid, "期間の表は描き直される");
    assert.match(content(grid), /合成甲/);
    assert.doesNotMatch(content(grid), /合成乙/, "選択した薬だけが期間の表に残る");
    // 解除すると全対象へ復帰する。
    only.onclick();
    grid = view.querySelector(".rx-period-grid");
    assert.match(content(grid), /合成甲/);
    assert.match(content(grid), /合成乙/);
    // 一度閉じてから選択を変えて開き直しても、以前の薬が残らず描き直される。
    view.open = false;
    view.dispatchEvent(new StubEvent("toggle"));
    only.onclick();
    view.open = true;
    view.dispatchEvent(new StubEvent("toggle"));
    grid = view.querySelector(".rx-period-grid");
    assert.match(content(grid), /合成甲/);
    assert.doesNotMatch(content(grid), /合成乙/, "閉じている間の選択変更も開き直しで反映される");
    assert.equal(h.created().length + h.updated().length, 0, "開閉と同期だけでは書込がない");
  } finally {h.restore();}
}

module.exports = [
  whenPharmacy(collected("1821 checkPeriodViewOpensAndReturns", checkPeriodViewOpensAndReturns)),
  whenPharmacy(collected("2039 checkPeriodViewSyncsSelection", checkPeriodViewSyncsSelection)),
  whenPharmacy(collected("1722 編集・最終確認・履歴で時点ごとの期間、用法補足、組の薬数を照合する", checkDoseScheduleReview)),
  whenPharmacy(collected("1722 同じ時点の指示の間を埋めず、ほかの時点の服用を残す", checkDoseScheduleGaps)),
  whenPharmacy(collected("1722 暦日数の境界と起点不明を時点別に判定し、期間要確認の薬を重複して数えない", checkDosePeriodBounds)),
  whenPharmacy(collected("1722 記載された量と追加指示を比較し、複数薬の量を個々の薬に割り振らない", checkDoseInstructionQuantities)),
  whenPharmacy(collected("1722 指示の時点が一部だけ合う薬に共通の日量や全量を割り振らない", checkDosePartialScheduleQuantity)),
  whenPharmacy(collected("1722・1727 朝の矛盾と毎日の日数を時点表・包の内訳・日別で同じように扱う", checkDoseDayAgreement)),
  whenPharmacy(collected("1722・1727 1日1回を朝夕に割り当てず、入力・最終確認・履歴で時点の確認を促す", checkDoseCountScope)),
  whenPharmacy(collected("1722・1727 処方行で補うと逆転する期間は明記された側を保ち、朝夕の共通量を割り当てない", checkDoseInferredBounds)),
  whenPharmacy(collected("1722 未確認期間だけの別包と確定期間の末日を含む加工を区別する", checkDosePendingPacking)),
  whenPharmacy(collected("1722 開始日が不明な期間だけの別包と確定期間の初日を含む加工を区別する", checkDoseMissingStartPacking)),
  whenPharmacy(collected("1722 同じ理由の包外をまとめても行と追加指示の補足、指示番号、期間の警告を残す", checkDoseExcludedSource)),
  whenPharmacy(collected("1722・1727 終了日や両端が不明な期間は用量を保留し、別包を裏付ける期間にしない", checkDoseOpenBounds)),
  whenPharmacy(collected("1722 朝だけの指定日を保ち、夕しか服用しない薬の夕だけを別包にする", checkDoseCellSchedule)),
  whenPharmacy(collected("1722 一包化の内訳で該当する薬だけ日ごとの指示の確認を促す", checkDoseGroupSchedules)),
  whenPharmacy(collected("1722 処方全体の条件付き頓用では定期薬から元の指示と対象へ案内する", checkDoseConditionalScope)),
  whenPharmacy(collected("1722 指定日と間隔が矛盾するときは一包化の内訳でも同じ理由を示す", checkDoseHistoryIntervalConflict)),
  whenPharmacy(collected("1722 履歴で毎日の後に続く指定日・未確認の指示を同じ時点と対象だけに反映する", checkDoseHistoryCourses)),
  whenPharmacy(collected("1722 履歴で時点指定のない包を服用時点に合わせ、時点不明の薬は確認を促す", checkDoseHistoryGroupTimings)),
  whenPharmacy(collected("1722 朝だけの指定日で夕だけの薬を表から外さず、夕の包装を数える", checkDoseUnrelatedSchedule)),
  whenPharmacy(collected("1722 用法補足の一包化と粉砕を時点別の指示に置き換えない", checkDoseSupplements)),
  whenPharmacy(collected("1722 時点・薬・表示日で絞っても表外、別の時点の指示、服用期間を見失わない", checkDoseFilters)),
  whenPharmacy(collected("1722 全時点の変更、前回の指示、未取得を区別し、元の対象と期間を渡す", checkDoseSources)),
  whenPharmacy(collected("1722 選択を保ち、夕の追加指示を直した表を登録前と保存後に照合する", checkDoseFilterEditor)),
  whenPharmacy(collected("1722 入力と最終確認から同名の2薬の夕1薬だけを別包にし、加工・用量・履歴を保つ", checkDoseCellEdit)),
  whenPharmacy(collected("1722 時点指定のない一包化を分けるときに他薬の選択途中の時点を固定しない", checkDoseCellUnresolvedMember)),
  whenPharmacy(collected("1722 12時間毎の用法と回数が矛盾する薬の時点を別の薬の分割で固定しない",
    () => checkDoseCellUnresolvedMember(true))),
  whenPharmacy(collected("1722 組への指示・別日の包装・時点不明・混合・20組の上限で一部だけ反映しない", checkDoseCellGuards)),
  whenPharmacy(collected("1722 組の置換・薬の外し戻し・用法や患者の変更・終了日の遅着で古い夕包を反映しない", checkDoseCellStale)),
  ...require("../rx_schedule_view"),
  ...require("../rx_schedule_diff"),
  ...require("../rx_prn_view"),
  whenPharmacy(collected("1731 60薬目の夕の別包を修正して同じ時点に戻る", checkPackingReturn)),
  whenPharmacy(collected("1731 詳細欄を作り直した後も同じ指示を開き直せる", checkPackingReopenAfterRedraw)),
  whenPharmacy(collected("1731 時点の表と指示見出しから直した追加指示を再確認する", checkPackingReviewReturn)),
  whenPharmacy(collected("処方の見方を切り替えても元の内訳欄と選択した薬を区別する", () => checkEntryViewOrigin())),
  whenPharmacy(collected("他薬の混合・追加指示を未反映のまま元の行の内訳に戻る", async () => {
    for (const pending of ["mix", "processing"]) await checkEntryViewOrigin(pending);
  })),
  whenPharmacy(collected("患者情報を取り直した後の表示切替と工程間の移動では、更新前の入力位置だけを無効にする", async () => {
    for (const change of [null, {version: 3}, {allergies_digest: "b".repeat(64)}]) {
      for (const again of [false, true]) {
        for (const destination of ["view", "stage"]) await checkEntryViewAfterReturn(change, again, destination);
      }
    }
    for (const destination of ["open", "new", "reselect", "delayed"]) {
      await checkEntryViewAfterReturn({version: 3}, true, destination);
    }
  })),
  whenPharmacy(collected("照合中の処方順への自動復帰と、職員が選び直した欄を区別する", async () => {
    for (const change of [{version: 3}, {allergies_digest: "b".repeat(64)}]) {
      for (const destination of ["view", "stage"]) {
        await checkEntryViewAfterReturn(change, false, destination, "auto");
        await checkEntryViewAfterReturn(change, true, destination, "auto");
      }
    }
    for (const action of ["click", "input", "filled"]) {
      for (const destination of ["view", "stage"]) await checkEntryViewAfterReturn({version: 3}, false, destination, action);
    }
    await checkEntryViewAfterReturn({version: 3}, false, "new", "auto");
  })),
  whenPharmacy(collected("照合後に再び中断しても、無効になった自動復帰先を記録し直さない", async () => {
    for (const repeat of ["waiting", "done"]) {
      for (const change of [{version: 3}, {allergies_digest: "b".repeat(64)}]) {
        for (const destination of ["view", "dose", "stage"]) {
          await checkEntryViewAfterReturn(change, false, destination, "auto", repeat);
        }
      }
      for (const action of ["click", "input", "filled"]) {
        await checkEntryViewAfterReturn({version: 3}, false, "view", action, repeat);
      }
      await checkEntryViewAfterReturn(null, false, "view", "auto", repeat);
      await checkEntryViewAfterReturn({version: 3}, false, "new", "auto", repeat);
    }
  })),
  whenPharmacy(collected("空の処方では見方を切り替えず薬品名の入力を案内する", checkEmptyEntryView)),
  whenPharmacy(collected("1426 checkDoseTable", checkDoseTable)),
  whenPharmacy(collected("剤形が空のときは用法コードから服用時点を確定しない", checkBlankFormMasterTimings)),
  whenPharmacy(collected("調剤別と服用時点で同じ薬の剤・包・適用期間を混ぜない", checkScopedDoseViews)),
  whenPharmacy(collected("調剤の対象が欠けたら残りの薬に指示を移さない", checkUnresolvedDoseViews)),
  whenPharmacy(collected("1734 表示日を変えても適用範囲が同じ薬の詳細を開いたままにする", checkDoseDayRefresh)),
  whenPharmacy(collected("1876 変更件数が同じでも前回の版が違えば比較に戻る", checkSummaryEdition)),
  ...[12, 60].map(n => whenPharmacy(collected("1876 調剤の変更から訂正して戻る " + n, () => checkSummaryReturn(n)))),
  whenPharmacy(collected("編集中と保存済みの60薬・240指示を同じ薬に結び付ける", checkFullPrescriptionProjection)),
  whenPharmacy(collected("行の削除・取消・挿入・移動後も同じ薬に指示を結び付ける", checkProjectionAfterRowEdits)),
  whenPharmacy(collected("先頭の組の薬を外しても表示と登録で残りの組を取り違えない", checkProjectionAfterGroupMemberRemoval)),
  whenPharmacy(collected("指示の対象・明示日と編集世代を読み、版や患者をまたいで再利用しない", checkInstructionIndex)),
  whenPharmacy(collected("処方日を直した後の移動と履歴の指示の取得状態を確認する", checkRevisionAndHistory)),
  whenPharmacy(collected("保存剤番号の欠損を並び順や表示用の番号で補わない", checkLegacyRpNumbers)),
  whenPharmacy(collected("保存後に履歴が更新できなくても新しい表から正しい薬へ戻る", checkSavedProjection)),
  whenPharmacy(collected("服用期間を確定し履歴を更新できなくても表から入力に戻る", checkConfirmedProjection)),
  whenPharmacy(collected("剤分離・再結合と包の分割、混合解除を同じ版の元行から区別する", checkIndexAfterSplit)),
  whenPharmacy(collected("処方履歴の登録行から時点を照合して写す・作る", checkLegacyHistory)),
  whenPharmacy(collected("処方の詳細を待つ間の切替・照合・再読込", checkLegacyHistoryDelay)),
  whenPharmacy(collected("処方履歴を離れた後や職員交代後は古い詳細を使わない", checkHistoryDetailReturn)),
  whenPharmacy(collected("手帳の取消後は古い処方の詳細を写す操作に使わず、入力中の下書きは残す", checkHistoryBookHandoff)),
  whenPharmacy(collected("職員交代で処方の詳細を破棄しても編集中の下書きは残す", checkHistoryDraftOnSwitch)),
];
