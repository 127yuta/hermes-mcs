import assert from "node:assert/strict";
import {linkSync, mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync} from "node:fs";
import {tmpdir} from "node:os";
import {dirname, join} from "node:path";
import test from "node:test";
import {canonical, fromFiles, readSite, sha256, siteBase, withStyle} from "./site.mjs";
import {release} from "./site_fixture.test.mjs";

function folder(t, files) {
  const dir = mkdtempSync(join(tmpdir(), "board-site-"));
  t.after(() => rmSync(dir, {recursive: true, force: true}));
  for (const [name, bytes] of files) {
    mkdirSync(dirname(join(dir, name)), {recursive: true});
    writeFileSync(join(dir, name), bytes);
  }
  return dir;
}

test("canonical text matches the generator: sorted keys, no spaces, escaped characters", () => {
  assert.equal(canonical({b: [1, {d: null, c: "見本"}], a: true}), '{"a":true,"b":[1,{"c":"\\u898b\\u672c","d":null}]}');
});

test("a staged site gives every file its role and type", t => {
  const files = release(), site = readSite(folder(t, files));
  assert.equal(site.version.tag, "HEAD");
  assert.deepEqual([...site.files.keys()].sort(), [...files.keys()].sort());
  const kinds = new Set([...files.keys()].map(name => `${site.role(name)} ${site.type(name)}`));
  for (const kind of ["page text/html", "page application/json", "page text/plain", "manifest application/json", "ui text/css",
    "ui image/png", "shell image/svg+xml", "worker text/javascript", "runtime application/wasm", "office application/zip",
    "seed application/gzip", "map application/gzip"]) assert(kinds.has(kind), kind);
});

test("a site with a missing, extra, changed or linked file is refused", t => {
  const files = release();
  const map = [...files.keys()].find(name => name.startsWith("assets/map/"));
  for (const change of [
    copy => copy.delete("mcs-reactions.png"), copy => copy.delete(map), copy => copy.set("extra.js", Buffer.from("extra")),
    copy => copy.set(map, Buffer.from("other")), copy => copy.set("index.html", Buffer.from("other")),
    copy => copy.delete("version.json"), copy => copy.delete("_headers"),
  ]) {
    const copy = new Map(files);
    change(copy);
    assert.throws(() => readSite(folder(t, copy)));
  }
  const site = folder(t, files), outside = folder(t, new Map([["file", files.get("NOTICE.txt")]]));
  for (const link of [symlinkSync, linkSync]) {
    rmSync(join(site, "NOTICE.txt"));
    link(join(outside, "file"), join(site, "NOTICE.txt"));
    assert.throws(() => readSite(site), /Unexpected site entry/);
  }
  symlinkSync(outside, join(outside, "alias"));
  assert.throws(() => readSite(join(outside, "alias")), /regular site directory/);
});

test("a manifest cannot describe other places, wrong digests, wrong types or two files of a single role", () => {
  const seed = manifest => Object.keys(manifest.assets).find(name => name.startsWith("assets/seed/"));
  const style = manifest => Object.keys(manifest.assets).find(name => name.endsWith("workspace.css"));
  for (const edit of [
    manifest => { manifest.format = "site-v1"; },
    manifest => { delete manifest.assets[seed(manifest)]; },
    manifest => { manifest.assets[seed(manifest)].sha256 = "0".repeat(64); },
    manifest => { manifest.assets[seed(manifest)].role = "map"; },
    manifest => { manifest.assets[seed(manifest)].bytes = 0; },
    manifest => { manifest.assets[style(manifest)].type = "text/html"; },
    manifest => { manifest.assets[style(manifest)].sha256 = "0".repeat(64); },
    manifest => { manifest.assets[`assets/seed/${"0".repeat(64)}.sqlite.gz`] = {...manifest.assets[seed(manifest)], sha256: "0".repeat(64)}; },
    manifest => { manifest.assets[style(manifest).replace("workspace.css", "../x.css")] = manifest.assets[style(manifest)]; },
    manifest => { manifest.assets["https://example.invalid/x.js"] = manifest.assets[style(manifest)]; },
  ]) assert.throws(() => fromFiles(release({edit})), undefined, String(edit));
});

test("only the two known base paths exist, and the site root is the default", () => {
  assert.equal(siteBase(), "/");
  assert.equal(siteBase("/hermes-mcs/"), "/hermes-mcs/");
  for (const path of ["", "/other/", "/hermes-mcs", "https://example.invalid/"]) assert.throws(() => siteBase(path));
});

test("a changed stylesheet moves only the UI folder and what points at it", () => {
  const site = fromFiles(release()), next = withStyle(site);
  const added = [...next.assets].filter(([name]) => !site.assets.has(name)).map(([, asset]) => asset.role);
  assert.deepEqual([...new Set(added)].sort(), ["manifest", "ui"]);
  const style = [...next.assets.keys()].find(name => name.endsWith("workspace.css"));
  assert(next.files.get("index.html").toString().includes(style));
  assert(next.files.get("index.html").toString().includes(next.version.manifest));
  assert(next.files.get("_headers").toString().includes(dirname(style)));
  assert.equal(site.assets.get(site.version.manifest).sha256, sha256(site.files.get(site.version.manifest)));
});
