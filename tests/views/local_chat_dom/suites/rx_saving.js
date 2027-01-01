"use strict";
// Prescription entry (pharmacy): saving, usage recovery, focus and the usage preset editor.
const assert = require("node:assert/strict");
const {StubEvent, document, sandbox, content, find, findAll, button, settle} = require("../runtime");
const {RX_TEST_AM, RX_TEST_MEALS, RX_TEST_PRN, rxOfficial, rxElectronicLine, rxFillLine, rxChecked,
  rxOutlookEditor, rxOutlookReply, rxWorkspaceHarness, rxRps, rxPreviousRecord} = require("../rx_support");
const {collected, whenPharmacy} = require("../registry");

async function checkPrescriptionAutoValuesAfterSaving() {
  const h = rxWorkspaceHarness();
  try {
    h.answers["hc/pharmacy/prescriptions"] = {items: [], previous: [{prescription_id: 81, patient_id: 1,
      version: 2, issued_on: "2026-11-01", institution: "合成別院", department: ""}]};
    const form = h.run("rxForm")(1, null, () => {});
    const submit = async () => {await form.onsubmit({preventDefault() {}}); await settle();};
    await settle();
    h.type(form, "2028-02-26", form.querySelector('[name="issued_on"]'));
    const band = form.querySelector('[name="start_all"]');
    await rxFillLine(h, form, rxElectronicLine("合成薬A", {days: 2}));
    const add = async line => {
      const drug = form.grid.pendingRow();
      h.type(form, line.drug_name, drug.inputs.drug_name);
      await rxFillLine(h, form, line, drug);
      return form.grid.rpOf(drug);
    };
    const manual = await add(rxElectronicLine("合成薬B", {days: 2, drug_code: "690000002"}));
    h.type(form, "2028-02-28", manual.inputs.started_on);
    h.type(form, "2028-02-29", manual.inputs.ended_on);
    h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([RX_TEST_PRN]);
    const prn = await add(rxElectronicLine("合成薬C", {form: "2", times: 10, drug_code: "690000003"}));
    const additional = form.grid.insertRow(prn);
    await rxFillLine(h, form, rxElectronicLine("合成薬D", {form: "2", times: 10, amount: "0.5", drug_code: "690000004"}), additional);
    h.type(form, "2028-02-28", band);
    await submit();
    assert.ok(form.querySelector(".rx-do-next"));
    const created = h.created()[0][1].values;
    assert.equal(created.lines[0].ended_on, "2028-02-29");
    assert.equal(created.lines[2].times, 10);
    assert.equal(created.lines[2].dosage.amount, "1");
    h.type(form, "2028-02-29", band);
    await submit();
    assert.equal(h.updated().length, 0, "do not register with an unverified band date");
    assert.equal(form.grid.rps()[0].inputs.started_on.value, "2028-02-28");
    await h.applyBatch(button(form, "開始日を反映"));
    h.type(form, "12", form.grid.rps()[2].inputs.times);
    await submit();
    const updated = h.updated()[0][1].values.lines;
    assert.equal(updated[0].started_on, "2028-02-29");
    assert.equal(updated[0].ended_on, "2028-03-01");
    assert.equal(updated[1].started_on, "2028-02-28", "a typed date equal to the band's old value is still hand-entered");
    assert.equal(updated[1].ended_on, "2028-02-29");
    assert.equal(updated[2].dosage.amount, "1");
    assert.equal(updated[2].times, 12);
    assert.equal(updated[3].dosage.amount, "0.5", "an independent per-dose amount stays");
    assert.equal(updated[3].times, 12);
    h.type(form, "3", form.grid.rps()[0].inputs.days);
    h.type(form, "2", form.grid.rows()[2].inputs.amount);
    await submit();
    const edited = h.updated()[1][1].values.lines;
    assert.equal(edited[0].ended_on, "2028-03-02");
    assert.equal(edited[2].dosage.amount, "2");
    assert.equal(edited[2].times, 12);
    assert.ok(!Object.hasOwn(edited[2], "total_quantity"));
    const again = h.run("rxForm")(1, {...created, prescription_id: 50, patient_id: 1, version: 1}, () => {});
    await settle();
    h.type(again, "2028-03-01", again.querySelector('[name="start_all"]'));
    h.type(again, "3", again.grid.rps()[0].inputs.days);
    h.type(again, "12", again.grid.rps()[2].inputs.times);
    await settle();
    const stored = again.grid.collect().lines;
    assert.equal(stored[0].started_on, "2028-02-28");
    assert.equal(stored[0].ended_on, "2028-02-29");
    assert.equal(stored[2].times, 12);
    assert.equal(stored[2].dosage.amount, "1");
    assert.equal(stored[3].dosage.amount, "0.5");
  } finally {h.restore();}
}

async function checkPrescriptionAfterSaving() {
  const h = rxWorkspaceHarness();
  try {
    h.answers["hc/pharmacy/prescriptions"] = {items: [], previous: [{prescription_id: 81, patient_id: 1,
      version: 2, issued_on: "2026-11-01", institution: "合成別院", department: "", source_id: 5}]};
    const submit = async form => {await form.onsubmit({preventDefault() {}}); await settle();};
    const open = async (line = null) => {
      const record = line && {patient_id: 1, prescription_id: 50, institution: "合成医院", issued_on: "2026-12-01",
        version: 1, lines: [line]};
      const form = h.run("rxForm")(1, record, () => {});
      await settle();
      if (!record) h.type(form, "2026-12-01", form.querySelector('[name="issued_on"]'));
      return form;
    };
    for (const withExtra of [false, true]) {
      const fresh = await open();
      h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([RX_TEST_MEALS]);
      const drug = await rxFillLine(h, fresh, rxElectronicLine("合成薬A", {entry: RX_TEST_MEALS, amount: "2", days: 14}));
      if (withExtra) {
        h.type(fresh, "2/3", drug.more.single);
      }
      await submit(fresh);
      assert.ok(fresh.querySelector(".rx-do-next"));
      const saved = h.created().at(-1)[1].values.lines[0];
      assert.equal(saved.direction.code, RX_TEST_MEALS.code);
      assert.equal(saved.dosage.single, withExtra ? "2/3" : "");
      assert.ok(!Object.hasOwn(saved, "usage_read"));
      for (const form of [fresh, await open(saved)]) {
        const next = form.grid.rps()[0];
        h.type(form, "1日1回 朝食後", next.inputs.usage);
        await submit(form);
        assert.equal(next.values().direction.code, "");
        assert.equal(form.grid.rows()[0].more.single.value, saved.dosage.single);
        assert.match(content(form.querySelector(".form-problems")), /用法を候補から/);
        assert.equal(h.updated().length, 0);
      }
    }
    h.answers["hc/pharmacy/drug-search"] = {status: "active", more: 0, items: [{name: "合成注射薬", code: "610000001",
      code_system: "mhlw_medicine", unit: "管", form_code: "4", adopted: false, recent: false, generic: null}]};
    const fresh = await open(), rp = fresh.grid.rps()[0], row = fresh.grid.rows()[0];
    row.inputs.drug_name.focus();
    h.type(fresh, "合成注射");
    h.flush(); await settle();
    h.press(fresh, "ArrowDown");
    h.press(fresh, "Enter");
    const injection = {code: "3071000000000011", name: "１日１回　静脈注射　ワンショット／医療機関・医療従事者", per_day: 1, forms: ["5", "6", "9"], routes: ["intravenous", "central_venous"]};
    h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([injection]);
    assert.equal(rp.inputs.form.value, "", "the master form does not choose the prescribed form");
    await rxFillLine(h, fresh, rxElectronicLine("合成注射薬", {form: "5", entry: injection, amount: "10", unit: "管", drug_code: "610000001"}), row);
    h.type(fresh, "intravenous", rp.inputs.route);
    h.type(fresh, "合成指示", rp.inputs.administration);
    await submit(fresh);
    const line = h.created().at(-1)[1].values.lines[0];
    assert.equal(line.line_kind, "injection");
    assert.equal(line.kind_source, "manual");
    assert.equal(line.route, "intravenous");
    assert.equal(line.administration, "合成指示");
    assert.equal(line.dosage.amount, "10");
    assert.equal(line.dosage.unit, "管");
    assert.equal(fresh.grid.rows()[0].dataset.adopted, "0");
    assert.equal(fresh.grid.rows()[0].dataset.masterUnit, "管");
    for (const form of [fresh, await open(line)]) {
      const before = h.updated().length;
      h.type(form, "20", form.grid.rows()[0].inputs.amount);
      await submit(form);
      const edited = h.updated()[before][1].values.lines[0];
      assert.equal(edited.dosage.amount, "20");
      assert.equal(edited.dosage.unit, "管");
      assert.deepEqual(edited.direction, line.direction);
      for (const key of ["line_kind", "kind_source", "route", "administration"]) {
        assert.equal(edited[key], line[key], key);
      }
    }
    const asNeeded = await open(rxElectronicLine("合成薬B", {form: "2", times: 10, drug_code: "610000002",
      total_quantity: 10, total_unit: "錠"}));
    h.type(asNeeded, "2", asNeeded.grid.rows()[0].inputs.amount);
    const updates = h.updated().length;
    await submit(asNeeded);
    assert.equal(h.updated().length, updates + 1);
    assert.ok(!Object.hasOwn(h.updated().at(-1)[1].values.lines[0], "total_quantity"), "the new amount cannot carry a stale total");
    const prn = h.updated().at(-1)[1].values.lines[0];
    assert.equal(prn.line_kind, "prn");
    assert.equal(prn.times, 10);
    assert.equal(prn.per_day, null);
    const other = await open(line);
    h.type(other, "1日1回 朝", other.grid.rps()[0].inputs.usage);
    await submit(other);
    assert.equal(h.updated().length, updates + 1, "typing a new usage requires a new selection");
    assert.equal(other.grid.rps()[0].kind, "injection");
    const replaced = await open(line);
    h.type(replaced, "合成手入力錠", replaced.grid.rows()[0].inputs.drug_name);
    assert.equal(replaced.grid.rps()[0].kind, "injection");
    assert.equal(replaced.grid.rows()[0].inputs.drug_code.value, "");
    assert.ok(replaced.grid.rows()[0].amountCheck);
  } finally {h.restore();}
}

async function checkPrescriptionDailyCount() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    h.type(form, "2026-12-19", form.querySelector('[name="issued_on"]'));
    h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([RX_TEST_MEALS]);
    const row = await rxFillLine(h, form, rxElectronicLine("合成錠", {entry: RX_TEST_MEALS, amount: "6"}));
    const rp = rxRps(form)[0];
    const spare = form.grid.insertRow(rp, null, row);
    assert.equal(spare.inputs.amount.value, "");
    assert.equal(rp.inputs.per_day.value, "3");
    assert.equal(rp.inputs.per_day.readOnly, true);
    h.type(form, "2", row.more.single);
    assert.equal(row.inputs.amount.value, "6");
    await form.onsubmit({preventDefault() {}});
    const [line] = h.created()[0][1].values.lines;
    assert.equal(line.dosage.amount, "6");
    assert.equal(line.dosage.single, "2");
    assert.equal(line.per_day, 3);

    const pending = rxRps(form)[0], afterSave = form.grid.rows()[0];
    const correction = h.run("rxForm")(1, rxPreviousRecord({
      direction_masters: {[RX_TEST_MEALS.code]: RX_TEST_MEALS},
      lines: [rxElectronicLine("合成錠", {entry: RX_TEST_MEALS, per_day: null})],
      rp_numbers: [1], prep_groups: [], mixes: [],
    }), () => {});
    await settle();
    assert.equal(rxRps(correction)[0].inputs.per_day.readOnly, true);
    assert.equal(rxRps(correction)[0].values().per_day, 3);
    let finish;
    h.answers["hc/pharmacy/usage-candidates"] = () => new Promise(resolve => {finish = () => resolve(rxOfficial([RX_TEST_MEALS]));});
    h.type(form, "毎食", pending.inputs.usage);
    h.flush(); await settle();
    assert.equal(pending.inputs.per_day.value, "");
    assert.ok(!pending.inputs.per_day.readOnly);
    h.type(form, "2", pending.inputs.per_day);
    finish(); await settle();
    assert.equal(pending.inputs.per_day.value, "2");
    pending.querySelector(".rx-usage-choice").onclick();
    assert.equal(pending.inputs.per_day.value, "2", "choosing a conflicting result does not overwrite a manual count");
    assert.equal(afterSave.inputs.amount.value, "6");
    assert.equal(afterSave.more.single.value, "2");
    h.writes["pharmacy/prescription.preview"] = sent => sent.values.lines[0].per_day !== 3 ?
      {ok: false, data: {error: "invalid_fields", fields: ["lines.1.per_day"]}} : rxChecked(sent);
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.updated().length, 0);
    assert.equal(pending.inputs.per_day.getAttribute("aria-invalid"), "true");
    h.type(form, "3", pending.inputs.per_day);
    assert.equal(pending.inputs.per_day.readOnly, true);
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.updated()[0][1].values.lines[0].dosage.amount, "6");

    h.writes["pharmacy/prescription.preview"] = rxChecked;
    const count = {code: "2K7Z000000000000", name: "１日○回　うがい", forms: ["3", "6", "9"], specify_count: true, guide: true};
    h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([count]);
    const other = h.run("rxForm")(1, null, () => {});
    await settle();
    h.type(other, "2026-12-19", other.querySelector('[name="issued_on"]'));
    const drug = await rxFillLine(h, other, rxElectronicLine("合成うがい薬", {form: "3", entry: count, unit: "mL", amount: "50"}));
    const group = rxRps(other)[0], variable = group.inputs.per_day;
    const linked = group.directions.supplements.fields[0].input;
    assert.ok(document.activeElement === variable);
    h.type(other, "10", variable);
    assert.ok(h.run("rxProblems")(other).some(problem => problem.input === variable));
    h.type(other, "11", variable);
    assert.equal(linked.value, "1日11回");
    h.type(other, "12", variable);
    assert.equal(linked.value, "1日12回");
    h.type(other, "1日13回", linked);
    h.type(other, "14", variable);
    assert.equal(linked.value, "1日13回", "a hand-edited supplement stops following");
    h.type(other, "13", variable);
    assert.equal(drug.inputs.amount.value, "50");
    await other.onsubmit({preventDefault() {}});
    const sent = h.created().at(-1)[1].values.lines[0];
    assert.equal(sent.per_day, 13);
    assert.deepEqual(sent.direction.supplements, [{kind: "5", text: "1日13回"}]);
  } finally {h.restore();}
}

async function checkPrescriptionUsageRecovery() {
  const h = rxWorkspaceHarness();
  try {
    const editing = (...lines) => h.run("rxForm")(1, rxPreviousRecord({lines, rp_numbers: lines.map(l => l.rp_no),
      prep_groups: [], mixes: []}), () => {});
    const save = async form => {await settle(); await form.onsubmit({preventDefault() {}}); await settle();};
    const form = editing(rxElectronicLine("合成頓服", {form: "2", times: 10}));
    await settle();
    const rp = rxRps(form)[0], {usage} = rp.inputs;
    h.answers["hc/pharmacy/usage-candidates"] = () => {throw new Error("offline");};
    usage.focus(); h.type(form, "疼痛"); h.flush(); await settle();
    assert.match(content(rp.querySelector(".rx-usage-status")), /再検索/);
    assert.equal(rp.querySelector(".rx-usage-other"), null);
    await save(form);
    assert.equal(h.updated().length, 0);
    assert.equal(h.reviews.length, 0);
    assert.match(content(form.querySelector(".form-problems")), /用法を候補から/);
    h.answers["hc/pharmacy/usage-candidates"] = {items: [], master: {edition: "00000000", items: [RX_TEST_PRN]}};
    usage.focus(); h.press(form, "ArrowDown"); await settle();
    assert.match(content(rp.querySelector(".rx-usage-status")), /再検索/);
    assert.equal(rp.querySelector(".rx-usage-choice"), null);
    const listed = rxOfficial([RX_TEST_PRN]);
    listed.master.listed = true;
    h.answers["hc/pharmacy/usage-candidates"] = listed;
    h.press(form, "ArrowDown"); await settle();
    assert.ok(rp.querySelector(".rx-usage-choice"));
    assert.equal(rp.querySelector(".rx-usage-other"), null);
    h.press(form, "ArrowDown"); h.press(form, "Enter");
    assert.ok(document.activeElement === rp.inputs.times);
    assert.equal(rp.inputs.times.value, "10");
    await save(form);
    assert.equal(h.updated().length, 1);
    const sent = h.updated()[0][1].values.lines[0];
    assert.equal(sent.times, 10);
    assert.equal(sent.direction.code, RX_TEST_PRN.code);
    assert.equal(sent.per_day, null);
    const injection = editing(rxElectronicLine("合成注射", {form: "5", amount: "2.5", unit: "mL",
      route: "intravenous", administration: "合成の指示"}));
    await save(injection);
    assert.equal(h.updated().length, 2);
    const inj = h.updated().at(-1)[1].values.lines[0];
    assert.equal(inj.route, "intravenous");
    assert.equal(inj.administration, "合成の指示");
    assert.equal(inj.dosage.amount, "2.5");
    assert.equal(inj.dosage.unit, "mL");
    assert.equal(inj.direction.code, "0X0XXXXXXXXX0000");
    const a = rxElectronicLine("合成A", {amount: "2", unit: "包"});
    const b = rxElectronicLine("合成B", {rp_no: 2, drug_code: "690000002", amount: "8", unit: "g"});
    for (const move of [true, false]) {
      const both = editing(a, b), [target, from] = rxRps(both);
      await settle();
      if (move) both.grid.moveRow(both.grid.rows()[1], target); else both.grid.joinPrevious(from);
      const count = h.updated().length;
      await save(both);
      assert.equal(h.updated().length, count + 1);
      assert.deepEqual(h.updated().at(-1)[1].values.lines.map(l => [l.rp_no, l.dosage.amount, l.dosage.unit]),
        [[1, "2", "包"], [1, "8", "g"]]);
      const different = editing(a, rxElectronicLine("合成B", {rp_no: 2, entry: RX_TEST_MEALS, amount: "3", drug_code: "690000002"}));
      await settle();
      if (move) different.grid.moveRow(different.grid.rows()[1], rxRps(different)[0]);
      else different.grid.joinPrevious(rxRps(different)[1]);
      assert.deepEqual([...different.grid.collect().lines].map(l => [l.rp_no, l.direction.code, l.dosage.amount]),
        [[1, RX_TEST_AM.code, "2"], [2, RX_TEST_MEALS.code, "3"]]);
      assert.match(content(different), /一致する剤にだけ/);
    }
    const fresh = h.run("rxForm")(1, null, () => {});
    await settle();
    h.type(fresh, "2026-12-19", fresh.querySelector('[name="issued_on"]'));
    await rxFillLine(h, fresh, rxElectronicLine("合成薬B", {form: "2", times: 10}));
    await save(fresh);
    const saved = h.created().at(-1)[1].values.lines[0];
    assert.equal(saved.times, 10);
    assert.equal(saved.per_day, null);
    const reopened = editing(saved);
    await settle();
    h.type(reopened, "2", reopened.grid.rows()[0].inputs.amount);
    await save(reopened);
    const revised = h.updated().at(-1)[1].values.lines[0];
    assert.equal(revised.line_kind, "prn");
    assert.equal(revised.dosage.amount, "2");
    assert.equal(revised.times, 10);
    assert.equal(revised.per_day, null);
  } finally {h.restore();}
}

async function checkPrescriptionDoseKeepsChosenTimings() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    h.type(form, "2026-12-19", form.querySelector('[name="issued_on"]'));
    const row = await rxFillLine(h, form);
    const rp = rxRps(form)[0], box = rp.querySelector('[name="timing-morning"]');
    assert.deepEqual([...rp.values().timings], []);
    box.checked = true;
    box.dispatchEvent(new StubEvent("input", {bubbles: true}));
    h.type(form, "2", row.inputs.amount);
    h.flush(); await settle();
    assert.deepEqual([...rp.values().timings], ["morning"]);
    await form.onsubmit({preventDefault() {}}); await settle();
    const line = h.created().at(-1)[1].values.lines[0];
    assert.equal(line.dosage.amount, "2");
    assert.deepEqual(line.timings, ["morning"]);
    const again = h.run("rxForm")(1, rxPreviousRecord({lines: [line], rp_numbers: [1], prep_groups: [], mixes: []}), () => {});
    await settle();
    h.type(again, "4", again.grid.rows()[0].inputs.amount);
    assert.deepEqual([...rxRps(again)[0].values().timings], ["morning"]);
    await again.onsubmit({preventDefault() {}}); await settle();
    const revised = h.updated().at(-1)[1].values.lines[0];
    assert.deepEqual(revised.timings, ["morning"]);
    assert.equal(revised.direction.code, RX_TEST_AM.code);
    assert.equal(revised.dosage.amount, "4");
    const evening = {...RX_TEST_AM, name: "１日１回夕食後　服用", code: "1011040000000000"};
    h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([evening]);
    const edit = h.run("rxForm")(1, rxPreviousRecord({lines: [revised], rp_numbers: [1], prep_groups: [], mixes: []}), () => {});
    await settle();
    const changed = rxRps(edit)[0], before = h.updated().length, reviews = h.reviews.length;
    changed.inputs.usage.focus(); h.type(edit, evening.code); h.press(edit, "Enter"); await settle();
    assert.equal(changed.values().direction.code, evening.code);
    assert.deepEqual([...changed.values().timings], ["morning"], "selecting a code never silently rewrites manual timings");
    const retained = changed.checkInstructions();
    assert.ok(retained && !retained.hidden && !changed.detail.hidden);
    await edit.onsubmit({preventDefault() {}}); await settle();
    assert.match(content(edit.querySelector(".form-problems")), /前の指示を確認/);
    assert.equal(h.updated().length, before);
    assert.equal(h.reviews.length, reviews);
    retained.onclick();
    h.writes["pharmacy/prescription.preview"] = body => {
      assert.deepEqual(body.values.lines[0].timings, ["morning"]);
      assert.equal(body.values.lines[0].direction.code, evening.code);
      return {ok: false, status: 400, data: {error: "invalid_fields", fields: ["lines.1.timings"]}};
    };
    await edit.onsubmit({preventDefault() {}}); await settle();
    assert.equal(h.updated().length, before);
    assert.equal(h.reviews.length, reviews);
    assert.match(content(edit.querySelector(".form-problems")), /服用時点が用法と合いません/);
    delete h.writes["pharmacy/prescription.preview"];
    for (const time of ["morning", "evening"]) {
      const field = changed.querySelector('[name="timing-' + time + '"]');
      field.checked = time === "evening";
      field.dispatchEvent(new StubEvent("input", {bubbles: true}));
    }
    await edit.onsubmit({preventDefault() {}}); await settle();
    assert.equal(h.updated().length, before + 1);
    const corrected = h.updated().at(-1)[1].values.lines[0];
    assert.deepEqual(corrected.timings, ["evening"]);
    assert.equal(corrected.direction.code, evening.code);
    assert.equal(corrected.dosage.amount, "4");
    assert.ok(!h.posts.some(([path]) => path.endsWith("usage.preview")));
  } finally {h.restore();}
}

// Review (CodeRabbit, fourth pass and second-model review) 2026-12-20: a candidate chosen again replaces the breakdown the
// usage before filled (a typed value stays); a failed read takes back the kind the usage before gave.
async function checkPrescriptionCandidateReplacesFilled() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    h.type(form, "2026-12-19", form.querySelector('[name="issued_on"]'));
    h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([RX_TEST_MEALS]);
    const row = await rxFillLine(h, form, rxElectronicLine("合成薬", {entry: RX_TEST_MEALS, amount: "3"}));
    const rp = rxRps(form)[0], {usage, per_day: count} = rp.inputs;
    assert.equal(count.value, "3");
    usage.focus();
    usage.listeners.compositionstart();
    h.type(form, "変更中", usage);
    usage.value = RX_TEST_MEALS.name;
    usage.listeners.compositionend();
    assert.equal(rp.values().direction.code, RX_TEST_MEALS.code, "cancelled composition preserves the selection");
    h.type(form, "朝", usage);
    assert.equal(count.value, "");
    assert.equal(count.readOnly, false);
    assert.equal(rp.values().direction.code, "");
    h.flush(); await settle();
    const stale = rp.querySelector(".rx-usage-choice");
    h.answers["hc/pharmacy/usage-candidates"] = () => {throw new Error("offline");};
    h.type(form, "朝食後", usage); h.flush(); await settle();
    stale.onclick();
    assert.equal(usage.value, "朝食後");
    assert.equal(count.value, "");
    assert.equal(rp.values().direction.code, "");
    h.answers["hc/pharmacy/usage-candidates"] = rxOfficial();
    h.press(form, "ArrowDown"); await settle();
    rp.querySelector(".rx-usage-choice").onclick();
    assert.equal(usage.value, RX_TEST_AM.name);
    assert.equal(count.value, "1");
    assert.equal(row.inputs.amount.value, "3");
    await form.onsubmit({preventDefault() {}}); await settle();
    const line = h.created().at(-1)[1].values.lines[0];
    assert.equal(line.per_day, 1);
    assert.equal(line.direction.code, RX_TEST_AM.code);
    assert.equal(line.usage, RX_TEST_AM.name);
    assert.equal(line.dosage.amount, "3");
  } finally {h.restore();}
}

// Review (CodeRabbit, fourth pass) 2026-12-20: a number and Enter pressed twice takes the number from the latest answer; the
// older answer neither takes it nor closes the list of the newer.
async function checkPrescriptionNumberEnterTwice() {
  const h = rxWorkspaceHarness();
  try {
    for (const oldFirst of [true, false]) {
      const pending = [];
      h.answers["hc/pharmacy/usage-candidates"] = ({q}) => q === "4" ?
        new Promise(resolve => pending.push(resolve)) : rxOfficial();
      const form = h.run("rxForm")(1, null, () => {});
      await settle();
      const rp = rxRps(form)[0], {usage} = rp.inputs;
      h.type(form, "1", rp.inputs.form);
      usage.focus(); h.type(form, "4");
      assert.ok(h.press(form, "Enter").stopped);
      assert.ok(h.press(form, "Enter").stopped);
      assert.equal(pending.length, 2);
      for (const index of oldFirst ? [0, 1] : [1, 0]) {
        pending[index](rxOfficial([], [{number: 4, text: index ? "朝食後" : "旧指示"}]));
        await settle();
        assert.equal(usage.value, oldFirst && !index ? "4" : "朝食後");
        assert.equal(rp.values().direction.code, "");
        assert.ok(document.activeElement === usage);
      }
      h.press(form, "ArrowDown"); h.press(form, "Enter");
      assert.equal(usage.value, RX_TEST_AM.name);
      assert.equal(rp.values().direction.code, RX_TEST_AM.code);
      assert.equal(h.reviews.length, 0);
      assert.equal(h.created().length, 0);
    }
  } finally {h.restore();}
}

// Review (CodeRabbit, fourth pass) 2026-12-20: joined from its usage field, the focus goes to the usage of the rp joined.
async function checkPrescriptionJoinKeepsFocus() {
  const h = rxWorkspaceHarness();
  try {
    const lines = [rxElectronicLine("見本錠H 5mg"), rxElectronicLine("見本錠J 5mg", {rp_no: 2, drug_code: "690000002"})];
    const old = rxPreviousRecord({lines, rp_numbers: [1, 2], prep_groups: [], mixes: []});
    const form = h.run("rxForm")(1, old, () => {});
    await settle();
    const [rp1, rp2] = rxRps(form);
    const usage2 = rp2.querySelector('[name="usage"]');
    usage2.focus();
    form.grid.openRpMenu(rp2, usage2);
    findAll(form, node => node.getAttribute?.("role") === "menuitem" && /前の剤とまとめる/.test(content(node)))[0].onclick();
    assert.equal(rxRps(form).length, 1);
    // Compared as a truth value: a failed comparison of two elements would print the whole fake DOM.
    assert.ok(document.activeElement === rp1.querySelector('[name="usage"]'), "the focus goes to the usage of the rp joined");
  } finally {h.restore();}
}

// Second-model review 2026-12-20: the only drug of an rp taken out and brought back is read again at save, so the daily
// amount the read filled comes back (the usage did not change).
async function checkPrescriptionUndoRpReadsAgain() {
  const h = rxWorkspaceHarness();
  try {
    const lines = [rxElectronicLine("見本錠H 5mg"), rxElectronicLine("見本錠J 5mg", {rp_no: 2, drug_code: "690000002"})];
    const old = rxPreviousRecord({lines, rp_numbers: [1, 2], prep_groups: [], mixes: []});
    const form = h.run("rxForm")(1, old, () => {});
    await settle();
    const row = form.grid.rows()[0];
    h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([RX_TEST_MEALS]);
    const replacement = rxElectronicLine("見本錠H 5mg", {entry: RX_TEST_MEALS, amount: "3"});
    h.type(form, "", rxRps(form)[0].inputs.per_day);
    await rxFillLine(h, form, replacement, row);
    form.grid.removeRow(row);
    assert.equal(rxRps(form).length, 1);
    form.grid.undo();
    assert.equal(row.inputs.amount.value, "3");
    const before = h.posts.length;
    await form.onsubmit({preventDefault() {}});
    await settle();
    const posts = h.posts.slice(before);
    assert.ok(posts.findIndex(([path]) => path.endsWith("prescription.preview")) >= 0);
    for (const [, body] of [posts.find(([path]) => path.endsWith("prescription.preview")), h.updated().at(-1)]) {
      const [line] = body.values.lines;
      assert.deepEqual(line.dosage, replacement.dosage);
      assert.deepEqual(line.direction, replacement.direction);
      assert.equal(line.per_day, 3);
    }
  } finally {h.restore();}
}

// Review (CodeRabbit, fourth pass) 2026-12-20: what is typed into a correction while it is saved stays, and is saved next at the
// version the save gave; taking a preset out says that the patient's previous use still shows.
async function checkUsagePresetsTypedWhileSaving() {
  const h = rxWorkspaceHarness();
  try {
    const row = (id, text, version = 1) => ({preset_id: id, number: id, text, reading: "", line_kind: "regular", timings: ["morning"], per_day: 1,
      interval_days: null, sort_order: id, active: 1, version, use_count: 0, updated_at: 1796000000, updated_by_name: "合成 五月"});
    h.answers["hc/pharmacy/usage-presets"] = {items: [row(1, "1日1回 朝食後")], digest: "d".repeat(64)};
    let release = null;
    h.writes["pharmacy/usage-preset.update"] = body => new Promise(resolve => {
      release = () => resolve({ok: true, data: {record: {...row(1, body.text, body.expected_version + 1)}}});
    });
    h.writes["pharmacy/usage-preset.remove"] = body => ({ok: true, data: {record: {...row(1, "1日1回 朝食後", body.expected_version + 1), active: 0}}});
    const panel = h.run("usagePresetsPanel")(() => true, sandbox.api);
    await settle();
    findAll(panel, node => node.tagName === "button" && node.getAttribute?.("aria-label") === "1日1回 朝食後を直す")[0].onclick();
    await settle();
    const edit = panel.querySelector(".rx-preset-edit"), text = edit.querySelector('[name="text"]');
    h.type(panel, "1日1回 朝食後（一）", text);
    const saving = edit.onsubmit({preventDefault() {}});
    await settle();
    h.type(panel, "1日1回 朝食後（二）", text);
    release();
    await saving;
    await settle();
    const still = panel.querySelector(".rx-preset-edit");
    assert.ok(still, "the correction typed on while it was saved stays open");
    assert.equal(still.querySelector('[name="text"]').value, "1日1回 朝食後（二）", "what was typed after the save stays");
    const again = still.onsubmit({preventDefault() {}});
    await settle();
    const sent = h.posts.filter(([path]) => String(path).endsWith("usage-preset.update"));
    assert.equal(sent.at(-1)[1].expected_version, 2, "the next save is at the version the save gave");
    release();
    await again;
    await settle();
    findAll(panel, node => node.tagName === "button" && /を外す$/.test(node.getAttribute?.("aria-label") || ""))[0].onclick();
    await settle();
    assert.match(content(panel), /を外しました/);
    assert.doesNotMatch(content(panel), /前回として番号なしで出ます/, "removed numbers do not become historical suggestions");
  } finally {h.restore();}
}

async function checkUsagePresetDrafts() {
  const h = rxWorkspaceHarness();
  try {
    const row = (id, text) => ({preset_id: id, number: id, text, reading: "", line_kind: "regular", timings: ["morning"], per_day: 1,
      interval_days: null, sort_order: id, active: 1, version: 1, use_count: 0});
    const items = [row(1, "合成朝"), row(2, "合成昼")];
    h.answers["hc/pharmacy/usage-presets"] = {items, digest: "d".repeat(64)};
    const panel = h.run("usagePresetsPanel")(() => true, sandbox.api);
    await settle();
    const open = text => findAll(panel, node => node.getAttribute?.("aria-label") === text + "を直す")[0].onclick();
    const dirty = form => h.run("hasEditors")(form);
    const change = (form, key, value) => h.type(form, value, form.querySelector('[name="' + key + '"]'));
    await open("合成朝");
    const form = panel.querySelector(".rx-preset-edit");
    change(form, "number", "2");
    change(form, "text", "合成訂正");
    h.writes["pharmacy/usage-preset.update"] = () => ({ok: false, data: {error: "invalid_fields", fields: ["number"]}});
    await form.onsubmit({preventDefault() {}});
    assert.match(content(form), /ほかの用法で使っています/);
    h.review(() => false);
    await open("合成昼");
    assert.match(h.reviews.at(-1).title, /未保存/);
    assert.ok(panel.querySelector(".rx-preset-edit") === form);
    assert.equal(form.querySelector('[name="text"]').value, "合成訂正");
    change(form, "number", "1");
    let finish;
    h.writes["pharmacy/usage-preset.update"] = body => new Promise(resolve => {
      finish = () => {
        items[0] = {...items[0], text: body.text, version: 2};
        resolve({ok: true, data: {record: items[0]}});
      };
    });
    const saving = form.onsubmit({preventDefault() {}});
    await settle();
    change(form, "text", "合成朝");
    finish();
    await saving;
    assert.ok(dirty(form), "typing the old value during a save still differs from what was saved");
    await open("合成昼");
    assert.ok(panel.querySelector(".rx-preset-edit") === form);
    change(form, "text", "合成訂正");
    assert.equal(dirty(form), false, "the new baseline is the submitted correction");
    await open("合成昼");
    assert.ok(panel.querySelector(".rx-preset-edit") !== form);
    await button(panel, "＋ 検索語を追加").onclick();
    const adder = panel.querySelector(".rx-preset-add");
    change(adder, "number", "3");
    change(adder, "text", "合成追加");
    assert.ok(dirty(adder));
    h.writes["pharmacy/usage-preset.create"] = () => ({ok: true, data: {record: row(3, "合成追加")}});
    await adder.onsubmit({preventDefault() {}});
    assert.equal(dirty(adder), false);
  } finally {h.restore();}
}

// Review (CodeRabbit, third pass) 2026-12-20: a saved correction closes only the form that sent it.
async function checkUsagePresetsSaveKeepsOtherEdit() {
  const h = rxWorkspaceHarness();
  try {
    const row = (id, text) => ({preset_id: id, number: id, text, reading: "", line_kind: "regular", timings: ["morning"], per_day: 1,
      interval_days: null, sort_order: id, active: 1, version: 1, use_count: 0, updated_at: 1796000000, updated_by_name: "合成 五月"});
    h.answers["hc/pharmacy/usage-presets"] = {items: [row(1, "1日1回 朝食後"), row(2, "1日1回 昼食後")], digest: "d".repeat(64)};
    let release = null;
    h.writes["pharmacy/usage-preset.update"] = body => new Promise(resolve => {
      release = () => resolve({ok: true, data: {record: {...row(1, body.text), version: 2}}});
    });
    const panel = h.run("usagePresetsPanel")(() => true, sandbox.api);
    await settle();
    const open = text => findAll(panel, node => node.tagName === "button" && node.getAttribute?.("aria-label") === `${text}を直す`)[0].onclick();
    await open("1日1回 朝食後");
    const first = panel.querySelector(".rx-preset-edit");
    h.type(panel, "1日1回 朝食後（直した）", first.querySelector('[name="text"]'));
    const saving = first.onsubmit({preventDefault() {}});
    await settle();
    await open("1日1回 昼食後");
    h.type(panel, "1日1回 昼食後（入力中）", panel.querySelector(".rx-preset-edit").querySelector('[name="text"]'));
    release();
    await saving;
    await settle();
    const still = panel.querySelector(".rx-preset-edit");
    assert.ok(still, "the correction opened on another row stays open");
    assert.equal(still.querySelector('[name="text"]').value, "1日1回 昼食後（入力中）", "what is typed in it stays");
  } finally {h.restore();}
}

// Review (CodeRabbit, third pass) 2026-12-20: the first read of the list, answered late, never replaces the list read after
// a save.
async function checkUsagePresetsFirstLoadLate() {
  const h = rxWorkspaceHarness();
  try {
    const listing = text => ({items: [{preset_id: 5, number: 5, text, reading: "", line_kind: "", timings: [], per_day: null, interval_days: null,
      sort_order: 1, active: 1, version: 1, use_count: 0, updated_at: 1796000000, updated_by_name: "合成 五月"}], digest: "d".repeat(64)});
    let firstRead = null, reads = 0;
    h.answers["hc/pharmacy/usage-presets"] = () => ++reads === 1 ?
      new Promise(resolve => {firstRead = () => resolve(listing("合成 古い一覧の用法"));}) : listing("合成 足した用法");
    h.writes["pharmacy/usage-preset.create"] = body => ({ok: true, data: {record: {preset_id: 5, number: body.number, text: body.text}}});
    const panel = h.run("usagePresetsPanel")(() => true, sandbox.api);
    await settle();
    await button(panel, "＋ 検索語を追加").onclick();
    const adder = panel.querySelector(".rx-preset-add");
    h.type(panel, "5", adder.querySelector('[name="number"]'));
    h.type(panel, "合成 足した用法", adder.querySelector('[name="text"]'));
    await adder.onsubmit({preventDefault() {}});
    await settle();
    const list = panel.querySelector(".rx-preset-list");
    assert.match(content(list), /合成 足した用法/);
    firstRead();
    await settle();
    assert.match(content(list), /合成 足した用法/, "the first read answered late never replaces the list read after the save");
    assert.doesNotMatch(content(list), /合成 古い一覧の用法/);
  } finally {h.restore();}
}

// Review (CodeRabbit, third pass) 2026-12-20: the next usage typed while an addition is saved is not cleared by its answer.
async function checkUsagePresetsAddKeepsNext() {
  const h = rxWorkspaceHarness();
  try {
    h.answers["hc/pharmacy/usage-presets"] = {items: [], digest: "d".repeat(64)};
    let release = null;
    h.writes["pharmacy/usage-preset.create"] = body => new Promise(resolve => {
      release = () => resolve({ok: true, data: {record: {preset_id: 1, number: body.number, text: body.text}}});
    });
    const panel = h.run("usagePresetsPanel")(() => true, sandbox.api);
    await settle();
    await button(panel, "＋ 検索語を追加").onclick();
    const adder = panel.querySelector(".rx-preset-add");
    const number = adder.querySelector('[name="number"]'), text = adder.querySelector('[name="text"]');
    h.type(panel, "101", number);
    h.type(panel, "合成 最初の用法", text);
    const saving = adder.onsubmit({preventDefault() {}});
    await settle();
    h.type(panel, "102", number);
    h.type(panel, "合成 次の用法", text);
    release();
    await saving;
    await settle();
    assert.equal(number.value, "102", "the number typed while the first was saved stays");
    assert.equal(text.value, "合成 次の用法", "the usage typed while the first was saved stays");
    assert.match(content(panel), /番号 101「合成 最初の用法」を足しました/);
  } finally {h.restore();}
}

// Review (CodeRabbit, third pass) 2026-12-20: the answer to an older file's import never speaks over the review of the file
// chosen after it; the list is still read again.
async function checkUsagePresetsOldImportQuiet() {
  const h = rxWorkspaceHarness();
  try {
    h.answers["hc/pharmacy/usage-presets"] = {items: [], digest: "d".repeat(64)};
    h.writes["pharmacy/usage-preset.preview"] = body => ({ok: true, data: body.lines[0].startsWith("1,") ?
      {digest: "a".repeat(64), rows: [{line: 1, number: 1, text: "合成 古い", reading: "", existing: false}]} :
      {digest: "b".repeat(64), rows: [{line: 1, number: 2, text: "合成 新しい", reading: "", existing: false}]}});
    let release = null;
    h.writes["pharmacy/usage-preset.import"] = () => new Promise(resolve => {
      release = () => resolve({ok: false, status: 409, data: {error: "version_conflict"}});
    });
    const panel = h.run("usagePresetsPanel")(() => true, sandbox.api);
    await settle();
    const fileInput = find(panel, node => node.tagName === "input" && node.type === "file");
    const choose = async (name, text) => {
      const bytes = new TextEncoder().encode(text);
      fileInput.files = [{name, size: bytes.length, arrayBuffer: async () => bytes.buffer}];
      await fileInput.onchange();
      await settle();
    };
    await choose("古い.csv", "1,合成 古い\n");
    const importing = button(panel, "この内容で取り込む").onclick();
    await settle();
    assert.equal(button(panel, "やめる").disabled, true, "a submitted file can no longer be cancelled");
    await choose("新しい.csv", "2,合成 新しい\n");
    assert.match(content(panel.querySelector(".rx-preset-review")), /新しい\.csv[\s\S]*お待ちください/);
    assert.equal(button(panel, "この内容で取り込む").disabled, true, "the new review waits for the other write");
    await button(panel, "この内容で取り込む").onclick();
    assert.equal(h.posts.filter(([path]) => path.endsWith("usage-preset.import")).length, 1);
    const listReads = h.reads.filter(([kind]) => kind === "hc/pharmacy/usage-presets").length;
    release();
    await importing;
    await settle();
    assert.match(content(panel), /新しい\.csv/, "the newer file's review stays");
    assert.doesNotMatch(content(panel.querySelector(".rx-preset-message")), /ほかの人が先に/,
      "the older file's refusal is not said over the newer file's review");
    assert.match(content(panel), /古い\.csv.*取り込んでいません/, "the older result names its file outside the new review");
    assert.equal(button(panel, "この内容で取り込む").disabled, false, "the newer file can still be imported");
    assert.ok(h.reads.filter(([kind]) => kind === "hc/pharmacy/usage-presets").length > listReads, "the list is read again");
  } finally {h.restore();}
}

async function checkUsagePresetsReviewConcurrentEdit() {
  const h = rxWorkspaceHarness();
  try {
    let row = {preset_id: 1, number: 1, text: "合成 元", reading: "", line_kind: "", timings: [], per_day: null,
      interval_days: null, sort_order: 1, active: 1, version: 1};
    h.answers["hc/pharmacy/usage-presets"] = () => ({items: [row], digest: "d".repeat(64)});
    h.writes["pharmacy/usage-preset.preview"] = () => ({ok: true, data: {digest: "a".repeat(64),
      rows: [{line: 1, number: 1, text: "合成 CSV", reading: "", existing: true}]}});
    h.writes["pharmacy/usage-preset.import"] = () => {
      row = {...row, version: 2, text: "合成 CSV"};
      return {ok: true, data: {record: {updated: 1}}};
    };
    h.writes["pharmacy/usage-preset.update"] = body => {
      if (body.expected_version !== row.version) return {ok: false, status: 409, data: {error: "version_conflict"}};
      row = {...row, text: body.text, version: row.version + 1};
      return {ok: true, data: {record: row}};
    };
    const panel = h.run("usagePresetsPanel")(() => true, sandbox.api);
    await settle();
    await button(panel, "直す").onclick();
    const form = panel.querySelector(".rx-preset-edit");
    h.type(panel, "合成 手入力", form.querySelector('[name="text"]'));
    const file = panel.querySelector(".rx-preset-file"), bytes = new TextEncoder().encode("1,合成 CSV\n");
    file.files = [{name: "上書き.csv", size: bytes.length, arrayBuffer: async () => bytes.buffer}];
    await file.onchange();
    await button(panel, "この内容で取り込む").onclick();
    await settle();
    assert.match(content(panel), /上書き\.csv.*取り込みました/);
    const updates = () => h.posts.filter(([path]) => path.endsWith("usage-preset.update"));
    const checkBlocked = async text => {
      assert.equal(panel.querySelector(".rx-preset-edit"), form);
      assert.equal(form.querySelector('[name="text"]').value, "合成 手入力");
      assert.ok(content(form).includes(text));
      assert.equal(button(form, "保存する").disabled, true);
      const count = updates().length;
      await form.onsubmit({preventDefault() {}});
      assert.equal(updates().length, count, "Enter cannot bypass review");
    };
    await checkBlocked("合成 CSV");
    await button(form, "最新の内容を確認した").onclick();
    assert.equal(updates().length, 0, "acknowledging does not save");
    row = {...row, version: 3, text: "合成 別タブ"};
    await form.onsubmit({preventDefault() {}});
    assert.equal(updates()[0][1].expected_version, 2);
    await checkBlocked("合成 別タブ");
    await button(form, "最新の内容を確認した").onclick();
    await form.onsubmit({preventDefault() {}});
    assert.equal(updates()[1][1].expected_version, 3);
    assert.equal(row.text, "合成 手入力");
  } finally {h.restore();}
}

async function checkNextRegularSave() {
  async function save(expand) {
    const h = rxWorkspaceHarness({pharmacist: true});
    try {
      const {form, node, open, grid} = await rxOutlookEditor(h);
      document.body.append(form);
      const amount = grid.rows()[0].inputs.amount;
      h.type(form, "", amount);
      if (expand) {
        await open();
        assert.match(content(node), /必要な欄を確認/);
        assert.equal(h.posts.length, 0);
      }
      await form.onsubmit({preventDefault() {}});
      assert.equal(h.reviews.length, 0);
      assert.equal(amount.getAttribute("aria-invalid"), "true");
      // #1977: a single fixable field takes the focus directly instead of the summary.
      assert.ok(document.activeElement === amount);
      const required = document.activeElement.getAttribute("aria-label");
      assert.match(required, /用量|1日量/);
      h.type(form, "1", amount);
      h.writes["pharmacy/prescription.preview"] = body => rxChecked(body, body.next_regular_outlook ?
        {next_regular_outlook: rxOutlookReply(body)} : {});
      let checked, shown;
      h.review(async options => {
        const field = options.fields.find(([name]) => name === "次回の定期");
        const rendered = field[2]();
        const box = options.controls.map(item => item.querySelector('[name="confirm_periods"]')).find(Boolean);
        checked = box.checked;
        if (expand) {
          node.open = true;
          await node.ontoggle();
          shown = content(rendered);
        }
        assert.equal(box.checked, checked);
        return options.collect();
      });
      await form.onsubmit({preventDefault() {}});
      if (expand) assert.match(shown, /次回に照合する/);
      assert.equal(h.reviews.length, 1);
      assert.equal(h.created().length, 1);
      const {request_key, ...sent} = h.created()[0][1];
      assert.doesNotMatch(JSON.stringify(sent), /next_regular_outlook|candidate_if_same_composition/);
      form.remove();
      return {sent, required};
    } finally {h.restore();}
  }
  assert.deepEqual(await save(true), await save(false));
}

// #1793 L01/L02派生。無変更の定期で見通しを開かず、選択・表示だけを変える。
async function checkRegularDisplayOnly() {
  const h = rxWorkspaceHarness();
  try {
    const source = rxPreviousRecord({lines: rxPreviousRecord().lines.slice(0, 2).map((line, i) =>
      ({...line, rp_no: i + 1, one_pack: null})), rp_numbers: [1, 2], prep_groups: [], mixes: []});
    const form = h.run("rxForm")(1, source, () => assert.fail("閲覧中に保存"));
    const {grid} = form;
    await settle();
    button(form, "処方内容").click();
    assert.equal(grid.rows()[1].inputs.drug_name.value, "見本錠B 10mg");
    h.flush(); await settle();
    const counts = () => [h.reads.length, h.posts.length, h.reviews.length];
    const before = counts(), values = JSON.stringify(grid.collect());
    const unchanged = async () => {
      h.flush(); await settle();
      assert.deepEqual(counts(), before);
      assert.ok(!form.querySelector(".rx-next-regular").open);
      assert.equal(JSON.stringify(grid.collect()), values);
      assert.equal(form.dataset.unsaved, undefined);
    };
    grid.rows()[1].op.click();
    form.querySelector(".rx-menu-item").click();
    assert.equal(grid.readSelection().selected.length, 1);
    await unchanged();
    for (const [label, view] of [["調剤別", "prep"], ["服用・投与", "dose"], ["処方順", "order"]]) {
      button(form, label).click();
      assert.equal(form.querySelector(".rx-lines").dataset.rxView, view);
      await unchanged();
    }
    assert.equal(h.posts.some(([path, sent]) => !path.endsWith("prescription.preview") || sent.next_regular_outlook), false);
  } finally {h.restore();}
}

async function checkMixedRetry(pharmacist, conflict) {
  const h = rxWorkspaceHarness({pharmacist}), crypto = sandbox.crypto, saved = [];
  const form = h.run("rxForm")(1, null, record => saved.push(record));
  document.body.append(form);
  try {
    sandbox.crypto = {randomUUID: () => "11111111-1111-4111-8111-000000000001"};
    await settle();
    const issued = form.querySelector('[name="issued_on"]');
    h.type(form, "2027-01-10", issued);
    issued.dispatchEvent(new StubEvent("change", {bubbles: true}));
    await rxFillLine(h, form, rxElectronicLine("合成薬D", {drug_code: "690000004"}));
    const create = "pharmacy/prescription.create";
    h.writes[create] = () => ({unknown: true});
    const submit = () => form.onsubmit({preventDefault() {}});
    await submit();
    await settle();
    const resend = form.querySelector(".rx-resend");
    assert.equal(form.dataset.rxStatus, "unknown");
    assert.ok(!resend.hidden && h.created()[0][1].request_key);
    await submit();
    assert.equal(h.created().length, 1);
    assert.equal(saved.length, 0);
    if (conflict) h.writes[create] = () => ({ok: false, status: 409, data: {error: "version_conflict"}});
    else delete h.writes[create];
    await resend.onclick();
    await settle();
    assert.equal(h.reviews.length, 1);
    assert.equal(h.created().length, 2);
    assert.deepEqual(h.created()[0], h.created()[1]);
    assert.equal(saved.length, conflict ? 0 : 1);
    assert.ok(resend.hidden);
    if (conflict) {
      assert.match(content(form.querySelector(".rx-next")), /再登録せず、処方履歴を確認/);
      await submit();
      assert.equal(h.created().length, 2);
    }
    assert.equal(h.updated().length, 0);
  } finally {
    if (crypto === undefined) delete sandbox.crypto; else sandbox.crypto = crypto;
    form.remove();
    h.restore();
  }
}


async function checkReceiptLinkedCreateAndListReturn() {
  const h = rxWorkspaceHarness(), crypto = sandbox.crypto, saved = [], moves = [];
  const history = h.run("rxHistory")(1, () => true);
  const originalSetScreen = sandbox.setScreen;
  document.body.append(history);
  try {
    sandbox.crypto = {randomUUID: () => "11111111-1111-4111-8111-000000000001"};
    sandbox.setScreen = async (key, options) => {moves.push([key, options]);};
    const resume = {origin: "receipt-entry-backlog", receipt: 17, version: 4, filter: "", index: 0, order: [17, 18],
      actor: 1, scope: "all"};
    const receipt = {receipt_id: 17, patient_id: 1, version: 4, received_at: "2027-01-10T09:00", channel: "fax",
      channelLabel: "FAX", institution: "合成医院", prescriber: "合成 医", issued_on: "2027-01-08", entryReturn: resume};
    history.openReceipt(receipt);
    await settle();
    const form = history.querySelector(".rx-workspace");
    assert.ok(form);
    assert.equal(form.querySelector('[name="received_at"]').value, receipt.received_at);
    h.type(form, "2027-01-08", form.querySelector('[name="issued_on"]'));
    await rxFillLine(h, form, rxElectronicLine("合成薬D", {drug_code: "690000004"}));
    const create = "pharmacy/prescription.create";
    h.writes[create] = sent => {
      assert.equal(sent.receipt, 17);
      assert.equal(sent.expected_receipt_version, 4);
      assert.ok(sent.request_key);
      assert.equal(sent.values.received_at, receipt.received_at);
      const record = {...sent.values, prescription_id: 50, patient_id: 1, version: 1,
        lines: sent.values.lines || [], prep_groups: sent.values.prep_groups || [], mixes: sent.values.mixes || [],
        rp_numbers: (sent.values.lines || []).map(line => line.rp_no), entry_method: "manual",
        period_confirmed_by: null, period_confirmed_at: null};
      return {ok: true, data: {record, linked_receipt: {receipt_id: 17, patient_id: 1, prescription_id: 50,
        version: 5, received_at: receipt.received_at}}};
    };
    await form.onsubmit({preventDefault() {}});
    await settle();
    const confirmation = JSON.stringify(h.reviews.at(-1)?.fields || []);
    assert.match(confirmation, /受取の紐付け/);
    assert.match(confirmation, /受取番号 17/);
    assert.match(confirmation, /合成医院/);
    assert.equal(saved.length, 0, "rxForm itself does not own the history notice");
    assert.equal(h.created().length, 1);
    const back = button(history, "受取一覧へ戻る");
    assert.ok(back, "the receipt-origin save offers the list return before the dispensing board");
    assert.ok(button(history, "登録した処方を調剤ボードで開く"));
    await back.onclick();
    assert.equal(JSON.stringify(moves.at(-1)), JSON.stringify(["pharmacy.office", {receiptBacklog: resume, chartReturn: true}]));
    assert.equal(h.posts.filter(([path]) => path.endsWith("prescription.create")).length, 1,
      "the receipt-origin flow writes only the one saved prescription");
    assert.equal(h.posts.filter(([path]) => path.endsWith("receipt.link")).length, 0,
      "the atomic create does not issue a second link write");
  } finally {
    if (crypto === undefined) delete sandbox.crypto; else sandbox.crypto = crypto;
    sandbox.setScreen = originalSetScreen;
    history.remove();
    h.restore();
  }
}

module.exports = [
  whenPharmacy(collected("1793 独立した定期を表示・選択", checkRegularDisplayOnly)),
  whenPharmacy(collected("1793 事務の再送成功", () => checkMixedRetry(false, false))),
  whenPharmacy(collected("1793 事務の再送競合", () => checkMixedRetry(false, true))),
  whenPharmacy(collected("1793 薬剤師の再送成功", () => checkMixedRetry(true, false))),
  whenPharmacy(collected("1793 薬剤師の再送競合", () => checkMixedRetry(true, true))),
  whenPharmacy(collected("1949 receipt-linked create and list return", checkReceiptLinkedCreateAndListReturn)),
  whenPharmacy(collected("1887 checkNextRegularSave", checkNextRegularSave)),
  whenPharmacy(collected("1084-2 checkPrescriptionDailyCount", checkPrescriptionDailyCount)),
  whenPharmacy(collected("1084-2 checkPrescriptionUsageRecovery", checkPrescriptionUsageRecovery)),
  whenPharmacy(collected("1084-2 checkPrescriptionAfterSaving", checkPrescriptionAfterSaving)),
  whenPharmacy(collected("1084-2 checkPrescriptionAutoValuesAfterSaving", checkPrescriptionAutoValuesAfterSaving)),
  whenPharmacy(collected("1084-2 checkPrescriptionDoseKeepsChosenTimings", checkPrescriptionDoseKeepsChosenTimings)),
  whenPharmacy(collected("1084-2 checkPrescriptionCandidateReplacesFilled", checkPrescriptionCandidateReplacesFilled)),
  whenPharmacy(collected("1084-2 checkPrescriptionNumberEnterTwice", checkPrescriptionNumberEnterTwice)),
  whenPharmacy(collected("1084-2 checkPrescriptionJoinKeepsFocus", checkPrescriptionJoinKeepsFocus)),
  whenPharmacy(collected("1084-2 checkPrescriptionUndoRpReadsAgain", checkPrescriptionUndoRpReadsAgain)),
  whenPharmacy(collected("1084-2 checkUsagePresetsTypedWhileSaving", checkUsagePresetsTypedWhileSaving)),
  whenPharmacy(collected("1084-2 checkUsagePresetDrafts", checkUsagePresetDrafts)),
  whenPharmacy(collected("1084-2 checkUsagePresetsSaveKeepsOtherEdit", checkUsagePresetsSaveKeepsOtherEdit)),
  whenPharmacy(collected("1084-2 checkUsagePresetsFirstLoadLate", checkUsagePresetsFirstLoadLate)),
  whenPharmacy(collected("1084-2 checkUsagePresetsAddKeepsNext", checkUsagePresetsAddKeepsNext)),
  whenPharmacy(collected("1084-2 checkUsagePresetsOldImportQuiet", checkUsagePresetsOldImportQuiet)),
  whenPharmacy(collected("1084-2 checkUsagePresetsReviewConcurrentEdit", checkUsagePresetsReviewConcurrentEdit)),
];
