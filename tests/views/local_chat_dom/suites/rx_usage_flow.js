"use strict";
// U05. The office number, a confirmed official direction and a raw draft stay distinct.
const assert = require("node:assert/strict");
const {document, content, settle} = require("../runtime");
const {whenPharmacy, collected} = require("../registry");
const {RX_TEST_AM, RX_TEST_MEALS, RX_TEST_PRN, RX_TEST_SKIN, rxOfficial, rxElectronicLine, rxPreviousRecord,
  rxFillLine, rxWorkspaceHarness} = require("../rx_support");
const candidates = "hc/pharmacy/usage-candidates";
const typed = async (h, form, usage, text, wait = false) => {
  usage.focus();
  h.type(form, text);
  if (wait) {h.flush(); await settle();}
  h.press(form, "Enter");
  await settle();
};
const preset = {number: 1, text: RX_TEST_AM.name}, ten = {number: 10, text: RX_TEST_MEALS.name};
const stored = lines => rxPreviousRecord({lines, rp_numbers: lines.map(line => line.rp_no), prep_groups: [], mixes: [],
  direction_masters: {[RX_TEST_AM.code]: RX_TEST_AM, [RX_TEST_MEALS.code]: RX_TEST_MEALS}});

async function checkExactUsageNumbersAndCodes() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    const [rp] = form.grid.rps(), [row] = form.grid.rows();
    const {usage, form: kind, days, per_day: count} = rp.inputs;
    const lookup = (value, wait) => typed(h, form, usage, value, wait);
    const code = () => rp.values().direction.code;
    h.type(form, "合成の薬", row.inputs.drug_name);
    h.type(form, "1", kind);
    const numbers = [ten, preset];
    let hits = [RX_TEST_AM];
    h.answers[candidates] = ({q}) => [preset.text, ten.text].includes(q) ?
      rxOfficial(q === ten.text ? [RX_TEST_MEALS] : hits) : rxOfficial([], numbers);
    for (const [value, wait, picked] of [["１", false, RX_TEST_AM], ["10", true, RX_TEST_MEALS], ["1", true, RX_TEST_AM]]) {
      await lookup(value, wait);
      assert.equal(code(), picked.code);
      assert.equal(usage.value, picked.name);
      assert.equal(count.value, String(picked.per_day));
      assert.equal(document.activeElement, days);
      assert.equal(rp.directions.chosenFor(row), true);
      assert.equal(content(rp.querySelector(".rx-usage-number")), "番号 " + value.normalize("NFKC"));
      assert.deepEqual(Array.from(rp.values().timings), []);
    }
    await lookup("あさ");
    await rp.querySelector(".rx-usage-shortcut").onclick();
    assert.equal(code(), "", "a shortcut selected from partial kana is only a search");
    assert.equal(usage.value, ten.text);
    assert.equal(count.value, "");
    const duplicate = {...RX_TEST_AM, code: "1011000400000099"};
    hits = [RX_TEST_AM, duplicate];
    await lookup("1");
    assert.equal(code(), "");
    assert.equal(count.value, "");
    assert.match(content(rp.querySelector(".rx-usage-status")), /複数/);
    h.press(form, "Enter");
    assert.equal(code(), "", "pressing Enter twice does not select a partial or ambiguous hit");
    h.press(form, "ArrowDown"); h.press(form, "ArrowDown");
    const second = rp.querySelectorAll(".rx-usage-choice")[1];
    assert.match(content(second), /内服.*1011000400000099/);
    assert.equal(usage.getAttribute("aria-activedescendant"), second.id);
    h.press(form, "Enter");
    assert.equal(code(), duplicate.code);
    h.answers[candidates] = rxOfficial([duplicate, RX_TEST_AM]);
    await lookup(RX_TEST_AM.code, true);
    assert.equal(code(), RX_TEST_AM.code, "the confirmed code can be later in the list");
    h.answers[candidates] = rxOfficial([duplicate, duplicate]);
    await lookup(duplicate.code);
    assert.equal(code(), "");
    h.answers[candidates] = rxOfficial([RX_TEST_PRN]);
    await lookup(RX_TEST_PRN.code);
    assert.equal(code(), "");
    assert.equal(usage.value, RX_TEST_PRN.code);
    const wrong = rp.querySelector(".rx-usage-choice");
    assert.equal(wrong.getAttribute("aria-disabled"), "true");
    wrong.onclick();
    assert.equal(code(), "");
    h.type(form, "2", kind);
    wrong.onclick();
    assert.equal(code(), "", "changing the form cannot revive an older candidate");
    await rp.querySelector(".rx-usage-retry").onclick();
    h.press(form, "Enter");
    assert.equal(code(), RX_TEST_PRN.code);
    assert.equal(document.activeElement, rp.inputs.times);
    assert.ok(h.reads.filter(([path]) => path === candidates).every(([, params]) =>
      Object.keys(params).sort().join() === "form,master,q"));
  } finally {h.restore();}
}

async function checkUsageInterruptions() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, stored([rxElectronicLine()]), () => {});
    await settle();
    const [rp] = form.grid.rps(), {usage, form: kind} = rp.inputs;
    const status = rp.querySelector(".rx-usage-status"), retry = rp.querySelector(".rx-usage-retry");
    const code = () => rp.values().direction.code;
    usage.focus();
    usage.listeners.compositionstart();
    h.type(form, "あさ");
    h.press(form, "Enter", {isComposing: true, keyCode: 229});
    h.flush(); await settle();
    assert.ok(h.run("rxProblems")(form).some(issue => issue.input === usage && issue.text.includes("変換")));
    assert.ok(!h.reads.some(([path]) => path === candidates));
    usage.value = RX_TEST_AM.name;
    usage.listeners.compositionend();
    assert.equal(code(), RX_TEST_AM.code);
    let release;
    h.answers[candidates] = () => new Promise(resolve => {release = resolve;});
    await typed(h, form, usage, "1");
    assert.match(content(status), /検索しています/);
    assert.equal(rp.querySelector(".rx-usage-other"), null);
    h.type(form, "2", kind);
    release(rxOfficial([], [preset]));
    await settle();
    assert.equal(code(), "");
    assert.equal(usage.value, "1");
    assert.match(content(status), /再検索/);
    h.type(form, "1", kind);
    for (const replaced of [[], [ten], [{...preset, text: ten.text}], [{...preset, active: false}]]) {
      h.answers[candidates] = rxOfficial([], [preset]);
      usage.focus(); h.type(form, "1"); h.flush(); await settle();
      h.answers[candidates] = rxOfficial([], replaced);
      h.press(form, "Enter"); await settle();
      assert.equal(usage.value, "1");
      assert.equal(code(), "");
      assert.equal(retry.hidden, false);
      assert.match(content(status), /登録が変わり/);
    }
    h.answers[candidates] = ({q}) => {
      if (q === "1") return rxOfficial([], [preset]);
      throw new Error("synthetic");
    };
    await typed(h, form, usage, "1");
    assert.equal(usage.value, "1");
    assert.match(content(status), /取得できません/);
    assert.equal(rp.querySelector(".rx-usage-other"), null);
    h.answers[candidates] = rxOfficial([]);
    await retry.onclick();
    assert.equal(usage.value, "1");
    assert.equal(code(), "");
    assert.match(content(status), /一致する番号がありません/);
    await typed(h, form, usage, "合成の原文 1日3回 朝昼夕");
    assert.match(content(status), /該当する正式用法がありません/);
    assert.equal(code(), "");
    rp.querySelector(".rx-usage-other").onclick();
    assert.equal(code(), "0X0XXXXXXXXX0000");
    assert.equal(rp.values().per_day, null);
    assert.deepEqual(Array.from(rp.values().timings), []);
    assert.ok(!rp.directions.chosenFor(form.grid.rows()[0]));
    for (const key of ["actor", "patient"]) {
      h.answers[candidates] = () => new Promise(resolve => {release = resolve;});
      await typed(h, form, usage, RX_TEST_AM.code);
      const previous = h.model[key];
      h.model[key]++;
      release(rxOfficial([RX_TEST_AM]));
      await settle();
      assert.equal(code(), "", key + " changed while looking up a code");
      assert.equal(usage.value, RX_TEST_AM.code);
      h.model[key] = previous;
    }
  } finally {h.restore();}
}

async function checkOnlyConflictingDoseIsMarked() {
  const h = rxWorkspaceHarness();
  try {
    const lines = ["甲", "乙", "丙", "丁"].map((label, i) => rxElectronicLine("合成錠" + label, {
      drug_code: "69000000" + (i + 1), amount: i === 1 ? "2" : "0.5", single: i === 1 ? "2" : "", rp_no: i === 3 ? 2 : 1,
    }));
    const form = h.run("rxForm")(1, stored(lines), () => {});
    await settle();
    const {grid} = form, [rp, other] = grid.rps(), [one, two, three, four] = grid.rows();
    const untouched = JSON.stringify([other.values(), grid.collect().lines[3]]);
    const issues = () => h.run("rxProblems")(form);
    assert.equal(rp.querySelectorAll('[name="usage"]').length, 1);
    assert.equal(rp.querySelectorAll('[name="days"]').length, 1);
    assert.match(content(rp.detail), /ここから下を新しい剤に分ける/);
    h.answers[candidates] = rxOfficial([RX_TEST_MEALS]);
    await typed(h, form, rp.inputs.usage, RX_TEST_MEALS.code);
    assert.equal(issues().length, 1);
    assert.equal(issues()[0].input, two.more.single);
    assert.ok([one, three, four].every(row => !row.amountCheck && !row.doseProblems().length));
    assert.match(content(two.querySelector(".rx-amount-summary")), /1回量.*1日量/);
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.updated().length, 0);
    const jump = form.querySelector(".form-problems").querySelector("button");
    assert.match(content(jump), /剤1 薬剤2.*1回量/);
    jump.click();
    assert.equal(document.activeElement, two.more.single);
    assert.equal(two.amountRow.hidden, false);
    assert.ok(one.amountRow.hidden && three.amountRow.hidden && four.amountRow.hidden);
    for (const invalid of ["1/0", "0/3", "1/2/3", "2/33333333333", "0.666666"]) {
      h.type(form, invalid, two.more.single);
      assert.equal(issues()[0].input, two.more.single);
      assert.equal(grid.collect().lines[1].dosage.single, invalid);
    }
    h.type(form, "０２／０３", two.more.single);
    assert.equal(issues().length, 0);
    assert.equal(grid.collect().lines[1].dosage.single, "０２／０３");
    h.type(form, "", two.more.single);
    two.amountRow.querySelector(".rx-portion-toggle").click();
    ["0.1", "0.2", "1.71"].forEach((value, index) => h.type(form, value, two.portions[index]));
    assert.equal(issues()[0].input, two.portions[0]);
    h.type(form, "1.7", two.portions[2]);
    assert.equal(issues().length, 0, "the exact sum is 2");
    two.parts.detail.onclick();
    assert.match(content(two), /不均等 0.1錠・0.2錠・1.7錠/);
    assert.equal(JSON.stringify([other.values(), grid.collect().lines[3]]), untouched);
    await form.onsubmit({preventDefault() {}});
    const saved = h.updated()[0][1].values.lines;
    assert.deepEqual(saved.slice(0, 3).map(line => line.per_day), [3, 3, 3]);
    assert.deepEqual(saved[1].dosage.portions, ["0.1", "0.2", "1.7"]);
    assert.equal(saved[3].per_day, 1);
  } finally {h.restore();}
}

async function checkDoseBasisAndPrecision() {
  const h = rxWorkspaceHarness();
  try {
    const injection = {code: "3071000000000011", name: "合成の注射指示", forms: ["5"], per_day: 1};
    const cases = [["1", RX_TEST_AM, "1日量", "錠"], ["2", RX_TEST_PRN, "1回量", "錠"],
      ["3", RX_TEST_SKIN, "全量", "g"], ["5", injection, "全量", "mL"]];
    for (const [kind, entry, label, unit] of cases) {
      const expected = rxElectronicLine("合成薬", {form: kind, entry, unit, amount: "0.5"});
      const form = h.run("rxForm")(1, stored([expected]), () => {});
      await settle();
      const [rp] = form.grid.rps(), [row] = form.grid.rows();
      const {amount, potency} = row.inputs, summary = row.querySelector(".rx-amount-summary");
      assert.equal(amount.getAttribute("aria-label"), "剤1 薬剤1 " + label);
      assert.equal(content(row.querySelector(".rx-amount-label")), label);
      assert.ok(h.run("rxDose")(expected).includes(label + " 0.5" + unit));
      h.type(form, "100単位キット", row.inputs.unit);
      assert.ok(content(summary).includes(label + " 0.5 100単位キット"));
      h.type(form, "", amount);
      assert.ok(content(summary).includes("単位 100単位キット"));
      h.type(form, unit, row.inputs.unit);
      assert.ok(!content(summary).includes("キット"));
      h.type(form, "", amount);
      assert.ok(h.run("rxProblems")(form).some(problem => problem.input === amount && problem.text.includes(label)));
      for (const value of ["1/2", "1000000", "0.000001", "０．５", "999999.99999"]) {
        h.type(form, value, amount);
        assert.equal(form.grid.collect().lines[0].dosage.amount, value);
        assert.equal(content(summary).includes("小数5桁"), !["０．５", "999999.99999"].includes(value));
      }
      h.type(form, "０．５", amount);
      h.type(form, "", potency);
      assert.ok(h.run("rxProblems")(form).some(problem => problem.input === potency));
      h.type(form, "1", potency);
      h.type(form, "mg", row.more.standard_unit);
      h.type(form, "0.0123450", row.more.conversion);
      assert.ok(row.amountRow.hidden);
      assert.match(content(summary), /換算 1.*＝0.0123450mg（登録時 0.01235mg）/);
      assert.equal(row.parts.detail.getAttribute("aria-describedby"), summary.id);
      const line = form.grid.collect().lines[0];
      assert.equal(line.dosage.conversion, "0.0123450");
      const preview = {...line, dosage: {...line.dosage, amount: "0.5", conversion: "0.01235"}};
      assert.ok(h.run("rxSamePrescriptionLine")(preview, line));
      const reopened = h.run("rxForm")(1, stored([preview]), () => {});
      assert.equal(reopened.grid.rows()[0].inputs.amount.value, "0.5");
      assert.equal(reopened.grid.rows()[0].more.conversion.value, "0.01235");
      assert.match(content(h.run("rxTable")([preview])), /換算 1.*＝0.01235mg/);
      if (kind === "1") {
        h.type(form, "2", rp.inputs.form);
        assert.equal(rp.inputs.days.value, "7");
        assert.equal(rp.inputs.times.value, "");
        assert.match(content(rp.usageRow), /日分.*空に.*回分/);
        assert.ok(h.run("rxProblems")(form).some(problem => problem.input === rp.inputs.days));
        assert.equal(amount.value, "０．５");
        assert.ok(row.amountCheck);
        h.type(form, "1", rp.inputs.form);
        assert.equal(row.amountCheck, null);
        h.type(form, "3", rp.inputs.interval_days);
        assert.ok(rp.detail.hidden);
        assert.match(content(rp.usageRow.querySelector(".rx-schedule-text")), /間隔 3日/);
      } else if (kind === "3") {
        const summary = rp.directions.supplements.panel.querySelector("summary");
        assert.match(content(summary), /部位 合成部位/);
        assert.match(summary.getAttribute("aria-label"), /部位 合成部位/);
      }
    }
  } finally {h.restore();}
}

async function checkManualAndReadUsageParity() {
  const h = rxWorkspaceHarness();
  try {
    const line = rxElectronicLine("合成錠", {amount: "0.5"});
    const manual = h.run("rxForm")(1, null, () => {});
    const record = {lines: [{...line, usage: "", direction: {...line.direction, code: ""}, per_day: null,
      selection_digest: "d".repeat(64)}], product_units: {1: "錠"}, issued_on: "2026-12-20"};
    const read = h.run("rxForm")(1, record, () => {});
    const notes = h.run("rxReadNotes")(read, {record, read_id: "synthetic", checks: [{kind: "usage", rp: 1, read: "合成の原文"}]});
    await settle();
    await rxFillLine(h, manual, line);
    const [rp] = read.grid.rps();
    await typed(h, read, rp.inputs.usage, RX_TEST_AM.code);
    assert.deepEqual(Array.from(notes.request().selected_usage_rows), [1]);
    const draft = read.grid.collect().lines[0], entered = manual.grid.collect().lines[0];
    assert.ok(h.run("rxSamePrescriptionLine")(entered, draft));
    assert.equal(h.run("rxDose")(draft), "1日量 0.5錠");
    assert.equal(h.run("rxDose")(draft), h.run("rxDose")(entered));
  } finally {h.restore();}
}

module.exports = [checkExactUsageNumbersAndCodes, checkUsageInterruptions, checkOnlyConflictingDoseIsMarked,
  checkDoseBasisAndPrecision, checkManualAndReadUsageParity].map(check => whenPharmacy(collected(check.name, check)));
