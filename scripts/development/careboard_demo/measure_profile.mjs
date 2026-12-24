// Only a fresh, private Chrome folder created by this tool can be resumed for a next-day run.
import assert from "node:assert/strict";
import {createHash} from "node:crypto";
import {lstatSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync} from "node:fs";
import {tmpdir} from "node:os";
import {basename, dirname, join, relative, resolve, sep} from "node:path";

export function outside(site, target) {
  const name = resolve(target);
  const path = join(realpathSync(dirname(name)), basename(name));
  assert(relative(realpathSync(site), path).startsWith(".." + sep), "measurement files must be outside the site");
  return path;
}

export function settings(site, values) {
  const count = values.trials ?? "1";
  assert(/^(?:[1-9]|10)$/.test(count), "--trials must be 1 to 10");
  const keep = values["keep-profile"], resume = values["next-day"];
  assert(!(keep !== undefined && resume !== undefined), "choose one profile option");
  const requested = keep ?? resume;
  if (requested !== undefined) {
    assert(requested.length && count === "1", "retained profiles require one trial and a directory");
  }
  return {report: outside(site, values.measure), trials: Number(count),
    root: requested === undefined ? null : outside(site, requested), resume: resume !== undefined};
}

const marker = "careboard-test.json";
const dateInTokyo = new Intl.DateTimeFormat("sv-SE", {timeZone: "Asia/Tokyo"});
const calendarDay = ms => Date.parse(dateInTokyo.format(ms) + "T00:00:00Z");
const digest = files => createHash("sha256").update(JSON.stringify(files)).digest("hex");

export function resumeInfo(root, now = Date.now()) {
  for (const path of [root, join(root, "chrome")]) {
    const stat = lstatSync(path);
    assert(stat.isDirectory() && stat.uid === process.getuid() && (stat.mode & 0o077) === 0, "expected a private test folder");
  }
  const file = join(root, marker);
  assert(lstatSync(file).isFile(), "expected a test profile marker");
  const info = JSON.parse(readFileSync(file, "utf8"));
  assert([1, 2].includes(info.schema) && Number.isInteger(info.port) && info.port > 1023 && info.port <= 65535);
  assert(Number.isFinite(info.started) && calendarDay(now) - calendarDay(info.started) === 86400000,
    "requires the next calendar date in Asia/Tokyo");
  return info;
}

export function trialProfile(settings, server, prior) {
  const {home, files} = server;
  const fingerprint = digest({home, files});
  if (prior) {
    // The original measurement server supported only this project URL.
    if (prior.schema === 1) assert.equal(home, "http://127.0.0.1:" + prior.port + "/hermes-mcs/", "resume with the exact same site");
    assert.equal(prior.fingerprint, prior.schema === 1 ? digest(files) : fingerprint, "resume with the exact same site");
  }
  const root = settings.root ?? mkdtempSync(join(tmpdir(), "careboard-"));
  if (settings.root && !prior) mkdirSync(root, {mode: 0o700});
  const chrome = join(root, "chrome");
  if (!prior) mkdirSync(chrome, {mode: 0o700});
  return {
    chrome,
    finish(started, browser) {
      if (settings.root && !prior) {
        const info = {schema: 2, started, browser, port: Number(new URL(home).port), fingerprint};
        writeFileSync(join(root, marker), JSON.stringify(info), {flag: "wx", mode: 0o600});
      }
    },
    close() {
      if (!settings.root) rmSync(root, {force: true, recursive: true});
    },
  };
}
