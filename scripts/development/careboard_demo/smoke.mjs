// Exercise the real UI at its deployment path. Only the staged, static files can be requested.
import assert from "node:assert/strict";
import {parseArgs} from "node:util";
import {chromium} from "playwright-core";
import {assetName, siteBase, stagedSite} from "./asset_types.mjs";

const site = process.argv[2];
const {values} = parseArgs({args: process.argv.slice(3), options: {
  "base-path": {type: "string"},
  measure: {type: "string"}, trials: {type: "string"}, "keep-profile": {type: "string"}, "next-day": {type: "string"}
}});
const home = "https://demo.invalid" + siteBase(values["base-path"]);
const {version, types, snapshot} = stagedSite(site);
assert(version, "Missing site version");
const options = {viewport: {width: 1366, height: 850}, locale: "ja-JP", timezoneId: "Asia/Tokyo", serviceWorkers: "block"};

function observeErrors(page, errors) {
  page.setDefaultTimeout(15000);
  page.on("pageerror", error => errors.push(error.message));
  page.on("console", message => {
    if (message.type() === "error" && /Content Security Policy/i.test(message.text())) errors.push("CSP");
  });
}

// Both transports must exercise exactly the same patient, prescription, reset, map and narrow-screen actions.
async function exercise(page, reset) {
  const button = name => page.getByRole("button", {name, exact: true}).first();
  const welcome = async () => {
    await page.locator("#demo-open, #demo-retry").filter({visible: true}).first().waitFor({timeout: 95000});
    assert(await page.locator("#demo-open").isVisible(), "startup failed");
    assert((await page.title()).includes(version.tag));
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  };
  const entries = page.locator("[data-register-section=prescriptions]:visible .rx-history .rx-origin");
  const prescriptions = async count => {
    await entries.nth(count - 1).waitFor();
    assert.equal(await entries.count(), count);
    assert.match(await entries.first().innerText(), /みほん在宅クリニック/);
  };

  await welcome();
  await page.locator("[data-path=patient]").click();
  await page.locator("input[name=name]:visible").fill("見本 つばさ");
  await page.locator("input[name=phone]:visible").fill("000-0000-0000");
  await button("登録").click();
  await page.getByText("登録しました。", {exact: true}).first().waitFor();
  await page.getByText("患者ID 101", {exact: true}).filter({visible: true}).first().waitFor();

  // v1.5.1 predates the grouped search. Exercise the private header through the worker.
  if (version.tag !== "v1.5.1") {
    await button("全体検索").click();
    const search = page.getByRole("dialog", {name: "全体検索"});
    await search.getByRole("searchbox", {name: "全体検索のキーワード"}).fill("見本 つばさ");
    await search.locator(".search-hit").filter({hasText: "見本 つばさ"}).first().waitFor();
    await button("全体検索を閉じる").click();
  }

  await page.locator("#demo-help").click();
  await page.locator("[data-path=rx]").click();
  await prescriptions(3);
  await page.getByRole("button", {name: /処方を受け付ける/}).click();
  const medicine = page.getByPlaceholder("薬品名・規格", {exact: true}).first();
  await medicine.fill("見本");
  await page.getByRole("listbox", {name: "薬剤の候補"}).getByRole("option").nth(7).waitFor();
  await medicine.fill("");
  await page.getByRole("button", {name: /前回Do/}).first().click();
  // Copying checks the patient and prescription asynchronously. An edit during that read cancels the copy.
  await page.locator(".rx-origin-note").filter({hasText: /^前回 .+ から作成$/}).waitFor({state: "attached"});
  assert((await medicine.inputValue()).trim(), "previous prescription was not copied");
  const today = new Intl.DateTimeFormat("sv-SE", {timeZone: "Asia/Tokyo"}).format(new Date());
  await page.getByLabel("処方日（必須）").first().fill(today);
  await button("登録").click();
  await button("処方を登録").click();
  await prescriptions(4);

  await page.locator("#demo-reset").click();
  await button("キャンセル").click();
  await prescriptions(4);
  await page.locator("#demo-reset").click();
  await reset(() => Promise.all([
    page.waitForEvent("load", {timeout: 95000}), button("初期化する").click({timeout: 95000}),
  ]));
  await welcome();
  await page.locator("[data-path=rx]").click();
  await prescriptions(3);

  await page.locator("#demo-help").click();
  await page.locator("#demo-map[data-ready]").waitFor({timeout: 60000});
  assert.equal(await page.locator("#demo-map").getAttribute("data-ready"), "true");
  await page.locator("[data-path=visit]").click();
  const panel = page.locator(".visit-map-panel:visible").first();
  await panel.locator("summary").first().click();
  await panel.locator(".map-target").first().waitFor();
  await panel.locator("select[name=staff]").selectOption({index: 0});
  await panel.locator("select[name=population]").selectOption("patients");
  await panel.locator(".map-target").nth(72).waitFor();
  await panel.locator(".map-status").filter({hasText: /73地点\s+位置確認済み 73/}).waitFor();
  const map = panel.locator(".map-drawing:visible");
  await map.getByText(/OpenStreetMap contributors/).first().waitFor();
  await map.getByText(/地図を読み込んでいます/).waitFor({state: "hidden"});
  // The published v1.5.1 board shows the ISO date. The next release includes the weekday in Japanese.
  const edition = version.tag === "v1.5.1" ? version.map.edition : new Intl.DateTimeFormat("ja-JP", {
    year: "numeric", month: "long", day: "numeric", weekday: "short", timeZone: "UTC",
  }).format(new Date(version.map.edition));
  assert.equal(await map.locator(".map-credit").getByText(/^Geofabrik/).innerText(), `Geofabrik · ${edition} 配布`);
  assert.doesNotMatch(await map.innerText(), /取得できません|背景道路なし|背景の線はありません/);
  await panel.locator("summary").first().click();

  await page.setViewportSize({width: 390, height: 844});
  await page.locator("#demo-help").click();
  await welcome();
  await page.locator("[data-path=visit]").click();
  await page.getByRole("button", {name: /09:30.*デモ 花子/}).first().click();
  await page.getByText("訪問・業務", {exact: true}).filter({visible: true}).first().click();
  await page.getByRole("button", {name: /09:30/}).first().click();
  await page.getByRole("textbox", {name: /の訪問メモ/}).fill("見本の訪問メモ");
  await button("メモを保存").click();
  await page.getByText("保存済み", {exact: true}).filter({visible: true}).first().waitFor();
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  // A fixed navigation bar can clip its last control without widening the document.
  if (version.tag !== "v1.5.1") {
    await page.setViewportSize({width: 280, height: 640});
    const nav = page.getByRole("navigation", {name: "主な画面"});
    const primary = nav.locator(":scope > button, :scope > .nav-other > summary");
    assert.equal(await primary.count(), 6);
    assert(await primary.evaluateAll(items => items.every(item => {
      const rect = item.getBoundingClientRect();
      return rect.left >= 0 && rect.right <= innerWidth && rect.width >= 44 && rect.height >= 44;
    })), "all mobile navigation targets fit and stay tappable");
    await nav.locator(".nav-other > summary").click();
    await nav.locator(".nav-other-list").waitFor({state: "visible"});
    await page.keyboard.press("Escape");
    await nav.locator(".nav-other-list").waitFor({state: "hidden"});
  }
}

async function isolatedSmoke() {
  const files = snapshot(), errors = [];
  const browser = await chromium.launch({channel: "chrome", headless: true});
  try {
    const context = await browser.newContext(options);
    await context.route("**/*", route => {
      const req = route.request();
      const name = assetName(req.url(), home, types);
      if (req.method() !== "GET" || !files.has(name)) {
        errors.push("unexpected network request");
        return route.abort();
      }
      return route.fulfill({body: files.get(name), contentType: types.get(name)});
    });
    const page = await context.newPage();
    observeErrors(page, errors);
    await page.goto(home, {timeout: 95000});
    await exercise(page, action => action());
    // A print preview hides the address, including the project prefix, until the user closes it.
    const icon = await page.evaluate(() => {
      const original = location.href;
      history.replaceState(null, "", "/");
      try {
        return document.querySelector('link[rel="icon"]').href;
      } finally {
        history.replaceState(null, "", original);
      }
    });
    assert.equal(icon, new URL("demo.svg", home).href);
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

if (values.measure) {
  const {measureBrowser} = await import("./measure_browser.mjs");
  await measureBrowser({site, version, options, exercise, observeErrors, values});
} else {
  assert(Object.keys(values).every(key => key === "base-path"), "measurement options require --measure FILE");
  await isolatedSmoke();
}
console.log(version.tag, values["next-day"] ? "OK: next-day, UI-only update" :
  "OK: patient, drug search, prescription, reset, map, mobile visit, static requests only");
