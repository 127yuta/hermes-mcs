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
const LARGE = ["seed", "map", "runtime"];

/** Roles of the files that a browser holding `before` still lacks for `after`. */
export function changedRoles(before, after) {
  return [...new Set([...after.assets].filter(([name]) => !before.assets.has(name)).map(([, asset]) => asset.role))].sort();
}

/** Large files may be sent only when they changed; what changed must really have been sent. */
export function judge(cost, changed, large = LARGE) {
  for (const role of large) {
    if (changed.includes(role)) assert(cost[role].bodyBytes > 0, `${role} was not downloaded again`);
    else assert.equal(cost[role].bodyBytes, 0, `${role} was downloaded again`);
  }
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
  const visit = async (name, navigate, {target = page, changed = [], large = LARGE, work} = {}) => {
    const from = server.entries.length;
    try {
      await navigate(target);
      const actions = demo(target);
      await actions.ready();
      await actions.isInitial();
      await actions.showMap();
      await actions.help();
      const cost = usage(server.entries.slice(from), server.site);
      report.visits.push({name, roles: cost});
      judge(cost, changed, large);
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
    await visit("初回", goto, {changed: LARGE, work: async actions => {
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
      assert(expected ? changed.includes(expected) : !changed.some(role => LARGE.includes(role)), `${name} is not the expected variant`);
      server.switchTo(site);
      await visit(`更新: ${name}`, goto, {changed});
      server.switchTo(base);
      await visit(`戻す: ${name}`, goto);
    }

    await damage(page, base, "map");
    // The browser may still hold an intact copy, so the server need not see the repair.
    await visit("保存した地図の破損", goto, {large: ["seed", "runtime"], work: async () => {
      const kept = await storage(page, base, variants.seed, variants.map);
      assert(kept.includes("map") && kept.includes("seed") && kept.length <= 4, "the damaged file was not replaced");
    }});
    await context.close();

    await start("other");
    await visit("別の端末", goto, {changed: LARGE});
    await context.close();

    // The release changes while a visitor who has not opened the map yet is still using the previous one.
    await start("open");
    await goto(page);
    await demo().ready();
    server.switchTo(variants.map);
    await page.locator("[data-path=visit]").click();
    await page.locator(".visit-map-panel:visible summary").first().click();
    await page.locator("#demo-notice[data-kind=map-missing]").waitFor({timeout: 30000});
    await visit("利用中の更新", async () => {
      await Promise.all([page.waitForEvent("load", {timeout: 95000}), page.locator("#demo-notice-action").click()]);
    }, {changed: ["map"], large: ["seed", "map"]});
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
