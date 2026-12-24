// Measure the existing smoke flow on a real loopback origin with Chrome's normal HTTP cache.
import assert from "node:assert/strict";
import {closeSync, openSync, writeFileSync} from "node:fs";
import {arch, cpus, platform, release, totalmem} from "node:os";
import {chromium} from "playwright-core";
import {navigateAndObserve, observeStartup} from "./measure_probe.mjs";
import {resumeInfo, settings, trialProfile} from "./measure_profile.mjs";
import {summarize, traffic} from "./measure_results.mjs";
import {startServer} from "./measure_server.mjs";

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

async function runSession(profile, server, config, report, prior, trial, first) {
  const {options, exercise, observeErrors} = config;
  const context = await chromium.launchPersistentContext(profile.chrome, {
    ...options, headless: true, channel: "chrome",
    args: ["--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1", "--disable-background-networking", "--no-proxy-server"],
  });
  const errors = [];
  try {
    const browser = context.browser().version();
    report.environment.chrome ??= browser;
    assert.equal(browser, prior?.browser ?? report.environment.chrome, "Chrome version changed between runs");
    const page = context.pages()[0];
    observeErrors(page, errors);
    context.on("request", request => {
      if (request.method() !== "GET" || !request.url().startsWith(server.home)) errors.push("external request");
    });
    await context.addInitScript(observeStartup);
    const cache = await cacheEvidence(context, page, server.home);
    const record = async (scenario, navigate) => {
      const from = server.entries.length, event = cache.length;
      const row = await navigateAndObserve(page, navigate);
      const entries = server.entries.slice(from);
      const counts = traffic(entries, cache.slice(event), server.files);
      if (scenario === "ui-only") {
        const css = server.files.find(file => file.path === "workspace.css");
        row.uiDownloaded = entries.some(entry => entry.name === css.path && entry.sha256 === css.sha256 &&
          entry.outcome === "completed" && entry.status === 200 && entry.method === "GET" && entry.bodyBytes === css.bytes);
      }
      report.samples.push({trial, scenario, ...row, traffic: counts});
      assert.equal(row.startup, "ready", scenario + " startup: " + row.startup);
      assert.equal(row.map, "ready", scenario + " map: " + row.map);
      if (scenario === "ui-only") assert(row.uiDownloaded, "updated stylesheet transfer unconfirmed");
      assert([row.chatsMs, row.workerReadyMs, row.interactiveMs, row.mapReadyMs].every(Number.isFinite),
        "startup observations incomplete");
      assert.equal(errors.length, 0, "unexpected traffic, console or page error");
    };
    const goto = () => page.goto(server.home, {timeout: 95000});
    const reload = () => page.reload({timeout: 95000});
    if (first) {
      await record("cold", goto);
      await record("reload", reload);
      await exercise(page, action => record("reset", action));
      report.smokeTrials++;
    } else {
      await record(prior ? "next-day" : "restart", goto);
      // Keep the original stylesheet cached until the actual next-day run.
      if (prior || !config.values["keep-profile"]) {
        server.updateUI();
        try {
          await record("ui-only", reload);
        } finally {
          server.updateUI();
        }
      }
    }
    assert.equal(errors.length, 0, "unexpected traffic, console or page error");
  } finally {
    await context.close();
  }
}

export async function measureBrowser(config) {
  const {site, version, values, options} = config;
  const test = settings(site, values);
  const prior = test.resume ? resumeInfo(test.root) : null;
  const started = Date.now();
  const report = {
    schema: 1, tag: version.tag, commit: version.commit, status: "failed", smokeTrials: 0,
    environment: {device: "desktop", platform: platform(), os: release(), arch: arch(), cpu: cpus()[0]?.model,
      logicalCpus: cpus().length, memory: totalmem(), headless: true, viewport: options.viewport,
      network: "HTTP loopback", cpuThrottle: false, cache: "normal", timeZone: options.timezoneId,
      elapsedSinceFirstMs: prior ? started - prior.started : null},
    samples: [],
  };
  const output = openSync(test.report, "wx", 0o600);
  try {
    const server = await startServer(site, {port: prior?.port});
    try {
      report.environment.cacheControl = server.cacheControl;
      for (let trial = 1; trial <= test.trials; trial++) {
        const profile = trialProfile(test, server, prior);
        try {
          if (!prior) await runSession(profile, server, config, report, prior, trial, true);
          await runSession(profile, server, config, report, prior, trial, false);
          profile.finish(started, report.environment.chrome);
        } finally {
          profile.close();
        }
      }
      assert(server.entries.every(entry => entry.outcome === "completed" && entry.method === "GET" && entry.name),
        "unexpected HTTP request or incomplete response");
    } finally {
      await server.close();
    }
    report.status = "passed";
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
