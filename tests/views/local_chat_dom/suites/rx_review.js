"use strict";
// Prescription entry (pharmacy): review consistency, amounts, menus, problem links and the confirmation lock.
const assert = require("node:assert/strict");
const {Element, document, content, find, button, sandbox, settle} = require("../runtime");
const {RX_TEST_AM, RX_TEST_MEALS, RX_TEST_PRN, rxOfficial, rxElectronicLine, rxFillLine, rxChecked,
  rxReviewLinks, rxOutlookEditor, rxOutlookReply, rxWorkspaceHarness, rxRps, rxPreviousRecord} = require("../rx_support");
const {direct, collected, whenPharmacy} = require("../registry");

function checkPortionCodesAtCopy() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const line = rxElectronicLine("合成薬Ａ", {unit: "錠", amount: "2"});
    line.dosage.portions = ["1.5", "0.5"];
    const codes = ["", "C2"];
    const row = {...line, ...line.dosage, portion_codes: codes};
    const legacy = {lines: [line], three_layer: {layers: {registered: {lines: [row]}}}};
    const dose = h.run("rxDose"), table = h.run("rxTable"), label = h.run("rxLineLabel");
    const slots = "不均等 1.5錠（時点コード 空欄）・0.5錠（時点コード C2）";
    assert.ok(dose({...line, portion_codes: codes}).includes(slots));
    assert.ok(label(line, 0, legacy).includes(slots));
    for (const format of ["", "full"]) assert.ok(content(table([line], legacy, format)).includes(slots));
    const coded = {...line, portion_codes: ["空欄", "C1"]};
    assert.match(label(coded, 0, legacy), /時点コード「空欄」.*時点コード C1/);
    assert.doesNotMatch(label({...line, portion_codes: ["", ""]}, 0, legacy), /時点コード/);
    for (const other of [{...line, drug_name: "合成薬Ｂ"}, {...line, usage: "別の指示"},
      {...line, dosage: {...line.dosage, portions: ["0.5", "1.5"]}}]) {
      assert.doesNotMatch(label(other, 0, legacy), /時点コード/);
    }
    assert.doesNotMatch(label(line, 1, legacy), /時点コード/);
    assert.doesNotMatch(dose({...line, portion_codes: ["C2"]}), /時点コード/);
    assert.match(h.run("RX_DIFF_FIELDS"), /不均等量（時点コードを含む）/);
  } finally { h.restore(); }
}

async function checkPaperRowIdentity() {
  for (const mode of ["edit", "draft", "prior", "copied", "legacy"]) {
    const h = rxWorkspaceHarness({pharmacist: true});
    try {
      const lines = ["合成薬A", "合成薬B", "合成薬C"].map(name => rxElectronicLine(name));
      const trace = {row_ids: [3, null, 1], excluded: [2]};
      const source = rxPreviousRecord({lines, rp_numbers: [1, 1, 1], prep_groups: [], mixes: [],
        paper_origin: {basis: "rx_original", version: 1, work_digest: "a".repeat(64), trace}});
      if (mode === "copied") delete source.paper_origin;
      if (mode === "legacy") {
        delete source.paper_origin.trace;
        source.three_layer = {layers: {registered: {lines: [{}, {}, {portion_codes: ["C1", "C2"]}]}}};
      } else lines[2].portion_codes = ["C1", "C2"];
      const copy = ["draft", "legacy"].includes(mode);
      h.answers["hc/pharmacy/prescriptions"] = {items: [source], previous: [source], more: false};
      const form = h.run("rxForm")(1, mode === "prior" ? null : source, () => assert.fail("preview only"),
        mode === "prior" ? {doFrom: source} : copy ? {copiedFrom: {id: 7, version: 3, patient: h.patient}} : {});
      await settle();
      const [a, b, c] = form.grid.rows();
      assert.ok(c, mode);
      a.before(c);
      form.grid.removeRow(a);
      const fresh = form.grid.insertRow(form.grid.rpOf(b), null, b);
      for (const k of ["drug_name", "drug_code", "code_system"]) h.type(form, rxElectronicLine("合成追加")[k], fresh.inputs[k]);
      for (const [key, value] of [["unit", "錠"], ["amount", "1"], ["potency", "1"]]) h.type(form, value, fresh.inputs[key]);
      h.type(form, "2026-12-24", form.querySelector('[name="issued_on"]'));
      h.review(() => false);
      h.writes["pharmacy/prescription.preview"] = request => rxChecked(request,
        request.values.paper_origin ? {paper_origin: request.values.paper_origin} : {});
      await form.onsubmit({preventDefault() {}});
      const sent = h.posts.filter(([path]) => path.endsWith("prescription.preview")).at(-1)?.[1];
      assert.ok(sent, mode + " did not reach preview");
      const input = JSON.parse(JSON.stringify(sent.values));
      assert.equal(input.lines[0].drug_name, "合成薬C");
      if (mode === "edit") {
        assert.deepEqual(input.paper_origin, {trace: {row_ids: [1, null, null], excluded: [2, 3]}});
        assert.ok(!("copy_row_ids" in input));
      } else {
        assert.ok(!("paper_origin" in input));
        assert.deepEqual(input.copy_row_ids, input.lines.map(line =>
          line.drug_name === "合成薬C" ? 3 : line.drug_name === "合成薬B" ? 2 : null), mode);
      }
      assert.deepEqual(trace, {row_ids: [3, null, 1], excluded: [2]});
      assert.equal(h.created().length + h.updated().length, 0);
    } finally {h.restore();}
  }
}

async function checkReviewTargets() {
  for (const destination of ["調剤グループ1", "混合1", "追加指示2", "包外", "追加指示3", "混合2", "調剤グループ20", "切替"]) {
    const h = rxWorkspaceHarness({pharmacist: true});
    try {
      const instructions = [1, 2].map(number => ({kind: "processing", status: "confirmed",
        origin: {kind: "manual"}, targets: [{scope: "line", number}],
        value: {method: "crush", confirmation: {status: "unconfirmed"}}}));
      const record = rxPreviousRecord({instructions});
      if (destination === "調剤グループ20") {
        record.prep_groups = Array.from({length: 20}, (_, i) =>
          ({...record.prep_groups[0], group_no: i + 1, label: "包" + (i + 1)}));
      }
      if (destination === "包外") {
        Object.assign(record.lines[1], {pack_exclusion: "other", pack_exclusion_note: "合成理由"});
        record.prep_groups[0].positions = [1];
      }
      if (destination === "混合2") {
        record.lines.push(...record.lines.slice(2).map(line => ({...line, rp_no: 3, mix_no: 2})));
        record.rp_numbers.push(3, 3);
        record.mixes.push({mix_no: 2, rp_no: 3, ratio_text: "3:4", note: ""});
      }
      if (destination === "追加指示3") for (let i = 0; i < 3; i++) {
        record.instructions.push({kind: "schedule", status: "unknown", origin: {kind: "manual"},
          targets: [{scope: "line", number: i + 1}]});
      }
      const form = h.run("rxForm")(1, record, () => assert.fail("edit only"));
      document.body.append(form);
      await settle();
      const grid = form.grid, note = form.querySelector('[name="note"]');
      h.type(form, "確認前の入力", note);
      const before = JSON.stringify(grid.collect());
      h.review(options => {
        const label = destination === "切替" ? "混合1" : destination;
        const links = rxReviewLinks(options).filter(b => b.getAttribute("aria-label").includes(label));
        assert.equal(links.length, 1, label);
        if (destination === "調剤グループ20") {
          const table = options.controls.find(control => control.matches(".rx-table"));
          assert.equal(table.querySelector("tbody").firstElementChild.querySelectorAll(".rx-review-jump").length, 10);
          assert.ok(!table.contains(links[0]));
        }
        links[0].click();
        if (destination === "切替") h.model.actor = 2;
        return null;
      });
      await form.onsubmit({preventDefault() {}});
      await settle();
      assert.ok(h.reviews.length, destination);
      if (destination === "切替") {
        assert.ok(!grid.instructionInput && !grid.prepInput);
      } else if (destination.startsWith("追加指示")) {
        assert.ok(grid.instructionInput && document.activeElement === grid.instructionInput);
        assert.match(grid.instructionTarget(1).textContent, /^追加指示1　/);
        assert.match(grid.instructionTarget(2).textContent, /^追加指示2　/);
        const editor = form.querySelector(".rx-instruction-editor");
        assert.equal(editor.querySelector("legend").textContent, destination + "を編集");
        const members = editor.querySelector(".rx-prep-members");
        assert.deepEqual(members.querySelectorAll("input").map(node => node.checked),
          destination === "追加指示2" ? [false, true, false, false] : [true, false, false, false]);
      } else {
        assert.ok(grid.prepInput && document.activeElement === grid.prepInput);
        assert.equal(grid.prepInput.value, {"混合1": "1:1", "混合2": "3:4", "調剤グループ1": "包A", "調剤グループ20": "包20", "包外": "other"}[destination]);
      }
      assert.equal(note.value, "確認前の入力");
      assert.equal(JSON.stringify(grid.collect()), before);
      assert.equal(h.created().length + h.updated().length, 0);
      form.remove();
    } finally {h.restore();}
  }
}

async function checkDirectReviewEdits() {
  const h = rxWorkspaceHarness();
  try {
    for (const count of [1, 5, 6, 7, 60]) {
      const lines = Array.from({length: count}, (_, i) => rxElectronicLine("合成錠 " + (i + 1) + "mg", {
        rp_no: Math.floor(i / 2) + 1, drug_code: String(690000100 + i), timings: ["morning"]}));
      const record = rxPreviousRecord({lines, rp_numbers: lines.map(line => line.rp_no), prep_groups: [], mixes: []});
      const form = h.run("rxForm")(1, record, () => assert.fail("correction cannot save"));
      document.body.append(form);
      await settle();
      const grid = form.grid, rows = grid.rows(), last = rows.at(-1);
      const flags = [1, 2, 3, 4, 5, 60].filter(index => index <= count);
      h.writes["pharmacy/prescription.preview"] = body => rxChecked(body, {unverified_products: flags});
      const before = JSON.stringify(grid.collect());
      const submit = () => form.onsubmit({preventDefault() {}});
      const edit = async (match, expected) => {
        let buttons;
        h.review(options => {
          buttons = rxReviewLinks(options);
          buttons.find(match)?.click();
          return null;
        });
        await submit();
        assert.ok(buttons?.find(match), "direct correction at " + count);
        assert.ok(document.activeElement === expected, "correct field at " + count);
        assert.equal(JSON.stringify(grid.collect()), before);
        assert.equal(h.created().length + h.updated().length, 0);
        return buttons;
      };
      const byName = b => b.getAttribute("aria-label").includes("薬品名");
      const target = b => byName(b) && b.textContent.includes(last.inputs.drug_name.value);
      const buttons = await edit(target, last.inputs.drug_name);
      assert.equal(buttons.filter(byName).length, count);
      assert.match(buttons.find(target).getAttribute("aria-label"), /剤[0-9]+ 薬剤[0-9]+.*合成錠.*mg.*朝.*修正/);
      for (const n of flags) {
        const row = buttons.filter(byName)[n - 1].closest("tr");
        assert.match(content(row), /薬品未照合/);
        assert.equal(row.querySelectorAll(".rx-review-jump").filter(byName).length, 1);
      }
      if (count === 6 || count === 60) {
        const fourth = await edit(b => byName(b) && b.textContent.includes("合成錠 4mg"), rows[3].inputs.drug_name);
        assert.equal(fourth.find(b => b.dataset.reviewReturn)?.textContent, buttons.find(target).textContent);
        await edit(b => b.getAttribute("aria-label").includes("処方日"), form.querySelector('[name="issued_on"]'));
        await edit(b => b.getAttribute("aria-label").includes("服用開始日") &&
          b.getAttribute("aria-label").startsWith("剤" + Math.ceil(count / 2) + " "), grid.rpOf(last).inputs.started_on);
      }
      if (count === 60) {
        h.writes["pharmacy/prescription.preview"] = () => ({ok: false, status: 400,
          data: {error: "invalid_fields", fields: ["lines.60.dosage.unit"]}});
        await submit();
        const link = form.querySelector(".form-problems").querySelector("button");
        assert.ok(link);
        link.click();
        assert.ok(document.activeElement === last.inputs.unit && !last.inputs.unit.hidden);
        assert.equal(h.updated().length, 0);
      }
      if (count === 5) {
        const original = rows[1];
        h.review(options => {
          rxReviewLinks(options).filter(byName)[1].click();
          grid.removeRow(original);
          return null;
        });
        await submit();
        assert.ok(!form.contains(original));
        assert.ok(document.activeElement !== grid.rows()[1].inputs.drug_name);
        assert.match(content(form.querySelector(".rx-next")), /確認後に/);
        h.review(options => {record.version++; return options.collect();});
        await submit();
        assert.equal(h.updated().length, 0, "an expired review cannot save");
      }
      form.remove();
    }
  } finally {h.restore();}
}

async function checkReviewWriteLevel() {
  for (const record of [null, rxPreviousRecord()]) {
    const h = rxWorkspaceHarness();
    try {
      const form = h.run("rxForm")(1, record, () => assert.fail("an expired review cannot save"));
      await settle();
      if (!record) {
        h.type(form, "2026-12-19", form.querySelector('[name="issued_on"]'));
        await rxFillLine(h, form, rxElectronicLine());
      }
      const send = () => form.onsubmit({preventDefault() {}});
      const note = form.querySelector('[name="note"]');
      h.type(form, "合成の入力", note);
      for (const level of ["nonclinical_write", "read_only"]) {
        h.review(options => {
          const answer = options.collect();
          h.model.meta.write_level = level;
          return answer;
        });
        await send();
        assert.equal(h.created().length + h.updated().length, 0);
        assert.equal(note.value, "合成の入力");
        assert.match(content(form.querySelector(".rx-next")), /権限/);
        assert.ok(document.activeElement === form.querySelector(".rx-next"));
      }
      assert.equal(h.reviews.length, 2);
      const requests = h.posts.length;
      await send();
      assert.equal(h.posts.length, requests, "read-only cannot start another review");
      // A screen that never received a write level sends nothing either.
      delete h.model.meta.write_level;
      await send();
      assert.equal(h.posts.length, requests);
      assert.equal(h.reviews.length, 2, "an unreported write level cannot start a review");
    } finally {h.restore();}
  }
}

async function checkPrescriptionReviewConsistency() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, null, () => assert.fail("a mismatched receipt cannot close the form"));
    await settle();
    h.type(form, "2026-12-19", form.querySelector('[name="issued_on"]'));
    const row = await rxFillLine(h, form, rxElectronicLine("合成薬一"));
    const send = () => form.onsubmit({preventDefault() {}});
    const note = form.querySelector(".rx-next").querySelector(".state-note");
    for (const change of [
      data => {data.header.patient_id = 2;}, data => {data.header.prescriber = "合成医";},
      data => {data.digest = "";}, data => {data.lines[0].days++;},
      data => {data.lines[0].dosage.amount = "2";}, data => {data.lines[0].dosage.potency = "2";},
      data => {data.lines[0].direction.supplements = [{kind: "6", text: "左"}];},
      data => {data.lines[0].dosage.single = "1/2";}, data => {data.lines[0].dosage.portions = ["1", "1"];},
      data => {data.prep_groups = [{kind: "one_pack", positions: [1]}];}, data => {data.mixes = null;},
      data => {data.instructions = [{kind: "schedule"}];}, data => {data.instructions = null;},
      data => {data.instructions = {};},
    ]) {
      h.writes["pharmacy/prescription.preview"] = sent => {
        const reply = rxChecked(sent);
        change(reply.data);
        return reply;
      };
      await send();
      assert.match(content(note), /確認結果が入力と一致しません/);
      assert.equal(h.reviews.length, 0);
      assert.equal(h.created().length, 0);
    }
    assert.equal(row.inputs.amount.value, "1");
    delete h.writes["pharmacy/prescription.preview"];
    h.writes["pharmacy/prescription.create"] = sent => {
      assert.equal(sent.expected_digest, "b".repeat(64));
      return {ok: false, data: {error: "invalid_fields", fields: ["expected_digest"], request_key_unused: true}};
    };
    await send();
    assert.match(content(note), /照合結果.*もう一度確認/);
    assert.equal(h.reviews.length, 1);
    assert.equal(row.inputs.drug_name.value, "合成薬一");
    h.writes["pharmacy/prescription.create"] = sent => ({ok: true, data: {record: {...sent.values, prescription_id: 10,
      patient_id: 1, version: 1, department: "別の診療科"}}});
    await send();
    assert.equal(h.reviews.length, 2);
    assert.equal(h.created().length, 2);
    assert.match(content(note), /登録できたか確認できません|登録結果が不明/);
    assert.ok(h.run("hasEditors")(form));

    const canonical = h.run("rxReviewInstruction"), match = h.run("rxSameInstructions");
    const targets = [{scope: "line", number: 2}, {scope: "line", number: 1}];
    const raw = [{kind: "schedule", targets, timings: ["morning", "evening"], value: {
      weekdays: ["sun", "tue"], dates: ["2026-12-26", "2026-12-25"],
      steps: [{quantity: {amount: "　０００．５０"}}, {quantity: {amount: "０２／０３"}}],
      note: " ０２．００ "}}];
    const expected = [{kind: "schedule", targets, timings: ["evening", "morning"], value: {
      weekdays: ["tue", "sun"], dates: ["2026-12-25", "2026-12-26"],
      steps: [{quantity: {amount: "0.5"}}, {quantity: {amount: "2/3"}}], note: "０２．００"}}];
    assert.ok(match(expected, canonical(raw)));
    assert.deepEqual(raw[0].timings, ["morning", "evening"]);
    assert.ok(!match(undefined, expected));
    assert.ok(!match(expected, undefined));
    assert.ok(!match(null, []));
    assert.ok(!match([], {}));
    assert.ok(match(undefined, []) && match([], undefined));
    const changed = canonical(raw);
    changed[0].targets.reverse();
    assert.ok(!match(expected, changed));
    changed[0].targets.reverse();
    changed[0].value.steps.reverse();
    assert.ok(!match(expected, changed));
    const same = h.run("rxSamePrescriptionLine");
    const input = rxElectronicLine("合成散", {amount: "０２．００", unit: "ｍｇ", single: "０２／０３"});
    input.dosage.conversion = "000.0123450";
    input.dosage.standard_unit = "ｇ";
    const cleaned = {...input, dosage: {...input.dosage, amount: "2", unit: "mg", single: "2/3",
      standard_unit: "g", conversion: "0.01235"}};
    assert.equal(same(cleaned, input), true);
    assert.equal(same(cleaned, {...input, selection_digest: "b".repeat(64)}), true);
    const preview = h.run("rxTable")([{...cleaned, selectedIngredient: "架空の成分",
      selectedProduct: {generic: true, form_code: "1"}}]);
    assert.match(content(preview), /一般名 架空の成分・後発/);
    assert.doesNotMatch(content(preview), /レセ電|690000001|b{64}|内用/);
    const flags = h.run("rxPrepDetails");
    const topical = rxElectronicLine("合成軟膏", {form: "3", selectedProduct: {generic: false, form_code: "6"}});
    assert.equal(flags(topical, 1, {}).length, 0, "the form is already in the last column");
    const prn = rxElectronicLine("合成錠", {form: "2", selectedProduct: {generic: true, form_code: "1"}});
    assert.equal(flags(prn, 1, {}).join(""), "後発・内用");
    assert.equal(flags(prn, 1, {}, "line").length, 0, "picker marks are not saved instructions");
    assert.equal(flags(cleaned, 1, {}).length, 0, "no master marks are inferred for old prescriptions");
    const slots = ["morning", "noon", "evening"];
    assert.equal(same({...cleaned, timings: [...slots].sort()}, {...input, timings: slots}), true);
    assert.equal(same({...cleaned, timings: ["evening"]}, {...input, timings: slots}), false);
    assert.deepEqual(slots, ["morning", "noon", "evening"]);
    assert.equal(same({...cleaned, dosage: {...cleaned.dosage, conversion: "0.01234"}}, input), false);
    assert.equal(h.run("rxReviewedAmount")("9.999995", true), "10");
    assert.equal(h.run("rxReviewedAmount")("0.000005", true), "0.00001");
  } finally {h.restore();}
}

async function checkPrescriptionAddDrugKeys() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    const [rp] = form.grid.rps(), [one] = form.grid.rows();
    const press = (key, mods) => h.press(form, key, mods);
    h.type(form, "2026-12-20", form.querySelector('[name="issued_on"]'));
    const pick = async (name, unit, code) => {
      h.answers["hc/pharmacy/drug-search"] = {status: "active", more: 0,
        items: [{code, name, unit, code_system: "mhlw_medicine", form_code: "1"}]};
      h.type(form, name);
      h.flush(); await settle();
      press("Escape"); press("ArrowDown");
      await settle();
      press("ArrowDown"); press("Enter");
    };
    one.inputs.drug_name.focus();
    await pick("合成錠", "錠", "690000001");
    assert.equal(document.activeElement, one.inputs.amount);
    assert.equal(rp.inputs.form.children[0].value, "");
    assert.equal(rp.inputs.form.value, "");
    h.type(form, "2"); press("Enter");
    assert.equal(document.activeElement, one.inputs.potency);
    press("1");
    assert.ok(one.inputs.unit.readOnly && one.inputs.unit.hidden);
    assert.equal(content(one.querySelector(".rx-master-unit")), "錠");
    assert.ok(one.querySelector(".rx-amount").contains(one.parts.detail));
    press("Enter", {shiftKey: true, isComposing: true});
    assert.equal(form.grid.rows().length, 1);
    press("Enter", {shiftKey: true});
    const two = form.grid.rows()[1];
    assert.equal(document.activeElement, two.inputs.drug_name);
    h.type(form, "0.5", two.inputs.amount);
    h.type(form, "0.5", two.more.single);
    await pick("合成散", "g", "690000002");
    assert.match(content(two.querySelector(".rx-amount-summary")), /0.5g/);
    assert.equal(two.inputs.unit.value, "g", "an amount before the product still receives the master unit");
    assert.equal(document.activeElement, two.inputs.potency);
    press("1"); press("Enter");
    assert.equal(document.activeElement, rp.inputs.form);
    press("1", {isComposing: true});
    assert.equal(rp.inputs.form.value, "");
    press("1"); press("Enter");
    assert.equal(document.activeElement, rp.inputs.usage);
    h.type(form, RX_TEST_AM.name);
    h.flush(); await settle();
    press("ArrowDown"); press("Enter");
    assert.equal(document.activeElement, rp.inputs.days);
    h.type(form, "14");
    assert.equal(form.grid.rps().length, 1);
    assert.equal(form.grid.rows().length, 2);
    assert.equal(rp.addDrug.getAttribute("aria-label"), "剤1に薬品を追加");
    rp.addDrug.click();
    assert.equal(form.grid.rows().length, 3);
    assert.equal(document.activeElement, form.grid.rows()[2].inputs.drug_name);
    press("Enter");
    assert.equal(form.grid.rows().length, 2);
    one.inputs.amount.focus();
    press("Enter", {altKey: true});
    const remove = form.querySelectorAll(".rx-menu-item").find(entry => content(entry).includes("この薬剤を外す"));
    remove.focus();
    press("Enter", {ctrlKey: true});
    await settle();
    assert.equal(h.created().length, 1, "Ctrl+Enter must review, never execute a highlighted deletion");
    assert.deepEqual(h.created()[0][1].values.lines.map(l => [l.rp_no, l.usage, l.days, l.dosage.amount, l.dosage.unit]),
      [[1, RX_TEST_AM.name, 14, "2", "錠"], [1, RX_TEST_AM.name, 14, "0.5", "g"]]);
    const restored = h.run("rxForm")(1, rxPreviousRecord({product_units: {"1": "錠", "2": "g"}}), () => {});
    const [same, changed] = restored.grid.rows();
    assert.ok(same.inputs.unit.readOnly);
    assert.equal(changed.inputs.unit.value, "錠", "never relabel a saved amount when the current dictionary differs");
    assert.equal(changed.dataset.masterUnit, "g");
    assert.equal(changed.inputs.unit.readOnly, false);
    same.amountRow.querySelector(".rx-unit-change").click();
    assert.equal(document.activeElement, same.inputs.unit);
    assert.ok(!same.inputs.unit.hidden);
    h.type(restored, "シート", same.inputs.unit);
    assert.ok(same.amountCheck, "editing a unit manually requires checking the amount");
    same.amountRow.querySelector(".rx-unit-reset").click();
    assert.ok(same.inputs.unit.hidden && same.masterUnitFilled);
    assert.ok(!same.amountCheck, "returning to the accepted master unit clears the warning");
  } finally {h.restore();}
}

async function checkPrescriptionAmountDetails() {
  const h = rxWorkspaceHarness();
  try {
    const lines = ["合成薬A", "合成薬B"].map((name, i) => rxElectronicLine(name,
      {entry: RX_TEST_MEALS, amount: "3", drug_code: "69000000" + (i + 1)}));
    const form = h.run("rxForm")(1, rxPreviousRecord({lines, prep_groups: [], mixes: [], rp_numbers: [1, 1], note: ""}), () => {});
    await settle();
    const grid = form.grid, [one, two] = grid.rows(), rp = grid.rpOf(one);
    const adjacent = () => {
      assert.equal(grid.table.querySelectorAll(".rx-amount-row").length, grid.rows().length);
      for (const row of grid.rows()) {
        assert.equal(row.nextElementSibling, row.amountRow, "the panel follows its own drug");
        assert.equal(row.parts.detail.getAttribute("aria-controls"), row.amountRow.id);
        assert.equal(row.parts.detail.getAttribute("aria-expanded"), String(!row.amountRow.hidden));
      }
    };
    adjacent();
    assert.ok(!form.querySelector(".rx-note").open);
    assert.ok(one.amountRow.hidden && two.amountRow.hidden && rp.detail.hidden);
    two.parts.detail.onclick();
    assert.ok(one.amountRow.hidden && !two.amountRow.hidden && rp.detail.hidden);
    assert.equal(document.activeElement, two.more.single);
    const change = two.amountRow.querySelector(".rx-portion-toggle");
    h.type(form, "1", two.more.single);
    assert.match(content(two), /1回量 1錠/);
    change.onclick();
    assert.ok(two.amountRow.querySelector(".rx-portions").hidden);
    assert.equal(two.more.single.value, "1");
    assert.match(content(two.amountRow), /1回量を空に/);
    h.type(form, "", two.more.single);
    change.onclick();
    const divided = two.amountRow.querySelector(".rx-portions");
    assert.ok(!divided.hidden && two.more.single.parentNode.hidden);
    assert.equal([...divided.children].filter(item => !item.hidden).length, 3);
    assert.equal(document.activeElement, two.portions[0]);
    h.press(form, "Enter", {isComposing: true});
    assert.equal(document.activeElement, two.portions[0]);
    ["0.5", "1", "1.5"].forEach((v, i) => {
      assert.equal(document.activeElement, two.portions[i]);
      h.type(form, v);
      if (i === 1) assert.equal(h.run("rxProblems")(form)[0].input, two.portions[2]);
      h.press(form, "Enter");
    });
    assert.equal(document.activeElement, two.more.comment);
    h.type(form, "2", rp.inputs.per_day);
    assert.equal(two.portions[2].parentNode.hidden, false);
    assert.equal(h.run("rxProblems")(form)[0].input, two.portions[2]);
    const matches = (issues, text = "") => h.run("rxBatchMatches")(grid, issues, text, true).matches;
    const excess = h.run("rxProblems")(form);
    assert.ok(matches(excess).some(hit => hit.row === two && hit.issue.input === two.portions[2]),
      "the extra amount belongs to the second drug, not the first row of the prescription group");
    assert.equal(matches(excess, "合成薬A").length, 0);
    assert.equal(matches(excess, "合成薬B").length, 1);
    h.type(form, "3", rp.inputs.per_day);
    assert.match(content(two), /0.5錠・1錠・1.5錠/);
    change.onclick();
    assert.deepEqual(Array.from(grid.collect().lines[1].dosage.portions), ["0.5", "1", "1.5"]);
    assert.equal(grid.collect().lines[0].dosage.portions.length, 0);
    two.parts.detail.onclick();
    assert.ok(two.amountRow.hidden);
    const field = h.run("rxProblems")(form, ["lines.2.dosage.portions"])[0].input;
    h.run("revealEditorField")(field);
    assert.ok(field === two.portionTotal, "an error without a slot number targets the whole breakdown");
    assert.ok(!field.closest("[hidden]"));
    const server = h.run("rxProblems")(form, ["lines.2.dosage.portions"]);
    assert.ok(matches(server).some(hit => hit.row === two && hit.issue.input === field));
    assert.ok(!two.amountRow.hidden && one.amountRow.hidden && rp.detail.hidden);
    rp.expand(true);
    grid.split(two); adjacent();
    const other = grid.rpOf(two);
    assert.ok(other !== rp);
    assert.ok(grid.joinPrevious(other)); adjacent();
    grid.removeRow(two); adjacent();
    assert.ok(grid.undo() !== false);
    adjacent();
    assert.equal(grid.rows()[1], two);
    assert.equal(two.portions[2].value, "1.5");
    assert.equal(grid.rpOf(two), rp);
    rp.expand(false);
    grid.moveRow(two, null); adjacent();
    assert.equal(grid.rpOf(two).number, 2);
    assert.deepEqual(Array.from(grid.collect().lines[1].dosage.portions), ["0.5", "1", "1.5"]);
    assert.ok(!two.amountRow.querySelector(".rx-units").open);
    for (const input of two.portions) h.type(form, "", input);
    change.onclick();
    assert.ok(divided.hidden && !two.more.single.parentNode.hidden);
    if (!two.amountRow.hidden) two.parts.detail.onclick();
    const snapshot = JSON.stringify(grid.collect());
    const target = h.run("rxProblems")(form, ["lines.2.dosage.portions"])[0].input;
    h.run("revealEditorField")(target);
    assert.ok(target === two.portionTotal && !target.closest("[hidden]"));
    target.focus();
    assert.ok(document.activeElement === two.portionTotal);
    assert.equal(JSON.stringify(grid.collect()), snapshot);
    grid.leave();
    assert.ok(form.querySelector(".rx-note").open);
    assert.equal(document.activeElement.name, "note");
  } finally {h.restore();}
}

// Space runs the focused menu item. Typing closes the stale usage list.
async function checkPrescriptionMenusAndPanels() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    const name = form.querySelector('[name="drug_name"]');
    h.type(form, "見本錠A 5mg", name);
    name.focus();
    h.press(form, "Enter", {altKey: true});
    for (let i = 0; i < 10 && !content(document.activeElement).includes("この薬剤を外す"); i++) h.press(form, "ArrowDown");
    assert.match(content(document.activeElement), /この薬剤を外す/);
    h.press(form, " ");
    assert.match(content(form), /見本錠A 5mg を外しました|見本錠A 5mgを外しました/, "Space runs the focused item, not the Space shortcut");
    // Typing closes the usage list, so Enter never takes a candidate of an older word.
    h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([RX_TEST_PRN]);
    const second = h.run("rxForm")(1, null, () => {});
    await settle();
    const usage = rxRps(second)[0].querySelector('[name="usage"]');
    usage.focus();
    h.type(second, "疼痛");
    h.flush();
    await settle();
    h.press(second, "ArrowDown");
    h.type(second, "合成の用法");
    h.press(second, "Enter");
    await settle();
    assert.equal(usage.value, "合成の用法", "a word typed after the list came is kept");
    // The outlook: an input change hides the older answer; a failed read says so.
    const third = h.run("rxForm")(1, null, () => {});
    await settle();
    third.querySelector('[name="issued_on"]').value = "2026-12-19";
    h.type(third, "見本錠A 5mg", third.querySelector('[name="drug_name"]'));
    h.flush(); await settle();
    assert.equal(h.posts.length, 0, "the server never compares an incomplete drug as an empty prescription");
    h.answers["hc/pharmacy/usage-candidates"] = rxOfficial();
    await rxFillLine(h, third, rxElectronicLine("見本錠A 5mg"));
    h.flush();
    await settle();
    const outlook = third.querySelector(".rx-outlook");
    assert.match(content(outlook), /前回との違い/);
    const answered = content(outlook);
    h.writes["pharmacy/prescription.preview"] = () => ({ok: false, status: 500, data: {error: "synthetic"}});
    h.type(third, "2", third.grid.rows()[0].inputs.amount);
    assert.notEqual(content(outlook), answered, "an older comparison is not shown for a new input");
    h.flush();
    await settle();
    assert.match(content(outlook), /計算できませんでした/, "a failed comparison says so");
    const retry = find(outlook, node => node.tagName === "button" && node.textContent === "もう一度計算する");
    assert.equal(retry.type, "button");
    h.writes["pharmacy/prescription.preview"] = sent => {
      assert.equal(sent.values.lines[0].dosage.amount, "2");
      return rxChecked(sent, {previous: {issued_on: "2026-12-01"}, differences: ["合成の再計算結果"]});
    };
    await retry.onclick();
    assert.match(content(outlook), /合成の再計算結果/);
    assert.doesNotMatch(content(outlook), /計算できませんでした/);
    // The original: a late answer does not fill a panel closed meanwhile.
    let files = null;
    h.answers["hc/files"] = () => new Promise(resolve => {files = () => resolve({items: [{kind: "document", title: "合成の処方箋", file_id: 1}]});});
    const open = find(third, node => node.tagName === "button" && node.textContent === "原本を開く");
    const reading = open.onclick();
    await open.onclick();
    files();
    await reading;
    await settle();
    assert.equal(open.textContent, "原本を開く", "a closed original stays closed");
    assert.equal(third.querySelector(".rx-original").hidden, true);
    assert.doesNotMatch(content(third.querySelector(".rx-original")), /合成の処方箋/);
  } finally {h.restore();}
}

// #1122 behaviours kept on the v4 outlook (3.15, "前回との違い" in the rail): while typing, the difference is read from
// the partner a save would be compared with — the same source, the entered kind — a temporary entry says it is not
// compared and promises no next date, an older answer never paints over newer input, and a correction is paired as saved.
async function checkPrescriptionOutlookComparison() {
  const h = rxWorkspaceHarness();
  try {
    const answers = [];
    h.writes["pharmacy/prescription.preview"] = sent => new Promise(resolve => answers.push([sent, resolve]));
    const previous = {prescription_id: 7, issued_on: "2026-11-19", institution: "合成医院", department: "", version: 3};
    const compared = {expected_next: "2026-12-30", comparison_state: "ok",
      unchosen: null, previous, differences: ["追加 見本錠A 5mg"]};
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    const outlook = form.querySelector(".rx-outlook");
    form.querySelector('[name="issued_on"]').value = "2026-12-19";
    h.type(form, "合成医院", form.querySelector('[name="institution"]'));
    await rxFillLine(h, form, rxElectronicLine("見本錠A 5mg"));
    h.flush();
    await settle();
    assert.equal(answers.length, 1, "the typed prescription is compared once the pause is over");
    const [[first, answerFirst]] = answers;
    assert.equal(first.values.patient_id, 1);
    assert.equal(first.values.institution, "合成医院", "the entered source travels, so the partner is that source's");
    assert.equal(first.id, undefined, "a new prescription has nothing of its own to leave out");

    // The kind changes before the answer comes: the older answer is dropped and the kind is asked again.
    const kind = form.querySelector('[name="prescription_kind"]');
    h.type(form, "temporary", kind);
    answerFirst(rxChecked(first, compared));
    await settle();
    assert.ok(!content(outlook).includes("追加 見本錠A 5mg"), "an answer for the input before never stands for the newer one");
    h.flush();
    await settle();
    assert.equal(answers.length, 2, "changing the kind asks the comparison again");
    assert.equal(answers[1][0].values.prescription_kind, "temporary", "the entered kind travels");
    answers[1][1](rxChecked(answers[1][0], {...compared, expected_next: null, comparison_state: "temporary", previous: null, differences: []}));
    await settle();
    assert.match(content(outlook), /臨時の処方は前回の処方と比べていません/, "a temporary entry is not compared, and says so");
    assert.doesNotMatch(content(outlook), /次回の見込み|記載なし/, "nor does it promise a next date or call anything stopped");

    // Back to regular: the partner of the same source returns with its differences.
    h.type(form, "regular", kind);
    h.flush();
    await settle();
    assert.equal(answers.length, 3);
    assert.equal(answers[2][0].values.prescription_kind, "regular");
    answers[2][1](rxChecked(answers[2][0], compared));
    await settle();
    assert.match(content(outlook), /11\/19\(.\) 合成医院/, "the partner is named, never compared silently");
    assert.match(content(outlook), /追加 見本錠A 5mg/);
    assert.match(content(outlook), /次回の見込み/);
    let reviewed;
    h.review(options => {reviewed = options.controls.map(content).join(" "); return null;});
    h.writes["pharmacy/prescription.preview"] = sent => rxChecked(sent, {
      ...compared, previous: {...previous, version: 4}, differences: ["訂正後の差分"]});
    for (const immediate of [false, true]) {
      if (immediate) h.type(form, "合成メモ", form.querySelector('[name="note"]'));
      reviewed = "";
      await form.onsubmit({preventDefault() {}});
      await settle();
      assert.match(content(outlook), /訂正後の差分/);
      assert.match(reviewed, /訂正後の差分/);
      assert.doesNotMatch(content(outlook) + reviewed, /計算し直しています|追加 見本錠A/);
    }
    h.writes["pharmacy/prescription.preview"] = sent => new Promise(resolve => answers.push([sent, resolve]));
    h.run("trackEditor")(form, false);

    // A correction carries its id, so the pairing is the one its save will make.
    const edit = h.run("rxForm")(1, rxPreviousRecord(), () => {});
    await settle();
    h.type(edit, "2", edit.grid.rows()[0].inputs.amount);
    assert.ok(h.run("rxProblems")(edit).some(issue => issue.input === edit.grid.rows()[0].more.single));
    h.type(edit, "2", edit.grid.rows()[0].more.single);
    h.flush();
    await settle();
    assert.equal(answers.length, 4);
    assert.equal(answers[3][0].id, 7, "an edited prescription is compared as its save will be");
    // Review 2026-12-20 (medium 1): a correction is previewed as it is saved — the id, never the patient (the server
    // refuses a patient in the values of a correction, and the outlook would only say it could not compare).
    assert.ok(!Object.hasOwn(answers[3][0].values, "patient_id"), "a correction's preview sends no patient, as its update does");
    answers[3][1](rxChecked(answers[3][0], compared));
    await settle();
    h.run("trackEditor")(edit, false);
  } finally {h.restore();}
}

async function checkPrescriptionConfirmationLock() {
  for (const leave of [false, true]) {
    const h = rxWorkspaceHarness({pharmacist: true});
    try {
      const previous = rxPreviousRecord({effective_source_id: 4});
      h.answers["hc/pharmacy/prescriptions"] = {items: [previous], previous: [previous], more: false};
      let refresh = false, finishRefresh;
      const read = async kind => {
        if (kind !== "hc/pharmacy/prescriptions") return {items: [], candidates: []};
        if (refresh) return new Promise((resolve, reject) => {
          finishRefresh = () => {refresh = false; reject(new Error("synthetic refresh failure"));};
        });
        return {items: [previous], previous: [previous], more: false};
      };
      const section = h.run("rxHistory")(1, () => true, () => {}, read);
      await settle();
      const open = async () => {
        await button(section, "手入力").onclick(); await settle();
        return section.querySelector(".rx-workspace");
      };
      const form = await open();
      h.type(form, "2026-12-20", form.querySelector('[name="issued_on"]'));
      h.type(form, "合成別病院", form.querySelector('[name="institution"]'));
      await rxFillLine(h, form, rxElectronicLine("合成薬B", {days: 5}));
      h.type(form, "2026-12-20", form.querySelector('[name="start_all"]'));
      h.review(options => {
        const box = options.controls?.map(node => find(node, child => child.name === "confirm_periods")).find(Boolean);
        if (box) box.checked = false;
        return options.collect ? options.collect() : true;
      });
      const submit = async () => {await form.onsubmit({preventDefault() {}}); await settle();};
      await submit();
      const next = form.querySelector(".rx-do-next"), confirm = button(form, "服用期間を確定する（薬剤師）");
      let release, requests = 0;
      h.writes["pharmacy/prescription.confirm-periods"] = () => new Promise(resolve => {
        requests++;
        release = () => resolve({ok: true, data: {record: {...h.created()[0][1].values, prescription_id: 50, patient_id: 1,
          version: 2, period_confirmed_at: 1796000000, period_confirmed_by: 1}}});
      });
      const pending = confirm.onclick(); await settle();
      assert.equal(form.getAttribute("aria-busy"), "true");
      assert.ok(next.disabled && form.querySelector(".rx-main-area").inert);
      if (leave) {
        await button(section, "取り消す").onclick(); await settle();
        const fresh = await open();
        h.type(fresh, "別の処方", fresh.querySelector('[name="note"]'));
        release(); await pending; await settle();
        assert.ok(fresh !== form && section.querySelector(".rx-workspace") === fresh);
        assert.equal(fresh.querySelector('[name="note"]').value, "別の処方");
        assert.equal(fresh.dataset.unsaved, "true");
        continue;
      }
      await next.onclick(); await submit();
      assert.equal(h.updated().length, 0);
      assert.ok(section.querySelector(".rx-workspace") === form);
      refresh = true;
      release(); await settle();
      assert.ok(next.disabled && confirm.disabled && form.querySelector(".rx-main-area").inert);
      finishRefresh(); await pending; await settle();
      assert.ok(section.querySelector(".rx-workspace") === form);
      assert.ok(confirm.disabled && !next.disabled && !form.querySelector(".rx-main-area").inert);
      assert.equal(requests, 1);
      h.type(form, "確定後の編集", form.querySelector('[name="note"]'));
      await submit();
      assert.equal(h.updated()[0][1].expected_version, 2, "the confirmation receipt is the next edit's version");
    } finally {h.restore();}
  }
}

async function checkInsertedDrugRemovedSupplements() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const supplements = [{kind: "2", text: "一包化"}, {kind: "4", text: "粉砕"}];
    assert.equal(h.run("rxSupplementText")(supplements[0]), "一包化");
    assert.equal(h.run("rxSupplementText")({kind: "6", text: "左足"}), "部位 左足");
    const lines = ["合成甲", "合成乙"].map(name => rxElectronicLine(name, {supplements}));
    const form = h.run("rxForm")(1, rxPreviousRecord({lines, rp_numbers: [1, 1], prep_groups: [], mixes: []}), () => {});
    await settle();
    const rp = rxRps(form)[0];
    const added = form.grid.insertRow(rp, null, form.grid.rows()[0]);
    for (const key of ["drug_name", "drug_code", "code_system"]) h.type(form, rxElectronicLine("合成新規")[key], added.inputs[key]);
    h.type(form, "1", added.inputs.amount);
    h.type(form, "錠", added.inputs.unit);
    h.type(form, "1", added.inputs.potency);
    for (const field of [...rp.directions.supplements.fields]) field.remove.onclick();
    h.review(() => false);
    await form.onsubmit({preventDefault() {}});
    await settle();
    const removed = h.reviews.at(-1).fields.filter(([key]) => key === "剤1で外す項目");
    for (const {text} of supplements) assert.equal(JSON.stringify(removed).split(text).length, 2);
    h.run("trackEditor")(form, false);
  } finally {h.restore();}
}

// Review 2026-12-20 (medium 2, #1122 check 12 on the rp table): a problem link reaches a field in a closed rp detail
// row — the row opens; and the period confirmation (#1122 check 9) is one reviewed write, offered only when every
// line has its start.
async function checkPartialPeriodHandover() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const lines = Array.from({length: 20}, (_, i) => rxElectronicLine("合成薬" + (i + 1), {
      drug_code: String(690000001 + i), rp_no: i + 1, days: i === 2 ? 3 : 28,
      started_on: i === 2 ? null : "2027-01-10", ended_on: i === 2 ? null : "2027-02-06",
    }));
    const current = rxPreviousRecord({lines, rp_numbers: lines.map(line => line.rp_no), issued_on: "2027-01-10",
      prep_groups: [], mixes: [], period_confirmed_at: null, period_confirmed_by: null});
    const form = h.run("rxForm")(1, current, () => {});
    document.body.append(form);
    await settle();
    const status = form.querySelector(".rx-period-status");
    assert.match(content(status), /開始日未入力　1薬[\s\S]*剤3 合成薬3/);
    const start = rxRps(form)[2].inputs.started_on, jump = button(status, "開始日へ");
    for (const update of [{...current, version: current.version + 1}, {...current, voided_at: 1796000000}]) {
      let answer;
      h.answers["hc/pharmacy/prescriptions"] = () => new Promise(resolve => {answer = resolve;});
      form.entryVisibility(true);
      const reading = form.entryVisibility(false);
      await settle();
      assert.ok(jump.disabled, "the earlier start position is held during the fresh read");
      answer({items: [update]});
      await reading;
      assert.ok(jump.disabled, "another edition or a cancellation cannot supply the position");
      jump.click();
      assert.notEqual(document.activeElement, start);
      h.answers["hc/pharmacy/prescriptions"] = {items: [current]};
      form.entryVisibility(true);
      await form.entryVisibility(false);
      assert.ok(!jump.disabled, "only a matching edition restores the shortcut");
    }
    jump.click();
    assert.equal(document.activeElement, start);
    assert.equal(start.value, "");
    assert.equal(form.querySelector('[name="confirm_periods"]'), null);
    start.value = "2027-01-11";
    start.dispatchEvent({type: "input", bubbles: true});
    await settle();
    assert.ok(!jump.isConnected || jump.disabled || jump.hidden);
    assert.equal(start.value, "2027-01-11");
    assert.equal(rxRps(form)[1].inputs.started_on.value, "2027-01-10");
    assert.ok(h.posts.every(([op]) => op.endsWith(".preview")));
    const more = structuredClone(current);
    more.lines[4].started_on = more.lines[4].ended_on = null;
    const several = h.run("rxForm")(1, more, () => {});
    assert.match(content(several.querySelector(".rx-period-status")), /開始日未入力　2薬/);
    assert.equal(several.querySelector(".rx-period-status button"), null);
    form.remove();
  } finally {h.restore();}
}

async function checkOfficePrescriptionLinks() {
  const h = rxWorkspaceHarness(), {page} = h.model, {setScreen} = sandbox;
  const host = document.createElement("div");
  document.body.append(host);
  try {
    h.model.meta.modules = [{name: "pharmacy", search: {prescriptions: {
      label: "処方", section: "prescriptions", records: {prescription_id: "処方"}}}}];
    const moves = [];
    sandbox.setScreen = (screen, options) => {moves.push({screen, ...options});};
    const row = {patient_id: 1, name: "合成 花子", prescription_id: 7, issued_on: "2026-11-19", institution: "合成クリニック"};
    for (const [card, path, byLine] of [["missingStartsCard", "missing-starts", false], ["usageReviewCard", "usage-review", true]]) {
      h.model.mode = "pharmacy.office";
      const route = "hc/pharmacy/" + path;
      const legacy = byLine ? [{...row, position: 1, line_number: 2}, {...row, version: 3, position: 1},
        {...row, version: 3, position: 1, line_number: 0}] : [row];
      h.answers[route] = {items: legacy, truncated: false};
      const panel = h.run(card)(() => true);
      host.replaceChildren(panel);
      await settle();
      const rows = () => panel.querySelector("tbody").children;
      assert.match(content(rows()[0]), /処方の版を確認できません/);
      if (byLine) assert.match(content(rows()[1]), /行番号を確認できません/);
      for (const tr of rows()) assert.equal(tr.children[1].querySelector("button"), null);
      assert.equal(moves.length, 0);
      rows()[0].children[0].querySelector("button").click();
      const list = moves.pop();
      assert.deepEqual([list.screen, list.patient, list.section, list.workTarget, list.onShown],
        ["patients", 1, "prescriptions", undefined, undefined]);
      h.answers[route] = {items: [{...row, version: 3, position: 1, line_number: 2}], truncated: false};
      assert.equal(panel.querySelectorAll(".read-problem").length, 1);
      await button(panel, "もう一度読み込む").onclick();
      assert.equal(panel.querySelector(".read-problem"), null);
      assert.equal(h.reads.filter(([key]) => key === route).length, 2);
      rows()[0].children[1].querySelector("button").click();
      const selected = moves.pop();
      assert.deepEqual([selected.workTarget.prescription, selected.workTarget.prescriptionVersion], [7, 3]);
      const target = async rx => {
        h.model.mode = "patients";
        const current = Object.assign(() => true, {workTarget: selected.workTarget});
        const entry = h.run("rxEntry")(rx, () => {}, "read", null, current);
        const section = h.run("card")("処方", [entry]);
        section.dataset.registerSection = "prescriptions";
        h.model.page = host;
        host.replaceChildren(section);
        section.querySelector("h3").focus();
        await selected.onShown("edit");
        return entry;
      };
      assert.ok(!(await target(rxPreviousRecord({version: 4}))).open);
      assert.match(content(host), /選んだ処方の版を確認できません/);
      if (byLine) {
        assert.ok(!(await target(rxPreviousRecord({lines: [rxElectronicLine()], rp_numbers: [1], prep_groups: [], mixes: []}))).open);
        assert.match(content(host), /選んだ処方の行を確認できません/);
      }
      const entry = await target(rxPreviousRecord());
      assert.ok(entry.open);
      assert.equal(document.activeElement, byLine ? entry.querySelector(".rx-table").querySelector("tbody").children[1] :
        entry.querySelector("summary"));
    }
    assert.deepEqual(h.posts, []);
  } finally {
    host.remove();
    h.model.page = page;
    sandbox.setScreen = setScreen;
    h.restore();
  }
}

async function checkMissingStartAfterCancel() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const lines = [rxElectronicLine(), rxElectronicLine("合成錠乙", {rp_no: 2, drug_code: "690000002",
      started_on: "2026-11-20", ended_on: "2026-11-26"})];
    const current = rxPreviousRecord({lines, rp_numbers: [1, 2], prep_groups: [], mixes: [],
      period_confirmed_at: null, period_confirmed_by: null});
    const form = h.run("rxForm")(1, current, () => assert.fail("cancelled"));
    document.body.append(form);
    await settle();
    const jump = button(form, "開始日へ"), start = rxRps(form)[0].inputs.started_on;
    jump.click();
    assert.equal(document.activeElement, start);
    let locked;
    h.review(() => {locked = jump.disabled; return false;});
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.reviews.length, 1);
    assert.equal(locked, true);
    assert.ok(!jump.disabled && form.contains(jump));
    jump.focus();
    jump.click();
    assert.equal(document.activeElement, start);
    assert.equal(start.value, "");
    assert.equal(h.updated().length, 0);
  } finally {h.restore();}
}

async function checkPrescriptionProblemLinkAndConfirmation() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const instructions = [{kind: "2", text: "一包化"}, {kind: "7", text: "2錠"}];
    const values = rxPreviousRecord({lines: [rxElectronicLine("合成錠", {supplements: instructions})], rp_numbers: [1]});
    const prior = h.run("rxForm")(1, values, () => {});
    await settle();
    const guide = rxRps(prior)[0].directions.supplements;
    const issue = h.run("rxProblems")(prior, ["lines.1.direction.single.2"])[0];
    assert.match(issue.text, /1回使用量/);
    assert.equal(issue.input, guide.fields[1].input);
    const misplaced = h.run("rxProblems")(prior, ["lines.1.direction.site_mismatch.2"])[0];
    assert.match(misplaced.text, /用法と部位/);
    assert.equal(misplaced.input, guide.fields[1].input);
    const conflict = h.run("rxProblems")(prior, ["lines.1.direction.form.product"])[0];
    assert.match(conflict.text, /薬品と剤形/);
    assert.equal(conflict.input, rxRps(prior)[0].inputs.form);
    // The harness stores the creation spelling. Real HTML elements expose uppercase tagName.
    assert.equal(guide.panel.tagName.toUpperCase(), "DETAILS");
    guide.panel.tagName = "DETAILS";
    h.run("revealEditorField")(issue.input);
    assert.equal(guide.panel.open, true);
    h.run("trackEditor")(prior, false);

    const form = h.run("rxForm")(1, rxPreviousRecord(), () => {});
    await settle();
    const rp = rxRps(form)[0];
    rp.inputs.started_on.value = "2026-12-10";
    rp.inputs.ended_on.value = "2026-12-01";
    rp.detail.hidden = true;
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.posts.filter(([path]) => path.endsWith("prescription.update")).length, 0, "nothing is saved with a problem");
    const link = find(form, node => node.tagName === "button" && node.textContent.includes("終了日には開始日以降の日付を入力してください。"));
    assert.ok(link, "the problem is listed as a link");
    assert.equal(rp.detail.hidden, false, "the single invalid date is revealed immediately");
    assert.equal(document.activeElement, rp.inputs.ended_on);
    rp.detail.hidden = true;
    link.onclick();
    assert.equal(rp.detail.hidden, false, "the link opens the closed detail row of the rp");
    assert.equal(document.activeElement, rp.inputs.ended_on, "and moves to the field");
    h.run("trackEditor")(form, false);

    // The confirmation: one review, one write of confirm-periods, and the result said.
    const confirms = [];
    let reloads = 0;
    const waiting = rxPreviousRecord({period_confirmed_at: null, period_confirmed_by: null});
    const saved = h.run("rxForm")(1, waiting, async () => {reloads++;});
    h.writes["pharmacy/prescription.confirm-periods"] = sent => {
      confirms.push(sent);
      return {ok: true, data: {record: {...waiting, version: 4, period_confirmed_at: 1796000000, period_confirmed_by: 1}}};
    };
    await settle();
    const status = saved.querySelector(".rx-period-status");
    const go = find(status, node => node.tagName === "button" && node.textContent === "服用期間を確定する（薬剤師）");
    assert.ok(go && !go.hidden, "a pharmacist is offered the confirmation when every line has its start");
    const reviewsBefore = h.reviews.length;
    await go.onclick();
    await settle();
    assert.deepEqual(h.reviews.slice(reviewsBefore).map(review => [review.title, review.accept]),
      [["保存済みの服用期間を確認", "服用期間を確定"]], "one review before the confirmation");
    assert.equal(confirms.length, 1, "the acceptance writes the confirmation once");
    assert.ok(!Object.hasOwn(confirms[0], "carryover_review_digest"));
    assert.deepEqual([confirms[0].id, confirms[0].expected_version], [7, 3]);
    assert.deepEqual([confirms[0].expected_patient_id, confirms[0].expected_patient_version, confirms[0].expected_allergies_digest],
      [1, h.patient.version, h.patient.allergies_digest]);
    assert.match(content(status), /服用期間を確定しました/);
    assert.equal(reloads, 1);

    const uncertain = h.run("rxForm")(1, waiting, async () => {reloads++;});
    await settle();
    const again = button(uncertain, "服用期間を確定する（薬剤師）");
    h.writes["pharmacy/prescription.confirm-periods"] = () => ({ok: true, data: {record: {}}});
    await again.onclick(); await settle();
    assert.ok(again.disabled && !uncertain.querySelector(".rx-main-area").inert);
    assert.equal(reloads, 1, "an incomplete receipt is not a confirmed record");

    const holder = new Element("div");
    const stale = h.run("rxForm")(1, waiting, () => {});
    holder.append(stale);
    await settle();
    const rejected = () => ({ok: false, status: 409, data: {error: "version_conflict"}});
    h.writes["pharmacy/prescription.confirm-periods"] = rejected;
    h.answers["hc/pharmacy/prescriptions"] = {items: [waiting]};
    const retry = button(stale, "服用期間を確定する（薬剤師）");
    await retry.onclick(); await settle();
    assert.equal(retry.disabled, false);
    const latest = {...waiting, version: 4, note: "合成の訂正"};
    for (const key of ["patient", "actor", "view"]) {
      let finish;
      h.answers["hc/pharmacy/prescriptions"] = () => new Promise(resolve => {finish = resolve;});
      const before = h.reviews.length, previous = h.model[key];
      const pending = retry.onclick(); await settle();
      h.model[key] = 99;
      finish({items: [latest]});
      await pending; await settle();
      h.model[key] = previous;
      assert.equal(h.reviews.length, before + 1, "no stale conflict dialog after changing " + key);
      await retry.onclick();
      assert.equal(h.reviews.length, before + 1, "restoring the scope alone cannot revive the refused edition");
      assert.equal(retry.getAttribute("aria-disabled"), "true");
      h.answers["hc/pharmacy/prescriptions"] = {items: [waiting]};
      stale.entryVisibility(true);
      await stale.entryVisibility(false);
      assert.equal(retry.getAttribute("aria-disabled"), null, "the same edition has been verified on return");
    }
    h.answers["hc/pharmacy/prescriptions"] = {items: [latest]};
    h.writes["pharmacy/prescription.update"] = rejected;
    const note = stale.querySelector('[name="note"]');
    h.type(stale, "合成の入力", note);
    h.review(options => options.collect ? options.collect() : false);
    await stale.onsubmit({preventDefault() {}}); await settle();
    assert.equal(h.reviews.at(-1).accept, "入力を破棄して最新を開く");
    assert.equal(note.value, "合成の入力");
    assert.equal(holder.firstChild, stale);
    assert.equal(h.updated().length, 1);
    h.review(options => options.collect ? options.collect() : true);
    await stale.onsubmit({preventDefault() {}}); await settle();
    assert.equal(holder.firstChild.querySelector('[name="note"]').value, latest.note);
    assert.equal(h.updated().length, 2);
    h.answers["hc/pharmacy/prescriptions"] = {items: [{...latest, version: 5, voided_at: 1796000000}]};
    await button(holder.firstChild, "服用期間を確定する（薬剤師）").onclick(); await settle();
    assert.match(content(holder), /取消済みの処方/);
    assert.equal(holder.querySelector(".rx-form"), null);

    // A line without its start: guidance with the count, and no confirmation button.
    const partial = rxPreviousRecord({period_confirmed_at: null, period_confirmed_by: null});
    partial.lines[3].started_on = null;
    const missing = h.run("rxForm")(1, partial, () => {});
    await settle();
    const guidance = missing.querySelector(".rx-period-status");
    assert.equal(content(guidance).trim(), "服用期間　未確定（開始日未入力　1薬）");
    assert.equal(find(guidance, node => node.tagName === "button" && node.textContent.includes("服用期間を確定")), null,
      "no confirmation while a start is missing");
  } finally {h.restore();}
}

// #1122 (owner decision 6, 2026-12-20): while 定期・臨時 is left at 未入力, the heading row says the prescription will be
// read as an estimate; choosing a kind removes the note, and going back to 未入力 brings it back.
async function checkPrescriptionKindEstimateNote() {
  const h = rxWorkspaceHarness();
  try {
    const text = "未入力は推定扱い";
    const noteOf = form => form.querySelector(".rx-kind-note");
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    const kind = form.querySelector('[name="prescription_kind"]');
    assert.equal(kind.value, "");
    assert.ok(noteOf(form), "the note sits in the heading row");
    assert.equal(noteOf(form).textContent, text, "未入力 is said to be read as an estimate");
    assert.ok(form.querySelector(".rx-sheet-row").querySelector(".rx-kind-note"), "next to the kind, in the heading row of the table");
    h.type(form, "regular", kind);
    assert.equal(noteOf(form).textContent, "", "choosing a kind removes the note");
    h.type(form, "", kind);
    assert.equal(noteOf(form).textContent, text, "going back to 未入力 brings it back");
    h.run("trackEditor")(form, false);
    const saved = h.run("rxForm")(1, rxPreviousRecord(), () => {});
    await settle();
    assert.equal(noteOf(saved).textContent, "", "a prescription with its kind carries no note");
    h.run("trackEditor")(saved, false);

    // Review 2026-12-20: 前回Do (and 「続けて …をDo」, the same path) writes the kind without an input event; the note
    // follows it both ways.
    const doWith = async (previous, before = null) => {
      const refs = {patient_id: 1, prescription_id: previous.prescription_id, version: previous.version, issued_on: previous.issued_on,
        institution: previous.institution, department: previous.department, prescription_kind: previous.prescription_kind};
      h.answers["hc/pharmacy/prescriptions"] = {items: [previous], more: false, previous: [refs]};
      const opened = h.run("rxForm")(1, null, () => {});
      await settle();
      const field = opened.querySelector('[name="prescription_kind"]');
      if (before !== null) h.type(opened, before, field);
      await opened.querySelector(".rx-do").onclick();
      await settle();
      return [opened, field];
    };
    const [regular, regularKind] = await doWith(rxPreviousRecord());
    assert.equal(regularKind.value, "regular", "前回Do copies 定期");
    assert.equal(noteOf(regular).textContent, "", "a kind copied by 前回Do removes the note");
    h.run("trackEditor")(regular, false);
    const [unset, unsetKind] = await doWith(rxPreviousRecord({prescription_kind: ""}), "regular");
    assert.equal(unsetKind.value, "", "前回Do copies 未入力 over a chosen kind");
    assert.equal(noteOf(unset).textContent, text, "an unset kind copied by 前回Do brings the note back");
    h.run("trackEditor")(unset, false);
  } finally {h.restore();}
}

// Review (CodeRabbit, third pass) 2026-12-20: a kind read from the usage leaves when the usage can no longer be read;
// a hand choice stays.
async function checkPrescriptionUsageKindLeaves() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    const rp = rxRps(form)[0], {usage, form: kind} = rp.inputs;
    h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([RX_TEST_PRN]);
    usage.focus(); h.type(form, RX_TEST_PRN.code); h.flush(); await settle();
    assert.match(content(rp.querySelector(".rx-usage-choice")), /1050110000000000/);
    h.press(form, "Enter"); await settle();
    assert.equal(rp.values().direction.code, "", "a code alone cannot confirm an unknown dosage form");
    h.press(form, "ArrowDown"); h.press(form, "Enter");
    assert.equal(rp.values().direction.code, RX_TEST_PRN.code);
    assert.equal(rp.kind, "", "a chosen timing never decides the dosage form");
    assert.ok(document.activeElement === kind);
    h.type(form, "1", kind);
    assert.match(content(rp.querySelector(".rx-direction-warning")), /一致しません/);
    h.type(form, "2", kind);
    assert.equal(rp.kind, "prn");
    assert.equal(rp.querySelector(".rx-direction-warning").textContent, "");
    h.type(form, "10", rp.inputs.times);
    h.type(form, "合成の別用法", usage);
    usage.listeners.blur();
    assert.equal(rp.values().direction.code, "");
    assert.equal(rp.kind, "prn");
    assert.equal(rp.values().times, 10);
    assert.match(content(rp.querySelector(".rx-usage-status")), /候補を選んで/);
    assert.ok(!h.posts.some(([path]) => path.endsWith("usage.preview")));
  } finally {h.restore();}
}

// The way to the confirmation on the read view: who may confirm sees the button, everyone else sees why not.
async function checkPrescriptionConfirmationAccess() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const waiting = rxPreviousRecord({period_confirmed_at: null, period_confirmed_by: null});
  const label = "服用期間を確定する（薬剤師）";
  const draw = async (level, qualification) => {
    h.model.meta.write_level = level;
    h.model.resident = level === "clinical_confirm";
    h.model.staff[0].qualifications = [qualification];
    const form = h.run("rxForm")(1, waiting, () => {});
    await settle();
    const status = form.querySelector(".rx-period-status");
    h.run("trackEditor")(form, false);
    return {status, confirm: button(status, label)};
  };
  try {
    const signedOut = await draw("nonclinical_write", "pharmacy.pharmacist");
    assert.ok(!signedOut.confirm, "no confirmation without a login");
    assert.match(content(signedOut.status), /服用期間の確定は、薬剤師が常駐モードでログインして行います/);
    const clerk = await draw("clinical_confirm", "core.clerk");
    assert.equal(clerk.confirm.hidden, true);
    assert.match(content(clerk.status), /薬剤師による服用期間の確定待ち/);
    const pharmacist = await draw("clinical_confirm", "pharmacy.pharmacist");
    assert.ok(h.run("rxShown")(pharmacist.confirm), "no folded or hidden part stands before the button");
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

async function checkSavedCarryover() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const preview = "pharmacy/prescription.preview", confirm = "pharmacy/prescription.confirm-periods";
  const record = rxPreviousRecord({period_confirmed_at: null, period_confirmed_by: null});
  const basis = {digest: "e".repeat(64), positions: [2], reason: "basis_changed"};
  const reply = carryover_review => ({ok: true, data: {carryover_review}});
  try {
    const form = h.run("rxForm")(1, record, () => {});
    await settle();
    const go = button(form, "服用期間を確定する（薬剤師）");
    const writes = () => h.posts.filter(([path]) => path.endsWith(confirm));
    for (const invalid of [undefined, {}, {...basis, digest: "bad"}, {...basis, reason: "unknown"},
      ...[null, [1], ["2"], [2, 2]].map(dispensing_positions => ({...basis, dispensing_positions})),
      ...[[], [0], [5], [1, 1], ["2"], [2, 1]].map(positions => ({...basis, positions}))]) {
      h.writes[preview] = () => reply(invalid);
      await go.onclick();
      assert.match(content(form.querySelector(".rx-period-status")), /履歴を更新/);
    }
    for (const [owner, key, value] of [[record, "version", 4], [h.model, "actor", 2], [h.model, "patient", 2],
      [h.model.meta, "write_level", "nonclinical_write"], [h.model.staff[0], "qualifications", []],
      [record.lines[1], "drug_name", "合成の別薬"]]) {
      const original = owner[key];
      let release;
      h.writes[preview] = () => new Promise(resolve => {release = () => resolve(reply(basis));});
      const pending = go.onclick();
      await go.onclick();
      owner[key] = value;
      release();
      await pending;
      owner[key] = original;
    }
    assert.equal(h.reviews.length, 0);
    h.writes[preview] = () => reply(basis);
    let checked = false;
    h.review(({controls, accept}) => {
      const notice = controls[0], box = notice.querySelector('[name="review_carryover"]');
      assert.match(content(notice), /根拠が変わり.*2行目.*見本錠B 10mg.*2026-11-20〜2026-12-17/s);
      if (checked) {
        assert.match(content(notice), /次の薬をすべて.*1行目.*見本錠A.*2行目/s);
        assert.doesNotMatch(content(notice), /見本軟膏|見本クリーム/);
        assert.match(content(notice), /見本錠B 10mg.*朝.*服用開始.*前回の交付記録が変わりました/s);
        assert.equal(content(notice).split("前回の交付記録").length, 2);
        const panel = document.createElement("div");
        panel.append(...controls);
        notice.querySelectorAll("button")[1].click();
        assert.match(content(document.activeElement), /見本錠B 10mg/);
        assert.ok(!box.checked);
      } else assert.doesNotMatch(content(notice), /見本錠A/);
      assert.equal(accept, "処方全体の服用期間を確定");
      assert.ok(box.required && !box.checked);
      box.checked = checked;
      return true;
    });
    await go.onclick();
    assert.equal(writes().length, 0);
    // Only the second of the two changed lines has a new delivery record.
    basis.dispensing_positions = [2];
    basis.positions = [1, 2];
    checked = true;
    h.writes[confirm] = () => ({ok: true, data: {record: {...record, version: 4, period_confirmed_at: 1, period_confirmed_by: 1}}});
    await go.onclick();
    assert.equal(writes().length, 1);
    const expected = {actor: 1, id: 7, expected_version: 3, expected_patient_id: 1, expected_patient_version: 2,
      expected_allergies_digest: h.patient.allergies_digest};
    assert.deepEqual(h.posts.at(-2)[1], {...expected, review_carryover: true});
    assert.deepEqual(writes()[0][1], {...expected, carryover_review_digest: basis.digest});
  } finally {h.restore();}
}

async function checkCorrectionConfirmation() {
  for (const [kept, invalidated, text] of [[true, false, /確定済みのまま/], [false, false, /^処方全体が確定待ち/],
    [false, true, /根拠が変わり.*日付は残り.*確定待ち/], [true, true, null]]) {
    const h = rxWorkspaceHarness();
    try {
      const form = h.run("rxForm")(1, rxPreviousRecord(), () => {});
      await settle();
      h.writes["pharmacy/prescription.preview"] = body => rxChecked(body,
        {period_confirmation_kept: kept, carryover_invalidated: invalidated});
      h.type(form, "合成の訂正", form.querySelector(kept && !invalidated ? '[name="note"]' : '[name="department"]'));
      h.review(() => false);
      await form.onsubmit({preventDefault() {}});
      assert.equal(h.reviews.length, Number(Boolean(text)));
      if (text) assert.match(h.reviews[0].fields.find(([key]) => key === "訂正後の服用期間")[1], text);
      assert.equal(h.updated().length, 0);
    } finally {h.restore();}
  }
}

async function checkNextRegularDisclosure() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const {form, grid, node, toggle, open} = await rxOutlookEditor(h);
    assert.equal(node.previousElementSibling, grid.legend);
    assert.ok(!node.open);
    const reads = () => h.posts.filter(([, body]) => body.next_regular_outlook);
    assert.equal(reads().length, 0);
    h.writes["pharmacy/prescription.preview"] = body => rxChecked(body, {
      instruction_comparison: {status: "uncomparable", items: [{kind: "packing", status: "uncomparable",
        changed_axes: [], uncomparable_axes: ["presence"], previous_positions: [1], current_positions: [],
        ...(body.entry_summary && {previous_number: 1, current_number: null})}]},
      ...(body.next_regular_outlook && {next_regular_outlook: rxOutlookReply(body)}),
    });
    h.flush();
    await settle();
    await open();
    assert.doesNotMatch(content(node), /比較元が変わりました/);
    assert.equal(reads()[0][1].onetime, undefined);
    toggle();
    assert.ok(!node.open && !content(node).includes("候補"));
    const snapshot = JSON.stringify(grid.collect());
    await open();
    assert.deepEqual(reads()[1][1].onetime, {group_nos: [1]});
    assert.match(content(node), /見本錠A.*次回に照合する.*今回の夕は別包.*期間未確定.*次回に再照合が必要.*見本錠B/s);
    assert.match(content(grid.legend), /夕は別包/);
    button(form, "差分・確認").click();
    assert.ok(form.querySelector(".rx-comparison").contains(node));
    button(form, "処方内容").click();
    assert.equal(node.previousElementSibling, grid.legend);
    let reviewed;
    h.review(options => {
      const field = options.fields.find(([name]) => name === "今回だけの包装");
      reviewed = field[2]();
      return false;
    });
    await form.onsubmit({preventDefault() {}});
    assert.ok(reviewed && node.open);
    assert.equal(form.querySelectorAll(".rx-next-regular").length, 1);
    assert.equal(node.previousElementSibling, grid.legend);
    assert.equal(reads().length, 2);
    assert.equal(h.created().length, 0);
    assert.equal(JSON.stringify(grid.collect()), snapshot);
    const {next_regular_outlook, ...sent} = reads()[1][1];
    const checked = h.posts.filter(([path, body]) => path.endsWith(".preview") && !body.next_regular_outlook).at(-1)[1];
    assert.equal(next_regular_outlook, true);
    assert.equal(sent.entry_summary, true);
    assert.deepEqual(checked, sent);
    toggle();
    assert.ok(!node.open);
    assert.equal(JSON.stringify(grid.onetime.request()), "{}");
    assert.equal(JSON.stringify(grid.collect()), snapshot);
  } finally {h.restore();}
}

async function checkNextRegularTimings() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const {open, node, grid} = await rxOutlookEditor(h);
    const original = JSON.stringify(grid.collect());
    let override;
    h.writes["pharmacy/prescription.preview"] = body => {
      const view = rxOutlookReply(body);
      const {text = "今回の朝は一包化。次回は同じ構成なら一包化が候補", ...changes} = override;
      const detail = {...view.details[0], timing: "morning", ...changes};
      const {timing, position, drug_name, source_ref} = detail;
      view.current.splice(1, 0, {timing, position, drug_name, source_ref, text});
      view.details.splice(1, 0, detail);
      return rxChecked(body, {next_regular_outlook: view});
    };
    const headers = role => node.querySelectorAll("th").filter(cell => cell.getAttribute("role") === role);
    override = {};
    await open();
    assert.equal(headers("columnheader").length, 3);
    const names = headers("rowheader");
    assert.equal(names.length, 2);
    assert.doesNotMatch(content(node), /薬剤[12]|false/);
    const first = content(names[0].parentNode);
    assert.match(first, /見本錠A.*今回の朝は一包化.*今回の夕は別包.*同じ構成なら一包化が候補/s);
    for (const phrase of ["次回に照合する", "一包化が候補", "期間未確定", "次回に再照合が必要"]) {
      assert.equal(first.split(phrase).length, 2);
    }
    const ref = {source_prescription_id: 18, source_prescription_version: 2, source_position: 1};
    for (override of [{drug_name: "異なる薬"}, {position: 8}, {source_ref: ref}, {reference: "uncomparable"},
      {period_confirmed: true}, {period_status: "unknown"}, {confirmation_only: true}, {recheck_required: false},
      {classification: "needs_recheck_next"}, {reasons: ["latest_strength_change"]}, {label: "次回要確認"},
      {text: "今回の朝は一包化。次回は要確認"}, {text: "朝の原文を維持"}, {timing: "evening", text: "今回の夕は別包。次回は同じ構成なら一包化が候補"}]) {
      await open();
      assert.equal(headers("rowheader").length, 3, JSON.stringify(override));
      if (override.source_ref) assert.match(content(node), /処方ID 18 第2版 1行目/);
      if (override.text) assert.ok(content(node).includes(override.text.split("。")[0]));
    }
    assert.equal(JSON.stringify(grid.collect()), original);
    const [a, b] = grid.rows();
    b.inputs.drug_name.value = a.inputs.drug_name.value;
    override = {};
    await open();
    const duplicate = headers("rowheader");
    assert.equal(duplicate.length, 2);
    assert.match(content(duplicate[0]), /見本錠A.*剤1 薬剤1/s);
    assert.match(content(duplicate[1]), /見本錠A.*剤1 薬剤2/s);
    for (const [left, right, repeated] of [
      ["見本錠A 5mg", "見本錠A  5mg", true],
      ["見本錠Ａ ５ｍｇ", "見本錠a5MG", true],
      ["見本Ｃ錠　5mg", "見本\tc錠５ＭＧ", true],
      ["ガゼ錠Ｂ ２mg", "ｶﾞｾﾞ錠b　2MG", true],
      ["合成錠ß", "合成錠SS", true],
      ["合成錠ı", "合成錠i", false],
      ["ガゼ錠Ｂ ２mg", "ｶﾞｾﾞ錠b　3MG", false],
      ["ガゼ錠", "がぜ錠", false],
    ]) {
      a.inputs.drug_name.value = left;
      b.inputs.drug_name.value = right;
      const before = JSON.stringify(grid.collect());
      override = {};
      await open();
      const displayed = headers("rowheader");
      assert.deepEqual(displayed.map(cell => cell.querySelector("strong").textContent), [left, right]);
      if (repeated) {
        assert.match(content(displayed[0]), /剤1 薬剤1/);
        assert.match(content(displayed[1]), /剤1 薬剤2/);
        // A matching display key alone cannot identify the submitted line.
        override = {drug_name: right};
        await open();
        const mismatched = headers("rowheader");
        assert.equal(mismatched.length, 3);
        assert.equal(mismatched[1].querySelector("strong").textContent, right);
        assert.doesNotMatch(content(mismatched[1]), /薬剤[12]/);
      } else assert.doesNotMatch(content(node), /薬剤[12]/);
      assert.equal(JSON.stringify(grid.collect()), before);
    }
    b.inputs.drug_name.value = a.inputs.drug_name.value;
    override = {position: null, source_ref: ref, text: "朝は前回非交付。次回は自動追加せず確認"};
    await open();
    const previous = headers("rowheader")[1];
    assert.doesNotMatch(content(previous), /薬剤[12]/);
    assert.match(content(previous.parentNode), /処方ID 18 第2版 1行目/);
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {h.restore();}
}

async function checkNextRegularReviewScroll() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const {getBoundingClientRect} = Element.prototype;
  try {
    const {form, node, open, toggle} = await rxOutlookEditor(h);
    toggle();
    toggle();
    const panel = new Element("div"), summary = node.querySelector("summary");
    panel.className = "review-details";
    panel.getBoundingClientRect = () => ({bottom: 467});
    const rows = node.lastElementChild;
    rows.replaceChildren = (...children) => {
      Element.prototype.replaceChildren.apply(rows, children);
      if (children.length) panel.scrollTop = 0; // WebKit can reset the offset on reflow.
    };
    summary.offsetHeight = 80;
    let bottom = 587;
    Element.prototype.getBoundingClientRect = () => ({bottom});
    h.writes["pharmacy/prescription.preview"] = body => rxChecked(body,
      body.next_regular_outlook ? {next_regular_outlook: rxOutlookReply(body)} : {});
    const observed = [];
    h.review(async options => {
      panel.append(options.fields.find(([name]) => name === "次回の定期")[2]());
      for (const action of ["clipped", "fits", "scroll", "focus", "page"]) {
        node.open = false;
        await node.ontoggle();
        panel.scrollTop = 0;
        summary.scrollOptions = null;
        summary.focus();
        bottom = action === "fits" ? 450 : 587;
        const pending = open();
        if (action === "scroll") panel.scrollTop += 50;
        if (action === "focus") panel.focus();
        if (action === "page") summary.offsetHeight = 0;
        await pending;
        observed.push([action, summary.scrollOptions?.block, document.activeElement === summary, panel.scrollTop, content(node)]);
      }
      return false;
    });
    await form.onsubmit({preventDefault() {}});
    assert.deepEqual(observed.map(row => row.slice(0, 4)), [
      ["clipped", "start", true, 0], ["fits", undefined, true, 0], ["scroll", undefined, true, 50],
      ["focus", undefined, false, 0], ["page", undefined, true, 0],
    ]);
    for (const row of observed) assert.match(row.at(-1), /次回に照合する/);
    assert.equal(h.created().length, 0);
  } finally {
    if (getBoundingClientRect) Element.prototype.getBoundingClientRect = getBoundingClientRect;
    else delete Element.prototype.getBoundingClientRect;
    h.restore();
  }
}

async function checkNextRegularReasons() {
  const h = rxWorkspaceHarness();
  try {
    const {open, node, grid, toggle} = await rxOutlookEditor(h);
    toggle();
    let projection;
    h.writes["pharmacy/prescription.preview"] = body => rxChecked(body, {next_regular_outlook: projection(rxOutlookReply(body))});
    projection = view => {
      view.current[0].text = "今回の夕は別包。次回は要確認";
      Object.assign(view.details[0], {label: "次回要確認", classification: "needs_recheck_next",
        reasons: ["composition_changed_by_stop", "consecutive_or_missing_normal"], period_confirmed: true, period_status: "confirmed"});
      view.current[1].text = "今回の夕は中止。次回の追加なし";
      Object.assign(view.details[1], {label: "今回で終了", classification: "ends_this_time",
        reasons: ["latest_stop"], period_status: "ends_this_time"});
      return view;
    };
    await open();
    assert.doesNotMatch(content(node), /次回は要確認/);
    assert.match(content(node), /次回要確認.*中止で同包.*「今回だけ」が続いた.*期間確定済み.*今回で終了.*今回の夕は中止/s);
    projection = view => {
      Object.assign(view.details[0], {label: "次回要確認", reasons: ["delivery_conflict", "ambiguous_dispense_breakdown"],
        stock: {status: "reserved", days: 7, scope: "current"}});
      view.details[1].stock = {status: "used", days: 7, scope: "previous"};
      return view;
    };
    await open();
    assert.match(content(node), /交付記録が一致しません.*手持ちから7日分を予定.*前回の処方.*7日分を活用済み/s);
    assert.doesNotMatch(content(node), /交付の内訳を確認/);
    const reads = h.posts.length;
    node.open = false;
    await node.ontoggle();
    assert.match(content(node.querySelector("summary")), /見本錠.*交付記録が一致しません/);
    assert.doesNotMatch(content(node.querySelector("summary")), /7日分|活用済み/);
    await open();
    assert.equal(h.posts.length, reads);
    assert.doesNotMatch(content(node.querySelector("summary")), /見本錠/);
    projection = view => {
      view.current[0].text = "今回の夕は臨時・別包。次回の追加なし";
      Object.assign(view.details[0], {label: "今回で終了", classification: "ends_this_time",
        reasons: ["temporary_addition"], period_status: "ends_this_time"});
      const ref = {position: null, drug_name: "合成F", timing: "morning",
        source_ref: {source_prescription_id: 7, source_prescription_version: 3, source_position: 4}};
      view.current.push({...ref, text: "朝は前回非交付。次回は自動追加せず確認"});
      view.details.push({...ref, label: "次回要確認", classification: "needs_recheck_next", reference: "previous_zero_dispense",
        reasons: ["previous_zero_dispense"], period_status: "not_applicable", period_confirmed: false,
        confirmation_only: true, recheck_required: true});
      return {...view, zero_dispense_status: "ok"};
    };
    await open();
    assert.match(content(node), /今回で終了.*夕は臨時.*合成F.*次回要確認.*前回非交付.*確認のみ/s);
    for (const [status, reason] of [["new_patient", "新患のため比較元なし"], ["temporary_only", "臨時薬のみ"],
      ["failed", "比較または見通しの取得に失敗"], ["denied", "閲覧できません"], ["expired", "版が失効"], ["not_fetched", "比較を未取得"]]) {
      projection = view => ({...view, status, reason, details: null, expanded: false, owner: null});
      await open();
      assert.ok(content(node).includes(reason));
      assert.doesNotMatch(content(node), /合成F|見本錠|一包化が候補/);
      assert.match(content(grid.legend), /今回だけ/);
    }
    projection = view => ({...view, status: "failed", reason: "比較に失敗"});
    await open();
    assert.doesNotMatch(content(node), /見本錠|候補/);
    projection = view => ({...view, details: view.details.reverse()});
    await open();
    assert.match(content(node), /取得できません/);
    assert.doesNotMatch(content(node), /見本錠/);
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {h.restore();}
}

async function checkNextRegularComparisonRace() {
  for (const first of ["comparison", "outlook", "pending", "defaults", "dispensing"]) {
    const h = rxWorkspaceHarness();
    try {
      const {form, node, open, grid} = await rxOutlookEditor(h);
      const requests = [];
      h.writes["pharmacy/prescription.preview"] = body => new Promise(resolve => {
        requests.push((version, digest = version) => resolve(rxChecked(body, {
          digest: String(digest).repeat(64), comparison_state: "ok", differences: ["夕の包Aを変更"],
          previous: {prescription_id: 7, version, issued_on: "2026-10-22", institution: "合成医院", department: ""},
          ...(body.next_regular_outlook && {next_regular_outlook: rxOutlookReply(body)}),
        })));
      });
      const original = JSON.stringify(grid.collect());
      h.flush();
      await settle();
      assert.equal(requests.length, 1);
      const compare = async () => {requests[0](1); await settle();};
      if (first !== "outlook" && first !== "pending") await compare();
      // Refreshing either source closes the explanation but leaves the comparison visible.
      if (first === "defaults") {
        h.answers["hc/pharmacy/prep-defaults"] = {items: []};
        await form.querySelector(".rx-default-bar").apply();
      }
      if (first === "dispensing") form.refreshDispensing();
      const reading = open();
      assert.equal(requests.length, 2);
      if (first === "pending") await compare();
      requests[1](2);
      await reading;
      if (first === "outlook") {
        assert.match(content(node), /次回に照合する/);
        await compare();
      }
      const outlook = form.querySelector(".rx-outlook");
      assert.match(content(outlook), /第1版/);
      assert.match(content(node), /比較元が変わりました/, first);
      assert.doesNotMatch(content(node), /次回に照合する|一包化が候補/);
      node.open = false;
      await node.ontoggle();
      const reopened = open();
      requests[2](2, 1); // Same digest, different previous edition.
      await reopened;
      assert.doesNotMatch(content(node), /次回に照合する/);
      const retry = button(node, "前回ともう一度比較する").onclick();
      await settle(); // The retry can first renew the read and carry-over choices.
      assert.equal(requests.length, 4, first);
      requests[3](2);
      await retry;
      assert.match(content(outlook), /第2版/);
      const fresh = open();
      requests[4](2);
      await fresh;
      assert.match(content(node), /次回に照合する/);
      assert.equal(JSON.stringify(grid.collect()), original);
      assert.equal(h.created().length + h.updated().length, 0);
    } finally {h.restore();}
  }
}

async function savedEvidenceScope() {
  const h = rxWorkspaceHarness();
  try {
    const rx = rxPreviousRecord(), make = h.run("rxForm");
    const copy = make(1, rx, () => {}, {copiedFrom: {id: 7, version: 3, patient: h.patient}});
    copy.grid.rows()[0].openMore();
    assert.equal(copy.querySelector(".rx-evidence-host"), null);
    let finish;
    h.answers["hc/pharmacy/prescriptions"] = params => params.part === "source-comparison" ?
      new Promise(resolve => {finish = resolve;}) : {items: []};
    const form = make(1, rx, () => {}), [row] = form.grid.rows();
    await settle();
    row.openMore();
    assert.ok(button(row.moreBox, "保存版を比較"));
    assert.match(content(row.moreBox), /保存版を照合中/);
    h.model.staff[0].active = false;
    form.refreshActorRead();
    finish({disabled: false, rows: []});
    await settle();
    assert.doesNotMatch(content(row.moreBox), /照合中|照合できません/);
    assert.equal(form.querySelector(".rx-evidence"), null);
    assert.equal(h.reviews.length, 0);
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {h.restore();}
}

module.exports = [
  whenPharmacy(collected("P7 薬局の確認で処方の版と行が揃ったときだけ開く", checkOfficePrescriptionLinks)),
  whenPharmacy(collected("1793 訂正の確認を取り消して開始日へ戻る", checkMissingStartAfterCancel)),
  whenPharmacy(collected("1793 開始日が残る1薬を訂正する", checkPartialPeriodHandover)),
  whenPharmacy(collected("1882 登録後の指図選択を操作説明に表示", () => {
    const h = rxWorkspaceHarness();
    try {
      assert.match(h.run("RX_KEY_HINTS"), /登録した処方を調剤ボードで開く.*種別と訪問日/);
      assert.deepEqual(h.posts, []);
    } finally {h.restore();}
  })),
  whenPharmacy(collected("1887 checkNextRegularComparisonRace", checkNextRegularComparisonRace)),
  whenPharmacy(collected("1887 checkNextRegularDisclosure", checkNextRegularDisclosure)),
  whenPharmacy(collected("1887 checkNextRegularTimings", checkNextRegularTimings)),
  whenPharmacy(collected("1887 checkNextRegularReviewScroll", checkNextRegularReviewScroll)),
  whenPharmacy(collected("1887 checkNextRegularReasons", checkNextRegularReasons)),
  whenPharmacy(collected("1880 複製元は照会せず職員の失効後は遅延応答を破棄", savedEvidenceScope)),
  whenPharmacy(collected("1750 根拠の一部が変わったら採用中の全行を再確認して処方全体を確定", checkSavedCarryover)),
  whenPharmacy(collected("1754 訂正で服用期間の確定を維持する場合と外す場合を区別", checkCorrectionConfirmation)),
  whenPharmacy(direct(checkPaperRowIdentity)),
  whenPharmacy(direct(checkPortionCodesAtCopy)),
  whenPharmacy(direct(checkReviewTargets)),
  whenPharmacy(collected("1731 確認した薬・日付に直接戻り、削除後や旧版では移動・保存しない", checkDirectReviewEdits)),
  whenPharmacy(collected("服用期間の確定に届く条件と理由", checkPrescriptionConfirmationAccess)),
  whenPharmacy(collected("1731 確認中に書込権限が変わった処方は登録も訂正もしない", checkReviewWriteLevel)),
  whenPharmacy(collected("処方の入力・確認・保存の一致", checkPrescriptionReviewConsistency)),
  whenPharmacy(collected("同じ剤に薬品を追加・単位とキーボード操作", checkPrescriptionAddDrugKeys)),
  whenPharmacy(collected("処方の分量内訳", checkPrescriptionAmountDetails)),
  whenPharmacy(collected("1084-2 checkPrescriptionMenusAndPanels", checkPrescriptionMenusAndPanels)),
  whenPharmacy(collected("1084-2 checkPrescriptionOutlookComparison", checkPrescriptionOutlookComparison)),
  whenPharmacy(direct(checkInsertedDrugRemovedSupplements)),
  whenPharmacy(collected("1084-2 checkPrescriptionProblemLinkAndConfirmation", checkPrescriptionProblemLinkAndConfirmation)),
  whenPharmacy(collected("1084-2 checkPrescriptionConfirmationLock", checkPrescriptionConfirmationLock)),
  whenPharmacy(collected("1084-2 checkPrescriptionKindEstimateNote", checkPrescriptionKindEstimateNote)),
  whenPharmacy(collected("1084-2 checkPrescriptionUsageKindLeaves", checkPrescriptionUsageKindLeaves)),
];
