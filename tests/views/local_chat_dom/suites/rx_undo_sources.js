"use strict";
// Prescription entry (pharmacy): totals, undo, Do sources, kind drafts and moves.
const assert = require("node:assert/strict");
const {Element, StubEvent, content, settle} = require("../runtime");
const {RX_TEST_AM, RX_TEST_MEALS, RX_TEST_PRN, RX_TEST_SKIN, rxOfficial, rxElectronicLine, rxFillLine,
  rxChecked, rxWorkspaceHarness, rxRps, rxPreviousRecord} = require("../rx_support");
const {collected, whenPharmacy} = require("../registry");

async function checkPrescriptionUndoAfterMove() {
  const h = rxWorkspaceHarness();
  try {
    for (const [field, value] of [["days", "21"], ["administration", "粉砕"]]) {
      const form = h.run("rxForm")(1, null, () => {});
      await settle();
      const grid = form.grid;
      const a = await rxFillLine(h, form, rxElectronicLine("合成錠A"));
      const rp = grid.rpOf(a), b = grid.insertRow(rp, a);
      await rxFillLine(h, form, rxElectronicLine("合成錠B", {drug_code: "690000002"}), b);
      h.type(form, "7", rp.inputs.days);
      grid.removeRow(a);
      h.type(form, value, rp.inputs[field]);
      grid.moveRow(b, null);
      assert.ok(!rp.isConnected);
      grid.undo();
      assert.equal(grid.rpOf(a).inputs.days.value, "7");
      assert.equal(grid.rpOf(a).inputs.administration.value, "");
      assert.equal(grid.rpOf(b).inputs[field].value, value);
      assert.ok(grid.undoBar.hidden);
    }
  } finally {h.restore();}
}

// Review (CodeRabbit, third pass) 2026-12-20: a total the screen filled (count × dose) follows the count of the rp its row is
// moved or joined into; the totals already in that rp stay.
async function checkPrescriptionAutoTotalFollowsRp() {
  const h = rxWorkspaceHarness();
  try {
    const make = (rp_no, times) => rxElectronicLine("合成錠" + rp_no, {rp_no, form: "2", times, drug_code: "69000000" + rp_no,
      amount: "0." + rp_no});
    const old = rxPreviousRecord({lines: [make(1, 2), make(2, 7), make(3, 4)], rp_numbers: [1, 2, 3], prep_groups: [], mixes: []});
    const form = h.run("rxForm")(1, old, () => {});
    await settle();
    const [rp1, rp2, rp3] = rxRps(form), [moved, staying, joined] = form.grid.rows();
    h.type(form, "3", rp1.inputs.times);
    form.grid.moveRow(moved, rp2);
    assert.ok(form.grid.rpOf(moved) === rp1, "a different count never silently replaces the drug's own count");
    assert.equal(moved.inputs.amount.value, "0.1");
    assert.equal(staying.inputs.amount.value, "0.2");
    h.type(form, "5", rp3.inputs.times);
    assert.equal(form.grid.joinPrevious(rp3), false);
    assert.equal(rp3.inputs.times.value, "5");
    h.type(form, "7", rp1.inputs.times);
    form.grid.moveRow(moved, rp2);
    assert.ok(form.grid.rpOf(moved) === rp2);
    h.type(form, "7", rp3.inputs.times);
    form.grid.joinPrevious(rp3);
    assert.ok(form.grid.rpOf(joined) === rp2);
    await form.onsubmit({preventDefault() {}});
    const lines = h.updated()[0][1].values.lines;
    assert.deepEqual(lines.map(line => [line.rp_no, line.dosage.amount, line.times]),
      [[1, "0.2", 7], [1, "0.1", 7], [1, "0.3", 7]]);
    for (const line of lines) assert.ok(!Object.hasOwn(line, "total_quantity"));
  } finally {h.restore();}
}

// Review (CodeRabbit, third pass) 2026-12-20: a daily amount the usage read filled leaves with the drug taken out, so the
// drug restored after the usage changed is read for the new usage, not saved with the old one.
async function checkPrescriptionUndoDropsFilledDaily() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    h.type(form, "2026-12-19", form.querySelector('[name="issued_on"]'));
    const row = await rxFillLine(h, form, rxElectronicLine("合成錠A"));
    const rp = form.grid.rps()[0];
    const next = form.grid.insertRow(rp, row);
    await rxFillLine(h, form, rxElectronicLine("合成錠B", {drug_code: "690000002", amount: "3"}), next);
    form.grid.removeRow(row);
    h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([RX_TEST_MEALS]);
    h.type(form, "毎食後", rp.inputs.usage);
    h.flush(); await settle();
    rp.querySelector(".rx-usage-choice").onclick();
    form.grid.undo();
    const previous = form.grid.rpOf(row);
    assert.ok(rp !== previous, "undo cannot attach a drug to its sibling's new instructions");
    assert.equal(previous.values().direction.code, RX_TEST_AM.code);
    assert.equal(row.inputs.amount.value, "1");
    assert.equal(rp.values().direction.code, RX_TEST_MEALS.code);
    assert.equal(next.inputs.amount.value, "3");
    await form.onsubmit({preventDefault() {}});
    const lines = h.created()[0][1].values.lines;
    assert.deepEqual(lines.map(line => [line.drug_name, line.dosage.amount, line.per_day]), [["合成錠B", "3", 3], ["合成錠A", "1", 1]]);
  } finally {h.restore();}
}

// Review (CodeRabbit, third pass) 2026-12-20: a total typed only part way (a number field reports it as empty) is a problem,
// not an empty total.
async function checkPrescriptionTotalBadInput() {
  const h = rxWorkspaceHarness();
  try {
    const old = rxPreviousRecord({lines: [rxElectronicLine("合成外用剤", {form: "3", unit: "mL", amount: "2"})],
      rp_numbers: [1], prep_groups: [], mixes: []});
    const form = h.run("rxForm")(1, old, () => {});
    await settle();
    const row = form.grid.rows()[0], rp = form.grid.rps()[0];
    const total = row.inputs.amount;
    h.type(form, "", total);
    h.type(form, "3", rp.inputs.days);
    assert.equal(total.value, "", "a day count cannot replace the recorded total");
    const found = h.run("rxProblems")(form).find(item => item.input === total);
    assert.ok(found);
    assert.match(found.text, /全量/);
    h.type(form, "3.", total);
    h.writes["pharmacy/prescription.preview"] = () => ({ok: false, data: {error: "invalid_fields", fields: ["lines.1.dosage.amount"]}});
    await form.onsubmit({preventDefault() {}});
    assert.equal(total.value, "3.");
    assert.equal(total.getAttribute("aria-invalid"), "true");
    assert.equal(h.updated().length, 0);
    assert.equal(h.reviews.length, 0);
    h.type(form, "3.1", total);
    h.type(form, "", row.inputs.unit);
    assert.ok(h.run("rxProblems")(form).some(issue => issue.input === row.inputs.unit));
    assert.ok(!row.dataset.masterUnit);
    row.amountCheck.onclick();
    h.type(form, "g", row.inputs.unit);
    assert.ok(row.amountCheck, "confirming an empty unit cannot approve a different unit");
    h.type(form, "mL", row.inputs.unit);
    assert.ok(!row.amountCheck, "restoring the recorded unit clears the warning");
    h.type(form, "g", row.inputs.unit);
    row.amountCheck.onclick();
    h.type(form, "mL", row.inputs.unit);
    assert.ok(row.amountCheck, "compare with the most recently confirmed unit");
    row.amountCheck.onclick();
    h.writes["pharmacy/prescription.preview"] = rxChecked;
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.updated()[0][1].values.lines[0].dosage.amount, "3.1");
  } finally {h.restore();}
}

// Review (CodeRabbit, third pass) 2026-12-20: 前回Do answered after the prescription was saved is not laid over the saved form.
async function checkPrescriptionDoAfterSave() {
  // The source list for 続けて…をDo can arrive after the new workspace was filled by hand.
  for (const pending of ["review", "saved"]) {
    const h = rxWorkspaceHarness();
    try {
      const previous = rxPreviousRecord();
      let release, decide;
      const page = {items: [previous], more: false, previous: [previous]};
      h.answers["hc/pharmacy/prescriptions"] = params => params.id ? page :
        new Promise(resolve => {release = () => resolve(page);});
      const form = h.run("rxForm")(1, null, () => {throw new Error("synthetic reload failure");}, {doFrom: previous});
      await settle();
      const drug = () => form.querySelector('[name="drug_name"]');
      await rxFillLine(h, form, rxElectronicLine("入力薬A"));
      h.type(form, "2026-12-19", form.querySelector('[name="issued_on"]'));
      if (pending === "review") h.review(() => new Promise(resolve => {decide = resolve;}));
      const registration = form.onsubmit({preventDefault() {}});
      await settle();
      const accept = decide;
      release();
      await settle();
      assert.equal(h.reviews.length, 1, "a delayed list must not start a second decision");
      assert.equal(h.reads.some(([kind, params]) => kind === "hc/pharmacy/prescriptions" && params.id), false);
      if (pending === "review") accept(true);
      await registration; await settle();
      assert.equal(h.created().length, 1);
      assert.match(content(form), /保存しました。画面を更新できませんでした/);
      assert.equal(drug().value, "入力薬A");
      h.review(() => true);
      h.type(form, "2026-12-20", form.querySelector('[name="issued_on"]'));
      await form.onsubmit({preventDefault() {}}); await settle();
      assert.equal(h.updated()[0][1].id, 50);
      assert.equal(h.updated()[0][1].values.lines[0].drug_name, "入力薬A");
      assert.deepEqual(h.updated()[0][1].values.lines, h.created()[0][1].values.lines);
    } finally {h.restore();}
  }

  const h = rxWorkspaceHarness();
  try {
    const previous = rxPreviousRecord();
    const source = {patient_id: 1, prescription_id: previous.prescription_id, version: previous.version, issued_on: previous.issued_on,
      institution: previous.institution, department: previous.department, prescription_kind: previous.prescription_kind};
    let release = null;
    h.answers["hc/pharmacy/prescriptions"] = params => !params.id ? {items: [previous], more: false, previous: [source]} :
      new Promise(resolve => {release = () => resolve({items: [previous], more: false, previous: [source]});});
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    await rxFillLine(h, form, rxElectronicLine("見本錠Z 10mg"));
    const reading = form.querySelector(".rx-do").onclick();
    await settle();
    assert.ok(release, "前回Do is reading");
    form.querySelector('[name="issued_on"]').value = "2026-12-19";
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.created().length, 1, "the prescription was saved while 前回Do read");
    release();
    await reading;
    await settle();
    assert.equal(rxRps(form).length, 1, "前回Do answered after the save copies nothing");
    assert.equal(form.querySelector('[name="drug_name"]').value, "見本錠Z 10mg", "the saved rows stay");
    assert.match(content(form), /前回Do を写していません/);
  } finally {h.restore();}
}

async function checkPrescriptionSavedSourceIdentity() {
  const h = rxWorkspaceHarness();
  try {
    const linked = rxPreviousRecord({prescription_id: 11, effective_source_id: 41, issued_on: "2026-12-18",
      institution: "合成B医院", department: "内科"});
    const unlinked = {...linked, prescription_id: 12, effective_source_id: null};
    const other = {...linked, prescription_id: 13, effective_source_id: 42, department: "外科"};
    // The new prescription predates the current latest. Its ID will not appear in the next list.
    for (const [institution, sourceId, effective, previous, expected] of [
      ["合成Ｂ医院", 41, 41, [linked, other], [13]],
      ["統合前の医院", 39, 41, [linked, other], [13]],
      ["合成B医院", 41, 41, [linked, unlinked, other], [12, 13]],
      ["合成B医院", 41, undefined, [unlinked, other], [12, 13]],
      ["合成Ｂ医院", 41, undefined, [linked, other], [13]],
    ]) {
      h.answers["hc/pharmacy/prescriptions"] = {items: previous, previous, more: false};
      h.writes["pharmacy/prescription.create"] = body => ({ok: true, data: {effective_source_id: effective,
        record: {...body.values, prescription_id: 50, version: 1, source_id: sourceId, rp_numbers: [1], entry_method: "manual"}}});
      let remaining;
      const form = h.run("rxForm")(1, null, (_, details) => {remaining = details.remaining;});
      await settle();
      await rxFillLine(h, form);
      for (const [name, value] of Object.entries({issued_on: "2026-12-15", institution, department: "内科"})) {
        h.type(form, value, form.querySelector(`[name="${name}"]`));
      }
      await form.onsubmit({preventDefault() {}});
      await settle();
      assert.deepEqual(Array.from(remaining, row => row.prescription_id), expected);
      assert.equal(form.querySelectorAll(".rx-do-next").length, expected.length);
    }
  } finally {h.restore();}
}

async function checkPrescriptionAllDoSources() {
  const h = rxWorkspaceHarness();
  try {
    const options = Array.from({length: 11}, (_, index) => rxPreviousRecord({prescription_id: index + 1,
      institution: "合成医院" + (index + 1), effective_source_id: index + 100}));
    h.answers["hc/pharmacy/prescriptions"] = params => ({items: params.id ? [options[params.id - 1]] : options, previous: options, more: false});
    const holder = new Element("div"), form = h.run("rxForm")(1, null, () => {});
    holder.append(form);
    await settle();
    await form.querySelector(".rx-do").onclick();
    const menu = form.querySelector(".rx-do-menu");
    assert.equal(menu.querySelectorAll(".rx-menu-item").length, 11);
    assert.equal(menu.querySelectorAll("kbd").length, 9);
    h.press(form, "ArrowUp");
    h.press(form, "Enter"); await settle();
    assert.equal(form.querySelector('[name="institution"]').value, "合成医院11");
    h.type(form, "2026-12-19", form.querySelector('[name="issued_on"]'));
    await form.onsubmit({preventDefault() {}}); await settle();
    const continued = form.querySelectorAll(".rx-do-next");
    assert.equal(h.created()[0][1].expected_previous_key, "source:110");
    assert.equal(h.created()[0][1].values.copied_from, 11);
    assert.equal(continued.length, 10);
    assert.equal(continued[2].closest("details"), null);
    const rest = continued[3].closest("details");
    assert.ok(rest && !rest.open);
    assert.match(content(rest), /ほかの処方元（7か所）/);
    rest.open = true;
    assert.ok(!continued[9].disabled);
    await continued[9].onclick(); await settle();
    assert.equal(holder.querySelector('[name="institution"]').value, "合成医院10");
  } finally {h.restore();}
}

// Review (second model) 2026-12-20: 前回Do asks before it replaces a heading typed by hand, even with no drug entered yet.
async function checkPrescriptionDoAsksForTypedHeading() {
  const h = rxWorkspaceHarness();
  try {
    const previous = rxPreviousRecord();
    const source = {patient_id: 1, prescription_id: previous.prescription_id, version: previous.version, issued_on: previous.issued_on,
      institution: previous.institution, department: previous.department, prescription_kind: previous.prescription_kind};
    h.answers["hc/pharmacy/prescriptions"] = {items: [previous], more: false, previous: [source]};
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    const institution = form.querySelector('[name="institution"]'), issued = form.querySelector('[name="issued_on"]');
    h.type(form, "合成の手入力の医院", institution);
    h.type(form, "2026-12-19", issued);
    h.review(() => false);
    const asked = h.reviews.length;
    await form.querySelector(".rx-do").onclick();
    await settle();
    assert.equal(h.reviews.length, asked + 1, "前回Do asks before replacing a heading typed by hand");
    assert.match(JSON.stringify(h.reviews.at(-1).description || ""), /医療機関/, "the question names the heading it replaces");
    assert.equal(institution.value, "合成の手入力の医院", "declined, the typed heading stays");
    assert.equal(issued.value, "2026-12-19");
    assert.equal(form.grid.rows()[0].inputs.drug_code.value, "");
    // Nothing typed: 前回Do copies at once, as before.
    h.review(options => options.collect ? options.collect() : true);
    const fresh = h.run("rxForm")(1, null, () => {});
    await settle();
    const before = h.reviews.length;
    await fresh.querySelector(".rx-do").onclick();
    await settle();
    assert.equal(h.reviews.length, before, "an empty form is filled without a question");
    assert.equal(fresh.querySelector('[name="institution"]').value, "合成クリニック");
    assert.equal(fresh.grid.rows()[0].inputs.drug_code.value, previous.lines[0].drug_code);
  } finally {h.restore();}
}

// Review (CodeRabbit, third pass) 2026-12-20: each saved line keeps how its usage was read when the prescription is saved as
// it was opened; a row moved into another rp takes that rp's read, since the breakdown it describes is the rp's.
async function checkPrescriptionRowReadKept() {
  const h = rxWorkspaceHarness();
  try {
    const shared = {entry: RX_TEST_MEALS, days: 14, started_on: "2026-12-01", ended_on: "2026-12-14"};
    const lines = [rxElectronicLine("見本錠A 5mg", {...shared, amount: "3", single: "1"}),
      rxElectronicLine("見本錠B 10mg", {...shared, amount: "4", portions: ["1", "2", "1"], drug_code: "690000002"})];
    const old = rxPreviousRecord({lines, rp_numbers: [1, 1], prep_groups: [], mixes: []});
    for (const move of [false, true]) {
      const form = h.run("rxForm")(1, old, () => {});
      await settle();
      if (move) form.grid.moveRow(form.grid.rows()[1], null);
      const before = h.updated().length;
      await form.onsubmit({preventDefault() {}});
      await settle();
      const sent = h.updated()[before][1].values.lines;
      assert.deepEqual(sent.map(line => line.rp_no), move ? [1, 2] : [1, 1]);
      assert.deepEqual(sent.map(line => [line.drug_code, line.dosage, line.direction]),
        lines.map(line => [line.drug_code, line.dosage, line.direction]));
    }
  } finally {h.restore();}
}

async function checkPrescriptionMoveKeepsBreakdown() {
  const h = rxWorkspaceHarness();
  try {
    const open = (separate = false, prn = false) => {
      const lines = [1, 2].map(i => rxElectronicLine("合成薬" + i, {rp_no: separate ? i : 1, form: prn ? "2" : "1",
        timings: prn ? [] : ["morning"], interval_days: prn ? null : 2}));
      return h.run("rxForm")(1, rxPreviousRecord({lines, rp_numbers: lines.map(line => line.rp_no),
        prep_groups: [], mixes: []}), () => {});
    };
    for (const split of [true, false]) {
      const form = open(), grid = form.grid, rp = grid.rps()[0], row = grid.rows()[1];
      const morning = rp.querySelector('[name="timing-morning"]');
      morning.checked = false;
      morning.dispatchEvent(new StubEvent("input", {bubbles: true}));
      h.type(form, "", rp.inputs.per_day);
      h.type(form, "", rp.inputs.interval_days);
      if (split) grid.split(row); else grid.moveRow(row, null);
      const before = h.updated().length;
      await settle();
      await form.onsubmit({preventDefault() {}});
      await settle();
      const lines = h.updated()[before][1].values.lines;
      assert.deepEqual(lines.map(line => [line.rp_no, line.timings, line.per_day, line.interval_days]),
        [[1, [], null, null], [2, [], null, null]], "the split preserves a deliberately cleared breakdown");
    }

    for (const [action, times] of [["move", ""], ["split", "4"], ["undo", ""]]) {
      const form = open(), grid = form.grid, row = grid.rows()[1], rp = grid.rps()[0];
      h.type(form, "2", rp.inputs.form);
      if (times) h.type(form, times, rp.inputs.times);
      if (action === "undo") {
        grid.removeRow(row);
        h.type(form, "1", rp.inputs.form);
        grid.undo();
      } else if (action === "split") grid.split(row);
      else grid.moveRow(row, null);
      const moved = grid.rpOf(row);
      assert.ok(moved !== rp);
      assert.equal(moved.inputs.form.value, "2");
      assert.equal(moved.inputs.days.value, "7", "a draft day count stays visible until the user clears it");
      assert.equal(moved.inputs.times.value, times, "changing to PRN cannot convert days into doses");
    }

    for (const [key, value] of [["times", "8"], ["started_on", "2026-12-23"]]) {
      const form = open(true, true), grid = form.grid, [target, source] = grid.rps(), row = grid.rows()[1];
      h.type(form, value, source.inputs[key]);
      const snapshot = JSON.stringify(grid.collect());
      assert.equal(grid.joinPrevious(source), false);
      grid.moveRow(row, target);
      assert.ok(grid.rpOf(row) === source);
      assert.equal(JSON.stringify(grid.collect()), snapshot, "two PRN groups cannot silently share a differing " + key);
    }

    for (const [op, key] of [["new", "days"], ["move", "started_on"], ["join", "times"],
      ["join", "ended_on"], ["move", "per_day"], ["new", "interval_days"]]) {
      const form = open(true, key === "times"), grid = form.grid, [target, source] = grid.rps();
      const row = grid.rows()[1], input = source.inputs[key];
      const previous = input.value;
      input.validity = {valid: false, badInput: true};
      h.type(form, "", input);
      const move = () => op === "join" ? grid.joinPrevious(source) : grid.moveRow(row, op === "new" ? null : target);
      move();
      assert.ok(grid.rpOf(row) === source, op + " cannot discard a partially typed " + key);
      assert.ok(content(form).includes(input.getAttribute("aria-label") + "を最後まで"));
      if (source.detail.contains(input)) assert.equal(source.detail.hidden, false);
      input.validity = {valid: true, badInput: false};
      h.type(form, previous, input);
      move();
      assert.ok(grid.rpOf(row) !== source, "correcting the incomplete field allows the operation");
    }
  } finally {h.restore();}
}

async function checkPrescriptionSplitInstructions() {
  const h = rxWorkspaceHarness();
  try {
    const entry = {code: "3071000000000021", name: "１日１回　静脈注射　点滴／医療機関・医療従事者", forms: ["5", "6", "9"], per_day: 1, site: 1};
    const shared = {form: "5", entry, unit: "mL", route: "intravenous", administration: "合成指示"};
    const first = rxElectronicLine("合成注射A", {...shared, amount: "10"});
    const second = rxElectronicLine("合成注射B", {...shared, drug_code: "690000002", amount: "15"});
    const source = lines => rxPreviousRecord({lines, rp_numbers: lines.map(line => line.rp_no), prep_groups: [], mixes: []});
    // As the real read does: a verified usage keeps its forms (#1726). Pass {} for an unverified one.
    const open = async (lines, direction_masters = {[entry.code]: entry}) => {
      const form = h.run("rxForm")(1, {...source(lines), direction_masters}, () => {});
      await settle();
      return form;
    };
    const save = async form => {await form.onsubmit({preventDefault() {}}); await settle();};
    for (const action of ["split", "move", "remove", "copy"]) {
      const copied = action === "copy";
      if (copied) {
        const record = source([first, second]);
        h.answers["hc/pharmacy/prescriptions"] = {items: [record], previous: [record], more: false};
      }
      const form = copied ? h.run("rxForm")(1, null, () => {}) : await open([first, second]);
      if (copied) {
        await settle(); await form.querySelector(".rx-do").onclick(); await settle();
        h.type(form, "2026-12-12", form.querySelector('[name="issued_on"]'));
      }
      const [a, b] = form.grid.rows();
      if (action === "remove") form.grid.removeRow(a);
      else if (action === "move") form.grid.moveRow(b, null);
      else form.grid.split(b);
      const posts = copied ? h.created : h.updated, before = posts().length;
      await save(form);
      const line = posts()[before][1].values.lines.at(-1);
      assert.equal(line.rp_no, action === "remove" ? 1 : 2);
      for (const key of ["drug_name", "drug_code", "line_kind", "kind_source", "usage", "route", "administration", "dosage", "direction"]) {
        assert.deepEqual(line[key], second[key], action + " " + key);
      }
    }
    const tablet = rxElectronicLine("合成錠C", {drug_code: "690000003"});
    for (const [a, b] of [[first, tablet], [tablet, first], [first, {...second, route: "central_venous"}],
      [first, {...second, administration: "別の指示"}]]) {
      const form = await open([a, {...b, rp_no: 2}]);
      const before = JSON.stringify(form.grid.collect());
      form.grid.joinPrevious(form.grid.rps()[1]);
      assert.equal(JSON.stringify(form.grid.collect()), before);
      assert.match(content(form), /剤形が異なります|投与経路や投与方法が異なります/);
      form.grid.moveRow(form.grid.rows()[1], form.grid.rps()[0]);
      assert.equal(JSON.stringify(form.grid.collect()), before);
    }
    const compatible = await open([first, {...second, rp_no: 2}]);
    compatible.grid.joinPrevious(compatible.grid.rps()[1]);
    assert.equal(compatible.grid.rps().length, 1);
    assert.equal(compatible.grid.collect().lines[1].dosage.amount, "15");
    // Without the current master, reverting the form can restore the amount, but not select a usage.
    const unverified = await open([first], {}), oldRp = unverified.grid.rps()[0];
    const priorUpdates = h.updated().length;
    h.type(unverified, "1", oldRp.inputs.form);
    h.type(unverified, "5", oldRp.inputs.form);
    assert.equal(oldRp.inputs.usage.value, first.usage);
    assert.equal(oldRp.values().direction.code, "");
    assert.equal(oldRp.checkInstructions(), null);
    assert.ok(!unverified.grid.rows()[0].amountCheck);
    await save(unverified);
    assert.equal(h.updated().length, priorUpdates);
    assert.ok(h.run("rxProblems")(unverified).some(issue => issue.input === oldRp.inputs.usage));
    // The exact same usage, when verified against the current master, survives the round trip.
    const edit = await open([first]);
    const rpEdit = edit.grid.rps()[0], rowEdit = edit.grid.rows()[0];
    const kind = rpEdit.inputs.form;
    h.type(edit, "1", kind);
    const before = h.updated().length;
    await save(edit);
    assert.equal(h.updated().length, before);
    assert.equal(rpEdit.inputs.route.value, "intravenous");
    assert.equal(rpEdit.inputs.administration.value, "合成指示");
    assert.equal(rowEdit.inputs.amount.value, "10");
    assert.ok(h.run("rxProblems")(edit).some(issue => issue.input === rpEdit.inputs.route));
    h.type(edit, "5", kind);
    assert.ok(!rowEdit.amountCheck, "restoring the original form and amount cancels the basis check");
    assert.equal(rpEdit.checkInstructions(), null);
    assert.equal(rpEdit.values().direction.code, entry.code);
    await save(edit);
    assert.equal(h.reviews.at(-1).accept, "変更を保存");
    const restored = h.updated()[before][1].values.lines[0];
    assert.equal(restored.route, first.route);
    assert.equal(restored.administration, first.administration);
    assert.deepEqual(restored.dosage, first.dosage);
    const correction = await open([first]), controls = correction.grid.rps()[0].inputs;
    h.type(correction, "", controls.route);
    h.type(correction, "", controls.administration);
    await rxFillLine(h, correction, tablet);
    correction.grid.rows()[0].amountCheck.onclick();
    h.review(() => false);
    await save(correction);
    assert.equal(h.updated().length, before + 1);
    assert.equal(h.reviews.at(-1).accept, "項目を外して保存");
    assert.match(JSON.stringify(h.reviews.at(-1).fields), /合成注射A.*静脈.*合成指示.*注射 → 内服/);
    h.review(review => review.collect());
    await save(correction);
    const changed = h.updated()[before + 1][1].values.lines[0];
    assert.equal(changed.route, "");
    assert.equal(changed.administration, "");
    assert.deepEqual(changed.dosage, tablet.dosage);
    // A shortcut finds the official PRN candidate. Only a deliberate selection changes the usage.
    h.answers["hc/pharmacy/drug-search"] = ({q}) => ({status: "active", more: 0, items: [{name: q,
      code: q.endsWith("A") ? "610000001" : "610000002", code_system: "mhlw_medicine", unit: "錠", form_code: "1", adopted: true}]});
    h.answers["hc/pharmacy/usage-candidates"] = ({q}) => q === "17" ?
      rxOfficial([], [{preset_id: 17, number: 17, text: "疼痛時"}]) : rxOfficial([RX_TEST_PRN]);
    const fresh = h.run("rxForm")(1, null, () => {});
    await settle();
    h.type(fresh, "2026-12-20", fresh.querySelector('[name="issued_on"]'));
    const rp = fresh.grid.rps()[0];
    for (const label of ["A", "B"]) {
      const row = label === "A" ? fresh.grid.rows()[0] : fresh.grid.insertRow(rp);
      row.inputs.drug_name.focus();
      h.type(fresh, "合成薬" + label);
      h.flush(); await settle();
      h.press(fresh, "ArrowDown"); h.press(fresh, "Enter"); await settle();
      h.type(fresh, "1", row.inputs.amount);
      h.type(fresh, "1", row.inputs.potency);
      assert.equal(row.inputs.unit.value, "錠");
    }
    h.type(fresh, "2", rp.inputs.form);
    rp.inputs.usage.focus();
    h.type(fresh, "17"); h.press(fresh, "Enter"); await settle();
    assert.equal(rp.inputs.usage.value, "疼痛時");
    assert.equal(rp.values().direction.code, "");
    rp.querySelector(".rx-usage-choice").onclick();
    h.type(fresh, "10", rp.inputs.times);
    fresh.grid.split(fresh.grid.rows()[1]);
    await save(fresh);
    const split = h.created().at(-1)[1].values.lines[1];
    assert.equal(split.line_kind, "prn");
    assert.equal(split.times, 10);
    assert.equal(split.direction.code, RX_TEST_PRN.code);
    assert.equal(split.dosage.amount, "1");
    assert.equal(split.dosage.unit, "錠");
    assert.ok(!Object.hasOwn(split, "total_quantity"));
  } finally {h.restore();}
}

async function checkPrescriptionEmptySharedFields() {
  const h = rxWorkspaceHarness();
  try {
    for (const record of [null, rxPreviousRecord({period_confirmed_at: null})]) {
      const form = h.run("rxForm")(1, record, () => {});
      await settle();
      const grid = form.grid;
      form.querySelector('[name="issued_on"]').value = "2026-12-19";
      if (!record) await rxFillLine(h, form, rxElectronicLine("合成薬A"));
      const first = grid.rps()[0], extra = grid.insertRow(first);
      const name = grid.pendingRow().inputs.drug_name;
      h.type(form, "合成薬B", name);
      const rp = grid.rpOf(name.closest(".rx-drug")), row = grid.rowsOf(rp)[0];
      assert.ok(!grid.needsName(grid.insertRow(rp)));
      h.type(form, "2026-12-20", form.querySelector('[name="start_all"]'));
      h.type(form, "", name);
      assert.ok(rp.startFromBand && !grid.needsName(row), "a start from the band alone leaves the rp spare");
      assert.ok(!grid.needsName(extra), "an extra row shares the other drug's instructions");
      for (const [key, value] of [["form", "5"], ["form_name", "合成"], ["usage", "合成用法"], ["days", "7"], ["times", "3"], ["per_day", "2"],
        ["interval_days", "2"], ["ended_on", "2026-12-24"], ["route", "intravenous"], ["administration", "合成指示"]]) {
        rp.inputs[key].value = value;
        assert.ok(grid.needsName(row), key);
        rp.inputs[key].value = "";
      }
      const slot = rp.querySelector('[name="timing-morning"]');
      slot.checked = true;
      assert.ok(grid.needsName(row));
      slot.checked = false;
      h.type(form, "2026-12-21", rp.inputs.started_on);
      assert.ok(grid.needsName(row), "a typed start now belongs to the rp");
      const entry = {code: "3071000000000021", name: "１日１回　静脈注射　点滴／医療機関・医療従事者", forms: ["5", "6", "9"], per_day: 1, site: 1};
      h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([entry]);
      await rxFillLine(h, form, rxElectronicLine("合成薬B", {form: "5", entry, unit: "mL"}), row);
      h.type(form, "intravenous", rp.inputs.route);
      h.type(form, "合成薬B", name);
      h.type(form, "合成指示", rp.inputs.administration);
      h.type(form, "", name);
      assert.ok(!grid.needsName(grid.rowsOf(rp)[1]), "only one drug name is required per set of shared fields");
      const count = h.reviews.length;
      await form.onsubmit({preventDefault() {}});
      assert.equal(h.reviews.length, count);
      assert.ok(h.run("rxProblems")(form).some(issue => issue.input === name));
      h.type(form, "合成薬B", name);
      h.type(form, "mhlw_medicine", row.inputs.code_system);
      h.type(form, "690000001", row.inputs.drug_code);
      row.amountCheck.onclick();
      assert.ok(!grid.needsName(row));
      const saved = grid.collect().lines.at(-1);
      assert.equal(saved.route, "intravenous");
      assert.equal(saved.administration, "合成指示");
      assert.equal(saved.started_on, "2026-12-21");
      await form.onsubmit({preventDefault() {}});
      assert.equal(h.reviews.length, count + 1);
    }
  } finally {h.restore();}
}

async function checkPrescriptionKindDrafts() {
  const h = rxWorkspaceHarness();
  try {
    const open = async (record = null) => {
      const form = h.run("rxForm")(1, record, () => {});
      await settle();
      form.querySelector('[name="issued_on"]').value = "2026-12-19";
      return form;
    };
    const pick = async (form, key) => {
      const row = form.grid.rows()[0];
      const code = "62000000" + key;
      h.answers["hc/pharmacy/drug-search"] = {status: "active", more: 0, items: [{name: "合成薬" + key, code,
        code_system: "mhlw_medicine", form_code: key, unit: {1: "錠", 4: "管", 6: "g"}[key]}]};
      row.inputs.drug_name.focus();
      h.type(form, "候補" + key);
      h.flush();
      await settle();
      h.press(form, "ArrowDown");
      h.press(form, "Enter");
      assert.equal(row.dataset.code, code);
      return row;
    };
    const submit = async form => {
      const count = h.reviews.length;
      await form.onsubmit({preventDefault() {}});
      await settle();
      assert.equal(h.reviews.length, count + 1);
      return h.reviews.at(-1);
    };
    for (const record of [null, rxPreviousRecord({period_confirmed_at: null})]) {
      const form = await open(record), rp = form.grid.rps()[0];
      if (!record) {
        const row = await pick(form, "1");
        assert.equal(rp.inputs.form.value, "", "the product is not a prescription form");
        await rxFillLine(h, form, rxElectronicLine("合成薬1", {drug_code: "620000001"}), row);
      }
      const added = form.grid.insertRow(rp);
      h.type(form, "合成仮入力", added.inputs.drug_name);
      assert.equal(rp.kind, "regular");
      h.type(form, "　", added.inputs.drug_name);
      assert.equal(rp.kind, "regular");
      await submit(form);
      const [line] = (record ? h.updated() : h.created()).at(-1)[1].values.lines;
      assert.equal(line.line_kind, "regular");
      assert.equal(line.kind_source, "manual");
      assert.equal(line.direction.code, RX_TEST_AM.code);
    }
    h.review(() => false);
    for (const code of ["6", "4"]) {
      const form = await open(), row = await pick(form, code), rp = form.grid.rps()[0];
      const entry = code === "4" ? {code: "3071000000000021", name: "１日１回　静脈注射　点滴／医療機関・医療従事者", forms: ["5", "6", "9"], per_day: 1, site: 1} : RX_TEST_SKIN;
      const line = rxElectronicLine("合成薬" + code, {form: code === "4" ? "5" : "3", entry,
        drug_code: "62000000" + code, amount: "12", unit: code === "4" ? "管" : "g"});
      h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([entry]);
      await rxFillLine(h, form, line);
      if (code === "4") {
        h.type(form, "intravenous", rp.inputs.route);
        h.type(form, "合成指示", rp.inputs.administration);
      } else h.type(form, "合成部位", rp.directions.supplements.fields[0].input);
      const before = h.reviews.length;
      await pick(form, "1");
      assert.equal(rp.inputs.form.value, line.direction.form);
      assert.deepEqual(JSON.parse(JSON.stringify(form.grid.collect().lines[0].dosage)), line.dosage);
      assert.ok(row.amountCheck);
      await form.onsubmit({preventDefault() {}});
      assert.equal(h.reviews.length, before, "the replacement must be checked first");
      await pick(form, code);
      row.amountCheck.onclick();
      assert.equal((await submit(form)).accept, "処方を登録");
      const kept = form.grid.collect().lines[0];
      assert.equal(kept.dosage.amount, "12");
      if (code === "4") {
        assert.equal(kept.route, "intravenous");
        assert.equal(kept.administration, "合成指示");
      }
    }
    const countForm = await open(), rp = countForm.grid.rps()[0];
    h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([RX_TEST_AM, RX_TEST_PRN]);
    const row = await rxFillLine(h, countForm, rxElectronicLine("合成薬", {days: 3}));
    await rxFillLine(h, countForm, rxElectronicLine("合成薬", {form: "2", times: 4}));
    row.amountCheck.onclick();
    assert.ok(h.run("rxProblems")(countForm).some(issue => issue.input === rp.inputs.days));
    assert.equal(rp.inputs.days.value, "3");
    h.type(countForm, "", rp.inputs.days);
    h.type(countForm, "", rp.inputs.per_day);
    await submit(countForm);
    assert.equal(countForm.grid.collect().lines[0].times, 4);
    await rxFillLine(h, countForm, rxElectronicLine("合成薬", {days: 3}));
    row.amountCheck.onclick();
    assert.ok(h.run("rxProblems")(countForm).some(issue => issue.input === rp.inputs.times));
    assert.equal(rp.inputs.times.value, "4");
    h.type(countForm, "", rp.inputs.times);
    await submit(countForm);
    const final = countForm.grid.collect().lines[0];
    assert.equal(final.days, 3);
    assert.equal(final.times, null);
    assert.equal(final.dosage.amount, "1");
  } finally {h.restore();}
}

// Review (CodeRabbit, third pass) 2026-12-20: an rp whose drugs of two forms left its kind undecided decides it again, in
// what is saved too, once a drug leaves it: taken out, moved to another or a new rp, split off; joined, it is undecided again.
async function checkPrescriptionKindFollowsDrugMoves() {
  const h = rxWorkspaceHarness();
  try {
    h.answers["hc/pharmacy/drug-search"] = params => ({status: "active", more: 0, items: [String(params.q).startsWith("見本軟膏") ?
      {name: "見本軟膏S 1%", code: "690000002", code_system: "mhlw_medicine", unit: "g", form_code: "6", adopted: true, recent: false, generic: null} :
      {name: "見本錠K 5mg", code: "690000001", code_system: "mhlw_medicine", unit: "錠", form_code: "1", adopted: true, recent: false, generic: null}]});
    const mixed = async () => {
      const form = h.run("rxForm")(1, null, () => {});
      await settle();
      const rp = rxRps(form)[0];
      const pick = async (input, word) => {
        input.focus();
        h.type(form, word);
        h.flush();
        await settle();
        h.press(form, "ArrowDown");
        h.press(form, "Enter");
        await settle();
      };
      const tablet = rp.querySelector(".rx-drug");
      await pick(tablet.inputs.drug_name, "見本錠");
      assert.equal(rp.inputs.form.value, "");
      await rxFillLine(h, form, rxElectronicLine("見本錠K 5mg"), tablet);
      const ointment = form.grid.insertRow(rp, tablet);
      await pick(ointment.inputs.drug_name, "見本軟膏");
      assert.equal(ointment.inputs.drug_name.value, "見本軟膏S 1%");
      assert.equal(rp.kind, "regular", "a second product cannot change the selected form");
      assert.equal(ointment.inputs.unit.value, "g");
      h.type(form, "12", ointment.inputs.amount);
      h.type(form, "1", ointment.inputs.potency);
      form.querySelector('[name="issued_on"]').value = "2026-12-19";
      return {form, rp, tablet, ointment};
    };
    for (const action of ["remove", "move", "split"]) {
      const {form, rp, ointment} = await mixed();
      if (action === "remove") form.grid.removeRow(ointment);
      else if (action === "move") form.grid.moveRow(ointment, null);
      else form.grid.split(ointment);
      assert.equal(rp.kind, "regular");
      if (action !== "remove") {
        const next = form.grid.rpOf(ointment);
        assert.ok(next !== rp);
        assert.equal(next.inputs.form.value, "1", "the original explicit instructions follow the row");
        assert.equal(next.values().direction.code, RX_TEST_AM.code);
        h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([RX_TEST_SKIN]);
        h.type(form, "", next.inputs.per_day);
        h.type(form, "", next.inputs.days);
        await rxFillLine(h, form, rxElectronicLine("見本軟膏S 1%", {form: "3", drug_code: "690000002", amount: "12", unit: "g"}), ointment);
        h.type(form, "合成部位", next.directions.supplements.fields[0].input);
        ointment.amountCheck.onclick();
        h.answers["hc/pharmacy/usage-candidates"] = rxOfficial();
        assert.equal(form.grid.joinPrevious(next), false);
        assert.equal(rxRps(form).length, 2);
        assert.equal(next.kind, "topical");
      }
      const before = h.created().length;
      await form.onsubmit({preventDefault() {}});
      await settle();
      const lines = h.created()[before][1].values.lines;
      const expected = [["regular", "1", "690000001", "1", "錠"]];
      if (action !== "remove") expected.push(["topical", "3", "690000002", "12", "g"]);
      assert.deepEqual(lines.map(line => [line.line_kind, line.direction.form, line.drug_code, line.dosage.amount, line.dosage.unit]), expected);
    }
  } finally {h.restore();}
}

module.exports = [
  whenPharmacy(collected("1084-2 checkPrescriptionAutoTotalFollowsRp", checkPrescriptionAutoTotalFollowsRp)),
  whenPharmacy(collected("checkPrescriptionUndoAfterMove", checkPrescriptionUndoAfterMove)),
  whenPharmacy(collected("1084-2 checkPrescriptionUndoDropsFilledDaily", checkPrescriptionUndoDropsFilledDaily)),
  whenPharmacy(collected("1084-2 checkPrescriptionTotalBadInput", checkPrescriptionTotalBadInput)),
  whenPharmacy(collected("1084-2 checkPrescriptionDoAfterSave", checkPrescriptionDoAfterSave)),
  whenPharmacy(collected("1084-2 checkPrescriptionDoAsksForTypedHeading", checkPrescriptionDoAsksForTypedHeading)),
  whenPharmacy(collected("1084-2 checkPrescriptionSavedSourceIdentity", checkPrescriptionSavedSourceIdentity)),
  whenPharmacy(collected("1084-2 checkPrescriptionAllDoSources", checkPrescriptionAllDoSources)),
  whenPharmacy(collected("1084-2 checkPrescriptionRowReadKept", checkPrescriptionRowReadKept)),
  whenPharmacy(collected("1084-2 checkPrescriptionEmptySharedFields", checkPrescriptionEmptySharedFields)),
  whenPharmacy(collected("1084-2 checkPrescriptionKindDrafts", checkPrescriptionKindDrafts)),
  whenPharmacy(collected("1084-2 checkPrescriptionKindFollowsDrugMoves", checkPrescriptionKindFollowsDrugMoves)),
  whenPharmacy(collected("1084-2 checkPrescriptionMoveKeepsBreakdown", checkPrescriptionMoveKeepsBreakdown)),
  whenPharmacy(collected("1084-2 checkPrescriptionSplitInstructions", checkPrescriptionSplitInstructions)),
];
