"use strict";
const assert = require("node:assert/strict");
const {StubEvent, button, content, document, findAll, settle} = require("../runtime");
const {rxWorkspaceHarness, rxPreviousRecord, rxElectronicLine, rxChecked, rxReviewLinks, RX_TEST_AM, RX_TEST_MEALS} = require("../rx_support");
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

async function checkPackingReturn() {
  const h = rxWorkspaceHarness(), record = packingRecord(60);
  const form = h.run("rxForm")(1, record, () => assert.fail("inspection cannot save"));
  document.body.append(form);
  try {
    await settle();
    const grid = form.grid, body = form.querySelector(".rx-view-body");
    const evening = () => body.querySelectorAll("button").find(b => /60行目.*夕.*追加指示2.*包装を修正/.test(b.getAttribute("aria-label")));
    form.querySelector('[data-rx-view="dose"]').click();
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

module.exports = [
  ...require("../rx_prn_view"),
  whenPharmacy(collected("1731 60薬目の夕の別包を修正して同じ時点に戻る", checkPackingReturn)),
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
