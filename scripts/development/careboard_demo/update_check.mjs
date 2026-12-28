// Prove what a returning visitor downloads again: after a reset, after each kind of update, and after going back.
import assert from "node:assert/strict";
import {mkdtempSync, rmSync, writeFileSync} from "node:fs";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {parseArgs} from "node:util";
import {board, contextOptions, explain, observe, storage} from "./exercise.mjs";
import {usage} from "./measure_results.mjs";
import {readSite} from "./site.mjs";
import {startServer} from "./site_server.mjs";

// The role whose files each variant changes. Its own release label is all that "tag" changes.
const VARIANTS = {ui: "ui", python: "office", seed: "seed", map: "map", runtime: "runtime", tag: null};
const KEPT = ["seed", "map"];
const LARGE = [...KEPT, "runtime"];
const missingFiles = (before, after) => [...after.assets].filter(([name]) => !before?.assets.has(name));

/** Roles of the files that a browser holding `before` still lacks for `after`. */
export function changedRoles(before, after) {
  return [...new Set(missingFiles(before, after).map(([, asset]) => asset.role))].sort();
}

/** Large files may be sent only when they changed; what changed must really have been sent. */
export function judge(cost, changed, large = LARGE) {
  for (const role of large) {
    if (changed.includes(role)) assert(cost[role].bodyBytes > 0, `${role} was not downloaded again`);
    else assert.equal(cost[role].bodyBytes, 0, `${role} was downloaded again`);
  }
}

// A role total alone cannot tell a changed file from a second delivery of its unchanged neighbour.
// The current site has one map. If a build has several, each immutable URL must pass independently.
export function judgeKept(entries, retained, site, large = LARGE) {
  const checked = role => KEPT.includes(role) && large.includes(role);
  const missing = new Map(missingFiles(retained, site).filter(([, asset]) => checked(asset.role)));
  for (const {name, method, outcome, status, bodyBytes} of entries) {
    const role = site.assets.get(name)?.role;
    if (!checked(role)) continue;
    assert(method === "GET" && outcome === "completed", `${role} transfer incomplete`);
    if (status === 304 && bodyBytes === 0) continue;
    assert(missing.has(name), `${role} file was downloaded again`);
    assert(status === 200 && bodyBytes === missing.get(name).bytes, `${role} file was not delivered in full`);
    missing.delete(name);
  }
  assert.equal(missing.size, 0, "missing initial data or map files were not delivered");
}

// storage() verifies the digest of every stored URL. Also require every expected file, including the rollback copy.
async function checkStorage(page, ...sites) {
  const assets = new Map(sites.flatMap(site => [...site.assets]));
  const expected = [...assets.values()].map(asset => asset.role).filter(role => KEPT.includes(role));
  assert.deepEqual(await storage(page, ...sites), expected.sort(), "the verified initial assets were not retained");
}

async function open(profile, name) {
  const {chromium, webkit} = await import("playwright-core");
  return name === "webkit" ? webkit.launchPersistentContext(profile, contextOptions)
    : chromium.launchPersistentContext(profile, {...contextOptions, channel: "chrome"});
}

async function run(base, variants, browser, report) {
  const root = mkdtempSync(join(tmpdir(), "careboard-update-"));
  const server = await startServer(base), all = [base, ...Object.values(variants)];
  let context, watched, page;
  const start = async profile => {
    context = await open(join(root, profile), browser);
    watched = observe(context, server.home, ...all);
    page = context.pages()[0] ?? await context.newPage();
  };
  const healthy = () => assert.equal(watched.errors.length, 0, "unexpected browser events: " + [...new Set(watched.errors)].join(", "));
  const demo = (target = page) => board(target, server.site.version, base.version.tag);
  const goto = target => target.goto(server.home, {timeout: 95000});
  // Every visit opens the map, because a visit that never needs it proves nothing about reuse.
  const visit = async (name, navigate, {target = page, retained = base, large = LARGE, work} = {}) => {
    const from = server.entries.length;
    try {
      await navigate(target);
      const actions = demo(target);
      await actions.ready();
      await actions.isInitial();
      await actions.showMap();
      await actions.help();
      const entries = server.entries.slice(from), cost = usage(entries, server.site);
      report.visits.push({name, roles: cost});
      judge(cost, changedRoles(retained, server.site), large);
      judgeKept(entries, retained, server.site, large);
      await work?.(actions);
      healthy();
    } catch (error) {
      error.step = [name, error.step].filter(Boolean).join(" / ");
      throw error;
    }
  };
  // Damage the exact cached asset of `site` for `role` (not an older rollback entry).
  const damage = (target, site, role) => {
    const name = Object.entries(site.manifest.assets).find(([, asset]) => asset.role === role)[0];
    return target.evaluate(async suffix => {
      const cache = await caches.open("careboard-assets-1");
      const request = (await cache.keys()).find(({url}) => url.endsWith("/" + suffix));
      if (!request) throw new Error("cached asset not found: " + suffix);
      await cache.put(request, new Response("damaged"));
    }, name);
  };

  try {
    await start("main");
    await visit("初回", goto, {retained: null, work: async actions => {
      await checkStorage(page, base);
      await actions.addPrescription();
      await actions.saveMemo();
    }});
    await visit("初期化", () => demo().reset());
    await visit("再読み込み", target => target.reload({timeout: 95000}));
    const tab = await context.newPage();
    await visit("別のタブ", goto, {target: tab});
    await tab.close();
    await context.close();
    await start("main");
    await visit("ブラウザの再起動", goto);

    for (const [name, site] of Object.entries(variants)) {
      const changed = changedRoles(base, site), expected = VARIANTS[name];
      assert.deepEqual(changed.filter(role => role !== "manifest"), expected ? [expected] : [],
        `${name} is not the expected variant`);
      server.switchTo(site);
      await visit(`更新: ${name}`, goto);
      server.switchTo(base);
      await visit(`戻す: ${name}`, goto);
    }

    await damage(page, base, "map");
    // The browser may still hold an intact copy, so the server need not see the repair.
    await visit("保存した地図の破損", goto, {large: ["seed", "runtime"],
      work: () => checkStorage(page, base, variants.seed, variants.map)});
    await context.close();

    await start("other");
    await visit("別の端末", goto, {retained: null});
    await context.close();

    // The release changes while a visitor who has not opened the map yet is still using the previous one.
    await start("open");
    await goto(page);
    await demo().ready();
    server.switchTo(variants.map);
    await page.locator("[data-path=visit]").click();
    await page.locator(".visit-map-panel:visible summary").first().click();
    await page.locator("#demo-notice[data-kind=map-missing]").waitFor({timeout: 30000});
    // This profile never received the old map. Even a file shared by both versions would be missing.
    const retained = {assets: new Map([...base.assets].filter(([, asset]) => asset.role === "seed"))};
    await visit("利用中の更新", async () => {
      await Promise.all([page.waitForEvent("load", {timeout: 95000}), page.locator("#demo-notice-action").click()]);
    }, {retained, large: KEPT});
  } finally {
    await context?.close();
    await server.close();
    rmSync(root, {recursive: true, force: true});
  }
}

async function main() {
  const {values, positionals} = parseArgs({allowPositionals: true, options: {
    browser: {type: "string", default: "chrome"}, output: {type: "string"},
  }});
  assert(positionals.length === 2 && ["chrome", "webkit"].includes(values.browser),
    "Usage: update_check.mjs SITE VARIANTS_DIR [--browser chrome|webkit] [--output FILE]");
  const base = readSite(positionals[0]);
  const variants = Object.fromEntries(Object.keys(VARIANTS).map(name => [name, readSite(join(positionals[1], name))]));
  const report = {schema: 1, state: "failed", browser: values.browser, tag: base.version.tag, commit: base.version.commit, visits: []};
  try {
    await run(base, variants, values.browser, report);
    report.state = "passed";
    console.log(`合格: ${base.version.tag} / ${values.browser} / ${report.visits.length}回の訪問`);
  } finally {
    if (values.output) writeFileSync(values.output, JSON.stringify(report, null, 1) + "\n");
  }
}

if (import.meta.main ?? process.argv[1] === import.meta.filename) {
  await main().catch(error => {
    console.error("失敗: " + explain(error));
    process.exitCode = 1;
  });
}
