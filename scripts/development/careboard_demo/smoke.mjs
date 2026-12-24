// Exercise the real UI at its project path. Only the staged, static files can be requested.
import assert from "node:assert/strict";
import {readFileSync, readdirSync} from "node:fs";
import {join, extname} from "node:path";
import {chromium} from "playwright-core";

const site = process.argv[2];
const home = "https://demo.invalid/hermes-mcs/";
const files = new Set(readdirSync(site));
const version = JSON.parse(readFileSync(join(site, "version.json")));
const types = {".js": "text/javascript", ".mjs": "text/javascript", ".wasm": "application/wasm",
  ".css": "text/css", ".html": "text/html;charset=utf-8", ".json": "application/json",
  ".svg": "image/svg+xml", ".png": "image/png", ".zip": "application/zip"};
const errors = [];
const browser = await chromium.launch({channel: "chrome", headless: true});

try {
  const context = await browser.newContext({viewport: {width: 1366, height: 850}, locale: "ja-JP",
    timezoneId: "Asia/Tokyo", serviceWorkers: "block"});
  await context.route("**/*", route => {
    const req = route.request();
    const name = req.url().slice(home.length) || "index.html";
    if (!req.url().startsWith(home) || req.method() !== "GET" || !files.has(name)) {
      errors.push("unexpected network request");
      return route.abort();
    }
    return route.fulfill({path: join(site, name), contentType: types[extname(name)]});
  });
  const page = await context.newPage();
  page.setDefaultTimeout(15000);
  page.on("pageerror", error => errors.push(error.message));
  page.on("console", message => {
    if (message.type() === "error" && /Content Security Policy/i.test(message.text())) errors.push("CSP");
  });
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

  await page.goto(home);
  await welcome();
  await page.locator("[data-path=patient]").click();
  await page.locator("input[name=name]:visible").fill("見本 つばさ");
  await page.locator("input[name=phone]:visible").fill("000-0000-0000");
  await button("登録").click();
  await page.getByText("登録しました。", {exact: true}).first().waitFor();
  await page.getByText("患者ID 13", {exact: true}).filter({visible: true}).first().waitFor();

  await page.locator("#demo-help").click();
  await page.locator("[data-path=rx]").click();
  await prescriptions(2);
  await page.getByRole("button", {name: /処方を受け付ける/}).click();
  const medicine = page.getByPlaceholder("薬品名・規格", {exact: true}).first();
  await medicine.fill("見本");
  await page.getByRole("listbox", {name: "薬剤の候補"}).getByRole("option").nth(7).waitFor();
  await medicine.fill("");
  await page.getByRole("button", {name: /前回Do/}).first().click();
  const today = new Intl.DateTimeFormat("sv-SE", {timeZone: "Asia/Tokyo"}).format(new Date());
  await page.getByLabel("処方日（必須）").first().fill(today);
  await button("登録").click();
  await button("処方を登録").click();
  await prescriptions(3);

  await page.locator("#demo-reset").click();
  await button("キャンセル").click();
  await prescriptions(3);
  await page.locator("#demo-reset").click();
  await Promise.all([page.waitForEvent("load"), button("初期化する").click()]);
  await welcome();
  await page.locator("[data-path=rx]").click();
  await prescriptions(2);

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
  assert.deepEqual(errors, []);
  console.log(version.tag, "OK: patient, drug search, prescription, reset, mobile visit, static requests only");
} finally {
  await browser.close();
}
