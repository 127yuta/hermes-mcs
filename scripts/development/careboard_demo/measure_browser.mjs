// Measure the smoke flow on a real loopback origin with Chrome's normal HTTP cache.
import assert from "node:assert/strict";
import {closeSync, openSync, writeFileSync} from "node:fs";
import {arch, cpus, platform, release, totalmem} from "node:os";
import {chromium} from "playwright-core";
import {board, contextOptions, exercise, observe} from "./exercise.mjs";
import {navigateAndObserve, observeStartup, verifyIsolation} from "./measure_probe.mjs";
import {resumeInfo, settings, trialProfile} from "./measure_profile.mjs";
import {summarize, traffic} from "./measure_results.mjs";
import {readSite, withStyle} from "./site.mjs";
import {startServer} from "./site_server.mjs";

async function cacheEvidence(context, page, home) {
  const cdp = await context.newCDPSession(page);
  const requests = new Map(), events = [];
  cdp.on("Network.requestWillBeSent", ({requestId, request}) => {
    if (!request.url.startsWith(home)) return;
    const name = request.url.slice(home.length).split("?", 1)[0] || "index.html";
    const entry = {name, disk: false, cached: false};
    requests.set(requestId, entry);
    events.push(entry);
  });
  cdp.on("Network.requestServedFromCache", ({requestId}) => {
    const entry = requests.get(requestId);
    if (entry) entry.cached = true;
  });
  cdp.on("Network.responseReceived", ({requestId, response}) => {
    const entry = requests.get(requestId);
    if (entry) entry.disk = response.fromDiskCache === true;
    requests.delete(requestId);
  });
  await cdp.send("Network.enable");
  return events;
}

async function runSession(profile, server, {site, values}, report, prior, trial, first) {
  const context = await chromium.launchPersistentContext(profile.chrome, {
    ...contextOptions, headless: true, channel: "chrome",
    args: ["--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1", "--disable-background-networking", "--no-proxy-server"],
  });
  try {
    const browser = context.browser().version();
    report.environment.chrome ??= browser;
    assert.equal(browser, prior?.browser ?? report.environment.chrome, "Chrome version changed between runs");
    const page = context.pages()[0];
    const updated = withStyle(site);
    const {errors} = observe(context, server.home, site, updated);
    const demo = board(page, site.version);
    const useMap = async () => {
      await demo.showMap();
      await demo.help();
    };
    const workerURL = server.home + server.site.measurementWorker;
    await context.addInitScript(observeStartup, workerURL);
    const cache = await cacheEvidence(context, page, server.home);
    const record = async (scenario, navigate) => {
      const from = server.entries.length, event = cache.length;
      const row = await navigateAndObserve(page, navigate, useMap);
      const entries = server.entries.slice(from);
      const counts = traffic(entries, cache.slice(event), server.site);
      if (scenario === "ui-only") row.uiDownloaded = counts.roles.ui.deliveries > 0;
      report.samples.push({trial, scenario, ...row, traffic: counts});
      assert.equal(row.startup, "ready", scenario + " startup: " + row.startup);
      assert.equal(row.map, "ready", scenario + " map: " + row.map);
      await verifyIsolation(page, workerURL, row);
      if (scenario === "ui-only") assert(row.uiDownloaded, "updated stylesheet transfer unconfirmed");
      assert([row.chatsMs, row.workerReadyMs, row.interactiveMs, row.mapMs].every(Number.isFinite),
        "startup observations incomplete");
      assert.equal(errors.length, 0, "unexpected traffic, console or page error");
    };
    const goto = () => page.goto(server.home, {timeout: 95000});
    const reload = () => page.reload({timeout: 95000});
    if (first) {
      await record("cold", goto);
      await record("reload", reload);
      await exercise(page, {site, home: server.home, reset: action => record("reset", action)});
      report.smokeTrials++;
    } else {
      await record(prior ? "next-day" : "restart", goto);
      // Keep the original stylesheet cached until the actual next-day run.
      if (prior || !values["keep-profile"]) {
        server.switchTo(updated);
        try {
          await record("ui-only", reload);
        } finally {
          server.switchTo(site);
        }
      }
    }
    assert.equal(errors.length, 0, "unexpected traffic, console or page error");
  } finally {
    await context.close();
  }
}

export async function measureBrowser(values) {
  const site = readSite(values.site), {version} = site;
  const test = settings(values.site, values);
  const prior = test.resume ? resumeInfo(test.root) : null;
  const started = Date.now();
  const report = {
    schema: 2, tag: version.tag, commit: version.commit, status: "failed", smokeTrials: 0,
    environment: {device: "desktop", platform: platform(), os: release(), arch: arch(), cpu: cpus()[0]?.model,
      logicalCpus: cpus().length, memory: totalmem(), headless: true, viewport: contextOptions.viewport,
      network: "HTTP loopback", cpuThrottle: false, cache: "normal", timeZone: contextOptions.timezoneId,
      elapsedSinceFirstMs: prior ? started - prior.started : null},
    samples: [],
  };
  const output = openSync(test.report, "wx", 0o600);
  try {
    const server = await startServer(site, {port: prior?.port, basePath: values["base-path"], measureMemory: true});
    try {
      for (let trial = 1; trial <= test.trials; trial++) {
        const profile = trialProfile(test, server, prior);
        try {
          if (!prior) await runSession(profile, server, {site, values}, report, prior, trial, true);
          await runSession(profile, server, {site, values}, report, prior, trial, false);
          profile.finish(started, report.environment.chrome);
        } finally {
          profile.close();
        }
      }
      const bad = server.entries.filter(entry => !(entry.outcome === "completed" && entry.method === "GET" && entry.name));
      assert(bad.length === 0, "unexpected HTTP request or incomplete response: " +
        JSON.stringify(bad.map(({name, method, status, outcome, role}) => ({name, method, status, outcome, role}))));
    } finally {
      await server.close();
    }
    report.status = "passed";
    return version;
  } finally {
    try {
      report.scenarios = summarize(report.samples);
      report.durationMs = Date.now() - started;
      writeFileSync(output, JSON.stringify(report, null, 2) + "\n");
    } finally {
      closeSync(output);
    }
  }
}
