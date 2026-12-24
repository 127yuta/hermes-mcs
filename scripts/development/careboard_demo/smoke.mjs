// Exercise the real UI in a browser. Only the published, static files of one release can be requested.
import assert from "node:assert/strict";
import {mkdtempSync, rmSync} from "node:fs";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {parseArgs} from "node:util";
import {assetName, contextOptions, exercise, explain, observe} from "./exercise.mjs";
import {AGENT, published, refused, Undecided} from "./http_check.mjs";
import {readSite, siteBase} from "./site.mjs";
import {locate, prepare, respond, startServer} from "./site_server.mjs";

const UNKNOWN = 75;

function options() {
  const {values, positionals} = parseArgs({allowPositionals: true, options: {
    "base-path": {type: "string"}, browser: {type: "string", default: "chrome"}, server: {type: "string"}, url: {type: "string"},
    measure: {type: "string"}, trials: {type: "string"}, "keep-profile": {type: "string"}, "next-day": {type: "string"},
  }});
  const {url, server, browser, measure} = values;
  assert(["chrome", "webkit"].includes(browser), "--browser must be chrome or webkit");
  assert(positionals.length === 1 || (url && !positionals.length), "expected one SITE, or --url");
  assert(!server || ["intercept", "node", "wrangler"].includes(server), "--server must be intercept, node or wrangler");
  assert(!url || !(server || values["base-path"]), "--url cannot be combined with --server or --base-path");
  assert(server !== "wrangler" || siteBase(values["base-path"]) === "/", "wrangler serves only /");
  assert(measure ? browser === "chrome" && !server && !url
    : !["trials", "keep-profile", "next-day"].some(key => values[key]), "measurement options need --measure FILE, Chrome and SITE");
  return {...values, site: positionals[0]};
}

/** Where the browser finds the release: its address, its description and how to release the resources. */
async function transport({site: path, server = "intercept", url, "base-path": basePath}) {
  if (url) {
    const home = new URL(url).href.replace(/\/?$/, "/");
    return {home, site: await published(home), stop() {}};
  }
  const site = readSite(path);
  if (server === "node") {
    const {home, close} = await startServer(site, {basePath});
    return {home, site, stop: close};
  }
  if (server === "wrangler") {
    const {url: home, stop} = await (await import("./cloudflare/local.mjs")).serve(path);
    return {home, site, stop};
  }
  const base = siteBase(basePath), home = "https://demo.invalid" + base, ready = prepare(site);
  return {home, site, stop() {}, route: route => {
    const request = route.request(), address = new URL(request.url());
    if (assetName(request.url(), home, site) === null) return route.abort();
    return route.fulfill(respond(ready, {...locate(address.pathname + address.search, base), method: request.method()}));
  }};
}

export async function launch(name) {
  const {chromium, webkit} = await import("playwright-core");
  try {
    return name === "webkit" ? await webkit.launch() : await chromium.launch({channel: "chrome"});
  } catch { throw new Undecided("the browser did not start"); }
}

// The public address must be able to tell this check from a visitor, and may refuse a headless browser.
async function userAgent(browser) {
  const page = await browser.newPage();
  const agent = await page.evaluate(() => navigator.userAgent);
  await page.close();
  return agent.replace("HeadlessChrome", "Chrome") + " " + AGENT;
}

export function classify(error, {url, seen}) {
  // A lost connection to the public address says nothing about the release, unless the page itself already failed a rule.
  if (url && seen?.interrupted && !seen.errors.length && !(error instanceof Undecided)) return new Undecided(explain(error));
  error.events = seen?.errors;
  return error;
}

async function openContext(name, options) {
  if (name !== "webkit") {
    const browser = await launch(name);
    const context = await browser.newContext({...contextOptions, ...(options.url && {userAgent: await userAgent(browser)})});
    return {context, close: () => browser.close()};
  }
  // Playwright WebKit's ephemeral newContext clears Cache Storage on reload under COOP; a temporary profile matches Safari.
  const {webkit} = await import("playwright-core");
  const profile = mkdtempSync(join(tmpdir(), "careboard-smoke-"));
  let context;
  try {
    context = await webkit.launchPersistentContext(profile, contextOptions);
  } catch {
    rmSync(profile, {recursive: true, force: true});
    throw new Undecided("the browser did not start");
  }
  return {context, close: async () => {
    try { await context.close(); } finally { rmSync(profile, {recursive: true, force: true}); }
  }};
}

async function smoke(values) {
  const {home, site, route, stop} = await transport(values);
  let closeBrowser, seen;
  try {
    const opened = await openContext(values.browser, values);
    const {context} = opened;
    closeBrowser = opened.close;
    seen = observe(context, home, site);
    if (route) await context.route("**/*", route);
    const page = context.pages()[0] ?? await context.newPage();
    const reply = await page.goto(home, {timeout: 95000});
    if (refused(reply.status())) throw new Undecided("refused");
    await exercise(page, {site, home, requests: seen.requests});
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
    assert(/^assets\/shell\/[0-9a-f]{64}\/demo\.svg$/.test(assetName(icon, home, site)), "the icon address changed");
    assert.equal(seen.errors.length, 0, "unexpected browser events");
    return site.version;
  } catch (error) {
    throw classify(error, {url: values.url, seen});
  } finally {
    try {
      await closeBrowser?.();
    } finally {
      await stop();
    }
  }
}

export const exitCode = error => error instanceof Undecided ? UNKNOWN : 1;

async function main() {
  let values;
  try {
    values = options();
  } catch (error) {
    console.error(error.message);
    return 2;
  }
  const place = `${values.browser} / ${values.url ? "url" : values.measure ? "measure" : values.server ?? "intercept"}`;
  try {
    const version = values.measure ? await (await import("./measure_browser.mjs")).measureBrowser(values) : await smoke(values);
    console.log(`合格: ${version.tag} / ${place}`);
    return 0;
  } catch (error) {
    const events = [...new Set(error.events ?? [])].join(", ");
    console.error(`${error instanceof Undecided ? "判定不能" : "失敗"}: ${place} / ${explain(error)}${events && ` / ${events}`}`);
    return exitCode(error);
  }
}

if (import.meta.main ?? process.argv[1] === import.meta.filename) process.exitCode = await main();
