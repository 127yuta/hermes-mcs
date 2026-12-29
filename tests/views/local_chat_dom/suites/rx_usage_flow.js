"use strict";
// U05. The office number, a confirmed official direction and a raw draft stay distinct.
const assert = require("node:assert/strict");
const {StubEvent, document, content, button, settle} = require("../runtime");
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

const focusUsage = rp => {
  rp.inputs.usage.focus();
  rp.inputs.usage.dispatchEvent(new StubEvent("focus", {target: rp.inputs.usage}));
};

async function checkSamePrescriptionUsageReuseSixRps() {
  const h = rxWorkspaceHarness();
  try {
    h.answers[candidates] = rxOfficial([afterBreakfast]);
    const form = h.run("rxForm")(1, null, () => {}), {grid} = form;
    await settle();
    const usageReads = () => h.reads.filter(([path]) => path === candidates).length;
    const daysPlan = [7, 14, 21, 28, 30, 10];
    const [rp1] = grid.rps(), [row1] = grid.rowsOf(rp1);
    for (const [k, v] of [["drug_name", "合成反復錠01"], ["amount", "1"], ["unit", "錠"], ["potency", "1"]]) h.type(form, v, row1.inputs[k]);
    h.type(form, "1", rp1.inputs.form);
    await typed(h, form, rp1.inputs.usage, RX_TEST_AM.code);
    h.type(form, String(daysPlan[0]), rp1.inputs.days);
    const morning = rp1.timingBoxes.find(b => b.name === "timing-morning");
    assert.ok(morning); morning.checked = true; morning.dispatchEvent(new StubEvent("input", {target: morning}));
    grid.prep.groups.push({group_no: 1, kind: "one_pack", label: "", timings: [], keys: [row1.dataset.key]});
    assert.equal(usageReads(), 1);
    for (let i = 1; i < 6; i++) {
      const pending = grid.pendingRow();
      for (const [k, v] of [["drug_name", "合成反復錠0" + (i + 1)], ["amount", String(i + 1)], ["unit", "錠"], ["potency", "1"]]) {
        h.type(form, v, pending.inputs[k]);
      }
      const rp = grid.rps()[i];
      h.type(form, "1", rp.inputs.form);
      h.type(form, String(daysPlan[i]), rp.inputs.days);
      focusUsage(rp);
      const choices = rp.querySelectorAll(".rx-usage-same");
      assert.equal(choices.length, 1);
      assert.match(content(choices[0]), /１日１回朝食後　服用[\s\S]*剤1.*この処方内/);
      assert.equal(usageReads(), 1);
      if (i === 1) {
        assert.equal(rp.directions.choosing(), false, "passive display must not block F8/Shift+Enter");
        h.press(form, "Enter");
        assert.equal(rp.values().direction.code, "");
        h.press(form, "Tab");
        assert.equal(rp.querySelectorAll(".rx-usage-choice").length, 0);
        focusUsage(rp);
        h.press(form, "ArrowDown");
        assert.equal(rp.directions.choosing(), true, "highlighted option marks choosing active");
        h.press(form, "Enter");
      } else if (i <= 3) {h.press(form, "ArrowDown"); h.press(form, "Enter");}
      else rp.querySelector(".rx-usage-same").onclick();
      assert.deepEqual([rp.values().direction.code, rp.inputs.usage.value, rp.inputs.per_day.value, rp.inputs.days.value,
        pending.inputs.drug_name.value, pending.inputs.amount.value, rp.directions.chosenFor(pending), document.activeElement],
      [RX_TEST_AM.code, RX_TEST_AM.name, "1", String(daysPlan[i]), "合成反復錠0" + (i + 1), String(i + 1), true, rp.inputs.days]);
      assert.deepEqual(Array.from(rp.values().timings), []);
    }
    assert.equal(usageReads(), 1);
    assert.deepEqual(grid.prep.groups[0].keys, [row1.dataset.key]);
    assert.equal(h.posts.length, 0);
    const manual = h.run("rxForm")(1, null, () => {});
    await settle();
    await rxFillLine(h, manual, rxElectronicLine("合成反復錠02", {amount: "2", days: 14, drug_code: "", code_system: ""}));
    assert.deepEqual([grid.collect().lines[1].direction.code, grid.collect().lines[1].usage, grid.collect().lines[1].per_day],
      [manual.grid.collect().lines[0].direction.code, manual.grid.collect().lines[0].usage, manual.grid.collect().lines[0].per_day]);
    const p7 = grid.pendingRow();
    h.type(form, "合成確認錠07", p7.inputs.drug_name);
    const rp7 = grid.rps()[6];
    h.type(form, "1", rp7.inputs.form);
    focusUsage(rp7);
    assert.equal(rp7.querySelectorAll(".rx-usage-same").length, 1);
    h.answers[candidates] = ({q}) => q === RX_TEST_MEALS.name ? rxOfficial([RX_TEST_MEALS]) : rxOfficial([], [ten]);
    await typed(h, form, rp7.inputs.usage, "10");
    assert.equal(rp7.values().direction.code, RX_TEST_MEALS.code);
    assert.equal(content(rp7.querySelector(".rx-usage-number")), "番号 10");
  } finally {h.restore();}
}

async function checkSamePrescriptionUsageExclusions() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, null, () => {}), {grid} = form;
    await settle();
    const addRp = (name, formCode = "1") => {
      const row = grid.rows().length === 1 && !grid.rows()[0].inputs.drug_name.value ? grid.rows()[0] : grid.pendingRow();
      h.type(form, name, row.inputs.drug_name);
      const rp = grid.rpOf(row);
      h.type(form, formCode, rp.inputs.form);
      return rp;
    };
    const sameCount = rp => {focusUsage(rp); return rp.querySelectorAll(".rx-usage-same").length;};
    const amDupCode = {...RX_TEST_AM, code: "1011000400000099"};
    const retired = {...RX_TEST_AM, code: "1011000400000088", name: "１日１回起床後　服用", end: "20250331"};
    const needExtra = {...RX_TEST_AM, code: "1011000400000077", name: "１日○回　服用", per_day: null, specify_count: true};
    const rpDummy = addRp("合成原文薬");
    h.answers[candidates] = rxOfficial([]);
    h.type(form, "独自の原文用法", rpDummy.inputs.usage);
    h.flush(); await settle();
    rpDummy.querySelector(".rx-usage-other").onclick();
    for (const [name, f, entry] of [["合成頓服薬", "2", RX_TEST_PRN], ["合成外用薬", "3", RX_TEST_SKIN],
      ["合成廃止薬", "1", retired], ["合成指定薬", "1", needExtra]]) {
      const rp = addRp(name, f);
      h.answers[candidates] = rxOfficial([entry]);
      await typed(h, form, rp.inputs.usage, entry.code);
    }
    // Master-level same-name different-code selection is excluded even with 1 RP.
    const rpMasterAmb = addRp("合成マスタ重複薬");
    h.answers[candidates] = rxOfficial([RX_TEST_AM, amDupCode]);
    h.type(form, RX_TEST_AM.name, rpMasterAmb.inputs.usage); h.flush(); await settle();
    rpMasterAmb.querySelectorAll(".rx-usage-choice")[0].onclick();
    const rpTarget = addRp("合成対象薬");
    assert.equal(sameCount(rpTarget), 0);
    rpMasterAmb.inputs.usage.value = ""; rpMasterAmb.inputs.usage.dispatchEvent(new StubEvent("input", {target: rpMasterAmb.inputs.usage}));
    for (const [name, entry] of [["合成朝後1", afterBreakfast], ["合成朝前1", beforeBreakfast]]) {
      const rp = addRp(name);
      h.answers[candidates] = rxOfficial([entry]);
      await typed(h, form, rp.inputs.usage, entry.code);
    }
    const rpBefore = grid.rps().at(-1);
    assert.equal(sameCount(rpTarget), 2);
    h.press(form, "Enter"); assert.equal(rpTarget.values().direction.code, ""); rpTarget.directions.close();
    for (const [text, name] of [["朝食前に服用", beforeBreakfast.name], ["毎日朝食後に服用", RX_TEST_AM.name]]) {
      rpTarget.directions.supplements.replace([{kind: "2", text}]);
      assert.equal(sameCount(rpTarget), 1);
      assert.ok(content(rpTarget.querySelector(".rx-usage-same")).includes(name));
      assert.equal(rpTarget.inputs.per_day.value, "");
      rpTarget.directions.close();
    }
    rpTarget.directions.supplements.replace([]);
    const rpDup = addRp("合成同名異コード");
    h.answers[candidates] = rxOfficial([amDupCode]);
    await typed(h, form, rpDup.inputs.usage, amDupCode.code);
    assert.equal(sameCount(rpTarget), 1);
    assert.match(content(rpTarget.querySelector(".rx-usage-same")), /朝食前/);
    rpTarget.directions.close();
    h.type(form, "4", rpTarget.inputs.form); assert.equal(sameCount(rpTarget), 0);
    h.type(form, "1", rpTarget.inputs.form);
    h.type(form, "2", rpTarget.inputs.per_day); assert.equal(sameCount(rpTarget), 0);
    h.type(form, "", rpTarget.inputs.per_day);
    // Target portions (single/gap/mismatch), single-dose count conflict, partial timing mismatch, null _preps, empty source.
    const tRow = grid.rowsOf(rpTarget)[0];
    tRow.portions[0].value = "1"; assert.equal(sameCount(rpTarget), 0);
    tRow.portions[2].value = "1"; assert.equal(sameCount(rpTarget), 0);
    tRow.portions[0].value = tRow.portions[2].value = "";
    h.type(form, "3", tRow.inputs.amount); tRow.more.single.value = "1"; assert.equal(sameCount(rpTarget), 0);
    tRow.more.single.value = "";
    const rpMeals = addRp("合成3回薬");
    h.answers[candidates] = rxOfficial([{...RX_TEST_MEALS, timings: ["morning", "noon", "evening"]}]);
    await typed(h, form, rpMeals.inputs.usage, RX_TEST_MEALS.code);
    rpTarget.directions.supplements.replace([{kind: "2", text: "１日３回毎食後、２週間分"}]);
    assert.equal(sameCount(rpTarget), 1, "filter each candidate against the note even with a blank count field");
    assert.match(content(rpTarget.querySelector(".rx-usage-same")), /１日３回朝昼夕食後/);
    assert.equal(rpTarget.inputs.per_day.value, "");
    rpTarget.directions.supplements.replace([]);
    const tMorning = rpTarget.timingBoxes.find(b => b.name === "timing-morning");
    tMorning.checked = true; assert.equal(sameCount(rpTarget), 1); tMorning.checked = false;
    rpMeals.inputs.usage.value = ""; rpMeals.inputs.usage.dispatchEvent(new StubEvent("input", {target: rpMeals.inputs.usage}));
    grid.instructions.push({kind: "schedule", status: "confirmed", _scope: "group", _preps: [null], value: {}},
      {kind: "topical_mix", status: "confirmed", _scope: "rp", _rps: [rpBefore], value: {}});
    assert.equal(sameCount(rpTarget), 0); grid.instructions.splice(-2, 2);
    h.type(form, "", grid.rowsOf(rpBefore)[0].inputs.drug_name); assert.equal(sameCount(rpTarget), 0);
    h.type(form, "合成朝前1", grid.rowsOf(rpBefore)[0].inputs.drug_name);
    focusUsage(rpTarget);
    const staleOption = rpTarget.querySelector(".rx-usage-same");
    rpBefore.isConnected = false; staleOption.onclick();
    assert.equal(rpTarget.values().direction.code, ""); rpBefore.isConnected = true;
    // Context invalidations are irreversible even if reverted, and edition mismatch closes open menus.
    const received = form.querySelector('[name="received_at"]'), oldReceived = received.value;
    h.type(form, "2026-12-21T09:00", received); h.type(form, oldReceived, received);
    assert.equal(sameCount(rpTarget), 0, "received_at change irreversibly discards candidates");
    h.answers[candidates] = rxOfficial([beforeBreakfast]); await typed(h, form, rpBefore.inputs.usage, beforeBreakfast.code);
    const model = h.run("hc");
    model.actor = 99; assert.equal(sameCount(rpTarget), 0); model.actor = 1;
    assert.equal(sameCount(rpTarget), 0, "actor change irreversibly discards candidates");
    h.answers[candidates] = rxOfficial([beforeBreakfast]); await typed(h, form, rpBefore.inputs.usage, beforeBreakfast.code);
    focusUsage(rpTarget); assert.equal(rpTarget.querySelectorAll(".rx-usage-same").length, 1);
    h.answers[candidates] = {items: [], more: 0, master: {edition: "20990101", listed: false, items: [RX_TEST_AM]}};
    await typed(h, form, rpDup.inputs.usage, "朝食");
    assert.equal(rpTarget.querySelectorAll(".rx-usage-choice").length, 0, "edition mismatch closes open menus");
    assert.equal(sameCount(rpTarget), 0);
  } finally {h.restore();}
}

const restrictedDays = ["平日のみ朝食後に服用", "１週間で１回、朝食後に服用"];
const twiceDaily = "１日に２回、朝夕食後に服用";
const morningEvening = {...RX_TEST_AM, code: "1012040400000000", name: "１日２回朝夕食後　服用", per_day: 2};
const divided = "【分２ 朝夕食後服用】";
const afterBreakfast = {...RX_TEST_AM, timings: ["morning"]};
const beforeBreakfast = {...afterBreakfast, code: "1011000100000000", name: "１日１回朝食前　服用"};
const morningConflicts = [divided, "１日服用１日休み", "毎月１日朝食後に服用", "週２のみ朝食後に服用",
  "１日１回夕食後に服用", "１日１回朝食前に服用"];
const periodInstructions = [...restrictedDays, "１週間につき１回、朝食後に服用", "１日あけて服用", "２日に１錠服用"];
const restrictedSchedules = [
  ...periodInstructions, ...morningConflicts,
  "分 二", "分３ 毎食後服用", "１日１回朝食直後に服用", "１日１回朝食前後", "１日１回朝か夕に服用",
  "１日１回朝食後、体調をみて調節", "分１～２ 朝食後", "朝食後／夕食後", "朝食後又は就寝前",
  "３日内服後に２日休む", "月１のみ", "毎 月 第 一 火 曜", "週2朝食後", "必要時に１日１回朝食後",
  "隔朝１錠", "食後", "夜間", "服用は医師の指示通り", "１日１回朝食後、８時", "休止中",
  "土日祝を除く朝食後", "休日の朝に服用", "週末だけ服用", "２週間で、朝食後に１回", "３日で１錠", "１か月で一度",
  "透析日のみ服用", "１週間の間に１回、朝食後に服用", "１日１回または２回", "１日１回程度", "１日○回",
  "１週に付き一度", "２週間当たり１〜２回", "１か月につき、就寝前に１回", "週に１日だけ服用",
  "１日空けて内服", "１日分をあけて服用", "二日以上あけて投与", "１日の間を開けて服用", "中１日で服用", "１日おいて服用",
  "２日に朝食後のみ", "３日に服用", "２日につき１包", "３日あたり１カプセル", "２日に半錠ずつ服用",
  "２日に１／２錠内服", "二日に０．５mL使用", "１錠／２日", "１枚／週", "２〜３日に１枚貼付",
  "１週間に、夕食後１錠", "週に１錠", "２日に９：００に服用", "１２時間に１回点眼",
  "服用は月曜日の朝食後のみ", "週１回、月曜日朝食後", "月水金の朝に服用",
  "月〜金の朝食後に服用", "１回／週、朝食後に服用", "１日置きに服用",
  "火～木の夕食後", "金-日の就寝前", "水から土まで内服", "二回 / ２週間", "二日置き",
  // The interval may be the whole note. A daily count elsewhere does not cancel it.
  "２日ごと", "2 日 ごとに朝食後", "二日毎に内服", "３日間隔", "２週間おき", "4週毎", "二週間ごと",
  "２日に１回、夕食後", "３日ごとに１日１回", "１２時間ごとに使用", "３か月毎", "２週に一度",
  // Ranges can span the count or its unit, on either side of the period.
  "週１〜２回、朝食後に服用", "週 1～2 回", "週に一から二回", "１週間に１－２回", "週1回〜2回",
  "週（１～２回）就寝前", "１〜２回／週", "一～二回 / ２週間", "週に朝食後１〜２回", "週１～２日",
  "１回／２～３週", "週、朝食後に、１～２回", "週に、９：００に１回", "週１回、１錠ずつ服用",
  "週１回、２週間継続", "週１ないし２回", "週に一、二回",
  "（月）の朝食後のみ服用", "(火)朝食後", "服用は［水］の就寝前のみ", "【木】は９：００に投与",
  "㈮の夕食後に内服", "（土）・（日）の朝のみ", "（月～金）の夕食後", "㊊の朝食後のみ服用", "火（朝食後）のみ服用",
];
const printedFields = "袋に月曜日と服用量、服用時刻を印字";
const largePrint = "袋に月曜日と服用量を大きな文字で印字";
const redPrint = "薬袋に『月曜日』を赤い文字で印字";
const weekdayPrint = "曜日ごとに色を変えて薬袋に印字";
const mixedSchedules = [
  ...[...periodInstructions, ...morningConflicts].flatMap(text => [text + "、" + weekdayPrint, weekdayPrint + "、" + text]),
  "分２、薬袋に曜日を印字", "袋に週２のみ朝食後を印字", "袋に曜日を印字、毎月第一日曜に服用",
  "月水金、薬袋に曜日を印字", "月曜日、" + weekdayPrint, "１日１回朝食前、" + largePrint,
  "曜日ごとに服用量を変えて、薬袋に服用時刻を印字", "曜日ごとに服用、薬袋に曜日を印字",
  "曜日ごとに１錠、赤色で印字", "曜日ごとに朝食後、赤色で薬袋に印字",
  "曜日ごとに１錠、服用時刻を印字", "曜日ごとに朝食後、服用量を印字",
  "曜日ごとに朝食後に服用、薬袋に印字", "月曜朝食後、" + weekdayPrint, weekdayPrint + "、火曜に服用",
  largePrint + "、（火）の朝食後のみ服用", "（水）の就寝前、" + redPrint,
  "２日ごと、" + largePrint, redPrint + "。週１〜２回、朝食後に服用",
  redPrint + "、粉砕：週に１～２回、" + largePrint, "（月）朝食後、服用量を大きな文字で印字",
];

function changeWhileChoosing(h, form, target, {keyboard, text, reusable = false, change}) {
  focusUsage(target);
  const usage = target.inputs.usage, shown = target.querySelector(".rx-usage-same");
  assert.ok(shown, "shown before change: " + text);
  if (keyboard) h.press(form, "ArrowDown");
  change(text);
  assert.equal(target.querySelector(".rx-usage-same"), shown);
  if (keyboard) {
    assert.equal(usage.getAttribute("aria-activedescendant"), shown.id);
    h.press(form, "Enter");
  } else shown.onclick();
  assert.equal(target.values().direction.code, reusable ? RX_TEST_AM.code : "", "recheck on selection: " + text);
  assert.equal(usage.value, reusable ? RX_TEST_AM.name : "");
  assert.equal(usage.getAttribute("aria-expanded"), "false");
  if (!reusable) {
    assert.ok(!target.directions.chosenFor(form.grid.rowsOf(target)[0]), "no pick for QR mapping: " + text);
    assert.equal(form.grid.collect().lines[target.number - 1].direction.code, "", "no code for saving: " + text);
    assert.equal(document.activeElement, usage);
    focusUsage(target);
    assert.equal(target.querySelector(".rx-usage-same"), null);
  }
}

async function checkQrUsageRowChanges(h, open, packing, print) {
  const pick = (form, rp) => typed(h, form, rp.inputs.usage, RX_TEST_AM.code);
  const actions = {
    remove: (grid, row) => grid.removeRow(row),
    split: (grid, row) => grid.split(row),
    move: (grid, row) => grid.moveRow(row, null),
  };
  for (const [action, apply] of Object.entries(actions)) {
    for (const instruction of ["月曜日のみ朝食後に服用", "夕食後に服用"]) {
      const {form, pairs: [[to, from]]} = await open({extraDrug: true, scope: {line: 3}, instruction});
      const {grid} = form, [, kept, removed] = grid.rows();
      await pick(form, from);
      assert.equal(from.directions.reusableCandidate(), null, instruction);
      apply(grid, removed);
      assert.ok(from.directions.chosenFor(kept), "the original selection still applies to the remaining drug");
      if (action !== "remove") {
        const dest = grid.rpOf(removed);
        assert.ok(dest && dest !== from);
        assert.ok(form.readUsageInfo.contextOf(dest, RX_TEST_AM).hasSpecial);
        assert.equal(dest.values().direction.code, RX_TEST_AM.code);
        assert.ok(!dest.directions.chosenFor(removed), "carrying the usage is not an explicit pick");
      }
      focusUsage(to);
      assert.equal(to.querySelectorAll(".rx-usage-same").length, 0, action + " must not unlock reuse: " + instruction);
      await pick(form, from);
      focusUsage(to);
      assert.ok(to.querySelector(".rx-usage-same"), "a new selection applies to the remaining drug");
    }
  }
  const printed = {scope: {line: 3}, instruction: print};
  for (const rule of [printed, {drafts: [packing]}]) for (const join of [false, true]) {
    const {form, pairs: [[dest, from]]} = await open({extraDrug: true, rpCount: 3, ...rule});
    const {grid} = form, [, kept, moved] = grid.rows(), blank = grid.rps()[2];
    await pick(form, from);
    grid.moveRow(moved, dest); // Incompatible until the destination has the same usage.
    assert.equal(grid.rpOf(moved), from);
    assert.ok(from.directions.reusableCandidate(), "a rejected move must keep the pick");
    await pick(form, dest);
    if (join) assert.ok(grid.joinPrevious(from));
    else grid.moveRow(moved, dest);
    assert.equal(grid.rpOf(moved), dest);
    assert.ok(!dest.directions.chosenFor(moved));
    focusUsage(blank);
    assert.ok(!blank.querySelector(".rx-usage-same"), "mixed QR rows cannot supply a choice");
    button(form, "行の操作を戻す").click();
    assert.ok(grid.rpOf(moved) === from && grid.rpOf(kept) === from);
    assert.ok(from.directions.chosenFor(moved) && from.directions.chosenFor(kept));
    assert.equal(from.directions.reusableCandidate(), null, "undo restores the rows without reviving reuse");
    assert.ok(dest.directions.reusableCandidate(), "the destination's independent pick survives undo");
    focusUsage(blank);
    const choice = blank.querySelector(".rx-usage-same");
    assert.match(content(choice), /剤1　この処方内/);
    choice.onclick();
    assert.equal(blank.values().direction.code, RX_TEST_AM.code);
  }
  const {form, pairs: [[to, from]]} = await open({extraDrug: true, ...printed});
  const {grid} = form, [, kept, moved] = grid.rows();
  await pick(form, from);
  h.type(form, "", moved.inputs.drug_name);
  assert.equal(from.directions.reusableCandidate(), null);
  moved.querySelector(".rx-drug-cancel").onclick();
  assert.ok(from.directions.reusableCandidate(), "cancelling a name edit keeps the row");
  grid.moveRow(kept, null);
  assert.ok(from.directions.reusableCandidate(), "moving a non-target keeps the pick");
  button(form, "行の操作を戻す").click();
  changeWhileChoosing(h, form, to, {keyboard: true, text: "second drug in a split", change: () => {
    const inserted = grid.insertRow(from, kept);
    grid.split(inserted);
    assert.ok(grid.rpOf(moved) === grid.rpOf(inserted) && grid.rpOf(moved) !== from);
  }});

  const targets = [1, 3].map(number => ({scope: "line", number}));
  const shared = await open({extraDrug: true, drafts: [{...packing, targets}]});
  const [other] = shared.pairs[0], row = shared.form.grid.rows()[2];
  await pick(shared.form, other);
  shared.form.grid.split(row);
  assert.equal(other.directions.reusableCandidate(), null, "a shared target left its original Rp");
  await pick(shared.form, other);
  assert.ok(other.directions.reusableCandidate());
  button(shared.form, "行の操作を戻す").click();
  assert.equal(other.directions.reusableCandidate(), null, "undo moves the shared target again");
}

async function checkMixedUsageUndo(h, open, packing) {
  const {form, pairs: [[qrBlank, from]]} = await open({extraDrug: true, drafts: [packing]});
  const {grid} = form, moved = grid.rows()[2];
  const addManual = name => {
    const row = grid.pendingRow();
    h.type(form, name, row.inputs.drug_name);
    row.closeDrugPicker();
    const rp = grid.rpOf(row);
    h.type(form, "1", rp.inputs.form);
    h.type(form, "7", rp.inputs.days);
    return rp;
  };
  const dest = addManual("合成手入力A"), blank = addManual("合成手入力B");
  for (const rp of [from, dest]) await typed(h, form, rp.inputs.usage, RX_TEST_AM.code);
  grid.moveRow(moved, dest);
  assert.ok(grid.rpOf(moved) === dest);
  for (const target of [blank, qrBlank]) {
    focusUsage(target);
    assert.ok(!target.querySelector(".rx-usage-same"), "mixed manual and QR drugs cannot supply a choice");
  }
  button(form, "行の操作を戻す").click();
  assert.ok(grid.rpOf(moved) === from);
  focusUsage(qrBlank);
  assert.ok(!qrBlank.querySelector(".rx-usage-same"), "the manual choice cannot cross into a QR field");
  focusUsage(blank);
  assert.ok(blank.querySelector(".rx-usage-same"), "the manual destination keeps its own pick after undo");
}

async function checkQrUsageMergeConflicts(h, open) {
  const evening = {...RX_TEST_AM, code: "1011040000000000", name: "１日１回夕食後　服用"};
  for (const join of [false, true]) {
    const {form, checks} = await open({usage: "1日1回", rpCount: 4});
    const {grid} = form, [morning, dest, from, blank] = grid.rps(), row = grid.rowsOf(from)[0];
    await typed(h, form, morning.inputs.usage, RX_TEST_AM.code);
    h.answers[candidates] = rxOfficial([evening]);
    for (const rp of [dest, from]) await typed(h, form, rp.inputs.usage, evening.code);
    const choice = () => {
      focusUsage(blank);
      return blank.querySelector(".rx-usage-same");
    };
    assert.ok(!choice());
    if (join) assert.ok(grid.joinPrevious(from));
    else grid.moveRow(row, dest);
    assert.equal(grid.rpOf(row), dest);
    assert.ok(!choice(), "merging the evening rows must not hide a conflict with the morning pick");
    assert.equal(dest.directions.reusableCandidate(), null);
    // A match on either original row counts, even if the other has a different reading.
    checks[1].read = "別の原文";
    assert.ok(!choice());
    checks[2].read = "別の原文";
    const shown = choice();
    assert.ok(shown, "unrelated readings must not block the morning pick");
    checks[1].read = "1日1回";
    shown.onclick();
    assert.equal(blank.values().direction.code, "", "recheck all origins before accepting an open option");
    assert.ok(!blank.directions.chosenFor(grid.rowsOf(blank)[0]));
    assert.ok(!choice());
    checks[2].read = "1日1回";
    button(form, "行の操作を戻す").click();
    assert.equal(grid.rpOf(row), from);
    assert.ok(!choice());
  }
}

async function checkQrPackingScheduleUsageReuse() {
  const h = rxWorkspaceHarness();
  try {
    const open = async ({instruction, scope = {rp: 2}, usage = "合成略称", supplement, entry = RX_TEST_AM,
      amount = "1", secondDose, extraDrug = false, drafts = [], rpCount = 2}) => {
      const {per_day} = entry;
      const numbers = Array.from({length: rpCount}, (_, i) => i + 1);
      const record = {issued_on: "2026-12-20", product_units: {1: "錠", 2: secondDose?.unit ?? "錠"}, instruction_drafts: drafts,
        lines: numbers.map(rp_no => rxElectronicLine("合成錠" + rp_no, {rp_no, entry: {name: "", code: "", per_day},
          amount, ...(rp_no === 2 ? secondDose : {}),
          supplements: supplement && rp_no === 2 ? [supplement] : []}))};
      if (extraDrug) record.lines.splice(2, 0, rxElectronicLine("合成錠追加", {rp_no: 2, entry: {name: "", code: "", per_day}}));
      // A resolved QR medicine includes the selection evidence required for preview.
      if (!supplement) for (const line of record.lines) line.selection_digest = "d".repeat(64);
      const checks = numbers.map(rp => ({kind: "usage", rp, read: usage, source: null, per_day}));
      const detail = {kind: "instruction", ...scope, read: instruction};
      if (instruction) checks.push(detail);
      const draft = {source_kind: "rx", read_id: "scan-packing", record, checks};
      const form = h.run("rxForm")(1, record, () => {}, supplement ? {} : {read: draft});
      await settle();
      const [first, second] = form.grid.rps();
      if (secondDose?.unit != null) assert.equal(form.grid.rowsOf(second)[0].inputs.unit.value, secondDose.unit);
      const note = instruction ? (scope.line ? "281 " : scope.rp ? "181 " : "prescription ") + instruction :
        supplement ? "manual " + supplement.text : "111 " + usage;
      h.answers[candidates] = rxOfficial([entry]);
      return {form, note, detail, entry, checks, pairs: [[first, second], [second, first]]};
    };
    const check = async (options, reusable) => {
      const {form, note, pairs, entry} = await open(options), {supplement} = options;
      const [first, second] = pairs[0];
      for (const [source, target] of pairs) {
        await typed(h, form, source.inputs.usage, entry.code);
        assert.equal(source.values().direction.code, entry.code, "official lookup: " + note);
        if (source === second) assert.equal(!!source.directions.reusableCandidate(), reusable, "source eligibility: " + note);
        if (!supplement && target === second) assert.equal(form.readUsageInfo.contextOf(target, entry).eligible, reusable, "QR target: " + note);
        focusUsage(target);
        const choices = target.querySelectorAll(".rx-usage-same");
        assert.equal(choices.length, Number(reusable), (target === second ? "target: " : "source: ") + note);
        assert.equal(target.inputs.usage.value, "");
        if (reusable) {
          choices[0].onclick();
          assert.equal(target.values().direction.code, entry.code, "deliberate reuse: " + note);
          h.type(form, "", target.inputs.usage);
          focusUsage(target);
          h.press(form, "ArrowDown"); h.press(form, "Enter");
          assert.equal(target.values().direction.code, entry.code, "keyboard reuse: " + note);
          h.type(form, "", target.inputs.usage);
        }
        assert.deepEqual(Array.from(second.directions.supplements.values(), item => ({...item})), supplement ? [supplement] : []);
        assert.equal(first.directions.supplements.fields.length, 0);
        h.type(form, "", source.inputs.usage);
      }
    };
    // The same restriction may be the 111 itself or part of a packing/crushing note.
    for (const text of restrictedSchedules) await check({usage: text}, false);
    await check({usage: "院内略称Ａ"}, true);
    await check({usage: "院内略称Ａ、週２のみ"}, false);
    await check({instruction: "一包化：院内略称Ａ"}, false);
    // An ordinary daily regimen is reusable only with the matching official count.
    const placements = text => [{usage: text}, {instruction: "一包化：" + text},
      {scope: {line: 2}, instruction: "粉砕：" + text}, {supplement: {kind: "2", text}}];
    for (const [text, entry, amount] of [[twiceDaily, morningEvening], [divided, morningEvening], ["分二 朝・夕食後", morningEvening],
      ["分３ 毎食後服用", RX_TEST_MEALS],
      ["１日１回朝食前に服用", beforeBreakfast], ["１日３回毎食後、２週間分", RX_TEST_MEALS],
      ["毎日二回、朝夕食後", morningEvening], ["２回／日", morningEvening], ["７日間１日２回、１回１錠", morningEvening, "2"]]) {
      assert.equal(h.run("rxUsageHasSchedule")(text), false, "ordinary daily regimen: " + text);
      for (const where of placements(text)) {
        await check({...where, entry, amount}, true);
        if (amount) await check({...where, entry}, false);
        await check(where, false);
      }
    }
    // A note can state a dose even when neither the 241 nor the 221 fields are filled.
    const oneTablet = "１日１回朝食後、１回１錠";
    for (const text of [oneTablet, "１日１錠を２週間服用", "１錠／日"]) {
      for (const where of placements(text)) {
        await check(where, true);
        for (const secondDose of [{amount: "２．００００００"}, {unit: "包"}, {amount: ""}, {unit: ""}]) {
          await check({...where, secondDose}, false);
        }
      }
    }
    for (const text of ["１日１回朝食後、１回１／２錠", "１日半錠", "０．５錠／１日"]) {
      await check({usage: text, amount: "０．５０００００"}, true);
      await check({usage: text, amount: "0.50001"}, false);
    }
    const dividedDose = {entry: morningEvening, amount: "2", instruction: "粉砕：１日２回、１回１錠"};
    await check({...dividedDose, secondDose: {portions: ["0.5", "1.5"]}}, false);
    await check({...dividedDose, instruction: "粉砕：１日２錠", secondDose: {portions: ["0.5", "1.5"]}}, true);
    await check({entry: morningEvening, usage: "１日朝夕食後１錠"}, false);
    await check({entry: RX_TEST_MEALS, usage: "１日３回毎食後、１回１／３錠"}, true);
    await check({instruction: "粉砕：１日１回朝食後、１回１ｍｇ", secondDose: {unit: "mg"}}, true);
    for (const potency of ["", "2"]) {
      await check({instruction: "粉砕：１日１回朝食後、１回１ｍｇ", secondDose: {unit: "mg", potency}}, false);
    }
    for (const text of ["１日１回朝食後、１回０錠", "１日１／０錠", "１日１．０００００１錠"]) await check({usage: text}, false);
    // A 281 identifies one original medicine. A 111, 181 or manual note does not disambiguate two.
    for (const where of placements(oneTablet)) await check({...where, extraDrug: true}, !!where.scope?.line);
    await check({extraDrug: true, scope: {line: 3}, instruction: oneTablet, secondDose: {amount: "2"}}, true);
    await check({extraDrug: true, scope: {line: 2}, instruction: oneTablet, secondDose: {amount: "2"}}, false);
    await check({scope: {}, instruction: oneTablet}, false);
    // A displayed match cannot be used after a dose edit, even with the original 111 unchanged.
    for (const where of placements(oneTablet)) {
      for (const keyboard of [false, true]) {
        for (const [field, text] of [["amount", "2.000000"], ["unit", "包"]]) {
          const {form, pairs} = await open(where);
          const row = form.grid.rowsOf(pairs[0][1])[0];
          for (const [source, target] of pairs) {
            h.type(form, field === "amount" ? "1" : "錠", row.inputs[field]);
            await typed(h, form, source.inputs.usage, RX_TEST_AM.code);
            changeWhileChoosing(h, form, target, {keyboard, text, change: value => h.type(form, value, row.inputs[field])});
            assert.equal(row.inputs[field].value, text);
            assert.equal(row.more.single.value, "");
            await form.onsubmit({preventDefault() {}});
            assert.equal(h.posts.length, 0, "no preview after a changed dose");
            h.type(form, "", source.inputs.usage);
          }
        }
      }
    }
    // A matching count alone cannot resolve a different or partial set of meal times.
    for (const text of ["１日２回朝昼食後", "分２ 朝夕食前", "朝食後", "１日２回夕食後", "分２ 朝夕食後、就寝前に追加"]) {
      await check({usage: text, entry: morningEvening}, false);
      await check({instruction: "一包化：" + text, entry: morningEvening}, false);
      await check({supplement: {kind: "4", text}, entry: morningEvening}, false);
    }
    for (const [text, reusable] of [
      ...restrictedSchedules.map(text => [text, false]),
      ...mixedSchedules.map(text => [text, false]),
      ["投与は、火・木・土の発熱時に限る", false],
      ["水曜夕食後", false], ["週に２回、朝食後", false],
      ["袋に曜日を印字してください", true], ["袋に曜日を印字する", true],
      ["【一包化してください】", true], ["【薬袋に曜日と用量を印字する】", true],
      ["薬袋に服用量を印刷して下さい。", true], ["曜日を印字しないでください", false],
      ["袋に曜日を印字してください、月曜日のみ服用", false], ["隔日、袋に曜日を印字する", false],
      ["袋に曜日を印字する、１日１回朝食後、１回２錠", false],
      ["１日１回朝食後、１回２錠、袋に曜日を印字してください", false],
      [weekdayPrint, true], ["曜日毎に色分けして分包紙へ印刷", true],
      ["薬袋に曜日ごとに違う色で印字", true], ["曜日ごとに服用量を薬袋に印字", true],
      ["曜日ごとに用量を赤色で印字", true], ["曜日ごとに服用量と服用時刻を色分けして薬袋に印字", true],
      ["曜日ごとに赤色で薬袋に印刷", true], ["薬袋に曜日ごとに文字色を変更して印字", true],
      ["毎日朝食後に服用、" + weekdayPrint, true], [weekdayPrint + "、１日１回朝食後に服用", true],
      ["１日につき１回、朝食後に服用", true], ["１日あたり１錠服用", true], ["１錠／１日", true],
      ["２日間服用", true], ["１日１錠を２週間服用", true], ["７日間１日に１回朝食後", true],
      ["２週間１日１錠", true], ["２週間、毎日１回服用", true], ["１週間分を一包化", true],
      [printedFields, true], ["薬袋に服用時刻、月水金と服用量を印刷", true],
      ["月曜日、服用日、服用回数を薬袋に印字", true],
      ["月・水・金の服用量、服用時刻を印字", true],
      ["袋に月曜日と服用量を大きく印字", true],
      ["薬袋に「月曜日」と赤色で印字", true],
      ["火〜木の服用量を分包紙に青字で印刷", true],
      ["ラベルに金曜日の服用時刻を太く黒色で印刷", true],
      [largePrint, true], [redPrint, true], [largePrint + "、粉砕：" + redPrint, true],
      ["薬袋に（火）と服用時刻を大きめの青い文字で印刷", true],
      ["（木）の服用量を分包紙へ太い字で印刷", true],
      ["薬袋に「月曜日」と印字し、火曜日を青字で印刷", true],
      ["薬袋に月曜日を大きな文字で、服用量を青字で印字", true],
      ["薬袋に（月）と服用量を大きく、赤い文字で印字", true],
      ["毎日１日１回朝食後、" + largePrint, true],
      ["１日１〜２回、朝食後に服用", false], ["１日１回〜２回、朝食後に服用", false],
      ["薬袋に「平日」と「休日」を印字", true], ["平日と休日を薬袋に印字", true],
      ["平日のみ朝食後に服用、" + largePrint, false],
      [printedFields + "、" + twiceDaily, false], [twiceDaily + "、" + weekdayPrint, false],
      ["７日間１日１回朝食後", true], ["２週間１日１回朝食後", true], ["１回／日", true],
      ["毎日朝食後に服用、" + printedFields, true],
      ["毎日、水で服用", true],
      ["袋に月曜日と服用量を大きく印字、火～木の朝食後に服用", false],
      ["月〜金の朝食後、薬袋に「月曜日」と赤色で印字", false],
      ["１回／週、袋に月曜日を大きく印字", false],
      ["薬袋に月曜日を赤色で印刷、２日置きに服用", false],
      [printedFields + "、服用は火木の夕食後のみ", false],
      ["月曜朝食後、" + printedFields, false],
      ["服用は月曜日、服用量と服用時刻を印字", false],
      ["月曜朝食後、服用量を印字", false],
      ["月・水・金の朝、服用量を印字", false],
      ["月水金の朝に服用、服用時刻を印刷", false],
    ]) {
      await check({instruction: "一包化：" + text}, reusable);
      await check({scope: {line: 2}, instruction: "粉砕：" + text}, reusable);
      await check({supplement: {kind: "2", text}}, reusable);
    }
    // An open option must still match both live QR records when it is selected.
    for (const text of [...periodInstructions, ...morningConflicts, twiceDaily, weekdayPrint]) {
      for (const keyboard of [false, true]) {
        for (const scope of [{rp: 2}, {line: 2}]) {
          const instruction = "一包化：" + printedFields;
          const {form, detail, pairs} = await open({instruction, scope});
          for (const [source, target] of pairs) {
            detail.read = instruction;
            await typed(h, form, source.inputs.usage, RX_TEST_AM.code);
            changeWhileChoosing(h, form, target, {keyboard, text, reusable: text === weekdayPrint,
              change: value => {detail.read = "一包化：" + value;}});
            h.type(form, "", target.inputs.usage);
            h.type(form, "", source.inputs.usage);
          }
        }
      }
    }
    // JAHIS 181 kind 02 is packing. Only the note distinguishes dosing from bag printing.
    for (const [read, reusable] of [
      ["一包化：月曜日の朝に服用", false],
      ["一包化：月曜日は、朝食後に服用", false],
      ["一包化：月、水、金は、９：００に投与", false],
      ["一包化：火曜　夕食後に内服", false],
      ["一包化：月・水・金の就寝前に使用", false],
      ["一包化：月、水、金の９：００に投与", false],
      ["一包化：木曜日は１日１回服用", false],
      ["一包化：金曜の朝だけ服用", false],
      ["一包化：土曜日は発熱時に限り服用", false],
      ["一包化：袋に曜日を印字、粉砕：日曜の朝に服用", false],
      ["一包化：袋に月曜日と服用量を印字、火曜日は、朝食後に服用", false],
      ["一包化：月曜日は、朝食後に服用、袋に服用量を印刷", false],
      ["一包化：袋に曜日を印字", true],
      ["一包化", true], ["一包化：袋に曜日を印字、粉砕", true],
      ["一包化：袋に月曜日と服用量を印字", true],
      ["一包化：袋に月曜日の朝と印字", true],
      ["一包化：袋に月曜の服用時刻を印字", true],
      ["一包化：袋に月曜日と印字、粉砕：毎日服用", true],
      ["一包化：毎日朝食後に服用", true],
    ]) await check({instruction: read}, reusable);
    await check({scope: {line: 2}, instruction: "粉砕：袋に月曜日と服用量を印字"}, true);
    await check({scope: {line: 2}, instruction: "粉砕：月曜日は、朝食後に服用"}, false);
    const print = "一包化：袋に曜日を印字してください。", clock = "粉砕：袋に服用時刻を印字する。";
    for (const scope of [{rp: 2}, {line: 2}]) {
      for (const instruction of [print + "、" + clock, clock + "、" + print, print + "、" + print + "、" + clock]) {
        await check({scope, instruction}, true);
      }
      for (const condition of ["月曜日のみ朝食後に服用", "１日１回朝食後、１回２錠", "夕食後に服用"]) {
        await check({scope, instruction: print + "、粉砕：" + condition + "。、" + clock}, false);
      }
    }
    const draft = {kind: "packing", status: "confirmed", targets: [{scope: "line", number: 3}],
      value: {method: "separate", reason: "other", note: oneTablet}};
    await check({extraDrug: true, drafts: [draft], secondDose: {amount: "2"}}, true);
    await check({extraDrug: true, drafts: [{...draft, targets: [{scope: "rp", number: 2}]}]}, false);
    await check({extraDrug: true, drafts: [{...draft, targets: [...draft.targets, {scope: "line", number: 4}]}]}, false);
    await check({extraDrug: true, drafts: [{...draft, timings: ["evening"]}], entry: afterBreakfast}, false);
    await check({extraDrug: true, drafts: [{...draft, timings: ["morning"]}], entry: afterBreakfast}, true);
    const packing = {...draft, targets: [{scope: "rp", number: 2}], value: {method: "one_pack"}};
    const {form, pairs: [[source, target]]} = await open({extraDrug: true, drafts: [packing]});
    await typed(h, form, source.inputs.usage, RX_TEST_AM.code);
    changeWhileChoosing(h, form, target, {keyboard: true, text: "missing QR packing target",
      change: () => form.grid.removeRow(form.grid.rows()[2])});
    form.grid.undo();
    h.type(form, "", source.inputs.usage);
    await typed(h, form, target.inputs.usage, RX_TEST_AM.code);
    changeWhileChoosing(h, form, source, {keyboard: false, text: "lost original row on the supplying Rp",
      change: () => form.grid.removeRow(form.grid.rows()[2])});
    form.grid.undo();
    assert.equal(target.directions.reusableCandidate(), null, "undo cannot revive a pick after losing an instruction target");
    await typed(h, form, target.inputs.usage, RX_TEST_AM.code);
    assert.ok(target.directions.reusableCandidate(), "the restored source can be picked again");
    await checkQrUsageRowChanges(h, open, packing, print);
    await checkQrUsageMergeConflicts(h, open);
    await checkMixedUsageUndo(h, open, packing);
    const crossRp = [{scope: "line", number: 1}, ...draft.targets];
    for (const [targets, sourceRp] of [[packing.targets, 2], [draft.targets, 2], [crossRp, 1]]) {
      const {form, pairs} = await open({extraDrug: true, drafts: [{...packing, targets}]});
      const [from, to] = pairs[sourceRp - 1];
      await typed(h, form, from.inputs.usage, RX_TEST_AM.code);
      focusUsage(to);
      const stale = to.querySelector(".rx-usage-same");
      assert.ok(stale);
      form.grid.removeRow(form.grid.rows()[2]);
      form.grid.undo(); // No candidate check while the row is absent.
      stale.onclick();
      assert.equal(to.values().direction.code, "");
      focusUsage(to);
      assert.equal(to.querySelector(".rx-usage-same"), null, "undo must not restore a pick: " + JSON.stringify(targets));
      await typed(h, form, from.inputs.usage, RX_TEST_AM.code);
      focusUsage(to);
      h.press(form, "ArrowDown"); h.press(form, "Enter");
      assert.equal(to.values().direction.code, RX_TEST_AM.code);
    }
    const unrelated = await open({extraDrug: true, scope: {line: 3}, instruction: print});
    const [from, to] = unrelated.pairs[1];
    await typed(h, unrelated.form, from.inputs.usage, RX_TEST_AM.code);
    unrelated.form.grid.removeRow(unrelated.form.grid.rows()[1]);
    focusUsage(to);
    assert.ok(to.querySelector(".rx-usage-same"), "removing a non-target in the same Rp keeps the pick");
    await check({scope: {}, instruction: "隔日朝食後に服用"}, false);
    // Both 111 records have exactly the same text and explicit count, even for a non-daily course.
    for (const usage of ["隔日朝食後に服用", "２週間服用１週間休薬", "水曜日は、夕食後に服用"]) await check({usage}, false);
    await check({usage: "毎日朝食後に服用"}, true);
    for (const [kind, text, reusable] of [
      ["2", "一包化", true], ["4", "粉砕", true],
      ["2", "袋に曜日を印字", true], ["4", "袋に月曜日と服用量を印字", true],
      ["4", redPrint, true], ["4", largePrint + "、２日ごと", false],
      ["2", "月曜日は、朝食後に服用", false], ["2", "袋に曜日を印字、隔日朝食後に服用", false],
      ["4", "２週間服用１週間休薬、袋に服用量を印字", false], ["5", "用法の続き", false], ["2", "", false],
    ]) await check({supplement: {kind, text}}, reusable);
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

async function checkSameUsageDetailTimings() {
  const h = rxWorkspaceHarness();
  try {
    for (const [entry, slot] of [
      [{...RX_TEST_AM, code: "1031I00000000000", name: "１日１回８時に　服用", timings: []}, "evening"],
      [{...RX_TEST_AM, code: "1031S00000000000", name: "１日１回１８時に　服用", timings: []}, "morning"],
      [RX_TEST_AM, "morning"], // A name alone does not supply a missing master slot.
    ]) for (const scanned of [false, true]) {
      h.answers[candidates] = rxOfficial([entry]);
      const record = {issued_on: "2026-12-20", product_units: {1: "錠", 2: "錠"},
        lines: [1, 2].map(rp_no => rxElectronicLine("合成時点薬" + rp_no, {rp_no,
          entry: {name: "", code: "", per_day: 1}, selection_digest: "d".repeat(64)}))};
      const checks = [1, 2].map(rp => ({kind: "usage", rp, read: "合成略称", per_day: 1}));
      const read = {source_kind: "rx", read_id: "scan-timings", record, checks};
      const form = h.run("rxForm")(1, record, () => {}, scanned ? {read} : {});
      await settle();
      const [first, second] = form.grid.rps(), box = second.timingBoxes.find(b => b.name === "timing-" + slot);
      for (const [source, target] of [[first, second], [second, first]]) {
        await typed(h, form, source.inputs.usage, entry.code);
        for (const keyboard of [false, true]) {
          changeWhileChoosing(h, form, target, {keyboard, text: entry.name, change: () => {box.checked = true;}});
          assert.deepEqual(Array.from(second.values().timings), [slot]);
          await form.onsubmit({preventDefault() {}});
          assert.equal(h.posts.length, 0);
          box.checked = false;
        }
        focusUsage(target);
        target.querySelector(".rx-usage-same").onclick();
        assert.equal(target.values().direction.code, entry.code);
        assert.deepEqual(Array.from(target.values().timings), []);
        h.type(form, "", target.inputs.usage);
        h.type(form, "", source.inputs.usage);
      }
    }
  } finally {h.restore();}
}

async function checkSameUsageCorrectedQrTargets() {
  const h = rxWorkspaceHarness();
  try {
    const product = {name: "合成選択薬", code: "690000002", code_system: "mhlw_medicine", form_code: "1",
      unit: "錠", selection_digest: "a".repeat(64)};
    const replacement = {...product, name: "合成変更薬", code: "690000004", selection_digest: "b".repeat(64)};
    h.answers["hc/pharmacy/drug-search"] = {status: "active", items: [product, replacement]};
    const shown = rp => {focusUsage(rp); return rp.querySelector(".rx-usage-same");};
    const open = async scope => {
      const record = {issued_on: "2026-12-20", product_units: {1: "錠", 3: "錠"},
        lines: [1, 2, 3].map(rp_no => rxElectronicLine(rp_no === 2 ? "" : "合成錠" + rp_no, {rp_no,
          entry: {name: "", code: "", per_day: 1}, ...(rp_no === 2 ? {drug_code: "", code_system: ""} : {selection_digest: "d".repeat(64)})}))};
      const checks = [1, 2, 3].map(rp => ({kind: "usage", rp, read: "合成略称", per_day: 1}));
      checks.push({kind: "drug", line: 2, read: ""});
      if (scope) {
        record.prep_groups = [{group_no: 1, kind: "one_pack", timings: [], positions: [2], label: "", note: ""}];
        record.instruction_drafts = [{kind: "packing", status: "confirmed", targets: [{scope, number: 2}], value: {method: "one_pack"}}];
        checks.push({kind: "instruction", [scope]: 2, read: "一包化：" + printedFields});
      }
      const read = {source_kind: "rx", read_id: "scan-corrected", record, checks};
      const form = h.run("rxForm")(1, record, () => {}, {read});
      await settle();
      const [first, second, third] = form.grid.rps(), row = form.grid.rows()[1];
      await typed(h, form, first.inputs.usage, RX_TEST_AM.code);
      assert.ok(shown(third), "a missing product must not block unrelated Rps");
      assert.equal(shown(second), null);
      h.type(form, product.name, row.inputs.drug_name);
      assert.equal(shown(second), null);
      const confirmAmount = () => {
        assert.ok(row.amountCheck);
        assert.equal(row.inputs.potency.value, "");
        h.type(form, "1", row.inputs.potency);
        row.amountCheck.onclick();
        assert.equal(row.amountCheck, null);
      };
      return {record, form, first, second, third, row, confirmAmount};
    };
    for (const scope of ["line", "rp", null]) {
      const {form, second, third, row, confirmAmount} = await open(scope);
      button(row, "候補にない薬").click();
      for (const [system, code] of [["mhlw_medicine", product.code], ["yj", "9990000F9999"]]) {
        h.type(form, system, row.inputs.code_system);
        h.type(form, code, row.inputs.drug_code);
        confirmAmount();
        assert.equal(row.selectionDigest, null);
        const needsSearch = h.run("rxProblems")(form).some(issue => issue.input === row.inputs.drug_name && /検索/.test(issue.text));
        assert.equal(needsSearch, system === "mhlw_medicine");
        assert.equal(!!shown(second), !needsSearch, "manual code on a QR target: " + system);
        assert.ok(shown(third), "other Rps are independent of this product");
      }
      shown(second).onclick();
      assert.equal(second.values().direction.code, RX_TEST_AM.code);
    }
    for (const scope of ["line", "rp"]) {
      const {record, form, first, second, third, row, confirmAmount} = await open(scope);
      await row.reselectDrug();
      row.querySelector(".rx-choices").firstChild.onclick();
      assert.ok(row.amountCheck);
      assert.equal(shown(second), null);
      confirmAmount();
      assert.equal(record.lines[1].drug_name, "");
      assert.ok(shown(third));
      shown(second).onclick();
      assert.equal(second.values().direction.code, RX_TEST_AM.code);
      h.type(form, "", first.inputs.usage);
      assert.ok(shown(first), "the corrected product can also supply a candidate");
      const before = form.grid.collect().lines;
      changeWhileChoosing(h, form, first, {keyboard: true, text: "changed product",
        change: () => h.type(form, replacement.name, row.inputs.drug_name)});
      button(row, "元の薬に戻す").click();
      assert.deepEqual(form.grid.collect().lines, before);
      assert.ok(shown(first), "checking another Rp during a cancelled edit must not discard the pick");
      h.type(form, replacement.name, row.inputs.drug_name);
      await row.reselectDrug();
      row.querySelector(".rx-choices").children[1].onclick();
      assert.equal(shown(first), null, "exclude an unconfirmed dose without discarding the pick");
      confirmAmount();
      assert.equal(row.selectionDigest, replacement.selection_digest);
      assert.ok(shown(first));
      h.press(form, "ArrowDown"); h.press(form, "Enter");
      assert.equal(first.values().direction.code, RX_TEST_AM.code);
      assert.ok(first.directions.chosenFor(form.grid.rows()[0]));
      h.type(form, "", first.inputs.usage);
      changeWhileChoosing(h, form, first, {keyboard: false, text: "lost search selection on the QR source",
        change: () => {row.selectionDigest = null;}});
      assert.equal(h.posts.length, 0);
    }
  } finally {h.restore();}
}

async function checkSameUsagePreparationTargets() {
  const h = rxWorkspaceHarness();
  try {
    const print = "袋に曜日を印字してください。", weekday = "月曜日のみ朝食後に服用";
    const one = "１日１回朝食後、１回１錠", two = "１日１回朝食後、１回２錠";
    const group = {group_no: 1, kind: "crush", timings: ["morning"], positions: [2], note: print};
    const separate = {kind: "packing", status: "confirmed", targets: [{scope: "line", number: 2}],
      value: {method: "separate", reason: "other", note: print}};
    const processing = {kind: "processing", status: "confirmed", targets: [{scope: "group", number: 1}],
      value: {method: "crush", note: one, confirmation: {status: "unconfirmed"}}};
    const blank = (number, rp_no, amount = "1") => rxElectronicLine("合成調剤薬" + number, {rp_no, amount,
      entry: {name: "", code: "", per_day: 1}, selection_digest: "d".repeat(64)});
    const morning = {...RX_TEST_AM, timings: ["morning"]};
    h.answers[candidates] = rxOfficial([morning]);
    for (const scanned of [false, true]) {
      const record = {issued_on: "2026-12-20", product_units: {1: "錠", 2: "錠"}, lines: [blank(1, 1), blank(2, 2)],
        prep_groups: [group], instructions: [separate, processing]};
      const form = h.run("rxForm")(1, record, () => {}), {grid} = form;
      const checks = [1, 2].map(rp => ({kind: "usage", rp, read: "合成略称", per_day: 1}));
      const notes = scanned && h.run("rxReadNotes")(form, {read_id: "scan-prep", record, checks});
      await settle();
      const [first, second] = grid.rps(), [pack, crush] = grid.instructions, [prep] = grid.prep.groups;
      for (const [source, target] of [[first, second], [second, first]]) {
        await typed(h, form, source.inputs.usage, morning.code);
        for (const [rule, field, invalid] of [
          [prep, "timings", ["evening"]], [prep, "note", weekday], [prep, "note", two],
          [pack, "timings", ["evening"]], [pack.value, "note", weekday], [pack.value, "note", two],
          [crush.value, "note", weekday], [crush.value, "note", two],
        ]) {
          const original = rule[field];
          for (const keyboard of [false, true]) {
            changeWhileChoosing(h, form, target, {keyboard, text: invalid, change: value => {rule[field] = value;}});
            if (notes) assert.deepEqual(Array.from(notes.request().selected_usage_rows), [source.number]);
            await form.onsubmit({preventDefault() {}});
            assert.equal(h.posts.length, 0);
            rule[field] = original;
          }
        }
        focusUsage(target);
        target.querySelector(".rx-usage-same").onclick();
        assert.equal(target.values().direction.code, morning.code);
        if (notes) assert.deepEqual(Array.from(notes.request().selected_usage_rows), [1, 2]);
        assert.equal(prep.note, print);
        assert.equal(crush.value.note, one);
        h.type(form, "", target.inputs.usage);
        h.type(form, "", source.inputs.usage);
      }
    }
    // The third row alone matches the stated dose. The fourth belongs to neither Rp.
    const record = {lines: [blank(1, 1), blank(2, 2, "2"), blank(3, 2), blank(4, 3)],
      prep_groups: [{...group, positions: [3], note: one}, {...group, group_no: 2, positions: [4], timings: ["evening"], note: weekday}]};
    const form = h.run("rxForm")(1, record, () => {}), {grid} = form;
    await settle();
    const [source, target] = grid.rps(), [prep] = grid.prep.groups;
    await typed(h, form, source.inputs.usage, morning.code);
    const shown = () => {focusUsage(target); return !!target.querySelector(".rx-usage-same");};
    const line = number => ({scope: "line", number});
    const withDose = targets => ({...separate, targets, value: {...separate.value, note: one}});
    for (const [targets, allowed] of [
      [[line(3)], true], [[line(2)], false], [[line(2), line(3)], false], [[line(1), line(3)], false],
      [[{scope: "rp", number: 2}], false], [[{scope: "prescription"}], false],
    ]) {
      grid.loadInstructions([withDose(targets), {...separate, targets: [line(4)], value: {...separate.value, note: weekday}}]);
      assert.equal(shown(), allowed, JSON.stringify(targets));
    }
    grid.loadInstructions([processing]);
    assert.equal(shown(), true);
    prep.keys.push(grid.rows()[1].dataset.key);
    assert.equal(shown(), false, "a group dose cannot identify one of two members");
    grid.loadInstructions([]);
    assert.equal(shown(), false);
    prep.note = print;
    assert.equal(shown(), true);
    const [row] = grid.rowsOf(target);
    Object.assign(row.line, {pack_exclusion: "other", pack_exclusion_note: weekday});
    assert.equal(shown(), false);
    row.line.pack_exclusion_note = print;
    assert.equal(shown(), true);
    grid.loadInstructions([{...separate, value: {method: "excluded", exclusion_reason: "other", exclusion_note: one}}]);
    assert.equal(shown(), false);
    grid.loadInstructions([withDose([line(3), line(4)])]);
    grid.removeRow(grid.rows()[3]);
    assert.equal(shown(), false, "a removed target cannot transfer the dose to the remaining drug");
    assert.equal(h.posts.length, 0);

    const twice = {...morningEvening, timings: ["morning", "evening"]};
    const multi = h.run("rxForm")(1, {lines: [blank(1, 1), blank(2, 2)].map(line => ({...line, per_day: 2})),
      prep_groups: [group], instructions: [{...processing, value: {...processing.value, note: print}, timings: ["morning"]}]}, () => {});
    await settle();
    const [from, to] = multi.grid.rps();
    h.answers[candidates] = rxOfficial([twice]);
    await typed(h, multi, from.inputs.usage, twice.code);
    focusUsage(to);
    assert.ok(to.querySelector(".rx-usage-same"), "a preparation may cover just the morning dose");
    multi.grid.instructions[0].timings = ["evening"];
    focusUsage(to);
    assert.equal(to.querySelector(".rx-usage-same"), null, "the extra instruction must also fit its own group");
  } finally {h.restore();}
}

async function checkSameUsageDoseAndReadSelection() {
  const h = rxWorkspaceHarness();
  try {
    for (const scanned of [false, true]) {
      const record = {issued_on: "2026-12-20", product_units: {1: "錠", 2: "錠"},
        lines: [1, 2].map(rp_no => rxElectronicLine("合成分量薬" + rp_no, {rp_no, entry: {name: "", code: "", per_day: 1},
          selection_digest: "d".repeat(64)}))};
      const checks = [1, 2].map(rp => ({kind: "usage", rp, read: "合成略称", per_day: 1}));
      const instruction = {kind: "instruction", line: 2, read: "一包化：" + printedFields};
      const form = h.run("rxForm")(1, record, () => {});
      const liveChecks = [...checks, instruction];
      const notes = scanned && h.run("rxReadNotes")(form, {read_id: "scan-dose", record, checks: liveChecks});
      await settle();
      const [first, second] = form.grid.rps(), [row] = form.grid.rowsOf(second);
      for (const [source, target] of [[first, second], [second, first]]) {
        await typed(h, form, source.inputs.usage, RX_TEST_AM.code);
        const picked = () => notes && Array.from(notes.request().selected_usage_rows || []);
        const checkPicks = () => {if (notes) assert.deepEqual(picked(), [source.number]);};
        for (const [single, amount, fits] of [["1", "2", false], ["1", "2.000000", false], ["１", "２．００００００", false],
          ["1", "2.000001", false], ["1", "1.000000", true], ["０１／０２", "０．５０００００", true]]) {
          h.type(form, single, row.more.single);
          h.type(form, amount, row.inputs.amount);
          focusUsage(target);
          const option = target.querySelector(".rx-usage-same");
          assert.equal(!!option, fits, "compatible dose: " + [scanned, source.number, single, amount]);
          if (fits) {
            option.onclick();
            assert.equal(target.values().direction.code, RX_TEST_AM.code);
            if (notes) assert.deepEqual(picked(), [1, 2]);
            h.type(form, "", target.inputs.usage);
          }
          assert.equal(row.inputs.amount.value, amount);
          assert.equal(row.more.single.value, single);
          checkPicks();
        }
        for (const keyboard of [false, true]) {
          h.type(form, "1", row.more.single);
          h.type(form, "1", row.inputs.amount);
          changeWhileChoosing(h, form, target, {keyboard, text: "2.000000", change: amount => h.type(form, amount, row.inputs.amount)});
          checkPicks();
          if (!notes) continue;
          h.type(form, "1", row.inputs.amount);
          for (const scope of [{rp: 2}, {line: 2}]) {
            changeWhileChoosing(h, form, target, {keyboard, text: "一包化：１日１回朝食前に服用",
              change: read => liveChecks.push({kind: "instruction", ...scope, read})});
            checkPicks();
            await form.onsubmit({preventDefault() {}});
            assert.equal(h.posts.length, 0, "added instruction stops before preview or saving");
            liveChecks.pop();
            await typed(h, form, source.inputs.usage, RX_TEST_AM.code);
          }
          for (const text of [...restrictedDays, ...morningConflicts, twiceDaily]) {
            // Even identical updates to both 111 records invalidate the open list.
            changeWhileChoosing(h, form, target, {keyboard, text, change: value => {for (const c of checks) c.read = value;}});
            checkPicks();
            assert.equal(source.directions.reusableCandidate(), null, "changed 111: " + text);
            await form.onsubmit({preventDefault() {}});
            assert.equal(h.posts.length, 0, "incomplete selection stops before preview or saving");
            for (const c of checks) c.read = "合成略称";
            assert.equal(source.directions.reusableCandidate(), null, "a changed QR source must be picked again");
            await typed(h, form, source.inputs.usage, RX_TEST_AM.code);
          }
        }
        h.type(form, "", source.inputs.usage);
      }
    }
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

async function checkSameUsageSourceRowsAndStaleChoices() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, null, () => {}), {grid} = form;
    await settle();
    const [source] = grid.rps(), [original] = grid.rowsOf(source);
    h.type(form, "合成選択時の薬", original.inputs.drug_name);
    h.type(form, "1", source.inputs.form);
    await typed(h, form, source.inputs.usage, RX_TEST_AM.code);
    grid.appendDrug(source);
    const added = grid.rowsOf(source)[1];
    h.type(form, "合成追加薬", added.inputs.drug_name);
    h.type(form, "合成転用先", grid.pendingRow().inputs.drug_name);
    const target = grid.rps()[1];
    h.type(form, "1", target.inputs.form);
    const option = () => {focusUsage(target); return target.querySelector(".rx-usage-same");};
    h.type(form, "", original.inputs.drug_name);
    assert.equal(option(), null, "the drug name and selection must belong to the same row");
    h.type(form, "合成選択時の薬", original.inputs.drug_name);
    const stale = option();
    assert.ok(stale, "adding a row leaves the original choice intact");
    assert.ok(source.directions.chosenFor(original));
    assert.equal(source.directions.chosenFor(added), false);
    grid.removeRow(original);
    assert.equal(grid.rowsOf(source).length, 1);
    stale.onclick();
    assert.equal(target.values().direction.code, "", "a deleted source cannot confirm an open choice");
    assert.equal(source.directions.reusableCandidate(), null);
    assert.equal(option(), null);
    await typed(h, form, source.inputs.usage, RX_TEST_AM.code);
    assert.ok(source.directions.chosenFor(added));
    for (const rp of [source, target]) {
      const supplement = rp.directions.supplements;
      for (const [originalText, text, reusable] of [
        [printedFields, weekdayPrint, true],
        ["袋に曜日を印字", "袋に曜日を印字、月曜日は、朝食後に服用"],
        ...[...restrictedSchedules, ...mixedSchedules, twiceDaily].map(text => [printedFields, text]),
      ]) {
        for (const keyboard of [false, true]) {
          supplement.replace([{kind: "2", text: originalText}]);
          changeWhileChoosing(h, form, target, {keyboard, text, reusable,
            change: value => h.type(form, value, supplement.fields[0].input)});
          if (reusable) h.type(form, "", target.inputs.usage);
        }
      }
      supplement.replace([]);
    }
    option().onclick();
    assert.equal(target.values().direction.code, RX_TEST_AM.code);
    assert.equal(h.posts.length, 0);

    // A safe choice still names the correct source after undoing a split earlier in the table.
    const lines = [1, 1, 2].map((rp_no, i) => rxElectronicLine("合成錠" + i, {rp_no, entry: {name: "", code: ""}}));
    const numbered = h.run("rxForm")(1, {lines}, () => {});
    await settle();
    const [first, second] = numbered.grid.rps();
    await typed(h, numbered, second.inputs.usage, RX_TEST_AM.code);
    numbered.grid.split(numbered.grid.rows()[1]);
    assert.equal(second.number, 3);
    button(numbered, "行の操作を戻す").click();
    assert.equal(second.number, 2);
    focusUsage(first);
    assert.match(content(first.querySelector(".rx-usage-same")), /剤2.*この処方内/);
  } finally {h.restore();}
}

async function checkSamePrescriptionUsageInteractionsAndQr() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, null, () => {}), {grid} = form;
    await settle();
    const [rp1] = grid.rps(), [row1] = grid.rowsOf(rp1);
    h.type(form, "合成操作薬1", row1.inputs.drug_name); h.type(form, "1", rp1.inputs.form);
    await typed(h, form, rp1.inputs.usage, RX_TEST_AM.code);
    const p2 = grid.pendingRow(); h.type(form, "合成操作薬2", p2.inputs.drug_name);
    const rp2 = grid.rps()[1]; h.type(form, "1", rp2.inputs.form);
    focusUsage(rp2);
    rp2.inputs.usage.dispatchEvent(new StubEvent("compositionstart", {target: rp2.inputs.usage}));
    assert.equal(rp2.querySelectorAll(".rx-usage-choice").length, 0);
    focusUsage(rp2); assert.equal(rp2.querySelectorAll(".rx-usage-choice").length, 0);
    rp2.inputs.usage.dispatchEvent(new StubEvent("compositionend", {target: rp2.inputs.usage}));
    focusUsage(rp2); h.press(form, "Escape"); assert.equal(rp2.querySelectorAll(".rx-usage-choice").length, 0);
    focusUsage(rp2); rp2.inputs.usage.dispatchEvent(new StubEvent("blur", {target: rp2.inputs.usage}));
    assert.equal(rp2.querySelectorAll(".rx-usage-choice").length, 0);
    let resolveSlow;
    h.answers[candidates] = () => new Promise(resolve => {resolveSlow = resolve;});
    h.type(form, "あさ", rp2.inputs.usage); h.flush(); h.type(form, "", rp2.inputs.usage); focusUsage(rp2);
    resolveSlow(rxOfficial([RX_TEST_MEALS])); await settle();
    assert.equal(rp2.values().direction.code, "");
    rp2.querySelector(".rx-usage-same").onclick();
    assert.equal(rp2.values().direction.code, RX_TEST_AM.code);
    h.answers[candidates] = rxOfficial([RX_TEST_MEALS]);
    await typed(h, form, rp2.inputs.usage, RX_TEST_MEALS.code);
    assert.equal(rp2.values().direction.code, RX_TEST_MEALS.code);
    rp1.directions.restore(rp1.directions.save());
    assert.equal(rp1.directions.reusableCandidate(), null);
    const blank = (name, rp_no, per_day = 1) => rxElectronicLine(name, {rp_no, usage: "", per_day,
      direction: {code: "", form: "1", form_name: "", edition: "20251101", supplements: []}, selection_digest: "d".repeat(64)});
    const qrRecord = {issued_on: "2026-12-20", product_units: {1: "錠", 2: "錠", 3: "錠", 4: "錠", 5: "錠", 6: "錠"},
      direction_masters: {[RX_TEST_AM.code]: RX_TEST_AM},
      lines: [blank("合成QR薬1", 1, 1), blank("合成QR薬2", 2, 1), blank("合成QR薬3", 3, 2),
        rxElectronicLine("合成対応済薬", {rp_no: 4, selection_digest: "d".repeat(64)}),
        blank("合成QR薬5", 5, 1), blank("合成QR理由薬6", 6, 1)]};
    const qrForm = h.run("rxForm")(1, qrRecord, () => {});
    const qrNotes = h.run("rxReadNotes")(qrForm, {read_id: "scan-1", record: qrRecord, checks: [
      {kind: "usage", rp: 1, read: "合成の原用法A", source: null, per_day: 1}, {kind: "usage", rp: 2, read: "合成の原用法A", source: null, per_day: 1},
      {kind: "usage", rp: 3, read: "合成の原用法B", source: null, per_day: 2}, {kind: "usage", rp: 4, read: "合成の原用法A", source: "mapping", per_day: 1},
      {kind: "usage", rp: 5, read: "合成の原用法A", source: null, per_day: 1}, {kind: "usage", rp: 6, read: "合成の原用法A", source: null, per_day: 1, reason: "code"}]});
    await settle();
    const [qr1, qr2, qr3, qr4, qr5, qr6] = qrForm.grid.rps();
    h.answers[candidates] = rxOfficial([RX_TEST_AM]); await typed(h, qrForm, qr1.inputs.usage, RX_TEST_AM.code);
    for (const qrp of [qr3, qr4, qr6]) {focusUsage(qrp); assert.equal(qrp.querySelectorAll(".rx-usage-same").length, 0);}
    assert.equal(qr4.values().direction.code, RX_TEST_AM.code);
    focusUsage(qr2); assert.equal(qr2.querySelectorAll(".rx-usage-same").length, 1);
    qr2.querySelector(".rx-usage-same").onclick();
    assert.deepEqual(Array.from(qrNotes.request().selected_usage_rows), [1, 2]);
    // Different per_day code or dummy choice on a same-QR RP breaks uniqueness.
    h.answers[candidates] = rxOfficial([RX_TEST_MEALS]); await typed(h, qrForm, qr2.inputs.usage, RX_TEST_MEALS.code);
    focusUsage(qr5); assert.equal(qr5.querySelectorAll(".rx-usage-same").length, 0);
    h.answers[candidates] = rxOfficial([]); h.type(qrForm, "原文の別指定", qr2.inputs.usage); h.flush(); await settle();
    qr2.querySelector(".rx-usage-other").onclick();
    focusUsage(qr5); assert.equal(qr5.querySelectorAll(".rx-usage-same").length, 0);
    const otherRecord = {issued_on: "2026-12-20", product_units: {1: "錠"}, lines: [blank("合成別QR薬", 1, 1)]};
    const otherForm = h.run("rxForm")(1, otherRecord, () => {});
    h.run("rxReadNotes")(otherForm, {read_id: "scan-2", record: otherRecord, checks: [{kind: "usage", rp: 1, read: "合成の原用法A", source: null, per_day: 1}]});
    await settle();
    focusUsage(otherForm.grid.rps()[0]); assert.equal(otherForm.grid.rps()[0].querySelectorAll(".rx-usage-same").length, 0);
    // QR missing explicit per_day (e.g. handbook/omitted count), differing original code, and paper schedule drafts/unresolved are excluded.
    const bedUsage = {...RX_TEST_AM, code: "1011100000000000", name: "１日１回就寝前　服用"};
    const noCountRecord = {issued_on: "2026-12-20", product_units: {1: "錠", 2: "錠"},
      lines: [blank("合成回数無薬1", 1, null), blank("合成回数無薬2", 2, null)]};
    const noCountForm = h.run("rxForm")(1, noCountRecord, () => {});
    h.run("rxReadNotes")(noCountForm, {read_id: "scan-3", record: noCountRecord, checks: [
      {kind: "usage", rp: 1, read: "合成略称", source: null}, {kind: "usage", rp: 2, read: "合成略称", source: null}]});
    await settle();
    const [nc1, nc2] = noCountForm.grid.rps();
    h.answers[candidates] = rxOfficial([RX_TEST_AM]); await typed(h, noCountForm, nc1.inputs.usage, RX_TEST_AM.code);
    focusUsage(nc2); assert.equal(nc2.querySelectorAll(".rx-usage-same").length, 0, "missing QR per_day never reuses");
    const codeRecord = {issued_on: "2026-12-20", product_units: {1: "錠", 2: "錠", 3: "錠", 4: "錠", 5: "錠", 6: "錠"},
      instruction_drafts: [
        {kind: "schedule", status: "confirmed", targets: [{scope: "rp", number: 4}], value: {pattern: "every_other_day"}},
        {kind: "packing", status: "confirmed", targets: [{scope: "rp", number: 5}], value: {method: "one_pack"}},
      ],
      paper_instruction_extract: {unresolved: [{kind: "schedule", scope: "rp", number: 6, reason: "titration_steps_missing"}]},
      lines: [blank("合成コード薬1", 1, 1), blank("合成コード薬2", 2, 1), blank("合成コード薬3", 3, 1),
        blank("合成隔日薬4", 4, 1), blank("合成一包化薬5", 5, 1), blank("合成漸減薬6", 6, 1)]};
    const codeForm = h.run("rxForm")(1, codeRecord, () => {});
    h.run("rxReadNotes")(codeForm, {read_id: "scan-4", record: codeRecord, checks: [
      {kind: "usage", rp: 1, read: "合成略称", source: null, per_day: 1, code: RX_TEST_AM.code},
      {kind: "usage", rp: 2, read: "合成略称", source: null, per_day: 1, code: bedUsage.code},
      {kind: "usage", rp: 3, read: "合成略称", source: null, per_day: 1, code: RX_TEST_AM.code},
      {kind: "usage", rp: 4, read: "合成略称", source: null, per_day: 1, code: RX_TEST_AM.code},
      {kind: "usage", rp: 5, read: "合成略称", source: null, per_day: 1, code: RX_TEST_AM.code},
      {kind: "usage", rp: 6, read: "合成略称", source: null, per_day: 1, code: RX_TEST_AM.code},
      {kind: "instruction_unresolved", instruction_kind: "schedule", scope: "rp", rp: 6, reason: "titration_steps_missing"}]});
    await settle();
    const [c1, c2, c3, c4, c5, c6] = codeForm.grid.rps();
    h.answers[candidates] = rxOfficial([bedUsage]); await typed(h, codeForm, c1.inputs.usage, bedUsage.code);
    focusUsage(c3); assert.equal(c3.querySelectorAll(".rx-usage-same").length, 0, "choice contradicting QR code is blocked");
    h.answers[candidates] = rxOfficial([RX_TEST_AM]); await typed(h, codeForm, c1.inputs.usage, RX_TEST_AM.code);
    focusUsage(c2); assert.equal(c2.querySelectorAll(".rx-usage-same").length, 0, "different QR code is excluded");
    focusUsage(c4); assert.equal(c4.querySelectorAll(".rx-usage-same").length, 0, "paper schedule draft excludes target");
    focusUsage(c6); assert.equal(c6.querySelectorAll(".rx-usage-same").length, 0, "unresolved titration excludes target");
    focusUsage(c3); assert.equal(c3.querySelectorAll(".rx-usage-same").length, 1, "matching QR code allows reuse");
    focusUsage(c5); assert.equal(c5.querySelectorAll(".rx-usage-same").length, 1, "safe packing draft keeps reuse");
    h.answers[candidates] = rxOfficial([RX_TEST_AM]); await typed(h, codeForm, c4.inputs.usage, RX_TEST_AM.code);
    assert.equal(c4.directions.reusableCandidate(), null, "paper schedule draft excludes source");
    // 181/281 supplements (休薬・補足用法 1日おき) and weekday dosing exclude both source and target;
    // safe packing instructions (including bag weekday printing) keep reuse, while conflicting choices on
    // supplement-bearing same-QR RPs still break QR uniqueness.
    const suppRecord = {issued_on: "2026-12-20", product_units: {1: "錠", 2: "錠", 3: "錠", 4: "錠", 5: "錠", 6: "錠"},
      lines: [blank("合成通常薬1", 1, 1), blank("合成休薬薬2", 2, 1), blank("合成補足薬3", 3, 1),
        blank("合成一包化印字薬4", 4, 1), blank("合成曜日服用薬5", 5, 1), blank("合成通常薬6", 6, 1)]};
    const suppForm = h.run("rxForm")(1, suppRecord, () => {});
    h.run("rxReadNotes")(suppForm, {read_id: "scan-5", record: suppRecord, checks: [
      {kind: "usage", rp: 1, read: "合成略称", source: null, per_day: 1},
      {kind: "usage", rp: 2, read: "合成略称", source: null, per_day: 1, has_special_supplement: true},
      {kind: "usage", rp: 3, read: "合成略称", source: null, per_day: 1},
      {kind: "usage", rp: 4, read: "合成略称", source: null, per_day: 1},
      {kind: "usage", rp: 5, read: "合成略称", source: null, per_day: 1},
      {kind: "usage", rp: 6, read: "合成略称", source: null, per_day: 1},
      {kind: "instruction", rp: 2, read: "用法の続き：2週間服用1週間休薬"},
      {kind: "instruction", line: 3, read: "補足用法：1日おき"},
      {kind: "instruction", rp: 4, read: "一包化：袋に曜日を印字"},
      {kind: "instruction", rp: 5, read: "月曜日のみ服用"}]});
    await settle();
    const [s1, s2, s3, s4, s5, s6] = suppForm.grid.rps();
    h.answers[candidates] = rxOfficial([RX_TEST_AM]); await typed(h, suppForm, s1.inputs.usage, RX_TEST_AM.code);
    focusUsage(s2); assert.equal(s2.querySelectorAll(".rx-usage-same").length, 0, "181 rest-period supplement excludes target");
    focusUsage(s3); assert.equal(s3.querySelectorAll(".rx-usage-same").length, 0, "281 supplementary usage excludes target");
    focusUsage(s5); assert.equal(s5.querySelectorAll(".rx-usage-same").length, 0, "weekday dosing text excludes target");
    focusUsage(s4); assert.equal(s4.querySelectorAll(".rx-usage-same").length, 1, "packing weekday print keeps reuse as target");
    // Conflicting official usage on supplement-bearing RP breaks uniqueness for other same-QR RPs.
    h.answers[candidates] = rxOfficial([bedUsage]); await typed(h, suppForm, s2.inputs.usage, bedUsage.code);
    assert.equal(s2.directions.reusableCandidate(), null, "181 rest-period supplement excludes source");
    focusUsage(s6); assert.equal(s6.querySelectorAll(".rx-usage-same").length, 0, "conflicting choice on special-supplement RP blocks reuse");
    // Switching s2 to the same official usage restores s1's reuse while keeping s2 itself ineligible as a source.
    h.answers[candidates] = rxOfficial([RX_TEST_AM]); await typed(h, suppForm, s2.inputs.usage, RX_TEST_AM.code);
    assert.equal(s2.directions.reusableCandidate(), null, "rest-period RP remains excluded as source");
    focusUsage(s6); assert.equal(s6.querySelectorAll(".rx-usage-same").length, 1, "same official choice on special-supplement RP keeps unique reuse");
    // Clearing s1 proves s2 alone never acts as a source, while s4 (packing weekday print) can act as a source.
    h.type(suppForm, "", s1.inputs.usage);
    focusUsage(s6); assert.equal(s6.querySelectorAll(".rx-usage-same").length, 0, "special-supplement RP alone never acts as source");
    h.answers[candidates] = rxOfficial([RX_TEST_AM]); await typed(h, suppForm, s4.inputs.usage, RX_TEST_AM.code);
    assert.ok(s4.directions.reusableCandidate(), "packing weekday print keeps reuse as source");
    focusUsage(s6); assert.equal(s6.querySelectorAll(".rx-usage-same").length, 1, "packing weekday print supplies reuse to sibling RP");
    h.answers[candidates] = rxOfficial([RX_TEST_AM]); await typed(h, suppForm, s5.inputs.usage, RX_TEST_AM.code);
    assert.equal(s5.directions.reusableCandidate(), null, "weekday dosing text excludes source");
    // Losing original QR correspondence on an RP discards its QR-picked candidate instead of leaking to manual RPs.
    const lostRecord = {issued_on: "2026-12-20", product_units: {1: "錠"}, lines: [blank("合成QR元薬", 1, 1)]};
    const lostForm = h.run("rxForm")(1, lostRecord, () => {});
    h.run("rxReadNotes")(lostForm, {read_id: "scan-6", record: lostRecord, checks: [
      {kind: "usage", rp: 1, read: "合成略称", source: null, per_day: 1}]});
    await settle();
    const [l1] = lostForm.grid.rps();
    h.answers[candidates] = rxOfficial([RX_TEST_AM]); await typed(h, lostForm, l1.inputs.usage, RX_TEST_AM.code);
    assert.ok(l1.directions.reusableCandidate());
    const origRow = lostForm.grid.rowsOf(l1)[0];
    lostForm.grid.appendDrug(l1);
    const addedRow = lostForm.grid.rowsOf(l1)[1];
    h.type(lostForm, "合成手入力追加薬", addedRow.inputs.drug_name);
    lostForm.grid.removeRow(origRow);
    assert.equal(lostForm.grid.rowsOf(l1).length, 1);
    assert.equal(lostForm.readUsageInfo.contextOf(l1).isRead, false);
    const manualPending = lostForm.grid.pendingRow();
    h.type(lostForm, "合成別手入力薬", manualPending.inputs.drug_name);
    const l2 = lostForm.grid.rps()[1]; h.type(lostForm, "1", l2.inputs.form);
    assert.equal(l1.directions.reusableCandidate(), null, "removed QR original row invalidates QR-picked candidate");
    focusUsage(l2); assert.equal(l2.querySelectorAll(".rx-usage-same").length, 0, "lost QR correspondence never leaks to manual RP");
    // Active choosing / search / IME blocks row menu shortcuts (Alt+Enter, ContextMenu, Shift+F10) and Shift+Enter / Ctrl+Enter,
    // while passive display preserves existing shortcuts and closes the passive list when opening the RP menu.
    const keyForm = h.run("rxForm")(1, null, () => {}), kg = keyForm.grid;
    await settle();
    const [krp1] = kg.rps(), [krow1] = kg.rowsOf(krp1);
    h.type(keyForm, "合成キー薬1", krow1.inputs.drug_name); h.type(keyForm, "1", krow1.inputs.amount);
    h.type(keyForm, "1", krp1.inputs.form);
    h.answers[candidates] = rxOfficial([RX_TEST_AM]); await typed(h, keyForm, krp1.inputs.usage, RX_TEST_AM.code);
    const kpend = kg.pendingRow(); h.type(keyForm, "合成キー薬2", kpend.inputs.drug_name);
    const krp2 = kg.rps()[1]; h.type(keyForm, "1", krp2.inputs.form);
    let menuOpens = 0; const origOpenRpMenu = kg.openRpMenu;
    kg.openRpMenu = (...args) => {menuOpens++; return origOpenRpMenu(...args);};
    focusUsage(krp2); assert.equal(krp2.querySelectorAll(".rx-usage-same").length, 1);
    assert.equal(krp2.directions.choosing(), false);
    h.press(keyForm, "Enter", {altKey: true});
    assert.equal(menuOpens, 1, "passive display allows Alt+Enter menu");
    assert.equal(krp2.querySelectorAll(".rx-usage-same").length, 0, "opening menu closes passive candidates");
    h.press(keyForm, "Escape");
    focusUsage(krp2); h.press(keyForm, "ArrowDown");
    assert.equal(krp2.directions.choosing(), true);
    const beforeRows = kg.rowsOf(krp2).length;
    // Leave reception issued_on empty: active choosing must not jump focus to missing fields, open menus, or submit.
    const issued = keyForm.querySelector('[name="issued_on"]'), summary = keyForm.querySelector(".form-problems");
    h.type(keyForm, "", issued);
    focusUsage(krp2); h.press(keyForm, "ArrowDown");
    assert.ok(document.activeElement === krp2.inputs.usage);
    h.press(keyForm, "Enter", {altKey: true}); h.press(keyForm, "ContextMenu"); h.press(keyForm, "F10", {shiftKey: true});
    h.press(keyForm, "Enter", {shiftKey: true}); h.press(keyForm, "Enter", {ctrlKey: true});
    assert.equal(menuOpens, 1, "active selection blocks Alt+Enter / ContextMenu / Shift+F10");
    assert.equal(kg.rowsOf(krp2).length, beforeRows, "active selection blocks Shift+Enter");
    assert.ok(document.activeElement === krp2.inputs.usage, "Ctrl+Enter during active choosing must not jump to reception");
    assert.equal(summary.hidden, true, "Ctrl+Enter during active choosing must not show missing-field summary");
    assert.equal(h.posts.length, 0, "active selection blocks Ctrl+Enter submission");
    // After Escape closes candidates, Ctrl+Enter resumes normal missing-field guidance.
    h.press(keyForm, "Escape");
    assert.equal(krp2.directions.choosing(), false);
    h.press(keyForm, "Enter", {ctrlKey: true});
    assert.equal(summary.hidden, false, "Ctrl+Enter after Escape shows normal missing-field summary");
    assert.ok(document.activeElement === summary, "Ctrl+Enter after Escape focuses missing-field summary");
    // Passive display alone does not block normal Ctrl+Enter guidance either.
    focusUsage(krp2); assert.equal(krp2.querySelectorAll(".rx-usage-same").length, 1);
    assert.equal(krp2.directions.choosing(), false);
    h.press(keyForm, "Enter", {ctrlKey: true});
    assert.equal(summary.hidden, false, "passive display keeps normal Ctrl+Enter guidance");
    assert.ok(document.activeElement === summary, "passive display focuses missing-field summary on Ctrl+Enter");
    assert.equal(krp2.querySelectorAll(".rx-usage-same").length, 0, "Ctrl+Enter closes passive candidates");
    focusUsage(krp2);
    krp2.inputs.usage.dispatchEvent(new StubEvent("compositionstart", {target: krp2.inputs.usage}));
    h.press(keyForm, "Enter", {altKey: true}); h.press(keyForm, "ContextMenu"); h.press(keyForm, "F10", {shiftKey: true});
    h.press(keyForm, "Enter", {ctrlKey: true});
    assert.equal(menuOpens, 1, "IME composing blocks row/RP menu shortcuts");
    assert.ok(document.activeElement === krp2.inputs.usage, "IME composing blocks Ctrl+Enter jump");
    krp2.inputs.usage.dispatchEvent(new StubEvent("compositionend", {target: krp2.inputs.usage}));
    h.type(keyForm, "あさ", krp2.inputs.usage);
    assert.equal(krp2.directions.choosing(), true, "pending lookup marks choosing active");
    h.press(keyForm, "Enter", {altKey: true}); h.press(keyForm, "ContextMenu"); h.press(keyForm, "F10", {shiftKey: true});
    h.press(keyForm, "Enter", {ctrlKey: true});
    assert.equal(menuOpens, 1, "search debounce blocks row/RP menu shortcuts");
    assert.ok(document.activeElement === krp2.inputs.usage, "search debounce blocks Ctrl+Enter jump");
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

module.exports = [checkExactUsageNumbersAndCodes, checkUsageInterruptions, checkOnlyConflictingDoseIsMarked,
  checkDoseBasisAndPrecision, checkManualAndReadUsageParity, checkSamePrescriptionUsageReuseSixRps,
  checkSamePrescriptionUsageExclusions, checkQrPackingScheduleUsageReuse, checkSameUsageDetailTimings,
  checkSameUsageCorrectedQrTargets, checkSameUsagePreparationTargets,
  checkSameUsageDoseAndReadSelection, checkSameUsageSourceRowsAndStaleChoices,
  checkSamePrescriptionUsageInteractionsAndQr].map(check => whenPharmacy(collected(check.name, check)));
