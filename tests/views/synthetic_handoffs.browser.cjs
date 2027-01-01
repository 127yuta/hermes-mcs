"use strict";
// Real prescription controls in a fresh Chrome context. No server or real API.
const {execFileSync} = require("node:child_process");
const assert = require("node:assert/strict");
const {createRequire} = require("node:module");
const {join} = require("node:path");
const {mkdirSync, writeFileSync} = require("node:fs");
const {paper, stock, unavailableStock} = require("./synthetic_handoffs.cjs");
const {rxChecked} = require("./local_chat_dom/rx_support");
const repo = join(__dirname, "../..");
const {chromium} = createRequire(join(repo, "scripts/development/careboard_demo/package.json"))("playwright-core");

function assets(ref) {
  assert.match(ref, /^[a-f0-9]{7,40}$/);
  const git = (...args) => execFileSync("git", args, {cwd: repo, encoding: "utf8", maxBuffer: 32 * 1024 * 1024});
  const commit = git("rev-parse", "--verify", ref + "^{commit}").trim();
  const source = (...names) => git("show", ...names.map(name => commit + ":mcs/views/local_chat/" + name));
  const page = source("index.html"), js = [], css = [];
  const html = page.replace(/<script src="([\w.-]+\.js)" defer><\/script>/g, (_, name) => {js.push(name); return "";})
    .replace(/<link rel="stylesheet" href="([\w.-]+\.css)">/g, (_, name) => {css.push(name); return "";});
  assert(js.includes("pharmacy_editor.js") && css.includes("homecare.css"));
  return {commit, html, script: source(...js), style: source(...css)};
}

function comparison({patient_id, prescription_id, version, lines}) {
  return {patient_id, prescription_id, version, positions: lines.map((_, i) => i + 1), revision: "synthetic",
    row_count: lines.length, disabled: false, unlisted_status: "unfetched", unlisted: [],
    rows: lines.map(({drug_name, days}, i) => ({drug_name, line_no: i + 1, input_path: "sources",
      summary_status: "unchanged", not_compared: [], return_ref: {prescription_id, version, old_line: i + 1},
      evidence: ["original", "saved"].map(role => ({role, field: "days", value: days, unit: "日分",
        state: "recorded", flags: []}))})).reverse()};
}

async function keyboardRoundTrip(page, form, out, file) {
  const amount = n => form.locator(".rx-drug").nth(n - 1).locator('[name="amount"]');
  // Exclude the empty row for adding another medicine.
  const values = () => form.locator(".rx-drug").evaluateAll(rows => rows.filter(row =>
    row.querySelector('[name="drug_name"]').value).map(row => row.querySelector('[name="amount"]').value));
  const before = await values();
  assert.equal(before.length, 60);
  await amount(60).fill("");
  await amount(58).fill("");
  const focus = () => page.evaluate(() => {
    const input = document.activeElement, row = input.closest(".rx-drug");
    const visible = node => {
      const box = node.getBoundingClientRect();
      return document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2) === node;
    };
    const drug = row?.querySelector('[name="drug_name"]'), unit = row?.querySelector('[name="unit"]');
    return {name: input.name, label: input.getAttribute("aria-label"),
      drug: drug?.value, unit: unit?.value, visible: [input, drug, unit].every(node => node && visible(node))};
  });
  const steps = [];
  for (const [key, n] of [["F8", 60], ["Shift+F8", 58]]) {
    await page.keyboard.press(key);
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    const target = await focus();
    assert.equal(target.name, "amount", JSON.stringify(target));
    assert.equal(target.drug, "合成薬" + n);
    assert.equal(target.unit, "錠");
    await page.screenshot({path: join(out, key + "-" + file), animations: "disabled"});
    steps.push({key, ...target});
  }
  assert.deepEqual(await values(), before.map((value, i) => [57, 59].includes(i) ? "" : value));
  return steps;
}

async function repeatSearchAndEdit(form, dialog, press) {
  const amounts = () => form.locator(".rx-drug").evaluateAll(rows => rows.slice(0, 60).map(row =>
    row.querySelector('[name="amount"]').value));
  const original = await amounts(), expected = [...original];
  for (let i = 0; i < 10; i++) {
    for (const number of [11, 60]) {
      await press(form.locator(".rx-page-find"));
      await dialog.getByRole("searchbox").fill("合成薬" + number);
      await press(dialog.getByRole("button", {name: "移動", exact: true}));
      const row = form.locator(".rx-drug").nth(number - 1);
      assert(await row.locator('[name="drug_name"]').evaluate(input => document.activeElement === input));
      const amount = row.locator('[name="amount"]');
      assert.equal(await amount.inputValue(), expected[number - 1]);
      expected[number - 1] = i % 2 ? original[number - 1] : "2";
      await amount.fill(expected[number - 1]);
    }
    const view = key => form.locator('[data-rx-view="' + key + '"]:visible').first();
    await press(view(i % 2 ? "dose" : "prep"));
    await press(view("order"));
    const focused = form.locator(".rx-drug").nth(59).locator('[name="amount"]');
    assert(await focused.evaluate(field => field === document.activeElement));
    assert.deepEqual(await amounts(), expected);
  }
  assert.deepEqual(await amounts(), original);
}

async function check(browser, files, out, width, zoom) {
  const viewport = {width, height: width === 1440 ? 900 : width === 820 ? 1180 : 844};
  const context = await browser.newContext({viewport, hasTouch: width < 900, locale: "ja-JP", timezoneId: "Asia/Tokyo", serviceWorkers: "block"});
  const errors = [], reads = [], posts = [];
  try {
    const page = await context.newPage();
    page.setDefaultTimeout(5000);
    page.on("pageerror", error => errors.push(error.name));
    await context.route("**/*", route => {errors.push("unexpected network request"); return route.abort();});
    await page.clock.setFixedTime(new Date("2027-01-09T12:00:00+09:00"));
    await page.setContent(files.html);
    await page.addStyleTag({content: files.style});
    if (zoom === 200) await page.addStyleTag({content: ":root{font-size:200%}"});
    // Mount after DOMContentLoaded, so normal startup never reads a session, database or network.
    await page.addScriptTag({content: files.script});
    const rx = paper(60);
    let reason;
    await page.exposeFunction("syntheticRead", (path, params) => {
      reads.push(path);
      if (path === "hc/patient") return {patient: {patient_id: 1, name: "合成 花子", version: 2,
        allergies: {items: [], none: {}}, allergies_digest: "a".repeat(64)}};
      if (path === "hc/pharmacy/sources") return {items: [], patient_items: [], institutions: []};
      if (path === "hc/pharmacy/prescriptions" && params.part === "source-comparison") {
        if (params.id !== rx.prescription_id || params.version !== rx.version || params.patient !== 1) errors.push("target");
        return comparison(rx);
      }
      if (path === "hc/pharmacy/prescriptions") return {items: [rx], previous: [], more: false};
      if (path === "hc/pharmacy/residuals" && params.patient === 1 && params.prescription === 9)
        return reason ? unavailableStock(rx, 59, reason) : stock(rx, 59, {conflict: true});
      errors.push(path);
      throw new Error("unexpected read");
    });
    await page.exposeFunction("syntheticPost", (path, body) => {
      posts.push(path);
      if (path === "api/hc/pharmacy/prescription.preview") return rxChecked(body);
      errors.push(path);
      throw new Error("unexpected write");
    });
    await page.evaluate(record => {
      api = window.syntheticRead;
      csrfPost = window.syntheticPost;
      Object.assign(hc, {enabled: true, actor: 1, csrf: "synthetic", scope: "all", patient: 1, resident: true,
        readOnly: false, navLoaded: false, patientIdentity: {patient_id: 1, name: "合成 花子"}, patients: [], people: [],
        staff: [{staff_id: 1, name: "合成 薬剤師", active: true, qualifications: ["pharmacy.pharmacist"]}],
        meta: {write_level: "clinical_confirm", qualifications: {}, roles: {}, visit_kinds: {}, modules: [{name: "pharmacy"}]}});
      shell.setMode("patients", "register");
      shell.heading("合成 花子", "", [], [], "患者ID 1");
      const form = rxForm(1, record, () => {throw Error("unexpected save");});
      hcMain(el("section", null, "rx-register", form));
    }, rx);
    const press = async control => width < 900 ? control.tap() : control.click();
    const form = page.locator(".rx-workspace");
    await press(form.getByText("処方内容", {exact: true}));
    await press(form.locator(".rx-page-find"));
    const dialog = page.getByRole("dialog", {name: "剤・薬を探す"});
    const query = dialog.getByRole("searchbox");
    await query.fill("合成薬60");
    await query.dispatchEvent("compositionstart");
    await query.dispatchEvent("keydown", {key: "Enter", isComposing: true, bubbles: true});
    assert(await dialog.isVisible());
    await query.dispatchEvent("compositionend");
    await press(dialog.getByRole("button", {name: "移動", exact: true}));
    const last = form.locator(".rx-drug").nth(59);
    await last.waitFor();
    assert.equal(await page.evaluate(() => document.activeElement.value), "合成薬60");
    await press(last.locator(".rx-amount-detail"));
    await press(form.getByText("保存版を比較", {exact: true}).filter({visible: true}));
    const panel = form.getByRole("region", {name: "合成薬60の根拠"});
    await panel.waitFor();
    assert.match(await panel.innerText(), /原指示[\s\S]*28日分[\s\S]*保存版/);
    await press(panel.getByText("残薬調整へ", {exact: true}));
    const load = form.getByRole("button", {name: /合成薬60の残薬調整を確認/});
    assert(await load.evaluate(node => document.activeElement === node));
    await press(load);
    const warning = form.getByText(/交付と非交付の記録が一致しません/).first();
    await warning.waitFor();
    const initial = await warning.evaluate(async node => {
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      const box = node.getBoundingClientRect();
      return node.contains(document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2));
    });
    const file = `${files.commit.slice(0, 10)}-rx60-${width}-${zoom}.png`;
    if (!initial) await page.screenshot({path: join(out, "initial-" + file), animations: "disabled"});
    await warning.scrollIntoViewIfNeeded();
    await page.screenshot({path: join(out, file), animations: "disabled"});
    const layout = await warning.evaluate(node => {
      const box = node.getBoundingClientRect();
      return {overflow: document.documentElement.scrollWidth - innerWidth, top: box.top, bottom: box.bottom,
        visible: node.contains(document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2))};
    });
    const repeated = width === 1440 || width === 390 && zoom === 100;
    if (repeated) {
      for (const [state, message] of [["reserved", "他の処方で予定 14錠"], ["taken", "持ち帰り済み 14錠"]]) {
        reason = state;
        await press(form.getByRole("button", {name: /合成薬60の残薬調整を再読み込み/}));
        const note = form.locator(".rx-trial-report .hc-caution").filter({hasText: message});
        await note.waitFor();
        await page.screenshot({path: join(out, state + "-" + file), animations: "disabled"});
        assert.equal(await note.count(), 1);
        assert.match(await note.locator("..").innerText(), /60行目 合成薬60/);
      }
    }
    const keys = width >= 900 ? await keyboardRoundTrip(page, form, out, file) : [];
    if (repeated) await repeatSearchAndEdit(form, dialog, press);
    assert.deepEqual(errors, []);
    assert.equal(layout.overflow, 0);
    assert(layout.visible, "warning still obscured after scrolling");
    assert.equal(reads.filter(path => path === "hc/pharmacy/residuals").length, repeated ? 3 : 1);
    return {file, initial, ...layout, keys, editRoundTrips: repeated ? 10 : 0, reads: reads.length, previews: posts.length, writes: 0};
  } finally {
    await context.close();
  }
}

async function main([ref, out, ...widths]) {
  const files = assets(ref);
  mkdirSync(out, {recursive: true});
  const browser = await chromium.launch({channel: "chrome"});
  const results = [];
  try {
    const standard = ["1440", "1024", "900", "899", "820", "700", "699", "390", "389", "320", "390-200", "320-200"];
    for (const target of widths.length ? widths : standard) {
      const [width, zoom = 100] = target.split("-").map(Number);
      const result = await check(browser, files, out, width, zoom);
      console.log(result);
      results.push(result);
    }
    const failures = results.filter(result => !result.initial || result.keys.some(target => !target.visible)).map(r => r.file);
    writeFileSync(join(out, files.commit + ".json"),
      JSON.stringify({commit: files.commit, browser: browser.version(), results, failures}, null, 2));
    if (failures.length) {
      console.error("初期表示の警告または移動先の欄が見えません", failures);
      process.exitCode = 1;
    }
  } finally {await browser.close();}
}

main(process.argv.slice(2)).catch(error => {console.error(error); process.exitCode = 1;});
