"use strict";
// Prescription entry (pharmacy): incomplete rows, shared periods, row edits, reads and daily amounts.
const assert = require("node:assert/strict");
const {document, sandbox, content, find, findAll, button, pharmacyLoaded, settle} = require("../runtime");
const {RX_TEST_AM, RX_TEST_MEALS, RX_TEST_PRN, RX_TEST_SKIN, rxOfficial, rxElectronicLine, rxFillLine,
  rxChecked, rxWorkspaceHarness, rxRps, rxPreviousRecord} = require("../rx_support");
const {collected, whenPharmacy} = require("../registry");

async function checkPrescriptionSharedPeriods() {
  const h = rxWorkspaceHarness();
  try {
    const original = sandbox.api, requests = [];
    sandbox.api = (kind, params, options) => kind !== "hc/pharmacy/period-end" ? original(kind, params, options) :
      new Promise((resolve, reject) => requests.push({params, signal: options.signal, resolve, reject}));
    const open = size => {
      const lines = Array.from({length: size}, (_, i) => rxElectronicLine("合成薬" + i, {rp_no: i + 1}));
      return h.run("rxForm")(1, rxPreviousRecord({lines, rp_numbers: lines.map(line => line.rp_no),
        prep_groups: [], mixes: [], period_confirmed_at: null}), () => {});
    };
    const band = (form, date = "2026-12-01") => h.type(form, date, form.querySelector('[name="start_all"]'));
    const form = open(60), bodies = form.grid.rps();
    await settle();
    const collect = form.grid.collect;
    let scans = 0;
    form.grid.collect = (...args) => {scans++; return collect(...args);};
    band(form);
    bodies[0].refreshPeriod(true);
    assert.equal(requests.length, 1, "one calculation for all 60 matching periods");
    h.flush(); await settle();
    scans = 0;
    requests.shift().resolve({ended_on: "2026-12-07"});
    await Promise.all(bodies.map(rp => rp.settleReads()));
    assert.ok(bodies.every(rp => rp.inputs.ended_on.value === "2026-12-07"));
    assert.ok(scans <= 1, "at most one whole-form comparison for a batch of calculated ends");

    h.flush(); await settle();
    const preview = h.posts.filter(([path]) => path.endsWith("prescription.preview")).at(-1);
    assert.ok(preview[1].values.lines.every(line => line.ended_on === "2026-12-07"));

    const edit = open(4), [first, second, third, fourth] = edit.grid.rps();
    band(edit);
    h.type(edit, "2026-12-31", first.inputs.ended_on);
    h.type(edit, "14", second.inputs.days);
    edit.grid.removeRow(edit.grid.rows()[3]);
    assert.equal(requests.length, 2);
    assert.equal(requests[0].signal.aborted, false, "the third rp still needs the shared answer");
    await settle();
    const saving = edit.onsubmit({preventDefault() {}});
    requests.shift().resolve({ended_on: "2026-12-07"});
    await settle();
    assert.equal(third.inputs.ended_on.value, "2026-12-07");
    assert.equal(fourth.inputs.ended_on.value, "");
    assert.equal(h.updated().length, 0, "wait for the changed day count too");
    requests.shift().resolve({ended_on: "2026-12-14"});
    await saving;
    assert.deepEqual(h.updated()[0][1].values.lines.map(line => line.ended_on), ["2026-12-31", "2026-12-14", "2026-12-07"]);

    const late = open(2), pair = late.grid.rps();
    band(late);
    const obsolete = requests.shift();
    h.type(late, "", pair[0].inputs.days);
    assert.equal(obsolete.signal.aborted, false);
    h.type(late, "", pair[1].inputs.started_on);
    assert.equal(obsolete.signal.aborted, true, "cancel after the last interested rp leaves");
    h.type(late, "7", pair[0].inputs.days);
    h.type(late, "2026-12-01", pair[1].inputs.started_on);
    obsolete.resolve({ended_on: "2026-12-07"});
    await settle();
    assert.ok(pair.every(rp => !rp.inputs.ended_on.value));
    assert.equal(requests.length, 1);
    requests.shift().reject(new Error("offline"));
    await Promise.all(pair.map(rp => rp.settleReads()));
    assert.ok(pair.every(rp => rp.periodWarning.textContent.includes("計算できません")));
    pair.forEach(rp => rp.refreshPeriod());
    assert.equal(requests.length, 1, "a failed read can be retried");
    requests.shift().resolve({ended_on: "2026-12-07"});
    await Promise.all(pair.map(rp => rp.settleReads()));
    assert.ok(pair.every(rp => rp.inputs.ended_on.value === "2026-12-07" && !rp.periodWarning.textContent));
  } finally {h.restore();}
}

async function checkPrescriptionPeriodRequests() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const pending = [];
    const flush = async () => {h.flush(); await settle();};
    h.answers["hc/pharmacy/period-end"] = () => new Promise(resolve => pending.push(resolve));
    const start = async () => {
      const form = h.run("rxForm")(1, null, () => {});
      h.type(form, "2026-12-10", form.querySelector('[name="issued_on"]'));
      await rxFillLine(h, form, rxElectronicLine("合成薬一"));
      return form;
    };
    const band = form => h.type(form, "2026-12-20", form.querySelector('[name="start_all"]'));
    const moving = await start(), first = moving.grid.rps()[0];
    const second = moving.grid.insertRow(first);
    await rxFillLine(h, moving, rxElectronicLine("合成薬二", {drug_code: "690000002"}), second);
    band(moving);
    moving.grid.moveRow(second, null);
    assert.equal(pending.length, 1, "a moved drug shares the in-flight calculation with its original rp");
    const saving = moving.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.created().length, 0, "wait for the shared calculation before saving both rps");
    pending.shift()({ended_on: "2026-12-26"});
    await saving;
    const [, created] = h.created().at(-1);
    assert.equal(created.confirm_periods, true);
    assert.deepEqual(created.values.lines.map(line => line.ended_on), ["2026-12-26", "2026-12-26"]);

    for (const kind of ["regular", "2", "3", "5", "interval", "supplement"]) {
      const form = await start(), rp = form.grid.rps()[0];
      band(form);
      assert.equal(pending.length, 1);
      if (kind === "regular") h.type(form, "2026-12-31", rp.inputs.ended_on);
      else if (kind === "interval") h.type(form, "2", rp.inputs.interval_days);
      else if (kind === "supplement") {
        rp.querySelector(".rx-supplements").querySelector("button").onclick();
        const [field] = rp.directions.supplements.fields;
        h.type(form, "3", field.kind);
        h.type(form, "奇数日", field.input);
      } else {
        const entry = kind === "2" ? RX_TEST_PRN : kind === "3" ? RX_TEST_SKIN : {code: "3071000000000021", name: "１日１回　静脈注射　点滴／医療機関・医療従事者", forms: ["5", "6", "9"], per_day: 1, site: 1};
        h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([entry]);
        h.type(form, kind, rp.inputs.form);
        h.type(form, "", rp.inputs.days);
        h.type(form, "", rp.inputs.per_day);
        await rxFillLine(h, form, rxElectronicLine("合成薬一", {form: kind, entry, unit: kind === "3" ? "g" : kind === "5" ? "mL" : "錠"}));
        if (kind === "3") h.type(form, "合成部位", rp.directions.supplements.fields[0].input);
        form.grid.rows()[0].amountCheck.onclick();
        h.answers["hc/pharmacy/usage-candidates"] = rxOfficial();
      }
      const sent = h.created().length;
      const save = form.onsubmit({preventDefault() {}});
      await settle();
      assert.equal(h.created().length, sent + 1, "an obsolete calculation cannot delay the review");
      pending.shift()({ended_on: "2026-12-26"});
      await save; await settle();
      const expected = kind === "regular" ? "2026-12-31" : null;
      const saved = h.created().at(-1)[1].values.lines[0];
      assert.equal(saved.ended_on, expected);
      if (kind === "interval") assert.equal(saved.interval_days, 2);
      if (kind === "supplement") assert.deepEqual(saved.direction.supplements, [{kind: "3", text: "奇数日"}]);
      assert.equal(rp.inputs.ended_on.value, expected || "", "a late answer cannot restore the old end");
    }

    const failed = await start(), rp = failed.grid.rps()[0];
    await flush();
    h.answers["hc/pharmacy/period-end"] = () => {throw new Error("offline");};
    band(failed);
    await flush();
    const preview = h.posts.filter(([path]) => path.endsWith("prescription.preview")).at(-1);
    assert.equal(preview[1].values.lines[0].started_on, "2026-12-20", "the band updates the outlook even if calculating the end fails");
    assert.match(rp.usageRow.querySelector(".rx-period-note").textContent, /計算できません/);
    await failed.onsubmit({preventDefault() {}});
    assert.match(JSON.stringify(h.reviews.at(-1).fields), /剤1の期間.*計算できません/);
    assert.equal(h.created().at(-1)[1].confirm_periods, true, "the pharmacist still decides when all starts are set");
    const edit = h.run("rxForm")(1, rxPreviousRecord(), () => {});
    const existing = edit.grid.rps()[0];
    h.type(edit, "14", existing.inputs.days);
    assert.equal(existing.inputs.ended_on.value, "2026-12-17", "a stored end might be a manual one");
    assert.match(existing.usageRow.querySelector(".rx-period-note").textContent, /終了日は入力済み/);
    await settle();
    await edit.onsubmit({preventDefault() {}});
    assert.match(JSON.stringify(h.reviews.at(-1).fields), /剤1の期間.*終了日は入力済み/);
  } finally {h.restore();}
}

// Review 2026-12-20 (critical): an end the screen filled follows the days typed one character at a time and a new start
// from the band, so the period confirmed with the registration is the one shown; an end typed by hand stays.
async function checkPrescriptionPeriodFollows() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    await rxFillLine(h, form, rxElectronicLine("見本錠A 5mg", {days: null}));
    const rp = rxRps(form)[0], start = form.querySelector('[name="start_all"]');
    const days = rp.querySelector('[name="days"]'), started = rp.querySelector('[name="started_on"]'), ended = rp.querySelector('[name="ended_on"]');
    h.type(form, "2026-12-20", start);
    await settle();
    assert.equal(started.value, "2026-12-20");
    h.type(form, "1", days);
    await settle();
    assert.equal(ended.value, "2026-12-20", "one day ends on the start");
    h.type(form, "14", days);
    await settle();
    assert.equal(ended.value, "2027-01-02", "the end follows the second digit of the days");
    h.type(form, "2026-12-25", start);
    assert.equal(started.value, "2026-12-20");
    form.querySelector('[name="issued_on"]').value = "2026-12-19";
    await h.applyBatch(button(form, "開始日を反映"));
    assert.equal(started.value, "2026-12-25");
    assert.equal(ended.value, "2027-01-07", "the end follows a new start from the band");
    await form.onsubmit({preventDefault() {}});
    await settle();
    const [[, body]] = h.created();
    assert.equal(body.confirm_periods, true);
    assert.equal(body.values.lines[0].ended_on, "2027-01-07", "the registration confirms the end shown");
    // An end typed by hand is kept when the days change.
    const second = h.run("rxForm")(1, null, () => {});
    await settle();
    await rxFillLine(h, second, rxElectronicLine("合成薬B", {days: null}));
    const rp2 = rxRps(second)[0], ended2 = rp2.querySelector('[name="ended_on"]');
    h.type(second, "2026-12-20", rp2.querySelector('[name="started_on"]'));
    h.type(second, "2027-01-31", ended2);
    h.type(second, "14", rp2.querySelector('[name="days"]'));
    await settle();
    assert.equal(ended2.value, "2027-01-31", "an end typed by hand stays");
    h.type(second, "2", rp2.inputs.interval_days);
    assert.equal(ended2.value, "2027-01-31");
    const strip = h.run("rxForm")(1, null, () => {});
    await settle();
    await rxFillLine(h, strip, rxElectronicLine("合成薬C", {days: 14}));
    const target = rxRps(strip)[0], band = strip.querySelector('[name="start_all"]');
    const end = target.inputs.ended_on;
    h.type(strip, "2026-12-25", band);
    await settle();
    assert.equal(end.value, "2027-01-07");
    const count = () => h.reads.filter(([kind]) => kind === "hc/pharmacy/period-end").length;
    const before = count();
    h.type(strip, "2", target.inputs.interval_days);
    h.type(strip, "3", target.inputs.days);
    await settle();
    assert.equal(end.value, "");
    assert.match(target.periodWarning.textContent, /間隔指定/);
    assert.equal(count(), before);
    h.type(strip, "1", target.inputs.interval_days);
    await settle();
    assert.equal(end.value, "2026-12-27");
    target.querySelector(".rx-supplements").querySelector("button").onclick();
    const [field] = target.directions.supplements.fields;
    h.type(strip, "3", field.kind);
    h.type(strip, "奇数日", field.input);
    h.type(strip, "2026-12-27", band);
    await settle();
    assert.equal(end.value, "");
    assert.equal(count(), before + 1);
    h.type(strip, "2026-12-31", end);
    field.remove.onclick();
    await settle();
    assert.equal(end.value, "2026-12-31");
    assert.equal(count(), before + 1);
  } finally {h.restore();}
}

// Review 2026-12-20: an as-needed total is the decimal product of the count and dose, and an old line
// opens without a total the screen made up.
async function checkPrescriptionPrnTotal() {
  const h = rxWorkspaceHarness();
  try {
    const old = rxPreviousRecord({prescription_id: 12, lines: [{drug_name: "見本散H 50%", dose: "0.0005g", usage: "痛いとき",
      days: null, times: 2, line_kind: "prn", timings: [], rp_no: 1, daily_quantity: 1e-8, quantity_unit: "mg",
      total_quantity: 3e-8, total_unit: "mg"}], rp_numbers: [1], prep_groups: [], mixes: []});
    const form = h.run("rxForm")(1, old, () => {});
    await settle();
    const rp = rxRps(form)[0], row = form.grid.rows()[0], text = row.querySelector(".rx-recorded-text");
    assert.ok(!text.open, "the recorded free entry starts folded");
    assert.match(content(text), /0\.0005g.*0\.00000001mg.*0\.00000003mg/);
    assert.equal(row.inputs.amount.value, "");
    assert.equal(row.inputs.unit.value, "");
    assert.equal(form.querySelector('[name="total_quantity"]'), null);
    h.type(form, "3", rp.inputs.times);
    assert.equal(row.inputs.amount.value, "", "changing the count never parses a dose from history");
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.updated().length, 0);
    h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([RX_TEST_PRN]);
    await rxFillLine(h, form, rxElectronicLine("見本散H 50%", {form: "2", times: 3, amount: "0.0005", unit: "g"}));
    assert.match(row.inputs.amount.getAttribute("aria-label"), /1回量/);
    assert.equal(form.grid.collect().lines[0].dosage.amount, "0.0005");
    h.type(form, "4", rp.inputs.times);
    assert.equal(row.inputs.amount.value, "0.0005");
    assert.equal(row.inputs.unit.value, "g");
    const computed = sent => {
      const line = sent.values.lines[0];
      for (const removed of ["dose", "daily_quantity", "quantity_unit", "total_quantity", "total_unit"]) {
        assert.ok(!Object.hasOwn(line, removed), "the editor sends only the recorded amount");
      }
      assert.deepEqual([line.dosage.amount, line.dosage.unit, line.times], ["0.0005", "g", 4]);
      return [{...line, dose: "0.0005g", total_quantity: 0.002, total_unit: "g"}];
    };
    h.writes["pharmacy/prescription.preview"] = sent => rxChecked(sent, {lines: computed(sent)});
    h.writes["pharmacy/prescription.update"] = sent => ({ok: true, data: {record: {...old, ...sent.values,
      version: old.version + 1, lines: computed(sent)}}});
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.updated().length, 1);
    const review = h.reviews.at(-1).controls.map(content).join(" ");
    assert.match(review, /1回量 0\.0005g.*総量 0\.002g/s);
    assert.match(review, /4回分/);
    const kept = form.grid.rows()[0];
    assert.equal(kept.inputs.amount.value, "0.0005");
    assert.equal(kept.inputs.unit.value, "g");
    const invalid = h.run("rxForm")(1, null, () => {});
    await settle();
    h.type(invalid, "2026-12-19", invalid.querySelector('[name="issued_on"]'));
    const drug = await rxFillLine(h, invalid, rxElectronicLine("合成錠", {form: "2"}));
    const amount = drug.inputs.amount;
    const values = [];
    h.writes["pharmacy/prescription.preview"] = sent => {
      values.push(sent.values.lines[0].dosage.amount);
      return {ok: false, status: 400, data: {error: "invalid_fields", fields: ["lines.1.dosage.amount"]}};
    };
    for (const typed of ["0.00000001", "0.33333333", "1錠まで", "1錠／回", "1錠と半錠", "1mg/kg", "1錠以下", "0錠", "0"]) {
      h.type(invalid, typed, amount);
      await invalid.onsubmit({preventDefault() {}});
      assert.equal(values.at(-1), typed, "no conversion or rounding in the browser");
      assert.equal(amount.value, typed);
      assert.equal(amount.getAttribute("aria-invalid"), "true");
      assert.match(content(invalid.querySelector(".form-problems")), /小数5桁/);
      assert.equal(h.created().length, 0);
    }
    h.type(invalid, "", amount);
    assert.ok(h.run("rxProblems")(invalid).some(issue => issue.input === amount && /1回量/.test(issue.text)));
  } finally {h.restore();}
}

// Review (CodeRabbit) 2026-12-20: 前回Do never overwrites rows typed while it reads; a replacement drops the undo of a drug
// removed before it.
async function checkPrescriptionDoKeepsTyping() {
  const h = rxWorkspaceHarness();
  try {
    const previous = rxPreviousRecord();
    const source = {patient_id: 1, prescription_id: previous.prescription_id, version: previous.version, issued_on: previous.issued_on,
      institution: previous.institution, department: previous.department, prescription_kind: previous.prescription_kind};
    let release = null;
    h.answers["hc/pharmacy/prescriptions"] = params => !params.id ? {items: [previous], more: false, previous: [source]} :
      release === false ? {items: [previous], more: false, previous: [source]} : new Promise(resolve => {release = () => resolve({items: [previous], more: false, previous: [source]});});
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    const reading = form.querySelector(".rx-do").onclick();
    await settle();
    h.type(form, "見本錠Z 10mg", form.querySelector('[name="drug_name"]'));
    h.type(form, "3", form.grid.rows()[0].inputs.amount);
    release();
    await reading;
    await settle();
    assert.equal(form.querySelector('[name="drug_name"]').value, "見本錠Z 10mg", "a row typed while 前回Do read is kept");
    assert.match(content(form), /前回Do を写していません/);
    assert.equal(form.grid.rows()[0].inputs.amount.value, "3");
    assert.equal(form.grid.rows()[0].inputs.drug_code.value, "");
    // A date picker can commit with change only. Partly entered dates may still expose an empty value.
    for (const scenario of ["change", "input-change", "partial", "start", "memo"]) {
      const pending = h.run("rxForm")(1, null, () => {});
      await settle();
      const copying = pending.querySelector(".rx-do").onclick();
      await settle();
      const name = scenario === "start" ? "start_all" : scenario === "memo" ? "note" : "issued_on";
      const input = pending.querySelector(`[name="${name}"]`);
      const value = scenario === "memo" ? "見本の追記" : "2026-12-25";
      if (scenario === "partial") {
        input.value = "";
        input.validity = {badInput: true, valid: false};
      } else {
        input.value = value;
        if (scenario === "input-change") input.dispatchEvent({type: "input", bubbles: true});
        input.dispatchEvent({type: "change", bubbles: true});
      }
      release();
      await copying;
      await settle();
      assert.match(content(pending), /前回Do を写していません/, scenario);
      assert.equal(pending.querySelector('[name="drug_name"]').value, "", scenario);
      if (scenario !== "partial") assert.equal(input.value, value, scenario);
    }
    // A removed drug's undo leaves with the rows it belonged to.
    release = false;
    const second = h.run("rxForm")(1, null, () => {});
    await settle();
    const name = second.querySelector('[name="drug_name"]');
    h.type(second, "見本錠Y 1mg", name);
    second.grid.removeRow(name.closest(".rx-drug"));
    assert.equal(second.grid.undoBar.hidden, false);
    await second.querySelector(".rx-do").onclick();
    await settle();
    assert.equal(rxRps(second).length, 2, "前回Do copied");
    assert.equal(second.grid.undoBar.hidden, true, "the undo of a drug from before 前回Do is gone");
    assert.equal(find(second, node => node.tagName === "button" && node.textContent === "元に戻す"), null);
  } finally {h.restore();}
}

// Review (CodeRabbit) 2026-12-20: a daily amount the usage read filled is dropped when the dose changes and read again on
// the save, a typed one stays; a kind the master can no longer decide is asked for, never kept from before.
async function checkPrescriptionDailyAndKind() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    const rp = rxRps(form)[0], [row] = form.grid.rows();
    h.type(form, "2026-12-19", form.querySelector('[name="issued_on"]'));
    h.type(form, "見本錠A 5mg", row.inputs.drug_name);
    h.type(form, "1日1回 朝食後", rp.inputs.usage);
    rp.inputs.usage.listeners.blur?.();
    await settle();
    assert.equal(rp.inputs.form.value, "");
    assert.equal(row.inputs.amount.value, "");
    assert.equal(rp.values().direction.code, "");
    h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([RX_TEST_MEALS]);
    await rxFillLine(h, form, rxElectronicLine("見本錠A 5mg", {entry: RX_TEST_MEALS, amount: "2"}));
    assert.equal(rp.inputs.per_day.value, "3");
    assert.equal(row.inputs.amount.value, "2", "a dosage in 201 is already the daily amount");
    assert.match(row.inputs.amount.getAttribute("aria-label"), /1日量/);
    h.type(form, "2/3", row.more.single);
    h.type(form, "4", row.inputs.amount);
    assert.equal(row.more.single.value, "2/3");
    h.type(form, "2", row.inputs.amount);
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.created().length, 1);
    const line = h.created()[0][1].values.lines[0];
    assert.equal(line.dosage.amount, "2");
    assert.equal(line.dosage.single, "2/3");
    assert.equal(line.direction.code, RX_TEST_MEALS.code);
    assert.equal(line.per_day, 3);
    assert.ok(!Object.hasOwn(line, "daily_quantity"));
    assert.ok(!h.posts.some(([path]) => path.endsWith("usage.preview")));
    const saved = form.grid.rows()[0];
    assert.equal(saved.more.single.value, "2/3");
    h.answers["hc/pharmacy/drug-search"] = {status: "active", more: 0, items: [{name: "見本散Q 10%", code: "690000008",
      code_system: "mhlw_medicine", unit: "g", form_code: "3", adopted: true}]};
    saved.inputs.drug_name.focus();
    h.type(form, "見本散");
    h.flush(); await settle();
    h.press(form, "ArrowDown"); h.press(form, "Enter");
    assert.equal(saved.inputs.drug_name.value, "見本散Q 10%");
    assert.equal(rxRps(form)[0].inputs.form.value, "1", "a billing-form class never replaces an explicit choice");
    assert.equal(saved.inputs.unit.value, "錠", "the recorded quantity is never silently relabelled as g");
    assert.equal(saved.inputs.amount.value, "2");
    assert.ok(saved.amountCheck);
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.updated().length, 0);
  } finally {h.restore();}
}

// Review (CodeRabbit, second pass) 2026-12-20: taking a drug out is an unsaved change until it is restored or saved; a
// draft stays a draft when a field is typed back; each saved line keeps how its breakdown was read.
async function checkPrescriptionRowsAreEdits() {
  const h = rxWorkspaceHarness();
  try {
    const dirty = form => h.run("changedEditors").get(form);
    const saved = rxPreviousRecord();
    saved.lines[0] = {...saved.lines[0], dose: "2錠", daily_quantity: 2,
      dosage: {...saved.lines[0].dosage, amount: "2", single: "2"}};
    const form = h.run("rxForm")(1, saved, () => {});
    await settle();
    assert.equal(dirty(form), undefined, "a prescription just opened has nothing unsaved");
    const second = rxRps(form)[0].querySelectorAll(".rx-drug")[1];
    form.grid.removeRow(second);
    assert.ok(dirty(form), "a drug taken out is an unsaved change");
    const issued = form.querySelector('[name="issued_on"]');
    h.type(form, "2026-11-20", issued);
    h.type(form, saved.issued_on, issued);
    assert.ok(dirty(form), "typing a field back leaves the drug taken out");
    form.grid.undo();
    assert.equal(dirty(form), undefined, "restored: nothing to save");
    await form.onsubmit({preventDefault() {}});
    await settle();
    const sent = h.updated().at(-1)[1].values.lines.slice(0, 2);
    assert.deepEqual(sent.map(line => [line.direction, line.dosage]), saved.lines.slice(0, 2).map(line => [line.direction, line.dosage]));
    assert.equal(dirty(form), undefined, "a saved form has nothing unsaved");
    form.grid.removeRow(rxRps(form)[0].querySelectorAll(".rx-drug")[1]);
    assert.ok(dirty(form));
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.updated().at(-1)[1].values.lines.filter(line => line.rp_no === 1).length, 1);
    assert.equal(dirty(form), undefined, "the removal saved, the form is clean");
    // A draft read from elsewhere stays unsaved when a field is typed back to how it opened.
    const draft = h.run("rxForm")(1, null, () => {}, {origin: {kind: "read", label: "合成の読み取り"}});
    await settle();
    assert.equal(dirty(draft), "作成中の処方");
    const draftIssued = draft.querySelector('[name="issued_on"]');
    h.type(draft, "2026-12-01", draftIssued);
    h.type(draft, "", draftIssued);
    assert.equal(dirty(draft), "作成中の処方", "a draft never saved stays unsaved");
  } finally {h.restore();}
}

// Review (CodeRabbit, second pass) 2026-12-20: a start typed into an rp stays when the band changes, even if it was the
// band's date; a drug taken out or a source chosen while 前回Do reads is not overwritten; a used source is not offered
// again; the original's button says what it does while the panel is open.
async function checkPrescriptionOriginalPages() {
  if (!pharmacyLoaded) return;
  const h = rxWorkspaceHarness(), prior = {resident: h.model.resident, user: h.model.user};
  try {
    Object.assign(h.model, {resident: true, user: {staff_id: 1}});
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    const panel = form.querySelector(".rx-original"), open = form.querySelector(".rx-original-open");
    const files = Array.from({length: 11}, (_, i) => ({patient_id: 1, file_id: 11 - i, kind: "document",
      title: "合成処方箋", added_at: 1796000000, format: i === 5 ? "jpg" : "pdf"}));
    files[0].taken_on = "2026-11-28";
    const items = [{...files[0], kind: "photo", title: "別区分"}, {...files[0], withdrawn_at: 1, title: "取下済み"}, ...files];
    const reads = () => h.reads.filter(([kind]) => kind === "hc/files").length;
    const rows = () => panel.querySelectorAll(".rx-original-file");
    assert.equal(panel.hidden, true);
    assert.equal(reads(), 0);
    let release;
    h.answers["hc/files"] = () => new Promise(resolve => {release = resolve;});
    const old = open.onclick();
    await open.onclick();
    h.answers["hc/files"] = {items};
    await open.onclick();
    release({items: []});
    await old;
    assert.equal(open.getAttribute("aria-expanded"), "true");
    assert.equal(rows().length, 5);
    assert.match(content(panel), /1〜5 \/ 11件/);
    assert.doesNotMatch(content(panel), /別区分|取下済み|時刻未取得/);
    assert.match(content(rows()[0]), /合成処方箋.*作成・撮影 2026-11-28.*登録 2026.*番号 11/s);
    assert.match(rows()[0].querySelector("a").getAttribute("aria-label"), /番号 11/);
    assert.match(rows()[1].querySelector("a").getAttribute("aria-label"), /番号 10/);
    assert.match(rows()[0].querySelector("a").href, /file\?id=11$/);
    const older = () => button(panel, "古い書類");
    assert.equal(older().type, "button");
    older().onclick();
    assert.equal(rows().length, 5);
    assert.match(content(rows()[0]), /番号 6[\s\S]*写真を見る/);
    assert.equal(panel.querySelector("img"), null);
    older().onclick();
    assert.equal(rows().length, 1);
    assert.match(content(panel), /11 \/ 11件/);
    assert.equal(older().disabled, true);
    button(panel, "新しい書類").onclick();
    assert.match(content(panel), /6〜10 \/ 11件/);
    assert.equal(reads(), 2);
    await open.onclick();
    assert.equal(rows().length, 0);
    // #1976: reopening the panel restores the last page instead of restarting the pagination.
    await open.onclick();
    assert.match(content(panel), /6〜10 \/ 11件/);
    assert.match(content(rows()[0]), /番号 6/);
    await open.onclick();
    assert.equal(rows().length, 0);
    h.answers["hc/files"] = () => {throw new Error("合成の失敗");};
    await open.onclick();
    h.answers["hc/files"] = {items: [{...files[0], patient_id: 2, title: "別患者"}]};
    await button(panel, "もう一度読み込む").onclick();
    assert.doesNotMatch(content(panel), /別患者/);
    h.answers["hc/files"] = {items};
    await button(panel, "もう一度読み込む").onclick();
    assert.equal(rows().length, 5);
    assert.match(content(panel), /6〜10 \/ 11件/);
    // #1976: five documents added at the head shift the positions, but the anchor document stays on the restored page.
    const grown = [20, 19, 18, 17, 16].map(id => ({patient_id: 1, file_id: id, kind: "document", title: "合成の新書類", added_at: 1796000100 + id, format: "pdf"}));
    await open.onclick();
    h.answers["hc/files"] = {items: [...grown, ...items]};
    await open.onclick();
    assert.match(content(panel), /11〜15 \/ 16件/);
    assert.match(content(rows()[0]), /番号 6/);
    // #1976: when the anchor document is withdrawn, the position falls back to the last numeric page within range.
    await open.onclick();
    h.answers["hc/files"] = {items: items.filter(row => row.file_id !== 6)};
    await open.onclick();
    assert.match(content(panel), /6〜10 \/ 10件/);
    h.model.patient = 2;
    button(panel, "新しい書類").onclick();
    assert.equal(rows().length, 0);
    assert.match(content(panel), /患者情報を確認できません/);
    await open.onclick();
    h.model.patient = 1;
    h.answers["hc/files"] = () => new Promise(resolve => {release = resolve;});
    const pending = open.onclick();
    h.model.patient = 2;
    release({items});
    await pending;
    assert.equal(rows().length, 0);
    assert.match(content(panel), /患者情報を確認できません/);
    await open.onclick();
    h.model.patient = 1;
    h.model.user = null;
    h.answers["hc/files"] = {items};
    await open.onclick();
    assert.match(content(panel), /ログイン/);
    assert.equal(rows().length, 0);
    assert.equal(h.posts.length, 0);
  } finally {Object.assign(h.model, prior); h.restore();}
}

async function checkPrescriptionBandAndDo() {
  await checkPrescriptionOriginalPages();
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    const rp = rxRps(form)[0], started = rp.querySelector('[name="started_on"]'), band = form.querySelector('[name="start_all"]');
    await rxFillLine(h, form, rxElectronicLine("見本錠A 5mg"));
    h.type(form, "2026-12-01", started);
    h.type(form, "2026-12-01", band);
    h.type(form, "2026-12-02", band);
    assert.equal(started.value, "2026-12-01", "a start typed into the rp stays, even when it was the band's date");
    // 前回Do waits for nothing the staff did meanwhile.
    const previous = rxPreviousRecord();
    const source = {patient_id: 1, prescription_id: previous.prescription_id, version: previous.version, issued_on: previous.issued_on,
      institution: previous.institution, department: previous.department, prescription_kind: previous.prescription_kind};
    let release = null;
    h.answers["hc/pharmacy/prescriptions"] = params => !params.id ? {items: [previous], more: false, previous: [source]} :
      new Promise(resolve => {release = () => resolve({items: [previous], more: false, previous: [source]});});
    h.answers["hc/pharmacy/sources"] = {items: [{source_id: 3, name: "合成病院", department: "外科"}], patient_items: [], institutions: []};
    const removing = h.run("rxForm")(1, null, () => {});
    await settle();
    const name = removing.querySelector('[name="drug_name"]');
    h.type(removing, "見本錠Z 10mg", name);
    h.type(removing, "見本錠Y 1mg", removing.grid.insertRow(rxRps(removing)[0]).inputs.drug_name);
    const reading = removing.querySelector(".rx-do").onclick();
    await settle();
    removing.grid.removeRow(name.closest(".rx-drug"));
    release();
    await reading;
    await settle();
    assert.match(content(removing), /前回Do を写していません/, "a drug taken out while 前回Do read is not overwritten");
    assert.equal(rxRps(removing).length, 1);
    const picking = h.run("rxForm")(1, null, () => {});
    await settle();
    const doing = picking.querySelector(".rx-do").onclick();
    await settle();
    const picker = picking.querySelector(".rx-source-picker");
    const select = picker.querySelector("select");
    select.value = "3";
    select.onchange();
    button(picker, "処方元を入力").onclick();
    assert.equal(picking.querySelector('[name="institution"]').value, "合成病院");
    release();
    await doing;
    await settle();
    assert.match(content(picking), /前回Do を写していません/, "a source chosen while 前回Do read is not overwritten");
    assert.equal(picking.querySelector('[name="institution"]').value, "合成病院");
    // A used source is not offered again.
    h.answers["hc/pharmacy/prescriptions"] = {items: [previous], more: false, previous: [source]};
    const once = h.run("rxForm")(1, null, () => {});
    await settle();
    const doButton = once.querySelector(".rx-do");
    await doButton.onclick();
    await settle();
    assert.equal(rxRps(once).length > 1, true, "前回Do copied");
    assert.equal(doButton.disabled, true, "the only source, used, is not offered again");
    assert.doesNotMatch(content(doButton), /合成クリニック/);
    // The original: the button closes the panel as soon as it is open, read or not.
    let files = null;
    h.answers["hc/files"] = () => new Promise((resolve, reject) => {files = reject;});
    const open = find(once, node => node.tagName === "button" && node.textContent === "原本を開く");
    const asked = open.onclick();
    assert.equal(open.textContent, "原本を閉じる", "an open panel's button closes it");
    files(new Error("合成の失敗"));
    await asked;
    await settle();
    assert.equal(once.querySelector(".rx-original").hidden, false);
    assert.equal(open.textContent, "原本を閉じる", "a failed read leaves the panel open and says so on the button");
    await open.onclick();
    assert.equal(once.querySelector(".rx-original").hidden, true);
    assert.equal(open.textContent, "原本を開く");
  } finally {h.restore();}
}

// Review (CodeRabbit, second pass) 2026-12-20: a read asked for an older dose is not laid over the new one; an rp whose
// drugs change decides its kind again; a number's candidate that comes after the staff moved on does not take the focus.
async function checkPrescriptionReadsFollowDrugs() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    h.type(form, "2026-12-19", form.querySelector('[name="issued_on"]'));
    const row = await rxFillLine(h, form);
    const rp = rxRps(form)[0], {usage} = rp.inputs;
    let release;
    h.answers["hc/pharmacy/usage-candidates"] = () => new Promise(resolve => {release = resolve;});
    usage.focus(); h.press(form, "ArrowDown");
    usage.listeners.blur();
    row.inputs.amount.focus(); h.type(form, "2");
    release(rxOfficial([RX_TEST_MEALS])); await settle();
    assert.equal(usage.getAttribute("aria-expanded"), "false");
    assert.equal(rp.values().direction.code, RX_TEST_AM.code);
    assert.ok(document.activeElement === row.inputs.amount);
    await form.onsubmit({preventDefault() {}}); await settle();
    assert.equal(h.created().at(-1)[1].values.lines[0].dosage.amount, "2");
    const mixed = h.run("rxForm")(1, null, () => {});
    await settle();
    const group = rxRps(mixed)[0], first = mixed.grid.rows()[0];
    h.answers["hc/pharmacy/drug-search"] = ({q}) => ({status: "active", more: 0, items: [{
      name: q + "S", code: q === "合成錠" ? "690000001" : "690000002", code_system: "mhlw_medicine",
      unit: q === "合成錠" ? "錠" : "g", form_code: q === "合成錠" ? "1" : "6", adopted: true, recent: false, generic: null}]});
    const pick = async (drug, word) => {
      drug.inputs.drug_name.focus(); h.type(mixed, word);
      h.flush(); await settle();
      h.press(mixed, "ArrowDown"); h.press(mixed, "Enter");
      assert.equal(drug.inputs.drug_name.value, word + "S");
    };
    await pick(first, "合成錠");
    assert.equal(group.kind, "");
    h.type(mixed, "1", group.inputs.form);
    const added = mixed.grid.insertRow(group, first);
    await pick(added, "合成軟膏");
    assert.equal(group.kind, "regular");
    mixed.grid.removeRow(added);
    assert.equal(group.kind, "regular");
    mixed.grid.undo();
    assert.equal(mixed.grid.rows().length, 2);
    assert.equal(group.kind, "regular");
    const field = group.inputs.usage;
    field.focus(); h.type(mixed, "4"); h.press(mixed, "Enter");
    field.listeners.blur();
    const note = mixed.querySelector('[name="note"]');
    note.focus();
    release(rxOfficial([], [{number: 4, text: "朝食後"}])); await settle();
    assert.ok(document.activeElement === note);
    assert.equal(field.value, "4");
    assert.equal(field.getAttribute("aria-expanded"), "false");
  } finally {h.restore();}
}

// Review (CodeRabbit, second pass) 2026-12-20: an import too large for one request is not offered; an older file's check
// never replaces the review of a newer one.
async function checkUsagePresetsImportLimits() {
  const h = rxWorkspaceHarness();
  try {
    h.answers["hc/pharmacy/usage-presets"] = {items: [], digest: "d".repeat(64)};
    const panel = h.run("usagePresetsPanel")(() => true, sandbox.api);
    await settle();
    const fileInput = find(panel, node => node.tagName === "input" && node.type === "file");
    const choose = async (name, text) => {
      const bytes = new TextEncoder().encode(text);
      fileInput.files = [{name, size: bytes.length, arrayBuffer: async () => bytes.buffer}];
      return fileInput.onchange();
    };
    const many = Array.from({length: 500}, (_, index) => ({line: index + 1, number: index + 1, text: "合成の長い用法".repeat(7), reading: "", existing: false}));
    h.writes["pharmacy/usage-preset.preview"] = () => ({ok: true, data: {digest: "e".repeat(64), rows: many}});
    await choose("大きい.csv", "1,合成\n");
    await settle();
    const accept = button(panel, "この内容で取り込む");
    assert.ok(accept?.disabled, "an import larger than one request is not offered");
    assert.match(content(panel), /ファイルを2つ以上に分けて/);
    await accept.onclick?.();
    assert.equal(h.posts.filter(([path]) => path.endsWith("usage-preset.import")).length, 0, "nothing is sent");
    // A slow check of an older file never replaces the review of the file chosen after it.
    let older = null;
    h.writes["pharmacy/usage-preset.preview"] = body => body.lines[0].startsWith("1,") ?
      new Promise(resolve => {older = () => resolve({ok: true, data: {digest: "a".repeat(64), rows: [{line: 1, number: 1, text: "合成 古い", reading: "", existing: false}]}});}) :
      {ok: true, data: {digest: "b".repeat(64), rows: [{line: 1, number: 2, text: "合成 新しい", reading: "", existing: false}]}};
    const first = choose("古い.csv", "1,合成 古い\n");
    await settle();
    await choose("新しい.csv", "2,合成 新しい\n");
    await settle();
    older();
    await first;
    await settle();
    assert.match(content(panel), /新しい\.csv/);
    assert.doesNotMatch(content(panel), /古い\.csv/, "the older file's check is dropped");
  } finally {h.restore();}
}

// Review (second model) 2026-12-20: rows split or moved into a new rp keep an end the screen filled as filled, so it
// follows the new days; a daily amount filled for one usage leaves with its row; 前回Do reads one source at a time.
async function checkPrescriptionRowsKeepFilledValues() {
  const h = rxWorkspaceHarness();
  try {
    const twoRows = async () => {
      const form = h.run("rxForm")(1, null, () => {});
      await settle();
      const rp = rxRps(form)[0], first = rp.querySelector(".rx-drug");
      await rxFillLine(h, form, rxElectronicLine("見本錠A 5mg", {days: null}), first);
      await rxFillLine(h, form, rxElectronicLine("見本錠B 10mg", {days: null, drug_code: "690000002"}), form.grid.insertRow(rp, first));
      h.type(form, "2026-12-20", form.querySelector('[name="start_all"]'));
      h.type(form, "14", rp.querySelector('[name="days"]'));
      await settle();
      assert.equal(rp.querySelector('[name="ended_on"]').value, "2027-01-02");
      return {form, second: rp.querySelectorAll(".rx-drug")[1]};
    };
    {
      const {form, second} = await twoRows();
      const rp = rxRps(form)[0], band = form.querySelector('[name="start_all"]');
      h.type(form, "3.0", rp.inputs.days);
      await settle();
      assert.equal(h.reads.filter(([kind]) => kind === "hc/pharmacy/period-end").at(-1)[1].days, "3");
      assert.equal(rp.inputs.ended_on.value, "2026-12-22");
      h.type(form, "", rp.inputs.started_on);
      h.type(form, "合成薬C", form.grid.pendingRow().inputs.drug_name);
      await settle();
      assert.equal(rxRps(form)[1].inputs.started_on.value, "2026-12-20");
      assert.equal(rp.inputs.started_on.value, "");
      assert.equal(rp.inputs.ended_on.value, "");
      h.type(form, "2026-12-19", form.querySelector('[name="issued_on"]'));
      await rxFillLine(h, form, rxElectronicLine("合成薬C", {drug_code: "690000003"}), form.grid.rows()[2]);
      h.type(form, "2026-12-21", band);
      await h.applyBatch(button(form, "開始日を反映"));
      assert.equal(rxRps(form)[1].inputs.started_on.value, "2026-12-21");
      assert.equal(rp.inputs.started_on.value, "");
      assert.equal(rp.inputs.ended_on.value, "");
      h.type(form, "2026-12-21", rp.inputs.started_on);
      await settle();
      assert.equal(rp.inputs.ended_on.value, "2026-12-23");
      h.type(form, "", rp.inputs.ended_on);
      h.type(form, "", rxRps(form)[1].inputs.ended_on);
      form.grid.split(second);
      await settle();
      assert.ok(rxRps(form).every(body => !body.inputs.ended_on.value));
      form.grid.removeRow(second);
      form.grid.undo();
      await settle();
      assert.equal(rxRps(form).length, 3);
      assert.ok(rxRps(form).every(body => !body.inputs.ended_on.value));
      band.validity = {badInput: true, valid: false};
      h.type(form, "", band);
      assert.ok(h.run("rxProblems")(form).some(issue => issue.input === band));
    }
    for (const how of ["split", "move"]) {
      const {form, second} = await twoRows();
      if (how === "split") form.grid.split(second); else form.grid.moveRow(second, null);
      await settle();
      const next = rxRps(form)[1];
      assert.equal(next.querySelector('[name="ended_on"]').value, "2027-01-02", `${how}: the new rp starts with the same period`);
      h.type(form, "28", next.querySelector('[name="days"]'));
      await settle();
      assert.equal(next.querySelector('[name="ended_on"]').value, "2027-01-16", `${how}: a filled end follows the new rp's days`);
      form.querySelector('[name="issued_on"]').value = "2026-12-19";
      await form.onsubmit({preventDefault() {}});
      await settle();
      assert.equal(h.created().at(-1)[1].values.lines[1].ended_on, "2027-01-16", `${how}: the saved end is the one shown`);
    }
    const lines = [rxElectronicLine(), rxElectronicLine("見本錠C 2mg", {rp_no: 2, entry: RX_TEST_MEALS, amount: "3", single: "1"})];
    const form = h.run("rxForm")(1, rxPreviousRecord({lines, rp_numbers: [1, 2], prep_groups: [], mixes: []}), () => {});
    await settle();
    const [rp1, rp2] = rxRps(form);
    assert.equal(form.grid.joinPrevious(rp2), false);
    form.grid.moveRow(form.grid.rows()[1], rp1);
    assert.equal(rxRps(form).length, 2);
    await form.onsubmit({preventDefault() {}});
    assert.deepEqual(h.updated().at(-1)[1].values.lines.map(line => [line.rp_no, line.direction, line.dosage]),
      lines.map(line => [line.rp_no, line.direction, line.dosage]));
    // 前回Do: a second source chosen while the first reads is not read; the first is copied once.
    const previous = rxPreviousRecord(), other = rxPreviousRecord({prescription_id: 8, institution: "合成整形外科"});
    const refs = record => ({patient_id: 1, prescription_id: record.prescription_id, version: record.version, issued_on: record.issued_on,
      institution: record.institution, department: record.department, prescription_kind: record.prescription_kind});
    const held = [];
    h.answers["hc/pharmacy/prescriptions"] = params => !params.id ? {items: [previous, other], more: false, previous: [refs(previous), refs(other)]} :
      new Promise(resolve => held.push(() => resolve({items: [params.id === 8 || params.id === "8" ? other : previous], more: false, previous: [refs(previous), refs(other)]})));
    const two = h.run("rxForm")(1, null, () => {});
    await settle();
    const twoDo = two.querySelector(".rx-do");
    twoDo.focus();
    await twoDo.onclick();
    h.press(two, "1");
    await settle();
    twoDo.focus();
    await twoDo.onclick();
    h.press(two, "2");
    await settle();
    for (const release of held) release();
    await settle();
    assert.equal(h.reads.filter(([kind, params]) => kind === "hc/pharmacy/prescriptions" && params.id).length, 1, "one source is read at a time");
    assert.equal(two.querySelector('[name="institution"]').value, "合成クリニック");
    assert.match(content(twoDo), /合成整形外科/, "the source not copied is still offered");
  } finally {h.restore();}
}

// Review (second model) 2026-12-20: moving rows renumbers versions; a correction being typed is saved against the row
// as it is now when only its place changed.
async function checkUsagePresetsEditAfterMove() {
  const h = rxWorkspaceHarness();
  try {
    const row = (id, number, text, version, sort) => ({preset_id: id, number, text, reading: "", line_kind: "regular", timings: ["morning"],
      per_day: 1, interval_days: null, sort_order: sort, active: 1, version, use_count: 0, updated_at: 1796000000, updated_by_name: "合成 五月"});
    let listing = {items: [row(1, 1, "1日1回 朝食後", 3, 1), row(2, 2, "1日1回 昼食後", 1, 2)], digest: "d".repeat(64)};
    h.answers["hc/pharmacy/usage-presets"] = () => listing;
    h.writes["pharmacy/usage-preset.reorder"] = () => {
      listing = {items: [row(1, 1, "1日1回 朝食後", 4, 2), row(2, 2, "1日1回 昼食後", 2, 1)], digest: "e".repeat(64)};
      return {ok: true, data: {record: listing}};
    };
    h.writes["pharmacy/usage-preset.update"] = body => body.expected_version === 4 ? {ok: true, data: {record: {...listing.items[0], text: body.text, version: 5}}} :
      {ok: false, status: 409, data: {error: "version_conflict"}};
    const panel = h.run("usagePresetsPanel")(() => true, sandbox.api);
    await settle();
    await findAll(panel, node => node.tagName === "button" && node.getAttribute?.("aria-label") === "1日1回 朝食後を直す")[0].onclick();
    const editing = panel.querySelector(".rx-preset-edit");
    h.type(panel, "1日1回 朝食後（直した）", editing.querySelector('[name="text"]'));
    await findAll(panel, node => node.tagName === "button" && node.getAttribute?.("aria-label") === "1日1回 昼食後を上へ")[0].onclick();
    await settle();
    const form = panel.querySelector(".rx-preset-edit");
    assert.equal(form.querySelector('[name="text"]').value, "1日1回 朝食後（直した）");
    await form.onsubmit({preventDefault() {}});
    await settle();
    const sent = h.posts.filter(([path]) => path.endsWith("usage-preset.update")).at(-1)[1];
    assert.equal(sent.expected_version, 4, "a row only moved is saved against its version now");
    assert.doesNotMatch(content(panel), /ほかの人が先に/);
  } finally {h.restore();}
}

async function checkPrescriptionIncompleteDrug() {
  const h = rxWorkspaceHarness();
  try {
    const source = rxPreviousRecord({period_confirmed_at: null});
    source.lines[0].comment = "";
    source.prep_groups[0].positions = [1];
    const draft = h.run("rxDraftFrom")(source, async () => {});
    await button(draft, "下書きを作る").onclick();
    await settle();
    const form = draft.querySelector("form"), grid = form.grid;
    const submit = async () => {await form.onsubmit({preventDefault() {}}); await settle();};
    h.type(form, "2026-12-19", form.querySelector('[name="issued_on"]'));
    const [first] = grid.rows(), name = first.inputs.drug_name;
    name.focus();
    h.type(form, "　");
    h.press(form, "Enter");
    assert.ok(grid.rows()[0] === first, "clearing a copied name and pressing Enter does not remove its row");
    h.flush();
    await settle();
    assert.ok(!h.posts.some(([op]) => op === "api/hc/pharmacy/prescription.preview"), "no comparison with a missing drug");
    await submit();
    assert.equal(h.reviews.length, 0);
    assert.equal(name.getAttribute("aria-invalid"), "true");
    assert.match(content(form.querySelector(".form-problems")), /剤1 薬剤1.*薬剤名.*この薬剤を外す/);
    h.type(form, source.lines[0].drug_name, name);
    for (const key of ["code_system", "drug_code"]) h.type(form, source.lines[0][key], first.inputs[key]);
    assert.ok(first.amountCheck, "reentering the name requires a quantity check");
    first.amountCheck.onclick();
    const extra = grid.pendingRow();
    h.type(form, "1", extra.inputs.amount);
    await submit();
    assert.equal(extra.inputs.drug_name.getAttribute("aria-invalid"), "true", "a dose alone cannot disappear");
    assert.equal(h.reviews.length, 0);
    h.type(form, "", extra.inputs.amount);
    await rxFillLine(h, form, rxElectronicLine("合成薬Z", {drug_code: "690000005"}), extra);
    await submit();
    const sent = h.created()[0][1].values;
    assert.equal(sent.lines.length, 5);
    assert.equal(JSON.stringify(sent.prep_groups[0].positions), "[1]");
    assert.equal(sent.mixes[0].ratio_text, "1:1");
    const savedName = grid.rows().at(-1).inputs.drug_name;
    assert.equal(savedName.value, "合成薬Z", "edit the saved row shown in the workspace");
    h.type(form, "", savedName);
    await submit();
    assert.equal(h.updated().length, 0, "the new electronic drug has now been saved and cannot silently disappear");
    savedName.focus();
    h.press(form, "Enter", {altKey: true});
    h.press(form, "Delete");
    assert.ok(form.querySelector(".form-problems").hidden, "removal clears the link to the missing field");
    await submit();
    assert.equal(h.updated()[0][1].values.lines.length, 4, "explicit removal is allowed");

    const lone = h.run("rxForm")(1, null, () => {});
    await settle();
    const [drug] = lone.grid.rows();
    h.type(lone, "合成薬", drug.inputs.drug_name);
    lone.grid.removeRow(drug);
    const [replacement] = lone.grid.rows();
    h.type(lone, "合成の補足", replacement.more.comment);
    lone.grid.undo();
    assert.ok(lone.grid.rows()[1] === replacement, "undo keeps a partly filled replacement");
    assert.ok(h.run("rxProblems")(lone).some(issue => issue.input === replacement.inputs.drug_name));
  } finally {h.restore();}
}

// Design 4.5 (③'s inlet): groups and mixes read with a record follow the rows when a row is removed, and a mix left
// with one member is undone only after the reader approves its removal.
async function checkPrescriptionPrepFollows() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, {...rxPreviousRecord(), period_confirmed_at: null}, () => {});
    await settle();
    assert.equal(h.run("typeof rxRowAction"), "function", "③ adds row menu items through one inlet");
    assert.equal(h.run("typeof rxPrepHooks"), "function", "③ draws the 調剤 cell and the legend through one inlet");
    assert.ok(form.querySelector(".rx-prep-legend"), "the legend has its place above the table");
    // Clicking whitespace can blur a menu with no relatedTarget. Even when blur is
    // lost, Delete in another drug's dose must edit that dose, never remove the first drug.
    const [menuRow, doseRow] = form.grid.rows();
    for (const blur of [true, false]) {
      menuRow.inputs.drug_name.focus();
      h.press(form, "ContextMenu");
      assert.ok(form.querySelector(".rx-menu"));
      if (blur) {
        form.listeners.focusout({target: document.activeElement, relatedTarget: null});
        assert.ok(!form.querySelector(".rx-menu"));
      }
      doseRow.inputs.amount.focus();
      assert.equal(h.press(form, "Delete").defaultPrevented, false);
      assert.equal(form.grid.rows().length, 4);
      assert.equal(form.grid.rows()[0], menuRow);
      assert.equal(document.activeElement, doseRow.inputs.amount);
    }
    // Remove 見本錠A (rp 1, row 1) and 見本クリームM (the second member of mix 1) through the row menu.
    for (const target of ["見本錠A 5mg", "見本クリームM"]) {
      const input = form.querySelectorAll('[name="drug_name"]').find(node => node.value === target);
      input.focus();
      h.press(form, "Enter", {altKey: true});
      h.press(form, "Delete");
      await settle();
    }
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.updated().length, 0, "an unchecked release never removes a mix");
    const release = review => review.controls.map(node => node.querySelector('[name="release_mixes"]')).find(Boolean);
    const review = h.reviews.at(-1);
    assert.ok(release(review).required && !release(review).checked);
    assert.match(review.controls.map(content).join(" "), /元の混合を開いてください。対象の薬・分量・服用時点と比率を原本と照合/);
    assert.match(JSON.stringify(review.fields), /見本軟膏L 0.1%.*見本クリームM.*1:1/);
    assert.match(form.grid.legend.querySelectorAll(".chip").map(node => node.textContent).join(" "), /混合1.*確認/);
    form.grid.undo();
    assert.equal(form.grid.collect().mixes[0].ratio_text, "1:1", "back and undo keep the ratio");
    form.grid.removeRow(form.grid.rows().at(-1));
    h.review(options => {release(options).checked = true; return options.collect();});
    await form.onsubmit({preventDefault() {}});
    await settle();
    const [, body] = h.updated()[0];
    assert.equal(JSON.stringify(body.values.lines.map(line => line.drug_name)), JSON.stringify(["見本錠B 10mg", "見本軟膏L 0.1%"]));
    assert.equal(JSON.stringify(body.values.prep_groups), JSON.stringify([{group_no: 1, kind: "one_pack", label: "包A", timings: ["morning"], note: "", positions: [1]}]),
      "a group follows its rows to their new positions");
    assert.equal(JSON.stringify(body.values.mixes), "[]", "a mix of one drug is undone");
    assert.equal(JSON.stringify(body.values.lines.map(line => line.mix_no)), JSON.stringify([null, null]));
    assert.equal(JSON.stringify(body.values.lines.map(line => line.rp_no)), JSON.stringify([1, 2]));
    assert.equal(body.values.lines[1].mixing, null, "the standalone mixing mark is gone too");
    assert.doesNotMatch(form.grid.legend.querySelectorAll(".chip").map(node => node.textContent).join(" "), /混合/);
    assert.equal(form.grid.collect().lines[1].mixing, null, "editing after a save cannot bring back the mark");

    const rx = rxPreviousRecord({period_confirmed_at: null});
    rx.lines[0].mixing = true; // Legacy standalone mark
    rx.lines.push({...rx.lines[2], drug_name: "見本軟膏N"});
    rx.rp_numbers.push(2);
    Object.assign(rx.mixes[0], {ratio_text: "1:2:3", note: "見本の指示"});
    const next = h.run("rxForm")(1, rx, () => {});
    await settle();
    const grid = next.grid, [, , first, second, third] = grid.rows();
    grid.removeRow(second);
    assert.equal(grid.collect().mixes.length, 0, "a three-drug ratio cannot apply to a pair");
    grid.undo();
    grid.split(second);
    assert.equal(grid.collect().mixes.length, 0, "a split cannot keep a mix in two rps");
    grid.joinPrevious(grid.rpOf(second));
    assert.equal(grid.collect().mixes[0].note, "見本の指示");
    grid.moveRow(first, null);
    grid.moveRow(first, grid.rpOf(second));
    assert.equal(grid.collect().mixes.length, 0, "reversing the order cannot reuse the ratio");
    grid.moveRow(first, null);
    grid.moveRow(second, grid.rpOf(first));
    grid.moveRow(third, grid.rpOf(first));
    assert.equal(grid.collect().mixes[0].ratio_text, "1:2:3", "moving all three in order keeps the original mix");
    for (const row of [first, second, third]) grid.removeRow(row);
    h.review(options => options.collect());
    await next.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.updated().length, 1, "even a fully removed mix needs approval");
    assert.match(JSON.stringify(h.reviews.at(-1).fields), /すべて外しました.*1:2:3.*見本の指示/);
    h.review(options => {release(options).checked = true; return options.collect();});
    await next.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.updated()[1][1].values.mixes.length, 0);
    assert.equal(h.updated()[1][1].values.lines[0].mixing, true, "a legacy mark is independent of a numbered mix");

    const prior = rxPreviousRecord({period_confirmed_at: null});
    prior.prep_groups.push({group_no: 2, kind: "crush", label: "合成粉砕", timings: [], note: "合成指示", positions: [1]});
    prior.lines[0].mixing = true;
    const replaced = h.run("rxForm")(1, prior, () => {});
    const firstRow = replaced.grid.rows()[0];
    h.type(replaced, "見本錠Z 5mg", firstRow.inputs.drug_name);
    h.type(replaced, "mhlw_medicine", firstRow.inputs.code_system);
    h.type(replaced, "690000005", firstRow.inputs.drug_code);
    assert.ok(firstRow.amountCheck);
    firstRow.amountCheck.onclick();
    const beforeReplace = h.updated().length;
    const carry = review => review.controls.map(node => node.querySelector('[name="carry_prep"]')).find(Boolean);
    h.review(options => options.collect());
    await settle();
    await replaced.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.updated().length, beforeReplace, "a different drug cannot silently inherit the preparation");
    const check = h.reviews.at(-1);
    assert.ok(carry(check).required && !carry(check).checked);
    assert.match(JSON.stringify(check.fields), /見本錠A 5mg.*見本錠Z 5mg.*混合.*一包化.*粉砕.*合成指示.*血圧/);
    h.review(options => {carry(options).checked = true; return options.collect();});
    await replaced.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.updated().length, beforeReplace + 1);
    assert.equal(h.updated().at(-1)[1].values.prep_groups[1].kind, "crush");
    h.review(options => options.collect());
    await replaced.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(carry(h.reviews.at(-1)), undefined, "saving the same drug again does not ask twice");

    for (const copy of [false, true]) {
      const source = rxPreviousRecord({period_confirmed_at: null, prescription_kind: "temporary",
        lines: [rxElectronicLine("合成別錠"), rxElectronicLine("合成同名錠", {drug_code: "690000002",
          comment: copy ? "" : "合成指示"})], rp_numbers: [1, 1], prep_groups: [], mixes: []});
      const edit = h.run("rxForm")(1, source, () => {}, copy ? {copiedFrom: {id: 7, version: 3,
        issued_on: source.issued_on, patient: {patient_id: 1, name: "合成 患者", version: 1}}} : {});
      const row = edit.grid.rows()[1];
      h.type(edit, "690000001", row.inputs.drug_code);
      if (row.amountCheck && !row.amountCheck.hidden) row.amountCheck.onclick();
      h.review(() => null);
      await settle();
      const count = h.reviews.length;
      await edit.onsubmit({preventDefault() {}});
      await settle();
      assert.equal(h.reviews.length, count + 1, content(edit));
      const review = h.reviews.at(-1), text = JSON.stringify(review.fields);
      assert.equal(text.split("同名の別製品に変更").length, 2, text);
      assert.match(text, /2行目.*合成同名錠（同名の別製品に変更）/);
      assert.doesNotMatch(text, /69000000[12]/);
      assert.equal(Boolean(carry(review)?.required), !copy);
    }
    h.review(options => options.collect());

    for (const insert of [false, true]) {
      const supplements = [{kind: "2", text: "合成包装"}, {kind: "4", text: "合成粉砕"}];
      const source = rxPreviousRecord({period_confirmed_at: null, lines: [rxElectronicLine("見本錠A", {supplements})],
        rp_numbers: [1], prep_groups: [], mixes: []});
      const edit = h.run("rxForm")(1, source, () => {});
      const original = edit.grid.rows()[0];
      const drug = insert ? edit.grid.insertRow(edit.grid.rpOf(original)) : original;
      if (insert) edit.grid.removeRow(original);
      const nextDrug = rxElectronicLine("見本錠B", {drug_code: "690000002"});
      for (const key of ["drug_name", "code_system", "drug_code"]) h.type(edit, nextDrug[key], drug.inputs[key]);
      for (const key of ["amount", "unit", "potency"]) h.type(edit, nextDrug.dosage[key], drug.inputs[key]);
      if (drug.amountCheck && !drug.amountCheck.hidden) drug.amountCheck.onclick();
      await settle();
      const count = h.updated().length;
      await edit.onsubmit({preventDefault() {}});
      await settle();
      assert.equal(h.updated().length, count, "supplements require approval on a different drug");
      const review = h.reviews.at(-1);
      assert.ok(carry(review)?.required && !carry(review).checked);
      assert.doesNotMatch(JSON.stringify(review.fields), /同名の別製品に変更/);
      assert.match(JSON.stringify(review.fields), /見本錠B.*一包化 合成包装.*粉砕 合成粉砕/);
    }
  } finally {h.restore();}
}

// Design 3.7/3.13: the usage preset screen — its order, a duplicate number refused, the editors, and the CSV.
async function checkUsagePresetsPanel() {
  const h = rxWorkspaceHarness();
  try {
    assert.equal(h.run("typeof usagePresetsPanel"), "function", "the usage presets have their screen");
    const listing = {items: [
      {preset_id: 2, number: 2, text: "1日2回 朝夕食後", reading: "にかい", line_kind: "regular", timings: ["morning", "evening"], per_day: 2,
        interval_days: null, sort_order: 2, active: 1, version: 1, use_count: 31, updated_at: 1796000000, updated_by_name: "合成 五月"},
      {preset_id: 1, number: 1, text: "1日1回 朝食後", reading: "いっかい", line_kind: "regular", timings: ["morning"], per_day: 1,
        interval_days: null, sort_order: 1, active: 1, version: 3, use_count: 12, updated_at: 1796000000, updated_by_name: "合成 五月"},
      {preset_id: 9, number: 9, text: "合成の外した用法", reading: "", line_kind: "", timings: [], per_day: null,
        interval_days: null, sort_order: 3, active: 0, version: 2, use_count: 0, updated_at: 1796000000, updated_by_name: "合成 五月"}],
      digest: "d".repeat(64)};
    h.answers["hc/pharmacy/usage-presets"] = listing;
    const primaries = node => findAll(node, child => child.tagName === "button" && !child.hidden && String(child.className).split(" ").includes("button-primary"));
    const panel = h.run("usagePresetsPanel")(() => true, sandbox.api);
    await settle();
    let text = content(panel);
    assert.ok(text.indexOf("1日1回 朝食後") < text.indexOf("1日2回 朝夕食後"), "the list follows the office's order");
    assert.doesNotMatch(text, /合成の外した用法/, "a removed preset waits until asked for");
    assert.match(text, /31/, "how often each is used");
    assert.match(text, /合成 五月/);
    assert.equal(primaries(panel).length, 1, "one green button");
    // Adding: a duplicate number comes back as the server's refusal, said plainly.
    h.writes["pharmacy/usage-preset.create"] = () => ({ok: false, status: 400, data: {error: "invalid_fields", fields: ["number"]}});
    await button(panel, "＋ 検索語を追加").onclick();
    const adder = panel.querySelector(".rx-preset-add");
    assert.ok(adder && !adder.hidden);
    h.type(panel, "1", adder.querySelector('[name="number"]'));
    h.type(panel, "1日1回 昼食後", adder.querySelector('[name="text"]'));
    h.type(panel, "ちゅうしょく", adder.querySelector('[name="reading"]'));
    await adder.onsubmit({preventDefault() {}});
    await settle();
    const created = h.posts.filter(([path]) => path.endsWith("usage-preset.create")).at(-1);
    assert.ok(created, "adding goes through usage-preset.create");
    assert.equal(created[1].number, 1);
    assert.deepEqual(created[1], {number: 1, text: "1日1回 昼食後", reading: "ちゅうしょく", actor: 1});
    for (const name of ["line_kind", "timing", "per_day", "interval_days"]) assert.equal(adder.querySelector(`[name="${name}"]`), null);
    assert.doesNotMatch(content(panel), /区分|時点|内訳|前回・よく使う用法/);
    assert.match(content(panel), /番号 1 はほかの用法で使っています/);
    // Only office editors may change the list.
    h.writes["pharmacy/usage-preset.remove"] = () => ({ok: false, status: 403, data: {error: "not_qualified"}});
    await findAll(panel, node => node.tagName === "button" && node.textContent === "外す")[0].onclick();
    await settle();
    assert.deepEqual(h.posts.filter(([path]) => path.endsWith("usage-preset.remove")).at(-1)[1], {id: 1, expected_version: 3, actor: 1});
    assert.match(content(panel), /用法の候補を変えられるのは管理者・薬剤師・事務です/);
    // Moving down with Alt+↓ sends every preset in use once, with the digest of the list it was read from.
    h.writes["pharmacy/usage-preset.reorder"] = () => ({ok: true, data: {record: listing}});
    const firstRow = findAll(panel, node => node.tagName === "tr" && content(node).includes("1日1回 朝食後"))[0];
    firstRow.listeners?.keydown?.({key: "ArrowDown", altKey: true, target: firstRow, preventDefault() {}, stopPropagation() {}});
    await settle();
    const reordered = h.posts.filter(([path]) => path.endsWith("usage-preset.reorder")).at(-1)?.[1];
    assert.deepEqual(reordered?.ids, [2, 1]);
    assert.equal(reordered.digest, "d".repeat(64));
    // CSV: checked by the server first; only the import's acceptance is green while it is reviewed.
    h.writes["pharmacy/usage-preset.preview"] = () => ({ok: true, data: {digest: "e".repeat(64), rows: [
      {line: 1, number: 30, text: "1日1回 就寝前", reading: "しゅうしん", existing: false}, {line: 2, number: 1, text: "重複", reading: "", error: "duplicate"}]}});
    h.writes["pharmacy/usage-preset.import"] = () => ({ok: true, data: {record: {created: 1, updated: 0, unchanged: 0}}});
    const fileInput = find(panel, node => node.tagName === "input" && node.type === "file");
    const bytes = new TextEncoder().encode("30,1日1回 就寝前,しゅうしん\n1,重複\n");
    fileInput.files = [{name: "用法.csv", size: bytes.length, arrayBuffer: async () => bytes.buffer}];
    await fileInput.onchange();
    await settle();
    assert.ok(h.posts.some(([path]) => path.endsWith("usage-preset.preview")), "the file is checked before anything is saved");
    text = content(panel);
    assert.match(text, /まだ保存していません/);
    assert.match(text, /2行目/);
    assert.deepEqual(primaries(panel).map(node => node.textContent), ["この内容で取り込む"]);
    await button(panel, "この内容で取り込む").onclick();
    await settle();
    const imported = h.posts.filter(([path]) => path.endsWith("usage-preset.import")).at(-1);
    assert.equal(imported[1].digest, "e".repeat(64));
    assert.equal(JSON.stringify(imported[1].rows), JSON.stringify([{line: 1, number: 30, text: "1日1回 就寝前", reading: "しゅうしん"}]),
      "only the rows without a problem are imported");
    // Review 2026-12-20: removed rows come last as the server lists them, and only the rows in use move.
    h.answers["hc/pharmacy/usage-presets"] = {items: [{...listing.items[2], sort_order: 0}, listing.items[0], listing.items[1]], digest: "f".repeat(64)};
    const second = h.run("usagePresetsPanel")(() => true, sandbox.api);
    await settle();
    const include = findAll(second, node => node.tagName === "label" && content(node).includes("外した検索語も表示"))[0].querySelector("input");
    include.checked = true;
    include.onchange();
    text = content(second);
    assert.ok(text.indexOf("1日2回 朝夕食後") < text.indexOf("合成の外した用法"), "a removed preset comes after the ones in use");
    const rowOf = word => findAll(second, node => node.tagName === "tr" && content(node).includes(word))[0];
    const moves = row => findAll(row, node => node.tagName === "button" && ["上へ", "下へ"].includes(node.textContent));
    assert.equal(moves(rowOf("合成の外した用法")).length, 0, "a removed preset does not move");
    assert.ok(moves(rowOf("1日2回 朝夕食後")).find(node => node.textContent === "下へ").disabled, "the last row in use moves no further down");
    // A number outside 1–999 is said before anything is sent.
    await button(second, "＋ 検索語を追加").onclick();
    const adder2 = second.querySelector(".rx-preset-add");
    h.type(second, "1000", adder2.querySelector('[name="number"]'));
    h.type(second, "合成の用法", adder2.querySelector('[name="text"]'));
    const sent = h.posts.length;
    await adder2.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.posts.length, sent, "an out-of-range number is not sent");
    assert.match(content(second), /1〜999/);
    // A correction being typed survives a redraw of the list.
    await findAll(second, node => node.tagName === "button" && node.textContent === "直す")[0].onclick();
    const editing = second.querySelector(".rx-preset-edit");
    h.type(second, "合成 直しかけ", editing.querySelector('[name="text"]'));
    include.checked = false;
    include.onchange();
    assert.equal(second.querySelector(".rx-preset-edit")?.querySelector('[name="text"]').value, "合成 直しかけ", "the typed correction stays");
    // An import refused for a changed list closes its review: the same digest would be refused again.
    h.writes["pharmacy/usage-preset.preview"] = () => ({ok: true, data: {digest: "a".repeat(64), rows: [
      {line: 1, number: 31, text: "1日1回 昼食後", reading: "", existing: false}]}});
    h.writes["pharmacy/usage-preset.import"] = () => ({ok: false, status: 409, data: {error: "version_conflict"}});
    const file2 = find(second, node => node.tagName === "input" && node.type === "file");
    const csv = new TextEncoder().encode("31,1日1回 昼食後\n");
    file2.files = [{name: "用法.csv", size: csv.length, arrayBuffer: async () => csv.buffer}];
    await file2.onchange();
    await settle();
    await button(second, "この内容で取り込む").onclick();
    await settle();
    assert.equal(second.querySelector(".rx-preset-review").hidden, true, "a refused import closes its review");
    assert.match(content(second), /もう一度ファイルを選んで/);
  } finally {h.restore();}
}

// Design 4.5 (owner decision 2026-12-19): a prescription is never copied to another patient. A prescription voided for
// the wrong patient offers neither a recipient nor a draft; the right patient gets a new registration.
async function checkPrescriptionNoCrossPatientCopy() {
  const h = rxWorkspaceHarness();
  try {
    assert.equal(h.run("typeof rxRecipient"), "undefined", "the recipient picker is gone");
    assert.equal(h.run("HC_ERRORS.copy_not_allowed"), "別の患者の処方や、患者の取り違えで取り消した処方からは作れません。");
    const voided = {...rxPreviousRecord(), voided_at: 1797000000, void_kind: "wrong_patient", void_note: "", voided_by: null};
    const entry = h.run("rxEntry")(voided, async () => {});
    entry.open = true;
    entry.ontoggle();
    await settle();
    const text = content(entry);
    assert.doesNotMatch(text, /患者を選び直す|写す先/, "no recipient UI for a prescription voided for the wrong patient");
    assert.equal(button(entry, "この処方から作る"), null, "and no draft from it");
    const draft = h.run("rxDraftFrom")(voided, async () => {});
    assert.equal(find(draft, node => node.tagName === "select" || (node.tagName === "input" && node.type === "search")), null);
    assert.doesNotMatch(content(draft), /写す先/);
    // Another voided reason still offers a draft for the same patient.
    const mistaken = h.run("rxEntry")({...voided, void_kind: "entry_error"}, async () => {});
    mistaken.open = true;
    mistaken.ontoggle();
    await settle();
    assert.ok(button(mistaken, "この処方から作る"), "a draft from a mistaken entry stays for the same patient");
  } finally {h.restore();}
}

async function checkPrescriptionRowDraft() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const attach = (record = null, options = {}) => {
      const form = h.run("rxForm")(1, record, () => {}, options);
      const rows = h.run("rxDraftRows")(form, form.grid);
      const field = form.querySelector('[name="rx_rows"]');
      const restore = text => {
        assert.ok(field.draftAccept(text));
        field.value = text;
        field.dispatchEvent({type: "input", bubbles: true, rxFilled: true, draftRestored: true});
      };
      return {form, grid: form.grid, rows, field, restore};
    };
    const entry = attach();
    const instructions = [
      {kind: "processing", status: "confirmed", targets: [{scope: "group", number: 1}], origin: {kind: "manual"},
        value: {method: "crush", confirmation: {status: "confirmed", confirmed_by: 12,
          evidence_date: "2026-12-01", evidence_version: "合成版"}}},
      {kind: "mixing", status: "unknown", targets: [{scope: "mix", number: 1}], origin: {kind: "manual"}},
    ];
    const previous = rxPreviousRecord({instructions, period_confirmed_at: null});
    previous.lines.push(rxElectronicLine("無関係な合成薬", {rp_no: 3, drug_code: "690000005"}));
    previous.rp_numbers.push(3);
    const editing = attach(previous);
    editing.grid.rows()[4].inputs.amount.value = "4";
    editing.rows.sync();
    const recover = mutate => {
      const copy = attach(previous), snapshot = JSON.parse(editing.field.value);
      mutate?.(snapshot);
      copy.restore(JSON.stringify(snapshot));
      return copy.grid;
    };
    const identical = recover();
    assert.equal(identical.rows()[4].inputs.amount.value, "4");
    assert.deepEqual(JSON.parse(JSON.stringify(identical.collectInstructions())), instructions);
    const stale = grid => Array.from(grid.displayRx().instructions, item => item.stale);
    assert.deepEqual(stale(identical), ["", ""]);
    assert.deepEqual(stale(recover(data => {data[2][0][3] = ["evening"];})), ["target", ""]);
    assert.deepEqual(stale(recover(data => {data[2][0][4] = [2];})), ["target", ""]);
    assert.deepEqual(stale(recover(data => {data[2] = [];})), ["target", ""]);
    assert.deepEqual(stale(recover(data => {data[3][0][0] = "2:1";})), ["", "target"]);
    assert.deepEqual(stale(recover(data => {data[3][0][2] = true;})), ["", "target"]);
    assert.deepEqual(stale(recover(data => {data[1][1][4].reverse();})), ["", "target"]);
    // The persisted format contains preparation contents, not the history of
    // editor actions. Reopening starts from the saved prescription again.
    const rebuilt = attach(previous);
    const apply = h.run("rxApplyPrep");
    apply(rebuilt.grid, {type: "group", item: rebuilt.grid.prep.groups[0], remove: true});
    apply(rebuilt.grid, {type: "group", values: {kind: "one_pack", label: "合成の組", timings: ["morning"]},
      rows: rebuilt.grid.rows().slice(0, 2)});
    assert.deepEqual(stale(rebuilt.grid), ["target", ""]);
    rebuilt.rows.sync();
    const renewed = attach(previous);
    renewed.restore(rebuilt.field.value);
    assert.deepEqual(stale(renewed.grid), ["", ""]);
    assert.deepEqual(JSON.parse(JSON.stringify(renewed.grid.collectInstructions())), instructions);
    entry.grid.rows()[0].inputs.drug_name.value = "合成A";
    entry.grid.pendingRow().inputs.drug_name.value = "合成B";
    const second = entry.grid.promote();
    const added = entry.grid.insertRow(second);
    added.inputs.amount.value = "2.50";
    added.more.portion_3.value = "0.2";
    second.inputs.usage.value = "検索途中";
    entry.rows.sync();
    const reopened = attach();
    const text = entry.field.value;
    for (const mutate of [
      parts => {parts[1][0] = 1;},
      parts => {parts[1][4][0][0] = 1;},
      parts => {parts[1][4][0][1][5] = "invalid";},
      parts => {parts[1][4][0][1][0] = false;},
      parts => {parts[1][4] = Array(60).fill(parts[1][4][0]);},
    ]) {
      const bad = JSON.parse(text);
      mutate(bad[1]);
      assert.equal(reopened.field.draftAccept(JSON.stringify(bad)), false);
    }
    const full = JSON.parse(text);
    full[1][1][4] = Array(59).fill(full[1][1][4][0]);
    assert.equal(reopened.field.draftAccept(JSON.stringify(full)), true);
    assert.equal(reopened.grid.rows().length, 1);
    reopened.restore(text);
    assert.equal(reopened.grid.rps().length, 2);
    assert.equal(reopened.grid.rows()[1].inputs.drug_name.value, "合成B");
    assert.equal(reopened.grid.rows()[2].inputs.amount.value, "2.50");
    assert.equal(reopened.grid.rows()[2].more.portion_3.value, "0.2");
    assert.equal(reopened.grid.rps()[1].inputs.usage.value, "検索途中");
    assert.equal(reopened.grid.rps()[1].values().direction.code, "");
    const read = rxPreviousRecord({prescription_id: null});
    read.lines[0].needs_review = "原本を確認";
    const options = {origin: {kind: "read", label: "合成"}, read: {read_id: 7, checks: [], record: read}};
    const source = attach(read, options);
    source.grid.insertRow(source.grid.rps()[0], null, source.grid.rows()[0]).inputs.drug_name.value = "追加分";
    source.grid.rows()[1].inputs.amount.value = "4";
    source.grid.rps()[0].inputs.ended_on.value = "";
    source.grid.rps()[0].inputs.ended_on.dispatchEvent({type: "input", bubbles: true});
    source.grid.rps()[1].startFromBand = true;
    source.grid.rps()[0].directions.supplements.replace([{kind: "5", text: "入力途中の指示"}]);
    source.rows.sync();
    assert.ok(!source.field.value.includes("690000001"));
    const again = attach(read, options);
    const first = again.grid.rows()[0];
    again.restore(source.field.value);
    assert.ok(again.grid.rows()[1] === first && again.form.readOriginal(first));
    assert.equal(first.inputs.amount.value, "4");
    assert.equal(first.review.done, false);
    assert.equal(again.form.readOriginal(again.grid.rows()[0]), false);
    assert.equal(JSON.stringify(again.grid.collect().prep_groups[0].positions), "[2,3]");
    assert.equal(again.grid.collect().mixes[0].ratio_text, "1:1");
    assert.equal(again.grid.rps()[0].carry().endCleared, true);
    assert.equal(again.grid.rps()[0].periodRead, null);
    assert.equal(again.grid.rps()[1].startFromBand, true);
    assert.equal(again.grid.rps()[0].directions.supplements.values()[0].text, "入力途中の指示");
    const reassigned = attach(read, options);
    const old = reassigned.grid.rows()[0];
    old.dataset.code = old.inputs.drug_code.value = "690000099";
    reassigned.rows.sync();
    assert.ok(!reassigned.field.value.includes("690000099"));
    const recovered = attach(read, options);
    recovered.restore(reassigned.field.value);
    assert.equal(recovered.grid.rows()[0].dataset.code, "");
    assert.ok(recovered.grid.rows()[0].amountCheck);
    assert.equal(recovered.grid.rows()[0].review.done, false);
    const removed = attach(read, options);
    removed.grid.removeRow(removed.grid.rows().at(-1));
    removed.rows.sync();
    const changedMix = attach(read, options);
    changedMix.restore(removed.field.value);
    assert.equal(changedMix.grid.mixPlan().changes.size, 1);
    assert.equal(changedMix.grid.collect().mixes.length, 0);
    const confirmed = attach(read, options);
    confirmed.grid.rows()[0].review.done = true;
    assert.equal(confirmed.field.draftAccept(source.field.value), false);
  } finally {h.restore();}
}

module.exports = [
  whenPharmacy(collected("1084-2 checkPrescriptionRowDraft", checkPrescriptionRowDraft)),
  whenPharmacy(collected("1084-2 checkPrescriptionIncompleteDrug", checkPrescriptionIncompleteDrug)),
  whenPharmacy(collected("1084-2 checkPrescriptionPrepFollows", checkPrescriptionPrepFollows)),
  whenPharmacy(collected("1084-2 checkUsagePresetsPanel", checkUsagePresetsPanel)),
  whenPharmacy(collected("1084-2 checkPrescriptionNoCrossPatientCopy", checkPrescriptionNoCrossPatientCopy)),
  whenPharmacy(collected("1084-2 checkPrescriptionSharedPeriods", checkPrescriptionSharedPeriods)),
  whenPharmacy(collected("1084-2 checkPrescriptionPeriodRequests", checkPrescriptionPeriodRequests)),
  whenPharmacy(collected("1084-2 checkPrescriptionPeriodFollows", checkPrescriptionPeriodFollows)),
  whenPharmacy(collected("1084-2 checkPrescriptionPrnTotal", checkPrescriptionPrnTotal)),
  whenPharmacy(collected("1084-2 checkPrescriptionDoKeepsTyping", checkPrescriptionDoKeepsTyping)),
  whenPharmacy(collected("1084-2 checkPrescriptionRowsAreEdits", checkPrescriptionRowsAreEdits)),
  whenPharmacy(collected("1084-2 checkPrescriptionBandAndDo", checkPrescriptionBandAndDo)),
  whenPharmacy(collected("1084-2 checkPrescriptionReadsFollowDrugs", checkPrescriptionReadsFollowDrugs)),
  whenPharmacy(collected("1084-2 checkUsagePresetsImportLimits", checkUsagePresetsImportLimits)),
  whenPharmacy(collected("1084-2 checkPrescriptionRowsKeepFilledValues", checkPrescriptionRowsKeepFilledValues)),
  whenPharmacy(collected("1084-2 checkUsagePresetsEditAfterMove", checkUsagePresetsEditAfterMove)),
  whenPharmacy(collected("1084-2 checkPrescriptionDailyAndKind", checkPrescriptionDailyAndKind)),
];
