"use strict";
// Prescription entry (pharmacy): drug search, keys, reception, patient review and copy safety.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {StubEvent, document, sandbox, content, find, findAll, button, settle} = require("../runtime");
const {RX_TEST_AM, rxOfficial, rxElectronicLine, rxFillLine, rxWorkspaceHarness, rxRps, rxPreviousRecord
} = require("../rx_support");
const {collected, whenPharmacy} = require("../registry");

// ---------- #1084 group 2: the rp table, its keys, 前回Do and the usage presets (design v4 4.5), each through collectCheck ----------
// #1084 group 4: the drug candidates come from the ledger-aware drug-search route, adopted first; Enter takes a
// candidate and goes on to the dose, Tab leaves without choosing, and the adopted-drug screen keeps one green button.
async function checkPrescriptionDrugSearch() {
  const run = code => vm.runInContext(code, sandbox);
  if (run("typeof rxLineRow") !== "function") return;
  assert.equal(run("typeof adoptedDrugsPanel"), "function", "the adopted-drug screen is part of the pharmacy scripts");
  const strengths = [{name: "合成A1 5mg", drug_code: "901001002"}, {name: "合成A15mg", drug_code: "901001003"}];
  for (const [query, index] of [["15mg", 1], ["5mg", 0], ["合成Ａ１　５ｍｇ", 0]]) {
    assert.deepEqual(strengths.filter(sandbox.rxAdoptedFilter(query)), [strengths[index]], query);
  }
  const prior = {api: sandbox.api, csrfPost: sandbox.csrfPost, setTimeout: sandbox.setTimeout, clearTimeout: sandbox.clearTimeout,
    Event: sandbox.Event, AbortController: sandbox.AbortController, TextDecoder: sandbox.TextDecoder, TextEncoder: sandbox.TextEncoder};
  const model = run("hc"), modelBefore = {enabled: model.enabled, actor: model.actor, csrf: model.csrf, meta: model.meta};
  const primaries = node => findAll(node, child => child.tagName === "button" && !child.hidden &&
    String(child.className).split(" ").includes("button-primary"));
  try {
    Object.assign(model, {enabled: true, actor: 1, csrf: "synthetic", meta: {qualifications: {}, roles: {}, visit_kinds: {},
      modules: [{name: "pharmacy"}]}});
    sandbox.Event = class {constructor(type, options = {}) {this.type = type; this.bubbles = Boolean(options.bubbles);}};
    sandbox.AbortController = AbortController;
    sandbox.TextDecoder = TextDecoder;
    sandbox.TextEncoder = TextEncoder;
    const timers = new Map();
    let serial = 0;
    sandbox.setTimeout = callback => {timers.set(++serial, callback); return serial;};
    sandbox.clearTimeout = id => {timers.delete(id);};
    // Not awaited: the search it starts waits for the reply the check gives next.
    const fire = () => {const [id, callback] = [...timers.entries()].at(-1); timers.delete(id); callback();};
    const reads = [];
    sandbox.api = async (kind, params) => {
      if (kind === "hc/pharmacy/drug-search") return new Promise(resolve => reads.push([kind, params.q, resolve]));
      throw new Error(kind);
    };
    const type = (input, value) => {input.value = value; input.listeners.input({isComposing: false});};
    let prevented = 0;
    const key = (input, name) => input.listeners.keydown({key: name, preventDefault() {prevented++;}, stopPropagation() {}, isComposing: false});
    const items = [
      {name: "見本錠J 5mg", generic_name: "見本ジピン", code: "6200000J1", code_system: "mhlw_medicine", unit: "錠",
        selection_digest: "a".repeat(64),
        form_code: "1", adopted: true, recent: false, generic: true},
      {name: "見本錠S 5mg", generic_name: "見本エス", code: "6200000S1", code_system: "mhlw_medicine", unit: "錠",
        form_code: "6", adopted: false, recent: true, generic: false},
      {name: "ミホン錠5", generic_name: null, code: "6200000M1", code_system: "mhlw_medicine", unit: "錠",
        form_code: "3", adopted: false, recent: false, generic: null}];

    // ---- 1. The ledger-aware route, never api/drugs; marks, the second line and the count beyond the cut.
    const row = run("rxLineRow")();
    row.dispatchEvent = () => {};
    const name = row.inputs.drug_name, dose = row.inputs.amount;
    name.dispatchEvent = () => {};
    name.listeners.compositionstart();
    type(name, "みほ");
    assert.equal(timers.size, 0, "composition never searches an unfinished name");
    name.value = "見本 5";
    name.listeners.compositionend();
    const scheduled = serial;
    type(name, "見本 5");
    assert.equal(serial, scheduled, "an identical commit event does not postpone search");
    fire();
    type(name, "見本 5");
    assert.equal(timers.size, 0, "the matching in-flight request stays active");
    assert.deepEqual(reads.map(([kind, q]) => [kind, q]), [["hc/pharmacy/drug-search", "見本 5"]]);
    reads[0][2]({status: "active", items, more: 25});
    await settle();
    const choices = row.querySelector(".rx-choices");
    type(name, "見本 5");
    assert.equal(timers.size, 0, "a late IME event does not remove the returned matches");
    assert.equal(choices.children.length, 3, "only the candidates sit in the listbox");
    assert.ok(choices.children.every(option => option.getAttribute("role") === "option"));
    const first = content(choices.children[0]), second = content(choices.children[1]), third = content(choices.children[2]);
    assert.equal(content(choices.children[0].querySelector(".rx-choice-name")).replaceAll("\n", ""), "見本錠J 5mg");
    assert.match(first, /採用/);
    assert.match(first, /後発/);
    assert.match(first, /見本ジピン・内用/);
    assert.match(first, /錠・見本ジピン/);
    assert.match(second, /最近/);
    assert.doesNotMatch(second, /採用|後発/);
    assert.match(second, /見本エス・外用/);
    assert.doesNotMatch(third, /採用|最近|後発/);
    assert.match(third, /ミホン錠5/);
    assert.doesNotMatch(content(choices), /6200000|レセ電/);
    assert.doesNotMatch(third, /内用|外用|注射/, "a form code without a known name shows no form");
    const status = row.querySelector(".rx-code").textContent;
    assert.match(status, /候補3件、採用薬が先頭/);
    assert.match(status, /ほかに 25 件。規格や剤形を足すと絞れます/);

    // ---- 2. Enter takes the active candidate with its code and goes on to the dose.
    key(name, "ArrowDown");
    assert.equal(choices.children[0].getAttribute("aria-selected"), "true");
    key(name, "Enter");
    assert.equal(name.value, "見本錠J 5mg");
    assert.equal(row.dataset.code, "6200000J1");
    assert.equal(row.dataset.system, "mhlw_medicine");
    assert.equal(document.activeElement, dose, "Enter moves on to the dose");
    assert.equal(row.querySelector(".rx-choices").children.length, 0);
    assert.match(content(row.querySelector(".rx-marks")), /採用薬/);
    assert.equal(row.querySelector(".rx-code").textContent, "", "the status does not repeat the badge");
    assert.equal(row.inputs.drug_code.value, items[0].code);
    assert.equal(row.inputs.code_system.value, "mhlw_medicine");
    assert.equal(row.querySelector('[name="drug_code"]'), null, "selecting the medicine leaves no receipt number field");
    assert.equal(row.querySelector('[name="code_system"]'), null);
    assert.doesNotMatch(content(row), /6200000|レセ電/);
    assert.equal(row.inputs.unit.value, "錠");

    assert.equal(sandbox.rxDrugValues(row).selection_digest, items[0].selection_digest);
    assert.equal(row.selectedIngredient, items[0].generic_name);
    assert.doesNotMatch(content(row), /a{64}/);
    const problem = sandbox.rxServerProblem(row, null, "drug_name.selection");
    assert.equal(problem.target, name);
    assert.match(problem.text, /選び直して/);
    // A cancelled IME edit must not detach the confirmed code.
    name.listeners.compositionstart();
    name.value = "見本錠J 5mgあ";
    name.listeners.input({isComposing: true});
    assert.equal(timers.size, 0);
    name.value = items[0].name;
    name.listeners.compositionend();
    assert.equal(row.dataset.code, items[0].code);
    assert.equal(timers.size, 0);
    assert.equal(sandbox.rxDrugValues(row).selection_digest, items[0].selection_digest);
    assert.equal(row.selectedProduct.generic, true);
    assert.equal(row.selectedProduct.form_code, "1");
    const chooseAgain = async candidate => {
      const request = row.reselectDrug();
      reads.at(-1)[2]({status: "active", items: [candidate]});
      await request;
      choices.children[0].onclick();
    };
    // A saved line has its name and dose, but no live master digest.
    for (const revised of [false, true]) {
      const saved = run("rxLineRow")({drug_name: items[0].name, drug_code: items[0].code,
        code_system: items[0].code_system, dosage: {amount: "2", unit: "錠"}});
      const savedName = saved.inputs.drug_name;
      savedName.dispatchEvent = () => {};
      saved.dispatchEvent = () => {};
      key(savedName, "ArrowDown");
      reads.at(-1)[2]({status: "active", items: [{...items[0], name: revised ? "見本錠J 10mg" : items[0].name}]});
      await settle();
      key(savedName, "ArrowDown");
      key(savedName, "Enter");
      assert.equal(document.activeElement, saved.inputs.amount);
      assert.equal(saved.inputs.amount.value, "2");
      assert.equal(Boolean(saved.amountCheck), revised, "a saved dose must be checked after a strength change");
    }
    dose.value = "2";
    await chooseAgain(items[0]);
    assert.ok(!row.amountCheck, "the same master choice leaves its confirmed dose alone");
    await chooseAgain({...items[0], generic_name: "合成変更分", generic: false, selection_digest: "b".repeat(64)});
    assert.equal(row.selectedIngredient, "合成変更分");
    assert.equal(row.selectedProduct.generic, false);
    assert.equal(row.dataset.code, items[0].code);
    assert.equal(row.inputs.unit.value, "錠");
    assert.equal(dose.value, "2");
    assert.ok(row.amountCheck, "a different master identity for the same code requires a dose check");
    row.amountCheck.onclick();
    assert.ok(!row.amountCheck);
    {
      const replace = run("rxLineRow")({drug_name: items[0].name, drug_code: items[0].code,
        code_system: items[0].code_system, dosage: {amount: "2", unit: "錠"}});
      const field = replace.inputs.drug_name;
      replace.dispatchEvent = field.dispatchEvent = () => {};
      type(field, "");
      const confirm = replace.amountCheck;
      assert.ok(confirm && confirm.disabled, "a blank drug cannot be confirmed");
      confirm.onclick();
      type(field, "見本錠S"); fire();
      reads.at(-1)[2]({status: "active", items: [items[1]]});
      await settle();
      key(field, "ArrowDown"); key(field, "Enter");
      assert.equal(replace.inputs.drug_code.value, items[1].code);
      assert.equal(replace.inputs.amount.value, "2");
      assert.equal(replace.amountCheck, confirm, "the new drug still needs review, even with the same unit");
      assert.equal(confirm.disabled, false);
      confirm.onclick();
      assert.equal(replace.amountCheck, null);
    }
    dose.value = "";
    await chooseAgain(items[0]);
    assert.ok(!row.amountCheck, "there is no dose to reconfirm");
    type(name, "見本錠S");
    assert.equal(row.selectedProduct, null);
    assert.equal(sandbox.rxDrugValues(row).selection_digest, undefined);
    assert.equal(row.selectedIngredient, null);
    assert.equal(row.dataset.masterUnit, "", "free input no longer shows the previous product unit");
    assert.equal(row.dataset.code, "");
    fire();
    const beforeEnter = prevented;
    name.focus();
    key(name, "Enter");
    assert.equal(document.activeElement, name, "Enter waits for the result in the drug name field");
    assert.match(row.querySelector(".rx-code").textContent, /検索しています/);
    button(row, "候補にない薬").onclick();
    assert.equal(document.activeElement, row.inputs.code_system);
    assert.equal(prevented, beforeEnter + 1, "a pending search must not submit the prescription");
    const oldReply = reads.at(-1)[2];
    type(name, "ミホン"); fire();
    reads.at(-1)[2]({status: "active", items: [items[2]]});
    await settle();
    choices.children[0].onclick();
    oldReply({status: "active", items: [items[1]]});
    await settle();
    assert.equal(row.dataset.code, items[2].code);
    assert.equal(name.value, items[2].name);
    assert.equal(choices.children.length, 0);
    // ---- 3. Tab leaves without choosing: the typed name stays, no code, the candidates close.
    const other = run("rxLineRow")();
    other.dispatchEvent = () => {};
    const otherName = other.querySelector('[name="drug_name"]');
    otherName.dispatchEvent = () => {};
    type(otherName, "見本");
    fire();
    reads.at(-1)[2]({status: "active", items, more: 0});
    await settle();
    assert.equal(other.querySelector(".rx-choices").children.length, 3);
    assert.doesNotMatch(other.querySelector(".rx-code").textContent, /ほかに/);
    prevented = 0;
    key(otherName, "Tab");
    assert.equal(prevented, 0, "Tab keeps its default move to the next field");
    assert.equal(otherName.value, "見本");
    assert.equal(other.dataset.code, "");
    assert.equal(other.querySelector(".rx-choices").children.length, 0);

    // A delayed or inconsistent response may still have rows. Never use its unit or product.
    for (const status of ["invalid", "unapproved", "unconfigured", undefined]) {
      type(otherName, "利用不可" + status);
      fire();
      reads.at(-1)[2]({status, items, more: 0});
      await settle();
      assert.equal(other.querySelector(".rx-choices").children.length, 0);
      assert.equal(otherName.getAttribute("aria-expanded"), "false");
      assert.equal(other.dataset.code, "");
      assert.equal(other.inputs.unit.value, "");
      assert.match(other.querySelector(".rx-code").textContent, /辞書/);
    }
    // The server also sees a visually identical product beyond the page boundary.
    type(otherName, "規格");
    fire();
    reads.at(-1)[2]({status: "active", items: [{...items[0], ambiguous: true}], more: 1});
    await settle();
    const boundary = other.querySelector(".rx-choices").children[0];
    assert.equal(boundary.disabled, true);
    boundary.onclick();
    key(otherName, "ArrowDown");
    key(otherName, "Enter");
    assert.equal(other.dataset.code, "");
    assert.equal(otherName.value, "規格");

    // Whitespace separates adjacent numbers in a product's strength.
    type(otherName, "合成錠"); fire();
    const distinct = [{...items[0], name: "合成錠１　５mg"}, {...items[0], code: "690000011", name: "合成錠15mg"}];
    reads.at(-1)[2]({status: "active", items: distinct});
    await settle();
    assert.ok(other.querySelector(".rx-choices").children.every(option => !option.disabled));
    key(otherName, "ArrowDown"); key(otherName, "ArrowDown"); key(otherName, "Enter");
    assert.equal(other.inputs.drug_code.value, distinct[1].code);

    // Keep the code for matching, never put it in the candidate, the restored entry or the confirmation.
    type(otherName, "同名");
    fire();
    const duplicate = {...items[0], code: "690000010", adopted: false, recent: true};
    reads.at(-1)[2]({status: "active", items: [items[0], duplicate, items[1]]});
    await settle();
    const alternatives = other.querySelector(".rx-choices");
    assert.equal(alternatives.children[0].disabled, true);
    alternatives.children[0].onclick();
    assert.equal(other.dataset.code, "");
    key(otherName, "ArrowDown");
    assert.equal(alternatives.children[2].getAttribute("aria-selected"), "true");
    key(otherName, "Enter");
    assert.equal(other.dataset.code, items[1].code);
    key(otherName, "ArrowDown");
    assert.equal(reads.at(-1)[1], items[1].name);
    key(otherName, "Enter");
    assert.equal(other.querySelector('[name="drug_code"]'), null, "waiting for a search must not expose the stored number");
    reads.at(-1)[2]({status: "active", items});
    await settle();
    assert.equal(other.dataset.code, items[1].code);
    assert.equal(other.querySelector(".rx-choices").children.length, items.length);
    key(otherName, "Escape");
    assert.equal(other.querySelector(".rx-choices").children.length, 0);
    for (const system of ["mhlw_medicine", "mhlw_material"]) {
      const source = rxElectronicLine("合成薬", {code_system: system, drug_code: "690000001"});
      const restored = run("rxLineRow")(source);
      assert.equal(restored.querySelector('[name="drug_code"]'), null);
      assert.equal(restored.querySelector('[name="code_system"]'), null);
      assert.doesNotMatch(content(restored), /690000001|レセ電/);
      assert.equal(run("rxDrugValues")(restored).drug_code, source.drug_code);
      assert.equal(run("rxDrugValues")(restored).code_system, system);
    }

    // ---- 4. The adopted-drug screen: one green button, removed rows on request, drugs gone from the master marked.
    const listing = {items: [
      {adopted_id: 1, code_system: "mhlw_medicine", drug_code: "6200000J1", name: "見本錠J 5mg", generic_name: "見本ジピン",
        form_code: "1", generic: true, in_master: true, adopted_at: 1796000000, adopted_by: 2, adopted_by_name: "合成 五月",
        removed_at: null, removed_by: null, version: 1},
      {adopted_id: 2, code_system: "mhlw_medicine", drug_code: "6200000Q1", name: "見本錠Q 10mg", generic_name: null,
        form_code: "1", generic: null, in_master: false, adopted_at: 1796000000, adopted_by: 2, adopted_by_name: "合成 五月",
        removed_at: null, removed_by: null, version: 1},
      {adopted_id: 3, code_system: "mhlw_medicine", drug_code: "6200000L1", name: "見本軟膏L 0.1%", unit: "g", generic_name: null,
        form_code: "6", generic: null, in_master: true, adopted_at: 1796000000, adopted_by: 2, adopted_by_name: "合成 五月",
        removed_at: 1796100000, removed_by: 2, version: 2},
      {adopted_id: 4, code_system: "mhlw_medicine", drug_code: "6200000G1", name: "見本錠G 1mg", generic_name: null,
        form_code: "1", generic: null, in_master: false, adopted_at: 1796000000, adopted_by: 2, adopted_by_name: "合成 五月",
        removed_at: 1796100000, removed_by: 2, version: 2}],
      catalog: {status: "active", as_of: "2026-12-03", search_file: "stale", sha256: "a".repeat(64)}};
    const sameName = ["10mL1瓶", "20mL1瓶", "110mL1瓶"].map((unit, index) =>
      ({...listing.items[0], adopted_id: 5 + index, drug_code: index === 2 ? "900000010" : "90000000" + index, name: "見本液", unit}));
    listing.items.push(...sameName);
    const twins = [{...items[1], code_system: undefined, code: "900001001"},
      {...items[1], code_system: undefined, code: "900001002", recent: false}];
    const panelReads = [];
    let searchFails = true, saved = false;
    sandbox.api = async (kind, params) => {
      if (kind === "hc/pharmacy/drug-search") {
        if (searchFails) throw new Error("offline");
        if (params.q === "境界") return {items: [{...twins[0], ambiguous: true}], more: 1, status: "active", catalog_sha256: "b".repeat(64)};
        if (params.q === "同名") return {items: [...twins, {...twins[0], code: "900001003", form_code: "4"},
          {...twins[0], code: "900001004", generic_name: "別成分"}], status: "active", catalog_sha256: "b".repeat(64)};
        return {items: [{...items[1], adopted: saved}], status: "active", catalog_sha256: "b".repeat(64)};
      }
      panelReads.push(kind);
      if (kind === "hc/pharmacy/adopted-drugs") return listing;
      throw new Error(kind);
    };
    const posts = [];
    let answer = () => ({ok: true, data: {record: {added: 1, readopted: 0, unchanged: 0}}});
    sandbox.csrfPost = async (path, body) => {posts.push([path, JSON.parse(JSON.stringify(body))]); return answer(path, body);};
    const before = document.activeElement;
    try {
      const fromSearch = async (id, typing = false) => {
        document.body.focus();
        const target = run("searchListTarget")("adopted", id);
        const opened = run("adoptedDrugsPanel")(() => true, async () => listing, target);
        if (typing) opened.querySelector('[name="adopted_query"]').focus();
        await settle();
        return opened;
      };
      const selected = await fromSearch(6);
      const hits = panel => panel.querySelectorAll("tr").filter(row => row.classList.contains("register-search-hit"));
      const active = hits(selected)[0];
      assert.ok(active && document.activeElement === active);
      assert.match(content(active), /検索した採用薬[\s\S]*見本液（20mL1瓶）/);
      assert.equal(hits(selected).length, 1);
      assert.match(content(await fromSearch(3)), /検索した採用薬を現在の一覧で確認できませんでした/);
      const busy = await fromSearch(6, true);
      assert.equal(hits(busy).length, 0);
      assert.equal(document.activeElement, busy.querySelector('[name="adopted_query"]'));
      assert.deepEqual(posts, []);
    } finally {document.activeElement = before;}
    const panel = run("adoptedDrugsPanel")(() => true);
    await settle();
    assert.deepEqual(panelReads, ["hc/pharmacy/adopted-drugs"]);
    const query = panel.querySelector('[name="adopted_query"]');
    const filtered = value => {
      type(query, value);
      if (timers.size) fire();
      return content(panel.querySelector(".rx-adopted-list"));
    };
    const foundUnit = filtered("見本液　１０．０ｍＬ");
    assert.match(foundUnit, /見本液（10mL1瓶）/);
    assert.doesNotMatch(foundUnit, /20mL1瓶|110mL1瓶/);
    assert.doesNotMatch(filtered("見本液 10"), /110mL1瓶/, "a short number cannot match a code");
    assert.match(filtered("00000001"), /見本液（20mL1瓶）/, "codes still support substring filtering");
    assert.doesNotMatch(content(panel), /900000001|6200000J1/);
    filtered("見本液");
    const removeButtons = () => findAll(panel.querySelector(".rx-adopted-list"), node =>
      node.tagName === "button" && node.textContent === "外す");
    assert.equal(removeButtons().length, 3);
    assert.ok(removeButtons().every(node => !node.disabled), "distinct strengths remain selectable");
    listing.items.push({...sameName[0], adopted_id: 8, drug_code: "900000099"});
    assert.match(filtered("10mL1瓶"), /同名の薬/);
    assert.equal(removeButtons().length, 2);
    assert.ok(removeButtons().every(node => node.disabled), "identical rows block removal until narrowed");
    assert.doesNotMatch(filtered("900000099"), /900000099|同名の薬/);
    assert.equal(removeButtons().length, 1);
    assert.ok(!removeButtons()[0].disabled);
    listing.items.splice(-sameName.length - 1);
    filtered("");
    let text = content(panel);
    assert.match(text, /見本錠J 5mg/);
    assert.doesNotMatch(text, /6200000[JQ]1/);
    assert.equal(panel.querySelector(".rx-adopted-rows").querySelectorAll("th").length, 5);
    assert.match(text, /マスターから消えた/);
    assert.doesNotMatch(text, /見本軟膏L/, "removed drugs stay hidden until asked for");
    assert.match(text, /2026\/12\/03 版/);
    assert.match(text, /作り直し/);
    assert.deepEqual(primaries(panel).map(node => node.textContent), ["＋ 薬を採用する"]);
    const include = find(panel, node => node.tagName === "input" && node.name === "include_removed");
    include.checked = true;
    include.onchange();
    text = content(panel);
    assert.match(text, /見本軟膏L 0\.1%/);
    assert.doesNotMatch(text, /6200000[LG]1/);
    assert.ok(button(panel, "もう一度採用する"), "a removed drug can be adopted again");
    assert.equal(findAll(panel, node => node.tagName === "button" && node.textContent === "もう一度採用する").length, 1,
      "a removed drug the dictionary no longer has offers no re-adoption");
    assert.match(text, /辞書にないため採用できません/);
    assert.equal(primaries(panel).length, 1);

    const success = answer;
    answer = () => ({ok: false, data: {error: "version_conflict"}});
    const readsBefore = panelReads.length;
    await button(panel, "もう一度採用する").onclick();
    assert.deepEqual(posts.at(-1), ["api/hc/pharmacy/adopted-drug.add", {actor: 1, code: "6200000L1", id: 3, expected_version: 2,
      expected_product: {sha256: "a".repeat(64), name: "見本軟膏L 0.1%", unit: "g"}}]);
    assert.equal(panelReads.length, readsBefore + 1);
    assert.match(content(panel.querySelector(".rx-adopted-message")), /保存していません/);
    answer = success;

    // ---- 5. Removing goes through the write with its version.
    await button(panel, "外す").onclick();
    await settle();
    assert.deepEqual(posts.at(-1), ["api/hc/pharmacy/adopted-drug.remove", {id: 1, expected_version: 1, actor: 1}]);

    button(panel, "＋ 薬を採用する").onclick();
    const term = panel.querySelector('[name="adopt_query"]');
    type(term, "見本");
    fire();
    await settle();
    searchFails = false;
    await button(panel, "もう一度検索する").onclick();
    type(term, "同名"); fire(); await settle();
    const matches = panel.querySelector(".rx-adopted-found");
    assert.doesNotMatch(content(matches), /90000100[1-4]/);
    assert.match(content(matches), /同名の薬/);
    assert.deepEqual([...matches.children].map(node => node.disabled), [true, true, false, false]);
    const beforeTwin = posts.length;
    await matches.children[0].onclick();
    assert.equal(posts.length, beforeTwin);
    type(term, "境界"); fire(); await settle();
    assert.equal(matches.children[0].disabled, true);
    await matches.children[0].onclick();
    assert.equal(posts.length, beforeTwin);
    type(term, "見本"); fire(); await settle();
    const pick = panel.querySelector(".rx-adopted-found").children[0];
    assert.ok(!content(pick).includes(items[1].code));
    assert.equal(pick.disabled, false);
    term.listeners.compositionstart();
    assert.equal(panel.querySelector(".rx-adopted-found").children.length, 0, "no old choice during conversion");
    const beforeConversion = posts.length;
    await pick.onclick();
    assert.equal(posts.length, beforeConversion);
    term.listeners.compositionend(); fire(); await settle();
    const confirmed = panel.querySelector(".rx-adopted-found").children[0];
    const beforeAdd = posts.length;
    saved = true;
    const adding = confirmed.onclick();
    await confirmed.onclick();
    await adding;
    assert.equal(posts.length, beforeAdd + 1, "a double-click only adopts once");
    assert.deepEqual(posts.at(-1), ["api/hc/pharmacy/adopted-drug.add", {actor: 1, code: items[1].code,
      expected_product: {sha256: "b".repeat(64), name: items[1].name, unit: items[1].unit}}]);
    assert.equal(panel.querySelector(".rx-adopted-found").children[0].disabled, true, "refresh adopted marks");
    term.value = "";
    term.oninput();
    assert.equal(panel.querySelector(".rx-adopted-found").children.length, 0);

    // ---- 6. CSV: more than 500 lines is refused on the screen; a preview shows what will and will not be saved,
    // and only "この内容で採用する" is green while it is shown.
    const fileInput = find(panel, node => node.tagName === "input" && node.type === "file");
    const choose = async (fileName, body) => {
      const bytes = typeof body === "string" ? new TextEncoder().encode(body) : body;
      fileInput.files = [{name: fileName, size: bytes.length, arrayBuffer: async () => bytes.buffer}];
      await fileInput.onchange();
      await settle();
    };
    posts.length = 0;
    for (const body of ['690000001,"備考\n690000002', '"薬"余分', '薬,備"考', '"薬\n名"']) {
      await choose("不正.csv", body);
      assert.equal(posts.length, 0);
      assert.match(content(panel), /引用符/);
    }
    await choose("多すぎる.csv", Array.from({length: 501}, (_, i) => `62000${String(i).padStart(4, "0")}`).join("\n"));
    assert.equal(posts.length, 0, "an oversized list is never sent");
    assert.match(content(panel), /500行まで/);
    // Bytes neither UTF-8 nor Shift_JIS can read are refused, never sent with replacement characters.
    await choose("壊れた.csv", new Uint8Array([0x82, 0x20, 0x0a]));
    assert.equal(posts.length, 0, "an unreadable file is never sent");
    assert.match(content(panel), /読めませんでした/);
    // A Shift_JIS file under 64KB can grow past the request limit as UTF-8: refused before sending.
    const wide = new Uint8Array(400 * 121);
    for (let n = 0; n < 400; n++) {
      for (let c = 0; c < 60; c++) wide.set([0x82, 0xa0], n * 121 + c * 2);   // あ in Shift_JIS
      wide[n * 121 + 120] = 0x0a;
    }
    await choose("全角の多い一覧.csv", wide);
    assert.equal(posts.length, 0, "a list over the request limit is never sent");
    assert.match(content(panel), /一度に取り込める量を超えています/);
    answer = path => path.endsWith("adopted-drug.preview") ? {ok: true, data: {status: "active", codes: ["6200000J1"],
      digest: "d".repeat(64), resolved: [
        {line: 1, text: "6200000J1", code: "6200000J1", name: "見本錠J 5mg", unit: "錠"},
        {line: 7, text: "見本錠J 5mg", code: "6200000J1", name: "見本錠J 5mg", unit: "錠"}],
      ambiguous: [{line: 2, text: "見本錠R", candidates: ["見本錠R 5mg", "見本錠R 10mg"], count: 2},
        {line: 6, text: "同名錠", candidates: ["同名錠", "同名錠"], matching_codes: ["A01", "A02"], count: 2},
        {line: 5, text: "見本軟膏", candidates: ["見本軟膏L 0.1%"], count: 1}],
      missing: [{line: 4, text: "見本錠Z 1mg"}, {line: 8, text: "699999999"}, {line: 9, text: "６９９９９９９９８"}]}} : {ok: true, data: {record: {added: 1, readopted: 0, unchanged: 0}}};
    let finishRead;
    fileInput.files = [{name: "先の一覧.csv", size: 1, arrayBuffer: () => new Promise(resolve => {finishRead = resolve;})}];
    const earlier = fileInput.onchange();
    await choose("空.csv", "");
    finishRead(new TextEncoder().encode("A").buffer);
    await earlier;
    assert.equal(posts.length, 0, "a superseded file must never reach preview");
    assert.match(content(panel), /取り込める行がありません/);
    const previewAnswer = answer;
    let finishPreview;
    answer = () => new Promise(resolve => {finishPreview = resolve;});
    const delayed = choose("先の一覧.csv", "A");
    await settle();
    await choose("空.csv", "");
    finishPreview(previewAnswer("adopted-drug.preview"));
    await delayed;
    assert.equal(button(panel, "この内容で採用する"), null, "a stale preview cannot be accepted");
    answer = previewAnswer;
    await choose("備考.csv", '\uFEFF"690000001","備考\n690000002,旧規格"\r\n\t空欄\r"薬""名,錠"\t備考');
    assert.deepEqual(posts.at(-1)[1].lines, ["690000001", "", "", '薬"名,錠']);
    await choose("採用薬.csv", "6200000J1\n見本錠R\n\n見本錠Z 1mg\n見本軟膏\n同名錠\n見本錠J 5mg\n699999999\n６９９９９９９９８\n");
    assert.deepEqual(posts.at(-1), ["api/hc/pharmacy/adopted-drug.preview", {lines: ["6200000J1", "見本錠R", "", "見本錠Z 1mg", "見本軟膏", "同名錠", "見本錠J 5mg", "699999999", "６９９９９９９９８"], actor: 1}],
      "blank lines are sent too, so each line keeps its number in the file");
    text = content(panel);
    assert.match(text, /まだ保存していません/);
    assert.match(text, /1行目　見本錠J 5mg（錠）/);
    assert.match(text, /7行目　見本錠J 5mg（錠）（1行目と重複）/);
    assert.match(text, /8行目はマスターに見つかりません/);
    assert.match(text, /9行目はマスターに見つかりません/);
    assert.doesNotMatch(text, /6200000J1|A01|A02|699999999|６９９９９９９９８/);
    assert.match(text, /2行目「見本錠R」は規格が複数/);
    assert.match(text, /6行目「同名錠」は同名の薬が複数あります。該当するコードで書いてください/);
    assert.match(text, /5行目「見本軟膏」は名前が完全には一致しません（候補: 見本軟膏L 0\.1%）/);
    assert.match(text, /4行目「見本錠Z 1mg」はマスターに見つかりません/);
    assert.deepEqual(primaries(panel).map(node => node.textContent), ["この内容で採用する"],
      "while the import is reviewed only its acceptance is green");
    const saving = button(panel, "この内容で採用する").onclick();
    assert.equal(fileInput.disabled, true);
    assert.equal(button(panel, "やめる").disabled, true);
    await saving;
    assert.equal(fileInput.disabled, false);
    await settle();
    assert.deepEqual(posts.at(-1), ["api/hc/pharmacy/adopted-drug.import", {codes: ["6200000J1"], digest: "d".repeat(64), actor: 1}]);
    assert.deepEqual(primaries(panel).map(node => node.textContent), ["＋ 薬を採用する"], "the review closes after the import");
    assert.equal(button(panel, "この内容で採用する"), null);
  } finally {
    Object.assign(sandbox, prior);
    Object.assign(model, modelBefore);
  }
}
const rxLineValues = lines => JSON.stringify(lines.map(line => [line.rp_no, line.drug_name, line.dosage.amount + line.dosage.unit, line.usage, line.days, line.times]));

// A delayed 前回Do must neither replace the approved prescription nor hide the retry notice.
async function checkPrescriptionDoDuringRetry() {
  for (const delayed of ["copy", "failure", "sources"]) {
    const h = rxWorkspaceHarness(), crypto = sandbox.crypto;
    try {
      sandbox.crypto = {randomUUID: () => "00000000-0000-4000-8000-000000000001"};
      const previous = rxPreviousRecord(), page = {items: [previous], previous: [previous], more: false};
      let release;
      h.answers["hc/pharmacy/prescriptions"] = ({id}) => {
        const wait = delayed === "sources" ? !id : id;
        if (!wait) return page;
        return new Promise((resolve, reject) => {
          release = () => delayed === "failure" ? reject(new Error("合成の読込失敗")) : resolve(page);
        });
      };
      const saved = [];
      const form = h.run("rxForm")(1, null, record => saved.push(record), delayed === "sources" ? {doFrom: previous} : {});
      await settle();
      await rxFillLine(h, form, rxElectronicLine("合成薬一"));
      const issued = form.querySelector('[name="issued_on"]');
      h.type(form, "2026-12-19", issued);
      const reading = delayed === "sources" ? null : form.querySelector(".rx-do").onclick();
      await settle();
      assert.equal(typeof release, "function");
      h.writes["pharmacy/prescription.create"] = () => ({unknown: true});
      await form.onsubmit({preventDefault() {}});
      const decisions = h.reviews.length;
      const retry = form.querySelector(".rx-resend");
      assert.ok(!retry.hidden && !retry.disabled);
      release();
      await reading;
      await settle();
      assert.equal(form.grid.rows()[0].inputs.drug_name.value, "合成薬一");
      assert.equal(issued.value, "2026-12-19");
      assert.match(content(form), /登録結果が不明です/);
      assert.equal(h.reviews.length, decisions);
      assert.equal(h.created().length, 1);
      delete h.writes["pharmacy/prescription.create"];
      await retry.onclick();
      assert.equal(h.created().length, 2);
      assert.deepEqual(h.created()[1][1], h.created()[0][1]);
      assert.equal(saved.length, 1);
    } finally {sandbox.crypto = crypto; h.restore();}
  }
}

async function checkPrescriptionEntryMethods() {
  const h = rxWorkspaceHarness(), scan = sandbox.openScan;
  const history = () => h.run("rxHistory")(1, () => true);
  const path = "hc/pharmacy/prescriptions";
  const a = rxPreviousRecord({effective_source_id: 5});
  const b = rxPreviousRecord({prescription_id: 8, effective_source_id: 6, institution: "合成乙病院"});
  try {
    for (const settings of [{}, {"pharmacy.read.enabled": {value: false}}]) {
      h.answers["hc/settings"] = {settings};
      const card = history();
      await settle();
      assert.ok(button(card, "手入力").classList.contains("button-primary"));
      assert.ok(button(card, "QRを読む").hidden && button(card, "前回Do").hidden);
    }
    h.answers["hc/settings"] = {settings: {"pharmacy.read.enabled": {value: true}}};
    h.answers[path] = ({id}) => ({items: id ? [a, b].filter(rx => rx.prescription_id === id) : [a, b],
      previous: [a, b], more: false});
    h.model.meta.modules = [];
    const off = history();
    await settle();
    assert.equal(off.querySelector(".rx-create-entry"), null);
    h.model.meta.modules = [{name: "pharmacy"}];
    h.model.scope = "mine";
    h.model.scopeResolved = {patients: [2]};
    const count = h.reads.length, denied = history();
    await settle();
    assert.ok(!denied.querySelector(".rx-open-scan") && !denied.querySelector(".rx-create-entry"));
    assert.ok(!h.reads.slice(count).some(([name]) => [path, "hc/settings"].includes(name)));
    h.model.scopeResolved = {patients: [1]};
    let close;
    sandbox.openScan = (_patient, _draft, _active, onClose) => {
      const panel = document.createElement("section");
      panel.className = "rx-scan";
      panel.append(document.createElement("button"));
      close = method => {panel.remove(); onClose(true, method);};
      return panel;
    };
    const card = history();
    await settle();
    const actions = card.querySelector(".card-actions"), [qr, manual, copy] = actions.querySelectorAll("button");
    assert.deepEqual([qr, manual, copy].map(node => node.textContent), ["QRを読む", "手入力", "前回Do"]);
    assert.ok(qr.classList.contains("button-primary") && !manual.classList.contains("button-primary"));
    assert.equal(close, undefined, "rendering never starts the camera");
    qr.click();
    assert.ok(qr.hidden && manual.hidden && copy.hidden);
    manual.click();
    card.openPrevious(a);
    assert.equal(card.querySelector(".rx-workspace"), null);
    close("copy");
    assert.ok(actions.querySelector(".rx-do-menu"));
    h.press(actions, "ArrowDown");
    h.press(actions, "Enter");
    await settle();
    const form = card.querySelector(".rx-workspace");
    assert.equal(form.querySelector('[name="institution"]').value, "合成乙病院");
    assert.equal(form.querySelector('[name="issued_on"]').value, "");
    assert.ok(qr.hidden && copy.hidden && !manual.hidden);
    const entry = card.querySelector(".rx-record");
    entry.open = true; entry.ontoggle();
    await button(entry, "直す").onclick();
    card.openReceipt({receipt_id: 5, patient_id: 1});
    assert.equal(card.querySelectorAll(".rx-workspace").length, 1);
    assert.ok(card.querySelector(".rx-workspace") === form);
    h.review(() => false);
    await card.querySelector(".hc-adder").lastChild.onclick();
    assert.ok(card.querySelector(".rx-workspace") === form);
    h.review(() => true);
    await card.querySelector(".hc-adder").lastChild.onclick();
    await button(entry, "直す").onclick();
    const correction = entry.querySelector(".rx-workspace");
    assert.match(content(correction.querySelector(".rx-person")), /処方ID 7・第3版/);
    assert.ok(qr.hidden && copy.hidden && manual.hidden);
    entry.open = false;
    const resume = actions.querySelector(".rx-open-current");
    assert.ok(!resume.hidden);
    resume.click();
    assert.ok(entry.open && card.querySelector(".rx-workspace") === correction);
    card.openPrevious(a);
    assert.equal(card.querySelectorAll(".rx-workspace").length, 1);
    await button(entry, "内容").onclick();
    assert.ok(!qr.hidden && !manual.hidden && !copy.hidden);
    assert.ok(resume.hidden);
    qr.click();
    close("manual");
    assert.equal(card.querySelectorAll(".rx-workspace").length, 1);
    assert.equal(card.querySelector(".rx-origin-note").textContent, "手入力");
    assert.equal(h.posts.length, 0);
  } finally {sandbox.openScan = scan; h.restore();}
}

async function checkPrescriptionHistoryResume() {
  for (const draft of [false, true]) {
    const h = rxWorkspaceHarness();
    try {
      const rx = rxPreviousRecord();
      h.answers["hc/pharmacy/prescriptions"] = {items: [rx], previous: [rx], more: false};
      h.answers["hc/settings"] = {settings: {"pharmacy.read.enabled": {value: true}}};
      const card = h.run("rxHistory")(1, () => true);
      await settle();
      const row = card.querySelector(".rx-record");
      row.open = true;
      row.ontoggle();
      await button(row, draft ? "この処方から作る" : "直す").onclick();
      if (draft) await button(row, "下書きを作る").onclick();
      await settle();
      const form = row.querySelector(".rx-workspace"), dose = form.grid.rows()[2].inputs.amount;
      h.type(form, "3.75", dose);
      button(card, "別の処方をQRで撮る").click();
      const scan = card.querySelector(".rx-scan"), back = card.querySelector(".rx-parked-resume");
      assert.ok(scan && !row.open && form.hidden && card.querySelector(".rx-open-current").hidden);
      assert.equal(back.textContent, draft ? "下書きに戻る" : "訂正に戻る");
      const jump = row.querySelector(".rx-resume-entry");
      assert.ok(!jump.hidden && jump.textContent === "QR読み取りに戻る");
      back.click();
      assert.ok(jump.hidden && !card.querySelector(".rx-open-current").hidden);
      assert.ok(row.open && !form.hidden && scan.hidden);
      card.querySelector(".rx-parked-scan-resume").click();
      assert.ok(!row.open && form.hidden && !scan.hidden);
      row.open = true;
      row.ontoggle();
      assert.ok(scan.hidden && !form.hidden && row.querySelector(".rx-workspace") === form);
      assert.equal(dose.value, "3.75");
      assert.equal(row.registerVersion, rx.version);
      // A stale shortcut must validate the reader's owner before folding the current form.
      h.model.actor = 2;
      card.querySelector(".rx-parked-scan-resume").click();
      assert.ok(!scan.isConnected && row.open && !form.hidden);
      assert.equal(h.created().length + h.updated().length + h.reviews.length, 0);
    } finally {h.restore();}
  }
}

async function checkPrescriptionReceiptFocus() {
  for (const mode of ["continuing", "closed", "parked-scan"]) for (const moved of [false, true]) {
    const h = rxWorkspaceHarness();
    let card;
    try {
      const other = rxPreviousRecord({effective_source_id: 5});
      const continuing = mode === "continuing";
      h.answers["hc/pharmacy/prescriptions"] = {items: [other], previous: continuing ? [other] : [], more: false};
      h.answers["hc/settings"] = {settings: {"pharmacy.read.enabled": {value: true}}};
      card = h.run("rxHistory")(1, () => true);
      await settle();
      button(card, "手入力").click();
      const form = card.querySelector(".rx-workspace");
      await rxFillLine(h, form, rxElectronicLine("合成薬一"));
      h.type(form, "2026-12-19", form.querySelector('[name="issued_on"]'));
      if (mode === "parked-scan") {
        button(card, "別の処方をQRで撮る").click();
        button(card, "手入力に戻る").click();
      }
      let finish;
      h.writes["pharmacy/prescription.create"] = ({values}) => new Promise(resolve => {
        finish = () => resolve({ok: true, data: {record: {...values, prescription_id: 50, version: 1}}});
      });
      const elsewhere = card.querySelector(".rx-open-dispensing-sources");
      document.body.focus();
      const saving = form.onsubmit({preventDefault() {}});
      await settle();
      if (moved) elsewhere.focus();
      finish();
      await saving;
      assert.equal(h.created().length, 1);
      assert.equal(Boolean(form.querySelector(".rx-do-next")), continuing);
      const receipt = card.querySelector(".rx-saved-next").querySelector("button");
      assert.ok(receipt && document.activeElement === (moved ? elsewhere : receipt),
        "a registration focuses its receipt only if focus was free");
      if (mode === "parked-scan") {
        const scan = card.querySelector(".rx-scan");
        assert.ok(!card.querySelector(".hc-adder").firstChild && scan.hidden);
        assert.ok(!card.rxStart.idle(), "the parked scan still guards new entries");
        button(card, "QR読み取りに戻る").click();
        assert.ok(!scan.hidden && scan.contains(document.activeElement));
      }
    } finally {card?.querySelector(".rx-scan")?.leave(); h.restore();}
  }
}

async function checkPrescriptionEntryReads() {
  const h = rxWorkspaceHarness();
  try {
    const patient = rxPreviousRecord(), path = "hc/pharmacy/prescriptions";
    const page = {items: [patient], previous: [patient], more: false};
    let history, sources, documentRead;
    const read = (kind, query) => kind === path ? new Promise(resolve => {history = resolve;}) : sandbox.api(kind, query);
    const card = h.run("rxHistory")(1, () => true, null, read);
    h.answers["hc/pharmacy/sources"] = query => query.purpose ? new Promise(resolve => {sources = resolve;}) : {items: []};
    button(card, "手入力").click();
    const form = card.querySelector(".rx-form"), field = form.querySelector('[name="institution"]');
    const picker = form.querySelector(".rx-source-picker");
    assert.ok(field.closest(".rx-sheet").contains(picker));
    field.focus();
    const calls = () => h.reads.filter(([kind]) => kind === path).length, reads = calls();
    for (const value of ["合", "合成", "合成入力"]) h.type(form, value, field);
    history(page);
    sources({items: [{source_id: 2, name: "合成候補"}]});
    await settle();
    assert.equal(calls(), reads);
    assert.equal(field.value, "合成入力");
    assert.ok(document.activeElement === field && !picker.hidden);
    assert.ok(card.querySelector(".rx-open-do").hidden);
    assert.equal(card.querySelectorAll(".rx-workspace").length, 1);
    const choose = picker.querySelector("select");
    choose.value = "2"; choose.onchange();
    button(picker, "処方元を入力").click();
    assert.equal(field.value, "合成候補");
    h.answers["hc/files"] = () => new Promise(resolve => {documentRead = resolve;});
    const open = form.querySelector(".rx-original-open"), loading = open.onclick();
    h.model.actor = 8;
    form.refreshActor();
    const old = sources;
    h.model.actor = 1;
    form.refreshActor();
    old({items: [{source_id: 3, name: "合成旧職員の候補"}]});
    documentRead({items: [{patient_id: 1, kind: "document", title: "合成旧職員の書類"}]});
    await loading;
    await settle();
    assert.doesNotMatch(content(form), /合成旧職員/);
    assert.ok(form.querySelector(".rx-original").hidden && picker.hidden);
    sources({items: [{source_id: 4, name: "合成新候補"}]});
    await settle();
    assert.match(content(picker), /合成新候補/);
    assert.equal(field.value, "合成候補");
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {h.restore();}
}

async function checkPrescriptionUnknownEntry() {
  const h = rxWorkspaceHarness(), crypto = sandbox.crypto;
  try {
    sandbox.crypto = {randomUUID: () => "00000000-0000-4000-8000-000000000001"};
    const rx = rxPreviousRecord();
    h.answers["hc/settings"] = {settings: {"pharmacy.read.enabled": {value: true}}};
    h.answers["hc/pharmacy/prescriptions"] = {items: [rx], previous: [rx], more: false};
    const card = h.run("rxHistory")(1, () => true);
    await settle();
    const area = card.querySelector(".hc-adder"), manual = button(card, "手入力");
    manual.click();
    const form = area.firstChild;
    await rxFillLine(h, form, rxElectronicLine("合成薬一"));
    h.type(form, "2026-12-19", form.querySelector('[name="issued_on"]'));
    h.writes["pharmacy/prescription.create"] = () => ({unknown: true});
    await form.onsubmit({preventDefault() {}});
    assert.ok(!form.querySelector(".rx-resend").hidden);
    const decisions = h.reviews.length;
    await area.lastChild.onclick();
    card.openPrevious(rx);
    manual.click();
    card.querySelector(".rx-open-scan").click();
    button(card, "別の処方をQRで撮る").click();
    assert.ok(area.firstChild === form && !area.hidden && !card.querySelector(".rx-scan"));
    assert.ok(document.activeElement === form.querySelector(".rx-next"));
    assert.match(content(form.querySelector(".rx-person")), /登録結果が不明/);
    assert.equal(h.reviews.length, decisions, "the outstanding receipt takes priority over a discard prompt");
    assert.equal(h.created().length, 1);
    delete h.writes["pharmacy/prescription.create"];
    await form.querySelector(".rx-resend").onclick();
    assert.equal(h.created().length, 2);
    assert.deepEqual(h.created()[0][1], h.created()[1][1]);
  } finally {sandbox.crypto = crypto; h.restore();}
}

async function checkPrescriptionCollapsedRegistration() {
  for (const change of ["collapsed", "patient", "actor", "scope", "detached"]) {
    const h = rxWorkspaceHarness();
    try {
      let finish, stored, notifications = 0;
      const read = async kind => kind === "hc/pharmacy/sources" ? {items: [], candidates: []} :
        {items: stored ? [stored] : [], previous: [], more: false};
      const card = h.run("rxHistory")(1, () => true, () => {notifications++;}, read);
      await settle();
      const toggle = button(card, "手入力");
      toggle.onclick();
      const form = card.querySelector(".rx-form");
      await rxFillLine(h, form, rxElectronicLine("合成薬一"));
      h.type(form, "2026-12-19", form.querySelector('[name="issued_on"]'));
      h.writes["pharmacy/prescription.create"] = body => new Promise(resolve => {
        finish = () => {
          stored = {...body.values, prescription_id: 10, version: 1};
          resolve({ok: true, data: {record: stored}});
        };
      });
      const saving = form.onsubmit({preventDefault() {}});
      await settle();
      toggle.onclick();
      const area = card.querySelector(".hc-adder");
      assert.equal(area.hidden, false, "a write in progress keeps the receipt in view");
      assert.ok(document.activeElement === form.querySelector(".rx-next"));
      // Even when an ancestor folds elsewhere, only this chart may receive the write result.
      area.hidden = true;
      if (change === "patient") h.model.patient = 2;
      if (change === "actor") h.model.actor = 9;
      if (change === "scope") h.model.scopeResolved = {};
      if (change === "detached") form.remove();
      finish();
      await saving;
      await settle();
      const same = change === "collapsed";
      assert.equal(notifications, same ? 1 : 0);
      assert.equal(Boolean(button(card, "登録した処方を調剤ボードで開く")), same);
      assert.equal(Boolean(card.querySelector(".rx-record")), same);
      if (same) assert.doesNotMatch(content(card), /処方の記録はまだありません/);
    } finally {h.restore();}
  }
}

async function checkPrescriptionPendingRegistration() {
  const start = async (h, form, drug) => {
    await rxFillLine(h, form, rxElectronicLine(drug));
    h.type(form, "2026-12-19", form.querySelector('[name="issued_on"]'));
  };
  for (const pending of ["write", "read"]) {
    const h = rxWorkspaceHarness();
    try {
      let resolveWrite, resolveRead;
      const read = async kind => {
        if (kind === "hc/pharmacy/sources") return {items: [], candidates: []};
        if (pending === "read" && h.created().length === 1) await new Promise(resolve => {resolveRead = resolve;});
        return {items: [], previous: [], more: false};
      };
      const card = h.run("rxHistory")(1, () => true, null, read);
      await settle();
      const area = card.querySelector(".hc-adder");
      const open = async drug => {
        card.querySelectorAll("button").find(node => node.textContent === "手入力").onclick();
        const form = area.querySelector(".rx-form");
        await start(h, form, drug);
        return form;
      };
      const first = await open("合成薬一");
      if (pending === "write") h.writes["pharmacy/prescription.create"] = async body => {
        await new Promise(resolve => {resolveWrite = resolve;});
        return {ok: true, data: {record: {...body.values, prescription_id: 10, version: 1}}};
      };
      const saving = first.onsubmit({preventDefault() {}});
      await settle();
      assert.equal(typeof (resolveWrite || resolveRead), "function");
      await area.lastChild.onclick();
      if (pending === "write") {
        assert.ok(area.firstChild === first, "discard cannot replace a pending write");
        assert.ok(document.activeElement === first.querySelector(".rx-next"));
        resolveWrite();
        await saving; await settle();
        assert.equal(area.childElementCount, 0);
        assert.equal(h.created().length, 1);
        continue;
      }
      const second = await open("合成薬二");
      resolveRead();
      await saving; await settle();
      assert.ok(area.querySelector(".rx-form") === second, "finishing an earlier registration never closes another draft");
      assert.equal(second.grid.rows()[0].inputs.drug_name.value, "合成薬二");
      assert.ok(h.run("hasEditors")(second));
      assert.equal(h.created().length, 1);
    } finally {h.restore();}
  }

  for (const change of ["none", "actor", "patient", "range", "level", "value", "cancelled", "denied", "noKey", "lateDraft",
      "missingActor", "wrongActor", "missingTime", "zeroTime", "storage_unavailable", "access_log_unavailable"]) {
    const h = rxWorkspaceHarness({pharmacist: true}), crypto = sandbox.crypto;
    const {editorDrafts} = h.model;
    try {
      const key = "00000000-0000-4000-8000-000000000001";
      sandbox.crypto = {subtle: {digest: async () => new Uint8Array(32)}};
      if (change !== "noKey") sandbox.crypto.randomUUID = () => key;
      h.model.editorDrafts = true;
      const saved = [];
      const form = h.run("rxForm")(1, null, record => saved.push(record));
      // The stub DOM needs an explicit draft selector and attribute-presence checks.
      const day = form.querySelector('[name="issued_on"]'), query = form.querySelectorAll.bind(form), matches = form.matches.bind(form);
      form.querySelectorAll = selector => selector.includes("select:not([multiple])") ? [day] : query(selector);
      form.matches = selector => selector === "[data-draft-bound]" ? Boolean(form.dataset.draftBound) : matches(selector);
      day.hasAttribute = name => day.getAttribute(name) !== null;
      let acknowledge;
      h.writes["editor-draft"] = async ({op, value}) => {
        if (change === "lateDraft" && op === "save") await new Promise(resolve => {acknowledge = resolve;});
        return {ok: true, data: {value: value ?? null, version: "a".repeat(64)}};
      };
      day.dispatchEvent(new StubEvent("focusin", {bubbles: true}));
      await start(h, form, "合成薬一");
      h.type(form, "2026-12-19", form.querySelector('[name="start_all"]'));
      h.flush();
      await settle();
      const notice = () => content(form.querySelector(".editor-draft"));
      assert.match(notice(), change === "lateDraft" ? /保存中/ : /一時保存済み（未登録）/);
      let finish;
      h.writes["pharmacy/prescription.create"] = async sent => {
        if (h.created().length === 1) {
          assert.doesNotMatch(notice(), /未登録/);
          if (["missingActor", "wrongActor", "missingTime", "zeroTime"].includes(change)) {
            return {ok: true, data: {record: {...sent.values, prescription_id: 50, version: 1,
              period_confirmed_by: change === "missingActor" ? undefined : change === "wrongActor" ? 9 : 1,
              period_confirmed_at: change === "missingTime" ? undefined : change === "zeroTime" ? 0 : 1000}}};
          }
          return {unknown: true};
        }
        if (change.endsWith("_unavailable") && h.created().length === 2) {
          return {ok: false, status: 503, data: {error: change}};
        }
        if (change === "cancelled") return {ok: false, data: {error: "version_conflict"}};
        if (change === "denied") return {ok: false, data: {error: "invalid_fields", request_key_unused: true, fields: ["issued_on"]}};
        return new Promise(resolve => {finish = () => resolve({ok: true, data: {record: {...sent.values, version: 2,
          prescription_id: 50, period_confirmed_at: 1000, period_confirmed_by: 1}}});});
      };
      const submit = () => form.onsubmit({preventDefault() {}});
      await submit(); await settle();
      if (change === "lateDraft") {acknowledge(); await settle();}
      assert.match(notice(), /下書きを一時保存済み/);
      assert.doesNotMatch(notice(), /未登録/);
      assert.match(content(form.querySelector(".rx-entry-state")), /登録結果が不明/);
      const retry = form.querySelector(".rx-resend");
      assert.equal(retry.hidden, change === "noKey");
      if (!retry.hidden) assert.match(content(form.querySelector(".rx-next")), /同じ受付番号で再送/);
      const save = form.querySelector(".rx-next").querySelector(".button-primary");
      assert.ok(save.disabled);
      await submit();
      assert.equal(h.created().length, 1, "submit cannot start another create while receipt is pending");
      if (change === "noKey") continue;
      const original = h.created()[0][1];
      assert.ok(original.confirm_periods);
      assert.match(original.request_key, /^[0-9]{13}-00000000-0000-4000-8000-000000000001$/);
      if (change === "actor") h.model.actor = 9;
      if (change === "patient") h.model.patient = 2;
      if (change === "value") h.type(form, "2", form.grid.rows()[0].inputs.amount);
      if (change === "level") h.model.meta.write_level = "read_only";
      if (change === "range") Object.assign(h.model, {scope: "assigned", scopeResolved: {patients: [], projects: []}});
      let retrying = retry.onclick();
      await settle();
      if (["actor", "patient", "range", "level", "value"].includes(change)) {
        assert.equal(h.created().length, 1, change + " must prevent resending");
        await retrying;
        assert.ok(retry.hidden && save.disabled);
        assert.doesNotMatch(notice(), /未登録/);
        assert.match(content(form.querySelector(".rx-next")), /再登録せず、処方履歴を確認/);
        assert.equal(h.created().length, 1);
        if (change === "range") {
          Object.assign(h.model, {scope: "all", scopeResolved: null});
          await retry.onclick();
          assert.equal(h.created().length, 1, "regaining the viewing scope cannot rearm an expired retry");
        }
        continue;
      }
      assert.deepEqual(h.created()[1][1], original, "same patient, allergy review, period choice, amounts and key");
      assert.equal(h.reviews.length, 1);
      const succeeds = !["cancelled", "denied"].includes(change);
      if (succeeds) {
        if (change.endsWith("_unavailable")) {
          await retrying;
          assert.ok(!retry.hidden && !retry.disabled && save.disabled);
          assert.equal(saved.length, 0);
          assert.equal(h.created().length, 2);
          retrying = retry.onclick();
          await settle();
          assert.deepEqual(h.created()[2][1], original);
        }
        await retry.onclick();
        assert.equal(h.created().length, change.endsWith("_unavailable") ? 3 : 2);
        finish();
      }
      await retrying;
      assert.equal(saved.length, succeeds ? 1 : 0);
      assert.equal(save.disabled, change === "cancelled", "only a definite rollback lets the user edit an unregistered draft");
      assert.ok(retry.hidden);
      if (succeeds) assert.equal(form.querySelector(".editor-draft"), null);
      else if (change === "denied") assert.match(notice(), /一時保存済み（未登録）/);
      else assert.doesNotMatch(notice(), /未登録/);
      if (change === "none") {
        assert.equal(form.querySelector(".rx-main-area").inert, false);
        assert.equal(save.textContent, "保存前に確認");
      }
    } finally {h.model.editorDrafts = editorDrafts; sandbox.crypto = crypto; h.restore();}
  }

  for (const lines of [undefined, [], [null], [{drug_name: "合成薬二"}], [{drug_name: "合成薬一"}], [rxElectronicLine("合成薬一", {amount: "5"})]]) {
    const h = rxWorkspaceHarness();
    try {
      h.writes["pharmacy/prescription.create"] = () => ({ok: true, data: {record: {patient_id: 1, prescription_id: 10, version: 1, lines}}});
      const form = h.run("rxForm")(1, null, () => assert.fail("an incomplete receipt cannot close the editor"));
      await start(h, form, "合成薬一");
      await form.onsubmit({preventDefault() {}});
      assert.equal(form.getAttribute("aria-busy"), "false");
      assert.ok(h.run("hasEditors")(form));
      assert.match(form.querySelector(".rx-next").querySelector(".state-note").textContent, /登録できたか確認できません/);
      h.type(form, "合成のメモ", form.querySelector('[name="note"]'));
      await form.onsubmit({preventDefault() {}});
      assert.equal(h.created().length, 1, "editing does not re-enable a create with an unknown result");
      assert.equal(form.grid.rows()[0].inputs.drug_name.value, "合成薬一");
    } finally {h.restore();}
  }
}

// With the medicine master supplying the unit, count Enter/confirmation steps: three per drug
// (medicine, quantity, potency), three per Rp (form, usage, days) plus the heading and acceptance.
async function checkPrescriptionKeyboardEntry() {
  const h = rxWorkspaceHarness();
  try {
    assert.equal(h.run("typeof rxForm"), "function");
    const saved = [];
    const form = h.run("rxForm")(1, null, record => {saved.push(record);});
    await settle();
    assert.ok(form.querySelector(".rx-grid"), "a new prescription is entered in the rp table");
    assert.equal(typeof form.listeners?.keydown, "function", "the workspace handles its keys in one listener");
    let count = 0, skips = 0;
    const op = (value, mods) => {if (value !== undefined) h.type(form, value); h.press(form, "Enter", mods); count++;};
    const skip = () => {h.press(form, "Enter"); skips++;};
    const at = () => document.activeElement;
    form.querySelector('[name="issued_on"]').focus(); count++;  // 処方を受け付ける opens the workspace on the issue date
    op("2026-12-19");
    assert.equal(at().name, "institution", "Enter goes on to the source");
    op("合成クリニック");
    skip(); skip(); skip();  // department, prescriber, 定期/臨時
    assert.equal(at().name, "drug_name", "after the heading comes the first drug name of rp 1");
    assert.equal(at().getAttribute("aria-label"), "剤1 薬剤1 薬剤名", "a field's name carries its place");
    const drug = async (name, code, amount, unit, more) => {
      assert.equal(at().name, "drug_name");
      h.answers["hc/pharmacy/drug-search"] = {status: "active", items: [{name, code, code_system: "mhlw_medicine", unit}]};
      h.type(form, name); h.flush(); await settle();
      h.press(form, "ArrowDown");
      op();
      assert.equal(at().name, "amount");
      assert.match(at().getAttribute("aria-label"), /分量/);
      op(amount);
      assert.equal(at().name, "potency", "a master unit is prefilled, Tab can still edit it");
      op("1", {shiftKey: more});
      assert.equal(at().name, more ? "drug_name" : "form");
      assert.equal(at().value, "");
    };
    const closeRp = async (entry, days) => {
      const rp = at().closest(".rx-rp");
      op("1");
      for (const drug of form.grid.rowsOf(rp)) assert.match(drug.inputs.amount.getAttribute("aria-label"), /1日量/);
      assert.equal(at().name, "usage");
      h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([entry]);
      op(entry.code);
      await settle();
      assert.equal(at().name, "days");
      op(String(days));
      assert.equal(at().name, "drug_name");
    };
    await drug("見本錠A 5mg", "690000001", "1", "錠", true);
    await drug("見本錠B 10mg", "690000002", "1", "錠", false);
    await closeRp(RX_TEST_AM, 28);
    assert.equal(rxRps(form)[0].querySelectorAll('[name="drug_name"]').length, 2, "the second drug goes straight to the dosage form");
    assert.equal(rxRps(form).length, 1);
    await drug("見本カプセルC 20mg", "690000003", "2", "カプセル", false);
    assert.equal(rxRps(form).length, 2, "typing in the empty row starts a new rp");
    const twice = {code: "1012040400000000", name: "１日２回朝夕食後　服用", forms: ["1", "4"], per_day: 2};
    await closeRp(twice, 14);
    h.press(form, "Enter", {ctrlKey: true}); count++;
    await settle();
    assert.equal(h.reviews.length, 1, "Ctrl+Enter opens the review");
    count++;  // the acceptance
    assert.equal(h.created().length, 1, "the registration is sent once");
    const {values} = h.created()[0][1];
    assert.equal(rxLineValues(values.lines), JSON.stringify([[1, "見本錠A 5mg", "1錠", RX_TEST_AM.name, 28, null],
      [1, "見本錠B 10mg", "1錠", RX_TEST_AM.name, 28, null], [2, "見本カプセルC 20mg", "2カプセル", twice.name, 14, null]]));
    assert.equal(values.issued_on, "2026-12-19");
    assert.equal(values.institution, "合成クリニック");
    assert.ok(Array.isArray(values.prep_groups) && Array.isArray(values.mixes), "an rp save carries its groups and mixes");
    assert.equal(count, 3 * 3 + 3 * 2 + 5, "no closing Enter or extra unit or code re-entry");
    assert.equal(skips, 3, "only department, prescriber and 定期/臨時 are passed over with Enter");
    // Command+Enter does the same on a Mac.
    const other = h.run("rxForm")(1, null, () => {});
    other.querySelector('[name="issued_on"]').value = "2026-12-19";
    h.answers["hc/pharmacy/usage-candidates"] = rxOfficial();
    await rxFillLine(h, other, rxElectronicLine("見本錠A 5mg"));
    other.querySelector('[name="drug_name"]').focus();
    h.press(other, "Enter", {metaKey: true});
    await settle();
    assert.equal(h.reviews.length, 2, "⌘+Enter reviews too");
  } finally {h.restore();}
}

// Design 3.4: what Enter does on each kind of control, and the row menu's keys.
async function checkPrescriptionEnterRules() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    assert.equal(typeof form.listeners?.keydown, "function", "the workspace handles its keys in one listener");
    const dose = form.querySelector('[name="amount"]');
    dose.focus();
    for (const mods of [{isComposing: true}, {keyCode: 229}]) {
      const event = h.press(form, "Enter", mods);
      assert.equal(document.activeElement, dose, "Enter during IME conversion only confirms the conversion");
      assert.equal(event.defaultPrevented, false);
    }
    const doButton = form.querySelector(".rx-do");
    assert.ok(doButton, "the reception band has 前回Do");
    doButton.focus();
    let event = h.press(form, "Enter");
    assert.equal(document.activeElement, doButton, "Enter on a button presses it and does not move on");
    assert.equal(event.defaultPrevented, false);
    const note = form.querySelector('[name="note"]');
    note.focus();
    event = h.press(form, "Enter");
    assert.equal(document.activeElement, note, "a memo takes a new line");
    assert.equal(event.defaultPrevented, false);
    // Form selection is always explicit, even with a named drug or a timing in the search text.
    const rp = rxRps(form)[0], usage = rp.inputs.usage, kind = rp.inputs.form;
    assert.equal(kind.value, "");
    assert.ok(!kind.hidden);
    h.type(form, "朝食後", usage); usage.listeners.blur?.();
    await settle();
    assert.equal(kind.value, "", "typing a usage cannot decide the Japanese prescription form");
    kind.focus();
    event = h.press(form, "ArrowDown", {altKey: true});
    assert.equal(event.defaultPrevented, false, "Alt+↓ opens the select natively");
    h.press(form, "Enter");
    assert.notEqual(document.activeElement, kind, "Enter on a closed select goes on");
    const hints = content(form.querySelector(".rx-options").querySelector(".rx-keys"));
    assert.match(hints, /行のメニューの先頭で Space .*選択を切り替え/);
    assert.match(hints, /ほかの項目で Space .*その操作を実行/);
    // Alt+Enter, the menu key and Shift+F10 open the row's menu; Esc closes it and goes back to the row.
    const first = form.querySelector('[name="drug_name"]');
    for (const [key, mods] of [["Enter", {altKey: true}], ["ContextMenu", {}], ["F10", {shiftKey: true}]]) {
      first.focus();
      event = h.press(form, key, mods);
      const menu = form.querySelector(".rx-menu");
      assert.ok(menu && !menu.hidden, `${key} opens the row menu`);
      assert.equal(menu.getAttribute("role"), "menu");
      assert.equal(event.defaultPrevented, true, `${key} keeps the browser menu closed`);
      assert.equal(document.activeElement.getAttribute("role"), "menuitem");
      h.press(form, "Escape");
      assert.ok(!form.querySelector(".rx-menu") || form.querySelector(".rx-menu").hidden, "Esc closes the menu");
      assert.equal(document.activeElement, first, "closing the menu returns to the row");
    }
    // A menu item runs by its key: O inserts a drug below and takes its name.
    first.focus();
    h.press(form, "Enter", {altKey: true});
    const labels = findAll(form.querySelector(".rx-menu"), node => node.getAttribute?.("role") === "menuitem").map(content).join("\n");
    for (const text of ["この行を選ぶ", "上に薬剤を挿入", "下に薬剤を挿入", "この薬剤を外す", "前の剤とまとめる", "ここから下を新しい剤に分ける",
      "別の剤へ移す", "詳細を開く"]) assert.match(labels, new RegExp(text));
    h.press(form, "o");
    assert.equal(rp.querySelectorAll('[name="drug_name"]').length, 2, "O inserts a drug below");
    assert.equal(document.activeElement, rp.querySelectorAll('[name="drug_name"]')[1]);
    // On the reception band the same keys open the screen's menu.
    form.querySelector('[name="received_at"]').focus();
    event = h.press(form, "Enter", {altKey: true});
    assert.ok(form.querySelector(".rx-screen-menu") && !form.querySelector(".rx-screen-menu").hidden, "the band opens the screen menu");
    h.press(form, "Escape");
  } finally {h.restore();}
}

// Only the first nine destinations have digit shortcuts. All remain selectable after skipping the source.
async function checkPrescriptionMoveMenu() {
  const h = rxWorkspaceHarness();
  try {
    const lines = Array.from({length: 12}, (_, i) => rxElectronicLine("合成錠" + (i + 1), {rp_no: i + 1}));
    const record = rxPreviousRecord({lines, rp_numbers: lines.map(line => line.rp_no), prep_groups: [], mixes: []});
    for (const [action, destination] of [["Escape", 4], ["9", 10], ["Enter", 11], ["click", 12]]) {
      const form = h.run("rxForm")(1, record, () => {});
      await settle();
      const rps = rxRps(form), row = form.grid.rows()[3], name = row.inputs.drug_name;
      name.focus();
      h.press(form, "ContextMenu");
      h.press(form, "m");
      const items = form.querySelector(".rx-menu").querySelectorAll(".rx-menu-item");
      assert.deepEqual(Array.from(items, item => item.querySelector("span").textContent),
        ["剤1へ", "剤2へ", "剤3へ", "剤5へ", "剤6へ", "剤7へ", "剤8へ", "剤9へ", "剤10へ", "剤11へ", "剤12へ", "新しい剤へ"]);
      assert.deepEqual(Array.from(items, item => item.querySelector("kbd")?.textContent),
        ["1", "2", "3", "4", "5", "6", "7", "8", "9", undefined, undefined, "N"]);
      if (action === "Escape") {
        for (const mods of [{isComposing: true}, {keyCode: 229}]) assert.equal(h.press(form, "1", mods).defaultPrevented, false);
        assert.equal(h.press(form, "0").defaultPrevented, false);
        assert.equal(document.activeElement, items[0]);
      }
      if (action === "Enter") {
        for (let i = 0; i < 9; i++) h.press(form, "ArrowDown");
        assert.equal(document.activeElement, items[9]);
        assert.equal(form.grid.rpOf(row), rps[3]);
      }
      if (action === "click") items[10].click();
      else h.press(form, action);
      // Moving the only drug out of an rp renumbers the others. Compare the actual destination.
      assert.equal(form.grid.rpOf(row), rps[destination - 1], action);
      assert.equal(document.activeElement, name);
      assert.equal(form.querySelector(".rx-menu"), null);
    }
    assert.equal(h.posts.length, 0);
    assert.equal(h.reviews.length, 0);
  } finally {h.restore();}
}

// Design 3.6: 処方を受け付ける records the reception minute in Japan time; it can be corrected and an edit leaves it alone.
async function checkPrescriptionReception() {
  const h = rxWorkspaceHarness();
  const realNow = h.run("Date.now");
  try {
    h.run("Date.now = () => Date.UTC(2026, 11, 19, 1, 42, 30)");
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    const received = form.querySelector('[name="received_at"]');
    assert.equal(received.value, "2026-12-19T10:42", "the reception is now, to the minute, in Japan time");
    received.value = "2026-12-19T10:30";
    form.querySelector('[name="issued_on"]').value = "2026-12-19";
    await rxFillLine(h, form, rxElectronicLine("見本錠A 5mg"));
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.created().at(-1)?.[1].values.received_at, "2026-12-19T10:30", "a corrected reception is what is saved");
    const edit = h.run("rxForm")(1, {prescription_id: 9, patient_id: 1, version: 1, issued_on: "2026-12-01", received_at: null,
      lines: [{drug_name: "見本錠A 5mg", rp_no: 1}], rp_numbers: [1], prep_groups: [], mixes: []}, () => {});
    await settle();
    assert.equal(edit.querySelector('[name="received_at"]').value, "", "correcting a saved prescription never touches its reception");
  } finally {
    sandbox.__realNow = realNow; h.run("Date.now = __realNow; delete globalThis.__realNow");
    h.restore();
  }
}

async function checkPrescriptionPatientReview() {
  const delayed = rxWorkspaceHarness({pharmacist: true});
  try {
    let patientReady, periodReady;
    delayed.answers["hc/patient"] = new Promise(resolve => {patientReady = resolve;});
    delayed.answers["hc/pharmacy/period-end"] = new Promise(resolve => {periodReady = resolve;});
    const form = delayed.run("rxForm")(1, null, () => {});
    delayed.type(form, "2026-12-10", form.querySelector('[name="issued_on"]'));
    await rxFillLine(delayed, form);
    delayed.type(form, "2026-12-20", form.querySelector('[name="start_all"]'));
    assert.ok(delayed.reads.some(([kind]) => kind === "hc/pharmacy/period-end"));
    const saving = form.onsubmit({preventDefault() {}});
    form.hidden = true;
    patientReady({patient: {...delayed.patient, allergies: {items: [{kind: "allergy", cause: "合成原因"}], none: {}}}});
    await settle();
    periodReady({ended_on: "2026-12-26"});
    await saving;
    await settle();
    assert.equal(delayed.reviews.length, 0);
    assert.equal(delayed.created().length, 0);
    form.hidden = false;
    await form.onsubmit({preventDefault() {}});
    assert.match(JSON.stringify(delayed.reviews[0].fields), /合成原因/);
    assert.equal(delayed.created()[0][1].confirm_periods, true);
  } finally {delayed.restore();}
  const h = rxWorkspaceHarness({pharmacist: true});
  const submit = form => form.onsubmit({preventDefault() {}});
  try {
    const fresh = {...h.patient, version: 3, allergies_digest: "b".repeat(64), caution_note: "合成の更新後の注意",
      allergies: {items: [{kind: "side_effect", cause: "合成の原因"}], none: {}}};
    const create = h.run("rxForm")(1, null, () => {});
    await settle();
    await rxFillLine(h, create);
    h.type(create, "2026-12-19", create.querySelector('[name="issued_on"]'));
    h.writes["pharmacy/prescription.create"] = () => ({ok: false, status: 409, data: {error: "version_conflict"}});
    await submit(create);
    const first = h.created()[0][1];
    const preview = h.posts.slice(0, h.posts.indexOf(h.created()[0])).filter(([path]) => path.endsWith("prescription.preview")).at(-1);
    assert.deepEqual(preview[1].values.lines, first.values.lines);
    assert.equal(first.expected_patient_version, 2);
    assert.equal(first.expected_allergies_digest, h.patient.allergies_digest);
    assert.equal(first.values.patient_id, 1);
    assert.ok(!("allergies" in first.values));
    h.answers["hc/patient"] = {patient: fresh};
    await button(create, "患者情報の表示を更新する").onclick();
    assert.equal(h.created().length, 1, "reading the patient cannot retry a write");
    assert.match(content(create), /合成の更新後の注意/);
    assert.match(content(create), /合成の原因/);
    assert.equal(create.querySelector('[name="drug_name"]').value, "合成錠");
    delete h.writes["pharmacy/prescription.create"];
    await submit(create);
    assert.equal(h.created()[1][1].expected_patient_version, 3);
    assert.deepEqual(h.created()[1][1].values.lines, first.values.lines, "patient refresh preserves the reviewed prescription");
    assert.equal(h.created()[1][1].expected_allergies_digest, fresh.allergies_digest);

    const editing = h.run("rxForm")(1, rxPreviousRecord(), () => {});
    await settle();
    h.type(editing, "再確認中", editing.querySelector('[name="note"]'));
    h.review(() => {
      editing.querySelector(".rx-allergies").updatePatient({...fresh, allergies_digest: "c".repeat(64)});
      return true;
    });
    await submit(editing);
    assert.equal(h.updated().length, 0, "a new allergy during approval needs a new decision");
    assert.match(content(editing), /患者情報が変わりました/);
    h.review(() => true);
    await submit(editing);
    const update = h.updated()[0][1];
    assert.deepEqual([update.id, update.expected_version, update.expected_patient_id, update.expected_patient_version], [7, 3, 1, 3]);
    assert.equal(update.expected_allergies_digest, "c".repeat(64));
    assert.ok(!("patient_id" in update.values));

    for (const patient of [null, {...fresh, patient_id: 2}, {...fresh, name: "別の氏名"}, {...fresh, version: null},
      {...fresh, allergies: undefined}]) {
      h.answers["hc/patient"] = {patient};
      const form = h.run("rxForm")(1, rxPreviousRecord(), () => {});
      await settle();
      await submit(form);
      assert.equal(h.updated().length, 1);
      assert.match(content(form), /患者情報を確認できません/);
    }
    // The list may already be fresh while the patient heading still has the old version.
    h.model.patientIdentity = h.patient;
    const source = rxPreviousRecord();
    let reloads = 0;
    const reload = () => {reloads++;};
    const voided = {...source, version: 4, voided_at: 123, void_kind: "entry_error",
      voided_by: h.run("hc.actor"), void_note: "", superseded_by: null};
    const restored = {...source, version: 5, voided_at: null, void_kind: null, voided_by: null, void_note: "", superseded_by: null};
    const cancel = h.run("rxVoidForm")(source, reload);
    cancel.querySelector("select").value = "entry_error";
    h.writes["pharmacy/prescription.void"] = () => ({ok: true, data: {record: voided}});
    for (const patient of [{...fresh, name: "別の氏名"}, {...fresh, patient_id: 9}, {...fresh, version: null}]) {
      h.answers["hc/patient"] = {patient};
      await submit(cancel);
      assert.match(content(cancel), /台帳の表示を更新して/);
      assert.equal(h.posts.filter(([path]) => path.endsWith("prescription.void")).length, 0);
    }
    h.answers["hc/patient"] = {patient: fresh};
    await submit(cancel);
    assert.equal(reloads, 1);
    // A confirmed cancellation leaves the visit available, even when the subsequent read fails.
    for (const prescription of [7, 8]) {
      const current = () => true;
      current.workTarget = {patient: 1, visit: 41, prescription, order: 9, orderKind: "regular", current};
      let first = true;
      const history = h.run("rxHistory")(1, current, null, async () => {
        if (!first) throw new Error("合成の履歴エラー");
        first = false;
        return {items: [source]};
      });
      document.body.append(history);
      await history.registerReady;
      const entry = history.querySelector(".rx-record");
      entry.open = true;
      entry.ontoggle();
      await button(entry, "取り消す").onclick();
      const reason = entry.querySelector(".rx-reason");
      reason.querySelector("select").value = "entry_error";
      await submit(reason);
      assert.equal(button(entry, "内容"), null);
      const menu = history.querySelector(".pharmacy-flow");
      assert.match(content(menu), /訪問ID 41/);
      if (prescription === 7) {
        assert.doesNotMatch(content(menu), /処方ID|指図/);
        assert.ok(!current.workTarget.orderKind);
      } else assert.match(content(menu), /処方ID 8\s+指図 9/);
      history.remove();
    }
    const restore = h.run("rxRestore")(voided, reload);
    h.review(() => "合成の理由");
    h.writes["pharmacy/prescription.restore"] = () => ({ok: true, data: {record: restored}});
    h.answers["hc/patient"] = {patient: {...fresh, version: 4}};
    await button(restore, "取消しを戻す").onclick();
    assert.equal(reloads, 2);
    for (const op of ["void", "restore"]) {
      const undo = op === "restore";
      const valid = undo ? restored : voided;
      for (const record of [null, {...valid, prescription_id: 8}, {...valid, patient_id: 2},
        {...valid, version: valid.version - 1}, {...valid, voided_at: undefined},
        {...valid, voided_at: undo ? 123 : null}, {...valid, void_kind: "wrong_patient"},
        {...valid, voided_by: 9999}, {...valid, void_note: "別の理由"}, {...valid, superseded_by: 9}]) {
        h.writes["pharmacy/prescription." + op] = () => ({ok: true, data: {record}});
        const panel = undo ? h.run("rxRestore")(voided, reload) : h.run("rxVoidForm")(source, reload);
        if (undo) await button(panel, "取消しを戻す").onclick();
        else {
          panel.querySelector("select").value = "entry_error";
          await submit(panel);
        }
        assert.match(content(panel), /保存結果を確認できませんでした/);
        assert.ok(button(panel, "画面を更新する"));
        assert.equal(reloads, 2);
      }
      const body = h.posts.find(([path]) => path.endsWith("prescription." + op))[1];
      assert.deepEqual([body.expected_patient_id, body.expected_patient_version], [1, op === "void" ? 3 : 4]);
      assert.ok(!("expected_allergies_digest" in body));
    }
  } finally {h.restore();}
}

async function checkPrescriptionWriteNavigation() {
  for (const edit of [false, true]) {
    const h = rxWorkspaceHarness({pharmacist: true});
    try {
      const source = rxPreviousRecord({period_confirmed_at: null, period_confirmed_by: null});
      let reloads = 0;
      const item = h.run("rxEntry")(source, () => {reloads++;});
      item.open = true;
      item.ontoggle();
      if (edit) await button(item, "直す").onclick();
      await settle();
      let release;
      h.writes[edit ? "pharmacy/prescription.update" : "pharmacy/prescription.confirm-periods"] =
        sent => new Promise(resolve => {release = () => resolve({ok: true, data: {record: {...source, ...sent.values,
          version: 4, period_confirmed_by: 1, period_confirmed_at: 1750000000}}});});
      const pending = edit ? item.querySelector(".rx-workspace").onsubmit({preventDefault() {}}) :
        button(item, "服用期間を確定する（薬剤師）").onclick();
      await settle();
      assert.equal(typeof release, "function");
      h.review(() => false);
      const target = button(item, edit ? "内容" : "直す");
      await target.onclick();
      assert.equal(target.getAttribute("aria-pressed"), "false");
      assert.equal(h.reviews.at(-1).title, "保存結果を確認しています");
      release();
      await pending;
      assert.equal(reloads, 1);
      assert.equal(h.run("hasEditors")(item), false);
      await target.onclick();
      assert.equal(target.getAttribute("aria-pressed"), "true");
    } finally {h.restore();}
  }
}

async function checkPrescriptionHistoryConfirmation() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const open = source => {
    const item = h.run("rxEntry")(source, () => {});
    item.open = true;
    item.ontoggle();
    return item.querySelector(".rx-read");
  };
  try {
    const source = rxPreviousRecord({period_confirmed_at: null, period_confirmed_by: null});
    h.model.patientIdentity = {...h.patient, caution_note: "変更前"};
    for (const record of [rxPreviousRecord(), {...source, voided_at: 1234},
      {...source, lines: source.lines.map(line => ({...line, started_on: null}))}]) {
      assert.match(content(open(record)), /変更前/);
    }
    assert.equal(h.reads.filter(([path]) => path === "hc/patient").length, 0);
    const fresh = {...h.patient, version: 3, allergies_digest: "b".repeat(64), caution_note: "現在の注意",
      allergies: {items: [{kind: "allergy", cause: "合成の要因"}], none: {}}};
    let resolve;
    h.answers["hc/patient"] = () => new Promise(done => {resolve = done;});
    const view = open(source);
    const confirm = button(view, "服用期間を確定する（薬剤師）");
    await confirm.onclick();
    assert.equal(h.reviews.length, 0, "wait for the displayed patient before asking for confirmation");
    resolve({patient: fresh});
    await settle();
    assert.match(content(view), /合成の要因/);
    assert.match(content(view), /現在の注意/);
    assert.ok(content(view).includes(RX_TEST_AM.name));
    assert.match(content(view), /50g/);
    assert.doesNotMatch(content(view), /変更前/);
    const clinical = {...fresh, version: 4, allergies_digest: "c".repeat(64), caution_note: "更新後"};
    h.review(() => {view.querySelector(".rx-allergies").updatePatient(clinical); return true;});
    await confirm.onclick();
    assert.deepEqual(h.posts.map(([path]) => path), ["api/hc/pharmacy/prescription.preview"],
      "a clinical edit during the review cannot go through silently");
    assert.match(content(view), /更新後/);
    assert.doesNotMatch(content(view), /現在の注意/);
    const details = JSON.stringify(h.reviews[0].fields);
    for (const part of ["処方ID 7", source.institution, source.department, source.prescriber, "合成の要因"]) assert.ok(details.includes(part));
    h.review(() => true);
    h.writes["pharmacy/prescription.confirm-periods"] = () => ({ok: true,
      data: {record: {...source, version: 4, period_confirmed_by: 1, period_confirmed_at: 1750000000}}});
    await confirm.onclick();
    assert.deepEqual(h.posts.slice(1).map(([path]) => path),
      ["api/hc/pharmacy/prescription.preview", "api/hc/pharmacy/prescription.confirm-periods"]);
    for (const [, body] of h.posts.slice(1)) {
      assert.equal(body.expected_patient_version, 4);
      assert.equal(body.expected_allergies_digest, clinical.allergies_digest);
    }
  } finally {h.restore();}
}

async function checkPrescriptionCopySafety() {
  const h = rxWorkspaceHarness();
  try {
    const previous = rxPreviousRecord();
    h.answers["hc/pharmacy/prescriptions"] = {items: [previous], previous: [previous], more: false};
    const old = {...h.patient, caution_note: "以前の注意", allergies: {items: [], none: {allergy: {confirmed_on: "2026-12-01"}}}};
    const fresh = {...old, version: 3, caution_note: "最新の注意", allergies: {items: [{kind: "allergy", cause: "合成原因"}], none: {}}};
    h.model.patientIdentity = old;
    const check = form => {
      assert.deepEqual(Array.from(form.grid.rows(), row => row.inputs.drug_code.value), previous.lines.map(line => line.drug_code));
      assert.equal(form.grid.rows()[2].inputs.amount.value, "50");
      assert.match(content(form.querySelector(".rx-allergies")), /合成原因/);
      assert.doesNotMatch(content(form), /以前の注意|確認してなし/);
      assert.match(content(form.querySelector(".rx-patient-caution")), /最新の注意/);
    };
    for (const delayed of [false, true]) {
      let finish;
      h.answers["hc/patient"] = delayed ? () => new Promise(resolve => {finish = resolve;}) : {patient: old};
      const form = h.run("rxForm")(1, null, () => {});
      await settle();
      if (!delayed) assert.match(content(form), /確認してなし/);
      h.answers["hc/patient"] = {patient: fresh};
      await form.querySelector(".rx-do").onclick();
      await settle();
      check(form);
      if (delayed) {finish({patient: old}); await settle(); check(form);}
    }
    const draft = h.run("rxDraftFrom")(previous, async () => {});
    await button(draft, "下書きを作る").onclick();
    await settle();
    check(draft.querySelector("form"));
    const oldRecord = rxPreviousRecord({lines: [{...previous.lines[0], direction: null, dosage: null, usage: "旧記載の用法",
      dose: "1日4錠", usage_read: "rule", kind_source: "usage", timings: ["morning"], interval_days: 2}], rp_numbers: [1], prep_groups: [], mixes: []});
    const legacy = h.run("rxDraftFrom")(oldRecord, async () => {});
    await button(legacy, "下書きを作る").onclick();
    await settle();
    const draftForm = legacy.querySelector("form");
    assert.equal(draftForm.grid.rows()[0].inputs.drug_name.value, oldRecord.lines[0].drug_name);
    assert.equal(draftForm.grid.rows()[0].inputs.amount.value, "");
    const transcribe = form => {
      const rp = rxRps(form)[0], original = form.grid.rows()[0].querySelector(".rx-recorded-text");
      assert.ok(!original.open);
      assert.match(content(original), /旧記載の用法.*用量 1日4錠.*朝.*間隔 2日/);
      assert.doesNotMatch(content(original), /1回量 1日4錠/);
      for (const name of ["usage", "form", "per_day", "interval_days"]) assert.equal(rp.inputs[name].value, "");
      assert.equal(rp.values().timings.length, 0);
      assert.equal(form.grid.rows()[0].inputs.amount.value, "");
    };
    transcribe(draftForm);
    const correcting = h.run("rxForm")(1, oldRecord, () => {});
    await settle();
    transcribe(correcting);
    const inferred = {...oldRecord, lines: [{...oldRecord.lines[0], kind_source: "master"}]};
    h.answers["hc/pharmacy/prescriptions"] = {items: [inferred], previous: [inferred], more: false};
    const reuse = h.run("rxForm")(1, null, () => {});
    await settle();
    await reuse.querySelector(".rx-do").onclick();
    await settle();
    transcribe(reuse);
    h.type(draftForm, "2026-12-19", draftForm.querySelector('[name="issued_on"]'));
    await draftForm.onsubmit({preventDefault() {}});
    assert.equal(h.created().length, 0, "old free text cannot authorize a new prescription");
    h.answers["hc/patient"] = {patient: {...fresh, caution_note: ""}};
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    assert.equal(form.querySelector(".rx-patient-caution"), null, "a cleared note replaces the older chart note");
  } finally {h.restore();}
}

module.exports = [
  collected("1084 checkPrescriptionDrugSearch", checkPrescriptionDrugSearch),
  whenPharmacy(collected("checkPrescriptionDoDuringRetry", checkPrescriptionDoDuringRetry)),
  whenPharmacy(collected("checkPrescriptionEntryMethods", checkPrescriptionEntryMethods)),
  whenPharmacy(collected("checkPrescriptionHistoryResume", checkPrescriptionHistoryResume)),
  whenPharmacy(collected("checkPrescriptionReceiptFocus", checkPrescriptionReceiptFocus)),
  whenPharmacy(collected("checkPrescriptionEntryReads", checkPrescriptionEntryReads)),
  whenPharmacy(collected("checkPrescriptionUnknownEntry", checkPrescriptionUnknownEntry)),
  whenPharmacy(collected("checkPrescriptionCollapsedRegistration", checkPrescriptionCollapsedRegistration)),
  whenPharmacy(collected("1084-2 checkPrescriptionPendingRegistration", checkPrescriptionPendingRegistration)),
  whenPharmacy(collected("1084-2 checkPrescriptionKeyboardEntry", checkPrescriptionKeyboardEntry)),
  whenPharmacy(collected("1084-2 checkPrescriptionEnterRules", checkPrescriptionEnterRules)),
  whenPharmacy(collected("checkPrescriptionMoveMenu", checkPrescriptionMoveMenu)),
  whenPharmacy(collected("1084-2 checkPrescriptionReception", checkPrescriptionReception)),
  whenPharmacy(collected("1084-2 checkPrescriptionPatientReview", checkPrescriptionPatientReview)),
  whenPharmacy(collected("checkPrescriptionWriteNavigation", checkPrescriptionWriteNavigation)),
  whenPharmacy(collected("1084-2 checkPrescriptionHistoryConfirmation", checkPrescriptionHistoryConfirmation)),
  whenPharmacy(collected("1084-2 checkPrescriptionCopySafety", checkPrescriptionCopySafety)),
];
