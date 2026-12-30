"use strict";
const assert = require("node:assert/strict");
const {sandbox, document, content, button, settle, StubEvent} = require("../runtime");
const {rxWorkspaceHarness, rxElectronicLine, rxChecked, rxOfficial, rxPreviousRecord, RX_TEST_AM, RX_TEST_SKIN} = require("../rx_support");
const {whenPharmacy, collected} = require("../registry");

function draft(id = "one") {
  return {read_id: id, source_kind: "techo", source_version: "08", date_basis: "dispensed", dispensed_on: "2026-12-20", record: {
    issued_on: "", institution: "合成医院", department: "", prescriber: "", prescription_kind: "",
    lines: [rxElectronicLine("合成錠", {selection_digest: "d".repeat(64)})], product_units: {"1": "錠"},
    direction_masters: {[RX_TEST_AM.code]: RX_TEST_AM}},
    checks: [{kind: "patient"}, {kind: "usage", rp: 1, read: "合成の用法", source: "mapping"}]};
}
const usageOf = form => form.grid.rps()[0].querySelector(".rx-c-usagefield");
const submit = form => form.onsubmit({preventDefault() {}});
const saved = (values, fields = {}) => ({ok: true, data: {record: {...values, prescription_id: 100, version: 1,
  entry_method: "read", dispensed_on: "2026-12-20", issued_on_basis: "manual", read_source_kind: "techo",
  read_source_version: "08", rp_numbers: [1], ...fields}}});

async function enterBook(h, area) {
  assert.equal(area.querySelector("form"), null);
  button(area, "新しい処方として入力する").click();
  await settle();
  const form = area.querySelector("form");
  const issued = form.querySelector('[name="issued_on"]');
  assert.equal(issued.value, "");
  h.type(form, "2026-12-19", issued);
}

async function pickUsage(h, form, rp, query = "朝食後", selector = ".rx-usage-choice") {
  h.type(form, query, rp.inputs.usage);
  h.flush();
  await settle();
  await rp.querySelector(selector).onclick();
}

// Registering a read prescription takes the same one review as a typed one: nothing has to be ticked first.
async function checkReadRegister() {
  const crypto = sandbox.crypto;
  const h = rxWorkspaceHarness(), area = document.createElement("div");
  try {
    sandbox.crypto = {randomUUID: () => "00000000-0000-4000-8000-000000000001"};
    const first = draft(), second = draft("two");
    first.record.lines[0].direction.code = first.record.lines[0].usage = "";
    first.checks[1].source = null;
    second.voided_before = true;
    second.record.lines = [rxElectronicLine("", {entry: {name: "", code: ""}, code_system: "", drug_code: "", potency: ""})];
    second.checks = [{kind: "unknown", count: 3}, {kind: "usage", rp: 1, read: "合成の用法", source: null, per_day: 2},
      {kind: "quantity", rp: 1, read: "2回分"}, {kind: "drug_conflict", line: 1, read: "合成薬A", master: "合成薬B"},
      {kind: "future", line: 1}];
    h.run("rxReadQueue")(area, [first, second], () => assert.fail("one draft remains"), () => true, 1);
    assert.equal(area.querySelector("form"), null);
    assert.equal(area.querySelectorAll(".rx-read-select").length, 2);
    area.querySelector(".rx-read-select").click();
    await settle();
    const form = area.querySelector("form"), issued = form.querySelector('[name="issued_on"]');
    const day = issued.closest(".rx-kind-field");
    assert.match(content(area), /未保存の処方が1件/);
    assert.ok(!button(form, "登録前に確認").disabled);
    const rp = form.grid.rps()[0], usage = rp.inputs.usage;
    assert.equal(rp.directions.selected(), null);
    assert.equal(usage.getAttribute("aria-describedby"), rp.querySelector(".rx-read-text").id);
    await pickUsage(h, form, rp);
    assert.equal(form.grid.rps()[0].directions.selected().per_day, 1);
    assert.match(content(usageOf(form)), /読取 合成の用法/);
    assert.match(content(form), /氏名か生年月日を照合できませんでした/);
    assert.doesNotMatch(content(form), /以前に登録して/);
    // The handbook has no issue date. Only an explicit choice can reuse the dispensing day.
    assert.equal(issued.value, "");
    assert.match(content(day), /原本で同日と確認したら[\s\S]*調剤日 12\/20 を使う/);
    h.type(form, "2026-12-19", issued);
    assert.equal(button(day, "調剤日 12/20 を使う").getAttribute("aria-pressed"), "false");

    h.writes["pharmacy/prescription.preview"] = body => rxChecked(body, {
      duplicate: {issued_on: "2026-12-19", prescription_id: 23}, remember: [{read: "合成の用法", usage: RX_TEST_AM.name}]});
    h.review(() => false);
    await submit(form);
    assert.equal(h.created().length, 0);
    assert.equal(h.reviews.length, 1);
    const shown = new Map(h.reviews[0].fields);
    const names = [...shown.keys()], dateIndex = names.indexOf("交付日");
    assert.deepEqual(names.slice(dateIndex, dateIndex + 3), ["交付日", "交付日の決め方", "調剤日"]);
    assert.equal(shown.get("調剤日"), "2026-12-20");
    assert.match(shown.get("重複の確認"), /処方ID 23/);
    assert.equal(shown.get("次から自動で入る用法"), "合成の用法 → " + RX_TEST_AM.name);
    assert.ok(!shown.has("外した薬") && !shown.has("読み取った名前と違う薬"));
    assert.match(content(form), /処方ID 23/);

    h.review(options => options.collect ? options.collect() : true);
    h.writes["pharmacy/prescription.create"] = ({values}) => h.created().length === 1 ? {unknown: true} : saved(values);
    await submit(form);
    await settle();
    const retry = form.querySelector(".rx-resend");
    assert.ok(!retry.hidden);
    await retry.onclick();
    await settle();
    const [[, body], [, again]] = h.created();
    assert.deepEqual(again, body);
    assert.equal(body.values.issued_on, "2026-12-19");
    assert.equal(body.values.lines[0].selection_digest, "d".repeat(64));
    assert.deepEqual(body.read, {id: "one", row_ids: [1], excluded: [], selected_usage_rows: [1]});
    assert.deepEqual(h.posts.find(([path]) => path.endsWith("prescription.preview"))[1].read, body.read);
    assert.match(content(form), /電子お薬手帳QRから登録済み/);
    assert.doesNotMatch(content(form), /読取 合成の用法|照合できませんでした/);
    assert.equal(usage.getAttribute("aria-describedby"), null);

    // What could not be settled is left empty beside what the code said, and stops the way an empty typed field does.
    assert.equal(area.querySelectorAll(".rx-read-select").length, 1);
    area.querySelector(".rx-read-select").click();
    await settle();
    const next = area.querySelector("form"), row = next.grid.rows()[0];
    assert.equal(row.inputs.drug_name.value, "");
    assert.equal(next.grid.rps()[0].directions.direction().code, "");
    assert.match(content(next), /以前に登録して取り消した処方があります/);
    assert.match(content(next), /読み取れない項目が3件/);
    assert.match(content(row.querySelector(".rx-c-name")), /読取 合成薬A　マスター 合成薬B（規格が違います）/);
    assert.match(content(usageOf(next)), /読取 合成の用法 1日2回[\s\S]*読取 2回分/);
    await submit(next);
    assert.match(content(next), /薬剤名を入力するか/);
    assert.equal(h.created().length, 2);
    assert.equal(h.reviews.length, 2);
  } finally {if (crypto === undefined) delete sandbox.crypto; else sandbox.crypto = crypto; h.restore();}
}

async function checkHandbookDateChoice() {
  for (const method of ["pick", "type", "change", "mismatched"]) {
    const h = rxWorkspaceHarness(), area = document.createElement("div");
    const register = document.createElement("div"), history = document.createElement("div");
    register.className = "rx-register";
    history.className = "rx-history";
    register.append(area, history);
    try {
      const item = draft();
      let closed = false;
      h.run("rxReadQueue")(area, [item], () => {closed = true;}, () => true, 1);
      button(area, "既存の処方を確認する").click();
      assert.equal(document.activeElement, history);
      assert.equal(area.querySelector("form"), null);
      assert.equal(h.reads.length + h.posts.length, 0);
      button(area, "新しい処方として入力する").click();
      await settle();
      const form = area.querySelector("form"), issued = form.querySelector('[name="issued_on"]');
      const pick = button(form, "調剤日 12/20 を使う");
      assert.equal(issued.value, "");
      await submit(form);
      assert.equal(h.reviews.length, 0);
      h.type(form, "2026-12-21", issued);
      await submit(form);
      assert.equal(h.reviews.length, 0);
      assert.equal(h.created().length, 0);
      pick.click();
      assert.equal(issued.value, item.dispensed_on);
      assert.equal(pick.getAttribute("aria-pressed"), "true");
      const same = method === "pick" || method === "mismatched";
      if (!same) {
        h.type(form, "", issued);
        assert.equal(pick.getAttribute("aria-pressed"), "false");
        h.type(form, method === "type" ? item.dispensed_on : "2026-12-18", issued);
      }
      h.writes["pharmacy/prescription.preview"] = body => {
        const result = rxChecked(body);
        if (method === "mismatched") result.data.header.issued_on_basis = "manual";
        return result;
      };
      h.writes["pharmacy/prescription.create"] = body => saved(body.values,
        {issued_on_basis: same ? "same_as_dispensed" : "manual"});
      await submit(form);
      await settle();
      if (method === "mismatched") {
        assert.equal(h.created().length + h.reviews.length, 0);
        assert.equal(closed, false);
        continue;
      }
      assert.equal(h.reviews.length, 1);
      const fields = new Map(h.reviews[0].fields);
      assert.equal(fields.get("交付日の決め方"), same ? "調剤日と同日を指定" : "手入力");
      assert.equal(fields.get("調剤日"), item.dispensed_on);
      assert.equal(h.created().length, 1);
      const sent = h.created()[0][1];
      assert.equal(sent.use_dispensed_on, same ? true : undefined);
      assert.equal(sent.values.issued_on, method === "change" ? "2026-12-18" : item.dispensed_on);
      assert.ok(!("use_dispensed_on" in sent.read) && !("issued_on_basis" in sent.values));
      assert.equal(closed, true);
    } finally {h.restore();}
  }
}

async function checkParkedHandbookComparison() {
  const h = rxWorkspaceHarness(), area = document.createElement("div");
  try {
    const register = document.createElement("div"), history = document.createElement("div");
    register.className = "rx-register";
    history.className = "rx-history";
    register.append(area, history);
    const queue = h.run("rxReadQueue")(area, [draft("first"), draft("second")], () => {}, () => true, 1);
    const second = selector => area.querySelectorAll(selector)[1];
    second(".rx-read-history").click();
    assert.equal(document.activeElement, history);
    queue.resume();
    assert.ok(document.activeElement === second(".rx-read-history"));
    const compared = [];
    h.writes["pharmacy/prescription.preview"] = body => {
      const issued_on = body.values.issued_on;
      compared.push(issued_on);
      return rxChecked(body, {duplicate: {issued_on, prescription_id: 6}});
    };
    second(".rx-read-select").click();
    await settle();
    const form = area.querySelector("form"), date = form.querySelector('[name="issued_on"]');
    const message = () => content(form.querySelector(".rx-read-notices"));
    h.type(form, "2026-12-18", date);
    h.flush(); await settle();
    assert.match(message(), /2026-12-18、処方ID 6/);
    h.type(form, "", date);
    assert.doesNotMatch(message(), /処方ID 6/);
    h.flush(); await settle();
    h.type(form, "2026-12-17", date);
    form.querySelector(".rx-read-switch").click();
    h.flush(); await settle();
    assert.deepEqual(compared, ["2026-12-18"]);
    second(".rx-read-history").click();
    queue.resume();
    assert.ok(document.activeElement === second(".rx-read-history"));
    second(".rx-read-select").click();
    await settle();
    assert.equal(date.value, "2026-12-17");
    assert.match(message(), /2026-12-17、処方ID 6/);
    assert.doesNotMatch(content(form.querySelector(".rx-outlook")), /計算し直しています/);
    queue.resume();
    h.flush(); await settle();
    assert.deepEqual(compared, ["2026-12-18", "2026-12-17"]);
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {h.restore();}
}

async function checkBookCorrectionDates() {
  const h = rxWorkspaceHarness();
  try {
    const day = "2026-12-18";
    const row = rxPreviousRecord({issued_on: day, dispensed_on: day, entry_method: "read",
      read_source_kind: "techo", read_source_version: "08", issued_on_basis: "same_as_dispensed"});
    const form = h.run("rxForm")(1, row, () => {});
    h.writes["pharmacy/prescription.preview"] = body => {
      const result = rxChecked(body);
      result.data.header.issued_on_basis = "corrected";
      return result;
    };
    h.review(() => false);
    await settle();
    h.type(form, "2026-12-17", form.querySelector('[name="issued_on"]'));
    await submit(form);
    assert.equal(h.reviews.length, 1);
    const fields = new Map(h.reviews[0].fields);
    assert.equal(fields.get("交付日"), "2026-12-17");
    assert.equal(fields.get("交付日の決め方"), "訂正");
    assert.equal(fields.get("調剤日"), day);
    assert.equal(h.updated().length, 0);
  } finally {h.restore();}
}

async function checkReadUsageChoice() {
  const h = rxWorkspaceHarness();
  try {
    const item = draft();
    item.record.lines.push(rxElectronicLine("合成錠B", {drug_code: "690000002"}),
      rxElectronicLine("合成錠C", {drug_code: "690000003", rp_no: 2}));
    const form = h.run("rxForm")(1, item.record, () => {});
    const grid = form.grid, read = h.run("rxReadNotes")(form, item);
    const picked = () => Array.from(read.request().selected_usage_rows || []);
    const [a, b, c] = grid.rows(), original = grid.rpOf(a);
    assert.equal(original.directions.selected().per_day, 1);
    assert.ok(!Object.hasOwn(read.request(), "selected_usage_rows"), "an automatic mapping is not a pick");
    h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([RX_TEST_AM], [{number: 3, text: "合成検索"}]);
    await pickUsage(h, form, original, "3", ".rx-usage-shortcut");
    assert.deepEqual(picked(), [], "a shortcut only searches");
    await pickUsage(h, form, original);
    assert.deepEqual(picked(), [1, 2]);
    grid.split(b);
    const split = grid.rpOf(b);
    assert.notEqual(split, original);
    assert.equal(split.directions.direction().code, RX_TEST_AM.code);
    assert.deepEqual(picked(), [1], "a copied official usage is not a pick");
    await pickUsage(h, form, split);
    assert.deepEqual(picked(), [1, 2]);
    grid.moveRow(c, split);
    assert.equal(grid.rpOf(c), split);
    assert.deepEqual(picked(), [1, 2], "a prior choice cannot cover a later move");
    grid.insertRow(split, b, null, rxElectronicLine("追記錠"));
    await pickUsage(h, form, split);
    assert.deepEqual(picked(), [1, 2, 3]);
    assert.deepEqual(Array.from(read.request().row_ids), [1, 2, null, 3]);
    grid.removeRow(c);
    assert.deepEqual(picked(), [1, 2]);
    assert.deepEqual(Array.from(read.request().excluded), [3]);
    await pickUsage(h, form, split, "合成の指示", ".rx-usage-other");
    assert.equal(split.directions.direction().code, h.run("RX_EP_DUMMY"));
    assert.deepEqual(picked(), [1], "using the original text cannot teach the mapping");
    h.type(form, "", original.inputs.usage);
    h.type(form, RX_TEST_AM.name, original.inputs.usage);
    assert.deepEqual(picked(), [], "typing the same name does not restore a cleared pick");
  } finally {h.restore();}
}

async function checkReadDrugChoice() {
  const h = rxWorkspaceHarness(), area = document.createElement("div");
  try {
    const item = draft(), text = h.run("rxReadText");
    const conflict = {kind: "drug_conflict", line: 1, read: "合成薬甲", master: "合成薬乙",
      code_type: "receipt", code: "690000002", unit: "g", master_unit: "錠", reason: "unit"};
    assert.match(text({...conflict, reason: "generic_name", generic_name: "成分甲", master_generic_name: "成分乙"}),
      /読取 合成薬甲.*一般名 成分甲.*マスター 合成薬乙.*一般名 成分乙.*一般名が違います/);
    for (const [reason, label] of [["name", "薬名"], ["unit", "単位"], ["form", "剤形"], ["strength", "規格"]]) {
      assert.equal(text({...conflict, reason}), `読取 合成薬甲　単位 g　マスター 合成薬乙　単位 錠（${label}が違います）`);
    }
    for (const [reason, label] of [["form", "剤形"], ["frequency", "1日の回数"], ["code", "用法コード"]]) {
      assert.equal(text({kind: "usage", reason, read: "合成指示", per_day: 2}), `読取 合成指示 1日2回 （${label}が一致しません）`);
    }
    assert.match(text({...conflict, read: ""}), /レセプト電算コード 690000002（薬名の記載なし）/);
    assert.match(text({kind: "drug_candidate", basis: "code", read: "", code_type: "yj", code: "9990000F9999"}),
      /YJコード 9990000F9999.*コードが一致した薬/);
    assert.match(text({kind: "drug", reason: "generic", read: "合成一般名", unit: "g"}), /合成一般名　単位 g（一般名）/);
    assert.match(text({kind: "drug", reason: "excluded", read: "合成薬"}), /合成薬（選択対象外）/);
    assert.match(text({kind: "drug", read: "合成薬"}), /合成薬（薬品を特定できません）/);
    item.record.lines = [rxElectronicLine("", {drug_code: "", code_system: "", amount: "0.5", unit: "g", potency: "2"}),
      rxElectronicLine("合成薬丙", {drug_code: "690000003", selection_digest: "c".repeat(64)})];
    item.record.product_units = {"2": "錠"};
    item.checks = [conflict, {kind: "drug_name", read: "", line: 2, code: "690000003", code_type: "receipt"}];
    h.run("rxReadQueue")(area, [item], () => {}, () => true, 1);
    await enterBook(h, area);
    const form = area.querySelector("form"), [row, omitted] = form.grid.rows();
    const {drug_name: name, potency, unit, amount} = row.inputs;
    const {standard_unit: standard, conversion} = row.more;
    assert.equal(name.getAttribute("aria-describedby"), row.querySelector(".rx-read-text").id);
    assert.match(content(omitted.querySelector(".rx-c-name")), /読取 レセプト電算コード 690000003（薬名の記載なし）/);
    const choose = async digest => {
      h.answers["hc/pharmacy/drug-search"] = {status: "active", items: [{code: "690000002", code_system: "mhlw_medicine",
        name: "合成薬乙", form_code: "1", unit: "錠", selection_digest: digest}]};
      await row.reselectDrug();
      row.querySelector(".rx-choices").firstChild.onclick();
      assert.equal(document.activeElement, amount);
      assert.equal(h.run("rxDrugValues")(row).selection_digest, digest);
    };
    h.type(form, "合成薬", name);
    await choose("a".repeat(64));
    assert.equal(amount.value, "0.5");
    assert.equal(unit.value, "g");
    assert.equal(potency.value, "");
    assert.match(content(row.querySelector(".rx-review-note")), /力価区分.*選んだ薬の単位は錠.*単位換算/);
    row.amountCheck.onclick();
    assert.equal(document.activeElement, potency);
    assert.ok(row.amountCheck);
    await submit(form);
    assert.ok(!h.posts.some(([path]) => path.endsWith("prescription.preview")));
    assert.equal(h.created().length, 0);
    h.type(form, "1", potency);
    h.type(form, "錠", standard);
    h.type(form, "2", conversion);
    row.amountCheck.onclick();
    await choose("a".repeat(64));
    assert.equal(row.amountCheck, null);
    assert.equal(potency.value, "1");
    assert.equal(standard.value, "錠");
    assert.equal(conversion.value, "2");
    await choose("b".repeat(64));
    assert.ok(row.amountCheck, "a changed identity behind the same code needs a new review");
    assert.deepEqual([amount.value, unit.value, potency.value, standard.value, conversion.value], ["0.5", "g", "", "", ""]);
    h.type(form, "合成薬を再検索", name);
    assert.equal(h.run("rxDrugValues")(row).selection_digest, undefined);
    await choose(undefined);
    assert.ok(h.run("rxProblems")(form).some(issue => issue.input === name && issue.text.includes("候補から選んで")));
    assert.equal(h.created().length, 0);
  } finally {h.restore();}
}

async function checkReadRows() {
  const h = rxWorkspaceHarness();
  try {
    const item = draft();
    item.record.lines.push(rxElectronicLine("合成錠B", {drug_code: "690000002", selection_digest: "e".repeat(64)}));
    item.record.lines.push(rxElectronicLine("合成錠5mg", {drug_code: "690000003", selection_digest: "f".repeat(64)}));
    item.record.lines.push(rxElectronicLine("", {code_system: "", drug_code: ""}));
    item.record.lines.push(rxElectronicLine("", {form: "6", code_system: "", drug_code: "", amount: ""}));
    item.record.lines.push(rxElectronicLine("合成錠C5mg", {drug_code: "690000005", selection_digest: "c".repeat(64)}));
    item.record.lines.push(rxElectronicLine("合成錠D5mg", {drug_code: "690000006", selection_digest: "a".repeat(64)}));
    item.checks = [{kind: "drug_name", line: 2, read: "合成錠Bの別名", master: "合成錠B"},
      {kind: "drug_name", line: 3, read: "", master: "合成錠5mg"},
      {kind: "drug", line: 4, read: "", code_type: "receipt", code: "612170709"},
      {kind: "material", line: 5, read: "", code_type: "material", code: "710010001"},
      {kind: "amount", line: 5},
      {kind: "drug_candidate", line: 6, read: "合成錠C5mg", master: "合成錠C5mg", code_type: "yj", code: "9990000F9999", basis: "code"},
      {kind: "drug_candidate", line: 7, read: "合成錠D5mg", master: "合成錠D5mg", code_type: "none", code: "", basis: "name"}];
    const form = h.run("rxForm")(1, item.record, () => {});
    const grid = form.grid, read = h.run("rxReadNotes")(form, item);
    const sent = () => JSON.stringify([read.request().row_ids, read.request().excluded]);
    const shown = () => new Map(read.review({}));
    const [a, b, omitted, unknown, material, byCode, byName] = grid.rows();
    assert.match(content(b.querySelector(".rx-c-name")), /読取 合成錠Bの別名/);
    assert.match(content(omitted.querySelector(".rx-c-name")), /コードに薬名の記載がありません/);
    assert.match(content(unknown.querySelector(".rx-c-name")), /読取 コード 612170709（薬名の記載なし）/);
    assert.match(content(material.querySelector(".rx-c-name")), /読取 コード 710010001（薬名の記載なし）/);
    assert.match(content(material.querySelector(".rx-c-qty")), /用量の記載がありません/);
    assert.match(content(byCode.querySelector(".rx-c-name")), /読取 合成錠C5mg（コードが一致した薬）/);
    assert.match(content(byName.querySelector(".rx-c-name")), /読取 合成錠D5mg（名前が一致した薬）/);
    assert.equal(shown().get("読み取った名前と違う薬"), "合成錠Bの別名 → 合成錠B");
    h.type(form, "手動選択錠", unknown.inputs.drug_name);
    h.type(form, "手動材料", material.inputs.drug_name);
    assert.equal(shown().get("読み取った名前と違う薬"), "合成錠Bの別名 → 合成錠B");
    grid.insertRow(grid.rpOf(a), a, null, rxElectronicLine("合成錠C", {drug_code: "690000004"}));
    grid.moveRow(a, null);
    assert.equal(sent(), "[[null,2,3,4,5,6,7,1],[]]");
    grid.removeRow(b);
    assert.equal(sent(), "[[null,3,4,5,6,7,1],[2]]");
    assert.equal(shown().get("外した薬"), "合成錠Bの別名");
    grid.undo();
    assert.equal(sent(), "[[null,2,3,4,5,6,7,1],[]]");
    assert.ok(!shown().has("外した薬"));
    h.type(form, "選び直した錠", a.inputs.drug_name);
    assert.match(shown().get("読み取った名前と違う薬"), /合成錠 → 選び直した錠/);
  } finally {h.restore();}
}

async function checkReadRequiredRows() {
  const h = rxWorkspaceHarness(), area = document.createElement("div");
  try {
    const item = draft("bare");
    item.checks.push({kind: "creator_unavailable"}, {kind: "not_transcribed", record: "391", count: 2, read: "転記禁止"},
      {kind: "not_transcribed", record: "601", count: 1, read: "転記禁止"});
    h.run("rxReadQueue")(area, [item], () => assert.fail("not saved"), () => true, 1);
    await enterBook(h, area);
    const form = area.querySelector("form"), grid = form.grid;
    const notes = content(form.querySelector(".rx-read-notices"));
    assert.match(notes, /転記していない項目.*用法注意 2件、患者などの記入 1件/);
    assert.match(notes, /作成者の欄がない旧形式/);
    assert.doesNotMatch(notes, /転記禁止/);
    const [original] = grid.rows();
    grid.insertRow(grid.rpOf(original), original, null, rxElectronicLine("追加錠"));
    for (const field of [...Object.values(original.inputs), ...Object.values(original.more)]) field.value = "";
    const problems = () => Array.from(h.run("rxProblems")(form), problem => problem.text).join(" ");
    assert.match(problems(), /この薬剤を外す/);
    grid.removeRow(original);
    assert.match(problems(), /読み取った薬をすべて外しています/);
    await submit(form);
    assert.equal(h.reviews.length, 0);
    assert.equal(h.created().length, 0);
    grid.undo();
    assert.equal(form.readOriginal(original), true);
    assert.doesNotMatch(problems(), /すべて外しています/);
  } finally {h.restore();}
}

async function medicationReadConflict() {
  for (const saving of [false, true]) {
    const h = rxWorkspaceHarness(), area = document.createElement("div");
    const crypto = sandbox.crypto;
    document.body.append(area);
    try {
      sandbox.crypto = {randomUUID: () => "00000000-0000-4000-8000-000000000001"};
      const old = rxPreviousRecord({version: 1, lines: [rxElectronicLine("合成旧薬")], rp_numbers: [1], prep_groups: [], mixes: []});
      const ref = version => JSON.stringify({prescription_id: old.prescription_id, version, position: 1});
      h.answers["hc/pharmacy/prescriptions"] = () => ({items: [structuredClone(old)], more: false, previous: []});
      h.run("rxReadQueue")(area, [draft(), draft("two")], () => assert.fail("other draft remains"), () => true, 1);
      await enterBook(h, area);
      const form = area.querySelector("form"), med = form.grid.medication;
      form.querySelector(".rx-read-switch").click();
      area.querySelectorAll(".rx-read-select")[1].click();
      await settle();
      const other = area.querySelectorAll("form").find(node => node !== form);
      const parked = other.querySelector('[name="issued_on"]');
      h.type(other, "2026-12-18", parked);
      other.querySelector(".rx-read-switch").click();
      area.querySelector(".rx-read-select").click();
      await settle();
      const set = (key, value) => {
        const input = med.panel.querySelector('[name="med_' + key + '"]');
        input.value = value;
        input.onchange?.();
      };
      button(form, "中止・休止を指定").click();
      await button(form, "履歴から選ぶ").onclick();
      set("previous", ref(1));
      set("relation", "hold");
      set("evidence", "prescription");
      set("pending_reason", "relation");
      set("starts_on", "2026-12-19");
      button(form, "変更を反映").click();
      old.version = 2;
      const conflict = {ok: false, status: 409, data: {error: "version_conflict", fields: ["medication_changes.1.previous"]}};
      h.writes["pharmacy/prescription.preview"] = body => !saving && body.values.medication_changes[0].previous.version === 1 ?
        conflict : rxChecked(body, {medication_changes: body.values.medication_changes});
      h.writes["pharmacy/prescription.create"] = ({values}) => values.medication_changes[0].previous.version === 1 ?
        {...conflict, data: {...conflict.data, request_key_unused: true}} : saved(values);
      if (saving) await submit(form);
      else h.flush();
      await settle();
      assert.equal(h.created().length, Number(saving));
      assert.match(content(form.querySelector(".rx-next")), /旧指示.*選び直し/);
      assert.doesNotMatch(content(form), /撮り直し/);
      assert.equal(button(form, "登録前に確認").disabled, false);
      assert.equal(med.collect().medication_changes[0].previous.version, 1, "never advance the reference automatically");
      form.querySelector(".rx-read-switch").click();
      assert.equal(area.querySelectorAll(".rx-read-select").length, 2);
      area.querySelector(".rx-read-select").click();
      med.targets()[0].click();
      await button(form, "履歴から選ぶ").onclick();
      set("previous", ref(2));
      button(form, "変更を反映").click();
      await submit(form);
      await settle();
      assert.equal(h.created().length, Number(saving) + 1, content(form.querySelector(".rx-next")));
      const sent = h.created().at(-1)[1];
      assert.equal(sent.read.id, "one");
      assert.equal(sent.values.medication_changes[0].previous.version, 2);
      assert.equal(sent.values.issued_on, "2026-12-19");
      assert.equal(area.querySelectorAll(".rx-read-select").length, 1);
      area.querySelector(".rx-read-select").click();
      assert.equal(area.querySelector("form"), other);
      assert.equal(parked.value, "2026-12-18");
      assert.equal(other.grid.medication.collect().medication_changes, undefined);
    } finally {
      if (crypto === undefined) delete sandbox.crypto; else sandbox.crypto = crypto;
      area.remove();
      h.restore();
    }
  }
}

async function scanConditionsStillBlockQueue() {
  for (const fields of [[], ["expected_patient_version"], ["medication_changes.1.previous", "expected_patient_version"]]) {
    const h = rxWorkspaceHarness(), area = document.createElement("div");
    try {
      h.run("rxReadQueue")(area, [draft(), draft("two")], () => assert.fail("not saved"), () => true, 1);
      await enterBook(h, area);
      h.writes["pharmacy/prescription.preview"] = () => ({ok: false, status: 409, data: {error: "version_conflict", fields}});
      h.flush();
      await settle();
      const form = area.querySelector("form");
      assert.match(content(form), /撮り直し/);
      assert.equal(button(form, "登録前に確認").disabled, true);
      form.querySelector(".rx-read-switch").click();
      assert.equal(area.querySelectorAll(".rx-read-select").length, 0);
      assert.equal(area.querySelectorAll(".rx-read-discard").length, 2);
    } finally {h.restore();}
  }
}

async function checkReadFailure() {
  const h = rxWorkspaceHarness(), area = document.createElement("div");
  try {
    for (const [error, pattern, stopped] of [["read_rows", /外した行を確認/, false],
      ["version_conflict", /患者情報か設定が変わりました.*撮り直し/, true], ["scan_expired", /期限が切れました.*撮り直し/, true],
      ["read_registered", /このコードの処方は登録済み/, true], ["scan_unavailable", /事業所の設定を確認/, true]]) {
      h.run("rxReadQueue")(area, [draft()], () => assert.fail("not registered"), () => true, 1);
      await enterBook(h, area);
      const form = area.querySelector("form");
      h.writes["pharmacy/prescription.preview"] = () => ({ok: false, data: {error}});
      await submit(form);
      assert.match(content(form), pattern, error);
      assert.equal(button(form, "登録前に確認").disabled, stopped, error);
    }
    assert.equal(h.created().length, 0);
  } finally {h.restore();}
}

async function checkReadMappings() {
  const h = rxWorkspaceHarness();
  try {
    const item = {mapping_id: 1, version: 3, source_text: "合成の用法", usage_name: RX_TEST_AM.name, current: true};
    h.answers["hc/pharmacy/read-mappings"] = {items: [item]};
    // The settings page takes its pharmacy cards from the module; the mappings need the switch and the whole office.
    const cards = (enabled, officeWide) => {
      h.run("hc").officeWide = officeWide;
      return h.run("hc.modules.pharmacy").officeSettings({"pharmacy.read.enabled": {value: enabled}}, () => true)
        .map(node => content(node));
    };
    const wide = h.run("hc").officeWide;
    for (const [enabled, office, count] of [[true, true, 2], [false, true, 1], [true, false, 1]]) {
      const shown = cards(enabled, office);
      assert.equal(shown.length, count);
      assert.match(shown[0], /報告の点検表/);
      if (count === 2) assert.match(shown[1], /用法の対応/);
    }
    h.run("hc").officeWide = wide;
    const card = h.run("rxReadMappings")(() => true);
    await button(card, "一覧を開く").onclick();
    assert.match(content(card), /合成の用法/);
    h.review(() => false);
    await button(card, "外す").onclick();
    assert.equal(h.posts.length, 0);
    h.review(() => true);
    h.writes["pharmacy/read-mapping.remove"] = body => {
      assert.equal(body.id, 1);
      assert.equal(body.expected_version, 3);
      item.removed_at = 1000;
      return {ok: true, data: {record: item}};
    };
    await button(card, "外す").onclick();
    await settle();
    assert.equal(h.posts.length, 1);
    assert.doesNotMatch(content(card), /合成の用法/);
  } finally {h.restore();}
}

async function checkPaperCrush() {
  const h = rxWorkspaceHarness({readBasis: "rx_51"}), area = document.createElement("div");
  try {
    const item = draft("paper-crush");
    Object.assign(item, {source_kind: "rx", source_version: "11", date_basis: "issued", dispensed_on: null});
    item.record.issued_on = "2026-12-20";
    item.record.prep_groups = ["one_pack", "crush"].map((kind, i) =>
      ({group_no: i + 1, kind, label: "", timings: [], note: "", positions: [1]}));
    const crush = {kind: "processing", status: "confirmed", origin: {kind: "manual"},
      value: {method: "crush", confirmation: {status: "unconfirmed"}}};
    item.record.instruction_drafts = [
      {...crush, targets: [{scope: "rp", number: 1}]}, {...crush, targets: [{scope: "line", number: 1}]},
      {kind: "processing", status: "unknown", targets: [{scope: "prescription"}]},
      {kind: "packing", status: "confirmed", targets: [{scope: "line", number: 1}], value: {method: "one_pack"}},
    ];
    item.checks = [{kind: "instruction", line: 1, read: "粉砕"}];
    const original = JSON.stringify(item.record);
    h.run("rxReadQueue")(area, [item], () => {}, () => true, 1);
    await settle();
    const form = area.querySelector("form");
    assert.equal(content(form.querySelector(".rx-ix-chip")), "追加指示1　粉砕・薬剤師未確認　1薬　1行目");
    assert.match(content(form.grid.rows()[0].querySelector(".rx-c-name")), /読取 粉砕/);
    h.writes["pharmacy/prescription.create"] = ({values}) => saved(values, {dispensed_on: null,
      issued_on_basis: "rx_51", read_source_kind: "rx", read_source_version: "11"});
    await submit(form);
    await settle();
    const expected = [{...crush, targets: [{scope: "group", number: 2}]}];
    assert.equal(h.created().length, 1);
    assert.deepEqual(h.created()[0][1].values.instructions, expected);
    assert.deepEqual(h.posts.find(([p]) => p.endsWith("prescription.preview"))[1].values.instructions, expected);
    assert.equal(JSON.stringify(item.record), original);
    const book = draft("book");
    book.record.instruction_drafts = item.record.instruction_drafts;
    book.record.prep_groups = item.record.prep_groups;
    const probe = h.run("rxForm")(1, book.record, () => {}, {read: book});
    assert.equal(probe.grid.collectInstructions().length, 0);
    const unresolved = {...item, record: {...item.record, instruction_drafts: [item.record.instruction_drafts[2]]}};
    const pending = h.run("rxForm")(1, unresolved.record, () => {}, {read: unresolved});
    assert.equal(pending.grid.collectInstructions().length, 0);
  } finally {h.restore();}
}

// 処方せんQR（#1424）: 交付日はコードの値で、調剤日は無い。調剤グループの初期値は入力欄に入り、
// 薬名の違い・総量の式・指示は、読んだ文字のまま入力欄のそばに出る。
async function checkPrescriptionCode() {
  const h = rxWorkspaceHarness({readBasis: "rx_51"}), area = document.createElement("div");
  try {
    const item = draft("rx");
    Object.assign(item, {source_kind: "rx", source_version: "11", date_basis: "issued", dispensed_on: null});
    item.record.issued_on = "2026-12-20";
    item.record.prep_groups = [{group_no: 1, kind: "one_pack", label: "", timings: [], note: "", positions: [1]}];
    item.checks = [{kind: "usage", rp: 1, read: RX_TEST_AM.name, source: "name", per_day: 1},
      {kind: "drug_name", line: 1, read: "合成錠B", master: "合成錠"}, {kind: "amount", line: 1, read: "1錠 × 7 ＝ 7錠"},
      {kind: "same_paper", count: 2}, {kind: "instruction", read: "分割の指示"}, {kind: "instruction", line: 1, read: "一包化"}];
    let closed = false;
    h.run("rxReadQueue")(area, [item], () => {closed = true;}, () => true, 1);
    await settle();
    const form = area.querySelector("form"), row = form.grid.rows()[0];
    assert.equal(form.querySelector(".rx-origin-note").textContent, "処方せんQR");
    assert.doesNotMatch(content(form), /調剤日を入れています/);
    assert.doesNotMatch(content(usageOf(form)), /読取/);
    assert.match(content(row.querySelector(".rx-c-name")), /読取 合成錠B[\s\S]*読取 一包化/);
    assert.match(content(row.querySelector(".rx-c-qty")), /読取 1錠 × 7 ＝ 7錠/);
    assert.match(content(form.querySelector(".rx-read-notices")), /2枚の写真をつないで読みました[\s\S]*処方全体の指示　分割の指示/);
    assert.equal(JSON.stringify(form.grid.collect().prep_groups.map(group => [group.kind, group.positions])), '[["one_pack",[1]]]');
    // 不明な剤形は読んだ剤形名を出し、名前が無ければ分からない旨を出す。
    for (const [check, pattern] of [[{kind: "form", rp: 1, read: "", name: "貼付"}, /読取 貼付/],
      [{kind: "form", rp: 1, read: ""}, /剤形の記載が分かりません/]]) {
      const unknownForm = draft("rx-form");
      unknownForm.checks = [check];
      const probe = h.run("rxForm")(1, unknownForm.record, () => {});
      h.run("rxReadNotes")(probe, unknownForm);
      assert.match(content(usageOf(probe)), pattern);
    }
    h.writes["pharmacy/prescription.create"] = ({values}) => saved(values, {dispensed_on: null,
      issued_on_basis: "rx_51", read_source_kind: "rx", read_source_version: "11"});
    await submit(form);
    await settle();
    const shown = new Map(h.reviews[0].fields);
    assert.ok(!shown.has("調剤日"));
    assert.equal(shown.get("読み取った名前と違う薬"), "合成錠B → 合成錠");
    assert.equal(h.created().length, 1);
    assert.deepEqual(h.created()[0][1].read, {id: "rx", row_ids: [1], excluded: []});
    assert.match(content(form), /処方せんQRから登録済み/);
    assert.ok(closed);
  } finally {h.restore();}
}

// 211 converts the recorded 201 amount once. It never changes what the editor submits.
async function checkPaperQuantityEquivalent() {
  const h = rxWorkspaceHarness({readBasis: "rx_51"}), area = document.createElement("div");
  try {
    const item = draft("rx-211");
    Object.assign(item, {source_kind: "rx", source_version: "11", date_basis: "issued", dispensed_on: null, checks: []});
    const line = rxElectronicLine("合成点眼液", {form: "3", amount: "3", unit: "容器", drug_code: "690000010",
      selection_digest: "d".repeat(64)});
    Object.assign(line.dosage, {conversion: "250", standard_unit: "mL"});
    Object.assign(item.record, {issued_on: "2026-12-20", lines: [line], product_units: {"1": "mL"},
      direction_masters: {[RX_TEST_SKIN.code]: RX_TEST_SKIN}});
    h.run("rxReadQueue")(area, [item], () => {}, () => true, 1);
    await settle();
    const form = area.querySelector("form"), row = form.grid.rows()[0];
    const summary = row.querySelector(".rx-amount-summary");
    assert.ok(row.inputs.amount.getAttribute("aria-describedby").split(" ").includes(summary.id));
    assert.match(content(summary), /換算 1容器＝250mL.*薬価単位 750mL相当/);
    const type = (field, text) => h.type(form, text, field);
    type(row.inputs.drug_name, "合成別製剤");
    assert.doesNotMatch(content(summary), /相当/);
    button(row, "元の薬に戻す").onclick();
    assert.match(content(summary), /750mL相当/);
    type(row.inputs.amount, "0.000001");
    assert.doesNotMatch(content(summary), /相当/);
    type(row.inputs.amount, "6");
    assert.match(content(summary), /薬価単位 1500mL相当/);
    type(row.inputs.amount, "3");
    type(row.more.conversion, "0.666666");
    assert.match(content(summary), /登録時 0\.66667mL.*薬価単位 2\.00001mL相当/);
    type(row.more.conversion, "250");
    type(row.more.standard_unit, "g");
    assert.doesNotMatch(content(summary), /相当/);
    type(row.more.standard_unit, "mL");
    type(row.inputs.potency, "2");
    assert.doesNotMatch(content(summary), /相当/);
    type(row.inputs.potency, "1");

    // The preview carries unverified row numbers outside the three-layer comparison.
    const registered = {present: true, source_kind: "rx", lines: [{drug_name: line.drug_name, ...line.dosage}]};
    let unverified = [1];
    h.writes["pharmacy/prescription.preview"] = body => {
      const reply = rxChecked(body, {three_layer: {layers: {registered}}, unverified_products: unverified});
      reply.data.header.issued_on_basis = "rx_51";
      return reply;
    };
    h.review(() => false);
    await submit(form);
    const unconfirmed = h.reviews[0].controls.map(content).join("\n");
    assert.match(unconfirmed, /薬品未照合/);
    assert.doesNotMatch(unconfirmed, /相当/);
    unverified = [];
    h.review(options => options.collect ? options.collect() : true);
    const result = {dispensed_on: null, issued_on_basis: "rx_51", read_source_kind: "rx", read_source_version: "11"};
    h.writes["pharmacy/prescription.create"] = ({values}) => saved(values, result);
    await submit(form);
    await settle();
    const shown = /全量 3容器.*換算 1容器＝250mL.*薬価単位 750mL相当/s;
    const confirmed = h.reviews[1].controls.map(content).join("\n");
    assert.match(confirmed, shown);
    assert.equal(confirmed.match(/750mL相当/g).length, 2);
    const [[, {values}]] = h.created();
    assert.deepEqual(values.lines[0].dosage, line.dosage);
    const history = h.run("rxReadView")(saved(values, result).data.record);
    assert.match(content(history), shown);
    assert.doesNotMatch(content(history), /750容器/);

    const table = (fields, prep = {}, format = "") => content(h.run("rxTable")(
      [{...line, dosage: {...line.dosage, ...fields}}], prep, format));
    assert.match(table({amount: "0.00001", conversion: "0.00001"}), /薬価単位 0\.0000000001mL相当/);
    assert.match(table({amount: "999999.99999", conversion: "999999.99999"}), /薬価単位 999999999980\.0000000001mL相当/);
    const enzyme = rxElectronicLine("合成酵素顆粒", {drug_code: "610444134", unit: "g", days: 7});
    Object.assign(enzyme.dosage, {conversion: "2", standard_unit: "20000単位"});
    assert.match(content(h.run("rxTable")([enzyme])), /1日量 1g.*薬価単位 2 20000単位相当.*7日分/s);
    const prn = rxElectronicLine("合成頓用薬", {form: "2", amount: "3", unit: "包", times: 5, total_quantity: 15, total_unit: "包"});
    Object.assign(prn.dosage, {conversion: "0.5", standard_unit: "g"});
    assert.match(content(h.run("rxTable")([prn])), /1回量 3包.*薬価単位 1\.5g相当.*総量 15包.*5回分/s);
    for (const invalid of [{unit: ""}, {unit: "ｍＬ"}, {standard_unit: ""}, {amount: "1/2"}, {amount: "1.234567"},
      {amount: "0"}, {conversion: ""}, {conversion: "-1"}, {conversion: "0"}, {conversion: "1000000"}]) {
      assert.doesNotMatch(table(invalid), /相当/);
    }
    assert.doesNotMatch(table({}, {read_source_kind: "techo"}), /相当/);
    assert.doesNotMatch(table({}, {product_units: {"1": "g"}}), /相当/);
    assert.doesNotMatch(table({}, {unverified_products: [1]}), /相当/);
    assert.doesNotMatch(table({}, {}, "full"), /相当/);

    const layer = fields => ({present: true, lines: [{...line.dosage, drug_name: line.drug_name, ...fields}]});
    const comparison = h.run("rxThreeLayerView")({layers: {paper_origin: layer({standard_unit: ""}),
      registered: layer({amount: "6", split_current: 2, split_total: 6, days: 7}), dispensed: layer({})}});
    const panel = key => content(comparison.querySelector('[data-layer="' + key + '"]'));
    assert.match(panel("paper_origin"), /3容器.*単位変換係数 250/);
    assert.doesNotMatch(panel("paper_origin"), /mL|相当/);
    assert.match(panel("registered"), /6容器.*薬価単位 1500mL相当.*7日分.*分割 今回2／総数6/);
    assert.doesNotMatch(panel("dispensed"), /換算|相当/);
  } finally {h.restore();}
}

async function checkJoinedQuantityEquivalent() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const line = rxElectronicLine("合成点眼液", {form: "3", amount: "3", unit: "容器"});
    Object.assign(line.dosage, {conversion: "250", standard_unit: "mL"});
    const book = {position: 1, drug_name: line.drug_name, amount: "3", unit: "容器", quantity: 1, quantity_unit: "調剤"};
    const registered = {present: true, lines: [{drug_name: line.drug_name, ...line.dosage}]};
    for (const unverified_products of [[1], []]) {
      const data = {lines: [line], unverified_products, three_layer: {layers: {registered, dispensed: {present: true, lines: [book]}}},
        dispensing_link: {source: {lines: [book]}, pairs: [{source_position: 1, prescription_position: 1}], comparisons: []}};
      const periods = {period_origins: [{origin: "unknown_draft"}], period_context: {generation: 1, auto_used: false}};
      const {periods: period} = h.run("rxRegistrationReview")(1, {digest: null}, () => true,
        {submission: {input: data, periods}, pharmacist: true});
      const {digest, period_review} = rxChecked({values: data, ...periods}).data;
      const chosen = {...data, digest, period_review};
      const joined = h.run("rxJoinedDecision")(1, data, {read_id: "book"}, null, period, () => true, async () => chosen, h.run("rxEqual"));
      const send = document.createElement("button");
      document.body.append(...joined.evidence, send);
      try {
        joined.bind(send);
        await settle();
        const layers = content(joined.evidence.at(-1));
        assert.match(layers, /換算 1容器＝250mL/);
        assert.equal(layers.includes("750mL相当"), unverified_products.length === 0);
      } finally {for (const node of [...joined.evidence, send]) node.remove();}
    }
  } finally {h.restore();}
}

// The paper and handbook readers share this answer key. A repeated medicine in another
// RP is a separate line, even when the product code and name are identical.
async function checkReadOriginLines() {
  const expected = require("../../../fixtures/rx_origin_lines.json");
  const h = rxWorkspaceHarness(), area = document.createElement("div");
  try {
    const item = draft("repeated");
    const productA = {selection_digest: "a".repeat(64)};
    item.record.lines = [
      rxElectronicLine("合成薬A錠５ｍｇ", {...productA, amount: "2", days: 14}),
      rxElectronicLine("合成薬B錠５ｍｇ", {amount: "2", days: 14, drug_code: "690000002", selection_digest: "b".repeat(64)}),
      rxElectronicLine("合成薬A錠５ｍｇ", {...productA, rp_no: 2}),
    ];
    item.record.product_units = {"1": "錠", "2": "錠", "3": "錠"};
    item.checks = [];
    h.run("rxReadQueue")(area, [item], () => {}, () => true, 1);
    await enterBook(h, area);
    const form = area.querySelector("form");
    const compare = lines => assert.deepEqual(Array.from(lines, ({rp_no, drug_name, drug_code, days, dosage}) =>
      ({rp_no, drug_name, drug_code, days, dosage: {amount: dosage.amount, unit: dosage.unit}})), expected.lines);
    compare(form.grid.collect().lines);
    assert.deepEqual(Array.from(h.run("rxProblems")(form), ({prefix, text}) => prefix + text), []);
    h.writes["pharmacy/prescription.create"] = ({values}) => saved(values, {rp_numbers: [1, 2]});
    await submit(form);
    await settle();
    assert.equal(h.reviews.length, 1);
    assert.equal(h.created().length, 1);
    const [, request] = h.created()[0];
    compare(request.values.lines);
    assert.deepEqual(request.read.row_ids, [1, 2, 3]);
    const [first, second, last] = request.values.lines;
    for (const wrong of [[{...first, drug_name: "別規格"}, second, last], [second, first, last], [first, second]]) {
      assert.throws(() => compare(wrong), assert.AssertionError);
    }
  } finally {h.restore();}
}

// R01〜R05・R07: 52期限・62残薬・63分割・64リフィル・211換算・221不均等(補足コード)・241一回量・81曖昧範囲・旧投影競合の理由表示
async function checkPaperReadReasonTextsAndPlacement() {
  const h = rxWorkspaceHarness({readBasis: "rx_51"}), text = h.run("rxReadText");
  try {
    assert.match(text({kind: "expires_on", date: "2026-12-24", read: "2026-12-24"}), /使用期限 2026-12-24/);
    assert.match(text({kind: "refill", count: 3}), /リフィル処方箋（総使用回数 3回）/);
    assert.match(text({kind: "split", total: 3, current: 1}), /分割調剤（3回中 1回目）/);
    assert.match(text({kind: "residual", instruction: "inquiry"}), /疑義照会した上で調剤/);
    assert.match(text({kind: "residual", instruction: "reduce_inform"}), /減量した上で.*情報提供/);
    assert.match(text({kind: "conversion", line: 1, read: "250", reason: "potency_conflict"}), /単位変換係数 250（力価区分と単位が矛盾/);
    assert.match(text({kind: "conversion", line: 1, read: "0", reason: "invalid_conversion"}), /換算係数が不正/);
    assert.match(text({kind: "portions", line: 1, read: "1.5、0.5", portion_codes: ["C1", "C2"]}), /不均等用量 1\.5、0\.5［補足コード C1・C2］/);
    assert.match(text({kind: "portions", line: 1, read: "1.5、1.5", reason: "sum_mismatch"}), /内訳の合計が1日量と一致しません/);
    assert.match(text({kind: "single", line: 1, read: "半錠", reason: "unparsed"}), /1回服用量 半錠（数値として解釈できません）/);
    assert.match(text({kind: "prep", prep_kind: "one_pack", scope: "rx", reason: "ambiguous_scope"}), /備考の一包化指示（複数の内服剤があるため自動設定していません/);
    assert.match(text({kind: "prep", prep_kind: "crush", scope: "rx", reason: "no_oral_rp"}), /備考の粉砕指示（内服剤がないため自動設定していません/);
    assert.match(text({kind: "paper_conflict", reason: "same_scan_legacy_projection", count: 2}), /同じ撮影内に旧方式の照合値が一致する別の処方箋が2件/);
    assert.match(text({kind: "paper_conflict", reason: "legacy_projection_only", own: true, shown: {issued_on: "2026-12-17", prescription_id: 42}}), /処方ID 42/);

    const item = draft("rx-r01-r05");
    Object.assign(item, {source_kind: "rx", source_version: "11", date_basis: "issued", dispensed_on: null});
    item.record.issued_on = "2026-12-17";
    item.checks = [
      {kind: "expires_on", date: "2026-12-24", read: "2026-12-24"},
      {kind: "refill", count: 2},
      {kind: "prep", prep_kind: "one_pack", scope: "rx", reason: "ambiguous_scope"},
      {kind: "conversion", line: 1, read: "250", reason: "no_target"},
      {kind: "portions", line: 1, read: "1.5、0.5", portion_codes: ["C1", "C2"], reason: "sum_mismatch"},
      {kind: "single", line: 1, read: "半錠", reason: "unparsed"},
    ];
    const form = h.run("rxForm")(1, item.record, () => {});
    const notes = h.run("rxReadNotes")(form, item);
    const topText = content(notes.top);
    assert.match(topText, /使用期限 2026-12-24/);
    assert.match(topText, /総使用回数 2回/);
    assert.match(topText, /備考の一包化指示（複数の内服剤があるため自動設定していません/);
    const row = form.grid.rows()[0];
    const qtyText = content(row.querySelector(".rx-c-qty"));
    assert.match(qtyText, /単位変換係数 250（換算先のマスター品目を特定できません）/);
    assert.match(qtyText, /不均等用量 1\.5、0\.5［補足コード C1・C2］（内訳の合計が1日量と一致しません）/);
    assert.match(qtyText, /1回服用量 半錠（数値として解釈できません）/);
    assert.ok(row.more.conversion.getAttribute("aria-describedby"));
    assert.ok(row.more.single.getAttribute("aria-describedby"));
    assert.ok(row.inputs.amount.getAttribute("aria-describedby"));
  } finally {h.restore();}
}

async function checkCorrectedPaperHeaders() {
  const h = rxWorkspaceHarness({pharmacist: true}), host = document.createElement("section");
  document.body.append(host);
  try {
    const original = {issued_on: "2026-11-19", expires_on: "2026-11-22", split: {total: 3, current: 1},
      residual_instruction: "inquiry", refill_count: 3};
    const corrected = {...original, expires_on: "2026-11-29", split: {total: 3, current: 2},
      residual_instruction: "reduce_inform", refill_count: 2};
    const rx = rxPreviousRecord({paper_origin: {...corrected, version: 2, basis: "corrected"}});
    const layer = header => ({present: true, header, lines: [{drug_name: "合成錠", days: 7}]});
    const three_layer = {layers: {paper_origin: layer(original), registered: layer(corrected)}};
    const compare = (view, title) => {
      const paper = content(view.querySelector('[data-layer="paper_origin"]'));
      const registered = content(view.querySelector('[data-layer="registered"]'));
      assert.match(paper, /紙の原指示[\s\S]*使用期限 2026-11-22[\s\S]*3回中1回目/);
      assert.match(paper, /残薬時指示 疑義照会の上調剤.*リフィル 総使用3回/s);
      assert.doesNotMatch(paper, /2026-11-29|2回目|減量後情報提供|総使用2回/);
      assert.match(registered, title);
      assert.match(registered, /使用期限 2026-11-29[\s\S]*3回中2回目/);
      assert.match(registered, /残薬時指示 減量後情報提供.*リフィル 総使用2回/s);
      assert.doesNotMatch(registered, /2026-11-22|1回目|疑義照会|総使用3回/);
    };
    h.answers["hc/pharmacy/prescriptions"] = {items: [{...rx, three_layer}]};
    host.append(h.run("rxReadView")(rx));
    await settle();
    compare(host, /登録処方（確定値）/);
    const form = h.run("rxForm")(1, rx, () => {});
    host.replaceChildren(form);
    await settle();
    h.type(form, "合成訂正", form.querySelector('[name="note"]'));
    h.writes["pharmacy/prescription.preview"] = body => rxChecked(body, {paper_origin: corrected, three_layer});
    h.review(() => false);
    await submit(form);
    compare(h.reviews[0].controls.find(node => node.className === "rx-three-layer"), /登録する処方（確認中）/);
    assert.equal(h.updated().length, 0);
    const incomplete = h.run("rxThreeLayerView")({layers: {paper_origin: layer(original), registered: layer({})}});
    assert.doesNotMatch(content(incomplete.querySelector('[data-layer="registered"]')), /2026-11-22|1回目|残薬時指示|リフィル|undefined/);
    const cleared = h.run("rxThreeLayerView")({layers: {paper_origin: layer(original),
      registered: layer({...corrected, residual_instruction: null, refill_count: null})}});
    assert.match(content(cleared.querySelector('[data-layer="registered"]')), /残薬時指示 登録値なし.*リフィル 登録値なし/s);
  } finally {host.remove(); h.restore();}
}

function checkPaperRows() {
  const h = rxWorkspaceHarness();
  try {
    const first = {drug_name: "合成錠Ａ", portions: ["2", "1"], portion_codes: ["A1", ""]};
    const second = {drug_name: "合成錠Ｂ", portions: ["1", "2"], portion_codes: ["", ""]};
    const paper_origin = {present: true, lines: [first, second, {drug_name: "合成錠Ｃ"}]};
    const registered = {present: true, trace: {row_ids: [2, null, 1], excluded: [3]},
      lines: [{...second, origin_position: 2, drug_name: "合成錠Ｄ"}, {drug_name: "追加薬", origin_position: null},
        {...first, portion_codes: ["", "B2"]}]};
    const view = h.run("rxThreeLayerView")({layers: {paper_origin, registered}});
    const paper = content(view.querySelector('[data-layer="paper_origin"]'));
    const reg = view.querySelector('[data-layer="registered"]');
    assert.match(paper, /原本1行目.*合成錠Ａ.*2（時点コード A1）.*1（時点コード 空欄）/s);
    assert.doesNotMatch(paper, /B2|合成錠Ｄ|追加薬/);
    const rows = reg.querySelectorAll("li");
    assert.match(content(rows[0]), /登録1行目（原本2行目）.*合成錠Ｄ.*1（時点コード 空欄）.*2（時点コード 空欄）/s);
    assert.match(content(rows[1]), /登録2行目（追加）.*追加薬/);
    assert.match(content(rows[2]), /登録3行目（原本1行目）.*2（時点コード 空欄）.*1（時点コード B2）/s);
    assert.match(content(reg), /原本3行目を除外/);
    assert.doesNotMatch(content(reg), /A1|合成錠Ｃ/);
    const old = h.run("rxThreeLayerView")({layers: {paper_origin, registered: {...registered, trace: undefined}}});
    const legacy = old.querySelector('[data-layer="registered"]').querySelectorAll("li");
    assert.match(content(legacy[0]), /原本2行目/);
    assert.doesNotMatch(content(legacy[1]), /原本|（追加）/);
    assert.doesNotMatch(content(legacy[2]), /原本/);
  } finally {h.restore();}
}

function checkInstructionComparison() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const line = {position: 1, drug_name: "合成注射液", amount: "10", unit: "mL"};
    const pair = {prescription_position: 1, source_position: 1};
    const comparisons = [{...pair, fields: {total: {status: "same", prescription: "10", source: "10"}}}];
    const targets = [{scope: "line", number: 1}];
    const item = {kind: "continuous_infusion", status: "different", reason: "concentration_mismatch",
      prescribed: {targets}, dispensed: {targets}, changed_axes: ["concentration"], uncomparable_axes: ["duration"],
      axes: {concentration: {status: "different", reason: "concentration_mismatch"},
        duration: {status: "uncomparable", reason: "different_time_unit"}, route: {status: "same", reason: null}}};
    const result = {status: "different", items: [item], paper_preserved: true, has_unresolved_paper: false};
    const data = {comparisons, pairs: [pair], instruction_comparison: result};
    const differences = h.run("rxDispensingDifferences");
    const check = view => {
      const warning = content(view.querySelector(".rx-reconcile-diffs"));
      assert.match(warning, /追加指示.*持続注射.*処方1行目.*調剤1行目.*濃度 相違（濃度が異なります）/s);
      assert.match(warning, /投与時間 比較不能（時間の単位が異なります）/);
      assert.doesNotMatch(warning, /経路|全量/);
      assert.match(content(view.querySelector("details")), /全量 一致.*経路 一致/s);
      assert.doesNotMatch(content(view), /相違はありません|concentration_mismatch|different_time_unit|内部情報/);
    };
    check(differences({...data, instruction_comparison: {...result, book_supplements: ["内部情報"],
      items: [{...item, prescribed: {targets, value: {note: "内部情報"}}}]}}));
    const link = h.run("rxDispensingLinkReview")(1, {lines: [line], dispensing_link: {...data, source: {lines: [line]}}},
      {read_id: "synthetic"}, () => true);
    check(link.differences);
    const layer = {present: true, lines: [line]};
    const source = {...data, layer, read_source_id: 9, version: 2};
    const only = {kind: "processing", status: "uncomparable", reason: "prescribed_only", prescribed: {targets},
      dispensed: null, axes: {}, changed_axes: [], uncomparable_axes: ["presence"]};
    const history = h.run("rxThreeLayerView")({layers: {registered: layer}, dispensing_sources: [
      source, {...source, read_source_id: 10, instruction_comparison: {status: "uncomparable", items: [only]}}]});
    check(history);
    assert.match(content(history), /資料ID 9.*濃度 相違.*資料ID 10.*加工.*比較不能.*処方にのみ記載/s);
    assert.doesNotMatch(content(history), /解除|中止/);
    const same = {...item, status: "same", reason: null, axes: {route: {status: "same"}}, changed_axes: [], uncomparable_axes: []};
    const render = comparison => content(differences({comparisons, instruction_comparison: comparison}));
    assert.match(render({status: "same", items: [same]}), /相違はありません.*持続注射.*経路 一致/s);
    assert.match(render({status: "same", items: [], has_unresolved_paper: true}), /原本.*未確認/);
    assert.doesNotMatch(render({status: "different", items: []}), /相違はありません/);
    assert.match(render({status: "uncomparable", items: [{...only, reason: "dispensed_only", prescribed: null,
      dispensed: {targets: [{scope: "rp", number: 2}]}}]}), /調剤.*剤2.*手帳にのみ記載/s);
    assert.match(render({status: "uncomparable", items: [{...only, reason: "ambiguous_target_mapping",
      uncomparable_axes: ["targets"]}]}), /対象.*対応.*特定できません/);
    const partial = render({...result, items: [{...item, axes: {concentration: item.axes.concentration}}]});
    assert.match(partial, /投与時間 比較不能（原本を確認してください）/);
    assert.doesNotMatch(partial, /相違はありません|投与時間 比較不能（濃度/);
    assert.match(render(undefined), /相違はありません/);
  } finally {h.restore();}
}

async function checkSavedComparison() {
  const h = rxWorkspaceHarness({pharmacist: true}), oldStyle = sandbox.getComputedStyle;
  try {
    const rx = rxPreviousRecord();
    rx.lines.forEach((line, i) => {line.position = i + 3;});
    rx.lines[0].days = rx.lines[1].days = 21;
    const data = {patient_id: 1, prescription_id: 7, version: 3, positions: [3, 4, 5, 6], revision: "original",
      disabled: false, row_count: 4, unlisted_status: "unfetched", unlisted: [],
      rows: rx.lines.map(l => ({line_no: l.position, drug_name: l.drug_name, summary_status: "changed",
        summary: "日数 原指示28日分→保存版21日分（実績記録なし）", input_path: "sources", not_compared: [],
        return_ref: {prescription_id: 7, version: 3, old_line: l.position},
        evidence: [["original", 28], ["effective", 99, "unconfirmed"], ["saved", 21], ["proposal", 21]].map(
          ([role, value, state]) => ({role, field: "days", value, unit: "日分", state: state || "recorded", flags: []}))})).reverse()};
    const key = "hc/pharmacy/prescriptions";
    let reply = () => data;
    h.answers[key] = q => q.part === "source-comparison" ? reply() : {items: [], previous: []};
    const form = h.run("rxForm")(1, rx, () => {});
    await settle();
    const [row, other] = form.grid.rows();
    const reads = () => h.reads.filter(([path, q]) => path === key && q.part === "source-comparison").map(([, q]) => q);
    assert.equal(reads().length, 0);
    row.openMore();
    await settle();
    assert.deepEqual(reads(), [{part: "source-comparison", patient: 1, id: 7, version: 3}]);
    assert.match(content(row.moreBox), /原指示28日分→保存版21日分（実績記録なし）/);
    const open = button(row.moreBox, "保存版を比較"), comparison = () => form.querySelector(".rx-evidence");
    assert.equal(comparison(), null);
    open.focus();
    await open.onclick();
    assert.deepEqual(reads()[1], {...reads()[0], revision: "original"});
    const panel = comparison();
    assert.equal(row.moreBox.contains(panel), true);
    assert.equal(document.activeElement, button(panel, "薬に戻る"));
    assert.match(content(panel), /原指示.*28日分.*照会後の指示.*未確認.*保存版.*21日分.*交付案.*21日分/s);
    assert.doesNotMatch(content(panel), /交付済み|99日分|調剤実績/);
    assert.equal(panel.querySelectorAll("input").length, 0);
    sandbox.getComputedStyle = () => ({display: "grid"});
    form.grid.savedComparison.place();
    assert.equal(form.querySelector(".rx-comparison").contains(panel), true);
    assert.equal(form.querySelectorAll(".rx-evidence").length, 1);
    sandbox.getComputedStyle = () => ({display: "none"});
    // Hiding the rail at a container breakpoint may blur the focused button before ResizeObserver.
    panel.listeners.focusout({target: document.activeElement, relatedTarget: null});
    document.activeElement = document.body;
    form.grid.savedComparison.place();
    assert.equal(row.moreBox.contains(panel), true);
    assert.equal(document.activeElement, button(panel, "薬に戻る"));
    button(panel, "残薬調整へ").onclick();
    assert.equal(document.activeElement, button(row.moreBox, "残薬調整を確認"));
    assert.equal(comparison(), null);
    const marks = {lines: [1, 2].map(position => ({position, previous_position: position, state: "changed",
      fields: [{key: "daily", label: "1日量", before: "2錠", after: "1錠"}]})), missing: [], groups: [], mixes: []};
    h.writes["pharmacy/prescription.preview"] = sent => rxChecked(sent, {marks, comparison_state: "ok",
      previous: {prescription_id: 5, version: 1, issued_on: "2026-11-01"}});
    h.type(form, "手入力を保持", row.more.comment);
    h.flush();
    await settle();
    const origin = form.grid.rows()[3].inputs.amount;
    origin.focus();
    origin.dispatchEvent(new StubEvent("focusin", {bubbles: true}));
    button(form.querySelector(".rx-tabs").querySelector(".tabs"), "差分・確認").click();
    button(form.querySelector(".rx-outlook"), "用量の変更 2件へ").click();
    assert.equal(document.activeElement, row.inputs.amount);
    await open.onclick();
    button(comparison(), "薬に戻る").onclick();
    button(form.querySelector(".rx-change-tour"), "次へ").click();
    assert.equal(document.activeElement, other.inputs.amount);
    button(form, "元の位置へ").click();
    assert.equal(document.activeElement, origin);
    data.revision = "corrected";
    data.rows.at(-1).evidence.push({role: "actual", field: "days", value: 20, unit: "日分", state: "recorded", flags: []});
    data.rows.at(-1).summary = "日数 原指示28日分→保存版21日分（実績20日分）";
    await open.onclick();
    assert.equal(comparison(), null);
    assert.match(content(row.moreBox), /照合できません/);
    await open.onclick();
    assert.match(content(comparison()), /原指示.*28日分.*保存版.*21日分.*調剤実績.*20日分/s);
    assert.equal(row.more.comment.value, "手入力を保持");
    assert.deepEqual(reads().at(-1), reads()[0]);
    button(comparison(), "薬に戻る").onclick();
    assert.equal(document.activeElement, open);
    let finish;
    reply = () => new Promise(resolve => {finish = resolve;});
    const pending = open.onclick();
    reply = () => data;
    other.openMore();
    await settle();
    await button(other.moreBox, "保存版を比較").onclick();
    finish(data);
    await pending;
    assert.equal(other.moreBox.contains(comparison()), true);
    assert.equal(row.moreBox.contains(comparison()), false);
    form.refreshDispensing();
    assert.equal(comparison(), null);
    for (const change of [{version: 4}, {patient_id: 2}, {prescription_id: 8}, {positions: [4, 3, 5, 6]}, {disabled: true}]) {
      reply = () => ({...data, ...change});
      await open.onclick();
      assert.equal(comparison(), null);
      assert.doesNotMatch(content(row.moreBox), /原指示28日分/);
    }
    reply = () => data;
    await open.onclick();
    assert.ok(comparison());
    form.entryVisibility(true);
    assert.equal(comparison(), null);
    assert.equal(row.more.comment.value, "手入力を保持");
    assert.equal(h.reviews.length, 0);
    assert.equal(h.updated().length, 0);
  } finally {
    if (oldStyle) sandbox.getComputedStyle = oldStyle;
    else delete sandbox.getComputedStyle;
    h.restore();
  }
}

module.exports = [whenPharmacy(collected("1880 保存位置と版を照合し同じ薬の根拠だけを表示", checkSavedComparison)),
  whenPharmacy(collected("1600 checkReadOriginLines", checkReadOriginLines)),
  whenPharmacy(collected("1760 reselect a stale medication in the same scan after preview or save", medicationReadConflict)),
  whenPharmacy(collected("1760 a scan or patient conflict still stops every draft", scanConditionsStillBlockQueue)),
  whenPharmacy(collected("1623 checkPaperQuantityEquivalent", checkPaperQuantityEquivalent)),
  whenPharmacy(collected("1623 checkJoinedQuantityEquivalent", checkJoinedQuantityEquivalent)),
  whenPharmacy(collected("1628 checkPaperRows", checkPaperRows)),
  whenPharmacy(collected("1643 1647 checkInstructionComparison", checkInstructionComparison)),
  whenPharmacy(collected("1626 checkCorrectedPaperHeaders", checkCorrectedPaperHeaders)),
  whenPharmacy(collected("1621 checkPaperReadReasonTextsAndPlacement", checkPaperReadReasonTextsAndPlacement)),
  whenPharmacy(collected("1608 checkParkedHandbookComparison", checkParkedHandbookComparison)),
  whenPharmacy(collected("1608 checkBookCorrectionDates", checkBookCorrectionDates)),
  whenPharmacy(collected("1608 checkHandbookDateChoice", checkHandbookDateChoice)),
  whenPharmacy(collected("1604 checkReadRequiredRows", checkReadRequiredRows)),
  whenPharmacy(collected("1605 checkReadUsageChoice", checkReadUsageChoice)),
  whenPharmacy(collected("1605 checkReadDrugChoice", checkReadDrugChoice)),
  whenPharmacy(collected("1429 checkReadMappings", checkReadMappings)),
  whenPharmacy(collected("1424 checkPrescriptionCode", checkPrescriptionCode)),
  whenPharmacy(collected("1635 1647 checkPaperCrush", checkPaperCrush)),
  whenPharmacy(collected("1429 checkReadRegister", checkReadRegister)),
  whenPharmacy(collected("1429 checkReadFailure", checkReadFailure)),
  whenPharmacy(collected("1429 checkReadRows", checkReadRows))];

module.exports.push(whenPharmacy(collected("1874 continuation late", () => require("../rx_carryover").checkCarryover("late"))));
module.exports.push(whenPharmacy(collected("1874 continuation held", () => require("../rx_carryover").checkCarryover("held"))));
