import assert from "node:assert/strict";
import {createHash} from "node:crypto";
import {existsSync, mkdirSync, mkdtempSync, rmSync, symlinkSync} from "node:fs";
import {tmpdir} from "node:os";
import {join} from "node:path";
import test from "node:test";
import {resumeInfo, settings, trialProfile} from "./measure_profile.mjs";

function fixture(t) {
  const dir = mkdtempSync(join(tmpdir(), "board-profile-test-"));
  t.after(() => rmSync(dir, {force: true, recursive: true}));
  const site = join(dir, "site"), root = join(dir, "fresh"), report = join(dir, "measurement.json");
  mkdirSync(site);
  const server = {home: "http://127.0.0.1:31234/hermes-mcs/", files: [{path: "sample", sha256: "a", bytes: 4}]};
  return {dir, site, root, report, server};
}

test("reports and retained browser profiles stay outside the site, even through an alias", t => {
  const {dir, site, root, report} = fixture(t);
  const alias = join(dir, "alias");
  symlinkSync(site, alias, "dir");
  for (const path of [site, join(site, "file"), join(alias, "file")]) {
    assert.throws(() => settings(site, {measure: path}));
    assert.throws(() => settings(site, {measure: report, "keep-profile": path}));
  }
  for (const trials of ["0", "11", "-1", "1.5", "ten"]) assert.throws(() => settings(site, {measure: report, trials}));
  assert.throws(() => settings(site, {measure: report, "keep-profile": root, trials: "2"}));
  assert.throws(() => settings(site, {measure: report, "keep-profile": root, "next-day": root}));
});

test("temporary profiles are distinct, are removed, and never reuse an existing user directory", t => {
  const {dir, site, report, server} = fixture(t);
  const options = settings(site, {measure: report, trials: "2"});
  const a = trialProfile(options, server), b = trialProfile(options, server);
  try {
    assert.notEqual(a.chrome, b.chrome);
    assert(existsSync(a.chrome) && existsSync(b.chrome));
  } finally {
    a.close();
    b.close();
  }
  assert(!existsSync(a.chrome) && !existsSync(b.chrome));
  assert.throws(() => trialProfile({...options, root: dir}, server));
  assert.throws(() => resumeInfo(dir));
});

test("resume requires the next JST date, original bytes, host port and a private browser directory", t => {
  const {dir, site, root, report, server} = fixture(t);
  const now = Date.parse("2026-12-24T23:40:00+09:00");
  const keep = settings(site, {measure: report, "keep-profile": root});
  const initial = trialProfile(keep, server);
  initial.finish(now, "Chrome-1");
  initial.close();
  assert(existsSync(initial.chrome));
  assert.throws(() => resumeInfo(root, now + 60000));
  assert.throws(() => resumeInfo(root, now + 2 * 86400000));
  const followingDay = now + 30 * 60000;
  const prior = resumeInfo(root, followingDay);
  assert.equal(prior.browser, "Chrome-1");
  assert.equal(prior.port, 31234);
  const next = settings(site, {measure: report, "next-day": root});
  assert.equal(trialProfile(next, server, prior).chrome, initial.chrome);
  assert.throws(() => trialProfile(next, {...server, files: []}, prior));
  const alias = join(dir, "alias");
  symlinkSync(root, alias, "dir");
  assert.throws(() => resumeInfo(alias, followingDay));
});

test("resume binds the exact measurement URL as well as the staged bytes", t => {
  for (const path of ["/", "/hermes-mcs/"]) {
    const {site, root, report, server} = fixture(t);
    const origin = new URL(server.home).origin;
    server.home = origin + path;
    const start = Date.parse("2026-12-24T15:10:00+09:00");
    const initial = trialProfile(settings(site, {measure: report, "keep-profile": root}), server);
    initial.finish(start, "Chrome-1");
    initial.close();
    const next = settings(site, {measure: report, "next-day": root});
    const prior = resumeInfo(root, start + 86400000);
    assert.equal(trialProfile(next, server, prior).chrome, initial.chrome);
    const other = path === "/" ? "/hermes-mcs/" : "/";
    for (const home of [origin + other, "http://127.0.0.1:31235" + path, "http://localhost:31234" + path]) {
      assert.throws(() => trialProfile(next, {...server, home}, prior), /exact same site/);
    }
    const legacy = {...prior, schema: 1, fingerprint: createHash("sha256").update(JSON.stringify(server.files)).digest("hex")};
    if (path === "/hermes-mcs/") assert.equal(trialProfile(next, server, legacy).chrome, initial.chrome);
    else assert.throws(() => trialProfile(next, server, legacy), /exact same site/);
  }
});
