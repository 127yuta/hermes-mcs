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
    const {form, checks} = await open({usage: "1日1回朝食後", rpCount: 4});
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
    checks[1].read = "1日1回朝食後";
    shown.onclick();
    assert.equal(blank.values().direction.code, "", "recheck all origins before accepting an open option");
    assert.ok(!blank.directions.chosenFor(grid.rowsOf(blank)[0]));
    assert.ok(!choice());
    checks[2].read = "1日1回朝食後";
    button(form, "行の操作を戻す").click();
    assert.equal(grid.rpOf(row), from);
    assert.ok(!choice());
  }
}

async function checkQrPackingScheduleUsageReuse() {
  const h = rxWorkspaceHarness();
  try {
    const open = async ({instruction, scope = {rp: 2}, supplement, entry = RX_TEST_AM, usage = entry.name,
      amount = "1", secondDose, extraDrug = false, drafts = [], rpCount = 2, freeInstructions, qrCode, formCode = "1"}) => {
      const {per_day} = entry;
      const unit = formCode === "3" ? "本" : "錠";
      const numbers = Array.from({length: rpCount}, (_, i) => i + 1);
      const record = {issued_on: "2026-12-20", product_units: {1: unit, 2: secondDose?.unit ?? unit}, instruction_drafts: drafts,
        lines: numbers.map(rp_no => rxElectronicLine("合成錠" + rp_no, {rp_no, entry: {name: "", code: "", per_day},
          amount, form: formCode, unit, ...(rp_no === 2 ? secondDose : {}),
          supplements: supplement && rp_no === 2 ? [supplement] : []}))};
      if (extraDrug) record.lines.splice(2, 0, rxElectronicLine("合成錠追加", {rp_no: 2, entry: {name: "", code: "", per_day}}));
      // A resolved QR medicine includes the selection evidence required for preview.
      if (!supplement) for (const line of record.lines) line.selection_digest = "d".repeat(64);
      const checks = numbers.map(rp => ({kind: "usage", rp, read: usage, source: null, per_day, code: qrCode}));
      const detail = {kind: "instruction", ...scope, read: instruction};
      if (instruction) checks.push(detail);
      const draft = {source_kind: "rx", read_id: "scan-packing", record, checks, free_instructions: freeInstructions};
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
    const nasal = {code: "2P71000000000000", name: "１日１回　鼻腔内洗浄", forms: ["3"], per_day: 1, edition: "1", timings: []};
    await check({usage: "1日1回", entry: nasal, qrCode: nasal.code, formCode: "3"}, true);
    for (const text of ["一包化", "粉砕"]) {
      await check({freeInstructions: [{text}]}, false);
      for (const scope of [{rp: 2}, {line: 2}]) {
        await check({freeInstructions: [{...scope, text: text + "：袋に曜日を印字"}]}, true);
      }
    }
    // The same restriction may be the 111 itself or part of a packing/crushing note.
    for (const text of restrictedSchedules) await check({usage: text}, false);
    const untimed = {...RX_TEST_AM, code: "1011000000000000", name: "１日１回　服用"};
    await check({usage: "院内略称Ａ"}, false);
    await check({usage: "院内略称Ａ", entry: untimed}, true);
    for (const usage of ["1日1回", "1日1回服用", "7日間1日1回", "1日1錠を2週間服用", "一包化"]) {
      await check({usage}, false);
      await check({usage, entry: untimed}, true);
    }
    await check({usage: "院内略称Ａ、週２のみ"}, false);
    await check({instruction: "一包化：院内略称Ａ"}, false);
    // An ordinary daily regimen is reusable only with the matching official count.
    const placements = text => [{usage: text}, {instruction: "一包化：" + text},
      {scope: {line: 2}, instruction: "粉砕：" + text}, {supplement: {kind: "2", text}}];
    for (const [text, entry, amount, untimed111] of [[twiceDaily, morningEvening], [divided, morningEvening], ["分二 朝・夕食後", morningEvening],
      ["分３ 毎食後服用", RX_TEST_MEALS],
      ["１日１回朝食前に服用", beforeBreakfast], ["１日３回毎食後、２週間分", RX_TEST_MEALS],
      ["毎日二回、朝夕食後", morningEvening], ["２回／日", morningEvening, "1", true], ["７日間１日２回、１回１錠", morningEvening, "2", true]]) {
      assert.equal(h.run("rxUsageHasSchedule")(text), false, "ordinary daily regimen: " + text);
      for (const where of placements(text)) {
        const noTiming = where.usage && untimed111;
        await check({...where, entry, amount}, !noTiming);
        if (noTiming) await check({...where, entry: {...entry, code: "1012000000000000", name: "１日２回　服用"}, amount}, true);
        if (amount === "2") await check({...where, entry}, false);
        await check(where, false);
      }
    }
    // A note can state a dose even when neither the 241 nor the 221 fields are filled.
    const oneTablet = "１日１回朝食後、１回１錠";
    for (const text of [oneTablet, "１日１錠を２週間服用", "１錠／日"]) {
      for (const where of placements(text)) {
        const noTiming = where.usage && text !== oneTablet;
        await check(where, !noTiming);
        if (noTiming) await check({...where, entry: untimed}, true);
        for (const secondDose of [{amount: "２．００００００"}, {unit: "包"}, {amount: ""}, {unit: ""}]) {
          await check({...where, entry: noTiming ? untimed : RX_TEST_AM, secondDose}, false);
        }
      }
    }
    for (const text of ["１日１回朝食後、１回１／２錠", "１日半錠", "０．５錠／１日"]) {
      const entry = text.includes("朝食後") ? RX_TEST_AM : untimed;
      await check({usage: text, entry, amount: "０．５０００００"}, true);
      await check({usage: text, entry, amount: "0.50001"}, false);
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
    // Clearing a required 241 or 221 invalidates an open choice on either side.
    for (const [entry, secondDose] of [[RX_TEST_AM, {single: "1"}], [RX_TEST_MEALS, {portions: ["0.2", "0.3", "0.5"]}]]) {
      for (const keyboard of [false, true]) {
        const {form, pairs} = await open({entry, secondDose});
        const [row] = form.grid.rowsOf(pairs[0][1]);
        const fields = secondDose.single ? [row.more.single] : row.portions.slice(0, 3);
        const original = fields.map(field => field.value);
        for (const [source, target] of pairs) {
          await typed(h, form, source.inputs.usage, entry.code);
          changeWhileChoosing(h, form, target, {keyboard, text: entry.name,
            change: () => fields.forEach(field => h.type(form, "", field))});
          fields.forEach((field, index) => h.type(form, original[index], field));
          focusUsage(target);
          assert.ok(target.querySelector(".rx-usage-same"), "restoring the required QR dose permits reuse");
          h.type(form, "", source.inputs.usage);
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
      ["月曜日、服用日、服用回数を薬袋に印字", false],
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
      const checks = [1, 2].map(rp => ({kind: "usage", rp, read: entry.name, per_day: 1}));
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
      const checks = [1, 2, 3].map(rp => ({kind: "usage", rp, read: "1日1回朝食後", per_day: 1}));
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
      const checks = [1, 2].map(rp => ({kind: "usage", rp, read: "1日1回朝食後", per_day: 1}));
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
      const checks = [1, 2].map(rp => ({kind: "usage", rp, read: "1日1回朝食後", per_day: 1}));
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
          for (const text of [...restrictedDays, ...morningConflicts, twiceDaily, "1日1回", "1日1錠を2週間服用"]) {
            // Even identical updates to both 111 records invalidate the open list.
            changeWhileChoosing(h, form, target, {keyboard, text, change: value => {for (const c of checks) c.read = value;}});
            checkPicks();
            assert.equal(source.directions.reusableCandidate(), null, "changed 111: " + text);
            await form.onsubmit({preventDefault() {}});
            assert.equal(h.posts.length, 0, "incomplete selection stops before preview or saving");
            for (const c of checks) c.read = "1日1回朝食後";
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
      {kind: "usage", rp: 1, read: "1日1回朝食後", source: null, per_day: 1}, {kind: "usage", rp: 2, read: "1日1回朝食後", source: null, per_day: 1},
      {kind: "usage", rp: 3, read: "合成の原用法B", source: null, per_day: 2}, {kind: "usage", rp: 4, read: "1日1回朝食後", source: "mapping", per_day: 1},
      {kind: "usage", rp: 5, read: "1日1回朝食後", source: null, per_day: 1}, {kind: "usage", rp: 6, read: "1日1回朝食後", source: null, per_day: 1, reason: "code"}]});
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
    h.run("rxReadNotes")(otherForm, {read_id: "scan-2", record: otherRecord, checks: [{kind: "usage", rp: 1, read: "1日1回朝食後", source: null, per_day: 1}]});
    await settle();
    focusUsage(otherForm.grid.rps()[0]); assert.equal(otherForm.grid.rps()[0].querySelectorAll(".rx-usage-same").length, 0);
    // QR missing explicit per_day (e.g. handbook/omitted count), differing original code, and paper schedule drafts/unresolved are excluded.
    const bedUsage = {...RX_TEST_AM, code: "1011100000000000", name: "１日１回就寝前　服用"};
    const noCountRecord = {issued_on: "2026-12-20", product_units: {1: "錠", 2: "錠"},
      lines: [blank("合成回数無薬1", 1, null), blank("合成回数無薬2", 2, null)]};
    const noCountForm = h.run("rxForm")(1, noCountRecord, () => {});
    h.run("rxReadNotes")(noCountForm, {read_id: "scan-3", record: noCountRecord, checks: [
      {kind: "usage", rp: 1, read: "1日1回朝食後", source: null}, {kind: "usage", rp: 2, read: "1日1回朝食後", source: null}]});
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
      {kind: "usage", rp: 1, read: "1日1回朝食後", source: null, per_day: 1, code: RX_TEST_AM.code},
      {kind: "usage", rp: 2, read: "1日1回朝食後", source: null, per_day: 1, code: bedUsage.code},
      {kind: "usage", rp: 3, read: "1日1回朝食後", source: null, per_day: 1, code: RX_TEST_AM.code},
      {kind: "usage", rp: 4, read: "1日1回朝食後", source: null, per_day: 1, code: RX_TEST_AM.code},
      {kind: "usage", rp: 5, read: "1日1回朝食後", source: null, per_day: 1, code: RX_TEST_AM.code},
      {kind: "usage", rp: 6, read: "1日1回朝食後", source: null, per_day: 1, code: RX_TEST_AM.code},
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
      {kind: "usage", rp: 1, read: "1日1回朝食後", source: null, per_day: 1},
      {kind: "usage", rp: 2, read: "1日1回朝食後", source: null, per_day: 1, has_special_supplement: true},
      {kind: "usage", rp: 3, read: "1日1回朝食後", source: null, per_day: 1},
      {kind: "usage", rp: 4, read: "1日1回朝食後", source: null, per_day: 1},
      {kind: "usage", rp: 5, read: "1日1回朝食後", source: null, per_day: 1},
      {kind: "usage", rp: 6, read: "1日1回朝食後", source: null, per_day: 1},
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
      {kind: "usage", rp: 1, read: "1日1回朝食後", source: null, per_day: 1}]});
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

async function checkSameUsageDevinFindings() {
  const h = rxWorkspaceHarness();
  try {
    const has = h.run("rxUsageHasSchedule");
    // Devin #2: fixed clock and external/topical actions match official usage, never infer meal slots.
    const gargle = {code: "2K71000000000000", name: "１日１回　うがい", forms: ["3"], per_day: 1, edition: "1", timings: []};
    const apply = {code: "2K11000000000000", name: "１日１回　塗布", forms: ["3"], per_day: 1, edition: "1", timings: []};
    const at8 = {code: "1011001800000000", name: "１日１回８時に　服用", forms: ["1"], per_day: 1, edition: "1", timings: []};
    const at9 = {code: "1011001900000000", name: "１日１回９時に　服用", forms: ["1"], per_day: 1, edition: "1", timings: []};
    const morning = {code: "1011000400000000", name: "１日１回朝食後　服用", forms: ["1"], per_day: 1, edition: "1", timings: ["morning"]};
    const twice = {code: "1012000400000000", name: "１日２回朝夕食後　服用", forms: ["1"], per_day: 2, edition: "1", timings: ["morning", "evening"]};
    const waking = {...gargle, code: "2K71000400000000", name: "１日１回起床時　うがい"};
    for (const time of ["起床時", "8時"]) {
      const nasal = {...gargle, name: "１日１回" + time + "　鼻腔内洗浄"};
      assert.equal(has("1日1回" + time + "に鼻腔内洗浄", 1, nasal, {original: true}), false);
      assert.equal(has("1日1回", 1, nasal, {original: true}), true);
      assert.equal(has("1日1回" + time + "に未知動作", 1, nasal, {original: true}), true);
    }
    for (const text of ["1日1回", "1日1回うがい"]) {
      assert.equal(has(text, 1, waking, {original: true}), true);
      assert.equal(has(text, 1, gargle, {original: true}), false);
    }
    for (const text of ["1日1回", "1日1回服用", "7日間1日1回", "院内略称Ａ", "袋に曜日を印字"]) {
      for (const entry of [morning, at8]) assert.equal(has(text, 1, entry, {original: true}), true);
    }
    assert.equal(has("1日1回起床時うがい", 1, waking, {original: true}), false);
    assert.equal(has("1日1回うがい", 1, gargle, {original: true}), false);
    assert.equal(has("1日1回うがい", 1, apply, {original: true}), true);
    assert.equal(has("1日1回8時に服用", 1, at8, {original: true}), false);
    assert.equal(has("1日1回8時に服用", 1, at9, {original: true}), true);
    assert.equal(has("1日1回8時に服用", 1, morning, {original: true}), true);
    assert.equal(has("1日1回朝食後に服用", 1, at8, {original: true}), true);
    assert.equal(has("1日1回8時頃服用", 1, at8, {original: true}), true);
    // Devin #3: comma after daily count followed by printing instruction still parses cleanly,
    // while standalone weekday/holiday clauses before a print verb are excluded.
    assert.equal(has("1日2回、朝夕食後に服用、袋に曜日を印字", 2, twice), false);
    assert.equal(has("1日2回、朝夕食後に服用、袋に曜日と服用時刻を印字", 2, twice), false);
    assert.equal(has("1日2回、朝夕食後に服用、月曜日のみ服用、袋に曜日を印字", 2, twice), true);
    assert.equal(has("1日2回、朝昼食後に服用、袋に曜日を印字", 2, twice), true);
    assert.equal(has("1日2回、朝夕食後に服用、月水金、曜日を印字", 2, twice), true);
    assert.equal(has("1日2回、朝夕食後に服用、平日、日付を印字", 2, twice), true);
    assert.equal(has("1日2回、朝夕食後に服用、月曜日、曜日を印字", 2, twice), true);
    assert.equal(has("1日2回朝夕食後に服用、月水金、曜日を印字", 2, twice), true);
    assert.equal(has("1日2回、朝夕食後に服用、月水金、袋に曜日を印字", 2, twice), true);
    assert.equal(has("1日2回、朝夕食後に服用、月水金、曜日を薬袋に印字", 2, twice), true);
    assert.equal(has("1日2回、朝夕食後に服用、平日、日付を薬袋に印字", 2, twice), true);
    assert.equal(has("1日2回、朝夕食後に服用、月曜日、服用量を袋に印字", 2, twice), true);
    assert.equal(has("1日2回、朝夕食後に服用、月と水、曜日を印字", 2, twice), true);
    assert.equal(has("1日2回、朝夕食後に服用、平日と土曜日、曜日を印字", 2, twice), true);

    // Devin #1: QR expires_on / 241 display checks do not block candidates, while mixed free_instructions still block.
    const makeLine = (rp_no, code, name, single) => ({
      rp_no, code_system: "mhlw_medicine", drug_code: code, drug_name: name, selection_digest: "d".repeat(64),
      direction: {form: "1", form_name: "内服", code: "", supplements: []},
      usage: "", per_day: 1, days: 14, timings: [],
      dosage: {amount: "1", unit: "錠", potency: "1", standard_unit: "", conversion: "", portions: [], single: single || ""},
    });
    const makeDraft = (freeInstructions) => ({
      read_id: "r-devin-1", source_kind: "rx", source_version: "11", date_basis: "issued", dispensed_on: null,
      checks: [
        {kind: "usage", rp: 1, read: "1日1回朝食後に服用", per_day: 1},
        {kind: "usage", rp: 2, read: "1日1回朝食後に服用", per_day: 1},
        {kind: "instruction", read: "使用期限"},
        {kind: "instruction", line: 1, read: "1回服用量 1"},
      ],
      free_instructions: freeInstructions,
      record: {
        issued_on: "2026-12-20", institution: "合成医院", department: "", prescriber: "", prescription_kind: "regular",
        product_units: {1: "錠", 2: "錠"},
        lines: [makeLine(1, "690000001", "合成薬A", "1"), makeLine(2, "690000002", "合成薬B", "")],
        prep_groups: [], mixes: [], rp_numbers: [1, 2],
      },
    });
    h.answers[candidates] = rxOfficial([morning]);
    const draftOk = makeDraft([]);
    const formOk = h.run("rxForm")(1, draftOk.record, () => {});
    h.run("rxReadNotes")(formOk, draftOk);
    document.body.append(formOk);
    try {
      await settle();
      const [rp1, rp2] = formOk.grid.rps();
      await typed(h, formOk, rp1.inputs.usage, morning.code);
      assert.equal(rp1.directions.selected()?.code, morning.code);
      rp2.inputs.usage.dispatchEvent(new StubEvent("focus", {target: rp2.inputs.usage}));
      await settle();
      assert.equal(rp2.querySelectorAll(".rx-usage-same").length, 1, "display-only QR checks must not hide candidate");
    } finally {formOk.remove();}

    const draftBlocked = makeDraft([{line: 1, text: "服用方法：隔日服用"}]);
    const formBlocked = h.run("rxForm")(1, draftBlocked.record, () => {});
    h.run("rxReadNotes")(formBlocked, draftBlocked);
    document.body.append(formBlocked);
    try {
      await settle();
      const [rp1, rp2] = formBlocked.grid.rps();
      await typed(h, formBlocked, rp1.inputs.usage, morning.code);
      rp2.inputs.usage.dispatchEvent(new StubEvent("focus", {target: rp2.inputs.usage}));
      await settle();
      assert.equal(rp2.querySelectorAll(".rx-usage-same").length, 0, "mixed free supplement must still exclude candidate");
    } finally {formBlocked.remove();}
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
  checkDoseBasisAndPrecision, checkManualAndReadUsageParity, checkSamePrescriptionUsageReuseSixRps,
  checkSamePrescriptionUsageExclusions, checkQrPackingScheduleUsageReuse, checkSameUsageDetailTimings,
  checkSameUsageCorrectedQrTargets, checkSameUsagePreparationTargets,
  checkSameUsageDoseAndReadSelection, checkSameUsageSourceRowsAndStaleChoices,
  checkSamePrescriptionUsageInteractionsAndQr, checkSameUsageDevinFindings].map(check => whenPharmacy(collected(check.name, check)));
