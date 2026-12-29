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
    assert.ok(issues()[0].input === two.portionTotal);
    assert.match(content(two.portionTotal), /1日量 2錠.*内訳合計 2\.01錠（不一致）/);
    await form.onsubmit({preventDefault() {}});
    form.querySelector(".form-problems").querySelector("button").click();
    assert.ok(document.activeElement === two.portionTotal);
    assert.ok(two.portions.every(input => !input.getAttribute("aria-invalid")));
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

async function checkPortionSlotsAndComparisons() {
  const h = rxWorkspaceHarness();
  try {
    for (const n of [2, 3, 4, 5]) {
      const entry = {...RX_TEST_MEALS, name: "合成の用法" + n, per_day: n};
      const portions = Array(n).fill("0.1");
      portions[n - 1] = "０．２";
      const line = rxElectronicLine("合成錠", {entry, amount: "0." + (n + 1), portions});
      const record = stored([line]);
      record.direction_masters[entry.code] = entry;
      const form = h.run("rxForm")(1, record, () => {});
      await settle();
      const [row] = form.grid.rows(), last = row.portions[n - 1];
      const values = () => Array.from(form.grid.collect().lines[0].dosage.portions);
      const edit = value => h.type(form, value, last);
      const {portionTotal: total} = row;
      assert.equal(content(total), "", "the comparison is only drawn when the breakdown is open");
      row.openMore();
      assert.equal(row.portions.filter(p => !p.parentNode.hidden).length, n);
      assert.equal(content(total), "1日量 " + line.dosage.amount + "錠 ／ 内訳合計 " + line.dosage.amount + "錠（一致）");
      assert.doesNotMatch(content(row.amountRow), /時点コード/);
      const live = total.parentNode.querySelector(".sr-only");
      for (const invalid of ["", "０．", "0", ".2", "1/2", "1e-1", "0.123456", "1000000"]) {
        edit(invalid);
        assert.ok(row.doseProblems()[0]?.[0] === last);
        assert.doesNotMatch(content(total), /内訳合計/);
        assert.equal(last.value, invalid);
      }
      assert.equal(content(live), "");
      edit("0.20001");
      last.listeners.change({target: last});
      assert.match(content(live), /不一致/);
      edit("０．２");
      assert.match(content(live), /不一致/);
      last.listeners.blur({target: last});
      assert.match(content(live), /（一致）/);
      assert.deepEqual(values(), portions);
      if (n !== 2) continue;
      for (const [input, invalid] of [[row.inputs.amount, "1."], [row.inputs.unit, ""], [row.inputs.unit, "2"],
        [row.inputs.unit, "ミリリットル錠"], [row.inputs.potency, ""], [row.more.single, "0.15"]]) {
        const prior = input.value;
        h.type(form, invalid, input);
        assert.doesNotMatch(content(total), /内訳合計/);
        assert.ok(h.run("rxProblems")(form).some(issue => issue.input === input));
        assert.deepEqual(values(), portions);
        h.type(form, prior, input);
      }
      h.type(form, "999999.99999", row.inputs.amount);
      h.type(form, "999999.99998", row.portions[0]);
      edit("0.00001");
      assert.match(content(total), /内訳合計 999999\.99999錠（一致）/);
      assert.equal(row.doseProblems().length, 0);
    }
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

async function checkPortionOriginalOrderAndGaps() {
  const h = rxWorkspaceHarness();
  try {
    const codes = ["朝", "", "夕"];
    const line = rxElectronicLine("合成錠", {entry: RX_TEST_MEALS, amount: "2", portions: ["1", "0.5", "0.5"],
      portion_codes: codes, total_quantity: 14, total_unit: "錠", comment: "臨時追加量 1錠、変更後の総量 15錠"});
    const record = stored([line]);
    const form = h.run("rxForm")(1, record, () => {});
    await settle();
    const [row] = form.grid.rows(), [rp] = form.grid.rps(), [first, middle, last] = row.portions;
    const label = input => content(input.parentNode).replaceAll("\n", "");
    const sent = () => form.grid.collect().lines[0];
    const check = () => h.run("rxProblems")(form);
    const before = JSON.stringify(sent());
    row.openMore();
    assert.match(label(first), /1回目.*錠.*時点コード 朝/);
    assert.match(label(middle), /2回目.*時点コード 空欄/);
    assert.match(label(last), /3回目.*時点コード 夕/);
    assert.match(content(row.portionTotal), /内訳合計 2錠（一致）/);
    assert.equal(JSON.stringify(sent()), before);
    assert.ok(!("portion_codes" in sent()));
    h.type(form, "", middle);
    assert.deepEqual(Array.from(sent().dosage.portions), ["1", "", "0.5"]);
    assert.equal(check().length, 1);
    assert.ok(check()[0].input === middle);
    assert.doesNotMatch(content(row.portionTotal), /内訳合計/);
    assert.match(label(last), /時点コード 夕/);
    assert.doesNotMatch(label(last), /元の量/);
    row.parts.detail.click();
    await form.onsubmit({preventDefault() {}});
    form.querySelector(".form-problems").querySelector("button").click();
    assert.ok(document.activeElement === middle && !row.amountRow.hidden);
    assert.match(label(middle), /時点コード 空欄.*元の量 0\.5錠/);
    assert.ok(middle.getAttribute("aria-describedby").includes(middle.parentNode.querySelector(".rx-portion-note").id));
    h.type(form, "0.5", middle);
    h.type(form, "1", last);
    assert.match(label(last), /元の量 0\.5錠/);
    assert.ok(check()[0].input === row.portionTotal);
    h.type(form, "0.5", first);
    assert.match(content(row.portionTotal), /内訳合計 2錠（一致）/);
    assert.equal(check().length, 0, "a stored prescription is not a binding 221 scan");
    assert.doesNotMatch(label(first) + label(last), /時点コード/);
    assert.match(content(row.amountRow.querySelector(".rx-portion-source")), /対応.*元の記録.*朝.*空欄.*夕/);
    h.type(form, "1", first);
    h.type(form, "0.5", last);
    h.type(form, "合成錠 別規格", row.inputs.drug_name);
    assert.doesNotMatch(label(first) + label(last), /時点コード/);
    h.type(form, "合成２回", rp.inputs.usage);
    h.type(form, "2", rp.inputs.per_day);
    assert.ok(row.doseProblems()[0]?.[0] === last && !last.parentNode.hidden);
    assert.deepEqual(Array.from(sent().dosage.portions), ["1", "0.5", "0.5"]);
    assert.equal(sent().dosage.amount, "2");
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

// prescription.scan returns the paper 221 codes by original position. Unlike a
// stored line, the draft omits the interval, timings and any undeclared count.
function paperPortions({known = true, count, codes = ["C1", "", "C3"], conflict = false} = {}) {
  const usage = known ? RX_TEST_MEALS.name : "", frequency = count ? {per_day: count} : {};
  const portions = ["1", "0.5", conflict ? "0.4" : "0.5"];
  const line = {drug_name: "合成薬A錠５ｍｇ", code_system: "mhlw_medicine", drug_code: "690000001",
    selection_digest: "d".repeat(64), rp_no: 1, usage, ...frequency,
    direction: {form: "1", form_name: "", code: known ? RX_TEST_MEALS.code : "", edition: "20251101", supplements: []},
    dosage: {amount: conflict ? "" : "2", unit: "錠", potency: "1", standard_unit: "", conversion: "",
      portions: conflict ? [] : [...portions], single: ""},
    days: 7, times: null, comment: ""};
  const entry = {...RX_TEST_MEALS, timings: ["morning", "noon", "evening"]};
  const record = {issued_on: "2026-12-17", lines: [line], product_units: {1: "錠"},
    paper_instruction_extract: {dosage_details: [{line: 1, rp_no: 1, portions, portions_conflict: conflict ? "sum_mismatch" : null}]},
    ...(known ? {direction_masters: {[entry.code]: entry}} : {}),
    ...(codes ? {portion_codes: {1: codes}} : {})};
  const checks = [{kind: "usage", rp: 1, read: usage || "合成用法", source: known ? "name" : null, ...frequency}];
  if (codes || conflict) checks.push({kind: "portions", line: 1, read: portions.join("、"),
    ...(conflict ? {reason: "sum_mismatch"} : {}), ...(codes ? {portion_codes: codes} : {})});
  checks.push({kind: "instruction", line: 1, read: "不均等服用 " + portions.join("、")});
  return {read_id: "synthetic", source_kind: "rx", source_version: "11", date_basis: "issued", record, checks};
}

async function openPaperPortions(h, options) {
  const read = paperPortions(options);
  const form = h.run("rxForm")(1, read.record, () => {}, {origin: {kind: "read", label: "処方箋のコード"}, read});
  await settle();
  return form;
}

async function openReadDoses(h, doses, details = []) {
  const masters = Object.values(doses).map(dose => dose.entry || RX_TEST_MEALS);
  const lines = Object.entries(doses).map(([name, dose], i) => rxElectronicLine("合成薬" + name, {
    entry: masters[i], drug_code: String(690000001 + i), selection_digest: "a".repeat(64), amount: "2", ...dose,
  }));
  const record = {lines, issued_on: "2026-12-17", direction_masters: Object.fromEntries(masters.map(entry => [entry.code, entry]))};
  if (details.length) record.paper_instruction_extract = {dosage_details: details};
  const read = {read_id: "synthetic", source_kind: "rx", source_version: "11", date_basis: "issued", record, checks: []};
  const form = h.run("rxForm")(1, record, () => {}, {read, origin: {kind: "read", label: "処方箋のコード"}});
  await settle();
  return form;
}

async function checkReadPortionSharedTarget() {
  const h = rxWorkspaceHarness();
  try {
    const dose = {portions: ["1", "0.5", "0.5"]};
    const form = await openReadDoses(h, {A: {}, B: dose});
    const {grid} = form, [rp] = grid.rps(), [one, two] = grid.rows();
    const find = text => h.run("rxBatchMatches")(grid, h.run("rxProblems")(form), text, true);
    h.type(form, "", rp.inputs.days);
    assert.equal(find("").shown.size, 2, "a missing shared day count concerns both drugs");
    for (const row of [one, two]) assert.ok(find(row.inputs.drug_name.value).matches[0].issue.input === rp.inputs.days);
    h.type(form, "7", rp.inputs.days);
    await typed(h, form, rp.inputs.usage, RX_TEST_AM.code);
    const {matches, shown} = find("");
    assert.equal(matches.length, 1);
    assert.match(matches[0].label, /薬剤2.*合成薬B.*読み取った内訳は3回分/);
    assert.ok(matches[0].issue.input === rp.inputs.usage && matches[0].row === two);
    assert.ok(shown.has(two) && !shown.has(one));
    assert.equal(find("合成薬A").matches.length, 0);
    assert.equal(find("合成薬B").matches.length, 1);
    const both = await openReadDoses(h, {A: dose, B: dose});
    await typed(h, both, both.grid.rps()[0].inputs.usage, RX_TEST_AM.code);
    const issues = h.run("rxProblems")(both);
    assert.equal(issues.length, 1, "F8 has one shared input to visit");
    assert.equal(h.run("rxBatchMatches")(both.grid, issues, "", true).shown.size, 2);
    assert.match(both.querySelector(".rx-read-next").title, /薬剤1.*内訳は3回分.*薬剤2.*内訳は3回分/);
  } finally {h.restore();}
}

async function checkJoinedPortionReasons() {
  const h = rxWorkspaceHarness();
  try {
    const twice = {...RX_TEST_MEALS, code: "1012040400000000", name: "合成の朝夕用法", per_day: 2};
    const form = await openReadDoses(h, {
      A: {entry: twice, portions: ["1.5", "0.5"]}, B: {rp_no: 2, portions: ["1", "0.5", "0.5"]},
    });
    const {grid} = form, [first, second] = grid.rps();
    for (const rp of [first, second]) await typed(h, form, rp.inputs.usage, RX_TEST_AM.code);
    assert.ok(grid.joinPrevious(second));
    const issues = h.run("rxProblems")(form);
    assert.ok(issues.length === 1 && issues[0].input === first.inputs.usage);
    const before = JSON.stringify(grid.collect()), next = form.querySelector(".rx-read-next");
    h.press(form, "F8");
    assert.ok(document.activeElement === first.inputs.usage);
    const links = form.querySelector(".form-problems").querySelectorAll("button");
    assert.equal(links.length, 1);
    for (const text of [next.title, next.getAttribute("aria-label"), content(links[0])]) {
      assert.match(text, /薬剤1.*内訳は2回分.*薬剤2.*内訳は3回分/);
      assert.equal(text.match(/読み取った内訳/g).length, 2);
    }
    links[0].click();
    assert.ok(document.activeElement === first.inputs.usage);
    assert.equal(JSON.stringify(grid.collect()), before);
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

async function checkReadPortionAndSharedCount() {
  const h = rxWorkspaceHarness();
  try {
    const dose = {portions: ["1", "0.5", "0.5"]};
    for (const [common, individual] of [[true, false], [false, true], [true, true]]) {
      const form = await openReadDoses(h, {A: {}, B: individual ? dose : {}});
      const {grid} = form, [rp] = grid.rps(), [one, two] = grid.rows();
      const {usage, per_day: count} = rp.inputs;
      if (common) {
        h.type(form, "", usage);
        h.type(form, "2", count);
      }
      await typed(h, form, usage, RX_TEST_AM.code);
      const issues = h.run("rxProblems")(form);
      assert.equal(issues.length, 1, "one destination for F8 even when two rules fail");
      assert.ok(issues[0].input === (common ? count : usage));
      const find = text => h.run("rxBatchMatches")(grid, issues, text, true);
      const first = find("合成薬A"), second = find("合成薬B"), all = find("");
      assert.equal(first.matches.length, Number(common));
      assert.equal(second.matches.length, Number(common) + Number(individual));
      assert.equal(all.matches.length, second.matches.length);
      assert.equal(all.shown.has(one), common);
      assert.ok(all.shown.has(two));
      for (const result of [first, second, all]) {
        const shared = result.matches.filter(match => match.label.includes("1日の回数を用法に"));
        const own = result.matches.filter(match => match.label.includes("読み取った内訳は3回分"));
        assert.equal(shared.length, Number(common));
        assert.equal(own.length, Number(individual && result !== first));
        assert.ok(shared.every(match => !match.label.includes("内訳は3回分")));
        assert.ok(own.every(match => match.row === two && !match.label.includes("1日の回数を用法に")));
      }
      const before = JSON.stringify(grid.collect());
      h.press(form, "F8");
      assert.ok(document.activeElement === issues[0].input && h.run("rxShown")(issues[0].input, form));
      const summary = form.querySelector(".form-problems");
      assert.equal(summary.querySelectorAll("button").length, 1);
      const next = form.querySelector(".rx-read-next");
      for (const text of [content(summary), next.title, next.getAttribute("aria-label")]) {
        assert.equal(text.includes("1日の回数を用法に"), common);
        assert.equal(/薬剤2.*読み取った内訳は3回分/.test(text), individual);
      }
      assert.equal(JSON.stringify(grid.collect()), before);
      if (common && individual) {
        h.type(form, "1", count);
        const remaining = h.run("rxProblems")(form);
        assert.ok(remaining.length === 1 && remaining[0].input === usage);
        assert.equal(h.run("rxBatchMatches")(grid, remaining, "合成薬A", true).matches.length, 0);
        assert.doesNotMatch(content(summary), /1日の回数を用法に/);
      }
    }
  } finally {h.restore();}
}

async function checkDeclaredPortionFrequency() {
  const h = rxWorkspaceHarness();
  try {
    const form = await openReadDoses(h, {A: {}, B: {portions: ["1.5", "0.5"]}});
    const {grid} = form, [rp] = grid.rps(), [one, two] = grid.rows();
    h.answers[candidates] = rxOfficial([]);
    await typed(h, form, rp.inputs.usage, "合成の原文");
    rp.querySelector(".rx-usage-other").onclick();
    const {fields, panel} = rp.directions.supplements;
    panel.tagName = "DETAILS"; // The browser's tagName used by revealEditorField.
    const next = form.querySelector(".rx-read-next"), total = two.portionTotal;
    const issues = fields => h.run("rxProblems")(form, fields);
    const original = JSON.stringify(grid.collect().lines.map(line => line.dosage));
    two.openMore();
    panel.lastChild.click();
    h.type(form, "1日3回まで", fields[0].input);
    panel.lastChild.click();
    const {input, kind} = fields[1];
    for (const text of ["3回", "朝夕に3回", "1日100回", "１日　２回"]) {
      h.type(form, text, input);
      assert.equal(issues().length, 0);
      assert.match(content(total), /内訳合計 2錠（一致）/);
    }
    h.type(form, "1", kind);
    h.type(form, "1日3回", input);
    assert.equal(issues().length, 0, "only a continuation declares a count");
    h.type(form, "5", kind);
    for (const text of ["1日3回", "１ 日０３回", "1日0回"]) {
      h.type(form, text, input);
      const before = JSON.stringify(grid.collect());
      assert.equal(rp.inputs.per_day.value, "");
      assert.match(content(rp.querySelector(".rx-rp-head")), /要入力1件/);
      assert.match(content(total), /内訳は2回分.*補足/);
      assert.doesNotMatch(total.getAttribute("aria-label"), /内訳合計|一致/);
      for (const errors of [issues(), issues(["lines.2.direction.extra"])]) {
        assert.ok(errors.length === 1 && errors[0].input === input);
        assert.match(errors[0].text, /薬剤2.*内訳は2回分/);
        const find = text => h.run("rxBatchMatches")(grid, errors, text, true);
        assert.equal(find("合成薬A").matches.length, 0);
        const {matches, shown} = find("");
        assert.ok(matches.length === 1 && matches[0].row === two && shown.has(two) && !shown.has(one));
      }
      panel.open = false;
      two.portions[0].focus();
      h.press(form, "F8");
      assert.ok(panel.open && document.activeElement === input && !next.hidden);
      const links = form.querySelector(".form-problems").querySelectorAll("button");
      assert.equal(links.length, 1);
      for (const label of [next.title, next.getAttribute("aria-label"), content(links[0])]) {
        assert.match(label, /薬剤2.*内訳は2回分/);
      }
      links[0].click();
      assert.ok(document.activeElement === input);
      await form.onsubmit({preventDefault() {}});
      assert.equal(JSON.stringify(grid.collect()), before);
      assert.equal(h.posts.length, 0);
    }
    h.type(form, "0.4", two.portions[1]);
    const both = issues(["lines.2.direction.extra", "lines.2.dosage.portions"]);
    assert.ok(both.length === 2 && both.some(issue => issue.input === total) && both.some(issue => issue.input === input));
    assert.match(content(total), /内訳合計 1\.9錠（不一致）/);
    h.type(form, "0.5", two.portions[1]);
    two.parts.detail.click();
    assert.match(content(two.querySelector(".rx-amount-summary")), /補足/);
    h.type(form, "1日2回", input);
    assert.doesNotMatch(content(two.querySelector(".rx-amount-summary")), /補足/);
    assert.ok(next.hidden && !issues().length);
    assert.match(content(rp.querySelector(".rx-rp-head")), /要入力0件/);
    two.openMore();
    assert.match(content(total), /内訳合計 2錠（一致）/);
    assert.ok(grid.collect().lines.every(line => line.per_day === null));
    assert.equal(JSON.stringify(grid.collect().lines.map(line => line.dosage)), original);
  } finally {h.restore();}
}

async function checkEnteredPortionFrequency() {
  const h = rxWorkspaceHarness();
  try {
    const portions = ["1", "0.5", "0.5"];
    const line = rxElectronicLine("合成錠", {entry: RX_TEST_MEALS, amount: "2"});
    const previous = stored([{...line, dosage: {...line.dosage, portions}}]);
    h.answers[candidates] = rxOfficial([RX_TEST_MEALS]);
    h.answers["hc/pharmacy/prescriptions"] = {items: [previous], previous: [previous], more: false};
    for (const mode of ["manual", "do", "edit", "read"]) {
      const form = mode === "read" ? await openReadDoses(h, {A: {}}) :
        h.run("rxForm")(1, mode === "edit" ? previous : null, () => {}, mode === "do" ? {doFrom: previous} : {});
      await settle();
      if (mode === "manual" || mode === "do") h.type(form, "2026-12-17", form.querySelector('[name="issued_on"]'));
      if (mode === "manual") await rxFillLine(h, form, line);
      const {grid} = form, [rp] = grid.rps(), [row] = grid.rows();
      row.openMore();
      if (mode === "manual" || mode === "read") {
        row.amountRow.querySelector(".rx-portion-toggle").click();
        portions.forEach((value, i) => h.type(form, value, row.portions[i]));
      }
      assert.equal(h.run("rxPortionCheck")(row).readCount, 0);
      const {fields, panel} = rp.directions.supplements;
      panel.tagName = "DETAILS";
      panel.lastChild.click();
      h.type(form, "1日3回まで", fields[0].input);
      panel.lastChild.click();
      const {input, kind} = fields[1];
      const issues = keys => h.run("rxProblems")(form, keys);
      for (const value of ["2回", "1日2回まで", "朝夕に2回", "１ 日０３回"]) {
        h.type(form, value, input);
        assert.equal(issues().length, 0, mode);
        assert.match(content(row.portionTotal), /内訳合計 2錠（一致）/);
      }
      h.type(form, "1日2回", input);
      const before = JSON.stringify(grid.collect());
      assert.doesNotMatch(content(row.portionTotal) + row.portionTotal.getAttribute("aria-label"), /内訳合計|一致/, mode);
      assert.match(content(rp.querySelector(".rx-rp-head")), /要入力1件/);
      for (const errors of [issues(), issues(["lines.1.direction.extra"])]) {
        assert.ok(errors.length === 1 && errors[0].input === input, mode);
        const {matches} = h.run("rxBatchMatches")(grid, errors, "", true);
        assert.ok(matches.length === 1 && matches[0].issue.input === input);
      }
      panel.open = false;
      row.portions[0].focus();
      if (mode === "read") {
        assert.ok(!form.querySelector(".rx-read-next").hidden);
        h.press(form, "F8");
        assert.ok(panel.open && document.activeElement === input);
      }
      await form.onsubmit({preventDefault() {}});
      const links = form.querySelector(".form-problems").querySelectorAll("button");
      assert.equal(links.length, 1);
      assert.match(content(links[0]), /補足2/);
      links[0].click();
      assert.ok(panel.open && document.activeElement === input && !fields[0].input.getAttribute("aria-invalid"));
      assert.equal(JSON.stringify(grid.collect()), before);
      assert.equal(h.posts.length, 0);
      h.type(form, "0.4", row.portions[2]);
      assert.match(content(row.portionTotal), /内訳合計 1\.9錠（不一致）/);
      for (const errors of [issues(), issues(["lines.1.direction.extra", "lines.1.dosage.portions"])]) {
        assert.equal(errors.length, 2, mode);
        const {matches} = h.run("rxBatchMatches")(grid, errors, "", true);
        assert.equal(matches.length, 2, mode);
        for (const target of [row.portionTotal, input]) {
          assert.ok(errors.some(issue => issue.input === target), mode);
          assert.ok(matches.some(match => match.issue.input === target));
        }
      }
      h.type(form, "1日3回", input);
      assert.ok(issues().length === 1 && issues()[0].input === row.portionTotal, mode);
      h.type(form, "1日2回", input);
      h.type(form, "0.5", row.portions[2]);
      assert.ok(issues().length === 1 && issues()[0].input === input, mode);
      h.type(form, "1", kind);
      assert.equal(issues().length, 0);
      h.type(form, "5", kind);
      h.type(form, "１日　２回", input);
      row.parts.detail.click();
      assert.match(content(row.querySelector(".rx-amount-summary")), /補足/);
      h.type(form, "1日3回", input);
      assert.doesNotMatch(content(row.querySelector(".rx-amount-summary")), /補足/);
      row.openMore();
      assert.match(content(row.portionTotal), /内訳合計 2錠（一致）/);
      assert.deepEqual(Array.from(grid.collect().lines[0].dosage.portions), portions);
      assert.equal(issues().length, 0);
    }
  } finally {h.restore();}
}

async function checkRejectedSupplementWithWrongTotal() {
  const h = rxWorkspaceHarness();
  try {
    const supplements = ["1日3回まで", "1日2回"].map(text => ({kind: "5", text}));
    const form = await openReadDoses(h, {A: {supplements}});
    const [row] = form.grid.rows(), [rp] = form.grid.rps();
    const {panel, fields} = rp.directions.supplements;
    panel.tagName = "DETAILS";
    const first = fields[0].input, second = fields[1].input, total = row.portionTotal;
    const rejected = ["lines.1.direction.extra"];
    // A fresh attempt is blocked locally. Replay an earlier server rejection
    // through the same position tracking used by the editor during corrections.
    const positions = h.run("rxReadPositions")(form, () => ({}), h.run("rxEqual"));
    const replay = () => h.run("rxProblems")(form, positions(rejected));
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.posts.length, 0);
    assert.ok(replay().length === 1 && replay()[0].input === second);
    assert.ok(document.activeElement === second && !first.getAttribute("aria-invalid"));
    row.openMore();
    row.amountRow.querySelector(".rx-portion-toggle").click();
    h.type(form, "1", row.portions[0]);
    h.type(form, "0.5", row.portions[1]);
    const partial = h.run("rxProblems")(form);
    assert.ok(partial.length === 2 && partial.some(issue => issue.input === row.portions[2]) &&
      partial.some(issue => issue.input === second));
    h.type(form, "0.4", row.portions[2]);
    const snapshot = JSON.stringify(form.grid.collect());
    const links = () => [...form.querySelector(".form-problems").querySelectorAll("button")];
    assert.equal(links().length, 2);
    const errors = replay();
    assert.ok(errors.length === 2 && errors.some(i => i.input === second) && errors.some(i => i.input === total));
    assert.equal(first.getAttribute("aria-invalid"), null);
    for (const [target, label] of [[total, /内訳合計/], [second, /補足2/]]) {
      const link = links().find(item => label.test(content(item)));
      assert.ok(link);
      panel.open = false;
      link.click();
      assert.ok(document.activeElement === target && h.run("rxShown")(target, form));
      assert.equal(target.getAttribute("aria-invalid"), "true");
    }
    h.press(form, "F8");
    assert.ok(document.activeElement === total);
    panel.open = false;
    h.press(form, "F8");
    assert.ok(panel.open && document.activeElement === second);
    assert.equal(JSON.stringify(form.grid.collect()), snapshot);
    h.type(form, "0.5", row.portions[2]);
    assert.equal(links().length, 1);
    assert.match(content(links()[0]), /補足2/);
    h.type(form, "1日3回", second);
    assert.equal(replay().length, 0);
    assert.ok(form.querySelector(".rx-read-next").hidden);
    const generic = h.run("rxProblems")(form, rejected);
    assert.ok(generic.length === 1 && generic[0].input === first, "keep the usual destination for an unrelated extra");
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

async function checkRejectedSupplementAfterCountEdit() {
  const h = rxWorkspaceHarness();
  try {
    const entry = {code: "0X0XXXXXXXXX0000", name: "合成の原文"};
    const supplements = ["1日3回まで", "1日2回"].map(text => ({kind: "5", text}));
    const form = await openReadDoses(h, {A: {entry, per_day: 3, supplements}});
    const {grid} = form, [row] = grid.rows(), [rp] = grid.rps();
    const count = rp.inputs.per_day, [first, second] = rp.directions.supplements.fields;
    const rejected = ["lines.1.direction.extra"];
    const positions = h.run("rxReadPositions")(form, () => ({}), h.run("rxEqual"));
    const submit = () => form.onsubmit({preventDefault() {}});
    const links = () => form.querySelector(".form-problems").querySelectorAll("button");
    h.writes["pharmacy/prescription.preview"] = () => ({ok: false, status: 400,
      data: {error: "invalid_fields", fields: rejected}});
    await submit();
    assert.ok(document.activeElement === second.input);
    assert.equal(h.posts.length, 0, "the explicit count already conflicts before preview");
    assert.deepEqual(Array.from(positions(rejected)), rejected);
    h.type(form, "4", count);
    assert.match(content(links()[0]), /補足2/, "another conflicting count still needs attention without portions");
    h.type(form, "3", count);
    row.openMore();
    h.type(form, "2/3", row.more.single);
    h.type(form, "", count);
    assert.deepEqual(Array.from(positions(rejected)), rejected, "the single dose still conflicts without a daily count");
    assert.match(content(links()[0]), /補足2/);
    assert.equal(first.input.getAttribute("aria-invalid"), null);
    h.type(form, "3", count);
    h.type(form, "", row.more.single);
    row.amountRow.querySelector(".rx-portion-toggle").click();
    h.type(form, "1.5", row.portions[0]);
    h.type(form, "0.4", row.portions[1]);
    assert.equal(links().length, 2);
    h.type(form, "2", count);
    const snapshot = JSON.stringify(grid.collect());
    const onlyTotal = () => {
      assert.equal(links().length, 1);
      assert.match(content(links()[0]), /内訳合計/);
      for (const {input} of [first, second]) assert.equal(input.getAttribute("aria-invalid"), null);
      const issues = h.run("rxProblems")(form, positions(rejected));
      const {matches} = h.run("rxBatchMatches")(grid, issues, "", true);
      assert.ok(matches.length === 1 && matches[0].issue.input === row.portionTotal);
    };
    onlyTotal();
    for (const shiftKey of [false, true]) {
      h.press(form, "F8", {shiftKey});
      assert.ok(document.activeElement === row.portionTotal);
    }
    await submit();
    onlyTotal();
    assert.equal(JSON.stringify(grid.collect()), snapshot);
    assert.equal(h.posts.length, 0);
    h.type(form, "0.5", row.portions[1]);
    assert.ok(form.querySelector(".rx-read-next").hidden);
    assert.equal(links().length, 0);
    h.type(form, "時刻未確認", first.input);
    h.type(form, "条件未定", second.input);
    await submit();
    assert.ok(document.activeElement === first.input);
    h.type(form, "3", count);
    assert.equal(first.input.getAttribute("aria-invalid"), "true", "a count edit cannot clear an unrelated extra");
    assert.equal(row.portions[2].getAttribute("aria-invalid"), "true");
    assert.equal(h.posts.length, 1, "missing time and condition details are still checked by the server");
  } finally {h.restore();}
}

async function checkSingleSupplementFrequency() {
  const h = rxWorkspaceHarness();
  try {
    const entry = {code: "0X0XXXXXXXXX0000", name: "合成の原文"};
    const supplements = ["1日3回まで", "1日2回"].map(text => ({kind: "5", text}));
    const rejected = ["lines.1.direction.extra"];
    h.writes["pharmacy/prescription.preview"] = () => ({ok: false, status: 400,
      data: {error: "invalid_fields", fields: rejected}});
    for (const per_day of [3, null]) {
      const form = await openReadDoses(h, {A: {entry, per_day, single: "2/3", supplements}});
      const {grid} = form, [row] = grid.rows(), [rp] = grid.rps(), count = rp.inputs.per_day;
      const {fields, panel} = rp.directions.supplements;
      panel.tagName = "DETAILS";
      const [limit, declared] = fields.map(field => field.input);
      const positions = h.run("rxReadPositions")(form, () => ({}), h.run("rxEqual"));
      const submit = () => form.onsubmit({preventDefault() {}});
      const expect = target => {
        const links = form.querySelector(".form-problems").querySelectorAll("button");
        assert.equal(links.length, target ? 1 : 0);
        assert.equal(limit.getAttribute("aria-invalid"), null);
        const current = positions(rejected);
        assert.equal(current.length, target === declared ? 1 : 0);
        for (const keys of [[], current]) {
          const issues = h.run("rxProblems")(form, keys);
          const {matches} = h.run("rxBatchMatches")(grid, issues, "", true);
          assert.equal(issues.length, target ? 1 : 0);
          assert.equal(matches.length, issues.length);
          if (target) assert.ok(issues[0].input === target && matches[0].issue.input === target);
        }
        assert.equal(form.querySelector(".rx-read-next").hidden, !target);
        if (!target) return;
        assert.match(content(links[0]), target === declared ? /補足2/ : /内訳合計/);
        panel.open = false;
        links[0].click();
        assert.ok(document.activeElement === target && h.run("rxShown")(target, form));
        h.press(form, "F8");
        assert.ok(document.activeElement === target);
      };
      await submit();
      expect(declared);
      if (per_day) {
        h.type(form, "", count);
        expect(declared);
        await submit();
        expect(declared);
        assert.equal(grid.collect().lines[0].per_day, null);
        h.type(form, "1", row.more.single);
        expect(null);
        h.type(form, "０２／０３", row.more.single);
        expect(declared);
        h.type(form, "１ 日　０３回", declared);
        expect(null);
        assert.equal(grid.collect().lines[0].dosage.single, "０２／０３");
      } else {
        row.openMore();
        h.type(form, "", row.more.single);
        expect(null);
        row.amountRow.querySelector(".rx-portion-toggle").click();
        h.type(form, "1.5", row.portions[0]);
        h.type(form, "0.4", row.portions[1]);
        h.type(form, "2", count);
        expect(row.portionTotal);
        await submit();
        expect(row.portionTotal);
        h.type(form, "0.5", row.portions[1]);
        expect(null);
        assert.deepEqual(Array.from(grid.collect().lines[0].dosage.portions), ["1.5", "0.5"]);
      }
      assert.equal(h.posts.length, 0);
    }
  } finally {h.restore();}
}

async function checkPaperSingleFrequency() {
  const h = rxWorkspaceHarness();
  try {
    const entry = {code: "0X0XXXXXXXXX0000", name: "合成の原文"};
    const supplements = ["1日3回まで", "1日3回"].map(text => ({kind: "5", text}));
    const dose = {entry, per_day: 3, single: "2/3", supplements};
    const form = await openReadDoses(h, {A: dose}, [{line: 1, single: "２／３", single_count: 3, portions: null}]);
    const {grid} = form, [row] = grid.rows(), [rp] = grid.rps();
    const [limit, declared] = rp.directions.supplements.fields.map(field => field.input);
    const count = rp.inputs.per_day, single = row.more.single, total = row.portionTotal;
    const rejected = ["lines.1.per_day", "lines.1.dosage.single", "lines.1.direction.extra"];
    const expect = (targets, fields) => {
      const snapshot = JSON.stringify(grid.collect());
      for (const keys of [[], fields]) {
        const issues = h.run("rxProblems")(form, keys);
        const {matches} = h.run("rxBatchMatches")(grid, issues, "", true);
        assert.equal(issues.length, targets.length);
        assert.equal(matches.length, targets.length);
        for (const target of targets) {
          assert.ok(issues.some(issue => issue.input === target));
          assert.ok(matches.some(match => match.issue.input === target));
        }
      }
      const seen = new Set();
      row.inputs.amount.focus();
      for (let i = 0; i < targets.length; i++) {
        h.press(form, "F8");
        assert.ok(h.run("rxShown")(document.activeElement, form));
        seen.add(document.activeElement);
      }
      assert.ok(targets.every(target => seen.has(target)));
      assert.equal(limit.getAttribute("aria-invalid"), null);
      assert.equal(form.querySelector(".rx-read-next").hidden, !targets.length);
      assert.equal(JSON.stringify(grid.collect()), snapshot);
    };
    row.openMore();
    h.type(form, "", count);
    h.type(form, "1", single);
    expect([single, count], rejected.slice(0, 2));
    h.type(form, "1日2回", declared);
    const positions = h.run("rxReadPositions")(form, () => ({}), h.run("rxEqual"));
    await form.onsubmit({preventDefault() {}});
    expect([single, count, declared], positions(rejected));
    for (const text of ["1日2回。", "毎日２回．"]) {
      h.type(form, text, declared);
      expect([single, count, declared], rejected);
    }
    h.type(form, "毎日２回まで。", declared);
    expect([single, count], rejected.slice(0, 2));
    h.type(form, "1日2回", declared);
    h.type(form, "", single);
    expect([single, count, declared], rejected);
    const toggle = row.amountRow.querySelector(".rx-portion-toggle");
    toggle.click();
    h.type(form, "1.5", row.portions[0]);
    h.type(form, "0.5", row.portions[1]);
    expect([total, count, declared], rejected);
    assert.deepEqual(Array.from(grid.collect().lines[0].dosage.portions), ["1.5", "0.5"]);
    assert.equal(grid.collect().lines[0].per_day, null);
    assert.match(content(total.parentNode), /原本の1回量.*1回量に戻す/);
    h.type(form, "3", count);
    expect([total, declared], ["lines.1.direction.extra", "lines.1.dosage.single", "lines.1.dosage.portions"]);
    assert.doesNotMatch(content(total), /内訳合計|一致/);
    h.type(form, "", count);
    for (const part of row.portions.slice(0, 2)) h.type(form, "", part);
    toggle.click();
    h.type(form, "２／３", single);
    expect([count, declared], positions(rejected));
    h.type(form, "1日3回", declared);
    expect([count], positions(rejected));
    h.type(form, "3", count);
    expect([], positions(rejected));
    h.type(form, "3", row.inputs.amount);
    expect([row.inputs.amount], ["lines.1.dosage.single"]);
    h.type(form, "1", single);
    expect([single], ["lines.1.dosage.single"]);
    h.type(form, "2", row.inputs.amount);
    h.type(form, "2/3", single);
    expect([], []);
    // A fixed usage must not become the reference for the very scan it contradicts.
    const {usage} = rp.inputs;
    h.answers[candidates] = rxOfficial([RX_TEST_AM, RX_TEST_MEALS]);
    for (const before of ["", "3"]) {
      h.type(form, "", usage);
      h.type(form, before, count);
      await typed(h, form, usage, RX_TEST_AM.code);
      rp.checkInstructions()?.click();
      assert.equal(count.readOnly, !before);
      expect([usage], before ? ["lines.1.per_day", "lines.1.direction.extra"] : rejected);
      assert.match(content(form.querySelector(".form-problems")), /原本では1日3回.*用法/);
      for (const input of [declared, count, single]) assert.equal(input.getAttribute("aria-invalid"), null);
      h.type(form, "1日1回", declared);
      expect([usage, declared], rejected.slice(0, 2));
      h.type(form, "１日　３回", declared);
      await typed(h, form, usage, RX_TEST_MEALS.code);
      rp.checkInstructions()?.click();
      expect([], []);
    }
    h.type(form, "４／６", single);
    for (const amount of ["3", "０．５"]) {
      h.type(form, amount, row.inputs.amount);
      expect([row.inputs.amount], ["lines.1.dosage.single"]);
      const links = form.querySelector(".form-problems").querySelectorAll("button");
      assert.equal(links.length, 1);
      assert.match(content(links[0]), /1日量/);
      links[0].click();
      assert.ok(document.activeElement === row.inputs.amount && !single.getAttribute("aria-invalid"));
      assert.equal(grid.collect().lines[0].dosage.single, "４／６");
    }
    h.type(form, "２．００", row.inputs.amount);
    expect([], []);
    // Only the scanned row has a fixed count. Removing the first line moves
    // the drug in the editor without changing its original line number.
    const moved = await openReadDoses(h, {A: {entry}, B: {...dose, rp_no: 2}},
      [{line: 2, single: "2/3", single_count: 3}]);
    const [first, second] = moved.grid.rows();
    moved.grid.removeRow(first);
    const [remaining] = moved.grid.rps();
    h.type(moved, "", remaining.inputs.per_day);
    h.type(moved, "1", second.more.single);
    const errors = h.run("rxProblems")(moved, rejected.slice(0, 2));
    assert.ok(errors.length === 2 && errors.some(i => i.input === second.more.single) &&
      errors.some(i => i.input === remaining.inputs.per_day));
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

async function checkFrequencyWithoutAmounts() {
  const h = rxWorkspaceHarness();
  try {
    const line = rxElectronicLine("合成薬A", {entry: RX_TEST_MEALS, amount: "2"});
    const previous = stored([line]);
    h.answers["hc/pharmacy/prescriptions"] = {items: [previous], previous: [previous], more: false};
    for (const mode of ["manual", "do", "edit", "read"]) {
      const form = mode === "read" ? await openReadDoses(h, {A: {}}) :
        h.run("rxForm")(1, mode === "edit" ? previous : null, () => {}, mode === "do" ? {doFrom: previous} : {});
      await settle();
      if (mode === "manual" || mode === "do") h.type(form, "2026-12-17", form.querySelector('[name="issued_on"]'));
      if (mode === "manual") {
        h.answers[candidates] = rxOfficial([RX_TEST_MEALS]);
        await rxFillLine(h, form, line);
      }
      const {grid} = form, [rp] = grid.rps(), [row] = grid.rows();
      h.answers[candidates] = rxOfficial([]);
      await typed(h, form, rp.inputs.usage, "合成の原文");
      rp.querySelector(".rx-usage-other").onclick();
      h.type(form, "3", rp.inputs.per_day);
      row.openMore();
      h.type(form, "2/3", row.more.single);
      const {fields, panel} = rp.directions.supplements;
      panel.tagName = "DETAILS";
      for (const text of ["1日3回まで", "1日2回"]) {
        panel.lastChild.click();
        h.type(form, text, fields.at(-1).input);
      }
      const [limit, declared] = fields.map(field => field.input);
      const positions = h.run("rxReadPositions")(form, () => ({}), h.run("rxEqual"));
      await form.onsubmit({preventDefault() {}});
      assert.equal(declared.getAttribute("aria-invalid"), "true");
      h.type(form, "", rp.inputs.days);
      h.type(form, "", row.more.single);
      await form.onsubmit({preventDefault() {}});
      const links = () => form.querySelector(".form-problems").querySelectorAll("button");
      assert.equal(links().length, 2, mode);
      assert.equal(limit.getAttribute("aria-invalid"), null);
      const keys = positions(["lines.1.direction.extra"]);
      assert.equal(keys.length, 1);
      for (const errors of [[], keys]) {
        const issues = h.run("rxProblems")(form, errors);
        assert.equal(issues.length, 2);
        for (const input of [declared, rp.inputs.days]) assert.ok(issues.some(issue => issue.input === input));
      }
      h.type(form, "7", rp.inputs.days);
      assert.equal(links().length, 1);
      assert.match(content(links()[0]), /補足2/);
      links()[0].click();
      assert.ok(document.activeElement === declared);
      h.type(form, "1日3回", declared);
      assert.equal(links().length, 0);
      assert.equal(grid.collect().lines[0].dosage.single, "");
      // With no 111 count, the exact dose can distinguish the two declarations.
      // Once that evidence is removed, neither continuation takes precedence.
      h.type(form, "", rp.inputs.per_day);
      h.type(form, "2/3", row.more.single);
      panel.lastChild.click();
      const third = fields[2].input;
      h.type(form, "1日3回", third);
      h.type(form, "1日2回", declared);
      const compare = targets => {
        for (const fields of [[], ["lines.1.direction.extra"]]) {
          const errors = h.run("rxProblems")(form, fields);
          const {matches} = h.run("rxBatchMatches")(grid, errors, "", true);
          assert.equal(errors.length, targets.length, mode);
          assert.equal(matches.length, targets.length, mode);
          for (const input of targets) assert.ok(matches.some(match => match.issue.input === input), mode);
        }
        assert.equal(links().length, targets.length, mode);
        assert.equal(limit.getAttribute("aria-invalid"), null);
      };
      compare([declared]);
      h.type(form, "", rp.inputs.days);
      h.type(form, "", row.more.single);
      compare([rp.inputs.days, declared, third]);
      h.type(form, "7", rp.inputs.days);
      compare([declared, third]);
      await form.onsubmit({preventDefault() {}});
      for (const [i, target] of [declared, third].entries()) {
        panel.open = false;
        links()[i].click();
        assert.ok(panel.open && document.activeElement === target);
        if (mode === "read") {
          h.press(form, "F8");
          assert.ok(document.activeElement === (i ? declared : third));
        }
      }
      h.type(form, "１ 日０３回", declared);
      assert.equal(links().length, 0);
      assert.equal(h.run("rxProblems")(form).length, 0);
      assert.equal(grid.collect().lines[0].per_day, null);
      assert.equal(h.posts.length, 0);
    }
    const dose = {entry: RX_TEST_MEALS, supplements: [{kind: "5", text: "1日2回"}]};
    const shared = await openReadDoses(h, {A: dose, B: dose});
    for (const fields of [[], ["lines.1.direction.extra", "lines.2.direction.extra"]]) {
      const errors = h.run("rxProblems")(shared, fields);
      assert.equal(errors.length, 1, "one shared count error for the Rp");
      const {matches, shown} = h.run("rxBatchMatches")(shared.grid, errors, "", true);
      assert.ok(matches.length === 1 && shown.size === 2);
    }
  } finally {h.restore();}
}

async function checkSingleSupplementEvidence() {
  const h = rxWorkspaceHarness();
  try {
    const entry = {code: "0X0XXXXXXXXX0000", name: "合成の原文"};
    const supplements = ["1日3回まで", "1日2回", "１日　０２回"].map(text => ({kind: "5", text}));
    const dose = {entry, supplements, amount: "0.3", single: "0.1"};
    const form = await openReadDoses(h, {A: dose, B: dose});
    const {grid} = form, [rp] = grid.rps(), [row, other] = grid.rows();
    const [, second, third] = rp.directions.supplements.fields;
    const issues = () => h.run("rxProblems")(form);
    assert.equal(issues().length, 0, "a shared continuation cannot determine one drug's count");
    h.type(form, "1日3回", third.input);
    const shared = h.run("rxProblems")(form, ["lines.1.direction.extra", "lines.2.direction.extra"]);
    assert.ok(shared.length === 2 && shared[0].input === second.input && shared[1].input === third.input);
    h.type(form, "1日0回", third.input);
    assert.ok(issues().length === 1 && issues()[0].input === third.input);
    h.type(form, "１日　０２回", third.input);
    assert.equal(issues().length, 0);
    grid.removeRow(other);
    const conflicts = issues();
    assert.ok(conflicts.length === 2 && conflicts[0].input === second.input && conflicts[1].input === third.input);
    h.type(form, "1日3回", second.input);
    assert.ok(issues().length === 1 && issues()[0].input === third.input);
    h.type(form, "1", third.kind);
    assert.equal(issues().length, 0, "only a continuation declares a count, and 0.1 × 3 is exactly 0.3");
    h.type(form, "0.30001", row.inputs.amount);
    assert.ok(issues().length === 1 && issues()[0].input === second.input);
    for (const invalid of ["0/3", "0.4"]) {
      h.type(form, invalid, row.more.single);
      assert.ok(issues().length === 1 && issues()[0].input === row.more.single);
    }
    assert.equal(grid.collect().lines[0].per_day, null);
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

async function checkUnlistedPortionFrequency() {
  const h = rxWorkspaceHarness();
  try {
    const entry = {code: "0X0XXXXXXXXX0000", name: "合成の原文"};
    const dose = {entry, amount: "2", portions: ["1", "0.5", "0.5"]};
    const form = h.run("rxForm")(1, stored([rxElectronicLine("合成錠A", dose),
      rxElectronicLine("合成錠B", {entry, drug_code: "690000002"})]), () => {});
    await settle();
    const {grid} = form, [rp] = grid.rps(), [row, second] = grid.rows();
    const {fields, panel} = rp.directions.supplements;
    const issues = keys => h.run("rxProblems")(form, keys);
    row.openMore();
    panel.lastChild.click();
    h.type(form, "1日3回まで", fields[0].input);
    panel.lastChild.click();
    const input = fields[1].input;
    h.type(form, "1日2回", input);
    assert.equal(issues().length, 0, "a shared count is not the number of portions of each drug");
    assert.match(content(row.portionTotal), /内訳合計 2錠（一致）/);
    h.type(form, "3", rp.inputs.per_day);
    for (const errors of [issues(), issues(["lines.1.direction.extra", "lines.2.direction.extra"])]) {
      assert.ok(errors.length === 1 && errors[0].input === input);
      assert.equal(h.run("rxBatchMatches")(grid, errors, "合成錠B", true).matches.length, 1,
        "the entered count applies to B too, even without portions");
    }
    h.type(form, "", rp.inputs.per_day);
    assert.equal(issues().length, 0);
    grid.removeRow(second);
    for (const errors of [issues(), issues(["lines.1.direction.extra"])]) {
      assert.ok(errors.length === 1 && errors[0].input === input);
    }
    assert.doesNotMatch(content(row.portionTotal), /内訳合計|一致/);
    h.type(form, "1日3回", input);
    h.type(form, "", row.portions[2]);
    assert.ok(issues().length === 1 && issues()[0].input === row.portionTotal,
      "an unfinished total must not turn a correct supplement into an error");
    h.type(form, "0.5", row.portions[2]);
    assert.equal(issues().length, 0);
    h.type(form, "1日2回", input);
    grid.undo();
    assert.equal(issues().length, 0);
    assert.match(content(row.portionTotal), /内訳合計 2錠（一致）/);
    h.type(form, "1日0回", input);
    assert.ok(issues().length === 1 && issues()[0].input === input);
    h.type(form, "1日2回", input);
    h.type(form, "1日3回", fields[0].input);
    const conflicts = issues();
    assert.ok(conflicts.length === 2 && conflicts.every(({input}, i) => input === fields[i].input),
      "neither conflicting declaration is authoritative");
    assert.doesNotMatch(content(row.portionTotal), /内訳合計|一致/);
    h.type(form, "１日　３回", input);
    assert.equal(issues().length, 0);
    assert.ok(grid.collect().lines.every(line => line.per_day === null));
    h.type(form, "1日3回まで", fields[0].input);
    panel.lastChild.click();
    h.type(form, "1日2回", fields[2].input);
    h.type(form, "0.4", row.portions[2]);
    for (const errors of [issues(), issues(["lines.1.direction.extra", "lines.2.direction.extra"])]) {
      assert.equal(errors.length, 3);
      for (const target of [row.portionTotal, input, fields[2].input]) assert.ok(errors.some(issue => issue.input === target));
    }
    h.type(form, "1日2回", input);
    assert.ok(issues().length === 1 && issues()[0].input === row.portionTotal);
    assert.ok(grid.collect().lines.every(line => line.per_day === null));
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

async function checkSpecifiedPortionFrequency() {
  const h = rxWorkspaceHarness();
  try {
    const entry = {code: "137Z000000000000", name: "１日○回　口腔内塗布", forms: ["1", "4", "3", "6", "9"],
      per_day: null, specify_count: true, guide: true, site: 0};
    h.answers[candidates] = rxOfficial([entry]);
    const form = await openReadDoses(h, {A: {}, B: {portions: ["1", "0.5", "0.5"]}});
    const {grid} = form, [rp] = grid.rps(), row = grid.rows()[1], count = rp.inputs.per_day;
    await typed(h, form, rp.inputs.usage, entry.code);
    row.openMore();
    const original = JSON.stringify(grid.collect().lines[1].dosage);
    const supplement = rp.directions.supplements.fields[0].input;
    for (const value of ["3", "10", "11", "99", "3"]) {
      h.type(form, value, count);
      const limit = Number(value) < 11, mismatch = value !== "3";
      const fields = ["lines.2.per_day"];
      if (mismatch) fields.push("lines.2.direction.extra");
      for (const errors of [h.run("rxProblems")(form), h.run("rxProblems")(form, fields)]) {
        assert.ok(errors.length === fields.length && errors[0].input === count);
        assert.equal(errors[0].text.includes("11〜99回"), limit);
        assert.equal(errors[0].text.includes("内訳は3回分"), mismatch);
        if (mismatch) assert.ok(errors[1].input === supplement && /薬剤2.*補足/.test(errors[1].text));
        const first = h.run("rxBatchMatches")(grid, errors, "合成薬A", true);
        assert.equal(first.matches.length, Number(limit), "only the shared usage constraint applies to A");
      }
      assert.doesNotMatch(content(row.portionTotal) + row.portionTotal.getAttribute("aria-label"), /内訳合計|一致/);
      assert.ok(content(rp.querySelector(".rx-rp-head")).includes("要入力" + fields.length + "件"));
    }
    h.press(form, "F8");
    assert.ok(document.activeElement === count);
    assert.match(form.querySelector(".rx-read-next").title, /11〜99回/);
    h.type(form, "2回", supplement);
    assert.ok(h.run("rxProblems")(form).some(issue => issue.input === supplement));
    h.type(form, "3回", supplement);
    assert.equal(h.run("rxProblems")(form).length, 1);
    assert.equal(JSON.stringify(grid.collect().lines[1].dosage), original);
    const valid = await openReadDoses(h, {A: {entry, per_day: 11, supplements: [{kind: "5", text: "11回"}]}});
    assert.equal(h.run("rxProblems")(valid).length, 0);
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

async function checkClosedPortionName() {
  const h = rxWorkspaceHarness();
  try {
    const form = await openPaperPortions(h, {count: 3});
    const [row] = form.grid.rows(), next = form.querySelector(".rx-read-next");
    const live = row.portionTotal.parentNode.querySelector(".sr-only");
    row.openMore();
    assert.match(content(row.portionTotal), /内訳合計 2錠（一致）/);
    row.parts.detail.click();
    const amount = h.type(form, "3", row.inputs.amount);
    amount.listeners.change({target: amount});
    amount.listeners.blur({target: amount});
    assert.ok(row.amountRow.hidden);
    for (const label of [next.getAttribute("aria-label"), next.title]) {
      assert.match(label, /1日量 3錠.*内訳合計 2錠（不一致）/);
      assert.doesNotMatch(label, /（一致）/);
    }
    assert.equal(content(live), "");
    h.press(form, "F8");
    assert.ok(document.activeElement === row.portionTotal && !row.amountRow.hidden);
    assert.equal(content(live), "");
  } finally {h.restore();}
}

async function checkReadSingleRejectedWithPortions() {
  const h = rxWorkspaceHarness({readBasis: "rx_51"});
  try {
    const form = await openReadDoses(h, {A: {single: "2/3"}});
    const [row] = form.grid.rows(), fields = ["lines.1.dosage.single"];
    assert.ok(h.run("rxProblems")(form, fields)[0].input === row.more.single);
    row.openMore();
    h.type(form, "", row.more.single);
    row.amountRow.querySelector(".rx-portion-toggle").click();
    ["1", "0.5", "0.5"].forEach((value, i) => h.type(form, value, row.portions[i]));
    row.parts.detail.click();
    const snapshot = JSON.stringify(form.grid.collect());
    h.writes["pharmacy/prescription.preview"] = () => ({ok: false, status: 400, data: {error: "invalid_fields", fields}});
    await form.onsubmit({preventDefault() {}});
    assert.ok(row.more.single.parentNode.hidden);
    assert.ok(document.activeElement === row.portionTotal && h.run("rxShown")(row.portionTotal, form));
    assert.equal(row.portionTotal.getAttribute("aria-invalid"), "true");
    assert.equal(row.more.single.getAttribute("aria-invalid"), null);
    assert.match(content(row.portionTotal.parentNode), /原本の1回量.*1回量に戻す/);
    row.parts.detail.click();
    h.press(form, "F8");
    assert.ok(document.activeElement === row.portionTotal && h.run("rxShown")(row.portionTotal, form));
    assert.equal(JSON.stringify(form.grid.collect()), snapshot);
    assert.equal(h.created().length, 0);
  } finally {h.restore();}
}

async function checkReadSingleSwitchAfterRejection() {
  const h = rxWorkspaceHarness({readBasis: "rx_51"});
  try {
    const form = await openReadDoses(h, {A: {}, B: {single: "2/3"}});
    const row = form.grid.rows()[1], single = row.more.single, total = row.portionTotal;
    const toggle = row.amountRow.querySelector(".rx-portion-toggle"), next = form.querySelector(".rx-read-next");
    row.openMore();
    h.type(form, "", single);
    const snapshot = JSON.stringify(form.grid.collect());
    h.writes["pharmacy/prescription.preview"] = () => ({ok: false, status: 400,
      data: {error: "invalid_fields", fields: ["lines.2.dosage.single"]}});
    await form.onsubmit({preventDefault() {}});
    assert.ok(document.activeElement === single);
    const calls = h.posts.length;
    for (const target of [total, single]) {
      toggle.click();
      const other = target === total ? single : total;
      const reason = target === total ? /原本の1回量.*1回量に戻す/ : /1回量は1日量以下/;
      assert.equal(other.getAttribute("aria-invalid"), null);
      assert.equal(target.getAttribute("aria-invalid"), "true");
      assert.match(next.getAttribute("aria-label"), reason);
      assert.match(next.title, reason);
      const links = form.querySelector(".form-problems").querySelectorAll("button");
      assert.equal(links.length, 1);
      assert.match(content(links[0]), reason);
      for (const jump of [() => h.press(form, "F8"), () => links[0].click()]) {
        row.parts.detail.click();
        jump();
        assert.ok(document.activeElement === target && h.run("rxShown")(target, form));
      }
      assert.equal(JSON.stringify(form.grid.collect()), snapshot);
      h.flush();
      await settle();
      assert.equal(h.posts.length, calls);
    }
    h.type(form, "2/3", single);
    assert.equal(single.getAttribute("aria-invalid"), null);
    assert.ok(next.hidden);
    assert.equal(h.created().length, 0);
  } finally {h.restore();}
}

async function checkPortionSourceEditionAndRead() {
  const h = rxWorkspaceHarness();
  try {
    const codes = ["C1", "空欄", "C3"];
    const copy = stored([rxElectronicLine("合成錠", {entry: RX_TEST_MEALS, amount: "2", portions: ["1", "0.5", "0.5"],
      portion_codes: codes})]);
    const copiedFrom = {id: copy.prescription_id, version: copy.version, patient: h.patient};
    const legacy = stored([rxElectronicLine("合成錠", {entry: RX_TEST_MEALS, amount: "2", portions: ["1", "0.5", "0.5"]})]);
    const registered = {lines: [{drug_name: "合成錠", usage: RX_TEST_MEALS.name, unit: "錠",
      portions: ["1", "0.5", "0.5"], portion_codes: codes}]};
    legacy.three_layer = {layers: {registered}};
    const stale = {...legacy, three_layer: {layers: {registered: {...registered, header: {version: legacy.version + 1}}}}};
    for (const [origin, options, shown] of [[legacy, {}, true], [stale, {}, false], [copy, {copiedFrom}, true],
      [copy, {copiedFrom: {...copiedFrom, version: copy.version + 1}}, false]]) {
      const form = h.run("rxForm")(1, origin, () => {}, options);
      await settle();
      const [row] = form.grid.rows();
      row.openMore();
      const body = () => content(row.amountRow.querySelector(".rx-portions"));
      assert.equal(/時点コード C1.*時点コード「空欄」.*時点コード C3/s.test(body()), shown, body());
      if (!shown) assert.doesNotMatch(content(row.amountRow), /C1|C3/);
      assert.ok(!("portion_codes" in form.grid.collect().lines[0]));
      h.type(form, "mg", row.inputs.unit);
      assert.doesNotMatch(body(), /時点コード/);
      assert.doesNotMatch(content(row.portionTotal), /内訳合計/);
    }
    for (const count of [3, undefined]) {
      const form = await openPaperPortions(h, {count});
      const [row] = form.grid.rows(), [rp] = form.grid.rps();
      const body = () => content(row.amountRow.querySelector(".rx-portions"));
      const source = () => content(row.amountRow.querySelector(".rx-portion-source"));
      const line = () => form.grid.collect().lines[0];
      const initial = JSON.stringify(line());
      row.openMore();
      assert.match(body(), /時点コード C1.*時点コード 空欄.*時点コード C3/s);
      assert.doesNotMatch(source(), /対応/);
      assert.equal(JSON.stringify(line()), initial);
      assert.ok(!("portion_codes" in line()));
      assert.equal(line().interval_days, null);
      assert.deepEqual(Array.from(line().timings), []);
      h.type(form, "", row.portions[2]);
      row.parts.detail.click();
      h.press(form, "F8");
      assert.ok(document.activeElement === row.portions[2] && !row.amountRow.hidden);
      assert.match(body(), /時点コード C3\n元の量 0\.5錠\n未入力/);
      h.type(form, "0.4", row.portions[2]);
      h.press(form, "F8");
      assert.ok(document.activeElement === row.portionTotal);
      h.type(form, "0.5", row.portions[2]);
      h.type(form, "2", rp.inputs.interval_days);
      assert.doesNotMatch(body(), /時点コード/);
      assert.match(source(), /対応.*元の記録.*C1.*空欄.*C3/);
      h.type(form, "", rp.inputs.interval_days);
      assert.match(body(), /時点コード C3/);
      const timing = rp.timingBoxes[0];
      timing.checked = true;
      h.type(form, timing.value, timing);
      assert.doesNotMatch(body(), /時点コード/);
      timing.checked = false;
      h.type(form, timing.value, timing);
      assert.match(body(), /時点コード C3/);
      h.answers[candidates] = rxOfficial([RX_TEST_AM]);
      await typed(h, form, rp.inputs.usage, RX_TEST_AM.code);
      assert.equal(line().direction.code, RX_TEST_AM.code);
      assert.equal(line().per_day, 1);
      assert.ok(row.doseProblems()[0]?.[0] === rp.inputs.usage);
      assert.deepEqual(Array.from(line().dosage.portions), ["1", "0.5", "0.5"]);
      assert.doesNotMatch(body(), /時点コード/);
      assert.match(source(), /対応.*元の記録/);
      h.answers[candidates] = rxOfficial([RX_TEST_MEALS]);
      await typed(h, form, rp.inputs.usage, RX_TEST_MEALS.code);
      assert.match(body(), /時点コード C3/);
      h.type(form, "mg", row.inputs.unit);
      assert.doesNotMatch(body(), /時点コード/);
      assert.doesNotMatch(content(row.portionTotal), /内訳合計/);
    }
    const malformed = await openPaperPortions(h, {codes: ["C1", "C3"]});
    const [row] = malformed.grid.rows();
    row.openMore();
    assert.doesNotMatch(content(row.amountRow.querySelector(".rx-portions")), /時点コード/);
    assert.match(content(row.amountRow.querySelector(".rx-portion-source")), /対応.*原本.*C1.*C3/);
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

async function checkInvalidPortionFrequency() {
  const h = rxWorkspaceHarness();
  try {
    h.answers[candidates] = rxOfficial([]);
    const form = await openPaperPortions(h, {known: false});
    const [row] = form.grid.rows(), [rp] = form.grid.rps(), count = rp.inputs.per_day;
    await typed(h, form, rp.inputs.usage, "合成用法");
    rp.querySelector(".rx-usage-other").onclick();
    row.openMore();
    const {portionTotal} = row, original = JSON.stringify(form.grid.collect());
    assert.match(content(portionTotal), /内訳合計 2錠（一致）/);
    for (const value of ["0", "-1", "1.5", "100", ""]) {
      // A partially typed number has an empty value and badInput in the browser.
      count.validity = {valid: false, badInput: value === ""};
      h.type(form, value, count);
      assert.match(content(portionTotal), /1日の回数/);
      assert.doesNotMatch(portionTotal.getAttribute("aria-label"), /内訳合計|一致/);
      const issues = h.run("rxProblems")(form);
      assert.ok(issues.length === 1 && issues[0].input === count);
      await form.onsubmit({preventDefault() {}});
      assert.ok(document.activeElement === count);
      assert.equal(count.value, value);
      count.validity = {valid: true, badInput: false};
      h.type(form, "", count);
      assert.equal(h.run("rxProblems")(form).length, 0);
      assert.match(content(portionTotal), /内訳合計 2錠（一致）/);
      assert.equal(JSON.stringify(form.grid.collect()), original);
    }
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

async function checkReadPortionOrder() {
  const h = rxWorkspaceHarness();
  try {
    h.answers[candidates] = rxOfficial([]);
    for (const options of [{codes: null}, {count: 3}, {known: false}, {conflict: true}]) {
      const form = await openPaperPortions(h, options);
      const {grid} = form, [row] = grid.rows(), [rp] = grid.rps(), [first, middle, last] = row.portions;
      const next = form.querySelector(".rx-read-next");
      const issues = fields => h.run("rxProblems")(form, fields);
      const note = input => content(input.parentNode.querySelector(".rx-portion-note"));
      if (options.known === false) {
        await typed(h, form, rp.inputs.usage, "合成用法");
        rp.querySelector(".rx-usage-other").onclick();
      }
      row.openMore();
      if (options.conflict) {
        h.type(form, "2", row.inputs.amount);
        row.amountRow.querySelector(".rx-portion-toggle").click();
        h.type(form, "0.5", middle);
      }
      h.type(form, "0.5", first);
      h.type(form, "1", last);
      const before = JSON.stringify(grid.collect());
      if (options.conflict) {
        assert.equal(issues().length, 0, "a conflicting 221 fixes only the number of slots");
        assert.match(content(row.portionTotal), /内訳合計 2錠（一致）/);
        assert.ok(next.hidden);
        continue;
      }
      const positions = h.run("rxReadPositions")(form, () => ({}), h.run("rxEqual"));
      const rejected = () => positions(["lines.1.dosage.portions"]);
      for (const problems of [issues(), issues(rejected())]) {
        assert.equal(problems.length, 2, "a balanced sum must not mask a change in the order of 221 doses");
        assert.ok(problems[0].input === first && problems[1].input === last);
        assert.match(problems[0].text, /1回目.*原本/);
        assert.match(problems[1].text, /3回目.*原本/);
        const {matches} = h.run("rxBatchMatches")(grid, problems, "", true);
        assert.ok(matches.length === 2 && matches.every(item => item.row === row));
      }
      assert.match(content(row.portionTotal), /1日量 2錠.*内訳合計 2錠.*原本/);
      assert.doesNotMatch(row.portionTotal.getAttribute("aria-label"), /（一致）/);
      assert.match(note(first), /元の量 1錠/);
      assert.match(note(last), /元の量 0\.5錠/);
      assert.doesNotMatch(note(first) + note(middle) + note(last), /時点コード/);
      assert.ok(!next.hidden);
      row.parts.detail.click();
      assert.match(content(row.querySelector(".rx-amount-summary")), /原本/);
      row.inputs.amount.focus();
      h.press(form, "F8");
      assert.ok(document.activeElement === first && !row.amountRow.hidden);
      assert.equal(middle.getAttribute("aria-invalid"), null);
      h.press(form, "F8");
      assert.ok(document.activeElement === last);
      await form.onsubmit({preventDefault() {}});
      const links = form.querySelector(".form-problems").querySelectorAll("button");
      assert.equal(links.length, 2);
      links[1].click();
      assert.ok(document.activeElement === last && h.run("rxShown")(last, form));
      assert.equal(JSON.stringify(grid.collect()), before);
      h.type(form, "１．００", first);
      assert.equal(rejected().length, 0);
      assert.ok(issues().length === 1 && issues()[0].input === row.portionTotal);
      assert.match(note(last), /元の量 0\.5錠/);
      h.type(form, "０．５０", last);
      assert.equal(issues().length, 0);
      assert.ok(next.hidden && !last.getAttribute("aria-invalid"));
      assert.match(content(row.portionTotal), /内訳合計 2錠（一致）/);
      assert.deepEqual(Array.from(grid.collect().lines[0].dosage.portions), ["１．００", "0.5", "０．５０"]);
    }
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

async function checkReadPortionsWithoutFrequency() {
  const h = rxWorkspaceHarness();
  try {
    h.answers[candidates] = rxOfficial([]);
    for (const options of [{}, {codes: null}, {conflict: true}]) {
      const form = await openPaperPortions(h, {known: false, ...options});
      const [row] = form.grid.rows(), [rp] = form.grid.rps(), [first, middle, last] = row.portions;
      const issues = () => h.run("rxProblems")(form);
      const line = () => form.grid.collect().lines[0];
      await typed(h, form, rp.inputs.usage, "合成用法");
      rp.querySelector(".rx-usage-other").onclick();
      row.openMore();
      if (options.conflict) {
        assert.equal(line().dosage.amount, "");
        assert.deepEqual(Array.from(line().dosage.portions), []);
        h.type(form, "2", row.inputs.amount);
        h.press(form, "F8");
        assert.ok(document.activeElement === first && h.run("rxShown")(first, form));
        h.type(form, "1", first);
        h.type(form, "0.5", middle);
        h.type(form, "0.5", last);
      }
      assert.equal(issues().length, 0);
      assert.doesNotMatch(content(row.amountRow.querySelector(".rx-portions")), /時点コード/);
      assert.equal(line().per_day, null);
      h.type(form, "", last);
      row.parts.detail.click();
      h.press(form, "F8");
      assert.ok(document.activeElement === last && !row.amountRow.hidden);
      assert.match(content(last.parentNode), /3回目.*未入力/s);
      h.type(form, "1", middle);
      assert.equal(issues().length, 1);
      assert.ok(issues()[0].input === last);
      assert.doesNotMatch(content(row.portionTotal), /内訳合計/);
      assert.deepEqual(Array.from(line().dosage.portions), ["1", "1"]);
      assert.equal(line().per_day, null);
      assert.deepEqual(Array.from(line().timings), []);
      h.type(form, "2", rp.inputs.per_day);
      assert.ok(issues()[0]?.input === rp.inputs.per_day);
      assert.equal(line().per_day, 2);
      h.type(form, "", rp.inputs.per_day);
      h.type(form, "", middle);
      h.type(form, "", first);
      assert.ok(issues()[0]?.input === first);
      row.amountRow.querySelector(".rx-portion-toggle").click();
      h.type(form, "1", row.more.single);
      assert.ok(issues()[0]?.input === row.more.single);
      h.type(form, "", row.more.single);
      row.parts.detail.click();
      h.press(form, "F8");
      assert.ok(document.activeElement === first && h.run("rxShown")(first, form));
      h.type(form, "1", first);
      h.type(form, "0.5", middle);
      h.type(form, "0.5", last);
      assert.equal(issues().length, 0);
      assert.match(content(row.portionTotal), /内訳合計 2錠（一致）/);
      assert.equal(line().per_day, null);
      h.type(form, "1", row.portions[3]);
      assert.ok(issues()[0]?.input === row.portions[3]);
      assert.deepEqual(Array.from(line().dosage.portions), ["1", "0.5", "0.5", "1"]);
    }
    assert.equal(h.posts.length, 0);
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
  checkPortionSlotsAndComparisons, checkPortionOriginalOrderAndGaps, checkPortionSourceEditionAndRead,
  checkReadPortionSharedTarget, checkJoinedPortionReasons, checkReadPortionAndSharedCount,
  checkDeclaredPortionFrequency, checkEnteredPortionFrequency, checkRejectedSupplementWithWrongTotal,
  checkRejectedSupplementAfterCountEdit, checkSingleSupplementFrequency, checkPaperSingleFrequency, checkFrequencyWithoutAmounts,
  checkSingleSupplementEvidence, checkUnlistedPortionFrequency,
  checkSpecifiedPortionFrequency, checkClosedPortionName, checkReadPortionOrder,
  checkReadSingleRejectedWithPortions, checkReadSingleSwitchAfterRejection, checkInvalidPortionFrequency, checkReadPortionsWithoutFrequency,
  checkDoseBasisAndPrecision, checkManualAndReadUsageParity].map(check => whenPharmacy(collected(check.name, check)));
